#!/usr/bin/env python3
"""
MEASLES Steganography Encoder
==============================
Manchester-Encoded Artistic Steganography with Local Edge Structure.

A 30-byte message (e.g. a tinyURL) is Reed-Solomon encoded (38 bytes = 304 bits)
and hidden inside a photographic BMP image as a grid of coloured squares.  Each
square can grow slightly right (HORIZONTAL) and/or down (VERTICAL) to encode a bit.
The outer ring of every image is forced to pure white so that decoders always have
a guaranteed high-contrast anchor to locate the grid.

Single encode path — white outer ring.

Output files
------------
  --GT           colour mosaic BMP, outer ring white, no growth applied
  --GTmeta       JSON with full grid data structure (encoding reference)
  --encoded_bmp  encoded BMP with growth applied
  --debug_file_path/
      encode_01_original.bmp          source image (possibly padded)
      encode_02_grayscale.bmp         greyscale mosaic of square averages
      encode_03_binarize.bmp          white=usable  black=filtered
      encode_04_encoding.bmp          ANCHOR=green  FILTERED=black
                                      GROWN=red     NORMAL=yellow
                                      white dot inside red/yellow = bit 0
                                      black dot inside red/yellow = bit 1
                                      (H encoding shown; V is separate pass)
      encode_04v_encoding.bmp         same but for VERTICAL encoding
      debug_encode_log.txt
"""

import argparse
import copy
import json
import math
import os
import random
import struct

from error_correction import rs_encode, bytes_to_bits, get_message_bits
from image_bmp import (
    read_bmp_16bit, write_bmp_file,
    get_bmp_row_size, get_pixel_at, set_pixel_at,
    rgb565_to_components, components_to_rgb565,
    copy_bmp_header_and_patch,
)

# =============================================================================
# CONFIG
# =============================================================================

class Config:
    RECT_SIZE    = 40
    RECT_SPACING = 16
    DELTA        = 3
    BORDER_WIDTH = 50
    BG_TOLERANCE = 6

    MESSAGE_SIZE   = 30
    RS_ERROR_BYTES = 8

    # Colour usability thresholds.
    # MIN_FROM_BLACK = 32 = quarter of the RGB565 L1 maximum (31+63+31 = 125).
    # This corresponds to a perceptual grey cutoff of ~64/255: only the darkest
    # quarter of tones are filtered.  White, light grey, mid-grey, and most
    # coloured pixels all pass through; near-black is rejected.
    # Matching decoder quant_level: quant_level=4 (step ≈ 85 grey units) groups
    # black and near-black into the same bucket, giving similar filtering behaviour.
    # MIN_FROM_WHITE = 0: near-white squares are NOT filtered.  The outer ring is
    # already forced to pure white and provides guaranteed anchors, so interior
    # near-white pixels are perfectly usable and should not be wasted.
    COLOR_L1_MIN_FROM_BLACK = 32
    COLOR_L1_MIN_FROM_WHITE = 0

    NORMAL = 0
    GROWN  = 1

    DEBUG_FILE_PATH = 'DEBUG_ENC_OUTPUTS'


# =============================================================================
# CLI
# =============================================================================

def parse_args():
    p = argparse.ArgumentParser(description='MEASLES Steganography Encoder')
    p.add_argument('--message',          required=True,
                   help='Path to ASCII text file with message to encode')
    p.add_argument('--image',            required=True,
                   help='Input 16-bit RGB565 BMP')
    p.add_argument('--square',           type=int, default=40)
    p.add_argument('--gap',              type=int, default=16)
    p.add_argument('--delta',            type=int, default=3)
    p.add_argument('--border',           type=int, default=50)
    p.add_argument('--bg_tolerance',     type=int, default=6)
    p.add_argument('--GT',               required=True,
                   help='Output ground-truth BMP (outer ring white)')
    p.add_argument('--GTmeta',           required=True,
                   help='Output ground-truth metadata JSON')
    p.add_argument('--encoded_bmp',      required=True,
                   help='Output encoded BMP with growth applied')
    p.add_argument('--debug_file_path',  default='DEBUG_ENC_OUTPUTS')
    return p.parse_args()


# =============================================================================
# UTILITIES
# =============================================================================

def debug_path(config, filename):
    return os.path.join(config.DEBUG_FILE_PATH.rstrip('\\/'), filename)


def write_bmp(src_data, pixel_buf, width, height, offset, path):
    """Write a BMP to path using src_data's header with patched geometry."""
    pixel_size = get_bmp_row_size(width) * height
    header = copy_bmp_header_and_patch(src_data, width, height, pixel_size)
    write_bmp_file(path, bytes(header) + bytes(pixel_buf[offset: offset + pixel_size]))


def make_blank_canvas(src_data, width, height, offset, fill_color=0):
    """Return a bytearray copy of src_data with every pixel set to fill_color."""
    canvas = bytearray(src_data)
    for y in range(height):
        for x in range(width):
            set_pixel_at(canvas, width, height, offset, x, y, fill_color)
    return canvas


# ---------------------------------------------------------------------------
# Drawing helpers
# ---------------------------------------------------------------------------

C_BLACK   = components_to_rgb565(0,  0,  0)
C_WHITE   = components_to_rgb565(31, 63, 31)
C_GREEN   = components_to_rgb565(0,  50,  0)
C_RED     = components_to_rgb565(31,  0,  0)
C_YELLOW  = components_to_rgb565(31, 63,  0)
C_CYAN    = components_to_rgb565(0,  63, 31)
C_MAGENTA = components_to_rgb565(31,  0, 31)


