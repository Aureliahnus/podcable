"""Runs the whole sender against simulated HomePods on 127.0.0.x: pairing, clock, SETUP, audio, retransmits."""
import os
import plistlib
import socket
import struct
import threading
import time

import numpy as np
import pytest
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from podcable import ap2, clock
from podcable.find import SERVICE, group
from podcable.player import choose
from podcable.stream import Stream

# Two test processes may run at once when each gets its own clock ports: PTP=3190 pytest -k ...
clock.EVENT = int(os.environ.get("PTP", "319"))
clock.GENERAL = clock.EVENT + 1


class FakeHomePod:
    def __init__(self, ip, lead, refuse=False):
        self.ip, self.lead, self.refuse = ip, lead, refuse
        self.setups, self.requests, self.packets, self.anchors, self.resent = [], [], {}, [], {}
        self.clock_id, self.clock_base = 0x1234567890ABCDEF, 5_000_000_000
        self.master_ids, self.event_replies = set(), []
        self.busy = False
        self.stop = threading.Event()
        self.rtsp = self._listen(7000)
        self.events = self._listen(0)
        self.udp = {n: self._udp(p) for n, p in (("audio", 0), ("control", 0), ("event", clock.EVENT), ("general", clock.GENERAL))}
        for work in (self._serve, self._serve_events, self._audio, self._control, self._ptp):
            threading.Thread(target=self._quiet, args=(work,), daemon=True).start()

    def _quiet(self, work):
        try:
            work()
        except (OSError, EOFError):
            pass

    def _listen(self, port):
        s = socket.socket()
        s.bind((self.ip, port))
        s.listen()
        return s

    def _udp(self, port):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind((self.ip, port))
        s.settimeout(0.05)
        return s

    def close(self):
        self.stop.set()
        for s in (self.rtsp, self.events, *self.udp.values()):
            s.close()

    def _serve(self):
        while True:
            self.conn = self.rtsp.accept()[0]
            threading.Thread(target=self._quiet, args=(lambda c=self.conn: self._talk(c),), daemon=True).start()

    def _talk(self, conn):
        ch = ap2.Channel(conn)
        while True:
            first, headers, body = ch.message()
            method, uri, _ = first.split()
            self.requests.append(method if method != "POST" else uri)
            code, out, keys = 200, b"", None
            if uri == "/info":
                out = plistlib.dumps({"statusFlags": 0x298404 | self.busy << 17}, fmt=plistlib.FMT_BINARY)
            if uri == "/pair-setup":
                t = ap2.untlv(body)
                if self.refuse:
                    code = 403
                elif t[6] == b"\1":
                    salt, b = os.urandom(16), int.from_bytes(os.urandom(32), "big")
                    x = int.from_bytes(ap2._h(salt, ap2._h(b"Pair-Setup:3939")), "big")
                    v = pow(ap2.G, x, ap2.N)
                    k = int.from_bytes(ap2._h(ap2._b(ap2.N), ap2._b(ap2.G, 384)), "big")
                    B = (k * v + pow(ap2.G, b, ap2.N)) % ap2.N
                    out = ap2.tlv((6, b"\2"), (2, salt), (3, ap2._b(B, 384)))
                else:
                    A = int.from_bytes(t[3], "big")
                    u = int.from_bytes(ap2._h(ap2._b(A, 384), ap2._b(B, 384)), "big")
                    key = ap2._h(ap2._b(pow(A * pow(v, u, ap2.N), b, ap2.N)))
                    self.shared = key
                    keys = [ap2.hkdf("Control-Salt", f"Control-{d}-Encryption-Key", key) for d in ("Read", "Write")]
                    out = ap2.tlv((6, b"\4"), (4, ap2._h(ap2._b(A), t[4], key)))
            elif method == "SETUP":
                req = plistlib.loads(body)
                self.setups.append(req)
                if "streams" in req:
                    s = req["streams"][0]
                    self.cipher, self.sender_control = ChaCha20Poly1305(s["shk"]), s["controlPort"]
                    out = {"streams": [{"type": 96, "dataPort": self.udp["audio"].getsockname()[1],
                                        "controlPort": self.udp["control"].getsockname()[1], "arrivalToRenderLatencyMs": 68}]}
                else:
                    out = {"eventPort": self.events.getsockname()[1], "timingPeerInfo": {"ClockID": self.clock_id}}
                out = plistlib.dumps(out, fmt=plistlib.FMT_BINARY)
            ch.send(f"RTSP/1.0 {code} X\r\nCSeq: {headers['cseq']}\r\nContent-Length: {len(out)}\r\n\r\n".encode() + out)
            if keys:
                ch.encrypt(*keys)

    def _serve_events(self):
        while True:
            conn = self.events.accept()[0]
            threading.Thread(target=self._quiet, args=(lambda c=conn: self._push(c),), daemon=True).start()

    def _push(self, conn):
        ch = ap2.Channel(conn)
        ch.encrypt(ap2.hkdf("Events-Salt", "Events-Write-Encryption-Key", self.shared),
                   ap2.hkdf("Events-Salt", "Events-Read-Encryption-Key", self.shared))
        ch.send(b"POST /command RTSP/1.0\r\nCSeq: 7\r\nContent-Length: 3\r\n\r\nabc")
        self.event_replies.append(ch.message())
        self.stop.wait()

    def _store(self, packet, into):
        seq, ts = struct.unpack_from(">HI", packet, 2)
        payload = self.cipher.decrypt(b"\0" * 4 + packet[-8:], packet[12:-8], packet[4:12])
        bits = int.from_bytes(payload, "big") >> 6 >> 3
        into[seq] = (ts, np.frombuffer((bits & ((1 << 11264) - 1)).to_bytes(1408, "big"), ">i2").reshape(-1, 2))

    def _loop(self, sock, handle):
        while not self.stop.is_set():
            try:
                data, addr = sock.recvfrom(4096)
            except TimeoutError:
                continue
            except ConnectionResetError:
                continue
            handle(data, addr)

    def _audio(self):
        self._loop(self.udp["audio"], lambda d, _a: self._store(d, self.packets))

    def _control(self):
        def handle(d, _a):
            if d[1] == 0xD7:
                self.anchors.append(struct.unpack(">BBHIQIQ", d))
            elif d[1] == 0xD6:
                self._store(d[4:], self.resent)
        self._loop(self.udp["control"], handle)

    def ask_again(self, seq, count):
        self.udp["control"].sendto(struct.pack(">BBHHH", 0x80, 0xD5, 1, seq, count), ("127.0.0.1", self.sender_control))

    def _ptp(self):
        seq = 0
        while not self.stop.is_set():
            seq += 1
            if self.lead:  # a single HomePod is the clock master
                t = clock.now_ns() + self.clock_base
                sync = clock.put_time(clock.header(clock.SYNC, 44, self.clock_id, seq, 0x0208), 0)
                self.udp["event"].sendto(sync, ("127.0.0.1", clock.EVENT))
                self.udp["general"].sendto(clock.follow_up(self.clock_id, seq, t), ("127.0.0.1", clock.GENERAL))
            else:  # a pair follows the PC
                self.udp["event"].sendto(clock.header(clock.DELAY_REQ, 44, 99, seq, 0), ("127.0.0.1", clock.EVENT))
                for _ in range(8):
                    try:
                        d = self.udp["general"].recv(2048)
                    except (TimeoutError, ConnectionResetError):
                        break
                    if d[0] & 0xF == clock.FOLLOW_UP:
                        self.master_ids.add(struct.unpack_from(">Q", d, 20)[0])
            time.sleep(0.05)


