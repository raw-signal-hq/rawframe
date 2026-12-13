"""RawFrame logo: a lime R whose counter is a video frame, with the frames before it trailing behind.

python make_logo.py preview <out.png>          one sheet with every size, to look at
python make_logo.py apply <suite root>         writes the extension PNGs (+ muted set) and the app .ico
"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance

S = 1024
TILE, LIME = (13, 14, 10, 255), (215, 255, 62)


def glyph(draw, dx, colour, scale=1.0):
    """The R, drawn around the canvas centre; dx shifts it sideways."""
    def pt(x, y):
        return (S / 2 + (x - 512) * scale + dx, S / 2 + (y - 512) * scale)

    def box(x0, y0, x1, y1):
        return [*pt(x0, y0), *pt(x1, y1)]

    draw.rectangle(box(300, 232, 432, 792), fill=colour)                                   # stem
    draw.rounded_rectangle(box(300, 232, 744, 572), radius=150 * scale, fill=colour,
                           corners=(False, True, True, False))                             # bowl
    draw.polygon([pt(486, 560), pt(640, 560), pt(770, 792), pt(616, 792)], fill=colour)     # leg
    return box(432, 352, 612, 452)                                                         # the counter: a 16:9 frame


def master(size):
    """One size, drawn large and scaled down. Small sizes get a bigger, plainer mark."""
    small = size <= 24
    art = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    draw = ImageDraw.Draw(art)
    draw.rounded_rectangle([0, 0, S - 1, S - 1], radius=150 if small else 224, fill=TILE)
    scale = 1.22 if small else 1.0
    shift = -12 if small else 80
    if not small:
        # the frames before this one: two slices of the stem, thinner and fainter as they fall behind
        for x0, x1, alpha in ((260, 340, 132), (172, 220, 62)):
            layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
            ImageDraw.Draw(layer).rectangle([x0, 232, x1, 792], fill=(*LIME, alpha))
            art = Image.alpha_composite(art, layer)
        draw = ImageDraw.Draw(art)
    hole = glyph(draw, shift, (*LIME, 255), scale)
    draw.rectangle(hole, fill=TILE)
    # keep the trail inside the tile
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1], radius=150 if small else 224, fill=255)
    art.putalpha(Image.composite(art.getchannel("A"), Image.new("L", (S, S), 0), mask))
    return art.resize((size, size), Image.LANCZOS)


def muted(icon):
    """The toolbar picture away from the upload page: grey and faint."""
    r, g, b, a = icon.split()
    grey = ImageEnhance.Brightness(Image.merge("RGB", (r, g, b)).convert("L").convert("RGB")).enhance(0.75)
    return Image.merge("RGBA", (*grey.split(), a.point(lambda v: int(v * 0.55))))


def preview(out):
    sizes = (256, 128, 64, 48, 32, 24, 16)
    sheet = Image.new("RGB", (sum(sizes) + 24 * (len(sizes) + 1), 256 * 3 + 24 * 4), (32, 32, 36))
    ImageDraw.Draw(sheet).rectangle([0, 256 + 36, sheet.width, 2 * 256 + 60], fill=(240, 240, 240))
    x = 24
    for size in sizes:
        icon = master(size)
        sheet.paste(icon, (x, 24), icon)
        sheet.paste(icon, (x, 256 + 48), icon)
        grey = muted(icon)
        sheet.paste(grey, (x, 2 * 256 + 72), grey)
        x += size + 24
    sheet.save(out)
    # and the small ones blown up, to judge the pixels
    zoom = Image.new("RGB", (4 * 264, 264), (32, 32, 36))
    for i, size in enumerate((16, 24, 32, 48)):
        icon = master(size).resize((240, 240), Image.NEAREST)
        zoom.paste(icon, (12 + i * 264, 12), icon)
    zoom.save(str(out).replace(".png", "-zoom.png"))


def apply(root):
    icons = root / "extension" / "icons"
    for size in (16, 48, 128):
        icon = master(size)
        icon.save(icons / f"icon{size}.png")
        muted(icon).save(icons / f"muted{size}.png")
    sizes = (16, 24, 32, 48, 64, 128, 256)
    frames = [master(size) for size in sizes]
    frames[-1].save(root / "app" / "rawframe.ico", format="ICO", sizes=[(s, s) for s in sizes],
                    append_images=frames[:-1])
    print("written:", sorted(p.name for p in icons.iterdir()), "rawframe.ico")


if __name__ == "__main__":
    if sys.argv[1] == "preview":
        preview(Path(sys.argv[2]))
    else:
        apply(Path(sys.argv[2]))
