from types import SimpleNamespace

import pytest

from podcable import window
from podcable.clock import now_ns
from podcable.find import Target
from podcable.player import Player

PAIR = Target("Bedroom (stereo pair)", (("10.0.0.1", "Bedroom", "a"), ("10.0.0.2", "Bedroom (2)", "b")), "T")
DESK = Target("Desk", (("10.0.0.3", "Desk", "c"),))


@pytest.fixture
def player(monkeypatch):
    monkeypatch.setattr(window, "starts_with_windows", lambda value=None: bool(value))
    settings = {"speaker": None, "latency_ms": 200, "volume": 60, "source": None, "on": True}
    return SimpleNamespace(settings=settings, set=lambda **kw: settings.update(kw), phase="on", where=PAIR, detail="", source="Speakers",
                           stream=SimpleNamespace(heard=now_ns()), finder=SimpleNamespace(targets=lambda: [PAIR, DESK]))


def test_every_state_has_its_words_and_icon(player):
    seen = {}
    for phase in ("on", "off", "looking", "connecting", "taken", "bad"):
        player.phase, player.detail = phase, "The connection dropped."
        headline, detail = window.describe(player)
        assert headline.endswith(".") and len(headline) <= 48 and detail
        seen[phase] = (headline, window.tray_state(player))
        assert window.picture(seen[phase][1]).size == (64, 64)
    assert seen["on"] == ("Your PC is playing on Bedroom.", "Connected")
    assert seen["bad"] == ("Can't connect to Bedroom.", "Not connected")
    assert [seen[p][1] for p in ("off", "looking", "taken")] == ["Off", "Connecting", "Not connected"]


def test_silence_is_not_called_playing(player):
    player.stream.heard = now_ns() - 6_000_000_000
    assert window.describe(player) == ("Connected to Bedroom.", "Nothing is playing on your PC right now.")
    player.source = "HomePod (VB-Audio Virtual Cable"
    assert "Choose it in the Windows sound menu" in window.describe(player)[1]


def test_page_state(player):
    s = window.Api(player).state()
    assert (s["speaker"], s["volume"], s["latency"]) == ("a", 60, 200)
    assert s["speakers"] == [["a", "Bedroom, stereo pair"], ["c", "Desk"]]
    player.phase, player.where = "off", None  # off since the start: name the speaker it would take
    assert window.Api(player).state()["speaker"] == "a"
    player.settings["speaker"] = "gone"
    player.phase = "looking"
    s = window.Api(player).state()
    assert s["speakers"][0] == ["", "Not found"] and s["volume"] is None


def test_page_can_only_make_valid_changes(player):
    api = window.Api(player)
    api.change("speaker", "b")  # the second half still means the pair
    assert player.settings["speaker"] == "b" and api.state()["speaker"] == "a"
    api.change("latency", "120")
    api.change("volume", 250)
    api.change("on", False)
    assert (player.settings["latency_ms"], player.settings["volume"], player.settings["on"]) == (120, 100, False)
    for key, value in (("latency", 7), ("speaker", "nobody"), ("source", "x")):
        before = dict(player.settings)
        api.change(key, value)
        assert player.settings == before
    api.change("login", True)
    assert api.state()["login"] is True


def test_windows_and_homepod_share_one_volume():
    class Windows:
        level = 100
        get = lambda self: self.level
        set = lambda self, percent: setattr(self, "level", percent)

    keys, sent = Windows(), []
    p = SimpleNamespace(settings={"volume": 40}, windows_volume=100)
    p.set = lambda volume: (sent.append(volume), p.settings.update(volume=volume))

    def after(level=None, homepod=None):
        keys.level = keys.level if level is None else level
        p.settings["volume"] = p.settings["volume"] if homepod is None else homepod
        Player._follow_volume(p, keys)
        return keys.level, p.settings["volume"], sent

    assert after() == (40, 40, [])  # connecting: a loud Windows level never reaches the HomePod
    assert after(level=42) == (42, 42, [42])  # a key
    assert after(homepod=20) == (20, 20, [42])  # the slider, an iPhone or the HomePod itself
    assert after(level=0) == (0, 0, [42, 0])  # mute
    p.settings["volume"] = None  # not known: leave both alone
    assert after() == (0, None, [42, 0])


def test_start_with_windows_runs_the_installed_exe(monkeypatch):
    class Key:
        __enter__ = lambda self: self
        __exit__ = lambda *_: None

    written = []
    monkeypatch.setattr(window.winreg, "OpenKey", lambda *_: Key())
    monkeypatch.setattr(window.winreg, "SetValueEx", lambda *a: written.append(a[-1]))
    monkeypatch.setattr(window.winreg, "QueryValueEx", lambda *_: None)
    monkeypatch.setattr(window.sys, "executable", r"C:\Apps\Podcable\Podcable.exe")
    monkeypatch.setattr(window.sys, "frozen", True, raising=False)
    assert window.starts_with_windows(True)
    assert written == [r'"C:\Apps\Podcable\Podcable.exe" --tray']
