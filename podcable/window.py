"""The app window and the tray icon."""
import ctypes
import logging
import sys
import threading
import winreg
from pathlib import Path

from .clock import now_ns

log = logging.getLogger("homepod")

NAME = "Podcable"
ICON = Path(__file__).with_name("icon.ico")
LATENCIES = {100: "100 ms, lowest", 120: "120 ms, low", 150: "150 ms", 200: "200 ms, balanced", 250: "250 ms", 500: "500 ms, weak Wi-Fi"}
QUIET_NS = 5_000_000_000
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def describe(player):
    """(headline, detail) for the player's state, in plain words."""
    where = player.where.short if player.where else "HomePod"
    match player.phase:
        case "on":
            both = "Connected to both speakers." if len(player.where.members) > 1 else "Connected."
            stream = player.stream
            if stream and now_ns() - stream.heard > QUIET_NS:
                if "homepod" in (player.source or "").lower():
                    return f"Connected to {where}.", "Nothing is playing on the HomePod output. Choose it in the Windows sound menu."
                return f"Connected to {where}.", "Nothing is playing on your PC right now."
            return f"Your PC is playing on {where}.", both
        case "off":
            return "HomePod playback is off.", "Your PC is not using the speakers."
        case "looking":
            return "Looking for your HomePod.", "Check that it has power and is on the same Wi-Fi as this PC."
        case "taken":
            return f"{where} is playing something else.", "Another device is using it. Switch it on below to take it back."
        case "bad":
            return f"Can't connect to {where}.", f"{player.detail} Trying again."
    return f"Connecting to {where}.", "This takes a few seconds."


def tray_state(player):
    return {"on": "Connected", "connecting": "Connecting", "looking": "Connecting", "off": "Off"}.get(player.phase, "Not connected")


def picture(state):
    """Tray icon: green dot, amber ring, or grey with a cross (with a bar when switched off)."""
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (256, 256))
    draw = ImageDraw.Draw(image)
    live = state in ("Connected", "Connecting")
    draw.ellipse((8, 8, 248, 248), fill="#f0f1ef" if live else "#8a9092")
    if state == "Connected":
        draw.ellipse((68, 68, 188, 188), fill="#157a5a")
    elif state == "Connecting":
        draw.ellipse((68, 68, 188, 188), outline="#b87410", width=30)
    elif state == "Off":
        draw.rounded_rectangle((72, 114, 184, 142), 14, fill="#191b1c")
    else:
        for a, b in (((84, 84), (172, 172)), ((172, 84), (84, 172))):
            draw.line((*a, *b), fill="#191b1c", width=28)
    return image.resize((64, 64), Image.Resampling.LANCZOS)


