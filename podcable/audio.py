"""What Windows is playing, as 44.1 kHz 16-bit stereo. A 44.1 kHz 16-bit source comes through bit for bit."""
import logging
import math
import threading
import time
from collections import deque

import numpy as np
import pyaudiowpatch as pa

from .output import DRIVER

log = logging.getLogger("homepod")

RATE = 44100
PLAYING = 0.025  # seconds without data after which an output counts as silent
MAX_HELD = RATE // 25


def downmix(x):
    """Any channel layout to stereo float. Channels 1 and 2 pass unchanged when the others are silent."""
    n = x.shape[1]
    if n == 1:
        return np.repeat(x, 2, axis=1)
    out = x[:, :2]
    if n >= 6 and x[:, 2:].any():  # FL FR FC LFE BL BR (SL SR)
        out = out + 0.7071 * x[:, 2:3] + 0.7071 * x[:, 4:6]
        if n >= 8:
            out = out + 0.7071 * x[:, 6:8]
    return out


def to_int16(x):
    return np.clip(np.rint(x * 32768.0), -32768, 32767).astype(np.int16)


def slip(block, step):
    """Lengthen (step=1) or shorten (step=-1) a block by one frame, blended over 3 ms so it cannot click."""
    if len(block) < 130:
        return block
    a = block.astype(np.float32)
    w = np.linspace(0, 1, 128, dtype=np.float32)[:, None]
    early, late = a[:128], a[1:129]
    blend = early * (1 - w) + late * w if step < 0 else late * (1 - w) + early * w
    head = blend if step < 0 else np.concatenate((a[:1], blend))
    return np.concatenate((np.rint(head).astype(np.int16), block[129:] if step < 0 else block[128:]))


class Resampler:
    """Streaming polyphase filter to 44.1 kHz: flat to 20 kHz, aliases 90 dB down, 0.7 ms delay (libraries hold back 14 ms)."""

    def __init__(self, rate):
        g = math.gcd(rate, RATE)
        self.up, self.down = RATE // g, rate // g
        half = self.half = math.ceil(0.00072 * rate)
        cutoff = min(1.0, RATE / rate)
        x = np.arange(1 - half, half + 1)[None, :] - np.arange(self.up)[:, None] / self.up
        taps = cutoff * np.sinc(cutoff * x) * np.i0(9.0 * np.sqrt(np.clip(1 - (x / half) ** 2, 0, None)))
        self.taps = (taps / taps.sum(axis=1, keepdims=True)).astype(np.float32)
        self.held = np.zeros((half - 1, 2), np.float32)
        self.pos = 0  # next output, in 1/up input frames after the first unplayed frame

    def __call__(self, x):
        x = np.concatenate((self.held, x))
        usable = len(x) - (2 * self.half - 1)
        count = max(0, (usable * self.up - self.pos + self.down - 1) // self.down)
        at = self.pos + np.arange(count) * self.down
        windows = np.lib.stride_tricks.sliding_window_view(x, 2 * self.half, axis=0)[at // self.up]
        out = np.einsum("ncj,nj->nc", windows, self.taps[at % self.up])
        self.pos += count * self.down
        used = min(self.pos // self.up, len(x) - self.half + 1)
        self.pos -= used * self.up
        self.held = x[used:]
        return out


def loopbacks(api):
    return list(api.get_loopback_device_info_generator())


def dedicated(names):
    """The output that is only for the HomePod: Podcable's own, else one the user named "HomePod"."""
    return next(iter(sorted((n for n in names if "homepod" in n.lower()), key=lambda n: DRIVER not in n)), None)


def pick(api, name=None):
    """Outputs to capture: the one whose name contains `name`, else the one for the HomePod, else the Windows default.

    An output named HomePod lets Windows and SteelSeries Sonar send sound here like to any other speaker. Without it,
    SteelSeries Sonar splits apps over several virtual outputs and then boosts and equalizes them for a headset, so all
    of its inputs are taken instead, before it touches the sound.
    """
    if name:
        found = [d for d in loopbacks(api) if name.lower() in d["name"].lower()][:1]
        if not found:
            raise LookupError(f"No Windows output matches \"{name}\".")
        return found
    own = dedicated(d["name"] for d in loopbacks(api))
    if own:
        return [d for d in loopbacks(api) if d["name"] == own][:1]
    default = api.get_default_wasapi_loopback()
    if "SteelSeries Sonar" not in default["name"]:
        return [default]
    sonar = {d["name"]: d for d in loopbacks(api) if "SteelSeries Sonar" in d["name"] and "Microphone" not in d["name"]}
    return list(sonar.values())


def label(device):
    return device["name"].replace(" [Loopback]", "")


class Output:
    """Loopback of one Windows output, converted to 44.1 kHz float stereo."""

    def __init__(self, api, device, ready):
        self.name = label(device)
        self.rate, self.channels = int(device["defaultSampleRate"]), device["maxInputChannels"]
        self.resampler = None if self.rate == RATE else Resampler(self.rate)
        self.queue = deque(maxlen=200)
        self.ready = ready
        self.held = np.zeros((0, 2), np.float32)
        self.last = 0.0
        self.stream = api.open(
            format=pa.paFloat32, channels=self.channels, rate=self.rate, input=True, input_device_index=device["index"],
            frames_per_buffer=self.rate // 100, stream_callback=self._on_audio)

    def _on_audio(self, data, _frames, _time, _status):
        self.queue.append(data)
        self.ready.set()
        return None, pa.paContinue

    def pull(self, now):
        parts = []
        while self.queue:
            parts.append(self.queue.popleft())
        if parts:
            x = downmix(np.frombuffer(b"".join(parts), np.float32).reshape(-1, self.channels))
            self.held = np.concatenate((self.held, self.resampler(x) if self.resampler else x))
            self.last = now


def mix(outputs, now):
    """Sum what the playing outputs have ready. A single playing output passes unchanged."""
    playing = [o for o in outputs if now - o.last <= PLAYING]
    # Wait for the slowest playing output; the rest of one that just stopped is still played.
    n = min(len(o.held) for o in playing) if playing else max((len(o.held) for o in outputs), default=0)
    total = np.zeros((n, 2), np.float32)
    for o in outputs:
        part, o.held = o.held[:n], o.held[n:]
        total[:len(part)] += part
        if len(o.held) > MAX_HELD:  # outputs on different clocks: the faster one skips now and then
            o.held = o.held[-MAX_HELD:]
    return total


class Capture:
    def __init__(self, name=None):
        self.api = pa.PyAudio()
        self.ready = threading.Event()
        self.outputs = []
        try:
            for device in pick(self.api, name):
                self.outputs.append(Output(self.api, device, self.ready))
        except Exception:
            self.close()
            raise
        for o in self.outputs:
            log.info("capturing %s (%d Hz, %d channels%s)", o.name, o.rate, o.channels, "" if o.resampler else ", unconverted")

    def alive(self):
        return all(o.stream.is_active() for o in self.outputs)

    def read(self):
        """Everything ready since the last call, as int16 stereo."""
        self.ready.clear()
        now = time.perf_counter()
        for o in self.outputs:
            o.pull(now)
        return to_int16(mix(self.outputs, now))

    def close(self):
        for o in self.outputs:
            o.stream.close()
        self.api.terminate()


def default_output():
    api = pa.PyAudio()
    try:
        return label(api.get_default_wasapi_loopback())
    finally:
        api.terminate()
