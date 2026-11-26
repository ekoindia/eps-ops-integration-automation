"""Image dimensions, and the decorative-image filter they enable.

Once OCR started working, a live run timed out: every signature logo, social
icon and tracking pixel in every email was being sent to a vision model.
"""

from __future__ import annotations

import struct
import zlib

from app.attachments.dimensions import read
from app.attachments.extract import MIN_HEIGHT, MIN_WIDTH, extract

MB = 1024 * 1024


def png(width: int, height: int) -> bytes:
    ihdr = struct.pack(">II", width, height) + b"\x08\x06\x00\x00\x00"
    chunk = b"IHDR" + ihdr
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", len(ihdr))
        + chunk
        + struct.pack(">I", zlib.crc32(chunk))
        + b"\x00" * 32
    )


def gif(width: int, height: int) -> bytes:
    return b"GIF89a" + struct.pack("<HH", width, height) + b"\x00" * 32


def jpeg(width: int, height: int) -> bytes:
    return (
        b"\xff\xd8"
        + b"\xff\xc0"
        + struct.pack(">H", 17)
        + b"\x08"
        + struct.pack(">HH", height, width)
        + b"\x00" * 24
    )


# -- reading dimensions -----------------------------------------------------
def test_reads_png_gif_and_jpeg():
    assert read(png(1024, 768)) == (1024, 768)
    assert read(gif(150, 50)) == (150, 50)
    assert read(jpeg(800, 600)) == (800, 600)


def test_unknown_formats_return_none_rather_than_guessing():
    assert read(b"not an image at all") is None
    assert read(b"") is None
    assert read(b"\x89PNG\r\n\x1a\n" + b"truncated") is None


# -- the filter -------------------------------------------------------------
def test_a_signature_logo_is_skipped_before_ocr():
    result = extract(png(150, 50), max_bytes=MB, filename="Logo")
    assert not result.needs_ocr
    assert "too small to be a screenshot" in result.skipped_reason


def test_a_tracking_pixel_is_skipped():
    assert not extract(png(1, 1), max_bytes=MB).needs_ocr


def test_a_screenshot_is_still_read():
    result = extract(png(1280, 720), max_bytes=MB, filename="postman.png")
    assert result.needs_ocr
    assert result.skipped_reason is None


def test_the_threshold_is_applied_on_both_axes():
    assert not extract(png(MIN_WIDTH - 1, MIN_HEIGHT + 500), max_bytes=MB).needs_ocr
    assert not extract(png(MIN_WIDTH + 500, MIN_HEIGHT - 1), max_bytes=MB).needs_ocr
    assert extract(png(MIN_WIDTH, MIN_HEIGHT), max_bytes=MB).needs_ocr


def test_an_image_of_unknown_dimensions_is_still_read():
    """One wasted OCR call is cheaper than a missed screenshot."""
    webp = b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 40
    assert extract(webp, max_bytes=MB).needs_ocr
