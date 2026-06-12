"""Generate favicon + logo assets from the brand source image.

Trims the transparent margin around the brain, centers it on a square canvas
with a little breathing room, then exports the sizes the page references.
One-off build tool — rerun if brand-src.png changes.
"""
from PIL import Image

SRC = "frontend/brand-src.png"
PAD = 0.06  # fraction of the square side left as transparent margin around the mark

ALPHA_THRESHOLD = 40  # ignore faint near-transparent stray pixels when trimming

img = Image.open(SRC).convert("RGBA")
print("source:", img.size)

# Trim to the bounding box of *solidly* visible pixels. Using the raw alpha
# bbox catches faint glow/noise near the edges and barely trims at all, so we
# threshold the alpha channel into a clean mask first.
mask = img.getchannel("A").point(lambda a: 255 if a >= ALPHA_THRESHOLD else 0)
bbox = mask.getbbox()
mark = img.crop(bbox)
print("trimmed:", mark.size, "bbox:", bbox)

# Center the trimmed mark on a transparent square canvas.
side = max(mark.size)
canvas = int(side * (1 + 2 * PAD))
square = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
square.paste(mark, ((canvas - mark.width) // 2, (canvas - mark.height) // 2), mark)

# Transparent exports (browser tabs + in-page logo handle alpha fine).
for name, size in [
    ("frontend/favicon-16.png", 16),
    ("frontend/favicon-32.png", 32),
    ("frontend/favicon-48.png", 48),
    ("frontend/logo-64.png", 64),
]:
    square.resize((size, size), Image.LANCZOS).save(name)
    print("wrote", name, size)

# Apple touch icon: iOS composites transparency over black, which kills the
# glow — so flatten onto the midnight theme background for a polished app icon.
APPLE_BG = (15, 17, 23, 255)  # #0f1117
apple = Image.new("RGBA", square.size, APPLE_BG)
apple.alpha_composite(square)
apple.resize((180, 180), Image.LANCZOS).convert("RGB").save("frontend/apple-touch-icon.png")
print("wrote frontend/apple-touch-icon.png 180 (on dark bg)")
