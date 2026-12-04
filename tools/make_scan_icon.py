"""Generates assets/scan_button.png (transparent radar icon, 512x512).
Usage:  python tools/make_scan_icon.py            -> blue (default, matches your reference)
        python tools/make_scan_icon.py 224 53 111 -> pink to match the app palette
Needs:  pip install pillow
"""
import math, os, sys
from PIL import Image, ImageDraw

SIZE, SCALE = 512, 4
color = tuple(int(x) for x in sys.argv[1:4]) if len(sys.argv) >= 4 else (20, 82, 224)
fill, white = color + (255,), (255, 255, 255, 255)

s = SIZE * SCALE
img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
cx = cy = s // 2

def circle(r, **kw):
    d.ellipse([cx - r, cy - r, cx + r, cy + r], **kw)

stroke = int(0.032 * s)
ring1, ring2, hub = int(0.29 * s), int(0.17 * s), int(0.055 * s)
a = math.radians(-42)

circle(int(0.44 * s), fill=fill)
circle(ring1, outline=white, width=stroke)
circle(ring2, outline=white, width=stroke)
d.line([cx + hub * math.cos(a), cy + hub * math.sin(a), cx + ring1 * math.cos(a), cy + ring1 * math.sin(a)],
       fill=white, width=stroke)
circle(hub, outline=white, width=stroke)

out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "scan_button.png")
os.makedirs(os.path.dirname(out), exist_ok=True)
img.resize((SIZE, SIZE), Image.Resampling.LANCZOS).save(out, format="PNG")
print("Saved", os.path.normpath(out))