class Tone:
    """A 16-bit source that delivers 10 ms blocks in real time."""

    def __init__(self, seconds):
        self.pcm = np.random.default_rng(5).integers(-20000, 20000, (int(44100 * seconds), 2)).astype(np.int16)
        self.ready, self.sent, self.begin = threading.Event(), 0, None

    def read(self):
        self.begin = self.begin or time.perf_counter()
        n = min(int((time.perf_counter() - self.begin) * 100) * 441, len(self.pcm))
        block, self.sent = self.pcm[self.sent:n], max(n, self.sent)
        return block


def heard(pod):
    """What the speaker would play: samples by RTP time."""
    first = min(ts for ts, _ in pod.packets.values())
    out = np.zeros((max(ts for ts, _ in pod.packets.values()) - first + 352, 2), np.int16)
    for ts, x in pod.packets.values():
        out[ts - first:ts - first + 352] = x
    return first, out


def play(ips, **kw):
    pods = [FakeHomePod(ip, lead=len(ips) == 1) for ip in ips]
    source = Tone(1.5)
    stream = Stream(source, [(ip, ip) for ip in ips], 150, **kw)
    try:
        stream.open()
        time.sleep(2.2)
        assert stream.ended is None
        seq = sorted(pods[0].packets)[40]
        for p in pods:
            p.ask_again(seq, 2)
        time.sleep(0.3)
    finally:
        stream.close()
        time.sleep(0.1)
        for p in pods:
            p.close()
    return pods, source, stream, seq


