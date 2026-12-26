"""PTP clock. A single HomePod is the clock master and we follow it; a stereo pair needs us to be the master."""
import logging
import random
import select
import socket
import struct
import threading
import time
from collections import deque

from .ap2 import HomePodError

log = logging.getLogger("homepod")

EVENT, GENERAL = 319, 320
WINDOW_NS = 4_000_000_000
STALE_NS = 3_000_000_000
PATH_DELAY_NS = 1_000_000  # one-way Wi-Fi delay the best sample of a window still has
SYNC, DELAY_REQ, PDELAY_REQ, PDELAY_RESP, FOLLOW_UP, DELAY_RESP, PDELAY_FU, ANNOUNCE, SIGNALING = 0, 1, 2, 3, 8, 9, 10, 11, 12

now_ns = time.perf_counter_ns


def header(kind, size, clock, seq, flags, interval=0):
    p = bytearray(size)
    struct.pack_into(">BBH", p, 0, 0x10 | kind, 2, size)
    struct.pack_into(">H", p, 6, flags)
    struct.pack_into(">QHH", p, 20, clock, 0x8005, seq & 0xFFFF)
    p[33] = interval & 0xFF
    return p


def put_time(p, ns):
    s, n = divmod(ns, 1_000_000_000)
    struct.pack_into(">HII", p, 34, s >> 32 & 0xFFFF, s & 0xFFFFFFFF, n)
    return p


def get_time(p):
    hi, lo, n = struct.unpack_from(">HII", p, 34)
    return ((hi << 32) + lo) * 1_000_000_000 + n


def correction(p):
    return struct.unpack_from(">q", p, 8)[0] >> 16


def announce(clock, seq, ns):
    p = put_time(header(ANNOUNCE, 76, clock, seq, 0x0408), ns)
    p[47], p[48], p[49], p[52], p[63] = 96, 248, 0xFE, 128, 0xA0
    struct.pack_into(">H", p, 50, 0xFFFF)
    struct.pack_into(">Q", p, 53, clock)
    struct.pack_into(">HHQ", p, 64, 8, 8, clock)
    return p


def follow_up(clock, seq, ns):
    p = put_time(header(FOLLOW_UP, 96, clock, seq, 0x0408, -3), ns)
    struct.pack_into(">HH", p, 44, 3, 28)
    p[48:54] = bytes((0, 0x80, 0xC2, 0, 0, 1))
    struct.pack_into(">HH", p, 76, 3, 16)
    p[80:86] = bytes((0, 0x0D, 0x93, 0, 0, 4))
    struct.pack_into(">Q", p, 86, clock)
    return p


def grants(request, clock, seq):
    """Answer the unicast subscriptions in a signaling message."""
    target = bytes(request[34:44])
    if target != struct.pack(">QH", clock, 0x8005) and target != b"\xff" * 10:
        return
    at = 44
    while at + 4 <= len(request):
        kind, size = struct.unpack_from(">HH", request, at)
        body = request[at + 4:at + 4 + size]
        if kind == 4 and len(body) == 6 and body[0] >> 4 in (SYNC, DELAY_RESP, ANNOUNCE):
            seconds = struct.unpack_from(">I", body, 2)[0]
            if seconds:
                p = header(SIGNALING, 56, clock, seq, 0x0408)
                p[34:44] = request[20:30]
                struct.pack_into(">HH", p, 44, 5, 8)
                p[48:54] = body[:2] + struct.pack(">I", min(seconds, 30))
                yield p
        at += 4 + size