def starts_with_windows(value=None):
    """Read, or with True/False change, whether the app starts in the tray at sign-in."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
            if value:
                program = f'"{sys.executable}"' if getattr(sys, "frozen", False) else (
                    f'"{Path(sys.executable).with_name("pythonw.exe")}" -m podcable')
                winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, f"{program} --tray")
            elif value is False:
                winreg.DeleteValue(key, NAME)
            winreg.QueryValueEx(key, NAME)
            return True
    except FileNotFoundError:
        return False
    except PermissionError:
        log.warning("Windows does not let this copy change what starts at sign-in; run the installed one")
        return False


class Api:
    """What the page may call. Every value from it is checked here."""

    def __init__(self, player):
        self._player = player
        self._login = starts_with_windows()

    def state(self):
        p = self._player
        s = p.settings
        targets = p.finder.targets()
        chosen = next((t for t in targets if s["speaker"] in t), None)
        if s["speaker"] is None:  # the player takes the first one it finds
            chosen = p.where or next(iter(targets), None)
        speakers = [[t.members[0][2], t.name.replace(" (stereo pair)", ", stereo pair")] for t in targets]
        current = chosen.members[0][2] if chosen else ""
        if current not in [k for k, _ in speakers]:
            speakers.insert(0, [current, "Not found"])
        latencies = dict(LATENCIES)
        latencies.setdefault(s["latency_ms"], f"{s['latency_ms']} ms")
        headline, detail = describe(p)
        return {"phase": p.phase, "headline": headline, "detail": detail, "on": s["on"], "login": self._login,
                "speaker": current, "speakers": speakers, "latency": s["latency_ms"], "latencies": sorted(latencies.items()),
                "volume": s["volume"] if p.phase == "on" else None}

    def change(self, key, value):
        p = self._player
        if key == "on":
            p.set(on=bool(value))
        elif key == "volume":
            p.set(volume=max(0, min(100, int(value))))
        elif key == "latency" and int(value) in LATENCIES:
            p.set(latency_ms=int(value))
        elif key == "speaker" and any(value in t for t in p.finder.targets()):
            p.set(speaker=value, on=True)
        elif key == "login":
            self._login = starts_with_windows(bool(value))


def run(player, hidden, reopen, storage):
    """Show the window and tray until Quit. `reopen` waits for the app being started a second time."""
    import pystray
    import webview
    from pystray import Menu, MenuItem as Item
    from pystray._util import win32

    # Only needed by apps that run as administrator, and Windows refuses it to low-integrity processes.
    win32.ChangeWindowMessageFilterEx = lambda *_: None
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Podcable")

    page = Path(__file__).with_name("window.html").read_text("utf-8")
    window = webview.create_window(NAME, html=page, js_api=Api(player), width=384, height=600, resizable=False, hidden=hidden,
                                   background_color="#1b1d1e" if dark() else "#f7f7f5")
    leaving = threading.Event()

    def show(*_):
        window.show()
        window.restore()

    def closing():
        if not leaving.is_set():
            window.hide()
            return False
        return True

    def leave(*_):
        leaving.set()
        icon.stop()
        window.destroy()

    def when_windows_ends():
        """Windows may close the app at sign-out: do not hold that up, and take the HomePod output away in time."""
        def allow(_, args):
            args.Cancel = args.Cancel and str(args.CloseReason) != "WindowsShutDown"

        def closed(_, args):
            if str(args.CloseReason) == "WindowsShutDown":
                player.close()

        window.native.FormClosing += allow
        window.native.FormClosed += closed

    window.events.closing += closing
    window.events.before_show += when_windows_ends
    window.events.shown += lambda: dark_title(NAME)
    icon = pystray.Icon("podcable", picture("Connecting"), NAME, Menu(
        Item(lambda _: tray_state(player), None, enabled=False),
        Item("Open", show, default=True),
        Item("Play on HomePod", lambda: player.set(on=not player.settings["on"]), checked=lambda _: player.settings["on"]),
        Item("Quit", leave)))
    icon._message_handlers[0x11] = lambda *_: True  # WM_QUERYENDSESSION: the library says no, which holds up shutting down

    def refresh():
        state = tray_state(player)
        icon.icon = picture(state)
        icon.title = f"{NAME}: {state}" + (f", {player.where.short}" if state == "Connected" else "")
        icon.update_menu()

    def ready(icon):
        icon.visible = True
        player.on_change = refresh
        refresh()

    def watch():
        while not leaving.is_set():
            if reopen(500):
                show()

    icon.run_detached(setup=ready)
    threading.Thread(target=watch, name="reopen", daemon=True).start()
    webview.start(icon=str(ICON), private_mode=False, storage_path=str(storage))  # the user's temp folder may be off limits


def dark():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def dark_title(title):
    """Match the title bar to the page (DWMWA_USE_IMMERSIVE_DARK_MODE)."""
    user32 = ctypes.windll.user32
    user32.FindWindowW.restype = ctypes.c_void_p
    handle = user32.FindWindowW(None, title)
    if handle:
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(handle), 20, ctypes.byref(ctypes.c_int(dark())), 4)
