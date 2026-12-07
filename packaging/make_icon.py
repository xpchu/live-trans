"""Draws the app icon, two overlapping subtitle cards for what was said and its translation:
packaging/icon.icns and packaging/icon.ico, and the iPhone app's icon and launch image in ios/. The
Windows app's icons (desktop/app/icons) and the Android icon are made from these. Run once on a Mac
with PyObjC installed; the results are kept in the repository."""
import math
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
    NSGradient,
    NSGraphicsContext,
    NSImage,
    NSMakeRect,
    NSShadow,
)

HERE = Path(__file__).parent
SMALL = 48  # below this size, fine detail turns to mush and gets simplified
TOP_COLOR, BOTTOM_COLOR = "19C8E6", "1259E0"
TEXT_COLOR = "1A6BE8"


def color(hex_rgb, alpha=1.0):
    red, green, blue = (int(hex_rgb[i:i + 2], 16) / 255 for i in (0, 2, 4))
    return NSColor.colorWithCalibratedRed_green_blue_alpha_(red, green, blue, alpha)


def gradient(stops, path, angle):
    """Fill `path` with a gradient through (hex color, alpha) stops."""
    NSGradient.alloc().initWithColors_([color(*stop) for stop in stops]).drawInBezierPath_angle_(path, angle)


def rounded(x, y, width, height, radius):
    return NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(NSMakeRect(x, y, width, height), radius, radius)


def text_line(x, y, width, height, hex_rgb, alpha=1.0):
    color(hex_rgb, alpha).set()
    rounded(x, y, width, height, height / 2).fill()


def squircle(x, y, side, exponent=5.0, steps=720):
    """The continuous curve of an Apple icon, which a rounded rectangle only approximates."""
    path = NSBezierPath.bezierPath()
    half = side / 2
    for i in range(steps):
        angle = 2 * math.pi * i / steps
        cos, sin = math.cos(angle), math.sin(angle)
        point = (
            x + half + half * math.copysign(abs(cos) ** (2 / exponent), cos),
            y + half + half * math.copysign(abs(sin) ** (2 / exponent), sin),
        )
        (path.moveToPoint_ if i == 0 else path.lineToPoint_)(point)
    path.closePath()
    return path


def fill_with_shadow(path, hex_rgb, alpha, shadow_color, shadow_alpha, offset, blur):
    shadow = NSShadow.alloc().init()
    shadow.setShadowOffset_((0, -offset))
    shadow.setShadowBlurRadius_(blur)
    shadow.setShadowColor_(color(shadow_color, shadow_alpha))
    NSGraphicsContext.saveGraphicsState()
    shadow.set()
    color(hex_rgb, alpha).set()
    path.fill()
    NSGraphicsContext.restoreGraphicsState()


def draw(size):
    margin = size * 100 / 1024  # Apple's icon grid
    side = size - 2 * margin
    shape = squircle(margin, margin, side)
    fill_with_shadow(shape, BOTTOM_COLOR, 1.0, "000000", 0.35, size * 0.012, size * 0.025)
    gradient([(TOP_COLOR, 1.0), (BOTTOM_COLOR, 1.0)], shape, -90)

    def at(x, y):
        return margin + side * x, margin + side * y

    if size < SMALL:
        color("FFFFFF", 0.45).set()
        rounded(*at(0.28, 0.42), side * 0.6, side * 0.42, side * 0.14).fill()
        color("FFFFFF").set()
        rounded(*at(0.12, 0.16), side * 0.6, side * 0.44, side * 0.14).fill()
        text_line(*at(0.22, 0.33), side * 0.4, side * 0.09, TEXT_COLOR)
    else:
        # The original, behind frosted glass.
        back = rounded(*at(0.3, 0.44), side * 0.58, side * 0.4, side * 0.11)
        fill_with_shadow(back, "FFFFFF", 0.02, "0A0A40", 0.3, size * 0.018, size * 0.05)
        gradient([("FFFFFF", 0.36), ("FFFFFF", 0.2)], back, -90)
        color("FFFFFF", 0.55).set()
        back.setLineWidth_(max(size * 0.003, 0.5))
        back.stroke()
        text_line(*at(0.5, 0.7), side * 0.28, side * 0.05, "FFFFFF", 0.8)

        # The translation, in front.
        front = rounded(*at(0.12, 0.17), side * 0.64, side * 0.42, side * 0.11)
        fill_with_shadow(front, "FFFFFF", 1.0, "06205A", 0.3, size * 0.02, size * 0.05)
        gradient([("FFFFFF", 1.0), ("E2F0FF", 1.0)], front, -90)
        text_line(*at(0.2, 0.4), side * 0.48, side * 0.06, TEXT_COLOR)
        text_line(*at(0.2, 0.27), side * 0.3, side * 0.06, TEXT_COLOR, 0.55)

    color("FFFFFF", 0.14).set()
    shape.setLineWidth_(max(size * 0.004, 0.5))
    shape.stroke()


def draw_png(size, path):
    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, size, size, 8, 4, True, False, NSCalibratedRGBColorSpace, 0, 0
    )
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))
    draw(size)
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


def make_ios_icon():
    """iOS rounds the corners itself and wants no transparency, so the artwork fills the square."""
    size = 1024
    bleed = round(size * 1024 / 824)  # scales the icon grid's 824-point shape up to the whole square
    with tempfile.TemporaryDirectory() as directory:
        artwork = Path(directory) / "artwork.png"
        draw_png(bleed, artwork)
        art = NSImage.alloc().initWithContentsOfFile_(str(artwork))
        rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
            None, size, size, 8, 3, False, False, NSCalibratedRGBColorSpace, 0, 32
        )
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.setCurrentContext_(NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))
        color(BOTTOM_COLOR).set()
        NSBezierPath.fillRect_(((0, 0), (size, size)))
        offset = (size - bleed) / 2
        art.drawInRect_(((offset, offset), (bleed, bleed)))
        NSGraphicsContext.restoreGraphicsState()
    folder = HERE.parent / "ios/LiveTrans/Assets.xcassets/AppIcon.appiconset"
    folder.mkdir(parents=True, exist_ok=True)
    rep.representationUsingType_properties_(NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(str(folder / "icon.png"), True)


def make_launch_icon():
    """The icon on the iPhone's launch screen, drawn at 150 points with its transparent margin."""
    folder = HERE.parent / "ios/LiveTrans/Assets.xcassets/LaunchIcon.imageset"
    folder.mkdir(parents=True, exist_ok=True)
    draw_png(300, folder / "launch@2x.png")
    draw_png(450, folder / "launch@3x.png")


if __name__ == "__main__":
    make_ios_icon()
    make_launch_icon()
    make_icns()
    make_ico()
