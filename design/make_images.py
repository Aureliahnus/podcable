"""Renders the README images from the app's real window page with sample states. Needs Chrome.
Run: uv run python design/make_images.py"""
import html
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).parent.parent
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
DARK_QUERY = "(prefers-color-scheme:dark)"
ICON = """<svg viewBox="0 0 64 64"><circle cx="32" cy="32" r="30.5" fill="#d9dcda"/><circle cx="32" cy="32" r="28.5" fill="#2b2e30"/>
<circle cx="32" cy="32" r="17.5" fill="#141617"/><circle cx="32" cy="32" r="10" fill="#4fc79b"/></svg>"""
PLAYING = {"phase": "on", "headline": "Your PC is playing on Living Room.", "detail": "Connected to both speakers.",
           "on": True, "login": True, "speaker": "a", "speakers": [["a", "Living Room, stereo pair"]], "latency": 200,
           "latencies": [[200, "200 ms, balanced"]], "volume": 45}
OFF = PLAYING | {"phase": "off", "headline": "HomePod playback is off.", "detail": "Your PC is not using the speakers.",
                 "on": False, "volume": None}
TAKEN = OFF | {"phase": "taken", "headline": "Living Room is playing something else.",
               "detail": "Another device is using it. Switch it on below to take it back."}
STYLE = """*{box-sizing:border-box;margin:0}body{width:1280px;height:640px;overflow:hidden;position:relative;
font-family:"Segoe UI Variable Display","Segoe UI",sans-serif;background:var(--bg);color:var(--ink)}
.window{width:384px;border-radius:9px;overflow:hidden;background:var(--win);box-shadow:0 0 0 1px var(--edge),0 24px 60px #0004}
.bar{height:32px;display:flex;align-items:center;gap:8px;padding-left:10px;font:12px "Segoe UI"}.bar svg{width:16px}
.bar i{margin-left:auto;margin-right:16px;font:10px "Segoe Fluent Icons","Segoe MDL2 Assets";letter-spacing:26px;margin-right:-10px}
iframe{display:block;border:0;width:384px;height:562px}"""
COLOURS = {False: "--bg:#e6e9e6;--ink:#191b1c;--soft:#4c5254;--win:#f7f7f5;--edge:#0002;--live:#157a5a",
           True: "--bg:#101213;--ink:#f0f1ef;--soft:#a6acad;--win:#1b1d1e;--edge:#fff2;--live:#4fc79b"}


def window(state, dark):
    page = (ROOT / "podcable" / "window.html").read_text("utf-8").replace(DARK_QUERY, "all" if dark else "not all")
    page = page.replace("color-scheme:light dark", f"color-scheme:{'dark' if dark else 'light'}")
    page = page.replace("</script>", f"window.pywebview={{api:{{state:async()=>({json.dumps(state)})}}}};refresh()</script>")
    return (f'<div class="window"><div class="bar">{ICON}Podcable<i>&#xE921;&#xE922;&#xE8BB;</i></div>'
            f'<iframe srcdoc="{html.escape(page)}"></iframe></div>')


def render(name, body, dark):
    page = f'<!doctype html><meta charset="utf-8"><style>:root{{{COLOURS[dark]}}}{STYLE}</style>{body}'
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        source = Path(tmp) / "page.html"
        source.write_text(page, "utf-8")
        subprocess.run([CHROME, "--headless=new", f"--user-data-dir={tmp}/profile", "--window-size=1280,640", "--hide-scrollbars",
                        "--force-device-scale-factor=2", "--virtual-time-budget=2000",
                        f"--screenshot={ROOT / 'docs' / 'images' / name}", source.as_uri()], check=True, capture_output=True)


for dark in (False, True):
    render(f"banner-{'dark' if dark else 'light'}.png", f"""<style>
    .mark{{position:absolute;left:72px;top:64px;display:flex;align-items:center;gap:14px;font-size:30px;font-weight:600}}.mark svg{{width:44px}}
    h1{{position:absolute;left:72px;top:196px;width:640px;font-size:76px;line-height:1.02;letter-spacing:-.025em;font-weight:600}}
    p{{position:absolute;left:72px;bottom:64px;width:560px;font-size:25px;line-height:1.4;color:var(--soft)}}
    .window{{position:absolute;right:80px;top:23px}}</style>
    <div class="mark">{ICON}Podcable</div><h1>Hear your whole PC on your HomePod.</h1>
    <p>A free Windows app that plays every sound over AirPlay&nbsp;2, on one HomePod or a stereo pair.</p>
    {window(PLAYING, dark)}""", dark)
render("states.png", '<style>body{display:flex;justify-content:center;align-items:center;gap:32px}</style>'
       + "".join(window(s, True) for s in (PLAYING, TAKEN, OFF)), True)
