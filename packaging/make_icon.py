"""Draws the app icon: packaging/icon.icns and packaging/icon.ico. Run once on a Mac;
the results are kept in the repository."""
import struct
import subprocess
import tempfile
from pathlib import Path

from AppKit import (
    NSBezierPath,
    NSBitmapImageFileTypePNG,
    NSBitmapImageRep,
    NSCalibratedRGBColorSpace,
    NSColor,
    NSFont,
    NSFontAttributeName,
    NSFontWeightBold,
    NSForegroundColorAttributeName,
    NSGradient,
    NSGraphicsContext,
    NSMakeRect,
)
from Foundation import NSAttributedString

HERE = Path(__file__).parent


def draw_png(size, path):
    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, size, size, 8, 4, True, False, NSCalibratedRGBColorSpace, 0, 0
    )
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))

    # The margin and corner radius of Apple's icon grid.
    margin = size * 100 / 1024
    side = size - 2 * margin
    shape = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
        NSMakeRect(margin, margin, side, side), side * 0.2237, side * 0.2237
    )
    top = NSColor.colorWithCalibratedRed_green_blue_alpha_(0.33, 0.45, 1.0, 1.0)
    bottom = NSColor.colorWithCalibratedRed_green_blue_alpha_(0.20, 0.16, 0.72, 1.0)
    NSGradient.alloc().initWithStartingColor_endingColor_(bottom, top).drawInBezierPath_angle_(shape, 90)

    # A subtitle bar with the character for "translate" above it.
    text = NSAttributedString.alloc().initWithString_attributes_(
        "译",
        {
            NSFontAttributeName: NSFont.systemFontOfSize_weight_(side * 0.5, NSFontWeightBold),
            NSForegroundColorAttributeName: NSColor.whiteColor(),
        },
    )
    extent = text.size()
    text.drawAtPoint_(((size - extent.width) / 2, margin + side * 0.34))
    NSColor.colorWithCalibratedWhite_alpha_(1.0, 0.85).set()
    bar_height = side * 0.075
    NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
        NSMakeRect(margin + side * 0.2, margin + side * 0.2, side * 0.6, bar_height), bar_height / 2, bar_height / 2
    ).fill()

    NSGraphicsContext.restoreGraphicsState()
    rep.representationUsingType_properties_(NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(str(path), True)


def make_icns():
    with tempfile.TemporaryDirectory(suffix=".iconset") as directory:
        for points in (16, 32, 128, 256, 512):
            draw_png(points, Path(directory) / f"icon_{points}x{points}.png")
            draw_png(points * 2, Path(directory) / f"icon_{points}x{points}@2x.png")
        subprocess.run(["iconutil", "-c", "icns", directory, "-o", HERE / "icon.icns"], check=True)


def make_ico():
    """An .ico file is a small header followed by PNG images."""
    images = []
    with tempfile.TemporaryDirectory() as directory:
        for size in (16, 32, 48, 64, 128, 256):
            path = Path(directory) / f"{size}.png"
            draw_png(size, path)
            images.append((size, path.read_bytes()))
    data = struct.pack("<HHH", 0, 1, len(images))
    offset = len(data) + 16 * len(images)
    for size, png in images:
        data += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(png), offset)
        offset += len(png)
    (HERE / "icon.ico").write_bytes(data + b"".join(png for _, png in images))


make_icns()
make_ico()