def draw_filled_rect(canvas, width, height, offset, x0, y0, x1, y1, color):
    """Fill axis-aligned rectangle [x0,x1) × [y0,y1) with color."""
    for y in range(max(0, y0), min(height, y1)):
        for x in range(max(0, x0), min(width, x1)):
            set_pixel_at(canvas, width, height, offset, x, y, color)


def draw_dot(canvas, width, height, offset, cx, cy, color, r=3):
    """Draw a filled circle of radius r centred at (cx,cy)."""
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            if dx * dx + dy * dy <= r * r:
                set_pixel_at(canvas, width, height, offset, cx + dx, cy + dy, color)


# =============================================================================
# STEP 1 — READ IMAGE
# =============================================================================

def read_image(path):
    """Read 16-bit RGB565 BMP.  Returns (data, width, height, offset)."""
    data, w, h, off = read_bmp_16bit(path)
    h = abs(h)
    return data, w, h, off


# =============================================================================
# STEP 2 — PAD IMAGE TO FIT GRID
# =============================================================================

def pad_image(bmp_data, width, height, offset, config):
    """
    Compute how many squares fit inside the border and pad the image if needed.

    The grid fills the area inside the black border exactly:
      grid_cols = (width  - 2*border) // (square + gap)
      grid_rows = (height - 2*border) // (square + gap)

    If the source image is smaller than required, centre it on a black canvas.
    Returns (padded_data, new_width, new_height, new_offset, grid_cols, grid_rows).
    """
    sq  = config.RECT_SIZE
    gap = config.RECT_SPACING
    bw  = config.BORDER_WIDTH

    grid_cols = max(1, (width  - 2 * bw) // (sq + gap))
    grid_rows = max(1, (height - 2 * bw) // (sq + gap))

    req_w = 2 * bw + grid_cols * sq + (grid_cols - 1) * gap
    req_h = 2 * bw + grid_rows * sq + (grid_rows - 1) * gap

    if width >= req_w and height >= req_h:
        return bmp_data, width, height, offset, grid_cols, grid_rows

    # Centre the source image on a black canvas of the required size.
    new_w = max(width,  req_w)
    new_h = max(height, req_h)
    row_size   = get_bmp_row_size(new_w)
    pixel_size = row_size * new_h
    file_size  = offset + pixel_size

    canvas = bytearray(file_size)
    # Copy original BMP header
    canvas[:offset] = bmp_data[:offset]
    # Patch header geometry
    struct.pack_into('<I', canvas,  2, file_size)
    struct.pack_into('<i', canvas, 18, new_w)
    struct.pack_into('<i', canvas, 22, new_h)
    struct.pack_into('<I', canvas, 34, pixel_size)

    # Centre offset
    ox = (new_w - width)  // 2
    oy = (new_h - height) // 2
    for y in range(height):
        for x in range(width):
            p = get_pixel_at(bmp_data, width, height, offset, x, y)
            set_pixel_at(canvas, new_w, new_h, offset, ox + x, oy + y, p)

    return canvas, new_w, new_h, offset, grid_cols, grid_rows


# =============================================================================
# STEP 3 — BUILD GRID & COMPUTE SQUARE COLOURS
# =============================================================================

def build_grid(bmp_data, width, height, offset, grid_cols, grid_rows, config):
    """
    Build the 2-D grid list.  Each cell's colour is the brightest pixel in
    the square region, then scaled to maximum brightness while preserving hue.
    This improves contrast against black gaps after printing/photographing.
    """
    sq  = config.RECT_SIZE
    gap = config.RECT_SPACING
    bw  = config.BORDER_WIDTH
    cell = sq + gap

    grid = []
    for row in range(grid_rows):
        grid_row = []
        for col in range(grid_cols):
            top_x = bw + col * cell
            top_y = bw + row * cell

            # Find the brightest pixel by luminance in the square region
            best_lum = -1
            best_r = best_g = best_b = 0
            for dy in range(sq):
                for dx in range(sq):
                    p = get_pixel_at(bmp_data, width, height, offset,
                                     top_x + dx, top_y + dy)
                    r, g, b = rgb565_to_components(p)
                    lum = r * 2 + g + b * 2  # weighted sum (G has 6-bit range)
                    if lum > best_lum:
                        best_lum = lum
                        best_r, best_g, best_b = r, g, b

            # Scale to max brightness while preserving colour ratios.
            # Find the component closest to its channel max, scale all by
            # that factor so the dominant channel hits its ceiling.
            if best_r == 0 and best_g == 0 and best_b == 0:
                bright_color = 0
            else:
                # Ratio of each component to its channel maximum
                ratios = []
                if best_r > 0: ratios.append(31 / best_r)
                if best_g > 0: ratios.append(63 / best_g)
                if best_b > 0: ratios.append(31 / best_b)
                # Use the smallest multiplier so no channel overflows
                scale = min(ratios)
                br = min(31, int(best_r * scale))
                bg = min(63, int(best_g * scale))
                bb = min(31, int(best_b * scale))
                bright_color = components_to_rgb565(br, bg, bb)

            grid_row.append({
                'row': row, 'col': col,
                'top_x': top_x, 'top_y': top_y,
                'base_w': sq, 'base_h': sq,
                'color': bright_color,
                'HORIZONTAL_state': Config.NORMAL,
                'VERTICAL_state':   Config.NORMAL,
                'usable':            True,
                'usable_HORIZONTAL': True,
                'usable_VERTICAL':   True,
                'ANCHOR':            False,
                'ANCHOR_HORIZONTAL': False,
                'ANCHOR_VERTICAL':   False,
                'GAP_HORIZONTAL':    False,
                'GAP_VERTICAL':      False,
            })
        grid.append(grid_row)
    return grid


# =============================================================================
# STEP 4 — FILTER USABLE SQUARES
# =============================================================================

def _color_is_usable(r, g, b, config):
    """
    Return True when the colour has sufficient perceptual distance from both
    pure black and pure white in RGB565 component space.

    L1_from_black = R + G + B
    L1_from_white = (31-R) + (63-G) + (31-B)
    """
    l1_black = r + g + b
    l1_white = (31 - r) + (63 - g) + (31 - b)
    return (l1_black >= config.COLOR_L1_MIN_FROM_BLACK and
            l1_white >= config.COLOR_L1_MIN_FROM_WHITE)


def filter_and_force_outer_ring(grid, grid_cols, grid_rows, config):
    """
    Apply usability filter to every cell, then unconditionally force all cells
    in the outer ring (row 0, last row, col 0, last col) to usable=True and
    override their colour to pure white.

    The subsequent mark_anchor_cells prepass forces the entire outer ring to
    ANCHOR=True, so every outer-ring cell is rendered as a pure sq×sq white
    square with no growth in either direction.  This gives:
      • A clean uniform white border around the encoded image.
      • A reliable NORMAL×NORMAL size reference at every row/column boundary.
      • A guaranteed Manchester chain reset at every edge.
    """
    C_PURE_WHITE = components_to_rgb565(31, 63, 31)

    for row in range(grid_rows):
        for col in range(grid_cols):
            rect = grid[row][col]
            r, g, b = rgb565_to_components(rect['color'])
            rect['usable'] = _color_is_usable(r, g, b, config)

    # Force outer ring
    outer_coords = set()
    for col in range(grid_cols):
        outer_coords.add((0, col))
        outer_coords.add((grid_rows - 1, col))
    for row in range(grid_rows):
        outer_coords.add((row, 0))
        outer_coords.add((row, grid_cols - 1))

    for (row, col) in outer_coords:
        grid[row][col]['usable'] = True
        grid[row][col]['color']  = C_PURE_WHITE   # render white in GT and encoded


def sync_usable_flags(grid, grid_cols, grid_rows):
    """
    Propagate the per-cell 'usable' flag to the directional variants.

    Rules applied in order:
      1. Copy usable → usable_HORIZONTAL, usable_VERTICAL.
      2. In each row, find runs of contiguous usable_HORIZONTAL cells.
         Any run of length exactly 1 cannot form an anchor+data pair, so
         set usable_HORIZONTAL=False for that lone cell.
      3. Repeat for columns → usable_VERTICAL.

    Isolated singles that get demoted here are flagged as GAP cells and
    receive a randomised state during encoding.
    """
    # Step 1 — copy base flag
    for row in range(grid_rows):
        for col in range(grid_cols):
            grid[row][col]['usable_HORIZONTAL'] = grid[row][col]['usable']
            grid[row][col]['usable_VERTICAL']   = grid[row][col]['usable']

    # Step 2 — demote horizontal singletons
    for row in range(grid_rows):
        usable_h = [grid[row][col]['usable_HORIZONTAL'] for col in range(grid_cols)]
        col = 0
        while col < grid_cols:
            if usable_h[col]:
                run_start = col
                while col < grid_cols and usable_h[col]:
                    col += 1
                run_len = col - run_start
                if run_len == 1:
                    grid[row][run_start]['usable_HORIZONTAL'] = False
            else:
                col += 1

    # Step 3 — demote vertical singletons
    for col_i in range(grid_cols):
        usable_v = [grid[row][col_i]['usable_VERTICAL'] for row in range(grid_rows)]
        row = 0
        while row < grid_rows:
            if usable_v[row]:
                run_start = row
                while row < grid_rows and usable_v[row]:
                    row += 1
                run_len = row - run_start
                if run_len == 1:
                    grid[run_start][col_i]['usable_VERTICAL'] = False
            else:
                row += 1


def mark_anchor_cells(grid, grid_cols, grid_rows):
    """
    Prepass: mark every cell that must be ANCHOR=True and force both
    HORIZONTAL_state and VERTICAL_state to NORMAL for those cells.

    Two sources of anchors:

    1. Outer ring (row 0, last row, col 0, last col) — every cell.
       The entire outer ring is forced ANCHOR=True unconditionally.
       This guarantees:
         • The outer ring is always pure sq×sq white with no growth in
           any direction — the encoded image has a clean uniform white border.
         • Every outer-ring cell is a reliable NORMAL×NORMAL size reference
           for the decoder regardless of photo content or direction.
         • The Manchester chain always has a clean reset point at every
           row/column boundary.

    2. Interior Manchester anchors — first cell of each contiguous
       usable_HORIZONTAL run of ≥ 2 in each interior row, and first cell
       of each contiguous usable_VERTICAL run of ≥ 2 in each interior column.
       (Outer-ring cells are already marked so need not be re-examined.)

    Must be called AFTER sync_usable_flags and BEFORE manchester_encode_grid.

    Note: two consecutive ANCHOR cells are handled naturally by the Manchester
    passes — neither consumes a bit, prev_state resets at each one.

    Returns the total count of anchor cells.
    """
    # Step 1 — force entire outer ring
    for col in range(grid_cols):
        grid[0][col]['ANCHOR']            = True
        grid[grid_rows - 1][col]['ANCHOR'] = True
    for row in range(grid_rows):
        grid[row][0]['ANCHOR']            = True
        grid[row][grid_cols - 1]['ANCHOR'] = True

    # Step 2 — mark interior H anchors (skip outer rows — already marked)
    for row in range(1, grid_rows - 1):
        usable_h = [grid[row][col]['usable_HORIZONTAL'] for col in range(grid_cols)]
        for col in find_anchor_indices(usable_h):
            grid[row][col]['ANCHOR'] = True

    # Step 3 — mark interior V anchors (skip outer cols — already marked)
    for col in range(1, grid_cols - 1):
        usable_v = [grid[row][col]['usable_VERTICAL'] for row in range(grid_rows)]
        for row in find_anchor_indices(usable_v):
            grid[row][col]['ANCHOR'] = True

    # Force both states to NORMAL for every anchor
    n = sum(1 for r in grid for c in r if c['ANCHOR'])
    for row in grid:
        for rect in row:
            if rect['ANCHOR']:
                rect['HORIZONTAL_state'] = Config.NORMAL
                rect['VERTICAL_state']   = Config.NORMAL
    return n


def find_anchor_indices(usable_list):
    """
    Return the set of indices that are the first element of each contiguous
    run of ≥ 2 True values.  These are the ANCHOR positions.
    """
    anchors = set()
    i = 0
    while i < len(usable_list):
        if usable_list[i]:
            run_start = i
            while i < len(usable_list) and usable_list[i]:
                i += 1
            run_len = i - run_start
            if run_len >= 2:
                anchors.add(run_start)
        else:
            i += 1
    return anchors


# =============================================================================
# STEP 5 — MANCHESTER ENCODE
# =============================================================================

def manchester_encode_grid(grid, grid_cols, grid_rows, bits, config):
    """
    Encode the bit stream into the grid using differential Manchester coding.

    Prepass mark_anchor_cells() has already set ANCHOR=True on every cell
    that is a Manchester anchor in either direction, and has forced both
    HORIZONTAL_state and VERTICAL_state to NORMAL for those cells.

    Horizontal pass (row by row, left → right):
      For each row, find anchor positions (first of each usable_HORIZONTAL
      run of ≥ 2).  Any cell with ANCHOR=True is treated as an anchor
      regardless of whether it was independently identified as an H-anchor
      in this row — it keeps HORIZONTAL_state=NORMAL and does NOT consume
      a bit.  prev_state is reset to NORMAL at every ANCHOR cell.
      Non-usable_HORIZONTAL cells → GAP_HORIZONTAL=True, state randomised
      (unless ANCHOR=True, in which case state stays NORMAL).

    Vertical pass (column by column, top → bottom): identical logic using
      usable_VERTICAL and VERTICAL_state.

    H and V are independent channels — each starts encoding from bit 0
    of the RS codeword.  This gives clean separation: both channels carry
    the full message independently, and the decoder can use either or both.

    Bits are cycled so the full grid capacity is always used.

    Note: two consecutive ANCHOR cells are handled naturally — neither
    consumes a bit and prev_state is reset at each one, so the Manchester
    chain simply restarts at the first non-anchor data cell.
    """
    bit_idx = 0
    n_bits  = len(bits)

    # ── Horizontal ───────────────────────────────────────────────────────────
    for row in range(grid_rows):
        usable_h = [grid[row][col]['usable_HORIZONTAL'] for col in range(grid_cols)]
        h_anchors = find_anchor_indices(usable_h)
        prev_state = Config.NORMAL

        for col in range(grid_cols):
            rect = grid[row][col]

            # Unified ANCHOR: not usable_H but still an anchor in the other
            # direction — treat as non-data, keep state NORMAL (already set).
            if rect['ANCHOR']:
                rect['ANCHOR_HORIZONTAL'] = col in h_anchors
                rect['GAP_HORIZONTAL']    = False
                # HORIZONTAL_state already forced NORMAL by mark_anchor_cells
                prev_state = Config.NORMAL
                continue

            if not usable_h[col]:
                rect['GAP_HORIZONTAL']    = True
                rect['ANCHOR_HORIZONTAL'] = False
                rect['HORIZONTAL_state']  = random.randint(0, 1)
                continue

            if col in h_anchors:
                rect['ANCHOR_HORIZONTAL'] = True
                rect['GAP_HORIZONTAL']    = False
                rect['HORIZONTAL_state']  = Config.NORMAL
                prev_state = Config.NORMAL
            else:
                rect['ANCHOR_HORIZONTAL'] = False
                rect['GAP_HORIZONTAL']    = False
                bit = bits[bit_idx % n_bits]
                bit_idx += 1
                new_state = (1 - prev_state) if bit else prev_state
                rect['HORIZONTAL_state'] = new_state
                prev_state = new_state

    # ── Vertical ─────────────────────────────────────────────────────────────
    # Independent channel: reset bit_idx so V encodes the same codeword
    # from bit 0, giving H and V clean separation with no phase overlap.
    bit_idx = 0
    for col in range(grid_cols):
        usable_v = [grid[row][col]['usable_VERTICAL'] for row in range(grid_rows)]
        v_anchors = find_anchor_indices(usable_v)
        prev_state = Config.NORMAL

        for row in range(grid_rows):
            rect = grid[row][col]

            # Unified ANCHOR: keep state NORMAL, reset chain.
            if rect['ANCHOR']:
                rect['ANCHOR_VERTICAL'] = row in v_anchors
                rect['GAP_VERTICAL']    = False
                # VERTICAL_state already forced NORMAL by mark_anchor_cells
                prev_state = Config.NORMAL
                continue

            if not usable_v[row]:
                rect['GAP_VERTICAL']    = True
                rect['ANCHOR_VERTICAL'] = False
                rect['VERTICAL_state']  = random.randint(0, 1)
                continue

            if row in v_anchors:
                rect['ANCHOR_VERTICAL'] = True
                rect['GAP_VERTICAL']    = False
                rect['VERTICAL_state']  = Config.NORMAL
                prev_state = Config.NORMAL
            else:
                rect['ANCHOR_VERTICAL'] = False
                rect['GAP_VERTICAL']    = False
                bit = bits[bit_idx % n_bits]
                bit_idx += 1
                new_state = (1 - prev_state) if bit else prev_state
                rect['VERTICAL_state'] = new_state
                prev_state = new_state


# =============================================================================
# STEP 6 — RENDER OUTPUTS
# =============================================================================

def render_gt(bmp_data, width, height, offset, grid, grid_cols, grid_rows, config):
    """
    Render the ground-truth mosaic BMP: each square is painted in its flat
    colour (outer ring = white), no growth applied.  Black gaps and border.
    """
    sq  = config.RECT_SIZE
    canvas = make_blank_canvas(bmp_data, width, height, offset, fill_color=C_BLACK)

    for row in range(grid_rows):
        for col in range(grid_cols):
            rect = grid[row][col]
            color = rect['color']
            draw_filled_rect(canvas, width, height, offset,
                             rect['top_x'], rect['top_y'],
                             rect['top_x'] + sq, rect['top_y'] + sq,
                             color)
    return canvas


def render_encoded(bmp_data, width, height, offset, grid, grid_cols, grid_rows, config):
    """
    Render the encoded BMP: each square is painted in its flat colour then
    grown taller (HORIZONTAL) and/or wider (VERTICAL) by delta pixels when the
    corresponding state is GROWN.  Growth directions are crossed so that the
    size change is perpendicular to the scan direction, making it easier for
    a human to spot: scanning left→right, height changes are obvious;
    scanning top→down, width changes are obvious.
    Growth is clamped to stay within the border.
    """
    sq    = config.RECT_SIZE
    delta = config.DELTA
    bw    = config.BORDER_WIDTH
    canvas = make_blank_canvas(bmp_data, width, height, offset, fill_color=C_BLACK)

    for row in range(grid_rows):
        for col in range(grid_cols):
            rect  = grid[row][col]
            color = rect['color']
            tx, ty = rect['top_x'], rect['top_y']

            # Crossed: HORIZONTAL scan (L→R) encodes via height (vertical growth),
            #          VERTICAL   scan (T→D) encodes via width  (horizontal growth).
            w = sq + (delta if rect['VERTICAL_state']   == Config.GROWN else 0)
            h = sq + (delta if rect['HORIZONTAL_state'] == Config.GROWN else 0)

            # Clamp: never paint over the black border
            x1 = min(tx + w, width  - bw)
            y1 = min(ty + h, height - bw)

            draw_filled_rect(canvas, width, height, offset, tx, ty, x1, y1, color)
    return canvas


# =============================================================================
# STEP 7 — DEBUG IMAGES
# =============================================================================

def write_grayscale_debug(bmp_data, width, height, offset,
                           grid, grid_cols, grid_rows, config, path):
    """
    encode_02_grayscale.bmp — each square rendered as its greyscale luminance.
    Helps verify that square colours are being sampled correctly.
    """
    sq     = config.RECT_SIZE
    canvas = make_blank_canvas(bmp_data, width, height, offset, fill_color=C_BLACK)

    for row in range(grid_rows):
        for col in range(grid_cols):
            rect = grid[row][col]
            r, g, b = rgb565_to_components(rect['color'])
            l8  = int(0.299 * r * (255/31) + 0.587 * g * (255/63) + 0.114 * b * (255/31))
            gr  = round(l8 * 31 / 255)
            gg  = round(l8 * 63 / 255)
            g565 = components_to_rgb565(gr, gg, gr)
            draw_filled_rect(canvas, width, height, offset,
                             rect['top_x'], rect['top_y'],
                             rect['top_x'] + sq, rect['top_y'] + sq,
                             g565)
    write_bmp(bmp_data, canvas, width, height, offset, path)


def write_binarize_debug(bmp_data, width, height, offset,
                          grid, grid_cols, grid_rows, config, path):
    """
    encode_03_binarize.bmp
    White = usable_HORIZONTAL OR usable_VERTICAL.
    Black = filtered (neither direction usable).
    """
    sq     = config.RECT_SIZE
    canvas = make_blank_canvas(bmp_data, width, height, offset, fill_color=C_BLACK)

    for row in range(grid_rows):
        for col in range(grid_cols):
            rect  = grid[row][col]
            color = C_WHITE if (rect['usable_HORIZONTAL'] or rect['usable_VERTICAL']) else C_BLACK
            draw_filled_rect(canvas, width, height, offset,
                             rect['top_x'], rect['top_y'],
                             rect['top_x'] + sq, rect['top_y'] + sq,
                             color)
    write_bmp(bmp_data, canvas, width, height, offset, path)


def write_encoding_debug(bmp_data, width, height, offset,
                          grid, grid_cols, grid_rows, config,
                          direction, path):
    """
    encode_04_encoding.bmp  (direction='HORIZONTAL')
    encode_04v_encoding.bmp (direction='VERTICAL')

    Each square is drawn showing ONLY the growth for the direction being
    visualised — HORIZONTAL shows height growth only, VERTICAL shows width
    growth only.  This ensures RED (GROWN) squares are visibly bigger and
    YELLOW (NORMAL) squares stay at base size, without confusion from the
    other direction's growth.

    Colour legend:
      GREEN   = ANCHOR (unified: anchor in either direction) — always sq×sq
      BLACK   = FILTERED (not usable in this direction) — always sq×sq
      RED     = GROWN data square — drawn at actual grown size
      YELLOW  = NORMAL data square — drawn at sq×sq

    Bit overlay on RED / YELLOW squares only:
      white dot = bit 0  (no state transition from previous)
      black dot = bit 1  (state transition from previous)
    Dot is centred on the actual rendered rectangle's centre.

    Growth clamped to stay within border, matching render_encoded behaviour.
    """
    sq       = config.RECT_SIZE
    delta    = config.DELTA
    bw       = config.BORDER_WIDTH
    usable_k = f'usable_{direction}'
    state_k  = f'{direction}_state'
    dot_r    = max(2, sq // 8)

    canvas = make_blank_canvas(bmp_data, width, height, offset, fill_color=C_BLACK)

    if direction == 'HORIZONTAL':
        outers = range(grid_rows)
        inners = range(grid_cols)
        get_rect = lambda o, i: grid[o][i]
    else:
        outers = range(grid_cols)
        inners = range(grid_rows)
        get_rect = lambda o, i: grid[i][o]

    for outer in outers:
        prev_state = Config.NORMAL

        for inner in inners:
            rect = get_rect(outer, inner)
            tx, ty = rect['top_x'], rect['top_y']

            # Compute rendered size showing ONLY the growth for this direction.
            # This makes RED squares visibly bigger and YELLOW squares normal-sized,
            # regardless of the other direction's state.
            # Crossed encoding: HORIZONTAL→height, VERTICAL→width.
            if direction == 'HORIZONTAL':
                rw = sq
                rh = sq + (delta if rect['HORIZONTAL_state'] == Config.GROWN else 0)
            else:
                rw = sq + (delta if rect['VERTICAL_state'] == Config.GROWN else 0)
                rh = sq
            x1 = min(tx + rw, width  - bw)
            y1 = min(ty + rh, height - bw)
            # Centre of the actual rendered rectangle
            cx = (tx + x1) // 2
            cy = (ty + y1) // 2

            if rect['ANCHOR']:
                # ANCHOR — always sq×sq (both states NORMAL by prepass).
                # Checked BEFORE usable_k: a cell can be ANCHOR=True in the
                # other direction while usable_k is False for this direction
                # (e.g. a V-anchor on the bottom row that is not usable_HORIZONTAL).
                # It must still show green — it encodes no data and grows nowhere.
                draw_filled_rect(canvas, width, height, offset,
                                 tx, ty, tx + sq, ty + sq, C_GREEN)
                prev_state = Config.NORMAL
                continue

            if not rect[usable_k]:
                # FILTERED in this direction — not an anchor, not a data cell.
                draw_filled_rect(canvas, width, height, offset,
                                 tx, ty, tx + sq, ty + sq, C_BLACK)
                continue

            # Data square — draw at actual encoded size
            state = rect[state_k]
            sq_color = C_RED if state == Config.GROWN else C_YELLOW
            draw_filled_rect(canvas, width, height, offset, tx, ty, x1, y1, sq_color)

            # Overlay bit dot centred on actual rendered rect
            bit = 1 if state != prev_state else 0
            dot_color = C_BLACK if bit else C_WHITE
            draw_dot(canvas, width, height, offset, cx, cy, dot_color, r=dot_r)

            prev_state = state

    write_bmp(bmp_data, canvas, width, height, offset, path)


# =============================================================================
# STEP 8 — METADATA JSON
# =============================================================================

def make_meta(grid, grid_cols, grid_rows, width, height, config):
    """
    Serialise the full grid data structure and config to a JSON-serialisable dict.
    This is the reference used by the decoder.
    """
    n_usable   = sum(1 for row in grid for c in row if c['usable'])
    n_filtered = grid_rows * grid_cols - n_usable

    grid_serial = []
    for row in range(grid_rows):
        row_serial = []
        for col in range(grid_cols):
            rect = grid[row][col]
            row_serial.append({k: (int(v) if isinstance(v, bool) else v)
                                for k, v in rect.items()})
        grid_serial.append(row_serial)

    return {
        'config': {
            'square': config.RECT_SIZE,
            'gap':    config.RECT_SPACING,
            'border': config.BORDER_WIDTH,
            'delta':  config.DELTA,
        },
        'width':      width,
        'height':     height,
        'grid_cols':  grid_cols,
        'grid_rows':  grid_rows,
        'n_usable':   n_usable,
        'n_filtered': n_filtered,
        'grid':       grid_serial,
    }


# =============================================================================
# MAIN
# =============================================================================

def main():
    args   = parse_args()
    config = Config()
    config.RECT_SIZE    = args.square
    config.RECT_SPACING = args.gap
    config.DELTA        = args.delta
    config.BORDER_WIDTH = args.border
    config.BG_TOLERANCE = args.bg_tolerance
    config.DEBUG_FILE_PATH = args.debug_file_path

    os.makedirs(config.DEBUG_FILE_PATH.rstrip('\\/'), exist_ok=True)

    log_path = debug_path(config, 'debug_encode_log.txt')
    open(log_path, 'w').close()

    def log(msg):
        print(msg)
        with open(log_path, 'a', encoding='utf-8') as f:
            f.write(str(msg) + '\n')

    log('=== MEASLES Encoder ===')
    log(f'  image={args.image}  message={args.message}')
    log(f'  square={args.square}  gap={args.gap}  border={args.border}'
        f'  delta={args.delta}  bg_tolerance={args.bg_tolerance}')

    # ── Step 1: Read message ───────────────────────────────────────────────
    log('\n[Step 1] Reading message...')
    with open(args.message, 'rb') as f:
        raw_msg = f.read()
    msg_bytes = raw_msg[:config.MESSAGE_SIZE]
    log(f'  Message ({len(msg_bytes)} bytes): {repr(msg_bytes[:60])}')

    encoded_bytes = rs_encode(msg_bytes)
    bits          = bytes_to_bits(encoded_bytes)
    log(f'  RS encoded: {len(encoded_bytes)} bytes → {len(bits)} bits')
    log(f'  First 64 bits: {"".join(str(b) for b in bits[:64])}')

    # ── Step 2: Read source image ──────────────────────────────────────────
    log('\n[Step 2] Reading source image...')
    bmp_data, width, height, offset = read_image(args.image)
    log(f'  {width}×{height}  pixel_offset={offset}')

    # ── Step 3: Pad image to fit grid ──────────────────────────────────────
    log('\n[Step 3] Padding image to fit grid...')
    bmp_data, width, height, offset, grid_cols, grid_rows = pad_image(
        bmp_data, width, height, offset, config)
    log(f'  Grid: {grid_cols} cols × {grid_rows} rows  ({grid_cols*grid_rows} cells)')
    log(f'  Image after pad: {width}×{height}')
    write_bmp(bmp_data, bmp_data, width, height, offset,
              debug_path(config, 'encode_01_original.bmp'))
    log('  → encode_01_original.bmp')

    # ── Step 4: Build grid ─────────────────────────────────────────────────
    log('\n[Step 4] Building grid and computing square colours...')
    grid = build_grid(bmp_data, width, height, offset, grid_cols, grid_rows, config)
    write_grayscale_debug(bmp_data, width, height, offset,
                          grid, grid_cols, grid_rows, config,
                          debug_path(config, 'encode_02_grayscale.bmp'))
    log('  → encode_02_grayscale.bmp')

    # ── Step 5: Filter + force outer ring ─────────────────────────────────
    log('\n[Step 5] Filtering usable squares and forcing outer ring to white...')
    filter_and_force_outer_ring(grid, grid_cols, grid_rows, config)
    sync_usable_flags(grid, grid_cols, grid_rows)

    n_usable   = sum(1 for row in grid for c in row if c['usable'])
    n_uh       = sum(1 for row in grid for c in row if c['usable_HORIZONTAL'])
    n_uv       = sum(1 for row in grid for c in row if c['usable_VERTICAL'])
    n_filtered = grid_rows * grid_cols - n_usable
    log(f'  usable={n_usable}  filtered={n_filtered}')
    log(f'  usable_HORIZONTAL={n_uh}  usable_VERTICAL={n_uv}')

    write_binarize_debug(bmp_data, width, height, offset,
                         grid, grid_cols, grid_rows, config,
                         debug_path(config, 'encode_03_binarize.bmp'))
    log('  → encode_03_binarize.bmp')

    # ── Step 5b: Mark unified anchor cells ────────────────────────────────
    log('\n[Step 5b] Marking unified anchor cells (ANCHOR=True in either direction)...')
    n_anchors = mark_anchor_cells(grid, grid_cols, grid_rows)
    log(f'  Total ANCHOR cells={n_anchors}  (both H_state and V_state forced NORMAL)')
    log(f'  These cells render as pure sq×sq — clean size reference for decoder.')

    # ── Step 6: Manchester encode ──────────────────────────────────────────
    log('\n[Step 6] Manchester encoding...')
    manchester_encode_grid(grid, grid_cols, grid_rows, bits, config)

    n_grown_h = sum(1 for row in grid for c in row
                    if c['usable_HORIZONTAL'] and not c['ANCHOR']
                    and c['HORIZONTAL_state'] == Config.GROWN)
    n_grown_v = sum(1 for row in grid for c in row
                    if c['usable_VERTICAL'] and not c['ANCHOR']
                    and c['VERTICAL_state'] == Config.GROWN)
    n_anchor_h = sum(1 for row in grid for c in row if c['ANCHOR_HORIZONTAL'])
    n_anchor_v = sum(1 for row in grid for c in row if c['ANCHOR_VERTICAL'])
    log(f'  ANCHOR_H={n_anchor_h}  ANCHOR_V={n_anchor_v}  ANCHOR_unified={n_anchors}')
    log(f'  GROWN_H={n_grown_h}    GROWN_V={n_grown_v}')

    # ── Log H and V bit streams as hex strings ──────────────────────────────
    # Extract the data bits in the same order the decoder will read them:
    # H: row by row, left → right, skipping anchors and GAP cells.
    # V: column by column, top → bottom, skipping anchors and GAP cells.
    def _extract_encoded_bits(direction):
        usable_k = f'usable_{direction}'
        state_k  = f'{direction}_state'
        data_bits = []
        if direction == 'HORIZONTAL':
            for row in range(grid_rows):
                usable_h = [grid[row][col][usable_k] for col in range(grid_cols)]
                h_anch   = find_anchor_indices(usable_h)
                prev_state = Config.NORMAL
                for col in range(grid_cols):
                    rect = grid[row][col]
                    if rect['ANCHOR']:
                        prev_state = Config.NORMAL
                        continue
                    if not usable_h[col]:
                        continue   # GAP cell — no bit
                    if col in h_anch:
                        prev_state = Config.NORMAL
                        continue   # anchor — no bit
                    state = rect[state_k]
                    bit = 1 if state != prev_state else 0
                    data_bits.append(bit)
                    prev_state = state
        else:
            for col in range(grid_cols):
                usable_v = [grid[row][col][usable_k] for row in range(grid_rows)]
                v_anch   = find_anchor_indices(usable_v)
                prev_state = Config.NORMAL
                for row in range(grid_rows):
                    rect = grid[row][col]
                    if rect['ANCHOR']:
                        prev_state = Config.NORMAL
                        continue
                    if not usable_v[row]:
                        continue   # GAP cell — no bit
                    if row in v_anch:
                        prev_state = Config.NORMAL
                        continue   # anchor — no bit
                    state = rect[state_k]
                    bit = 1 if state != prev_state else 0
                    data_bits.append(bit)
                    prev_state = state
        return data_bits

    def _bits_to_hex(bit_list):
        """Pack bits (MSB first) into bytes and return hex string."""
        result = []
        for i in range(0, len(bit_list), 8):
            byte_bits = bit_list[i:i+8]
            # Pad to 8 bits if last chunk is short
            byte_bits = byte_bits + [0] * (8 - len(byte_bits))
            val = 0
            for b in byte_bits:
                val = (val << 1) | b
            result.append(val)
        return bytes(result).hex()

    h_data_bits = _extract_encoded_bits('HORIZONTAL')
    v_data_bits = _extract_encoded_bits('VERTICAL')
    log(f'\n  Encoded H data bits: {len(h_data_bits)}  ({len(h_data_bits)//8} bytes)')
    log(f'  H hex: {_bits_to_hex(h_data_bits)}')
    log(f'\n  Encoded V data bits: {len(v_data_bits)}  ({len(v_data_bits)//8} bytes)')
    log(f'  V hex: {_bits_to_hex(v_data_bits)}')

    # Encoding debug images
    write_encoding_debug(bmp_data, width, height, offset,
                         grid, grid_cols, grid_rows, config,
                         'HORIZONTAL',
                         debug_path(config, 'encode_04_encoding.bmp'))
    log('  → encode_04_encoding.bmp  (GREEN=anchor  BLACK=filtered  RED=grown  YELLOW=normal)')
    log('                              white dot inside square = bit 0  black dot = bit 1')

    write_encoding_debug(bmp_data, width, height, offset,
                         grid, grid_cols, grid_rows, config,
                         'VERTICAL',
                         debug_path(config, 'encode_04v_encoding.bmp'))
    log('  → encode_04v_encoding.bmp (VERTICAL encoding, same legend)')

    # ── Step 7: Render and write outputs ───────────────────────────────────
    log('\n[Step 7] Rendering and writing outputs...')

    gt_canvas = render_gt(bmp_data, width, height, offset,
                          grid, grid_cols, grid_rows, config)
    write_bmp(bmp_data, gt_canvas, width, height, offset, args.GT)
    log(f'  GT → {args.GT}')

    enc_canvas = render_encoded(bmp_data, width, height, offset,
                                grid, grid_cols, grid_rows, config)
    write_bmp(bmp_data, enc_canvas, width, height, offset, args.encoded_bmp)
    log(f'  encoded_bmp → {args.encoded_bmp}')

    # ── Step 8: Write metadata JSON ────────────────────────────────────────
    log('\n[Step 8] Writing GTmeta JSON...')
    meta = make_meta(grid, grid_cols, grid_rows, width, height, config)
    with open(args.GTmeta, 'w', encoding='utf-8') as f:
        json.dump(meta, f, indent=2)
    log(f'  GTmeta → {args.GTmeta}')
    log(f'  n_usable={meta["n_usable"]}  n_filtered={meta["n_filtered"]}')

    # ── Summary ────────────────────────────────────────────────────────────
    log('\n=== Encoding complete ===')
    log(f'  Grid: {grid_cols}×{grid_rows}  cells={grid_cols*grid_rows}')
    log(f'  Message bits: {len(bits)}  Grid capacity > {len(bits)} bits = '
        f'{grid_cols*grid_rows - n_anchor_h} H data slots')
    log(f'  Debug output → {config.DEBUG_FILE_PATH}')
    log('    encode_01_original.bmp    source image (possibly padded)')
    log('    encode_02_grayscale.bmp   greyscale square mosaic')
    log('    encode_03_binarize.bmp    white=usable  black=filtered')
    log('    encode_04_encoding.bmp    H encoding: green=anchor  red=grown  yellow=normal')
    log('    encode_04v_encoding.bmp   V encoding: same legend')
    log('    debug_encode_log.txt      full encode log')


if __name__ == '__main__':
    main()