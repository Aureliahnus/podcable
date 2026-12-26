import numpy as np
import pytest

from podcable.audio import RATE, Resampler, downmix, mix, pick, slip, to_int16
from podcable.stream import alac


def tone(freq, rate, seconds=1.0):
    y = np.sin(2 * np.pi * freq * np.arange(int(rate * seconds)) / rate).astype(np.float32) * 0.5
    return np.stack((y, y), 1)


def run(rate, x):
    r = Resampler(rate)
    rng = np.random.default_rng(1)
    out, i = [], 0
    while i < len(x):  # uneven blocks, as Windows delivers them
        n = int(rng.integers(1, rate // 50))
        out.append(r(x[i:i + n]))
        i += n
    return np.concatenate(out)


@pytest.mark.parametrize("rate", [48000, 88200, 96000, 192000])
@pytest.mark.parametrize("freq", [100, 1000, 15000])
def test_resampler_keeps_tones(rate, freq):
    y = run(rate, tone(freq, rate))[:, 0]
    assert abs(len(y) - RATE) <= RATE * 0.001 + 2  # under 1 ms held back
    n = np.arange(len(y))[500:-500]
    basis = np.stack((np.sin(2 * np.pi * freq * n / RATE), np.cos(2 * np.pi * freq * n / RATE)), 1)
    fit, *_ = np.linalg.lstsq(basis, y[500:-500], rcond=None)
    error = y[500:-500] - basis @ fit
    assert abs(np.hypot(*fit) - 0.5) < 0.001
    assert np.sqrt(np.mean(error**2)) < 0.5 * 0.0001


def test_resampler_removes_ultrasound():
    y = run(96000, tone(30000, 96000))
    assert np.abs(y[500:-500]).max() < 0.5 * 10 ** (-85 / 20)


def test_16_bit_audio_survives_float_and_alac_exactly():
    pcm = np.random.default_rng(2).integers(-32768, 32768, (352, 2)).astype(np.int16)
    assert (to_int16(downmix(pcm.astype(np.float32) / 32768)) == pcm).all()
    packet = alac(pcm)
    assert len(packet) == 1412
    bits = int.from_bytes(packet, "big") >> 6  # drop padding
    assert bits & 7 == 7
    samples = (bits >> 3) & ((1 << 352 * 32) - 1)
    assert bits >> (3 + 352 * 32) == 1 << 20 | 1
    assert (np.frombuffer(samples.to_bytes(1408, "big"), ">i2").reshape(-1, 2) == pcm).all()


def test_silent_surround_channels_change_nothing():
    x = np.zeros((10, 8), np.float32)
    x[:, 0], x[:, 1] = 0.25, -0.5
    assert (downmix(x) == x[:, :2]).all()
    x[:, 2] = 0.1
    assert np.allclose(downmix(x)[:, 0], 0.25 + 0.07071)


@pytest.mark.parametrize("step", [-1, 1])
def test_slip_changes_length_smoothly(step):
    block = to_int16(tone(1000, RATE, 0.01))
    out = slip(block, step)
    assert len(out) == len(block) + step
    assert np.abs(np.diff(out[:, 0].astype(int))).max() <= np.abs(np.diff(block[:, 0].astype(int))).max() * 1.02 + 2
    assert (out[0] == block[0]).all() and (out[-1] == block[-1]).all()


class Fake:
    def __init__(self, held, last):
        self.held, self.last = np.asarray(held, np.float32), last


def test_mix_passes_one_output_and_sums_several():
    x = np.random.default_rng(3).random((441, 2)).astype(np.float32)
    assert (mix([Fake(x, 1.0), Fake(np.zeros((0, 2)), 0.0)], 1.0) == x).all()
    a, b = Fake(x, 1.0), Fake(x[:400], 1.0)
    assert (mix([a, b], 1.0) == x[:400] * 2).all()
    assert len(a.held) == 41 and len(b.held) == 0
    assert len(mix([a, b], 2.0)) == 41  # both stopped: the rest is flushed


def test_which_outputs_are_captured():
    names = ["SteelSeries Sonar - Gaming (S)", "SteelSeries Sonar - Media (S)", "SteelSeries Sonar - Microphone (S)", "Speakers (R)"]

    class Api:
        def __init__(self, *more):
            self.names = [*names, *more]

        def get_loopback_device_info_generator(self):
            return ({"name": n + " [Loopback]"} for n in self.names)

        def get_default_wasapi_loopback(self):
            return {"name": names[self.default] + " [Loopback]"}

    def picked(api, name=None, default=0):
        api.default = default
        return [d["name"].removesuffix(" [Loopback]") for d in pick(api, name)]

    assert picked(Api()) == names[:2]  # Sonar: all its inputs, not the microphone
    assert picked(Api(), default=3) == ["Speakers (R)"]
    assert picked(Api(), "media") == [names[1]]
    assert picked(Api("HomePod (Cable)")) == ["HomePod (Cable)"]
    own = "HomePod (VB-Audio Virtual Cable)"
    assert picked(Api("HomePod (Realtek)", own)) == [own]
