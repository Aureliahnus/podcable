"""Draws the app icon: a round speaker from above with its light on. Run: uv run python design/make_icon.py"""
from pathlib import Path

from PIL import Image, ImageDraw

image = Image.new("RGBA", (1024, 1024))
draw = ImageDraw.Draw(image)
for box, colour in ((24, "#d9dcda"), (56, "#2b2e30"), (232, "#141617"), (352, "#4fc79b")):
    draw.ellipse((box, box, 1024 - box, 1024 - box), fill=colour)
sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
image.resize((256, 256), Image.Resampling.LANCZOS).save(
    Path(__file__).parent.parent / "podcable" / "icon.ico", sizes=[(s, s) for s in sizes])
