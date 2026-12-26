# Contributing

Bug reports, test results from other HomePod models and small fixes are all welcome. For a bigger change, open an issue first.

## Run from source

Install [uv](https://docs.astral.sh/uv/), then:

```powershell
uv run python -m podcable             # the app
uv run python -m podcable --list      # speakers and Windows outputs
uv run python -m podcable --console --latency 100
uv run pytest                         # about 30 s, needs no HomePod
```

The tests run the whole sender against simulated HomePods, single and paired. Quit Podcable first: both use UDP ports 319 and 320.

The HomePod output belongs to the installed app. To work on it from source, install VB-CABLE and create an empty file `homepod-output` next to `.venv`.

## Build the installer

```powershell
winget install JRSoftware.InnoSetup
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

This makes `dist\Podcable-Setup.exe`. `design/make_images.py` renders the README images from the real window page.

## Release

Set the version in `pyproject.toml`, run `uv lock`, commit, and push a tag such as `v1.0.1`. GitHub Actions tests it, builds the installer and publishes the release.

## Map of the code

| File in `podcable/` | Does |
|---|---|
| `audio.py` | Windows loopback capture, mixing, conversion to 44.1 kHz |
| `stream.py` | Packets, timing, resends, clock drift |
| `clock.py` | PTP: follows a single HomePod, leads a stereo pair |
| `ap2.py` | Pairing, encryption, session control |
| `output.py` | The HomePod entry in the Windows output list (VB-CABLE, renamed and shown while connected) |
| `wifi.py` | Holds back Windows Wi-Fi scans while playing |
| `find.py`, `player.py` | Discovery, reconnecting, states |
| `window.py`, `window.html` | The window and the tray icon |

Keep it small: no new dependency for a few lines, and a test for anything that can go wrong quietly.
