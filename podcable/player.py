"""Keeps the PC playing on the chosen HomePod: connects, watches, reconnects, follows changes."""
import ctypes
import json
import logging
import sys
import threading
import time
from pathlib import Path

from . import output
from .ap2 import HomePodError, in_use
from .audio import Capture, dedicated
from .find import Finder
from .stream import Stream
from .wifi import QuietWifi

log = logging.getLogger("homepod")

DATA = Path(sys.prefix).parent / "data"  # next to the app's .venv, or beside Podcable.exe when installed
SETTINGS = DATA / "settings.json"
DEFAULTS = {"speaker": None, "latency_ms": 200, "volume": None, "source": None, "on": True}


class TakenOver(Exception):
    pass


def load():
    try:
        saved = json.loads(SETTINGS.read_text("utf-8"))
        return DEFAULTS | {k: v for k, v in saved.items() if k in DEFAULTS}
    except (OSError, ValueError, AttributeError):
        return dict(DEFAULTS)


def output_in_use():
    """Name of the output audio.pick() would take (PortAudio only sees a change after a restart, so ask winmm)."""
    winmm = ctypes.windll.winmm

    def name(number):
        caps = ctypes.create_unicode_buffer(64)
        winmm.waveOutGetDevCapsW(ctypes.c_void_p(number), caps, 84)
        return caps[4:36].split("\0")[0]

    named = dedicated(map(name, range(winmm.waveOutGetNumDevs())))
    if named:
        return named
    number, flags = ctypes.c_uint(0), ctypes.c_uint(0)
    winmm.waveOutMessage.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    winmm.waveOutMessage(0xFFFFFFFF, 0x2015, ctypes.byref(number), ctypes.byref(flags))  # DRVM_MAPPER_PREFERRED_GET
    return name(number.value)


def choose(targets, speaker):
    """The saved speaker (alone or in its pair), or the first one when none was chosen."""
    if speaker is None:
        return targets[0] if targets else None
    return next((t for t in targets if speaker in t), None)


class Player:
    def __init__(self, settings=None, save=True, on_change=lambda: None):
        self.settings, self.save, self.on_change = settings or load(), save, on_change
        self.finder = Finder()
        self.status = "Starting"
        self.phase, self.where, self.detail = "connecting", None, ""  # what the window and the tray show
        self.stream = self.source = None
        self.wake, self.quit = threading.Event(), threading.Event()
        self.thread = threading.Thread(target=self._run, name="player", daemon=True)
        self.thread.start()

    def set(self, **changes):
        """Change settings; a running stream restarts, except for a volume change."""
        self.settings.update(changes)
        if self.save and set(changes) != {"volume"}:  # the HomePod remembers its own volume
            SETTINGS.write_text(json.dumps(self.settings | {"volume": None}, indent=1), "utf-8")
        stream = self.stream
        if set(changes) == {"volume"} and stream:
            try:
                for s in stream.speakers:
                    s.session.set_volume(changes["volume"])
            except (OSError, EOFError) as e:
                log.warning("volume not changed: %r", e)
            return
        self.wake.set()
        self.on_change()

    def _read_volume(self, stream):
        try:
            _, info = stream.speakers[0].session.request("GET", "/info", ok=False)
            self.settings["volume"] = round(max(0, min(100, (info["initialVolume"] + 30) / 0.3)))
        except (OSError, EOFError, ValueError, KeyError, TypeError) as e:
            log.debug("volume not read: %r", e)

    def _follow_volume(self, volume):
        """Pass a change of the Windows volume to the HomePod, and one made anywhere else to Windows."""
        now, wanted = volume.get(), self.settings["volume"]
        if now != self.windows_volume:
            self.set(volume=now)
        elif wanted is not None and wanted != now:
            volume.set(wanted)
            now = volume.get()
        self.windows_volume = now

    def _woken(self, volume):
        """Wait a second for a reason to stop playing, minding the volume keys meanwhile."""
        for _ in range(10):
            if self.wake.wait(0.1):
                return True
            if volume:
                self._follow_volume(volume)
        return False

    def close(self):
        self.quit.set()
        self.wake.set()
        self.thread.join(8)
        self.finder.close()

    def _say(self, text, phase, detail=""):
        if (text, phase) != (self.status, self.phase):
            log.info(text)
            self.status, self.phase, self.detail = text, phase, detail
            self.on_change()

    def _run(self):
        time.sleep(1.5)  # let the first speakers answer
        failures = 0
        while not self.quit.is_set():
            self.wake.clear()
            if not self.settings["on"]:
                output.offer(False)
                self._say("Off", "off")
                self.wake.wait()
                continue
            target = choose(self.finder.targets(), self.settings["speaker"])
            if not target:
                output.offer(False)
                self._say("Looking for a HomePod", "looking")
                self.wake.wait(2)
                continue
            started = time.monotonic()
            try:
                self._play(target)
                failures = 0
                continue
            except TakenOver as e:  # someone chose the speaker elsewhere: do not fight over it
                self.settings["on"] = False
                output.offer(False)
                self._say(str(e), "taken")
                self.wake.wait()
                continue
            except Exception as e:  # whatever went wrong, say it and try again
                log.debug("playing failed", exc_info=True)
                failures = 1 if time.monotonic() - started > 60 else failures + 1
                known = isinstance(e, (HomePodError, LookupError)) and str(e)
                self._say(f"{e or type(e).__name__} Trying again.", "bad", known or "The connection dropped.")
            self.wake.wait(min(30, 2 ** failures))
        output.offer(False)

    def _play(self, target):
        """Play until a setting, the output or the speaker set changes. Raises when the stream breaks."""
        self.where = target
        if self.phase != "bad":  # keep showing the reason while retrying
            self._say(f"Connecting to {target.name}", "connecting")
        output.offer(True)  # it stays through a reconnect, so the sound does not jump to the PC speakers
        self.source = output_in_use()
        wifi = QuietWifi()
        capture = stream = volume = None
        try:
            capture = Capture(self.settings["source"])
            stream = Stream(capture, [m[:2] for m in target.members], self.settings["latency_ms"], self.settings["volume"],
                            target.group)
            stream.open()
            self.stream = stream
            if self.settings["volume"] is None:
                self._read_volume(stream)
            self._say(f"Playing on {target.name}", "on")
            volume = output.volume()
            self.windows_volume = volume and volume.get()  # Windows takes over the HomePod's level, never the reverse
            reported = asked = time.monotonic()
            while not self._woken(volume):
                if stream.ended:
                    reason, dropped = stream.ended, stream.dropped
                    stream.close()
                    # A HomePod also hangs up when it restarts, updates or joins a pair; then it is free a moment later.
                    if dropped and not self.wake.wait(3) and in_use(target.members[0][0]):
                        raise TakenOver(f"{target.name} is playing from another device. Click to take it back.")
                    raise ConnectionError(f"Stream stopped: {reason}.")
                if not capture.alive() or not self.settings["source"] and output_in_use() != self.source:
                    log.info("the Windows output changed")
                    return
                now = choose(self.finder.targets(), target.members[0][2])
                if now and now.group != target.group:
                    log.info("the stereo pair changed")
                    return
                if time.monotonic() - asked > 5:  # the volume may be changed on the speaker or an iPhone
                    asked = time.monotonic()
                    self._read_volume(stream)
                if time.monotonic() - reported > 30:
                    reported = time.monotonic()
                    log.info("%s", stream.stats())
        finally:
            self.stream, self.settings["volume"] = None, None
            if volume:
                volume.close()
            if stream:
                stream.close()
            if capture:
                capture.close()
            wifi.close()