class Clock:
    """clock.master(local perf_counter_ns) -> master time in ns, once `ready`."""

    def __init__(self, local_ip, peers, lead):
        self.peers, self.lead = list(peers), lead
        self.own_id = random.getrandbits(63) | 1
        self.id = self.own_id if lead else None
        self.expected = None
        self.base = time.time_ns() - now_ns()
        self.offset = None
        self.samples = deque()
        self.syncs = {}
        self.last_sample = 0
        self.answered = {ip: 0 for ip in self.peers}
        self.heard = {}  # per speaker: when its last request came, and the longest silence since stats() asked
        self.worst = {}
        self.delays = {}
        self.stopping = threading.Event()
        self.socks = []
        try:
            for port in (EVENT, GENERAL):
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self.socks.append(s)
                s.bind((local_ip, port))
        except OSError as e:
            self.close()
            raise HomePodError("Another AirPlay app on this PC is in the way. Close it first.") from e
        self.thread = threading.Thread(target=self._run, name="ptp", daemon=True)
        self.thread.start()

    def close(self):
        self.stopping.set()
        if getattr(self, "thread", None) and self.thread is not threading.current_thread():
            self.thread.join(1)
        for s in self.socks:
            s.close()

    @property
    def ready(self):
        if self.lead:
            return all(n >= 3 for n in self.answered.values())
        return self.offset is not None and now_ns() - self.last_sample < STALE_NS

    def master(self, local):
        return local + (self.base if self.lead else self.offset + PATH_DELAY_NS)

    def _send(self, sock, packet, ip, port):
        try:
            sock.sendto(packet, (ip, port))
        except OSError:
            pass

    def _run(self):
        seq, due, last_announce = random.getrandbits(16), 0, 0
        while not self.stopping.is_set():
            t = now_ns()
            if t >= due:
                seq += 1
                if self.lead:
                    due = t + 125_000_000
                    say = t - last_announce >= 1_000_000_000
                    last_announce = t if say else last_announce
                    self._lead_round(seq, say)
                else:
                    # Asking for the clock also opens the Windows Firewall for the replies.
                    due = t + (250_000_000 if self.offset is None else 5_000_000_000)
                    self._subscribe(seq)
            wait = max(0.0, min((due - now_ns()) / 1e9, 0.1))
            readable, _, _ = select.select(self.socks, [], [], wait)
            for s in readable:
                try:
                    data, (ip, _) = s.recvfrom(2048)
                except OSError:
                    continue
                t2 = now_ns()
                if ip in self.answered and len(data) >= 44 and data[1] & 0xF == 2:
                    try:
                        (self._lead_reply if self.lead else self._follow)(data, ip, t2, seq)
                    except struct.error:
                        log.debug("bad PTP message from %s", ip)

    # -- following a HomePod --

    def _subscribe(self, seq):
        for ip in self.peers:
            for kind in (SYNC, ANNOUNCE):
                p = header(SIGNALING, 54, self.own_id, seq, 0x0408)
                p[34:44] = b"\xff" * 10
                struct.pack_into(">HHBbI", p, 44, 4, 6, kind << 4, -3 if kind == SYNC else 0, 30)
                self._send(self.socks[1], p, ip, GENERAL)
            self._send(self.socks[0], header(DELAY_REQ, 44, self.own_id, seq, 0x0408), ip, EVENT)

    def _follow(self, p, ip, t2, _seq):
        kind, clock, seq = p[0] & 0xF, *struct.unpack_from(">Q2xH", p, 20)
        if kind not in (SYNC, FOLLOW_UP) or clock == self.own_id:
            return
        if self.expected is not None and clock != self.expected:
            return
        if kind == SYNC:
            if p[6] & 2:  # two-step: the exact send time follows
                self.syncs[seq] = (t2, correction(p))
                while len(self.syncs) > 16:
                    del self.syncs[next(iter(self.syncs))]
            else:
                self._sample(clock, get_time(p) + correction(p), t2)
        elif seq in self.syncs:
            t2, corr = self.syncs.pop(seq)
            self._sample(clock, get_time(p) + corr + correction(p), t2)

    def _sample(self, clock, t1, t2):
        if self.id not in (None, clock):
            self.samples.clear()
            self.offset = None
        self.id = clock
        self.samples.append((t2, t1 - t2))
        while self.samples[0][0] < t2 - WINDOW_NS:
            self.samples.popleft()
        best = max(o for _, o in self.samples)  # the least delayed message is the most truthful
        if self.offset is None or abs(best - self.offset) > 5_000_000:
            self.offset = best
        else:
            self.offset += (best - self.offset) // 5
        self.last_sample = t2

    # -- leading a stereo pair --

    def _lead_round(self, seq, say):
        for ip in self.peers:
            t = self.master(now_ns())
            self._send(self.socks[0], put_time(header(SYNC, 44, self.id, seq, 0x0608, -3), t), ip, EVENT)
            self._send(self.socks[1], follow_up(self.id, seq, t), ip, GENERAL)
            if say:
                self._send(self.socks[1], announce(self.id, seq, t), ip, GENERAL)

    def _lead_reply(self, p, ip, t2, _seq):
        kind, seq = p[0] & 0xF, struct.unpack_from(">H", p, 30)[0]
        if kind == SIGNALING:
            for grant in grants(p, self.id, seq):
                self._send(self.socks[1], grant, ip, GENERAL)
        elif kind in (DELAY_REQ, PDELAY_REQ):
            simple = kind == DELAY_REQ
            if ip in self.heard:
                self.worst[ip] = max(self.worst.get(ip, 0), t2 - self.heard[ip])
            self.heard[ip] = t2
            stamp = get_time(p)
            if stamp:
                self.delays.setdefault(ip, deque(maxlen=400)).append((self.master(t2) - stamp) / 1e6)
            r = put_time(header(DELAY_RESP if simple else PDELAY_RESP, 54, self.id, seq, 0x0408 if simple else 0x0608, -3),
                         self.master(t2))
            r[44:54] = p[20:30]
            self._send(self.socks[simple], r, ip, GENERAL if simple else EVENT)
            if not simple:
                f = put_time(header(PDELAY_FU, 54, self.id, seq, 0x0408, -3), self.master(now_ns()))
                f[44:54] = p[20:30]
                self._send(self.socks[1], f, ip, GENERAL)
            self.answered[ip] += 1
