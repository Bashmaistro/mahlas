"""Draw the app icon (packaging/macos/Mahlas.icns) with AppKit. macOS only.

Run: uv run python packaging/macos/make_icon.py
Colours are the window's: background #262624/#1f1e1d, text #ecebe6, accent #d97757.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

import AppKit as AK

HERE = Path(__file__).parent
SIZES = [16, 32, 64, 128, 256, 512, 1024]


def rgb(hex_: str, alpha: float = 1.0) -> AK.NSColor:
    h = hex_.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))
    return AK.NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, alpha)


def draw(px: int) -> AK.NSBitmapImageRep:
    init = AK.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_  # noqa: E501
    rep = init(None, px, px, 8, 4, True, False, AK.NSCalibratedRGBColorSpace, 0, 0)
    ctx = AK.NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    AK.NSGraphicsContext.saveGraphicsState()
    AK.NSGraphicsContext.setCurrentContext_(ctx)
    s = px / 1024.0
    # Apple's grid: an 824 pt rounded square in a 1024 pt canvas.
    body = AK.NSMakeRect(100 * s, 100 * s, 824 * s, 824 * s)
    path = AK.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(body, 185 * s, 185 * s)
    shadow = AK.NSShadow.alloc().init()
    shadow.setShadowColor_(rgb("#000000", 0.35))
    shadow.setShadowBlurRadius_(28 * s)
    shadow.setShadowOffset_(AK.NSMakeSize(0, -10 * s))
    AK.NSGraphicsContext.saveGraphicsState()
    shadow.set()
    rgb("#1f1e1d").setFill()
    path.fill()
    AK.NSGraphicsContext.restoreGraphicsState()
    grad = AK.NSGradient.alloc().initWithStartingColor_endingColor_(rgb("#383835"), rgb("#1f1e1d"))
    grad.drawInBezierPath_angle_(path, -90)
    rgb("#ffffff", 0.07).setStroke()
    path.setLineWidth_(max(1.0, 3 * s))
    path.stroke()

    # The letter: a serif "m", the pen name.
    font = AK.NSFont.fontWithName_size_("Georgia", 560 * s) or AK.NSFont.systemFontOfSize_(560 * s)
    attrs = {AK.NSFontAttributeName: font, AK.NSForegroundColorAttributeName: rgb("#ecebe6")}
    text = AK.NSAttributedString.alloc().initWithString_attributes_("m", attrs)
    size = text.size()
    # Letter (x-height ~258) and bar (58) with an 80 gap, centred as one group: baseline 452.
    text.drawAtPoint_(AK.NSMakePoint((px - size.width) / 2, 452 * s + font.descender()))

    # The bar: the name underlined, or blacked out.
    bar = AK.NSMakeRect(282 * s, 314 * s, 460 * s, 58 * s)
    rgb("#d97757").setFill()
    AK.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(bar, 29 * s, 29 * s).fill()

    AK.NSGraphicsContext.restoreGraphicsState()
    return rep


def main() -> None:
    tmp = Path(tempfile.mkdtemp())
    iconset = tmp / "Mahlas.iconset"
    iconset.mkdir()
    for px in SIZES:
        png = draw(px).representationUsingType_properties_(AK.NSBitmapImageFileTypePNG, {})
        for name, scale in ((px, 1), (px // 2, 2)):
            if name < 16 or (scale == 1 and px > 512):
                continue
            suffix = "" if scale == 1 else "@2x"
            png.writeToFile_atomically_(str(iconset / f"icon_{name}x{name}{suffix}.png"), True)
    (HERE / "icon_1024.png").write_bytes(
        bytes(draw(1024).representationUsingType_properties_(AK.NSBitmapImageFileTypePNG, {}))
    )
    out = HERE / "Mahlas.icns"
    subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(out)], check=True)
    shutil.rmtree(tmp)
    print(f"wrote {HERE / 'Mahlas.icns'}")


if __name__ == "__main__":
    main()