@pytest.mark.parametrize("ips", [["127.0.0.2"], ["127.0.0.3", "127.0.0.4"]], ids=["single", "pair"])
def test_audio_arrives_bit_exact(ips):
    pods, source, stream, seq = play(ips, volume=30, group="TSID" if len(ips) > 1 else None)
    results = [heard(p) for p in pods]
    for pod, (first, out) in zip(pods, results):
        start = np.flatnonzero(out.any(axis=1))[0]
        got = out[start:start + len(source.pcm)]
        assert (got == source.pcm[-len(got):]).all() and len(got) == len(source.pcm)
        assert seq in pod.resent and (pod.resent[seq][1] == pod.packets[seq][1]).all()
        assert pod.requests[-1] == "TEARDOWN" and "RECORD" in pod.requests and "/feedback" in pod.requests
        assert pod.event_replies[0][0] == "RTSP/1.0 200 OK" and pod.event_replies[0][1]["cseq"] == "7"
        heads = {a[5] - a[3] for a in pod.anchors}
        assert heads == {150 * 44100 // 1000}  # the promised delay
        s = pod.setups[1]["streams"][0]
        assert (s["ct"], s["audioFormat"], s["sr"]) == (2, 0x40000, 44100)
    ids = {a[6] for p in pods for a in p.anchors}
    if len(ips) == 1:
        assert ids == {pods[0].clock_id}
    else:
        assert ids == pods[0].master_ids == pods[1].master_ids == {stream.clock.id}
        assert all(p.setups[0]["groupUUID"] == "TSID" for p in pods)
        assert results[0][0] == results[1][0] and (results[0][1][:60000] == results[1][1][:60000]).all()  # in lockstep


def test_a_backlog_at_the_start_is_not_sent_late():
    """Windows may hand over 150 ms at once when a sound begins. Sending it all left the Wi-Fi 4 ms: heard as artifacts."""
    class Backlog(Tone):
        def read(self):
            if self.begin is None:
                self.begin = time.perf_counter() - 0.15
            return super().read()

    pod = FakeHomePod("127.0.0.10", lead=True)
    stream = Stream(Backlog(1.5), [("127.0.0.10", "x")], 200)
    try:
        stream.open()
        time.sleep(0.6)
        assert stream.stats()["margin_ms"] > 50
    finally:
        stream.close()
        pod.close()


def test_a_small_shift_in_the_source_is_not_chased():
    """A second app starting shifts the mix by a few ms. Correcting that quickly is heard as choppy sound."""
    class Shifted(Tone):
        def read(self):
            block = super().read()
            if len(block) and self.sent > 44100 * 4 and not getattr(self, "done", False):
                self.done = True
                return block[220:]
            return block

    pod = FakeHomePod("127.0.0.7", lead=True)
    stream = Stream(Shifted(6.5), [("127.0.0.7", "x")], 150)
    try:
        stream.open()
        time.sleep(0.5)
        assert stream.stats()["margin_ms"] > 0  # the start of a sound is not sent too late
        time.sleep(5.5)
        assert stream.ended is None and stream.source.done
        assert stream.slips <= 12 and stream.resyncs == 0
    finally:
        stream.close()
        pod.close()


def test_refused_pairing_says_what_to_change():
    pod = FakeHomePod("127.0.0.5", lead=True, refuse=True)
    try:
        with pytest.raises(ap2.AccessDenied, match="Anyone On the Same Network"):
            Stream(Tone(0.1), [("127.0.0.5", "Desk")], 150).open()
    finally:
        pod.close()


def rec(device, **txt):
    return ("10.0.0." + device, {"model": "AudioAccessory11,1", "deviceid": device, "gid": "g"} | txt)


def test_stereo_pair_is_one_target():
    single = {f"Desk.{SERVICE}": rec("1"), f"TV.{SERVICE}": ("10.0.0.9", {"model": "AppleTV14,1", "deviceid": "9"})}
    assert [(t.name, t.group) for t in group(single)] == [("Desk", None)]
    pair = {f"Desk.{SERVICE}": rec("1", tsid="T", gpn="Desk"), f"Desk (2).{SERVICE}": rec("2", tsid="T", gpn="Desk", igl="1")}
    (t,) = group(pair)
    assert (t.name, t.group, [m[2] for m in t.members]) == ("Desk (stereo pair)", "T", ["2", "1"])
    assert choose([t], "1") is t and choose([t], None) is t and choose([t], "3") is None
    half = {f"Desk.{SERVICE}": rec("1", tsid="T")}  # the other one is unplugged
    assert group(half)[0].group is None


@pytest.mark.parametrize("busy", [True, False], ids=["another device took it", "it restarted"])
def test_after_a_hang_up(monkeypatch, busy):
    """Stay off when someone else plays on the HomePod; otherwise come back alone."""
    from podcable import player as P
    from podcable.find import Target

    class Source(Tone):
        def alive(self):
            return True

        def close(self):
            pass

    class Finder:
        def targets(self):
            return [Target("Desk", (("127.0.0.6", "Desk", "a"),))]

        def close(self):
            pass

    def until(test, seconds=12):
        end = time.time() + seconds
        while time.time() < end and not test():
            time.sleep(0.05)
        assert test(), p.status

    offered = []
    monkeypatch.setattr(P.output, "offer", offered.append)
    monkeypatch.setattr(P, "Finder", Finder)
    monkeypatch.setattr(P, "Capture", lambda _name: Source(0.1))
    pod = FakeHomePod("127.0.0.6", lead=True)
    p = P.Player(dict(P.DEFAULTS), save=False)
    try:
        until(lambda: p.status == "Playing on Desk")
        pod.busy = busy
        pod.conn.shutdown(socket.SHUT_RDWR)
        until(lambda: p.status != "Playing on Desk")
        if busy:
            assert "another device" in p.status and not p.settings["on"]
            clock.Clock("127.0.0.1", ["127.0.0.6"], lead=False).close()  # the clock ports are free again
            pod.busy = False
            p.set(on=True)
        until(lambda: p.status == "Playing on Desk")
    finally:
        p.close()
        pod.close()
    # The Windows output goes away when someone else took the speaker, stays through a reconnect, and never outlives the app.
    assert offered[0] and not offered[-1] and (False in offered[:-1]) == busy
