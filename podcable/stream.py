"""Turns captured audio into timed, encrypted, lossless packets for one HomePod or both halves of a stereo pair."""
import ctypes
import logging
import random
import select
import socket
import struct
import threading

import numpy as np
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from .ap2 import RATE, SPF, HomePodError, Session
from .audio import slip
from .clock import Clock, now_ns
from .wifi import VoicePriority

log = logging.getLogger("homepod")

ANCHOR_NS = 1_000_000_000
QUIET_NS = 40_000_000  # Windows loopback delivers nothing while no app plays
MAX_ERROR = 44  # frames (1 ms) of clock drift tolerated before a one-frame slip
SLIP_NS = 200_000_000  # at most 5 slips a second: enough for 110 ppm of drift, too few to hear
SETTLE = 300  # blocks (3 s) that set the normal position
RESYNC = RATE // 20
BACKLOG = 512
SILENCE = np.zeros((SPF, 2), np.int16)


def alac(frames):
    """An uncompressed ALAC frame: 23 header bits, 352 big-endian stereo samples, end tag 7, padding."""
    n = len(frames) * 32
    bits = ((1 << 20 | 1) << n | int.from_bytes(frames.astype(">i2").tobytes(), "big")) << 3 | 7
    pad = -(23 + n + 3) % 8
    return (bits << pad).to_bytes((23 + n + 3 + pad) // 8, "big")


class Speaker:
    """The network side of one HomePod."""

    def __init__(self, host, name):
        self.session = Session(host, name=name)
        self.host = host
        self.audio = self.control = self.priority = None
        self.count = 0
        self.resent = self.lost = self.refused = 0
        self.backlog = [None] * BACKLOG

    def bind(self):
        ip = self.session.local_ip
        self.audio = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.audio.bind((ip, 0))
        # Room for seconds of audio: when the Wi-Fi driver stalls, Windows refuses packets once its default 64 KB is full.
        self.audio.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
        self.audio.setblocking(False)
        self.control = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.control.bind((ip, 0))
        self.control.setblocking(False)
        self.cipher = ChaCha20Poly1305(self.session.key)

    def prioritize(self):
        self.priority = VoicePriority(self.audio, self.host, self.session.data_port)

    def send(self, seq, ts, payload, first):
        head = struct.pack(">BBHII", 0x80, 0xE0 if first else 0x60, seq, ts, self.session.id)
        nonce = struct.pack("<Q", self.count)
        self.count += 1
        packet = head + self.cipher.encrypt(b"\0\0\0\0" + nonce, payload, head[4:]) + nonce
        self.backlog[seq % BACKLOG] = (seq, packet)
        self._out(self.audio, packet, self.session.data_port)

    def anchor(self, first, play_ts, master, head_ts, clock_id):
        p = struct.pack(">BBHIQIQ", 0x90 if first else 0x80, 0xD7, 6, play_ts, master, head_ts, clock_id)
        self._out(self.control, p, self.session.control_port)

    def _out(self, sock, packet, port):
        try:
            sock.sendto(packet, (self.host, port))
        except OSError:
            self.refused += 1  # the HomePod asks for it again

    def answer(self):
        """Serve retransmit requests waiting on the control socket."""
        while True:
            try:
                data, (ip, port) = self.control.recvfrom(2048)
            except OSError:
                return
            if ip != self.host or len(data) < 8 or data[1] & 0x7F != 0x55:
                continue
            first, count = struct.unpack_from(">HH", data, 4)
            for i in range(min(count, BACKLOG)):
                seq = (first + i) & 0xFFFF
                kept = self.backlog[seq % BACKLOG]
                if kept and kept[0] == seq:
                    self._out(self.control, struct.pack(">BBH", 0x80, 0xD6, seq) + kept[1], port)
                    self.resent += 1
                else:
                    self.lost += 1

    def close(self):
        self.session.close()
        if self.priority:
            self.priority.close()
        for s in (self.audio, self.control):
            if s:
                s.close()


class Stream:
    """open() connects; audio then flows from `source` until close() or `ended`."""

    def __init__(self, source, targets, latency_ms, volume=None, group=None):
        self.source, self.latency_ms, self.volume, self.group = source, latency_ms, volume, group
        self.speakers = [Speaker(host, name) for host, name in targets]
        self.clock = None
        self.stopping = threading.Event()
        self.threads = []
        self.slips = self.resyncs = self.packets = 0
        self.min_margin_ms = None
        self.error = 0.0
        self.failure = None
        self.heard = 0  # when the PC last sent more than silence

    # -- lifecycle --

    def open(self):
        try:
            for s in self.speakers:
                s.session.connect()
                s.bind()
            pair = len(self.speakers) > 1
            self.clock = Clock(self.speakers[0].session.local_ip, [s.host for s in self.speakers], lead=pair)
            for s in self.speakers:
                s.session.setup(self.latency_ms, s.control.getsockname()[1], self.clock.id if pair else None, self.group)
            if not pair:
                self.clock.expected = self.speakers[0].session.clock_id
            if not self._until(lambda: self.clock.ready, 10):
                raise HomePodError("The HomePod's clock messages do not reach this PC. Allow Podcable on private networks "
                                   "in Windows Firewall (UDP 319 and 320).")
            self.seq = random.getrandbits(16)
            self.next = self.rtp0 = random.getrandbits(30)
            for s in self.speakers:
                s.session.start(self.seq, self.rtp0, self.volume)
                s.prioritize()
            self.t0 = self.clock.master(now_ns())
            for work, name in ((self._control_loop, "control"), (self._audio_loop, "audio")):
                t = threading.Thread(target=self._guard, args=(work,), name=name, daemon=True)
                self.threads.append(t)
                t.start()
        except BaseException:
            self.close()
            raise

    def _until(self, test, seconds):
        for _ in range(int(seconds * 20)):
            if test():
                return True
            if self.stopping.wait(0.05):
                break
        return False

    def _guard(self, work):
        try:
            boost()
            work()
        except Exception as e:
            log.exception("streaming stopped")
            self.failure = str(e)

    def close(self):
        self.stopping.set()
        for t in self.threads:
            t.join(1)
        for s in self.speakers:
            s.close()
        if self.clock:
            self.clock.close()

    @property
    def ended(self):
        """Why the stream stopped, or None while it is fine."""
        for s in self.speakers:
            if s.session.closed.is_set():
                return s.session.end_reason or "closed"
        if self.failure:
            return self.failure
        if self.threads and not self.clock.ready:
            return "the HomePod's clock went silent"
        return None

    @property
    def dropped(self):
        return any(s.session.dropped for s in self.speakers)

    # -- time: one straight line from the master clock to RTP frames --

    def head(self, local):
        return self.rtp0 + (self.clock.master(local) - self.t0) * RATE // 1_000_000_000

    def _control_loop(self):
        due, first = 0, True
        behind = self.latency_ms * RATE // 1000
        socks = [s.control for s in self.speakers]
        while not self.stopping.is_set():
            t = now_ns()
            if t >= due and self.clock.ready:
                head = self.head(t)
                for s in self.speakers:
                    s.anchor(first, (head - behind) & 0xFFFFFFFF, self.clock.master(t), head & 0xFFFFFFFF, self.clock.id)
                due, first = t + ANCHOR_NS, False
            select.select(socks, [], [], 0.05)
            for s in self.speakers:
                s.answer()

    # -- audio --

    def _audio_loop(self):
        render = max(s.session.render_ms or 70 for s in self.speakers)
        spare = (self.latency_ms - render) * RATE // 1000
        pending = np.zeros((0, 2), np.int16)
        lag = min(RATE // 25, max(0, spare) * 7 // 10)  # silence trails the clock, leaving room for the start of a sound
        wait_ns = min(20_000_000, max(0, spare) * 1_000_000_000 // RATE // 3)
        self.next = self.head(now_ns()) - lag
        last, settled, target, off_since, sound = now_ns(), 0, 0.0, None, False
        started, opening, slipped = None, pending, 0
        oldest = max(RATE * 3 // 100, spare // 2)  # older audio would leave the Wi-Fi too little time
        while not self.stopping.is_set():
            self.source.ready.wait(0.004)
            block = self.source.read()
            t = now_ns()
            head = self.head(t)
            if len(block):
                last = t
                if block.any():
                    self.heard = t
                if not sound:
                    # Windows delivers the start of a sound in a burst. Wait for it, then place its end at "now".
                    if started is None:
                        started = t
                    opening = np.concatenate((opening, block))
                    if t - started < wait_ns:
                        continue
                    if len(opening) > oldest:  # Windows hands over a backlog; begin with its newest part, softly
                        opening = opening[-oldest:].copy()
                        opening[:88] = opening[:88] * np.linspace(0, 1, 88)[:, None]
                    gap = head - len(opening) - self.next
                    block = np.concatenate((np.zeros((gap, 2), np.int16), opening)) if gap >= 0 else opening[-gap:]
                    sound, settled, target, off_since, started, opening = True, 0, 0.0, None, None, pending
                # Where the audio ends up against the timeline tells how far the two clocks drifted apart.
                error = self.next + len(pending) + len(block) - head
                if settled < SETTLE:
                    settled += 1
                    target += (error - target) / settled
                    self.error = target
                self.error += (error - self.error) / 1000
                drift = self.error - target
                if abs(error - target) > RESYNC:
                    off_since = off_since or t
                    if t - off_since > 200_000_000:
                        gap = int(target - error)
                        block = np.concatenate((np.zeros((gap, 2), np.int16), block)) if gap > 0 else block[-gap:]
                        self.error, off_since = target, None
                        self.resyncs += 1
                else:
                    off_since = None
                    if settled >= SETTLE and abs(drift) > MAX_ERROR and t - slipped > SLIP_NS:
                        step = -1 if drift > 0 else 1
                        block = slip(block, step)
                        self.error += step
                        self.slips += 1
                        slipped = t
                pending = np.concatenate((pending, block))
                while len(pending) >= SPF:
                    margin = (spare - (head - self.next)) * 1000 / RATE
                    if (self.min_margin_ms is None or margin < self.min_margin_ms) and pending[:SPF].any():
                        self.min_margin_ms = margin
                    self._packet(pending[:SPF])
                    pending = pending[SPF:]
            elif t - last > QUIET_NS:
                if len(pending):
                    self._packet(np.concatenate((pending, SILENCE))[:SPF])
                    pending = pending[:0]
                sound = False
                self._fill(head - lag)

    def _fill(self, head):
        if head - self.next > RATE:  # the PC slept
            raise HomePodError("the PC was suspended")
        while head - self.next >= SPF:
            self._packet(SILENCE)

    def _packet(self, frames):
        payload = alac(frames)
        for s in self.speakers:
            s.send(self.seq, self.next & 0xFFFFFFFF, payload, self.packets == 0)
        self.seq = (self.seq + 1) & 0xFFFF
        self.next += SPF
        self.packets += 1

    def stats(self):
        """Numbers since the last call."""
        margin, self.min_margin_ms = self.min_margin_ms, None
        return {"packets": self.packets, "resent": sum(s.resent for s in self.speakers),
                "refused": sum(s.refused for s in self.speakers), "too_old": sum(s.lost for s in self.speakers), "slips": self.slips, "resyncs": self.resyncs,
                "margin_ms": None if margin is None else round(margin, 1), "speaker_wifi_ms": self._speaker_wifi()}

    def _speaker_wifi(self):
        """Per speaker: longest silence of its clock requests, and the spread of their travel time (pair only)."""
        c, out = self.clock, {}
        for ip in list(c.worst):
            delays = list(c.delays.pop(ip, ()))
            out[ip.rsplit(".", 1)[1]] = (round(c.worst.pop(ip) / 1e6), round(max(delays) - min(delays), 1) if delays else None)
        return out


def boost():
    """Real-time scheduling for the calling thread, and 1 ms timers."""
    ctypes.windll.winmm.timeBeginPeriod(1)
    index = ctypes.c_ulong(0)
    avrt = ctypes.windll.avrt
    avrt.AvSetMmThreadCharacteristicsW.restype = ctypes.c_void_p
    avrt.AvSetMmThreadCharacteristicsW("Pro Audio", ctypes.byref(index))
