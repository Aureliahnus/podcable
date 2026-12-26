"""The app (default) or a console run: python -m podcable [--tray] [--console] [--list]"""
import argparse
import ctypes
import logging
import logging.handlers
import os
import subprocess
import sys
import time
from pathlib import Path

def signal():
    """The event that asks the running app to show its window, and whether an app is already running."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateEventW.restype = ctypes.c_void_p
    event = kernel32.CreateEventW(None, False, False, "podcable-open")
    running = ctypes.get_last_error() == 183
    return (lambda: kernel32.SetEvent(ctypes.c_void_p(event)),
            lambda ms: kernel32.WaitForSingleObject(ctypes.c_void_p(event), ms) == 0, running)


def main():
    ap = argparse.ArgumentParser(prog="podcable", description="Play this PC's sound on a HomePod.")
    ap.add_argument("--tray", action="store_true", help="start in the tray without opening the window")
    ap.add_argument("--console", action="store_true", help="run without a tray icon, until Ctrl+C")
    ap.add_argument("--list", action="store_true", help="show the speakers and Windows outputs, then exit")
    ap.add_argument("--latency", type=int, metavar="MS", help="delay for this run (75 to 2000)")
    ap.add_argument("--volume", type=int, metavar="PERCENT", help="speaker volume for this run")
    ap.add_argument("--seconds", type=float, help="stop after this long (console)")
    ap.add_argument("--output", choices=("hide", "release"), help=argparse.SUPPRESS)  # for the installer
    args = ap.parse_args()
    if args.output:
        from .output import offer, release
        return offer(False) if args.output == "hide" else release()
    if args.latency and not 75 <= args.latency <= 2000:
        ap.error("--latency must be between 75 and 2000")

    if Path(sys.executable).name.lower() == "pythonw.exe":
        # Windows Firewall rules belong to python.exe, so run that one, hidden.
        subprocess.Popen([str(Path(sys.executable).with_name("python.exe")), "-m", "podcable", *sys.argv[1:]],
                         creationflags=subprocess.CREATE_NO_WINDOW)
        return

    from .audio import default_output, loopbacks, pa
    from .find import Finder
    from .player import DATA, Player, load

    if args.list:
        finder = Finder()
        time.sleep(3)
        for t in finder.targets():
            print("speaker:", t.name, *(m[0] for m in t.members))
        finder.close()
        api = pa.PyAudio()
        for name in sorted({d["name"].replace(" [Loopback]", "") for d in loopbacks(api)}):
            print("output: ", name)
        api.terminate()
        print("default:", default_output())
        return

    reopen, wait, running = signal()
    if running:
        if args.console:
            sys.exit("Podcable is already running. Quit it from its tray icon first.")
        return reopen()

    DATA.mkdir(exist_ok=True)
    handlers = [logging.handlers.RotatingFileHandler(DATA / "podcable.log", maxBytes=500_000, backupCount=1,
                                                     encoding="utf-8")]
    if args.console:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", handlers=handlers)

    settings = load()
    if args.latency:
        settings["latency_ms"] = args.latency
    if args.volume is not None:
        settings["volume"] = args.volume
    if args.console:
        settings["on"] = True
    player = Player(settings, save=not args.console)
    try:
        if args.console:
            end = time.monotonic() + (args.seconds or float("inf"))
            while time.monotonic() < end:
                time.sleep(0.2)
        else:
            from .window import run
            run(player, args.tray, wait, DATA / "webview")
    except KeyboardInterrupt:
        pass
    except Exception:
        logging.exception("the app stopped")  # it runs hidden, so the log is the only place to look
        player.close()
        os._exit(1)  # the tray library's own thread would keep a dead app running
    finally:
        player.close()


if __name__ == "__main__":
    main()
