# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Second Sight contributors (adapted from earlynerd/second-sight).
# See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.
"""Boot splash (/logo) loader and encoder for Goggles 3 (1920x1080x4 BGRA).

Adapted from earlynerd/second-sight (g3_sd_os/splash.py), MIT License,
Copyright (c) 2026 Second Sight contributors.
See ATTRIBUTION.md and THIRD_PARTY_NOTICES.md.

The upstream bundled splash PNG is intentionally not copied into this plugin
(no binary asset is required). Supports:
  - "default" (or None): optional own/MIT PNG at assets/default_splash.png if
    present, otherwise a pure-black opaque 1920x1080 BGRA framebuffer generated
    in code.
  - "stock": user's extracted stock /logo (verified against STOCK_LOGO_SHA256).
  - <path>: custom user splash — raw 8,294,400-byte BGRA, 1920x1080 8-bit PNG
    (zero extra deps), or any image format/size if Pillow (`pip install pillow`)
    is installed (automatically fit/letterboxed onto pure OLED black 1920x1080).
"""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import struct
import zlib

from .constants import STOCK_LOGO_SHA256


SPLASH_WIDTH = 1920
SPLASH_HEIGHT = 1080
SPLASH_BYTES = SPLASH_WIDTH * SPLASH_HEIGHT * 4
DEFAULT_SPLASH_PNG = Path(__file__).with_name("assets") / "default_splash.png"

_PNG_SIG = b"\x89PNG\r\n\x1a\n"


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _decode_png_stdlib(data: bytes) -> tuple[int, int, int, bytes]:
    """Decode non-interlaced 8-bit grayscale (0), RGB (2), or RGBA (6) PNG using stdlib only."""
    if not data.startswith(_PNG_SIG):
        raise ValueError("Not a PNG file")
    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    idat_parts: list[bytes] = []
    while pos + 8 <= len(data):
        length, ctype = struct.unpack_from(">I4s", data, pos)
        chunk = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, comp, filt, interlace = struct.unpack(">IIBBBBB", chunk)
            if comp != 0 or filt != 0:
                raise ValueError("Unsupported PNG compression/filter method")
        elif ctype == b"IDAT":
            idat_parts.append(chunk)
        elif ctype == b"IEND":
            break

    if bit_depth != 8 or interlace != 0 or color_type not in (0, 2, 6):
        raise ValueError(
            f"Stdlib PNG decoder requires 8-bit non-interlaced L/RGB/RGBA "
            f"(got bit_depth={bit_depth}, color_type={color_type}, interlace={interlace})"
        )
    channels = {0: 1, 2: 3, 6: 4}[color_type]
    bpp = channels
    stride = width * bpp
    raw = zlib.decompress(b"".join(idat_parts))
    if len(raw) != height * (1 + stride):
        raise ValueError("PNG IDAT size mismatch")

    out = bytearray(height * stride)
    prev = bytes(stride)
    in_off = 0
    out_off = 0
    for _ in range(height):
        ftype = raw[in_off]
        in_off += 1
        row = bytearray(raw[in_off:in_off + stride])
        in_off += stride
        if ftype == 0:
            pass
        elif ftype == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                up = prev[i]
                up_left = prev[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth(left, up, up_left)) & 0xFF
        else:
            raise ValueError(f"Unsupported PNG filter type {ftype}")
        out[out_off:out_off + stride] = row
        prev = bytes(row)
        out_off += stride
    return width, height, channels, bytes(out)


def _pixels_to_bgra(channels: int, pixels: bytes) -> bytes:
    """Convert tightly packed L/RGB/RGBA bytes to 4-byte BGRA framebuffer format."""
    n_px = len(pixels) // channels
    out = bytearray(n_px * 4)
    if channels == 1:
        out[0::4] = pixels
        out[1::4] = pixels
        out[2::4] = pixels
        out[3::4] = b"\xff" * n_px
    elif channels == 3:
        out[0::4] = pixels[2::3]
        out[1::4] = pixels[1::3]
        out[2::4] = pixels[0::3]
        out[3::4] = b"\xff" * n_px
    elif channels == 4:
        out[0::4] = pixels[2::4]
        out[1::4] = pixels[1::4]
        out[2::4] = pixels[0::4]
        out[3::4] = pixels[3::4]
    else:
        raise ValueError(f"Unsupported channel count: {channels}")
    return bytes(out)


def _load_image_as_bgra(path: Path) -> bytes:
    data = path.read_bytes()
    if len(data) == SPLASH_BYTES and not data.startswith(_PNG_SIG):
        return data

    # Fast zero-dependency path for 1920x1080 8-bit PNGs (including default Second Sight splash)
    if data.startswith(_PNG_SIG):
        try:
            w, h, ch, px = _decode_png_stdlib(data)
            if w == SPLASH_WIDTH and h == SPLASH_HEIGHT:
                return _pixels_to_bgra(ch, px)
        except ValueError:
            pass

    # General custom image path (JPG/BMP/WebP or non-1920x1080 PNG) via optional Pillow
    try:
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError(
            f"Custom splash {path.name} requires Pillow for resizing/decoding "
            "(install with `pip install pillow`, or supply a 1920x1080 8-bit PNG or raw 1920x1080x4 BGRA file)."
        ) from exc

    im = Image.open(path).convert("RGBA")
    if im.size != (SPLASH_WIDTH, SPLASH_HEIGHT):
        # Preserve aspect ratio onto a pure black 1920x1080 OLED canvas
        im.thumbnail((SPLASH_WIDTH, SPLASH_HEIGHT), Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (SPLASH_WIDTH, SPLASH_HEIGHT), (0, 0, 0, 255))
        canvas.paste(im, ((SPLASH_WIDTH - im.width) // 2, (SPLASH_HEIGHT - im.height) // 2), im)
        im = canvas
    return _pixels_to_bgra(4, im.tobytes())


def _default_splash_bgra() -> bytes:
    """Generate an opaque black 1920x1080 BGRA framebuffer (no bundled binary)."""
    return b"\x00\x00\x00\xff" * (SPLASH_WIDTH * SPLASH_HEIGHT)


def load_splash_logo(splash: str | Path | None, extracted_dir: Path) -> tuple[bytes, str]:
    """Return (raw_1920x1080x4_bgra_bytes, source_label) for /logo in rootfs.cpio.gz."""
    if splash is None or str(splash).strip().lower() in ("", "default"):
        if DEFAULT_SPLASH_PNG.is_file():
            blob = _load_image_as_bgra(DEFAULT_SPLASH_PNG)
            label = "bundled-default"
        else:
            blob = _default_splash_bgra()
            label = "generated-default"
    elif str(splash).strip().lower() == "stock":
        stock_logo = extracted_dir / "logo"
        blob = stock_logo.read_bytes()
        digest = sha256(blob).hexdigest()
        if digest != STOCK_LOGO_SHA256:
            raise ValueError(f"Stock /logo SHA-256 mismatch: {digest} != {STOCK_LOGO_SHA256}")
        label = "stock"
    else:
        custom = Path(splash).expanduser().resolve()
        if not custom.is_file():
            raise FileNotFoundError(f"Custom splash file not found: {custom}")
        blob = _load_image_as_bgra(custom)
        label = f"custom:{custom.name}"

    if len(blob) != SPLASH_BYTES:
        raise ValueError(f"Unexpected /logo framebuffer size: {len(blob)} (expected {SPLASH_BYTES})")
    return blob, label
