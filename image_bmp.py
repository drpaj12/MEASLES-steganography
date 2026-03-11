#!/usr/bin/env python3
"""
BMP utilities for MEASLES steganography (16-bit RGB565).
"""

import struct

# =============================================================================
# BMP CORE
# =============================================================================

def get_bmp_row_size(w, bpp=16):
    """Return the padded row size in bytes for a BMP of given width and bpp."""
    return ((w * bpp + 7) // 8 + 3) // 4 * 4


def read_bmp_16bit(path):
    """
    Read a 16-bit RGB565 BMP file.
    Returns (data, width, height, pixel_offset).
    height may be negative (top-down BMP); callers should take abs(height).
    """
    with open(path, "rb") as f:
        data = bytearray(f.read())
    if data[0:2] != b"BM":
        raise ValueError("Not a BMP: " + path)
    off = struct.unpack_from("<I", data, 10)[0]
    w   = struct.unpack_from("<i", data, 18)[0]
    h   = struct.unpack_from("<i", data, 22)[0]
    bpp = struct.unpack_from("<H", data, 28)[0]
    if bpp != 16:
        raise ValueError(f"Need 16-bit BMP, got {bpp}-bit: " + path)
    return data, w, h, off


def write_bmp_file(path, data):
    """Write raw BMP bytes to a file."""
    with open(path, "wb") as f:
        f.write(data)


def copy_bmp_header_and_patch(src_data, new_width, new_height, new_pixel_size):
    """
    Copy the full BMP header from src_data and patch it for new geometry.
    Returns a bytearray of the patched header block.
    """
    off    = struct.unpack_from('<I', src_data, 10)[0]
    header = bytearray(src_data[:off])
    struct.pack_into('<I', header,  2, off + new_pixel_size)   # file size
    struct.pack_into('<i', header, 18, new_width)
    struct.pack_into('<i', header, 22, new_height)
    struct.pack_into('<I', header, 34, new_pixel_size)         # biSizeImage
    return header


# =============================================================================
# PIXEL ACCESS
# =============================================================================

def rgb565_to_components(p):
    """
    Unpack a 16-bit RGB565 word into (R5, G6, B5) component values.
    For Windows BGR565 BMPs the channel order is (B, G, R) in memory, but
    since we use the same convention on both read and write the round-trip
    is colour-correct.
    """
    return (p >> 11) & 0x1F, (p >> 5) & 0x3F, p & 0x1F


def components_to_rgb565(r, g, b):
    """Pack (R5, G6, B5) component values into a 16-bit RGB565 word."""
    return (max(0, min(31, int(r))) << 11) | \
           (max(0, min(63, int(g))) << 5)  | \
            max(0, min(31, int(b)))


def get_pixel_at(data, w, h, off, x, y):
    """Read the 16-bit pixel at (x, y).  Returns 0 for out-of-bounds."""
    rows = abs(h)
    if x < 0 or x >= w or y < 0 or y >= rows:
        return 0
    pos = off + y * get_bmp_row_size(w) + x * 2
    if pos + 2 > len(data):
        return 0
    return struct.unpack_from("<H", data, pos)[0]


def set_pixel_at(data, w, h, off, x, y, val):
    """Write the 16-bit pixel value at (x, y).  No-op for out-of-bounds."""
    rows = abs(h)
    if x < 0 or x >= w or y < 0 or y >= rows:
        return
    pos = off + y * get_bmp_row_size(w) + x * 2
    if pos + 2 <= len(data):
        struct.pack_into("<H", data, pos, val)


# =============================================================================
# NAMED COLOURS (RGB565)
# =============================================================================

COLOR_GREEN   = components_to_rgb565(0,  63,  0)
COLOR_RED     = components_to_rgb565(31,  0,  0)
COLOR_BLUE    = components_to_rgb565(0,   0, 31)
COLOR_YELLOW  = components_to_rgb565(31, 63,  0)
COLOR_CYAN    = components_to_rgb565(0,  63, 31)
COLOR_MAGENTA = components_to_rgb565(31,  0, 31)
COLOR_WHITE   = components_to_rgb565(31, 63, 31)
COLOR_BLACK   = components_to_rgb565(0,   0,  0)


# =============================================================================
# CREATE TEST BMP
# =============================================================================

def create_test_bmp(width, height, pattern='gradient'):
    """
    Create a synthetic 16-bit RGB565 BMP for testing.
    pattern: 'gradient' | 'solid_white' | 'solid_black' | default (mid-grey)
    Returns (data, width, height, pixel_offset).
    """
    rows      = height
    row_size  = get_bmp_row_size(width)
    pix_size  = row_size * rows
    file_size = 54 + pix_size

    data = bytearray(file_size)
    data[0:2] = b'BM'
    struct.pack_into('<I',  data,  2, file_size)
    struct.pack_into('<I',  data, 10, 54)
    struct.pack_into('<I',  data, 14, 40)
    struct.pack_into('<i',  data, 18, width)
    struct.pack_into('<i',  data, 22, rows)
    struct.pack_into('<HH', data, 26, 1, 16)
    struct.pack_into('<I',  data, 34, pix_size)
    struct.pack_into('<ii', data, 38, 2835, 2835)

    for y in range(rows):
        for x in range(width):
            if pattern == 'gradient':
                r = int((x / width) * 31)
                g = int((y / rows)  * 63)
                b = int(((x + y) / (width + rows)) * 31)
            elif pattern == 'solid_white':
                r, g, b = 31, 63, 31
            elif pattern == 'solid_black':
                r, g, b = 0, 0, 0
            else:
                r, g, b = 20, 40, 20
            set_pixel_at(data, width, rows, 54, x, y,
                         components_to_rgb565(r, g, b))

    return data, width, rows, 54


# =============================================================================
# SQUARE COLOUR USABILITY FILTER
# =============================================================================
#
# After print+scan, squares too close to pure black are indistinguishable from
# the gap regions; squares too close to pure white look like scanner background.
# Both confuse decoding.
#
# A square is USABLE when its colour has sufficient perceptual distance from
# both extremes in RGB565 L1 component space:
#
#   L1_from_black = R + G + B                  (0 = pure black)
#   L1_from_white = (31-R) + (63-G) + (31-B)  (0 = pure white)
#
# Both must exceed their respective thresholds.

COLOR_L1_MIN_FROM_BLACK = 22   # one quant-8 step in RGB565 L1 space
COLOR_L1_MIN_FROM_WHITE = 15


def _color_is_usable(r, g, b):
    """
    Return True when the colour is usable for encoding — neither too close to
    pure black nor too close to pure white.
    """
    return (r + g + b                   >= COLOR_L1_MIN_FROM_BLACK and
            (31-r) + (63-g) + (31-b)    >= COLOR_L1_MIN_FROM_WHITE)


def filter_usable_squares(grid, num_cols, num_rows):
    """
    Mark each grid cell 'usable': True/False based on its colour.
    Cells that are not usable are skipped during Manchester encoding.
    Returns (grid, n_usable, n_filtered) — grid is modified in place.
    """
    n_usable = n_filtered = 0
    for row in range(num_rows):
        for col in range(num_cols):
            rect = grid[row][col]
            if rect is None:
                n_filtered += 1
                continue
            r, g, b = rgb565_to_components(rect['color'])
            usable = _color_is_usable(r, g, b)
            rect['usable'] = usable
            if usable:
                n_usable += 1
            else:
                n_filtered += 1
    return grid, n_usable, n_filtered
