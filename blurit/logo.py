"""The BlurIt logo: a lens that dissolves into blur lines.

``SVG`` is used by the control page (header and browser tab); ``tray_image``
draws the same mark with Pillow for the tray icon.
"""

from __future__ import annotations

SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" role="img" aria-label="BlurIt">
<defs>
<linearGradient id="blbg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#6366f1"/><stop offset="1" stop-color="#a855f7"/></linearGradient>
<linearGradient id="blfade" gradientUnits="userSpaceOnUse" x1="58" y1="0" x2="88" y2="0"><stop offset="0" stop-color="#fff"/><stop offset="1" stop-color="#fff" stop-opacity="0.15"/></linearGradient>
<clipPath id="blleft"><rect x="0" y="0" width="50" height="100"/></clipPath>
</defs>
<rect width="100" height="100" rx="24" fill="url(#blbg)"/>
<circle cx="50" cy="50" r="24" fill="#fff" clip-path="url(#blleft)"/>
<g fill="url(#blfade)">
<rect x="46" y="27" width="24.1" height="7.2" rx="3.6"/>
<rect x="46" y="36.7" width="36" height="7.2" rx="3.6"/>
<rect x="46" y="46.4" width="40" height="7.2" rx="3.6"/>
<rect x="46" y="56.1" width="36" height="7.2" rx="3.6"/>
<rect x="46" y="65.8" width="24.1" height="7.2" rx="3.6"/>
</g>
</svg>"""

# (y, width) of the blur lines, in the 100x100 design
_BARS = ((27, 24.1), (36.7, 36), (46.4, 40), (56.1, 36), (65.8, 24.1))


def tray_image(size: int = 64, active: bool = False):
    """The logo as a Pillow image; ``active`` adds a red dot (privacy screen on)."""
    from PIL import Image, ImageChops, ImageDraw

    big = 256
    k = big / 100

    # diagonal gradient #6366f1 -> #a855f7, clipped to a rounded square
    v = Image.linear_gradient("L").resize((big, big))
    grad = ImageChops.add(v, v.transpose(Image.Transpose.TRANSPOSE), scale=2)
    c1, c2 = Image.new("RGB", (big, big), (0x63, 0x66, 0xF1)), Image.new("RGB", (big, big), (0xA8, 0x55, 0xF7))
    bg = Image.composite(c2, c1, grad).convert("RGBA")
    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, big - 1, big - 1), radius=int(24 * k), fill=255)
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    img.paste(bg, (0, 0), mask)

    d = ImageDraw.Draw(img)
    r = 24 * k
    d.pieslice((50 * k - r, 50 * k - r, 50 * k + r, 50 * k + r), 90, 270, fill=(255, 255, 255, 255))

    bars = Image.new("L", (big, big), 0)
    bd = ImageDraw.Draw(bars)
    for y, w in _BARS:
        bd.rounded_rectangle((46 * k, y * k, (46 + w) * k, (y + 7.2) * k), radius=3.6 * k, fill=255)
    fade = Image.new("L", (big, big), 0)
    fd = ImageDraw.Draw(fade)
    for x in range(big):
        t = min(1.0, max(0.0, (x / k - 58) / 30))
        fd.line((x, 0, x, big), fill=int(255 * (1 - 0.85 * t)))
    img.paste((255, 255, 255, 255), (0, 0), ImageChops.multiply(bars, fade))

    if active:
        d.ellipse((66 * k, 2 * k, 98 * k, 34 * k), fill=(255, 255, 255, 255))
        d.ellipse((70 * k, 6 * k, 94 * k, 30 * k), fill=(229, 57, 53, 255))
    return img.resize((size, size), Image.LANCZOS)
