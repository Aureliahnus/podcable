"""One AirPlay 2 control session with one HomePod: pairing, encrypted RTSP, SETUP, keep-alive."""
import hashlib
import logging
import os
import plistlib
import random
import socket
import struct
import threading
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

log = logging.getLogger("homepod")

RATE = 44100
SPF = 352  # frames per packet
PLIST = "application/x-apple-binary-plist"
FEEDBACK_EVERY = 2.0
DEVICE_ID = ":".join(f"{b:02X}" for b in (0x02, *hashlib.sha256(b"podcable" + uuid.getnode().to_bytes(6, "big")).digest()[:5]))


class HomePodError(Exception):
    """A failure with a message meant for the user."""


class AccessDenied(HomePodError):
    pass


# --- HomeKit transient pairing (SRP-6a, 3072 bit, SHA-512, fixed PIN 3939) ---

N = int(
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74020BBEA63B139B22514A08798E3404DD"
    "EF9519B3CD3A431B302B0A6DF25F14374FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED"
    "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF0598DA48361C55D39A69163FA8FD24CF5F"
    "83655D23DCA3AD961C62F356208552BB9ED529077096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B"
    "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF6955817183995497CEA956AE515D2261898FA0510"
    "15728E5A8AAAC42DAD33170D04507A33A85521ABDF1CBA64ECFB850458DBEF0A8AEA71575D060C7DB3970F85A6E1E4C7"
    "ABF5AE8CDB0933D71E8C94E04A25619DCEE3D2261AD2EE6BF12FFA06D98A0864D87602733EC86A64521F2B18177B200C"
    "BBE117577A615D6C770988C0BAD946E208E24FA074E5AB3143DB5BFCE0FD108E4B82D120A93AD2CAFFFFFFFFFFFFFFFF", 16)
G = 5
USER, PIN = b"Pair-Setup", b"3939"


def _h(*parts):
    return hashlib.sha512(b"".join(parts)).digest()


def _b(n, size=0):
    return n.to_bytes(max(size, (n.bit_length() + 7) // 8), "big")


def srp_client(salt, server_pub, a=None):
    """Return (client public key, proof, session key, expected server proof)."""
    a = a or int.from_bytes(os.urandom(32), "big")
    B = int.from_bytes(server_pub, "big")
    if B % N == 0:
        raise HomePodError("The HomePod sent an invalid pairing key.")
    A = pow(G, a, N)
    k = int.from_bytes(_h(_b(N), _b(G, 384)), "big")
    u = int.from_bytes(_h(_b(A, 384), _b(B, 384)), "big")
    x = int.from_bytes(_h(salt, _h(USER, b":", PIN)), "big")
    key = _h(_b(pow(B - k * pow(G, x, N), a + u * x, N)))
    hn, hg = _h(_b(N)), _h(_b(G))
    proof = _h(bytes(p ^ q for p, q in zip(hn, hg)), _h(USER), salt, _b(A), _b(B), key)
    return _b(A, 384), proof, key, _h(_b(A), proof, key)


def tlv(*items):
    out = b""
    for tag, value in items:
        for i in range(0, max(len(value), 1), 255):
            part = value[i:i + 255]
            out += bytes([tag, len(part)]) + part
    return out


def untlv(data):
    out, i = {}, 0
    while i + 2 <= len(data):
        tag, n = data[i], data[i + 1]
        out[tag] = out.get(tag, b"") + data[i + 2:i + 2 + n]
        i += 2 + n
    return out


def hkdf(salt, info, key):
    return HKDF(hashes.SHA512(), 32, salt.encode(), info.encode()).derive(key)


class Channel:
    """A TCP connection that carries HTTP-like messages, encrypted once keys are set."""

    def __init__(self, sock):
        self.sock = sock
        self.tx = self.rx = None
        self.txn = self.rxn = 0
        self.raw = self.plain = b""

    def encrypt(self, tx_key, rx_key):
        self.tx, self.rx = ChaCha20Poly1305(tx_key), ChaCha20Poly1305(rx_key)

    def send(self, data):
        if self.tx:
            out = b""
            for i in range(0, len(data), 1024):
                part = data[i:i + 1024]
                size = struct.pack("<H", len(part))
                out += size + self.tx.encrypt(struct.pack("<4xQ", self.txn), part, size)
                self.txn += 1
            data = out
        self.sock.sendall(data)

    def _fill(self):
        data = self.sock.recv(65536)
        if not data:
            raise EOFError
        if not self.rx:
            self.plain += data
            return
        self.raw += data
        while len(self.raw) >= 2:
            size = struct.unpack("<H", self.raw[:2])[0]
            if len(self.raw) < size + 18:
                break
            self.plain += self.rx.decrypt(struct.pack("<4xQ", self.rxn), self.raw[2:size + 18], self.raw[:2])
            self.rxn += 1
            self.raw = self.raw[size + 18:]

    def message(self):
        """Read one message: (first line, headers in lower case, body)."""
        while b"\r\n\r\n" not in self.plain:
            self._fill()
        head, self.plain = self.plain.split(b"\r\n\r\n", 1)
        first, *lines = head.decode("utf-8", "replace").split("\r\n")
        headers = {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in lines)}
        size = int(headers.get("content-length", 0))
        while len(self.plain) < size:
            self._fill()
        body, self.plain = self.plain[:size], self.plain[size:]
        return first, headers, body

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


class Session:
    """connect() -> setup() -> start(); then audio goes to (host, data_port) encrypted with `key`."""

    def __init__(self, host, port=7000, name=None):
        self.host, self.port, self.name = host, port, name or host
        self.id = random.getrandbits(31) | 1
        self.key = os.urandom(32)
        self.lock = threading.Lock()
        self.cseq = 0
        self.closed = threading.Event()
        self.end_reason = None
        self.dropped = False  # the HomePod itself closed the connection
        self.chan = self.events = None
        self.clock_id = self.render_ms = None
        self.data_port = self.control_port = None
        self.info = {}

    # -- requests --

    def request(self, method, uri=None, body=b"", ctype=None, headers=None, ok=True):
        uri = uri or f"rtsp://{self.local_ip}/{self.id}"
        if isinstance(body, dict):
            body, ctype = plistlib.dumps(body, fmt=plistlib.FMT_BINARY), PLIST
        with self.lock:
            lines = [f"{method} {uri} RTSP/1.0", f"CSeq: {self.cseq}", "User-Agent: AirPlay/690.7.1",
                     f"DACP-ID: {self.id:016X}", f"Active-Remote: {self.id}", f"Client-Instance: {self.id:016X}"]
            self.cseq += 1
            lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
            if ctype:
                lines.append(f"Content-Type: {ctype}")
            lines.append(f"Content-Length: {len(body)}")
            self.chan.send("\r\n".join(lines).encode() + b"\r\n\r\n" + body)
            first, _, reply = self.chan.message()
        code = int(first.split()[1])
        log.debug("%s: %s %s -> %d", self.name, method, uri, code)
        if ok and code != 200:
            raise HomePodError(f"{self.name} refused {method} (code {code}).")
        if reply.startswith(b"bplist"):
            reply = plistlib.loads(reply)
        return code, reply

    # -- handshake --

    def connect(self):
        self._dial()
        self._pair()

    def _dial(self):
        try:
            sock = socket.create_connection((self.host, self.port), 5)
        except OSError as e:
            raise HomePodError(f"Cannot reach {self.name} at {self.host}: {e}") from e
        sock.settimeout(8)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.local_ip = sock.getsockname()[0]
        self.chan = Channel(sock)
        code, info = self.request("GET", "/info", ok=False)
        self.info = info if isinstance(info, dict) else {}

    def _pair(self):
        hkp = {"X-Apple-HKP": 4}
        code, reply = self.request("POST", "/pair-setup", tlv((0, b"\0"), (6, b"\1"), (0x13, b"\x10")),
                                   "application/octet-stream", hkp, ok=False)
        if code in (403, 470):
            raise AccessDenied(
                f"{self.name} only accepts people in its Apple Home. On your iPhone open Home > ... > Home Settings > "
                "Speakers & TV and choose \"Anyone On the Same Network\".")
        first = untlv(reply) if code == 200 else {}
        if 2 not in first or 3 not in first:
            raise HomePodError(f"{self.name} did not start pairing (code {code}, error {first.get(7, b'').hex() or '-'}).")
        public, proof, shared, expected = srp_client(first[2], first[3])
        code, reply = self.request("POST", "/pair-setup", tlv((6, b"\3"), (3, public), (4, proof)),
                                   "application/octet-stream", hkp, ok=False)
        if code != 200 or untlv(reply).get(4) != expected:
            raise HomePodError(f"{self.name} did not accept the pairing (code {code}).")
        self.shared = shared
        self.chan.encrypt(hkdf("Control-Salt", "Control-Write-Encryption-Key", shared),
                          hkdf("Control-Salt", "Control-Read-Encryption-Key", shared))

    def setup(self, latency_ms, control_port, clock_id=None, group=None):
        """Negotiate the stream. clock_id is set when this PC is the clock master (stereo pair)."""
        session_uuid = str(uuid.uuid4()).upper()
        peer = {"ID": session_uuid, "Addresses": [self.local_ip], "SupportsClockPortMatchingOverride": clock_id is None}
        body = {
            "deviceID": DEVICE_ID, "macAddress": DEVICE_ID, "sessionUUID": session_uuid,
            "timingProtocol": "PTP", "timingPeerInfo": peer,
            "isMultiSelectAirPlay": True, "groupContainsGroupLeader": False, "senderSupportsRelay": False,
            "statsCollectionEnabled": False, "model": "iPhone14,3", "name": "Windows PC",
            "osName": "iPhone OS", "osVersion": "16.5", "osBuildVersion": "20F66", "sourceVersion": "690.7.1",
        }
        if clock_id is not None:
            peer.update(DeviceType=0, ClockID=struct.unpack(">q", struct.pack(">Q", clock_id))[0])
            body["timingPeerList"] = [peer]
        if group:
            body["groupUUID"] = group
        _, reply = self.request("SETUP", body=body)
        remote_clock = reply.get("timingPeerInfo", {}).get("ClockID")
        self.clock_id = None if remote_clock is None else remote_clock & 0xFFFFFFFFFFFFFFFF
        self._open_events(reply.get("eventPort"))

        frames = latency_ms * RATE // 1000
        _, reply = self.request("SETUP", body={"streams": [{
            "type": 0x60, "audioFormat": 0x40000, "ct": 2, "sr": RATE, "spf": SPF,  # ALAC 44.1 kHz / 16 bit / stereo
            "audioMode": "default", "isMedia": True, "supportsDynamicStreamID": False,
            "latencyMin": min(frames, 11025), "latencyMax": max(frames, 88200),
            "controlPort": control_port, "shk": self.key, "streamConnectionID": self.id}]})
        stream = reply["streams"][0]
        self.data_port, self.control_port = stream["dataPort"], stream["controlPort"]
        self.render_ms = stream.get("arrivalToRenderLatencyMs")
        log.info("%s: stream ready, HomePod needs %s ms to render; %s", self.name, self.render_ms,
                 {k: v for k, v in stream.items() if k not in ("dataPort", "controlPort")})

    def _open_events(self, port):
        if not port:
            return
        sock = socket.create_connection((self.host, port), 5)
        sock.settimeout(None)
        self.events = Channel(sock)
        # The HomePod is the "client" here, so the directions are swapped.
        self.events.encrypt(hkdf("Events-Salt", "Events-Read-Encryption-Key", self.shared),
                            hkdf("Events-Salt", "Events-Write-Encryption-Key", self.shared))
        threading.Thread(target=self._event_loop, name="events", daemon=True).start()

    def _event_loop(self):
        try:
            while True:
                first, headers, body = self.events.message()
                log.debug("%s event: %s (%d bytes)", self.name, first, len(body))
                cseq = f"CSeq: {headers['cseq']}\r\n" if "cseq" in headers else ""
                self.events.send(f"RTSP/1.0 200 OK\r\nServer: AirTunes/550.10\r\n{cseq}\r\n".encode())
        except (OSError, EOFError, InvalidTag, ValueError) as e:
            log.debug("%s: event channel ended: %r", self.name, e)

    def start(self, seq, rtptime, volume=None):
        self.request("RECORD")
        self.request("FLUSH", headers={"RTP-Info": f"seq={seq};rtptime={rtptime}"}, ok=False)
        if volume is not None:
            self.set_volume(volume)
        threading.Thread(target=self._keep_alive, name="feedback", daemon=True).start()

    def _keep_alive(self):
        while not self.closed.wait(FEEDBACK_EVERY):
            try:
                self.request("POST", "/feedback", ok=False)
            except EOFError:
                self._ended("the HomePod closed the connection", dropped=True)
            except (OSError, InvalidTag, ValueError) as e:
                self._ended(f"connection lost ({e})")

    def _ended(self, reason, dropped=False):
        if not self.closed.is_set():
            self.end_reason, self.dropped = reason, dropped
            self.closed.set()

    def set_volume(self, percent):
        db = -144.0 if percent <= 0 else -30.0 + 0.3 * min(percent, 100)
        self.request("SET_PARAMETER", body=f"volume: {db}\r\n".encode(), ctype="text/parameters", ok=False)

    def close(self):
        already = self.closed.is_set()
        self.closed.set()
        if self.chan and not already:
            try:
                self.chan.sock.settimeout(2)
                self.request("TEARDOWN", ok=False)
            except (OSError, EOFError, InvalidTag, ValueError):
                pass
        for channel in (self.events, self.chan):
            if channel:
                channel.close()


def in_use(host, port=7000):
    """True while some device plays on this HomePod (for a pair: ask its leader)."""
    s = Session(host, port)
    try:
        s._dial()
        return bool(s.info.get("statusFlags", 0) & 1 << 17)
    except (HomePodError, OSError, EOFError, ValueError):
        return False
    finally:
        if s.chan:
            s.chan.close()
