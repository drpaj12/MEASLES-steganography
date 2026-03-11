#!/usr/bin/env python3
"""
MEASLES Steganography Decoder
==============================
Decodes a MEASLES-encoded 16-bit RGB565 BMP image.

All decode modes (Perfect, Rotated, RS, SPRS) use the same automated
detection pipeline.  The encoded image has a white outer ring for anchor
cells and a black fiducial border defining the image extent.

Two decode paths:

  Automated (Steps 1–10):
    Load GT → quantise → border detection → BFS grid discovery →
    pixel-count state classifier → Manchester decode → RS decode.

  Human-assisted (SPRS --interactive, or BLIND):
    Step 1  — 4-corner picker: 5 clicks × 4 corners → bilinear transform.
    Step 1b — Border midpoint pick: 4 clicks → two-pass rectification
              (perspective warp + radial Brown-Conrady undistortion).
    SPRS Step 2 — Row-by-row H decode: transparent square overlays,
              click GROWN cells; prev rows stay visible as context.
    SPRS Step 3 — Column-by-column V decode: same for columns.
    BLIND Step 2 — Outer ring verification: toggle off damaged cells.
    BLIND Step 3 — H pass: click each cell through
              GROWN → NO CHANGE → ANCHOR → OFF.
              Only GROWN/NO CHANGE emit bits; OFF skips with no effect
              on prev_state so the decode position never shifts spuriously.
    BLIND Step 4 — V pass: same, columns left→right.
    Step 4/5 — RS decode: H and V bits decoded independently.

Detection uses a quantised level map (integer indices 0..N-1 per pixel)
rather than RGB565 pixel values.  WHY: exact integer comparison is
colour-independent — the same physical square size always yields the same
pixel count regardless of the original colour.

Automated pipeline steps
------------------------
 1. Load GTmeta → reconstruct GT grid.
 2. Read encoded input image.
 3. Greyscale debug image.
 4. Quantise to N grey levels, apply gap threshold, build level map.
 5. Detect black border → rotation angle.  Locate [0,0] white corner.
 6. BFS grid discovery with affine self-calibration.
 7. Grid role debug images (pre-state).
 8. Measure GROWN/NORMAL via two-stage pixel-count classifier.
 9. Grid role debug images (post-state).
10. Differential Manchester decode → RS error correction → message.

Debug files (all written to --debug_file_path):
  decode_01_gt_log.txt              GT grid structure dump
  decode_02_grayscale.bmp           greyscale of input image
  decode_03_quant_NN.bmp            raw quantised image
  decode_03_quant_NN_thresh.bmp     thresholded (detection image)
  decode_03_rectified.bmp           rectified image after midpoint pick
  decode_04_encoding.bmp            H debug from measured decode states
  decode_04v_encoding.bmp           V debug from measured decode states
  decode_05_border_corner.bmp       border + corner square overlay
  decode_07h_grid.bmp               H grid roles after BFS
  decode_07v_grid.bmp               V grid roles after BFS
  decode_08_states.bmp              per-cell (H,V) state pixel footprints
  decode_08_grid_dump.txt           per-cell alignment diagnostics
  decode_09h_grid.bmp               H grid roles after measurement
  decode_09v_grid.bmp               V grid roles after measurement
  decode_meta.json                  accuracy + decoded message
  debug_decode_log.txt              full step-by-step log

Comment rules:
  Rule 1 — Names explain What.
  Rule 2 — Code explains How.
  Rule 3 — Comments explain Why.
"""

import argparse
import collections
import copy
import json
import math
import os
import struct

from error_correction import rs_decode, bytes_to_bits, bits_to_bytes, get_message_bits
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
    RECT_SIZE    = None
    RECT_SPACING = None
    DELTA        = None
    BORDER_WIDTH = None
    MESSAGE_SIZE   = 30
    RS_ERROR_BYTES = 8
    NORMAL = 0
    GROWN  = 1
    QUANT_LEVEL = 8
    INTERACTIVE = False
    MODE        = None
    DEBUG_FILE_PATH = 'DEBUG_DEC_OUTPUTS'
    # Legacy fields — kept for CLI backwards compatibility, not used in pipeline
    BG_TOLERANCE    = None
    FLOOD_TOLERANCE = None


# =============================================================================
# CLI
# =============================================================================

def parse_args():
    p = argparse.ArgumentParser(description='MEASLES Steganography Decoder')
    p.add_argument('--mode',      required=True,
                   choices=['Perfect', 'Rotated', 'RS', 'SPRS', 'BLIND'])
    p.add_argument('--message',   required=True)
    p.add_argument('--image',     required=True)
    p.add_argument('--GT',        default=None,
                   help='Ground-truth BMP (not required for BLIND mode)')
    p.add_argument('--GTmeta',    default=None,
                   help='Ground-truth metadata JSON (not required for BLIND mode)')
    p.add_argument('--tolerance', type=int, default=6,
                   help='(Legacy, unused) Near-black threshold — level map replaced this')
    p.add_argument('--quant_level', type=int, default=8,
                   help='Quantisation step count for grid detection (default 8)')
    p.add_argument('--flood_tolerance', type=int, default=12,
                   help='(Legacy, unused) Colour-match flood-fill tolerance — level map replaced this')
    p.add_argument('--interactive', action='store_true', default=False,
                   help='Show interactive corner picker if auto-detection fails or is uncertain')
    p.add_argument('--debug_file_path', default='DEBUG_DEC_OUTPUTS')
    return p.parse_args()


# =============================================================================
# SMALL UTILITIES
# =============================================================================

def debug_path(cfg, filename):
    return os.path.join(cfg.DEBUG_FILE_PATH.rstrip('\\/'), filename)


def write_bmp(src_data, pixel_buf, width, height, offset, path):
    pixel_size = get_bmp_row_size(width) * height
    header = copy_bmp_header_and_patch(src_data, width, height, pixel_size)
    write_bmp_file(path, bytes(header) + bytes(pixel_buf[offset: offset + pixel_size]))


def make_blank(src_data, width, height, offset, fill=0):
    canvas = bytearray(src_data)
    for y in range(height):
        for x in range(width):
            set_pixel_at(canvas, width, height, offset, x, y, fill)
    return canvas


# ── Level-map pixel queries ──────────────────────────────────────────────────
# The level map stores integer quantisation indices (0..N-1) per pixel.
# All detection uses the level map rather than RGB565 pixel values because
# exact integer comparison is colour-independent (see build_level_map WHY).

def lm_is_black(level_map, w, x, y):
    """Level 0 = black (gap/background/filtered)."""
    return level_map[y * w + x] == 0

def lm_is_white(level_map, w, n_steps, x, y):
    """Highest level = white."""
    return level_map[y * w + x] == n_steps - 1


def find_runs(lst):
    """Return [(start, length)] for contiguous True runs."""
    runs, i = [], 0
    while i < len(lst):
        if lst[i]:
            j = i
            while j < len(lst) and lst[j]:
                j += 1
            runs.append((i, j - i))
            i = j
        else:
            i += 1
    return runs


def find_anchor_indices(usable_list):
    anchors = set()
    for start, length in find_runs(usable_list):
        if length >= 2:
            anchors.add(start)
    return anchors


# =============================================================================
# COLOUR CONSTANTS
# =============================================================================

C_BLACK   = components_to_rgb565(0,  0,  0)
C_WHITE   = components_to_rgb565(31, 63, 31)
C_GREEN   = components_to_rgb565(0,  50,  0)
C_RED     = components_to_rgb565(31,  0,  0)
C_YELLOW  = components_to_rgb565(31, 63,  0)
C_CYAN    = components_to_rgb565(0,  63, 31)
C_MAGENTA = components_to_rgb565(31,  0, 31)
C_BLUE    = components_to_rgb565(0,   0, 31)


def draw_filled_rect(canvas, w, h, off, x0, y0, x1, y1, color):
    for y in range(max(0, y0), min(h, y1)):
        for x in range(max(0, x0), min(w, x1)):
            set_pixel_at(canvas, w, h, off, x, y, color)


def draw_dot(canvas, w, h, off, cx, cy, color, r=3):
    for dy in range(-r, r+1):
        for dx in range(-r, r+1):
            if dx*dx + dy*dy <= r*r:
                set_pixel_at(canvas, w, h, off, cx+dx, cy+dy, color)


def draw_seg(canvas, w, h, off, x0, y0, x1, y1, color):
    """Bresenham line."""
    dx = abs(x1-x0); dy = abs(y1-y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx - dy
    while True:
        if 0 <= x0 < w and 0 <= y0 < h:
            set_pixel_at(canvas, w, h, off, x0, y0, color)
        if x0 == x1 and y0 == y1:
            break
        e2 = 2 * err
        if e2 > -dy: err -= dy; x0 += sx
        if e2 <  dx: err += dx; y0 += sy


# =============================================================================
# STEP 1 — LOAD GT GRID
# =============================================================================

def load_gt_grid(meta, config, log):
    """
    Reconstruct the full GT grid data structure from GTmeta JSON.
    All usability, anchor, and state flags are loaded from the JSON exactly
    as written by the encoder.  Log the full structure summary.
    """
    grid_cols = meta['grid_cols']
    grid_rows = meta['grid_rows']
    mg        = meta['grid']

    grid = []
    for row in range(grid_rows):
        grid_row = []
        for col in range(grid_cols):
            src = mg[row][col]
            grid_row.append({
                'row': row,  'col': col,
                'top_x': src['top_x'],  'top_y': src['top_y'],
                'base_w': config.RECT_SIZE,  'base_h': config.RECT_SIZE,
                'color':              src['color'],
                'HORIZONTAL_state':   src.get('HORIZONTAL_state',  Config.NORMAL),
                'VERTICAL_state':     src.get('VERTICAL_state',    Config.NORMAL),
                'usable':             bool(src.get('usable', True)),
                'usable_HORIZONTAL':  bool(src.get('usable_HORIZONTAL', True)),
                'usable_VERTICAL':    bool(src.get('usable_VERTICAL',   True)),
                'ANCHOR':             bool(src.get('ANCHOR',             False)),
                'ANCHOR_HORIZONTAL':  bool(src.get('ANCHOR_HORIZONTAL', False)),
                'ANCHOR_VERTICAL':    bool(src.get('ANCHOR_VERTICAL',   False)),
                'GAP_HORIZONTAL':     bool(src.get('GAP_HORIZONTAL',    False)),
                'GAP_VERTICAL':       bool(src.get('GAP_VERTICAL',      False)),
            })
        grid.append(grid_row)

    # Log summary
    log('\n=== GT Grid Summary ===')
    log(f'  grid_cols={grid_cols}  grid_rows={grid_rows}  '
        f'cells={grid_cols*grid_rows}')
    n_usable   = sum(1 for r in grid for c in r if c['usable'])
    n_uh       = sum(1 for r in grid for c in r if c['usable_HORIZONTAL'])
    n_uv       = sum(1 for r in grid for c in r if c['usable_VERTICAL'])
    n_ah       = sum(1 for r in grid for c in r if c['ANCHOR_HORIZONTAL'])
    n_av       = sum(1 for r in grid for c in r if c['ANCHOR_VERTICAL'])
    n_a        = sum(1 for r in grid for c in r if c['ANCHOR'])
    n_gh       = sum(1 for r in grid for c in r if c['HORIZONTAL_state'] == 1
                     and not grid[r[0]['row']][r[0]['col']]['ANCHOR_HORIZONTAL']
                     ) if False else \
                 sum(1 for r in grid for c in r
                     if c['HORIZONTAL_state'] == Config.GROWN and not c['ANCHOR'])
    log(f'  usable={n_usable}  usable_H={n_uh}  usable_V={n_uv}')
    log(f'  ANCHOR={n_a}  ANCHOR_H={n_ah}  ANCHOR_V={n_av}')
    log(f'  GROWN_H (data)={n_gh}')
    log('\n  First 4 rows of GT grid (col 0..5):')
    for row in range(min(4, grid_rows)):
        for col in range(min(6, grid_cols)):
            c = grid[row][col]
            log(f'    [{row},{col}] top=({c["top_x"]},{c["top_y"]}) '
                f'color={c["color"]:#06x} '
                f'uH={int(c["usable_HORIZONTAL"])} uV={int(c["usable_VERTICAL"])} '
                f'A={int(c["ANCHOR"])} '
                f'AH={int(c["ANCHOR_HORIZONTAL"])} AV={int(c["ANCHOR_VERTICAL"])} '
                f'Hs={c["HORIZONTAL_state"]} Vs={c["VERTICAL_state"]}')

    return grid, grid_rows, grid_cols


def build_blind_grid(grid_rows, grid_cols, cfg, log):
    """
    Build a synthetic GT grid for BLIND mode (no GTmeta available).
    All cells are assumed usable.  Outer ring = ANCHOR, interior anchors
    placed at the first cell of each row/column (same as encoder logic
    when every cell is usable).
    """
    sq   = cfg.RECT_SIZE
    gap  = cfg.RECT_SPACING
    bw   = cfg.BORDER_WIDTH
    cell = sq + gap

    grid = []
    for row in range(grid_rows):
        grid_row = []
        for col in range(grid_cols):
            top_x = bw + col * cell
            top_y = bw + row * cell
            grid_row.append({
                'row': row, 'col': col,
                'top_x': top_x, 'top_y': top_y,
                'base_w': sq, 'base_h': sq,
                'color': 0xFFFF,
                'HORIZONTAL_state': Config.NORMAL,
                'VERTICAL_state':   Config.NORMAL,
                'usable': True,
                'usable_HORIZONTAL': True,
                'usable_VERTICAL':   True,
                'ANCHOR': False,
                'ANCHOR_HORIZONTAL': False,
                'ANCHOR_VERTICAL':   False,
                'GAP_HORIZONTAL': False,
                'GAP_VERTICAL': False,
            })
        grid.append(grid_row)

    # Mark anchors: outer ring + first cell of each interior run.
    # Since all cells are usable, interior anchor = col 0 of each row (H)
    # and row 0 of each col (V).  But col 0 and row 0 are outer ring anyway.
    # Interior rows: first usable cell is col 0 (outer ring, already anchor).
    # The second anchor candidate is col 1 for rows 1..R-2 — but col 0 is
    # already the run start.  Since all cells are usable, each row is one
    # contiguous run starting at col 0.  Use find_anchor_indices for correctness.

    # Outer ring
    for col in range(grid_cols):
        grid[0][col]['ANCHOR'] = True
        grid[grid_rows - 1][col]['ANCHOR'] = True
    for row in range(grid_rows):
        grid[row][0]['ANCHOR'] = True
        grid[row][grid_cols - 1]['ANCHOR'] = True

    # Interior H anchors
    for row in range(1, grid_rows - 1):
        usable_h = [grid[row][col]['usable_HORIZONTAL'] for col in range(grid_cols)]
        for col in find_anchor_indices(usable_h):
            grid[row][col]['ANCHOR'] = True

    # Interior V anchors
    for col in range(1, grid_cols - 1):
        usable_v = [grid[row][col]['usable_VERTICAL'] for row in range(grid_rows)]
        for row_idx in find_anchor_indices(usable_v):
            grid[row_idx][col]['ANCHOR'] = True

    # Set directional anchor flags and force NORMAL on all anchors
    for row in range(grid_rows):
        for col in range(grid_cols):
            c = grid[row][col]
            if c['ANCHOR']:
                c['HORIZONTAL_state'] = Config.NORMAL
                c['VERTICAL_state'] = Config.NORMAL
                c['ANCHOR_HORIZONTAL'] = True
                c['ANCHOR_VERTICAL'] = True

    n_a = sum(1 for r in grid for c in r if c['ANCHOR'])
    n_data = grid_rows * grid_cols - n_a
    log(f'  BLIND grid: {grid_cols}×{grid_rows} = {grid_cols * grid_rows} cells')
    log(f'  All cells usable.  ANCHOR={n_a}  DATA={n_data}')

    return grid, grid_rows, grid_cols



# =============================================================================
# STEP 3 — GREYSCALE DEBUG IMAGE
# =============================================================================

def write_grayscale_debug(img, w, h, off, path):
    """decode_02_grayscale.bmp — pixel-perfect greyscale of input."""
    canvas = bytearray(img)
    for y in range(h):
        for x in range(w):
            p = get_pixel_at(img, w, h, off, x, y)
            r, g, b = rgb565_to_components(p)
            l8  = int(0.299*r*(255/31) + 0.587*g*(255/63) + 0.114*b*(255/31))
            gr  = round(l8 * 31 / 255)
            gg  = round(l8 * 63 / 255)
            set_pixel_at(canvas, w, h, off, x, y,
                         components_to_rgb565(gr, gg, gr))
    write_bmp(img, canvas, w, h, off, path)


# =============================================================================
# STEP 4 — COLOUR QUANTISATION DEBUG IMAGES
# =============================================================================

def quantise_to_grey(img, w, h, off, n_steps):
    """
    Return a bytearray canvas where every pixel is quantised to the nearest
    of n_steps grey levels spanning [0, 255].

    E.g. n_steps=4  → grey levels {0, 85, 170, 255}
         n_steps=16 → grey levels {0, 17, 34, ..., 255}

    The quantised value is used for BOTH luminance detection (white/black
    classification) and debug rendering.
    """
    canvas = bytearray(img)
    step = 255.0 / (n_steps - 1) if n_steps > 1 else 255.0

    for y in range(h):
        for x in range(w):
            p = get_pixel_at(img, w, h, off, x, y)
            r, g, b = rgb565_to_components(p)
            l8  = int(0.299*r*(255/31) + 0.587*g*(255/63) + 0.114*b*(255/31))
            # Snap to nearest step
            q8  = round(l8 / step) * step / 255.0
            q8  = max(0.0, min(1.0, q8))
            gr  = round(q8 * 31)
            gg  = round(q8 * 63)
            set_pixel_at(canvas, w, h, off, x, y,
                         components_to_rgb565(gr, gg, gr))
    return canvas


def build_level_map(img, w, h, off, n_steps):
    """
    Return a flat list of quantisation level indices (0 .. n_steps-1) for
    every pixel.  level_map[y * w + x] = level index.

    Level 0 = black (gap), level n_steps-1 = white.

    WHY a separate level map instead of using the RGB565 quantised image:
    The quantised image stores grey values as RGB565 components, so comparing
    two pixels for "same quantisation level" requires extracting and comparing
    RGB565 components — and due to the nonlinear 5-6-5 mapping, component
    distances between adjacent levels vary (the green channel has 6 bits while
    red/blue have 5).  A colour-match flood-fill with a fixed tolerance
    captures different numbers of levels depending on which part of the
    spectrum the seed falls in, making pixel counts colour-dependent.

    The level map makes every pixel a simple integer.  Flood-fill by exact
    level match (seed_level == pixel_level) is colour-independent: a square
    at any level captures exactly the pixels that quantised to that level,
    regardless of the original colour.  This gives consistent pixel counts
    for squares of the same physical size.
    """
    step = 255.0 / (n_steps - 1) if n_steps > 1 else 255.0
    level_map = [0] * (w * h)
    for y in range(h):
        row_off = y * w
        for x in range(w):
            p = get_pixel_at(img, w, h, off, x, y)
            r, g, b = rgb565_to_components(p)
            l8  = int(0.299*r*(255/31) + 0.587*g*(255/63) + 0.114*b*(255/31))
            lvl = int(round(l8 / step))
            lvl = max(0, min(n_steps - 1, lvl))
            level_map[row_off + x] = lvl
    return level_map


def threshold_level_map(level_map, w, h):
    """
    Post-quantisation threshold: force level-1 (and level-0) pixels to level 0.

    WHY: After rotation + bicubic resampling, gap fringe pixels may quantise
    to level 1 instead of level 0.  These bridge pixels let flood-fill leak
    between squares.  By collapsing level 1 → level 0, all gap/fringe pixels
    become a single "black" level that the flood-fill treats as a wall.

    This is the level-map equivalent of threshold_quantised() but simpler:
    just set any pixel at level ≤ 1 to level 0.
    """
    result = list(level_map)
    for i in range(len(result)):
        if result[i] <= 1:
            result[i] = 0
    return result


def threshold_quantised(canvas, w, h, off, n_steps):
    """
    Post-quantisation threshold pass: force every pixel whose quantised grey
    level is step 0 (or close to it) to pure black.

    WHY: After rotation + bicubic resampling, gap pixels between squares are
    not pure black — they contain interpolated mid-grey values.  Quantisation
    maps these to either step 0 (black) or step 1 (first non-black grey).
    If we threshold using only the original bg_tolerance (L1 ≤ 6), step-1
    pixels (grey ≈ 36, L1 ≈ 17) survive and act as bridges that let flood-fill
    leak from one square into adjacent squares through the gap.

    FIX: Threshold at the midpoint between quant step 0 and step 1 in
    luminance space.  Every pixel with luminance below this midpoint becomes
    pure black.  This guarantees that ALL gap pixels — including those that
    round up to step 1 from interpolation — are killed.

    The threshold is computed in 8-bit luminance space:
        quant_step = 255 / (n_steps - 1)
        lum_cutoff = quant_step / 2       (midpoint between step 0 and step 1)

    Any pixel with perceptual luminance ≤ lum_cutoff → pure black.
    """
    result = bytearray(canvas)
    c_black = components_to_rgb565(0, 0, 0)
    quant_step = 255.0 / (n_steps - 1) if n_steps > 1 else 255.0
    lum_cutoff = quant_step / 2.0   # midpoint between step 0 and step 1

    for y in range(h):
        for x in range(w):
            p = get_pixel_at(canvas, w, h, off, x, y)
            r, g, b = rgb565_to_components(p)
            lum = 0.299 * r * (255.0/31) + 0.587 * g * (255.0/63) + 0.114 * b * (255.0/31)
            if lum <= lum_cutoff:
                set_pixel_at(result, w, h, off, x, y, c_black)
    return result


def write_quant_debug_images(img, w, h, off, cfg, log):
    """Quantise at cfg.QUANT_LEVEL only, apply quant-aware threshold, write debug BMPs.

    Returns (quant_images_dict, level_map):
      quant_images_dict: {n: thresholded_canvas}  (RGB565 image for rendering/debug)
      level_map:         flat list [w*h] of thresholded level indices (0..n-1)
                         Level 0 = black (gap/background).  Used by level-match
                         flood-fill for colour-independent pixel counting.
    """
    n = cfg.QUANT_LEVEL
    canvas = quantise_to_grey(img, w, h, off, n)

    # Write the raw quantised image for reference
    path_raw = debug_path(cfg, f'decode_03_quant_{n:02d}.bmp')
    write_bmp(img, canvas, w, h, off, path_raw)
    log(f'  → decode_03_quant_{n:02d}.bmp  (raw quantised, selected level only)')

    # Compute the quant-aware luminance cutoff
    quant_step = 255.0 / (n - 1) if n > 1 else 255.0
    lum_cutoff = quant_step / 2.0

    # Apply quant-aware threshold: lum ≤ midpoint(step0, step1) → black
    thresholded = threshold_quantised(canvas, w, h, off, n)
    path_thr = debug_path(cfg, f'decode_03_quant_{n:02d}_thresh.bmp')
    write_bmp(img, thresholded, w, h, off, path_thr)
    log(f'  → decode_03_quant_{n:02d}_thresh.bmp  (threshold: lum ≤ {lum_cutoff:.1f}/255 → black)')
    log(f'    quant_step={quant_step:.1f}  cutoff=midpoint(step0,step1)={lum_cutoff:.1f}')

    # Build level-index map: integer level per pixel, then threshold level ≤1 → 0
    # WHY: the RGB565 quantised image stores grey values with nonlinear component
    # mapping (5-6-5 bits).  A colour-match flood-fill on it produces different
    # pixel counts for different colours at the same physical square size.
    # The level map stores the raw quantisation index (0..n-1) — flood-fill by
    # exact level match is colour-independent.
    raw_levels = build_level_map(img, w, h, off, n)
    lvl_map    = threshold_level_map(raw_levels, w, h)
    log(f'  Level map: {w}×{h} = {len(lvl_map)} entries  '
        f'(levels 0..{n-1}, threshold: level ≤ 1 → 0)')

    # Return the thresholded version as the detection image + the level map
    return {n: thresholded}, lvl_map



# =============================================================================
# STEP 5 — BLACK BORDER DETECTION + TOP-LEFT WHITE CORNER
# =============================================================================

def fit_line_robust(points):
    """
    Theil-Sen slope + median intercept with one inlier-refine pass.
    Fits y = slope*x + intercept.  Returns (slope, intercept) or None.
    """
    if len(points) < 2:
        return None
    pts = sorted(points, key=lambda p: p[0])
    n   = len(pts)
    if n == 2:
        dx = pts[1][0] - pts[0][0]
        dy = pts[1][1] - pts[0][1]
        m  = dy/dx if abs(dx) > 0.1 else 0.0
        return m, pts[0][1] - m*pts[0][0]

    step   = max(1, n // 25)
    slopes = []
    for i in range(0, n - step, step):
        dx = pts[i+step][0] - pts[i][0]
        dy = pts[i+step][1] - pts[i][1]
        if abs(dx) > 0.5:
            slopes.append(dy / dx)
    if not slopes:
        return 0.0, sum(p[1] for p in pts) / n

    slopes.sort()
    m = slopes[len(slopes) // 2]
    intercepts = sorted(p[1] - m*p[0] for p in pts)
    b = intercepts[len(intercepts) // 2]

    inliers = [(x, y) for x, y in pts if abs(y - (m*x+b)) <= 4.0]
    if len(inliers) >= max(3, n // 3):
        xs  = [p[0] for p in inliers]
        ys  = [p[1] for p in inliers]
        ni  = len(inliers)
        sx  = sum(xs);  sy  = sum(ys)
        sxy = sum(x*y for x, y in inliers)
        sxx = sum(x*x for x in xs)
        denom = ni*sxx - sx*sx
        if abs(denom) > 1e-10:
            m = (ni*sxy - sx*sy) / denom
            b = (sy - m*sx) / ni
    return m, b


def detect_border_and_corner(img, quant_img, w, h, off,
                              cfg, grid_cols, grid_rows,
                              log, level_map, dark_thresh=18, sample_step=8):
    """
    Step 5: Two-phase detection.

    Phase A — Black border detection (same robust Theil-Sen approach).
    Scan inward from all four edges on the QUANTISED image to find the first
    dark pixel, skipping any white GIMP rotation fill at the image edges.
    Fit lines → outer corners → inset by BORDER_WIDTH → inner rect.
    Compute rotation_deg from the top-edge slope.

    Phase B — Top-left white corner square.
    Starting from the inner-rect top-left, scan a search window for the
    brightest contiguous white blob.  This is the [0,0] outer-ring anchor.
    Flood-fill it to get its centroid (cx, cy) and bounding box.

    Returns dict with:
      inner_rect, outer_corners, inner_corners, rotation_deg, confidence,
      corner_sq: { cx, cy, tl, tr, br, bl, w, h }
    """
    WHITE_LUM = 180  # luminance threshold for GIMP rotation fill detection

    def qpix_lum(x, y):
        """Luminance of the quantised-image pixel at (x, y)."""
        p = get_pixel_at(quant_img, w, h, off, x, y)
        r, g, b = rgb565_to_components(p)
        return 0.299*r*(255/31) + 0.587*g*(255/63) + 0.114*b*(255/31)

    def qpix_max(x, y):
        p = get_pixel_at(quant_img, w, h, off, x, y)
        r, g, b = rgb565_to_components(p)
        return max(r, g, b)

    # ── Phase A: border detection ─────────────────────────────────────────

    def first_dark_col_top(x):
        in_white = qpix_lum(x, h-1) > WHITE_LUM
        for i in range(min(h, int(h * 0.30))):
            y = h - 1 - i
            l = qpix_lum(x, y)
            if in_white and l <= WHITE_LUM:
                in_white = False
            if not in_white and qpix_max(x, y) < dark_thresh:
                return (x, y)
        return None

    def first_dark_col_bot(x):
        in_white = qpix_lum(x, 0) > WHITE_LUM
        for i in range(min(h, int(h * 0.30))):
            y = i
            l = qpix_lum(x, y)
            if in_white and l <= WHITE_LUM:
                in_white = False
            if not in_white and qpix_max(x, y) < dark_thresh:
                return (x, y)
        return None

    def first_dark_row_left(y):
        in_white = qpix_lum(0, y) > WHITE_LUM
        for i in range(min(w, int(w * 0.30))):
            x = i
            l = qpix_lum(x, y)
            if in_white and l <= WHITE_LUM:
                in_white = False
            if not in_white and qpix_max(x, y) < dark_thresh:
                return (x, y)
        return None

    def first_dark_row_right(y):
        in_white = qpix_lum(w-1, y) > WHITE_LUM
        for i in range(min(w, int(w * 0.30))):
            x = w - 1 - i
            l = qpix_lum(x, y)
            if in_white and l <= WHITE_LUM:
                in_white = False
            if not in_white and qpix_max(x, y) < dark_thresh:
                return (x, y)
        return None

    top_pts    = [p for x in range(0, w, sample_step) if (p := first_dark_col_top(x))]
    bot_pts    = [p for x in range(0, w, sample_step) if (p := first_dark_col_bot(x))]
    left_pts   = [p for y in range(0, h, sample_step) if (p := first_dark_row_left(y))]
    right_pts  = [p for y in range(0, h, sample_step) if (p := first_dark_row_right(y))]

    log(f'  Border samples: top={len(top_pts)} bot={len(bot_pts)} '
        f'left={len(left_pts)} right={len(right_pts)}')

    top_line   = fit_line_robust(top_pts)
    bot_line   = fit_line_robust(bot_pts)
    left_line  = fit_line_robust([(y, x) for x, y in left_pts])   # x=m*y+b
    right_line = fit_line_robust([(y, x) for x, y in right_pts])

    rotation_deg = 0.0
    if top_line:
        rotation_deg = math.degrees(math.atan(top_line[0]))
    log(f'  Detected rotation: {rotation_deg:.3f}°')

    def corner_intersect(h_line, v_line):
        if h_line is None or v_line is None:
            return None
        mh, bh = h_line
        mv, bv = v_line
        denom = 1.0 - mh * mv
        if abs(denom) < 1e-9:
            return None
        y = (mh * bv + bh) / denom
        return (mv*y + bv, y)

    outer_corners = [
        corner_intersect(top_line,  left_line),
        corner_intersect(top_line,  right_line),
        corner_intersect(bot_line,  right_line),
        corner_intersect(bot_line,  left_line),
    ]

    bw    = cfg.BORDER_WIDTH
    cos_r = math.cos(math.radians(rotation_deg))
    sin_r = math.sin(math.radians(rotation_deg))
    signs = [(+1, +1), (-1, +1), (-1, -1), (+1, -1)]
    inner_corners = []
    for oc, (sx, sy) in zip(outer_corners, signs):
        if oc is None:
            inner_corners.append(None)
        else:
            nx = sx * cos_r - sy * sin_r
            ny = sx * sin_r + sy * cos_r
            inner_corners.append((oc[0] + bw * nx, oc[1] + bw * ny))

    valid_ic = [c for c in inner_corners if c is not None]
    if valid_ic:
        ix0 = min(c[0] for c in valid_ic)
        iy0 = min(c[1] for c in valid_ic)
        ix1 = max(c[0] for c in valid_ic)
        iy1 = max(c[1] for c in valid_ic)
    else:
        ix0, iy0, ix1, iy1 = bw, bw, w - bw, h - bw

    n_samp = max(1, (len(range(0,w,sample_step)) + len(range(0,h,sample_step))) * 2)
    confidence = (len(top_pts)+len(bot_pts)+len(left_pts)+len(right_pts)) / n_samp

    log(f'  inner_rect: ({ix0:.0f},{iy0:.0f}) → ({ix1:.0f},{iy1:.0f})')
    # Log all 4 inner corners so the geometry is visible
    for ci, (label, ic) in enumerate(zip(
            ['top∩left(scr-BL)', 'top∩right(scr-BR)',
             'bot∩right(scr-TR)', 'bot∩left(scr-TL)'], inner_corners)):
        if ic is not None:
            log(f'  inner_corners[{ci}] {label}: ({ic[0]:.1f},{ic[1]:.1f})')
        else:
            log(f'  inner_corners[{ci}] {label}: None')
    log(f'  confidence: {confidence:.2f}')

    # ── Phase B: top-left white corner square ─────────────────────────────
    # The [0,0] outer-ring white square lies one half-square inward from the
    # inner edge of the black border, along both the column axis (cos_r, sin_r)
    # and row axis (-sin_r, cos_r).
    #
    # Key geometry for a rotated image:
    #   - inner_corners[0] = intersection of top-border-line and left-border-line
    #     inset by BORDER_WIDTH.  This is the true TL corner of the grid area.
    #   - [0,0] centre = inner_corners[0] + sq/2 * col_axis + sq/2 * row_axis
    #
    # The bounding box (ix0,iy0) is NOT the TL corner for rotated images —
    # it combines x from one corner and y from another.
    #
    # Strategy:
    #   1. Use inner_corners[0] as the grid origin (with fallback).
    #   2. Search a wide grid of probes around the prediction.
    #   3. For each white probe, flood-fill and validate blob size
    #      [sq²×0.10, sq²×2.5] — rejects border strips and noise.
    #   4. Pick the valid blob closest to the predicted position.
    sq   = cfg.RECT_SIZE
    gap  = cfg.RECT_SPACING
    cell = sq + gap

    # Compute the screen top-left inner corner correctly.
    #
    # The scanning functions find dark pixels from each edge inward:
    #   first_dark_col_top  → scans from y=h-1 downward  → HIGH y = screen BOTTOM border
    #   first_dark_col_bot  → scans from y=0   upward    → LOW  y = screen TOP border
    #   first_dark_row_left → scans from x=0   rightward → LOW  x = screen LEFT border
    #   first_dark_row_right→ scans from x=w-1 leftward  → HIGH x = screen RIGHT border
    #
    # So: bot_line (low-y) ∩ left_line (low-x) = screen TOP-LEFT outer corner.
    # That is outer_corners[3] in our ordering.
    #
    # The inset formula has a sign error for this corner: signs[3]=(+1,-1) gives
    # ny = sin_r - cos_r ≈ -1.0 at small angles, pushing the corner off-screen.
    # Instead, compute the inset directly: from the outer TL corner, step inward
    # along the col axis (+cos_r, +sin_r) and row axis (-sin_r, +cos_r) by bw each.
    #
    # Equivalently: tl_inner = outer_TL + bw*(cos_r - sin_r,  sin_r + cos_r)

    outer_tl = outer_corners[3]   # bot_line ∩ left_line = screen top-left outer corner
    if outer_tl is not None:
        otl_x, otl_y = outer_tl
        # Inset along col axis (cos_r, sin_r) and row axis (-sin_r, cos_r) each by bw
        tl_x = otl_x + bw * (cos_r - sin_r)
        tl_y = otl_y + bw * (sin_r + cos_r)
    else:
        # Fallback: use ix0 as left x, iy0 as top y (bounding box TL — imprecise)
        tl_x, tl_y = ix0, iy0

    # Estimate scale from inner_rect horizontal span vs nominal grid width.
    # Nominal: cell*89 + sq ≈ 56*89+40 = 5024+40 = 5064px for 90 cols.
    # If scan inner span is 2844px → span_scale ≈ 0.564; sq_scaled ≈ 22.6px.
    # This governs blob size filter (acceptable range of corner sq pixel counts).
    _inner_span   = max(ix1 - ix0, 1)
    _nominal_span = max(cell * (grid_cols - 1) + sq, 1)  # ~exact formula
    _span_scale   = max(0.15, min(3.0, _inner_span / _nominal_span))
    _scaled_sq    = sq * _span_scale           # expected corner sq size in scan pixels
    min_blob = max(9,  int(_scaled_sq * _scaled_sq * 0.08))
    max_blob = int(_scaled_sq * _scaled_sq * 6.0)

    # Search radius: ±3 cells along the rotated grid axes.
    _scaled_cell_b = cell * _span_scale
    probe_step = max(3, int(_scaled_sq // 6) + 1)
    n_steps    = int(_scaled_cell_b * 3.0 / probe_step) + 1

    # Predict [0,0] centre = TL inner corner + half-sq along each grid axis.
    # Use the span-estimated scaled sq so we land near the actual corner square.
    _half_sq = _scaled_sq / 2.0
    pred_cx = tl_x + _half_sq * cos_r + _half_sq * (-sin_r)
    pred_cy = tl_y + _half_sq * sin_r + _half_sq * cos_r

    log(f'  Phase B: outer TL corner=({outer_tl[0]:.1f},{outer_tl[1]:.1f})  '
        f'inner TL=({tl_x:.1f},{tl_y:.1f})  predicted [0,0]=({pred_cx:.1f},{pred_cy:.1f})'
        if outer_tl is not None else
        f'  Phase B: outer TL=None (fallback)  inner TL=({tl_x:.1f},{tl_y:.1f})  '
        f'predicted [0,0]=({pred_cx:.1f},{pred_cy:.1f})')
    log(f'    valid blob: [{min_blob},{max_blob}] px  '
        f'probe_step={probe_step}px  search=±{n_steps} steps along grid axes')

    best_corner  = None   # (distance, cx, cy, blob)
    seen_origins = {}     # centroid → already counted, avoid double-counting

    for ri in range(-n_steps, n_steps + 1):
        for ci in range(-n_steps, n_steps + 1):
            # Probe along rotated grid axes
            px = int(round(pred_cx + ci * probe_step * cos_r
                                   + ri * probe_step * (-sin_r)))
            py = int(round(pred_cy + ci * probe_step * sin_r
                                   + ri * probe_step * cos_r))
            if not (0 <= px < w and 0 <= py < h):
                continue
            if not lm_is_white(level_map, w, cfg.QUANT_LEVEL, px, py):
                continue

            # Avoid re-filling the same blob from nearby probes
            snap = (px // probe_step, py // probe_step)
            if snap in seen_origins:
                continue
            seen_origins[snap] = True

            blob = _flood_fill_level_match(level_map, w, h, px, py,
                                           max_pixels=max_blob + 1)
            n = len(blob)
            if n < min_blob or n > max_blob:
                continue

            bx  = sum(p[0] for p in blob) / n
            by  = sum(p[1] for p in blob) / n
            dist = math.hypot(bx - pred_cx, by - pred_cy)
            if best_corner is None or dist < best_corner[0]:
                best_corner = (dist, bx, by, blob)

    corner_sq = None
    if best_corner is not None:
        dist, cx, cy, blob = best_corner
        n   = len(blob)
        xs  = [p[0] for p in blob]
        ys  = [p[1] for p in blob]
        tl  = min(blob, key=lambda p: p[0]+p[1])
        tr  = max(blob, key=lambda p: p[0]-p[1])
        br  = max(blob, key=lambda p: p[0]+p[1])
        bl  = min(blob, key=lambda p: p[0]-p[1])
        blobw = max(xs) - min(xs) + 1
        blobh = max(ys) - min(ys) + 1
        corner_sq = {
            'cx': cx, 'cy': cy,
            'tl': tl, 'tr': tr, 'br': br, 'bl': bl,
            'w': blobw, 'h': blobh,
            'n_pixels': n,
        }
        log(f'  Corner square: centre=({cx:.1f},{cy:.1f})  '
            f'size=({blobw}×{blobh})  n={n}  dist_from_pred={dist:.1f}px')
        # Warn if corner is more than 1 scaled cell from prediction.
        # Compute scale from the corner's own measured size.
        _cs = max(blobw, blobh)
        _scaled_cell_warn = cell * max(0.15, min(3.0, _cs / sq))
        if dist > _scaled_cell_warn:
            log(f'  WARNING: corner square is {dist:.0f}px from prediction '
                f'(> 1 scaled_cell={_scaled_cell_warn:.0f}px) — may be wrong square')
    else:
        log(f'  WARNING: no right-sized white blob found near ({pred_cx:.0f},{pred_cy:.0f})')
        log(f'    outer TL=({outer_tl[0]:.0f},{outer_tl[1]:.0f})  '
            f'inner TL=({tl_x:.0f},{tl_y:.0f})  '
            f'blob size filter [{min_blob},{max_blob}] px'
            if outer_tl is not None else
            f'    inner TL=({tl_x:.0f},{tl_y:.0f}) (fallback)  '
            f'blob size filter [{min_blob},{max_blob}] px')
        log(f'    Hint: check decode_05_border_corner.bmp to see if predicted '
            f'position is in the right place')

    # ── Phase B2: white border ring verification ────────────────────────────
    # Sample the expected positions of the first ~8 squares along the top row
    # and left column of the outer white ring, and check each is white.
    # This is an early sanity check that the inner_rect and rotation are correct.
    log(f'  Phase B2: white border ring verification')
    if corner_sq is not None:
        origin_cx = corner_sq['cx']
        origin_cy = corner_sq['cy']
        # Use the measured corner size to estimate the true cell step in scan pixels.
        # This is critical for RS (RotatedScaled) mode where the image resolution
        # differs from the nominal grid geometry.
        _corner_dim = max(corner_sq['w'], corner_sq['h'])
        _img_scale  = max(0.15, min(3.0, _corner_dim / sq))
        _scaled_cell = cell * _img_scale
        n_ok = 0; n_fail = 0
        check_positions = []
        # Top row: [0,0] through [0,7]
        for c in range(8):
            cx_ = origin_cx + c * _scaled_cell * cos_r
            cy_ = origin_cy + c * _scaled_cell * sin_r
            check_positions.append((0, c, cx_, cy_))
        # Left column: [1,0] through [7,0]
        for r in range(1, 8):
            cx_ = origin_cx + r * _scaled_cell * (-sin_r)
            cy_ = origin_cy + r * _scaled_cell * cos_r
            check_positions.append((r, 0, cx_, cy_))

        fail_list = []
        for r, c, cx_, cy_ in check_positions:
            ipx, ipy = int(round(cx_)), int(round(cy_))
            if 0 <= ipx < w and 0 <= ipy < h:
                is_white = lm_is_white(level_map, w, cfg.QUANT_LEVEL, ipx, ipy)
                if is_white:
                    n_ok += 1
                else:
                    n_fail += 1
                    fail_list.append(f'[{r},{c}]@({ipx},{ipy})')
            else:
                n_fail += 1
                fail_list.append(f'[{r},{c}]@OOB')

        log(f'    Checked {n_ok+n_fail} outer-ring positions: '
            f'{n_ok} white OK, {n_fail} NOT white')
        if fail_list:
            log(f'    Non-white positions: {", ".join(fail_list[:10])}')
        if n_fail > (n_ok + n_fail) // 3:
            log(f'    WARNING: >1/3 of outer-ring checks failed — '
                f'corner square or rotation may be wrong')
    else:
        log('    (skipped — no corner square found)')

    return {
        'top_pts': top_pts, 'bot_pts': bot_pts,
        'left_pts': left_pts, 'right_pts': right_pts,
        'top_line': top_line, 'bot_line': bot_line,
        'left_line': left_line, 'right_line': right_line,
        'outer_corners': outer_corners,
        'inner_corners': inner_corners,
        'inner_rect': (ix0, iy0, ix1, iy1),
        'rotation_deg': rotation_deg,
        'confidence': confidence,
        'corner_sq': corner_sq,
    }


def _flood_fill_level_match(level_map, w, h, sx, sy,
                             max_pixels=99999, bbox=None):
    """
    4-connected flood-fill on the quantisation level map.

    Seeds from (sx, sy), reads its level index, and expands only to pixels
    at the EXACT SAME level.  Level 0 (black/gap) is treated as a wall —
    if the seed is at level 0, returns [].

    WHY exact-match on level indices instead of colour-match on RGB565:
    The RGB565 quantised image stores grey values through a nonlinear 5-6-5
    component mapping.  The component distance between adjacent quantisation
    steps varies across the spectrum, so a fixed tolerance captures different
    numbers of steps depending on the seed colour.  White squares (all at one
    step) get tight fills, while mid-grey squares (spanning step boundaries
    due to internal gradients) get looser fills.  This makes pixel counts
    colour-dependent — the same physical square yields different counts for
    different colours.

    The level map reduces each pixel to a single integer (0..N-1).  Exact
    match means the fill captures precisely the pixels that quantised to the
    seed's level.  Two squares of the same physical size get the same count
    regardless of their original colour.

    bbox: optional (x_min, y_min, x_max, y_max) bounding box constraint.
    """
    if not (0 <= sx < w and 0 <= sy < h):
        return []
    seed_lvl = level_map[sy * w + sx]
    # Level 0 = black (gap / background) → no square here
    if seed_lvl == 0:
        return []

    bx0 = max(0, bbox[0]) if bbox else 0
    by0 = max(0, bbox[1]) if bbox else 0
    bx1 = min(w, bbox[2]) if bbox else w
    by1 = min(h, bbox[3]) if bbox else h

    visited = set()
    stack   = [(sx, sy)]
    pixels  = []
    while stack and len(pixels) < max_pixels:
        x, y = stack.pop()
        if (x, y) in visited:
            continue
        if not (bx0 <= x < bx1 and by0 <= y < by1):
            continue
        if level_map[y * w + x] != seed_lvl:
            continue
        visited.add((x, y))
        pixels.append((x, y))
        stack += [(x+1, y), (x-1, y), (x, y+1), (x, y-1)]
    return pixels


def write_border_corner_debug(img, w, h, off, binfo, path):
    """
    decode_05_border_corner.bmp
    Original image overlaid with:
      RED    dots/lines = top border samples + fitted line
      BLUE   dots/lines = bottom border samples + fitted line
      GREEN  dots/lines = left border samples + fitted line
      YELLOW dots/lines = right border samples + fitted line
      CYAN   lines/dots = inner rect corners
      WHITE  outline    = detected corner square [0,0]
    """
    viz = bytearray(img)

    for x, y in binfo['top_pts']:   draw_dot(viz, w, h, off, x, y, C_RED, 2)
    for x, y in binfo['bot_pts']:   draw_dot(viz, w, h, off, x, y, C_BLUE, 2)
    for x, y in binfo['left_pts']:  draw_dot(viz, w, h, off, x, y, C_GREEN, 2)
    for x, y in binfo['right_pts']: draw_dot(viz, w, h, off, x, y, C_YELLOW, 2)

    def hline(line, color):
        if line is None: return
        m, b = line
        draw_seg(viz, w, h, off, 0, int(b), w-1, int(m*(w-1)+b), color)

    def vline(line, color):   # x = m*y+b
        if line is None: return
        m, b = line
        draw_seg(viz, w, h, off, int(b), 0, int(m*(h-1)+b), h-1, color)

    hline(binfo['top_line'],   C_RED)
    hline(binfo['bot_line'],   C_BLUE)
    vline(binfo['left_line'],  C_GREEN)
    vline(binfo['right_line'], C_YELLOW)

    ic = binfo['inner_corners']
    if all(c is not None for c in ic):
        for c in ic:
            draw_dot(viz, w, h, off, int(c[0]), int(c[1]), C_CYAN, 6)
        for i in range(4):
            c1, c2 = ic[i], ic[(i+1) % 4]
            draw_seg(viz, w, h, off,
                     int(c1[0]), int(c1[1]), int(c2[0]), int(c2[1]), C_CYAN)

    csq = binfo.get('corner_sq')
    if csq:
        tl, tr, br, bl = csq['tl'], csq['tr'], csq['br'], csq['bl']
        draw_seg(viz, w, h, off, tl[0], tl[1], tr[0], tr[1], C_WHITE)
        draw_seg(viz, w, h, off, tr[0], tr[1], br[0], br[1], C_WHITE)
        draw_seg(viz, w, h, off, br[0], br[1], bl[0], bl[1], C_WHITE)
        draw_seg(viz, w, h, off, bl[0], bl[1], tl[0], tl[1], C_WHITE)
        draw_dot(viz, w, h, off, int(csq['cx']), int(csq['cy']), C_WHITE, 4)

    write_bmp(img, viz, w, h, off, path)


# =============================================================================
# STEP 6 — BFS SQUARE DISCOVERY
# =============================================================================

def _fit_affine(confirmed):
    """
    Fit an affine transform  (scan_x, scan_y) = A * (col, row) + (tx, ty)
    from a list of confirmed ((row, col), (scan_cx, scan_cy)) pairs.

    Uses ordinary least-squares independently for x and y:
      scan_x = a*col + b*row + tx
      scan_y = c*col + d*row + ty

    Returns (a, b, tx, c, d, ty) or None if fewer than 3 non-collinear points.
    """
    n = len(confirmed)
    if n < 2:
        return None

    # Build normal equations for x:  [col, row, 1] * [a,b,tx]^T = scan_x
    # and for y:  [col, row, 1] * [c,d,ty]^T = scan_y
    sum_c  = sum_r  = sum_c2 = sum_r2 = sum_cr = 0.0
    sum_cx = sum_cy = sum_rx = sum_ry = sum_x  = sum_y  = 0.0
    for (row, col), (sx, sy) in confirmed:
        c, r = float(col), float(row)
        sum_c  += c;  sum_r  += r
        sum_c2 += c*c; sum_r2 += r*r; sum_cr += c*r
        sum_cx += c*sx; sum_cy += c*sy
        sum_rx += r*sx; sum_ry += r*sy
        sum_x  += sx;   sum_y  += sy
    fn = float(n)

    # Solve 3x3 system A*[a,b,t]=[rhs] via Cramer / direct for both x and y
    # Matrix:  [[sum_c2, sum_cr, sum_c],
    #           [sum_cr, sum_r2, sum_r],
    #           [sum_c,  sum_r,  n   ]]
    M = [[sum_c2, sum_cr, sum_c],
         [sum_cr, sum_r2, sum_r],
         [sum_c,  sum_r,  fn  ]]

    def det3(m):
        return (m[0][0]*(m[1][1]*m[2][2]-m[1][2]*m[2][1])
               -m[0][1]*(m[1][0]*m[2][2]-m[1][2]*m[2][0])
               +m[0][2]*(m[1][0]*m[2][1]-m[1][1]*m[2][0]))

    def solve3(m, rhs):
        d = det3(m)
        if abs(d) < 1e-9:
            return None
        res = []
        for i in range(3):
            mi = [row[:] for row in m]
            for j in range(3):
                mi[j][i] = rhs[j]
            res.append(det3(mi) / d)
        return res

    sx_sol = solve3(M, [sum_cx, sum_rx, sum_x])
    sy_sol = solve3(M, [sum_cy, sum_ry, sum_y])
    if sx_sol is None or sy_sol is None:
        return None
    a, b, tx = sx_sol
    c, d, ty  = sy_sol
    return (a, b, tx, c, d, ty)


def validate_corner(binfo, level_map, w, h, cfg, log):
    """
    Validate the auto-detected corner by checking that the predicted positions
    of the first few outer-ring cells are at the white quantisation level.

    Returns (n_ok, n_total, fail_list).
    """
    csq = binfo['corner_sq']
    if csq is None:
        return 0, 0, []

    sq   = cfg.RECT_SIZE
    gap  = cfg.RECT_SPACING
    cell = sq + gap
    n_steps = cfg.QUANT_LEVEL

    origin_cx = csq['cx']
    origin_cy = csq['cy']
    _corner_dim = max(csq['w'], csq['h'])
    _img_scale  = max(0.15, min(3.0, _corner_dim / sq))
    _scaled_cell = cell * _img_scale

    rot_rad = math.radians(binfo['rotation_deg'])
    cos_r = math.cos(rot_rad)
    sin_r = math.sin(rot_rad)

    n_ok = 0
    n_fail = 0
    fail_list = []

    check_positions = []
    # Top row: [0,0] through [0,7]
    for c in range(8):
        cx_ = origin_cx + c * _scaled_cell * cos_r
        cy_ = origin_cy + c * _scaled_cell * sin_r
        check_positions.append((0, c, cx_, cy_))
    # Left column: [1,0] through [7,0]
    for r in range(1, 8):
        cx_ = origin_cx + r * _scaled_cell * (-sin_r)
        cy_ = origin_cy + r * _scaled_cell * cos_r
        check_positions.append((r, 0, cx_, cy_))

    for r, c, cx_, cy_ in check_positions:
        ipx, ipy = int(round(cx_)), int(round(cy_))
        if 0 <= ipx < w and 0 <= ipy < h:
            is_white = lm_is_white(level_map, w, n_steps, ipx, ipy)
            if is_white:
                n_ok += 1
            else:
                n_fail += 1
                fail_list.append(f'[{r},{c}]@({ipx},{ipy})')
        else:
            n_fail += 1
            fail_list.append(f'[{r},{c}]@OOB')

    return n_ok, n_ok + n_fail, fail_list


def interactive_corner_picker(quant_img, w, h, off, binfo, cfg, level_map, log):
    """
    Show the quantised image with auto-detected corner and predicted cell
    positions, then let the user click 5 cell centres:
        [0,0], [0,1], [0,2], [1,0], [2,0]

    From these 5 points, compute:
        - origin (cx, cy) for [0,0]
        - step_east vector  (average of [0,0]→[0,1] and [0,1]→[0,2])
        - step_south vector (average of [0,0]→[1,0] and [1,0]→[2,0])
        - rotation angle
        - img_scale

    Returns an updated binfo dict with the user-picked corner and a
    'user_picks' dict containing the 5 cell centres and derived vectors,
    which BFS can use to pre-seed its confirmed list and affine fit.
    """
    try:
        import matplotlib
        matplotlib.use('TkAgg')
        import matplotlib.pyplot as plt
        from matplotlib.patches import Circle
    except ImportError:
        log('  WARNING: matplotlib not available — skipping interactive picker')
        print('  WARNING: matplotlib not available. Install with: pip install matplotlib')
        return binfo

    # Build a displayable RGB image from the quantised RGB565 BMP
    import array as _arr
    rgb_img = []
    for y in range(h):
        row = []
        for x in range(w):
            p = get_pixel_at(quant_img, w, h, off, x, y)
            r, g, b = rgb565_to_components(p)
            row.append((int(r * 255/31), int(g * 255/63), int(b * 255/31)))
        rgb_img.append(row)

    import numpy as np
    img_array = np.array(rgb_img, dtype=np.uint8)

    # Compute auto-detected predictions for display
    sq   = cfg.RECT_SIZE
    gap  = cfg.RECT_SPACING
    cell = sq + gap

    csq = binfo['corner_sq']
    auto_cx = csq['cx'] if csq else w // 4
    auto_cy = csq['cy'] if csq else h // 4
    _corner_dim = max(csq['w'], csq['h']) if csq else sq
    _img_scale  = max(0.15, min(3.0, _corner_dim / sq))
    _scaled_cell = cell * _img_scale

    rot_rad = math.radians(binfo['rotation_deg'])
    cos_r = math.cos(rot_rad)
    sin_r = math.sin(rot_rad)

    # Predicted positions of the 5 cells based on auto-detection
    labels = ['[0,0]', '[0,1]', '[0,2]', '[1,0]', '[2,0]']
    auto_pts = []
    for r, c in [(0,0), (0,1), (0,2), (1,0), (2,0)]:
        px = auto_cx + c * _scaled_cell * cos_r + r * _scaled_cell * (-sin_r)
        py = auto_cy + c * _scaled_cell * sin_r + r * _scaled_cell * cos_r
        auto_pts.append((px, py))

    # Compute zoom region: around the auto-detected corner ± 5 cells
    margin = int(_scaled_cell * 5)
    zoom_x0 = max(0, int(auto_cx) - margin)
    zoom_y0 = max(0, int(auto_cy) - margin)
    zoom_x1 = min(w, int(auto_cx) + margin)
    zoom_y1 = min(h, int(auto_cy) + margin)

    print('\n' + '='*60)
    print('  TOP-LEFT CORNER PICKER')
    print('  Click 5 square centres:')
    print('    1: corner square')
    print('    2: one right of corner')
    print('    3: two right of corner')
    print('    4: one down from corner')
    print('    5: two down from corner')
    print('  (Close window to cancel)')
    print('='*60)

    fig, ax = plt.subplots(1, 1, figsize=(14, 10))
    ax.imshow(img_array)
    ax.set_xlim(zoom_x0, zoom_x1)
    ax.set_ylim(zoom_y1, zoom_y0)  # inverted Y for image coords
    ax.set_title('TOP-LEFT: click corner, then right, then down',
                 fontsize=14)

    # Draw auto-detected predictions as hollow circles
    colors_auto = ['red', 'orange', 'yellow', 'cyan', 'lime']
    for i, ((px, py), lbl) in enumerate(zip(auto_pts, labels)):
        circ = Circle((px, py), _scaled_cell * 0.2, fill=False,
                       edgecolor=colors_auto[i], linewidth=2, linestyle='--')
        ax.add_patch(circ)
        ax.annotate(f'{lbl} (auto)', (px, py), textcoords="offset points",
                    xytext=(8, 8), fontsize=8, color=colors_auto[i],
                    fontweight='bold',
                    bbox=dict(boxstyle='round,pad=0.2', fc='black', alpha=0.7))

    # Draw a grid of predicted cells as small dots
    for r in range(min(8, 55)):
        for c in range(min(12, 84)):
            px = auto_cx + c * _scaled_cell * cos_r + r * _scaled_cell * (-sin_r)
            py = auto_cy + c * _scaled_cell * sin_r + r * _scaled_cell * cos_r
            if zoom_x0 <= px <= zoom_x1 and zoom_y0 <= py <= zoom_y1:
                ax.plot(px, py, 'w+', markersize=3, alpha=0.3)

    plt.tight_layout()

    # Collect 5 clicks
    try:
        user_pts = plt.ginput(n=5, timeout=0, show_clicks=True)
        plt.close(fig)
    except Exception:
        plt.close(fig)
        log('  Interactive picker cancelled — using auto-detection')
        return binfo

    if len(user_pts) < 5:
        log(f'  Only {len(user_pts)} clicks received (need 5) — using auto-detection')
        return binfo

    # Parse the 5 clicked centres
    p00 = user_pts[0]   # [0,0]
    p01 = user_pts[1]   # [0,1]
    p02 = user_pts[2]   # [0,2]
    p10 = user_pts[3]   # [1,0]
    p20 = user_pts[4]   # [2,0]

    # Compute step vectors from user clicks
    # step_east: average of [0,0]→[0,1] and [0,1]→[0,2]
    step_e1 = (p01[0] - p00[0], p01[1] - p00[1])
    step_e2 = (p02[0] - p01[0], p02[1] - p01[1])
    step_east = ((step_e1[0] + step_e2[0]) / 2.0,
                 (step_e1[1] + step_e2[1]) / 2.0)

    # step_south: average of [0,0]→[1,0] and [1,0]→[2,0]
    step_s1 = (p10[0] - p00[0], p10[1] - p00[1])
    step_s2 = (p20[0] - p10[0], p20[1] - p10[1])
    step_south = ((step_s1[0] + step_s2[0]) / 2.0,
                  (step_s1[1] + step_s2[1]) / 2.0)

    # Compute rotation from step_east
    user_rotation = math.degrees(math.atan2(step_east[1], step_east[0]))

    # Compute scale from step magnitude vs nominal cell
    step_mag = math.hypot(step_east[0], step_east[1])
    user_scale = step_mag / cell

    # Estimate the corner square size from user scale
    user_sq_size = int(round(sq * user_scale))

    log(f'  User picks:')
    log(f'    [0,0]=({p00[0]:.1f},{p00[1]:.1f})  [0,1]=({p01[0]:.1f},{p01[1]:.1f})  '
        f'[0,2]=({p02[0]:.1f},{p02[1]:.1f})')
    log(f'    [1,0]=({p10[0]:.1f},{p10[1]:.1f})  [2,0]=({p20[0]:.1f},{p20[1]:.1f})')
    log(f'    step_east=({step_east[0]:.2f},{step_east[1]:.2f})  '
        f'step_south=({step_south[0]:.2f},{step_south[1]:.2f})')
    log(f'    rotation={user_rotation:.3f}°  scale={user_scale:.4f}')

    print(f'\n  User rotation: {user_rotation:.3f}°  scale: {user_scale:.4f}')
    print(f'  Step east: ({step_east[0]:.2f}, {step_east[1]:.2f})')
    print(f'  Step south: ({step_south[0]:.2f}, {step_south[1]:.2f})')

    # Build updated binfo with user-picked corner
    new_binfo = dict(binfo)
    new_binfo['corner_sq'] = {
        'cx': p00[0], 'cy': p00[1],
        'tl': (int(p00[0] - user_sq_size//2), int(p00[1] - user_sq_size//2)),
        'tr': (int(p00[0] + user_sq_size//2), int(p00[1] - user_sq_size//2)),
        'br': (int(p00[0] + user_sq_size//2), int(p00[1] + user_sq_size//2)),
        'bl': (int(p00[0] - user_sq_size//2), int(p00[1] + user_sq_size//2)),
        'w': user_sq_size, 'h': user_sq_size,
        'n_pixels': user_sq_size * user_sq_size,
    }
    new_binfo['rotation_deg'] = user_rotation

    # Store user picks so BFS can pre-seed its confirmed list
    new_binfo['user_picks'] = {
        'points': {
            (0, 0): p00,
            (0, 1): p01,
            (0, 2): p02,
            (1, 0): p10,
            (2, 0): p20,
        },
        'step_east': step_east,
        'step_south': step_south,
        'scale': user_scale,
    }

    return new_binfo


def interactive_corner_picker_sprs(quant_img, w, h, off, binfo, cfg,
                                    level_map, log):
    """
    Improved interactive corner picker for SPRS mode.

    Key improvement over the base picker:
    The SPRS auto-detection often places the corner completely wrong because
    the border is not truly black.  Instead of zooming around the auto-detected
    corner, this picker:
      1. Uses the W-B-AW pattern to find the actual top-left corner area.
         Scans inward from the top-left image corner looking for the transition:
         paper_white → border_dark → anchor_white (first grid square).
      2. Zooms the matplotlib view around this discovered corner area.
      3. Lets the user click 5 cell centres as before.

    The W-B-AW detection:
      - From top edge: scan down to find paper→dark transition (border start),
        then dark→bright transition (first anchor white square).
      - From left edge: scan right with the same approach.
      - The intersection of these two estimates gives the [0,0] region.
    """
    try:
        import matplotlib
        matplotlib.use('TkAgg')
        import matplotlib.pyplot as plt
        from matplotlib.patches import Circle, Rectangle
    except ImportError:
        log('  WARNING: matplotlib not available — skipping SPRS picker')
        print('  WARNING: matplotlib not available. Install with: pip install matplotlib')
        return binfo

    sq   = cfg.RECT_SIZE
    gap  = cfg.RECT_SPACING
    cell = sq + gap

    # ── W-B-AW detection: find the approximate [0,0] region ──────────────
    # Determine paper white level (max non-zero level at edges)
    n_steps = cfg.QUANT_LEVEL

    # Scan down from top-left corner to find the border→square transition
    # Try multiple x positions near the left edge
    anchor_y_estimates = []
    border_start_y = []
    for x_probe in range(10, min(w//4, 400), 20):
        in_paper = True
        in_border = False
        paper_end_y = 0
        for y in range(min(h//3, 500)):
            lvl = level_map[y * w + x_probe]
            if in_paper and lvl == 0:  # hit dark/cleaned border
                in_paper = False
                in_border = True
                paper_end_y = y
                border_start_y.append(y)
            elif in_border and lvl > 0:  # back to non-black = first square
                anchor_y_estimates.append(y)
                break

    # Scan right from left edge
    anchor_x_estimates = []
    border_start_x = []
    for y_probe in range(10, min(h//4, 400), 20):
        in_paper = True
        in_border = False
        for x in range(min(w//3, 500)):
            lvl = level_map[y_probe * w + x]
            if in_paper and lvl == 0:
                in_paper = False
                in_border = True
                border_start_x.append(x)
            elif in_border and lvl > 0:
                anchor_x_estimates.append(x)
                break

    if anchor_y_estimates and anchor_x_estimates:
        # The first anchor square is approximately at the median of estimates
        anchor_y_estimates.sort()
        anchor_x_estimates.sort()
        est_y = anchor_y_estimates[len(anchor_y_estimates) // 2]
        est_x = anchor_x_estimates[len(anchor_x_estimates) // 2]
        log(f'  SPRS W-B-AW detection:')
        log(f'    Anchor Y estimates ({len(anchor_y_estimates)}): '
            f'min={min(anchor_y_estimates)} median={est_y} max={max(anchor_y_estimates)}')
        log(f'    Anchor X estimates ({len(anchor_x_estimates)}): '
            f'min={min(anchor_x_estimates)} median={est_x} max={max(anchor_x_estimates)}')
    else:
        # Fallback: assume corner is near the image corner
        est_x = w // 8
        est_y = h // 8
        log(f'  SPRS W-B-AW detection: FAILED, using fallback ({est_x}, {est_y})')

    # Estimate scale from border width and grid geometry
    if border_start_y and border_start_x:
        border_y = sorted(border_start_y)[len(border_start_y)//2]
        border_x = sorted(border_start_x)[len(border_start_x)//2]
        # Rough scale estimate: distance from border start to anchor
        border_thickness_y = est_y - border_y if est_y > border_y else cfg.BORDER_WIDTH
        border_thickness_x = est_x - border_x if est_x > border_x else cfg.BORDER_WIDTH
        avg_border = (border_thickness_y + border_thickness_x) / 2
        rough_scale = avg_border / cfg.BORDER_WIDTH if cfg.BORDER_WIDTH > 0 else 0.5
        rough_scale = max(0.15, min(3.0, rough_scale))
    else:
        rough_scale = 0.5

    _scaled_cell = cell * rough_scale
    _scaled_sq = sq * rough_scale

    log(f'    Rough scale: {rough_scale:.3f}  scaled_cell: {_scaled_cell:.1f}px')

    # Build a displayable RGB image from the quantised RGB565 BMP
    import array as _arr
    import numpy as np
    rgb_img = []
    for y in range(h):
        row = []
        for x in range(w):
            p = get_pixel_at(quant_img, w, h, off, x, y)
            r, g, b = rgb565_to_components(p)
            row.append((int(r * 255/31), int(g * 255/63), int(b * 255/31)))
        rgb_img.append(row)

    img_array = np.array(rgb_img, dtype=np.uint8)

    # Compute zoom region: around the W-B-AW estimated corner ± 8 cells
    margin = int(_scaled_cell * 8)
    zoom_x0 = max(0, int(est_x) - int(_scaled_cell * 2))
    zoom_y0 = max(0, int(est_y) - int(_scaled_cell * 2))
    zoom_x1 = min(w, int(est_x) + margin)
    zoom_y1 = min(h, int(est_y) + margin)

    # Labels for the 5 picks
    labels = ['[0,0]', '[0,1]', '[0,2]', '[1,0]', '[2,0]']

    # Predicted positions based on W-B-AW estimates
    # The anchor square centre is approximately at (est_x + scaled_sq/2, est_y + scaled_sq/2)
    pred_cx = est_x + _scaled_sq / 2
    pred_cy = est_y + _scaled_sq / 2

    pred_pts = []
    for r, c in [(0,0), (0,1), (0,2), (1,0), (2,0)]:
        px = pred_cx + c * _scaled_cell
        py = pred_cy + r * _scaled_cell
        pred_pts.append((px, py))

    print('\n' + '='*60)
    print('  TOP-LEFT CORNER PICKER')
    print('  Click 5 square centres:')
    print('    1: corner square')
    print('    2: one right of corner')
    print('    3: two right of corner')
    print('    4: one down from corner')
    print('    5: two down from corner')
    print('  TIP: White squares along top row and left column')
    print('       are anchor squares. The corner one is [0,0].')
    print('  (Close window to cancel)')
    print('='*60)

    fig, ax = plt.subplots(1, 1, figsize=(16, 12))
    ax.imshow(img_array)
    ax.set_xlim(zoom_x0, zoom_x1)
    ax.set_ylim(zoom_y1, zoom_y0)  # inverted Y for image coords
    ax.set_title('TOP-LEFT: click corner, then right, then down',
                 fontsize=14)

    # Draw predicted positions as hollow circles
    colors_pred = ['red', 'orange', 'yellow', 'cyan', 'lime']
    for i, ((px, py), lbl) in enumerate(zip(pred_pts, labels)):
        circ = Circle((px, py), _scaled_sq * 0.3, fill=False,
                       edgecolor=colors_pred[i], linewidth=2, linestyle='--')
        ax.add_patch(circ)
        ax.annotate(f'{lbl} (est)', (px, py), textcoords="offset points",
                    xytext=(8, 8), fontsize=9, color=colors_pred[i],
                    fontweight='bold',
                    bbox=dict(boxstyle='round,pad=0.2', fc='black', alpha=0.7))

    # Draw a grid of predicted cells as small dots
    for r in range(min(10, 55)):
        for c in range(min(14, 84)):
            px = pred_cx + c * _scaled_cell
            py = pred_cy + r * _scaled_cell
            if zoom_x0 <= px <= zoom_x1 and zoom_y0 <= py <= zoom_y1:
                ax.plot(px, py, 'w+', markersize=3, alpha=0.3)

    # Draw the W-B-AW transition lines for reference
    if border_start_y:
        bsy = sorted(border_start_y)[len(border_start_y)//2]
        ax.axhline(y=bsy, color='red', linewidth=1, alpha=0.5, linestyle=':',
                   label='border start (top)')
    ax.axhline(y=est_y, color='lime', linewidth=1, alpha=0.5, linestyle=':',
               label='first anchor (top)')
    if border_start_x:
        bsx = sorted(border_start_x)[len(border_start_x)//2]
        ax.axvline(x=bsx, color='red', linewidth=1, alpha=0.5, linestyle=':',
                   label='border start (left)')
    ax.axvline(x=est_x, color='lime', linewidth=1, alpha=0.5, linestyle=':',
               label='first anchor (left)')

    ax.legend(loc='upper right', fontsize=8)
    plt.tight_layout()

    # Collect 5 clicks
    try:
        user_pts = plt.ginput(n=5, timeout=0, show_clicks=True)
        plt.close(fig)
    except Exception:
        plt.close(fig)
        log('  SPRS picker cancelled — using auto-detection')
        return binfo

    if len(user_pts) < 5:
        log(f'  Only {len(user_pts)} clicks received (need 5) — using auto-detection')
        return binfo

    # Parse the 5 clicked centres (same logic as base picker)
    p00 = user_pts[0]   # [0,0]
    p01 = user_pts[1]   # [0,1]
    p02 = user_pts[2]   # [0,2]
    p10 = user_pts[3]   # [1,0]
    p20 = user_pts[4]   # [2,0]

    step_e1 = (p01[0] - p00[0], p01[1] - p00[1])
    step_e2 = (p02[0] - p01[0], p02[1] - p01[1])
    step_east = ((step_e1[0] + step_e2[0]) / 2.0,
                 (step_e1[1] + step_e2[1]) / 2.0)

    step_s1 = (p10[0] - p00[0], p10[1] - p00[1])
    step_s2 = (p20[0] - p10[0], p20[1] - p10[1])
    step_south = ((step_s1[0] + step_s2[0]) / 2.0,
                  (step_s1[1] + step_s2[1]) / 2.0)

    user_rotation = math.degrees(math.atan2(step_east[1], step_east[0]))
    step_mag = math.hypot(step_east[0], step_east[1])
    user_scale = step_mag / cell
    user_sq_size = int(round(sq * user_scale))

    log(f'  SPRS user picks:')
    log(f'    [0,0]=({p00[0]:.1f},{p00[1]:.1f})  [0,1]=({p01[0]:.1f},{p01[1]:.1f})  '
        f'[0,2]=({p02[0]:.1f},{p02[1]:.1f})')
    log(f'    [1,0]=({p10[0]:.1f},{p10[1]:.1f})  [2,0]=({p20[0]:.1f},{p20[1]:.1f})')
    log(f'    step_east=({step_east[0]:.2f},{step_east[1]:.2f})  '
        f'step_south=({step_south[0]:.2f},{step_south[1]:.2f})')
    log(f'    rotation={user_rotation:.3f}°  scale={user_scale:.4f}')

    print(f'\n  SPRS user rotation: {user_rotation:.3f}°  scale: {user_scale:.4f}')
    print(f'  Step east: ({step_east[0]:.2f}, {step_east[1]:.2f})')
    print(f'  Step south: ({step_south[0]:.2f}, {step_south[1]:.2f})')

    new_binfo = dict(binfo)
    new_binfo['corner_sq'] = {
        'cx': p00[0], 'cy': p00[1],
        'tl': (int(p00[0] - user_sq_size//2), int(p00[1] - user_sq_size//2)),
        'tr': (int(p00[0] + user_sq_size//2), int(p00[1] - user_sq_size//2)),
        'br': (int(p00[0] + user_sq_size//2), int(p00[1] + user_sq_size//2)),
        'bl': (int(p00[0] - user_sq_size//2), int(p00[1] + user_sq_size//2)),
        'w': user_sq_size, 'h': user_sq_size,
        'n_pixels': user_sq_size * user_sq_size,
    }
    new_binfo['rotation_deg'] = user_rotation
    new_binfo['user_picks'] = {
        'points': {
            (0, 0): p00,
            (0, 1): p01,
            (0, 2): p02,
            (1, 0): p10,
            (2, 0): p20,
        },
        'step_east': step_east,
        'step_south': step_south,
        'scale': user_scale,
    }

    return new_binfo


def bfs_discover_grid(img, w, h, off, binfo, grid_GT, grid_rows, grid_cols,
                      cfg, log, log_file, level_map):
    """
    Self-calibrating BFS square discovery.

    Seeds from the top-left corner square [0,0].  After each successful
    flood-fill the confirmed centroid is added to a running affine fit.
    Each new cell's predicted centre is computed from:
      - the fitted affine transform   (if ≥ 3 confirmed points)
      - the initial rotation estimate (if < 3 confirmed points)

    This means rotation errors and mild scale/shear from photography are
    continuously corrected rather than accumulating across the grid.

    Per-cell results are logged to log_file only.  Drift warnings go to
    both log and log_file.
    """
    sq     = cfg.RECT_SIZE
    gap    = cfg.RECT_SPACING
    cell   = sq + gap

    rot_rad = math.radians(binfo['rotation_deg'])
    cos_r   = math.cos(rot_rad)
    sin_r   = math.sin(rot_rad)

    # ── Scale-aware initial step ──────────────────────────────────────────────
    # For RotatedScaled (RS) mode the scan image may be a different resolution
    # than the original encoded image.  Use the corner square's measured size
    # to estimate the image scale factor relative to the nominal grid geometry,
    # then apply it to the initial BFS step so the first few seeds land on the
    # correct cells (before the affine calibration takes over).
    #
    # scale = (measured_corner_dim / sq)
    # scaled_cell = cell * scale
    #
    # Without this, a 56px nominal step in a 0.56× scaled image would step ~2
    # cells at once, causing BFS to label every second cell and miss the rest.
    csq = binfo['corner_sq']
    if csq is not None:
        corner_measured = max(csq.get('w', sq), csq.get('h', sq))
        img_scale = corner_measured / sq
    else:
        img_scale = 1.0
    # Clamp scale to a reasonable range to avoid pathological seeds
    img_scale = max(0.15, min(3.0, img_scale))
    scaled_cell = cell * img_scale

    rect_area = (sq * img_scale) ** 2
    min_size  = max(9, int(rect_area * 0.08))
    max_size  = int(rect_area * 6.0)

    # Initial step vectors using scaled cell size and rotation estimate.
    # If user picked points, use their derived step vectors instead — these
    # are more accurate than rotation+scale estimation from the corner blob.
    user_picks = binfo.get('user_picks')
    if user_picks:
        step_east_0  = user_picks['step_east']
        step_south_0 = user_picks['step_south']
        log_file(f'  Using user-picked step vectors')
    else:
        step_east_0  = ( scaled_cell * cos_r,  scaled_cell * sin_r)
        step_south_0 = (-scaled_cell * sin_r,  scaled_cell * cos_r)

    if csq is None:
        log('  ERROR: no corner square — cannot seed BFS')
        return [[None]*grid_cols for _ in range(grid_rows)]

    origin_cx = csq['cx']
    origin_cy = csq['cy']

    # Pre-seed confirmed list.  If user picked 5 cell centres via interactive
    # mode, inject them all so the affine fit starts calibrated.
    confirmed = [((0, 0), (origin_cx, origin_cy))]
    user_picks = binfo.get('user_picks')
    if user_picks:
        for (r, c), (px, py) in user_picks['points'].items():
            if (r, c) != (0, 0):       # [0,0] already added above
                confirmed.append(((r, c), (px, py)))
        log_file(f'  User picks pre-seeded {len(confirmed)} confirmed points')
    affine    = None   # fitted once we have enough points
    # Fit affine immediately if we have enough pre-seeded points
    if len(confirmed) >= 3:
        affine = _fit_affine(confirmed)

    log_file(f'\n=== BFS per-cell log ===')
    log_file(f'  origin=({origin_cx:.1f},{origin_cy:.1f})  '
             f'cell_nominal={cell}  scaled_cell={scaled_cell:.2f}  '
             f'img_scale={img_scale:.4f}  rot={binfo["rotation_deg"]:.4f}deg')
    log_file(f'  step_east0=({step_east_0[0]:.2f},{step_east_0[1]:.2f})  '
             f'step_south0=({step_south_0[0]:.2f},{step_south_0[1]:.2f})')
    log_file(f'  min_size={min_size}  max_size={max_size}')
    log_file(f'  Fill method: level-match (exact quant level)')
    log_file(f'  Note: pred_err vs GT is only meaningful for Perfect mode '
             f'(GT coords are in original unrotated image space)')
    log_file(f'  Format: TYPE [row,col] pred=(px,py) blob=(bx,by) '
             f'blob_drift=Npx n=pixels src=affine/init')

    def predict_centre(row, col):
        """Best available prediction for (row, col) scan-space centre."""
        nonlocal affine
        if affine is not None:
            a, b, tx, c, d, ty = affine
            cx = a * col + b * row + tx
            cy = c * col + d * row + ty
            return cx, cy, 'affine'
        # Fallback: pure rotation from origin
        cx = origin_cx + col * step_east_0[0] + row * step_south_0[0]
        cy = origin_cy + col * step_east_0[1] + row * step_south_0[1]
        return cx, cy, 'init'

    def synth_corners(cx, cy):
        # Use the scaled square size so synthesised-cell bounds match the scan resolution.
        # img_scale is captured from the outer bfs_discover_grid scope.
        scaled_hsq = (sq * img_scale) / 2.0
        hsx = scaled_hsq * cos_r
        hsy = scaled_hsq * sin_r
        tl = (int(cx - hsx + hsy), int(cy - hsy - hsx))
        tr = (int(cx + hsx + hsy), int(cy + hsy - hsx))
        br = (int(cx + hsx - hsy), int(cy + hsy + hsx))
        bl = (int(cx - hsx - hsy), int(cy - hsy + hsx))
        bounds = (min(tl[0], bl[0]), min(tl[1], tr[1]),
                  max(tr[0], br[0]), max(bl[1], br[1]))
        return (tl, tr, br, bl), bounds

    # ── Bounding-box constraint for flood-fill ─────────────────────────────
    # The maximum square extent (BOTH-GROWN) is (sq + delta) in each direction.
    # Scale to image resolution and add a margin for centroid drift.
    # The fill cannot leave this box, preventing leaking into adjacent cells
    # even if bridge pixels survive thresholding.
    _max_sq_extent = (sq + cfg.DELTA) * img_scale
    _fill_margin   = max(4.0, _max_sq_extent * 0.15)   # ~15% margin
    _fill_half     = (_max_sq_extent / 2.0) + _fill_margin

    log_file(f'  Flood-fill bbox constraint: half-size={_fill_half:.1f}px  '
             f'(max_extent={_max_sq_extent:.1f} + margin={_fill_margin:.1f})')

    matched       = [[None]*grid_cols for _ in range(grid_rows)]
    visited_cells = set()
    queue         = collections.deque()
    queue.append((0, 0))
    visited_cells.add((0, 0))

    n_flood = n_syn = n_filt = n_oob = 0
    n_warn_drift = 0

    while queue:
        row, col = queue.popleft()

        if not (0 <= row < grid_rows and 0 <= col < grid_cols):
            n_oob += 1
            continue

        cx, cy, pred_src = predict_centre(row, col)
        ipx, ipy = int(round(cx)), int(round(cy))

        corners_s, bounds_s = synth_corners(cx, cy)
        tl_s, tr_s, br_s, bl_s = corners_s

        # Compute the constrained bounding box around the predicted centre
        fill_bbox = (int(cx - _fill_half), int(cy - _fill_half),
                     int(cx + _fill_half) + 1, int(cy + _fill_half) + 1)

        if not (0 <= ipx < w and 0 <= ipy < h):
            n_oob += 1
            matched[row][col] = None
            log_file(f'  OOB  [{row:3d},{col:3d}]: pred=({cx:.1f},{cy:.1f}) OOB  src={pred_src}')
        elif lm_is_black(level_map, w, ipx, ipy):
            n_filt += 1
            matched[row][col] = {
                'cx': cx, 'cy': cy,
                'corners': (tl_s, tr_s, br_s, bl_s),
                'bounds': bounds_s,
                'size': 0, 'level': 0,
                'synthesised': True, 'filtered': True,
            }
            log_file(f'  FILT [{row:3d},{col:3d}]: pred=({cx:.1f},{cy:.1f})  src={pred_src}')
        else:
            pixels = _flood_fill_level_match(level_map, w, h, ipx, ipy,
                                             max_pixels=max_size * 2,
                                             bbox=fill_bbox)
            if len(pixels) >= min_size and len(pixels) <= max_size:
                n   = len(pixels)
                bx  = sum(p[0] for p in pixels) / n
                by  = sum(p[1] for p in pixels) / n
                xs  = [p[0] for p in pixels]
                ys  = [p[1] for p in pixels]
                tl  = min(pixels, key=lambda p: p[0]+p[1])
                tr  = max(pixels, key=lambda p: p[0]-p[1])
                br  = max(pixels, key=lambda p: p[0]+p[1])
                bl  = min(pixels, key=lambda p: p[0]-p[1])
                seed_lvl = level_map[ipy * w + ipx]
                matched[row][col] = {
                    'cx': bx, 'cy': by,
                    'corners': (tl, tr, br, bl),
                    'bounds': (min(xs), min(ys), max(xs), max(ys)),
                    'h_extent': max(xs) - min(xs) + 1,
                    'v_extent': max(ys) - min(ys) + 1,
                    'size': n, 'level': seed_lvl,
                    'pixels': pixels,   # store pixel list for state debug image
                    'synthesised': False, 'filtered': False,
                }
                n_flood += 1

                # Add to confirmed set and refit affine
                confirmed.append(((row, col), (bx, by)))
                if len(confirmed) >= 3:
                    affine = _fit_affine(confirmed)

                # Warn only on large blob drift (prediction quality indicator)
                blob_drift = math.hypot(bx - cx, by - cy)
                if blob_drift > sq * 0.3:
                    n_warn_drift += 1
                    log_file(f'  WARN [{row:3d},{col:3d}]: blob_drift={blob_drift:.1f}px > sq*0.3  '
                             f'pred=({cx:.1f},{cy:.1f})  blob=({bx:.1f},{by:.1f})  src={pred_src}')
                log_file(f'  FLOOD[{row:3d},{col:3d}]: pred=({cx:.1f},{cy:.1f})  '
                         f'blob=({bx:.1f},{by:.1f})  drift={blob_drift:.1f}px  '
                         f'n={n}  src={pred_src}  confirmed={len(confirmed)}')
            else:
                n_syn += 1
                seed_lvl = level_map[ipy * w + ipx] if level_map else 0
                matched[row][col] = {
                    'cx': cx, 'cy': cy,
                    'corners': (tl_s, tr_s, br_s, bl_s),
                    'bounds': bounds_s,
                    'size': 0, 'level': seed_lvl,
                    'synthesised': True, 'filtered': False,
                }
                log_file(f'  SYN  [{row:3d},{col:3d}]: pred=({cx:.1f},{cy:.1f})  '
                         f'blob_n={len(pixels)} outside [{min_size},{max_size}]  src={pred_src}')

        for nr, nc in [(row, col+1), (row+1, col)]:
            if ((nr, nc) not in visited_cells
                    and 0 <= nr < grid_rows and 0 <= nc < grid_cols):
                visited_cells.add((nr, nc))
                queue.append((nr, nc))

    # Log final affine parameters
    if affine is not None:
        a, b, tx, c, d, ty = affine
        fitted_cell_h = math.hypot(a, c)
        fitted_cell_v = math.hypot(b, d)
        fitted_rot    = math.degrees(math.atan2(c, a))
        log(f'  Affine calibration: {len(confirmed)} confirmed anchors')
        log(f'    fitted col_step={fitted_cell_h:.2f}px  row_step={fitted_cell_v:.2f}px  '
            f'rotation={fitted_rot:.4f}deg')
        log(f'    origin_fitted=({tx:.1f},{ty:.1f})  '
            f'origin_seed=({origin_cx:.1f},{origin_cy:.1f})')
    else:
        log(f'  Affine calibration: insufficient confirmed cells — used initial estimate only')

    if n_warn_drift:
        log(f'  {n_warn_drift} cells with blob_drift > sq*0.3 — see log_file for details')
    log(f'  BFS: flood={n_flood}  synthesised={n_syn}  filtered={n_filt}  oob={n_oob}')
    return matched


# =============================================================================
# STEP 7 — GRID ROLE DEBUG IMAGES (pre-state-measurement)
# =============================================================================

def _write_role_grid_debug(img, w, h, off, matched, grid_GT,
                            grid_rows, grid_cols, cfg,
                            direction, show_state, path):
    """
    Shared renderer for Steps 7 and 9.

    show_state=False (Step 7 — before state measurement):
      GREEN  = ANCHOR in this direction
      YELLOW = potential data square (usable, not anchor)
      BLACK  = filtered / not usable in this direction

    show_state=True (Step 9 — after state measurement):
      GREEN  = ANCHOR
      RED    = GROWN data square
      YELLOW = NORMAL data square
      BLACK  = filtered (GT not usable OR scan centre was black)

    In Step 9, a white dot (bit=0) or black dot (bit=1) is drawn inside each
    RED/YELLOW square by replaying the differential Manchester sequence.
    Filtered squares do NOT update prev_state — matching encoder behaviour.
    """
    sq       = cfg.RECT_SIZE
    usable_k = f'usable_{direction}'
    anchor_k = f'ANCHOR_{direction}'
    state_k  = f'{direction}_state'
    dot_r    = max(2, sq // 8)

    canvas = make_blank(img, w, h, off, fill=C_BLACK)

    if direction == 'HORIZONTAL':
        outers = range(grid_rows)
        inners = range(grid_cols)
        get_gt   = lambda o, i: grid_GT[o][i]
        get_scan = lambda o, i: matched[o][i]
    else:
        outers = range(grid_cols)
        inners = range(grid_rows)
        get_gt   = lambda o, i: grid_GT[i][o]
        get_scan = lambda o, i: matched[i][o]

    for outer in outers:
        usable_list = [get_gt(outer, i)[usable_k] for i in inners]
        anchors = find_anchor_indices(usable_list)
        prev_state = Config.NORMAL

        for inner in inners:
            rect_gt = get_gt(outer, inner)
            sq_scan = get_scan(outer, inner)

            # Use SCAN position for drawing — GT coords are in the original
            # (unscaled, unrotated) image space and are only correct for Perfect.
            # Synthesised cells carry BFS-predicted bounds (scaled + rotated correctly),
            # so they also use sq_scan['bounds'] rather than the GT fallback.
            if sq_scan is not None:
                x0, y0, x1, y1 = sq_scan['bounds']
                dcx = int(sq_scan['cx'])
                dcy = int(sq_scan['cy'])
            else:
                # OOB / truly missing — GT coords as last-resort placeholder.
                # These are not drawn (skipped below after is_filtered check).
                tx = rect_gt['top_x']
                ty = rect_gt['top_y']
                x0, y0, x1, y1 = tx, ty, tx + sq - 1, ty + sq - 1
                dcx = tx + sq // 2
                dcy = ty + sq // 2

            # Filtered = GT not usable OR scan found black centre
            is_filtered = (not usable_list[inner] or
                           (sq_scan is not None and sq_scan.get('filtered', False)))

            if is_filtered:
                draw_filled_rect(canvas, w, h, off, x0, y0, x1+1, y1+1, C_BLACK)
                # do NOT update prev_state — matches encoder GAP behaviour
                continue

            if sq_scan is None:
                # OOB / missing — draw black, no state update
                # (skip: don't draw missing cells, they are just canvas background)
                continue

            if rect_gt.get('ANCHOR', False) or inner in anchors:
                draw_filled_rect(canvas, w, h, off, x0, y0, x1+1, y1+1, C_GREEN)
                prev_state = Config.NORMAL
                continue

            if not show_state:
                # Step 7: potential data square — draw at scan position
                draw_filled_rect(canvas, w, h, off, x0, y0, x1+1, y1+1, C_YELLOW)
            else:
                # Step 9: colour by measured state, draw at scan position
                state = sq_scan.get(state_k, Config.NORMAL)
                sq_color = C_RED if state == Config.GROWN else C_YELLOW
                draw_filled_rect(canvas, w, h, off, x0, y0, x1+1, y1+1, sq_color)

                bit = 1 if state != prev_state else 0
                dot_color = C_BLACK if bit else C_WHITE
                draw_dot(canvas, w, h, off, dcx, dcy, dot_color, r=dot_r)
                prev_state = state

    write_bmp(img, canvas, w, h, off, path)


def write_matched_grid_dump(matched, grid_GT, grid_rows, grid_cols, cfg, path):
    """
    Write a text file with one line per grid cell showing:
      [row,col] TYPE scan_cx scan_cy  bbox=(x0,y0,x1,y1)  n=pixels
                GT_top=(gx,gy)  GT_hs=N  GT_vs=N  centroid_err=Npx

    TYPE: F=flood-fill  S=synth  X=filtered  .=None
    centroid_err = distance between scan centroid and GT centre
                   (only meaningful in Perfect mode; shows misalignment in Rotated)

    Useful for spotting systematic row/col offsets between BFS and GT.
    """
    sq = cfg.RECT_SIZE
    lines = []
    lines.append(f'=== Matched Grid Dump  {grid_rows}rows × {grid_cols}cols ===')
    lines.append(f'TYPE: F=flood  S=synth  X=filtered  .=None')
    lines.append(f'centroid_err vs GT (only valid in Perfect mode)')
    lines.append('')

    for row in range(grid_rows):
        for col in range(grid_cols):
            sq_scan = matched[row][col]
            gt_cell = grid_GT[row][col]
            gt_cx   = gt_cell['top_x'] + sq / 2.0
            gt_cy   = gt_cell['top_y'] + sq / 2.0
            gt_hs   = gt_cell.get('HORIZONTAL_state', '?')
            gt_vs   = gt_cell.get('VERTICAL_state', '?')
            gt_ah   = int(gt_cell.get('ANCHOR_HORIZONTAL', False))
            gt_av   = int(gt_cell.get('ANCHOR_VERTICAL', False))
            gt_uh   = int(gt_cell.get('usable_HORIZONTAL', True))
            gt_uv   = int(gt_cell.get('usable_VERTICAL', True))

            if sq_scan is None:
                lines.append(f'[{row:3d},{col:3d}] .  '
                             f'GT_top=({gt_cell["top_x"]},{gt_cell["top_y"]})  '
                             f'GT_hs={gt_hs} GT_vs={gt_vs}  '
                             f'GT_AH={gt_ah} GT_AV={gt_av}')
                continue

            if sq_scan.get('filtered'):
                typ = 'X'
            elif sq_scan.get('synthesised'):
                typ = 'S'
            else:
                typ = 'F'

            scx, scy = sq_scan['cx'], sq_scan['cy']
            err = math.hypot(scx - gt_cx, scy - gt_cy)
            x0, y0, x1, y1 = sq_scan['bounds']
            n = sq_scan['size']

            # Get measured states if present
            mhs = sq_scan.get('HORIZONTAL_state', '-')
            mvs = sq_scan.get('VERTICAL_state', '-')

            lines.append(
                f'[{row:3d},{col:3d}] {typ}  '
                f'scan=({scx:7.1f},{scy:7.1f})  '
                f'bbox=({x0:5d},{y0:5d},{x1:5d},{y1:5d})  n={n:5d}  '
                f'GT_top=({gt_cell["top_x"]:4d},{gt_cell["top_y"]:4d})  '
                f'GT_hs={gt_hs} mhs={mhs}  GT_vs={gt_vs} mvs={mvs}  '
                f'GT_AH={gt_ah} GT_AV={gt_av}  '
                f'GT_uH={gt_uh} GT_uV={gt_uv}  '
                f'gt_err={err:6.1f}px'
            )

    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')


def write_pre_state_grids(img, w, h, off, matched, grid_GT,
                           grid_rows, grid_cols, cfg, log):
    """Step 7: output decode_07h_grid.bmp and decode_07v_grid.bmp."""
    _write_role_grid_debug(img, w, h, off, matched, grid_GT,
                            grid_rows, grid_cols, cfg,
                            'HORIZONTAL', show_state=False,
                            path=debug_path(cfg, 'decode_07h_grid.bmp'))
    log('  → decode_07h_grid.bmp  (GREEN=anchor  YELLOW=potential_data  BLACK=filtered)')

    _write_role_grid_debug(img, w, h, off, matched, grid_GT,
                            grid_rows, grid_cols, cfg,
                            'VERTICAL', show_state=False,
                            path=debug_path(cfg, 'decode_07v_grid.bmp'))
    log('  → decode_07v_grid.bmp  (GREEN=anchor  YELLOW=potential_data  BLACK=filtered)')


def write_post_state_grids(img, w, h, off, matched, grid_GT,
                            grid_rows, grid_cols, cfg, log):
    """Step 9: output decode_09h_grid.bmp and decode_09v_grid.bmp."""
    _write_role_grid_debug(img, w, h, off, matched, grid_GT,
                            grid_rows, grid_cols, cfg,
                            'HORIZONTAL', show_state=True,
                            path=debug_path(cfg, 'decode_09h_grid.bmp'))
    log('  → decode_09h_grid.bmp  (GREEN=anchor  RED=grown  YELLOW=normal  BLACK=filtered)')

    _write_role_grid_debug(img, w, h, off, matched, grid_GT,
                            grid_rows, grid_cols, cfg,
                            'VERTICAL', show_state=True,
                            path=debug_path(cfg, 'decode_09v_grid.bmp'))
    log('  → decode_09v_grid.bmp  (GREEN=anchor  RED=grown  YELLOW=normal  BLACK=filtered)')


# =============================================================================
# STEP 9b — ENCODE_04 STYLE DEBUG IMAGES (decode-side reconstruction)
# =============================================================================

def write_decode_encoding_debug(img, w, h, off, matched, grid_GT,
                                 grid_rows, grid_cols, cfg,
                                 direction, path, log):
    """
    Produce an image identical in structure to the encoder's
    encode_04_encoding.bmp / encode_04v_encoding.bmp, but using the
    MEASURED states from the decode pipeline.

    Colour legend (exact match to encoder):
      GREEN  = ANCHOR in this direction
      BLACK  = FILTERED (not usable in GT, OR scan centre was black)
      RED    = GROWN   (measured state == GROWN, not anchor, not filtered)
      YELLOW = NORMAL  (measured state == NORMAL, not anchor, not filtered)

    Bit overlay on RED / YELLOW squares only:
      white dot = bit 0  (state matches previous → no transition)
      black dot = bit 1  (state differs from previous → transition)

    Filtered squares do NOT update prev_state — exactly as in the encoder,
    where non-usable cells are skipped without breaking the Manchester chain.

    Layout uses GT top_x / top_y (pixel-aligned, rotation-independent).
    Canvas is blank black — identical to encoder's canvas base.
    """
    sq       = cfg.RECT_SIZE
    usable_k = f'usable_{direction}'
    state_k  = f'{direction}_state'
    anchor_k = f'ANCHOR_{direction}'
    dot_r    = max(2, sq // 8)

    canvas = make_blank(img, w, h, off, fill=C_BLACK)

    if direction == 'HORIZONTAL':
        outers   = range(grid_rows)
        inners   = range(grid_cols)
        get_gt   = lambda o, i: grid_GT[o][i]
        get_scan = lambda o, i: matched[o][i]
    else:
        outers   = range(grid_cols)
        inners   = range(grid_rows)
        get_gt   = lambda o, i: grid_GT[i][o]
        get_scan = lambda o, i: matched[i][o]

    n_anchor = n_grown = n_normal = n_filtered = 0

    for outer in outers:
        prev_state = Config.NORMAL

        for inner in inners:
            rect_gt = get_gt(outer, inner)
            sq_scan = get_scan(outer, inner)

            # Use scan bounds for drawing — GT coords are in the unrotated
            # Perfect-image space and are wrong for Rotated/RS modes.
            # Synthesised cells carry BFS-predicted bounds (scaled + rotated
            # correctly), so they use sq_scan['bounds'] too.
            if sq_scan is not None:
                x0, y0, x1, y1 = sq_scan['bounds']
                dcx = int(sq_scan['cx'])
                dcy = int(sq_scan['cy'])
            else:
                # OOB / truly missing — GT coords as last-resort placeholder.
                tx = rect_gt['top_x']
                ty = rect_gt['top_y']
                x0, y0, x1, y1 = tx, ty, tx + sq - 1, ty + sq - 1
                dcx = tx + sq // 2
                dcy = ty + sq // 2

            # Filtered = not usable in GT direction, OR scan found black centre
            is_filtered = (not rect_gt[usable_k] or
                           (sq_scan is not None and sq_scan.get('filtered', False)))

            if is_filtered:
                # Draw black, do NOT update prev_state (matches encoder behaviour)
                draw_filled_rect(canvas, w, h, off, x0, y0, x1+1, y1+1, C_BLACK)
                n_filtered += 1
                continue

            if rect_gt.get('ANCHOR', False) or rect_gt[anchor_k]:
                draw_filled_rect(canvas, w, h, off, x0, y0, x1+1, y1+1, C_GREEN)
                prev_state = Config.NORMAL
                n_anchor += 1
                continue

            # Data square — use measured state from matched, fall back to NORMAL
            state = sq_scan.get(state_k, Config.NORMAL) if sq_scan else Config.NORMAL
            sq_color = C_RED if state == Config.GROWN else C_YELLOW
            draw_filled_rect(canvas, w, h, off, x0, y0, x1+1, y1+1, sq_color)

            bit = 1 if state != prev_state else 0
            dot_color = C_BLACK if bit else C_WHITE
            draw_dot(canvas, w, h, off, dcx, dcy, dot_color, r=dot_r)

            prev_state = state
            if state == Config.GROWN:
                n_grown += 1
            else:
                n_normal += 1

    write_bmp(img, canvas, w, h, off, path)
    basename = os.path.basename(path)
    log(f'  → {basename}  '
        f'(GREEN={n_anchor} anchor  RED={n_grown} grown  '
        f'YELLOW={n_normal} normal  BLACK={n_filtered} filtered  '
        f'white dot=bit0  black dot=bit1)')


def write_state_pixel_debug(img, w, h, off, matched, grid_rows, grid_cols,
                             cfg, path, log):
    """
    Write a debug image showing the measured (H,V) state combination for each
    cell by painting the actual flood-fill pixels in a distinctive colour.

    Colour key (H_state, V_state):
        RED    = (NORMAL, NORMAL)  — both directions normal
        YELLOW = (GROWN,  GROWN)   — both directions grown
        BLUE   = (NORMAL, GROWN)   — V-only grown
        GREEN  = (GROWN,  NORMAL)  — H-only grown
        BLACK  = filtered / synthesised / no data

    This paints the actual flood-fill pixel footprint (from the 'pixels' list
    stored during BFS), showing the true shape of each detected square in the
    scan image — not a synthetic rectangle from the bounding box.
    """
    canvas = make_blank(img, w, h, off, fill=0)
    N = Config.NORMAL
    G = Config.GROWN

    # RGB565 colours for the four state combinations
    C_NN = components_to_rgb565(31, 0,  0)    # RED    = NORMAL,NORMAL
    C_GG = components_to_rgb565(31, 63, 0)    # YELLOW = GROWN,GROWN
    C_NG = components_to_rgb565(0,  0,  31)   # BLUE   = NORMAL,GROWN (V-only)
    C_GN = components_to_rgb565(0,  63, 0)    # GREEN  = GROWN,NORMAL (H-only)

    n_nn = n_gg = n_ng = n_gn = n_filt = 0

    for row in range(grid_rows):
        for col in range(grid_cols):
            sq_scan = matched[row][col]
            if sq_scan is None or sq_scan.get('filtered') or sq_scan.get('synthesised'):
                n_filt += 1
                continue

            h_state = sq_scan.get('HORIZONTAL_state', N)
            v_state = sq_scan.get('VERTICAL_state', N)

            if h_state == N and v_state == N:
                c = C_NN; n_nn += 1
            elif h_state == G and v_state == G:
                c = C_GG; n_gg += 1
            elif h_state == N and v_state == G:
                c = C_NG; n_ng += 1
            else:   # h_state == G and v_state == N
                c = C_GN; n_gn += 1

            # Paint actual flood-fill pixels if available, else use bounding box
            pixel_list = sq_scan.get('pixels')
            if pixel_list:
                for px, py in pixel_list:
                    if 0 <= px < w and 0 <= py < h:
                        set_pixel_at(canvas, w, h, off, px, py, c)
            else:
                b = sq_scan.get('bounds')
                if b:
                    x0, y0, x1, y1 = b
                    draw_filled_rect(canvas, w, h, off, x0, y0, x1, y1, c)

    write_bmp(img, canvas, w, h, off, path)
    basename = os.path.basename(path)
    log(f'  → {basename}  '
        f'(RED={n_nn} NN  YELLOW={n_gg} GG  BLUE={n_ng} NG  GREEN={n_gn} GN  '
        f'BLACK={n_filt} filtered)')


# =============================================================================
# STEP 8 — MEASURE GROWN vs NORMAL FOR EACH DATA SQUARE
# =============================================================================

def measure_states(matched, grid_GT, grid_rows, grid_cols, cfg,
                   rotation_deg, log, log_file):
    """
    Step 8: determine HORIZONTAL_state and VERTICAL_state for every data square.

    TWO-STAGE PIXEL-COUNT CLASSIFIER
    ---------------------------------
    Every ANCHOR cell was forced NORMAL×NORMAL by the encoder, so its flood-fill
    pixel count is an unambiguous sq²×scale² reference.

    With sq and delta, the four encoding states have these expected pixel areas:
        NORMAL × NORMAL   →  sq × sq                = sq²
        H-only GROWN      →  (sq+delta) × sq        = sq² + delta×sq
        V-only GROWN      →  sq × (sq+delta)         = sq² + delta×sq
        BOTH GROWN        →  (sq+delta) × (sq+delta) = sq² + 2×delta×sq + delta²

    Relative to anchor_size (= sq² × scale²):
        NORMAL×NORMAL  →  1.00 × anchor_size
        one-grown      →  (1 + delta/sq)   × anchor_size   e.g. 1.25× for delta=10,sq=40
        both-grown     →  (1 + delta/sq)²  × anchor_size   e.g. 1.5625× for delta=10,sq=40

    Stage 1 — Bucket classification (scale-invariant):
        r = delta / sq
        low_threshold  = anchor_size × (1 + r/2)         # midpoint NORMAL ↔ one-grown
        high_threshold = anchor_size × (1 + r + r²/2)    # midpoint one-grown ↔ both-grown

        count < low_threshold   →  H=NORMAL, V=NORMAL
        count ≥ high_threshold  →  H=GROWN,  V=GROWN
        otherwise               →  exactly one direction grown → Stage 2

    The ratio comparison is automatically scale-invariant: both count and
    anchor_size scale by s² at any scan resolution.

    Stage 2 — Rotation tiebreaker (for middle bucket only):
        Distinguish (H=GROWN, V=NORMAL) from (H=NORMAL, V=GROWN) by checking
        whether the blob is wider or taller in grid-axis space.
        Growth is crossed: HORIZONTAL encodes via height, VERTICAL via width.

        true_w = h_extent × |cos θ| - v_extent × |sin θ|
        true_h = v_extent × |cos θ| - h_extent × |sin θ|
        true_h > true_w  →  H=GROWN, V=NORMAL  (taller = H encoding)
        else              →  H=NORMAL, V=GROWN  (wider  = V encoding)

        The signal is 2×delta pixels wide at full scale — much more robust
        than the old ±delta/2 approach.

    Anchor reference:
        For each data cell, the anchor reference is the pixel count of the
        nearest ANCHOR cell in the same row (for H) or column (for V).
        Uses the unified ANCHOR flag (outer ring + interior anchors).
        Falls back to global median if no anchors found in that row/col.

    Synthesised squares (no real blob) default to NORMAL × NORMAL.
    """
    import math as _math
    import statistics as _st

    theta = _math.radians(rotation_deg)
    ac    = abs(_math.cos(theta))
    as_   = abs(_math.sin(theta))
    sq    = float(cfg.RECT_SIZE)
    delta = float(cfg.DELTA)
    r     = delta / sq    # growth ratio

    # Thresholds as multipliers on anchor_size:
    #   low  = midpoint between 1.0× and (1+r)×  = 1 + r/2
    #   high = midpoint between (1+r)× and (1+r)² = (1+r) + r(1+r)/2 ... 
    #          simplified: midpoint = (1+r + (1+r)²) / 2 = (1+r)(1 + (1+r)/2) ...
    #          exact: ((1+r) + (1+r)²) / 2
    # Simpler: low_mult = 1 + r/2
    #          high_mult = (1+r) + ((1+r)² - (1+r))/2 = (1+r)(1 + r/2)
    #          equivalently = 1 + r + r²/2
    #          but the cleaner form from the spec is:
    #          low  = 1 + r/2                # = 1 + delta/(2×sq)
    #          high = 1 + 3r/2               # = 1 + 3×delta/(2×sq)
    # Note: the "3r/2" form from the spec text: midpoint between (1+r) and (1+2r+r²/sq)
    # At delta=10, sq=40: r=0.25, low=1.125, high=1.375
    # Let's use the spec's formula directly which puts midpoints equidistant from the buckets.
    low_mult  = 1.0 + r / 2.0           # midpoint NORMAL ↔ one-grown
    high_mult = 1.0 + 3.0 * r / 2.0     # midpoint one-grown ↔ both-grown

    def _get_extents(sq_scan):
        """Return (h_ext, v_ext) for a scan blob."""
        he = sq_scan.get('h_extent')
        ve = sq_scan.get('v_extent')
        if he is None or ve is None:
            x0, y0, x1, y1 = sq_scan['bounds']
            he = x1 - x0 + 1
            ve = y1 - y0 + 1
        return float(he), float(ve)

    def _true_wh(he, ve):
        """Rotation-correct axis-aligned extents to encoded width/height."""
        return he * ac - ve * as_, ve * ac - he * as_

    # ── Pre-compute anchor pixel counts per row and per column ──────────────
    # We use ALL anchor cells (including outer ring) because with the
    # threshold pass their pixel counts are now clean.
    row_anchor_counts = {}   # row -> list of pixel counts
    col_anchor_counts = {}   # col -> list of pixel counts
    all_anchor_counts = []

    for row in range(grid_rows):
        row_anchor_counts[row] = []
    for col in range(grid_cols):
        col_anchor_counts[col] = []

    for row in range(grid_rows):
        for col in range(grid_cols):
            gt_cell = grid_GT[row][col]
            if not gt_cell.get('ANCHOR', False):
                continue
            sc = matched[row][col]
            if sc and not sc.get('synthesised') and not sc.get('filtered'):
                n_pix = sc.get('size', 0)
                if n_pix > 0:
                    row_anchor_counts[row].append(n_pix)
                    col_anchor_counts[col].append(n_pix)
                    all_anchor_counts.append(n_pix)

    global_anchor_size = _st.median(all_anchor_counts) if all_anchor_counts else sq * sq

    def _get_anchor_ref_row(row):
        """Anchor pixel-count reference for a row."""
        vals = row_anchor_counts.get(row, [])
        return _st.median(vals) if vals else global_anchor_size

    def _get_anchor_ref_col(col):
        """Anchor pixel-count reference for a column."""
        vals = col_anchor_counts.get(col, [])
        return _st.median(vals) if vals else global_anchor_size

    # Estimate image scale for logging
    img_scale_est = _math.sqrt(global_anchor_size) / sq if global_anchor_size > 0 else 1.0

    log('\n=== Step 8: Measuring HORIZONTAL and VERTICAL states ===')
    log(f'  rotation={rotation_deg:.4f}  delta={delta}px  sq={sq}px  r=delta/sq={r:.4f}')
    log(f'  Classifier: pixel-count two-stage (anchors as NORMAL reference)')
    log(f'  img_scale_est={img_scale_est:.4f}  '
        f'global_anchor_size={global_anchor_size:.1f}px')
    log(f'  low_mult={low_mult:.4f}  high_mult={high_mult:.4f}')
    log(f'  global thresholds: low={global_anchor_size*low_mult:.1f}  '
        f'high={global_anchor_size*high_mult:.1f}')
    log(f'  Total anchor blobs for reference: {len(all_anchor_counts)}')
    log(f'  Stage-1: count < anchor×{low_mult:.3f} → NORMAL×NORMAL')
    log(f'           count ≥ anchor×{high_mult:.3f} → BOTH GROWN')
    log(f'  Stage-2 (middle): true_h > true_w → H-GROWN (taller), else V-GROWN (wider)')

    h_correct = h_total = 0
    v_correct = v_total = 0
    n_both = n_h_only = n_v_only = n_neither = n_synth = n_stage1 = n_stage2 = 0

    for row in range(grid_rows):
        usable_h = [grid_GT[row][col].get('usable_HORIZONTAL', False)
                    for col in range(grid_cols)]
        h_anchors = find_anchor_indices(usable_h)

        for col in range(grid_cols):
            sq_scan = matched[row][col]
            gt_cell = grid_GT[row][col]

            # ANCHOR cells: forced NORMAL × NORMAL by encoder, no bit to decode
            if gt_cell.get('ANCHOR', False):
                if sq_scan:
                    sq_scan['HORIZONTAL_state'] = Config.NORMAL
                    sq_scan['VERTICAL_state']   = Config.NORMAL
                continue

            uh = gt_cell.get('usable_HORIZONTAL', False)
            uv = gt_cell.get('usable_VERTICAL',   False)
            if not uh and not uv:
                if sq_scan:
                    sq_scan['HORIZONTAL_state'] = Config.NORMAL
                    sq_scan['VERTICAL_state']   = Config.NORMAL
                continue

            usable_v  = [grid_GT[r][col].get('usable_VERTICAL', False)
                         for r in range(grid_rows)]
            v_anchors = find_anchor_indices(usable_v)
            is_h_anchor = col in h_anchors and uh
            is_v_anchor = row in v_anchors and uv

            if sq_scan is None:
                if uh and not is_h_anchor:
                    h_total += 1
                if uv and not is_v_anchor:
                    v_total += 1
                continue

            if sq_scan.get('synthesised', False):
                sq_scan['HORIZONTAL_state'] = Config.NORMAL
                sq_scan['VERTICAL_state']   = Config.NORMAL
                n_synth += 1
                if uh and not is_h_anchor:
                    gt_hs = gt_cell.get('HORIZONTAL_state', Config.NORMAL)
                    h_correct += int(Config.NORMAL == gt_hs)
                    h_total   += 1
                if uv and not is_v_anchor:
                    gt_vs = gt_cell.get('VERTICAL_state', Config.NORMAL)
                    v_correct += int(Config.NORMAL == gt_vs)
                    v_total   += 1
                continue

            # ── Real flood-fill cell: pixel-count two-stage classifier ──────
            pixel_count = sq_scan.get('size', 0)
            he, ve      = _get_extents(sq_scan)

            # Get anchor reference — average of row and col references
            h_ref = _get_anchor_ref_row(row)
            v_ref = _get_anchor_ref_col(col)
            anchor_ref = (h_ref + v_ref) / 2.0

            low_thr  = anchor_ref * low_mult
            high_thr = anchor_ref * high_mult

            # Stage 1: bucket by pixel count
            if pixel_count < low_thr:
                # NORMAL × NORMAL
                h_grown = False
                v_grown = False
            elif pixel_count >= high_thr:
                # BOTH GROWN
                h_grown = True
                v_grown = True
                n_stage1 += 1
            else:
                # Middle bucket: exactly one direction grown → Stage 2
                # Use rotation-corrected width/height to determine which.
                # Crossed encoding: HORIZONTAL encodes via height (taller),
                #                   VERTICAL   encodes via width  (wider).
                true_w, true_h = _true_wh(he, ve)
                if true_h > true_w:
                    h_grown = True   # taller → HORIZONTAL encoding
                    v_grown = False
                else:
                    h_grown = False
                    v_grown = True   # wider → VERTICAL encoding
                n_stage2 += 1

            # Force anchors to NORMAL in their respective directions
            if is_h_anchor:
                h_grown = False
            if is_v_anchor:
                v_grown = False

            h_state = Config.GROWN if h_grown else Config.NORMAL
            v_state = Config.GROWN if v_grown else Config.NORMAL

            sq_scan['HORIZONTAL_state'] = h_state
            sq_scan['VERTICAL_state']   = v_state

            if uh and not is_h_anchor:
                gt_hs = gt_cell.get('HORIZONTAL_state', Config.NORMAL)
                match = (h_state == gt_hs)
                h_correct += int(match)
                h_total   += 1
                log_file(f'  H[{row},{col}]: n={pixel_count} '
                         f'he={he:.1f} ve={ve:.1f} '
                         f'anchor_ref={anchor_ref:.1f} low={low_thr:.1f} high={high_thr:.1f} '
                         f'measured={h_state} GT={gt_hs} {"OK" if match else "MISMATCH"}')

            if uv and not is_v_anchor:
                gt_vs = gt_cell.get('VERTICAL_state', Config.NORMAL)
                match = (v_state == gt_vs)
                v_correct += int(match)
                v_total   += 1
                log_file(f'  V[{row},{col}]: n={pixel_count} '
                         f'he={he:.1f} ve={ve:.1f} '
                         f'anchor_ref={anchor_ref:.1f} low={low_thr:.1f} high={high_thr:.1f} '
                         f'measured={v_state} GT={gt_vs} {"OK" if match else "MISMATCH"}')

            if h_state == Config.GROWN and v_state == Config.GROWN:
                n_both += 1
            elif h_state == Config.GROWN:
                n_h_only += 1
            elif v_state == Config.GROWN:
                n_v_only += 1
            else:
                n_neither += 1

    h_acc = 100.0 * h_correct / h_total if h_total else 0.0
    v_acc = 100.0 * v_correct / v_total if v_total else 0.0
    log(f'\n  Outcome counts: NORMAL×NORMAL={n_neither}  H-only={n_h_only}  '
        f'V-only={n_v_only}  BOTH={n_both}  synth={n_synth}  '
        f'stage1_both={n_stage1}  stage2_one={n_stage2}')
    log(f'  H accuracy: {h_correct}/{h_total} = {h_acc:.1f}%')
    log(f'  V accuracy: {v_correct}/{v_total} = {v_acc:.1f}%')

    return h_acc, v_acc


# =============================================================================
# STEP 10 — BIT EXTRACTION + MANCHESTER DECODE + RS DECODE
# =============================================================================

def extract_bits(matched, grid_GT, grid_rows, grid_cols, direction, log, log_file):
    """
    Differential Manchester decode from states stored in matched[][].

    Per-row bit strings and per-bit error positions go to log_file only.
    Summary counts (total bits, accuracy %) go to log (console + file).
    """
    usable_k = f'usable_{direction}'
    state_k  = f'{direction}_state'
    anchor_k = f'ANCHOR_{direction}'
    bits = []
    n_skipped_filtered = 0

    if direction == 'HORIZONTAL':
        outers   = range(grid_rows)
        inners   = range(grid_cols)
        get_gt   = lambda o, i: grid_GT[o][i]
        get_scan = lambda o, i: matched[o][i]
        label    = 'Row'
    else:
        outers   = range(grid_cols)
        inners   = range(grid_rows)
        get_gt   = lambda o, i: grid_GT[i][o]
        get_scan = lambda o, i: matched[i][o]
        label    = 'Col'

    log(f'\n=== Extracting {direction} bits ===')

    for outer in outers:
        usable  = [get_gt(outer, i)[usable_k] for i in inners]
        anchors = find_anchor_indices(usable)
        prev    = Config.NORMAL
        row_bits = []

        for inner in inners:
            gt_cell = get_gt(outer, inner)

            # Unified ANCHOR: reset chain, emit no bit (NORMAL×NORMAL reference)
            if gt_cell.get('ANCHOR', False):
                prev = Config.NORMAL
                continue

            if not usable[inner]:
                continue          # GAP — no bit, prev unchanged

            if inner in anchors:
                prev = Config.NORMAL
                continue          # directional ANCHOR — reset chain, no bit

            sq_scan = get_scan(outer, inner)

            # Scan-filtered: BFS found black centre — encoder put no data here,
            # so skip without emitting a bit and without updating prev
            if sq_scan is not None and sq_scan.get('filtered', False):
                n_skipped_filtered += 1
                continue

            state = sq_scan.get(state_k, Config.NORMAL) if sq_scan else Config.NORMAL
            bit   = 1 if state != prev else 0
            bits.append(bit)
            row_bits.append(bit)
            prev = state

        if row_bits:
            log_file(f'  {label} {outer:3d}: {"".join(str(b) for b in row_bits)}')

    if n_skipped_filtered:
        log(f'  Skipped {n_skipped_filtered} scan-filtered cells (no bit emitted, chain preserved)')

    # Compare first 304 bits to GT
    gt_bits = _gt_bits(grid_GT, grid_rows, grid_cols, direction)
    n_cmp = min(len(bits), len(gt_bits), 304)
    if n_cmp:
        ok  = sum(bits[i] == gt_bits[i] for i in range(n_cmp))
        pct = 100.0 * ok / n_cmp
        log(f'\n  {direction} vs GT (first {n_cmp} bits): {ok}/{n_cmp} = {pct:.1f}%')
        errs = [i for i in range(n_cmp) if bits[i] != gt_bits[i]]
        log_file(f'  Error positions (first 30): {errs[:30]}')
        log_file(f'  GT  first 64: {"".join(str(b) for b in gt_bits[:64])}')
        log_file(f'  Got first 64: {"".join(str(b) for b in bits[:64])}')
    else:
        log(f'  {direction}: no GT bits to compare')

    log(f'  {direction} total bits extracted: {len(bits)}')
    return bits


def _gt_bits(grid_GT, grid_rows, grid_cols, direction):
    """Extract expected bits from GT grid states (for accuracy comparison)."""
    usable_k = f'usable_{direction}'
    state_k  = f'{direction}_state'
    bits = []
    if direction == 'HORIZONTAL':
        outers = range(grid_rows); inners = range(grid_cols)
        get_gt = lambda o, i: grid_GT[o][i]
    else:
        outers = range(grid_cols); inners = range(grid_rows)
        get_gt = lambda o, i: grid_GT[i][o]

    for outer in outers:
        usable  = [get_gt(outer, i)[usable_k] for i in inners]
        anchors = find_anchor_indices(usable)
        prev    = Config.NORMAL
        for inner in inners:
            if not usable[inner]: continue
            if inner in anchors:
                prev = Config.NORMAL; continue
            state = get_gt(outer, inner).get(state_k, Config.NORMAL)
            bits.append(1 if state != prev else 0)
            prev = state
    return bits


def bits_to_message(bits, cfg, log, log_file, start_offset=0):
    """
    Try RS-decode every 304-bit window in bits[], stepping by 304 from start_offset.

    start_offset: the bit index of the first RS-aligned window.
      For H: 0  (the H stream always starts at codeword position 0).
      For V: (msg_bits - len(h_bits) % msg_bits) % msg_bits
             The encoder writes H then V continuously cycling the same
             repeating codeword, so V picks up mid-codeword at phase
             len(h_bits) % msg_bits, and the first aligned window in
             the V stream therefore starts at the offset above.
    """
    msg_bits = (cfg.MESSAGE_SIZE + cfg.RS_ERROR_BYTES) * 8
    n_bits   = len(bits)
    best     = None

    extra = f'  start_offset={start_offset}' if start_offset else ''
    log(f'\n=== RS decode  total_bits={n_bits}  window={msg_bits}{extra} ===')

    off = start_offset
    while off < n_bits:
        chunk = bits[off: off + msg_bits]
        if len(chunk) < msg_bits:
            chunk += [0] * (msg_bits - len(chunk))
        raw = bits_to_bytes(chunk)
        log_file(f'  Window @{off}: {bytes(raw).hex()}')
        try:
            decoded = rs_decode(bytes(raw))
            text    = bytes(decoded).rstrip(b'\x00')
            if best is None or len(text) > len(best):
                best = text
            log_file(f'  @{off}: OK → {repr(text[:60])}')
        except Exception as e:
            log_file(f'  @{off}: RS fail — {e}')
        off += msg_bits
    return best or b''


# =============================================================================
# SPRS HUMAN-ASSISTED DECODE
# =============================================================================

def _build_display_image_from_level_map(level_map, w, h, n_steps):
    """
    Build a numpy RGB array from the level_map for matplotlib display.
    
    Uses the level_map directly (integer levels 0..n_steps-1) instead of
    round-tripping through RGB565, which loses information due to the
    nonlinear 5-6-5 bit mapping.
    
    BMP stores rows bottom-up (y=0 = bottom), but matplotlib expects
    top-down (row 0 = top).  We flip by iterating y from h-1 down to 0.
    
    Returns: numpy array shape (h, w, 3) dtype uint8
    """
    import numpy as np
    max_lvl = max(n_steps - 1, 1)
    img = np.zeros((h, w, 3), dtype=np.uint8)
    for disp_y in range(h):
        bmp_y = h - 1 - disp_y  # flip: display row 0 = BMP row h-1 (top)
        row_off = bmp_y * w
        for x in range(w):
            lvl = level_map[row_off + x]
            grey = int(lvl * 255 / max_lvl)
            img[disp_y, x, 0] = grey
            img[disp_y, x, 1] = grey
            img[disp_y, x, 2] = grey
    return img


def _draw_grid_lines_sprs(ax, grid_to_scan, grid_rows, grid_cols):
    """
    Draw light-blue grid lines over the current axes using the bilinear
    grid_to_scan transform.  One line per cell boundary (grid_rows+1 horizontal
    lines, grid_cols+1 vertical lines), positioned at the half-cell offset so
    they run through the gaps between squares.

    WHY module-level: both SPRS H and V decode functions need this, and the
    BLIND combined picker has an identical inner version.  A single definition
    avoids drift between the two copies.
    """
    lc, la, lw = '#5599FF', 0.35, 0.6

    for row in range(grid_rows + 1):
        r_frac = max(0.0, min(grid_rows - 1.0, row - 0.5))
        xs = [grid_to_scan(grid_rows - 1 - r_frac, c)[0] for c in range(grid_cols)]
        ys = [grid_to_scan(grid_rows - 1 - r_frac, c)[1] for c in range(grid_cols)]
        ax.plot(xs, ys, color=lc, alpha=la, linewidth=lw, zorder=1)

    for col in range(grid_cols + 1):
        c_frac = max(0.0, min(grid_cols - 1.0, col - 0.5))
        xs = [grid_to_scan(grid_rows - 1 - r, c_frac)[0] for r in range(grid_rows)]
        ys = [grid_to_scan(grid_rows - 1 - r, c_frac)[1] for r in range(grid_rows)]
        ax.plot(xs, ys, color=lc, alpha=la, linewidth=lw, zorder=1)


def sprs_four_corner_picker(quant_img, w, h, off, cfg, level_map, grid_GT,
                             grid_rows, grid_cols, log):
    """
    Pick 5 cell centres at each of the 4 image corners.
    From these 20 points, compute a full perspective transform that maps
    (row, col) → (scan_x, scan_y) for every grid cell.

    Each corner picker shows the cleaned quantised image zoomed around the
    estimated corner location.  The user clicks 5 cell centres:
      TL: [0,0], [0,1], [0,2], [1,0], [2,0]
      TR: [0,C-1], [0,C-2], [0,C-3], [1,C-1], [2,C-1]
      BR: [R-1,C-1], [R-1,C-2], [R-1,C-3], [R-2,C-1], [R-3,C-1]
      BL: [R-1,0], [R-1,1], [R-1,2], [R-2,0], [R-3,0]

    Returns a dict mapping (row, col) → (scan_cx, scan_cy) for all picked
    points, plus a bilinear interpolation function for arbitrary (row, col).
    """
    try:
        import matplotlib
        matplotlib.use('TkAgg')
        import matplotlib.pyplot as plt
        from matplotlib.patches import Circle
        import numpy as np
    except ImportError:
        log('  WARNING: matplotlib/numpy not available')
        return None

    sq   = cfg.RECT_SIZE
    gap  = cfg.RECT_SPACING
    cell = sq + gap
    R    = grid_rows
    C    = grid_cols

    # Build displayable image from level_map (avoids RGB565 round-trip,
    # correct top-down orientation for matplotlib)
    img_array = _build_display_image_from_level_map(level_map, w, h, cfg.QUANT_LEVEL)

    # Rainbow colours for the 5 guide circles
    rainbow_colors = ['red', 'orange', 'yellow', 'green', 'blue']
    corners = {
        'TL': {
            'cells': [(0,0), (0,1), (0,2), (1,0), (2,0)],
            'est_x': w * 0.05, 'est_y': h * 0.05,
            'zoom_margin_right': 0.25, 'zoom_margin_down': 0.25,
            'order_words': [
                '1 (RED circle):    corner square',
                '2 (ORANGE circle): one right of corner',
                '3 (YELLOW circle): two right of corner',
                '4 (GREEN circle):  one down from corner',
                '5 (BLUE circle):   two down from corner',
            ],
            'short_title': 'Corner 1/4 — TOP-LEFT: click corner, then right, then down',
        },
        'TR': {
            'cells': [(0,C-1), (0,C-2), (0,C-3), (1,C-1), (2,C-1)],
            'est_x': w * 0.95, 'est_y': h * 0.05,
            'zoom_margin_right': -0.25, 'zoom_margin_down': 0.25,
            'order_words': [
                '1 (RED circle):    corner square',
                '2 (ORANGE circle): one left of corner',
                '3 (YELLOW circle): two left of corner',
                '4 (GREEN circle):  one down from corner',
                '5 (BLUE circle):   two down from corner',
            ],
            'short_title': 'Corner 2/4 — TOP-RIGHT: click corner, then left, then down',
        },
        'BR': {
            'cells': [(R-1,C-1), (R-1,C-2), (R-1,C-3), (R-2,C-1), (R-3,C-1)],
            'est_x': w * 0.95, 'est_y': h * 0.95,
            'zoom_margin_right': -0.25, 'zoom_margin_down': -0.25,
            'order_words': [
                '1 (RED circle):    corner square',
                '2 (ORANGE circle): one left of corner',
                '3 (YELLOW circle): two left of corner',
                '4 (GREEN circle):  one up from corner',
                '5 (BLUE circle):   two up from corner',
            ],
            'short_title': 'Corner 3/4 — BOTTOM-RIGHT: click corner, then left, then up',
        },
        'BL': {
            'cells': [(R-1,0), (R-1,1), (R-1,2), (R-2,0), (R-3,0)],
            'est_x': w * 0.05, 'est_y': h * 0.95,
            'zoom_margin_right': 0.25, 'zoom_margin_down': -0.25,
            'order_words': [
                '1 (RED circle):    corner square',
                '2 (ORANGE circle): one right of corner',
                '3 (YELLOW circle): two right of corner',
                '4 (GREEN circle):  one up from corner',
                '5 (BLUE circle):   two up from corner',
            ],
            'short_title': 'Corner 4/4 — BOTTOM-LEFT: click corner, then right, then up',
        },
    }

    all_picks = {}  # (row, col) → (disp_x, disp_y)

    for corner_name in ['TL', 'TR', 'BR', 'BL']:
        cinfo = corners[corner_name]
        cells_to_pick = cinfo['cells']
        labels = [f'[{r},{c}]' for r, c in cells_to_pick]

        # Estimate zoom region (est_x, est_y are in display coords: 0=top-left)
        est_cx = cinfo['est_x']
        est_cy = cinfo['est_y']
        margin_x = int(abs(cinfo['zoom_margin_right']) * w)
        margin_y = int(abs(cinfo['zoom_margin_down']) * h)

        if cinfo['zoom_margin_right'] >= 0:
            zoom_x0 = max(0, int(est_cx) - margin_x // 4)
            zoom_x1 = min(w, int(est_cx) + margin_x)
        else:
            zoom_x0 = max(0, int(est_cx) - margin_x)
            zoom_x1 = min(w, int(est_cx) + margin_x // 4)

        # zoom_margin_down > 0 means "show more below" (larger display y)
        if cinfo['zoom_margin_down'] >= 0:
            zoom_y0 = max(0, int(est_cy) - margin_y // 4)
            zoom_y1 = min(h, int(est_cy) + margin_y)
        else:
            zoom_y0 = max(0, int(est_cy) - margin_y)
            zoom_y1 = min(h, int(est_cy) + margin_y // 4)

        print(f'\n{"="*60}')
        print(f'  {cinfo["short_title"]}')
        print(f'  Click 5 square centres:')
        for word in cinfo['order_words']:
            print(f'    {word}')
        print(f'  (Close window to cancel)')
        print(f'{"="*60}')

        fig, ax = plt.subplots(1, 1, figsize=(16, 12))
        ax.imshow(img_array)
        ax.set_xlim(zoom_x0, zoom_x1)
        ax.set_ylim(zoom_y1, zoom_y0)
        ax.set_title(cinfo['short_title'], fontsize=14)

        # Draw rainbow guide circles at estimated cell positions
        # Use rough estimate: cells are evenly spaced, scale from image size
        est_cell_px = max(w, h) / max(R, C)  # rough cell size
        guide_radius = est_cell_px * 0.35
        cells = cells_to_pick
        for i, (cr, cc) in enumerate(cells):
            dr = cr - cells[0][0]
            dc = cc - cells[0][1]
            gx = est_cx + dc * est_cell_px
            gy = est_cy + dr * est_cell_px
            circ = Circle((gx, gy), guide_radius, fill=False,
                          edgecolor=rainbow_colors[i], linewidth=2.5,
                          linestyle='--')
            ax.add_patch(circ)

        # If we have previous picks, draw predicted grid lines
        if len(all_picks) >= 5:
            pass  # will improve later

        plt.tight_layout()

        # Collect clicks one at a time so each gets its own colour crosshair.
        # show_clicks=False suppresses matplotlib's default red cross; we draw
        # our own in the correct rainbow colour immediately on each press.
        pts        = []
        cross_size = est_cell_px * 0.55   # crosshair arm length in data units

        def _on_corner_click(event):
            if event.inaxes != ax:
                return
            if event.button != 1:
                return
            if len(pts) >= 5:
                return
            idx = len(pts)
            pts.append((event.xdata, event.ydata))
            col = rainbow_colors[idx]
            cx_ = event.xdata
            cy_ = event.ydata
            ax.plot([cx_ - cross_size, cx_ + cross_size], [cy_, cy_],
                    color=col, linewidth=2.2, zorder=10)
            ax.plot([cx_, cx_], [cy_ - cross_size, cy_ + cross_size],
                    color=col, linewidth=2.2, zorder=10)
            ax.set_title(
                f'{cinfo["short_title"]}  [{idx+1}/5 clicked]',
                fontsize=13)
            fig.canvas.draw_idle()
            if len(pts) == 5:
                fig.canvas.flush_events()
                import time; time.sleep(0.35)
                plt.close(fig)

        fig.canvas.mpl_connect('button_press_event', _on_corner_click)

        try:
            plt.show(block=True)
        except Exception:
            plt.close(fig)
            log(f'  {corner_name} picker cancelled')
            return None

        if len(pts) < 5:
            plt.close(fig)
            log(f'  Only {len(pts)} clicks for {corner_name} (need 5) — cancelled')
            return None

        for i, (r, c) in enumerate(cells_to_pick):
            all_picks[(r, c)] = pts[i]
            log(f'    [{r},{c}] = ({pts[i][0]:.1f}, {pts[i][1]:.1f})')

    # ── Build bilinear interpolation from the 4 corner regions ──────────
    # We have 20 picked points.  Use least-squares to fit a perspective
    # transform:  (scan_x, scan_y) = f(row, col)
    # For simplicity, use bilinear:
    #   scan_x = a0 + a1*col + a2*row + a3*col*row
    #   scan_y = b0 + b1*col + b2*row + b3*col*row

    picked_list = list(all_picks.items())
    n = len(picked_list)
    # Build matrices for least-squares
    A_mat = []
    bx_vec = []
    by_vec = []
    for (r, c), (sx, sy) in picked_list:
        A_mat.append([1.0, float(c), float(r), float(c) * float(r)])
        bx_vec.append(sx)
        by_vec.append(sy)

    import numpy as np
    A = np.array(A_mat)
    bx = np.array(bx_vec)
    by = np.array(by_vec)

    # Least squares: A @ coeffs = b
    ax_coeffs, _, _, _ = np.linalg.lstsq(A, bx, rcond=None)
    ay_coeffs, _, _, _ = np.linalg.lstsq(A, by, rcond=None)

    def grid_to_scan(row, col):
        """Map (row, col) → (scan_x, scan_y) using bilinear fit."""
        x = ax_coeffs[0] + ax_coeffs[1]*col + ax_coeffs[2]*row + ax_coeffs[3]*col*row
        y = ay_coeffs[0] + ay_coeffs[1]*col + ay_coeffs[2]*row + ay_coeffs[3]*col*row
        return (float(x), float(y))

    # Validate: check residuals at picked points
    log(f'\n  Bilinear fit residuals:')
    for (r, c), (sx, sy) in picked_list:
        px, py = grid_to_scan(r, c)
        err = math.hypot(px - sx, py - sy)
        log(f'    [{r},{c}]: predicted=({px:.1f},{py:.1f}) actual=({sx:.1f},{sy:.1f}) err={err:.1f}px')

    return {
        'picks': all_picks,
        'grid_to_scan': grid_to_scan,
        'ax_coeffs': ax_coeffs.tolist(),
        'ay_coeffs': ay_coeffs.tolist(),
    }


# =============================================================================
# BORDER MIDPOINT PICK  +  RECTIFICATION
# =============================================================================

def pick_border_midpoints(img_array, grid_to_scan, grid_rows, grid_cols,
                           img_w, img_h, log):
    """
    Step 1b: pick the centre pixel of the 4 border midpoint anchor squares.

    Shows the full image.  User makes 4 clicks in order:
      1 RED   — top border midpoint    (y-value used; x ignored)
      2 ORANGE— bottom border midpoint (y-value used; x ignored)
      3 YELLOW— left border midpoint   (x-value used; y ignored)
      4 GREEN — right border midpoint  (x-value used; y ignored)

    For top/bottom the y-coordinate pins the row extent of the grid.
    For left/right the x-coordinate pins the column extent.
    Together these 4 values let build_rectified_image() map output pixels
    exactly to the scan area of the printed grid.

    A full-width horizontal guide line is drawn after each top/bottom click,
    and a full-height vertical guide line after each left/right click, so the
    user can see which axis they are calibrating.

    Returns dict with keys 'top_y', 'bottom_y', 'left_x', 'right_x',
    or None if the user closes the window before completing all 4 clicks.
    """
    try:
        import matplotlib
        matplotlib.use('TkAgg')
        import matplotlib.pyplot as plt
    except ImportError:
        log('  WARNING: matplotlib not available — skipping midpoint pick')
        return None

    order = [
        ('top',    'red',    'TOP border mid  — click centre of top-border anchor square\n'
                             '(y-axis matters; x is ignored)'),
        ('bottom', '#FF8C00','BOTTOM border mid — click centre of bottom-border anchor square\n'
                             '(y-axis matters; x is ignored)'),
        ('left',   'yellow', 'LEFT border mid  — click centre of left-border anchor square\n'
                             '(x-axis matters; y is ignored)'),
        ('right',  '#00CC44','RIGHT border mid — click centre of right-border anchor square\n'
                             '(x-axis matters; y is ignored)'),
    ]

    # Project the bilinear midpoints as starting-point guide crosses
    mid_vr = (grid_rows - 1) / 2.0   # visual_row for vertical midpoint
    mid_c  = (grid_cols - 1) / 2.0
    guide = {
        'top':    grid_to_scan(0,            mid_c),   # visual_row 0 = GT top row
        'bottom': grid_to_scan(grid_rows - 1, mid_c),  # visual_row R-1 = GT bottom row
        'left':   grid_to_scan(mid_vr,        0),
        'right':  grid_to_scan(mid_vr,        grid_cols - 1),
    }

    results = {}
    keys    = [k for k, _, _ in order]

    print('\n' + '='*70)
    print('  STEP 1b: BORDER MIDPOINT PICK + RECTIFICATION')
    print('='*70)
    print('  Click the centre of the anchor square at each border midpoint.')
    print('  Click order (4 clicks total):')
    for k, _, desc in order:
        print(f'    {desc.splitlines()[0]}')
    print('')
    print('  WHY: these 4 clicks let the decoder measure barrel/pincushion')
    print('  distortion and build a corrected (rectified) image.')
    print('  A horizontal guide line is drawn for top/bottom clicks;')
    print('  a vertical guide line for left/right clicks.')
    print('  Faint + markers show the bilinear predicted position for reference.')
    print('')
    print('  Close the window early to skip — the bilinear estimate will be used.')
    print('='*70)

    fig, ax = plt.subplots(1, 1, figsize=(16, 12))
    ax.imshow(img_array, aspect='equal')
    ax.set_xlim(0, img_w)
    ax.set_ylim(img_h, 0)

    # Draw faint bilinear-predicted guide crosses for reference
    for k, col, _ in order:
        gx, gy = guide[k]
        ax.plot(gx, gy, '+', color=col, markersize=14, markeredgewidth=1.5,
                alpha=0.45, zorder=3)

    idx_box = [0]   # mutable so callback can mutate it

    def _update_title():
        if idx_box[0] < 4:
            k, col, desc = order[idx_box[0]]
            ax.set_title(
                f'Border midpoint pick  [{idx_box[0]+1}/4]  —  {desc}',
                fontsize=11, color=col)
        else:
            ax.set_title('All 4 midpoints picked — closing…', fontsize=11)
        fig.canvas.draw_idle()

    _update_title()

    def _on_click(event):
        if event.inaxes != ax:
            return
        if event.button != 1:
            return
        i = idx_box[0]
        if i >= 4:
            return
        k, col, _ = order[i]
        x, y = event.xdata, event.ydata

        if k in ('top', 'bottom'):
            # horizontal guide line across full image width
            ax.axhline(y=y, color=col, linewidth=1.4, alpha=0.85, zorder=5)
            results[k + '_y'] = y
            log(f'  Midpoint {k}: y={y:.1f}  (x={x:.1f} ignored)')
        else:
            # vertical guide line across full image height
            ax.axvline(x=x, color=col, linewidth=1.4, alpha=0.85, zorder=5)
            results[k + '_x'] = x
            log(f'  Midpoint {k}: x={x:.1f}  (y={y:.1f} ignored)')

        # Small dot at actual click point
        ax.plot(x, y, 'o', color=col, markersize=7, zorder=6)

        idx_box[0] += 1
        _update_title()

        if idx_box[0] == 4:
            import time
            fig.canvas.flush_events()
            time.sleep(0.4)
            plt.close(fig)

    fig.canvas.mpl_connect('button_press_event', _on_click)
    plt.tight_layout()

    try:
        plt.show(block=True)
    except Exception:
        plt.close(fig)

    if len(results) < 4:
        log(f'  Midpoint pick incomplete ({len(results)}/4) — using bilinear estimate')
        # Fill any missing values from the bilinear projection
        if 'top_y'    not in results: results['top_y']    = guide['top'][1]
        if 'bottom_y' not in results: results['bottom_y'] = guide['bottom'][1]
        if 'left_x'   not in results: results['left_x']   = guide['left'][0]
        if 'right_x'  not in results: results['right_x']  = guide['right'][0]

    return results


def build_rectified_image(img_array, grid_to_scan, grid_rows, grid_cols,
                           midpoints, img_w, img_h, log):
    """
    Build a rectified (de-warped) version of img_array in two passes:

    PASS 1 - Perspective correction (bilinear warp)
      For each output pixel (ox, oy) map to fractional grid position
      (visual_row, col) uniformly, look up source at grid_to_scan(vr, col).
      Straightens trapezoid/perspective.  Edges may still bow from barrel.

    PASS 2 - Radial undistortion (Brown-Conrady k1)
      After pass 1 the grid is linear in output space.  Predicted midpoint
      output positions are simply the linear grid positions.  We compare
      r_u (predicted distance from output centre) with r_d (actual, derived
      from the midpoint clicks scaled to output pixels) and solve:
          k1 = (r_d/r_u - 1) / r_u^2
      for each of the 4 midpoints, average k1, then apply inverse radial map:
          r_d = r_u*(1 + k1*r_u^2)  -- forward model
      sampling from the pass-1 result at the distorted position r_d.
      This pulls bowed edges straight.

    Returns (rectified_array, grid_to_scan_rect).
    grid_to_scan_rect maps (visual_row, col) -> output pixel linearly.
    """
    import numpy as np

    top_y    = midpoints["top_y"]
    bottom_y = midpoints["bottom_y"]
    left_x   = midpoints["left_x"]
    right_x  = midpoints["right_x"]

    h_out, w_out = img_array.shape[:2]
    R = float(grid_rows - 1)
    C = float(grid_cols - 1)

    # Bilinear coefficients from grid_to_scan
    x00, y00 = grid_to_scan(0, 0)
    x01, y01 = grid_to_scan(0, C)
    x10, y10 = grid_to_scan(R, 0)
    x11, y11 = grid_to_scan(R, C)
    a0=x00; a1=(x01-x00)/C; a2=(x10-x00)/R; a3=(x11-x01-x10+x00)/(R*C)
    b0=y00; b1=(y01-y00)/C; b2=(y10-y00)/R; b3=(y11-y01-y10+y00)/(R*C)

    # PASS 1: perspective warp
    vr_1d  = np.linspace(0, R, h_out)
    col_1d = np.linspace(0, C, w_out)
    VR, COL = np.meshgrid(vr_1d, col_1d, indexing="ij")
    vr_f = VR.ravel(); col_f = COL.ravel()

    src_x = (a0 + a1*col_f + a2*vr_f + a3*col_f*vr_f).reshape(h_out, w_out)
    src_y = (b0 + b1*col_f + b2*vr_f + b3*col_f*vr_f).reshape(h_out, w_out)
    src_x = np.clip(src_x, 0, w_out-1).astype(np.float32)
    src_y = np.clip(src_y, 0, h_out-1).astype(np.float32)

    def _bsample(img, sx, sy):
        x0i = np.floor(sx).astype(np.int32)
        x1i = np.clip(x0i+1, 0, img.shape[1]-1)
        y0i = np.floor(sy).astype(np.int32)
        y1i = np.clip(y0i+1, 0, img.shape[0]-1)
        wx = (sx-x0i)[..., np.newaxis]; wy = (sy-y0i)[..., np.newaxis]
        return np.clip(
            (1-wy)*((1-wx)*img[y0i,x0i]+wx*img[y0i,x1i]) +
               wy *((1-wx)*img[y1i,x0i]+wx*img[y1i,x1i]),
            0, 255).astype(np.uint8)

    perspective_corrected = _bsample(img_array, src_x, src_y)

    # Bilinear predictions at the 4 border midpoints (in source pixels)
    pred_top_x,    pred_top_y    = grid_to_scan(0,   C/2)
    pred_bottom_x, pred_bottom_y = grid_to_scan(R,   C/2)
    pred_left_x,   pred_left_y   = grid_to_scan(R/2, 0  )
    pred_right_x,  pred_right_y  = grid_to_scan(R/2, C  )

    # Scale residuals from source pixels to output pixels
    y_scale = h_out / max(pred_bottom_y - pred_top_y, 1.0)
    x_scale = w_out / max(pred_right_x  - pred_left_x,  1.0)

    # Output image centre
    ocx = w_out / 2.0
    ocy = h_out / 2.0

    # Predicted output positions of the 4 midpoints (straight grid)
    # After pass 1 the grid is perfectly linear so these are exact
    pred_out = {
        "top":    (ocx,        0.0       ),
        "bottom": (ocx,        h_out-1.0 ),
        "left":   (0.0,        ocy       ),
        "right":  (w_out-1.0,  ocy       ),
    }
    # Actual output positions: shift by scaled residual
    actual_out = {
        "top":    (ocx, 0.0       + (top_y    - pred_top_y)    * y_scale),
        "bottom": (ocx, h_out-1.0 + (bottom_y - pred_bottom_y) * y_scale),
        "left":   (0.0       + (left_x  - pred_left_x)  * x_scale, ocy),
        "right":  (w_out-1.0 + (right_x - pred_right_x) * x_scale, ocy),
    }

    k1_estimates = []
    for name in ("top", "bottom", "left", "right"):
        px, py = pred_out[name]
        ax_, ay_ = actual_out[name]
        r_u = math.hypot(px - ocx, py - ocy)
        r_d = math.hypot(ax_ - ocx, ay_ - ocy)
        if r_u > 1.0:
            k1_est = (r_d / r_u - 1.0) / (r_u ** 2)
            k1_estimates.append(k1_est)
            log(f"  k1 from {name}: r_u={r_u:.1f} r_d={r_d:.1f} k1={k1_est:.4e}")

    if not k1_estimates:
        log("  WARNING: no valid k1 estimates - skipping radial undistortion")
        def grid_to_scan_rect(visual_row, col):
            return (float(col)/C*(w_out-1), float(visual_row)/R*(h_out-1))
        return perspective_corrected, grid_to_scan_rect

    k1 = sum(k1_estimates) / len(k1_estimates)
    log(f"  k1 average = {k1:.4e}  (from {len(k1_estimates)} midpoints)")

    # PASS 2: radial correction applied to perspective_corrected.
    # Each output pixel (ox,oy) is at radius r_d from centre — that is where
    # the barrel-distorted content currently sits.  We want to find r_u such
    # that r_u*(1 + k1*r_u^2) = r_d, then sample the source at r_u.
    # This pulls the bowed midpoints inward while leaving the centre unchanged.
    # Newton iteration: f(r_u) = r_u*(1+k1*r_u^2) - r_d = 0
    xs = np.arange(w_out, dtype=np.float64)
    ys = np.arange(h_out, dtype=np.float64)
    XG, YG = np.meshgrid(xs, ys)
    dxc = XG - ocx
    dyc = YG - ocy
    r_d2d = np.sqrt(dxc**2 + dyc**2)

    # Newton solve for r_u (4 iterations — converges for typical k1)
    r_u2d = r_d2d.copy()
    for _ in range(4):
        f  = r_u2d * (1.0 + k1 * r_u2d**2) - r_d2d
        fp = 1.0 + 3.0 * k1 * r_u2d**2
        fp = np.where(np.abs(fp) < 1e-10, 1e-10, fp)
        r_u2d = r_u2d - f / fp

    scale2d = np.where(r_d2d > 0.5, r_u2d / r_d2d, 1.0)

    # WHY normalise by corner scale:
    # For barrel distortion scale2d < 1 everywhere (r_u < r_d), so source
    # coords are pulled inward and the canvas corners get no source data —
    # they appear black.  The corner is the farthest point from centre so it
    # has the smallest scale value.  Dividing all source coords by that minimum
    # scale zooms the undistorted image outward just enough so the corners
    # still reach the canvas edge, while preserving the relative correction
    # (midpoints still move more than the centre).
    r_corner = math.hypot(ocx, ocy)
    r_u_corner = r_corner  # Newton solve at single point
    for _ in range(4):
        f  = r_u_corner * (1.0 + k1 * r_u_corner**2) - r_corner
        fp = 1.0 + 3.0 * k1 * r_u_corner**2
        if abs(fp) < 1e-10:
            break
        r_u_corner -= f / fp
    corner_scale = r_u_corner / r_corner if r_corner > 0.5 else 1.0
    log(f"  Corner scale factor = {corner_scale:.6f}  "
        f"(zoom normalisation = {1.0/corner_scale:.6f})")

    # Normalise: divide source coords by corner_scale so corners reach canvas edge
    norm_scale2d = scale2d / corner_scale

    src2_x = np.clip(ocx + dxc*norm_scale2d, 0, w_out-1).astype(np.float32)
    src2_y = np.clip(ocy + dyc*norm_scale2d, 0, h_out-1).astype(np.float32)

    rectified = _bsample(perspective_corrected, src2_x, src2_y)

    def grid_to_scan_rect(visual_row, col):
        return (float(col)/C*(w_out-1), float(visual_row)/R*(h_out-1))

    log(f"  Rectification complete: perspective + radial k1={k1:.4e}  {w_out}x{h_out}px")
    return rectified, grid_to_scan_rect

def write_numpy_rgb_as_bmp(arr, path):
    """
    Write a numpy uint8 RGB array (H×W×3, top-down) as a 24-bit BMP file.

    WHY not reuse write_bmp: that function works with 16-bit RGB565 pixel
    buffers.  This helper writes standard 24-bit BMPs (BGR byte order, rows
    stored bottom-up with 4-byte row padding) which every image viewer can open.
    """
    import struct
    h, w = arr.shape[:2]
    row_pad     = (4 - (w * 3) % 4) % 4
    pixel_bytes = (w * 3 + row_pad) * h
    file_size   = 54 + pixel_bytes

    bmp_hdr = struct.pack('<2sIHHI', b'BM', file_size, 0, 0, 54)
    dib_hdr = struct.pack('<IiiHHIIiiII',
                          40, w, -h, 1, 24, 0, pixel_bytes, 2835, 2835, 0, 0)
    row_pad_bytes = b'\x00' * row_pad

    pixels = bytearray()
    for row in range(h):
        for col in range(w):
            r, g, b = int(arr[row, col, 0]), int(arr[row, col, 1]), int(arr[row, col, 2])
            pixels += bytes([b, g, r])
        pixels += row_pad_bytes

    with open(path, 'wb') as f:
        f.write(bmp_hdr + dib_hdr + bytes(pixels))


def run_midpoint_pick_and_rectify(img_array, grid_to_scan, grid_rows, grid_cols,
                                   img_w, img_h, cfg, log):
    """
    Orchestrates steps 1b and 1c:
      1b. Show full image; user clicks 4 border midpoint anchor centres.
      1c. Build rectified image from the bilinear warp + midpoint extent.
          Write debug BMP decode_03_rectified.bmp.
          Return (rectified_array, grid_to_scan_rect).

    If the user closes the midpoint window early, missing midpoints are filled
    from the bilinear projection so the step always completes.
    """
    midpoints = pick_border_midpoints(
        img_array, grid_to_scan, grid_rows, grid_cols, img_w, img_h, log)

    # midpoints is always a complete dict (pick_border_midpoints fills gaps)
    rectified, g2s_rect = build_rectified_image(
        img_array, grid_to_scan, grid_rows, grid_cols,
        midpoints, img_w, img_h, log)

    # Write debug BMP
    out_path = debug_path(cfg, 'decode_03_rectified.bmp')
    try:
        write_numpy_rgb_as_bmp(rectified, out_path)
        print(f'  Debug BMP written: {out_path}')
        log(f'  Rectified debug BMP: {out_path}')
    except Exception as exc:
        log(f'  WARNING: could not write decode_03_rectified.bmp: {exc}')

    return rectified, g2s_rect



def sprs_human_horizontal_decode(quant_img, w, h, off, cfg, level_map,
                                  grid_GT, grid_rows, grid_cols,
                                  grid_to_scan, log, log_file,
                                  img_array_override=None):
    """
    Human-assisted horizontal bit decode for SPRS mode.

    For each row of the grid, display the SPRS image with overlaid markers:
      - Green filled square: ANCHOR cell (NORMAL reference)
      - Green unfilled square: cell immediately before the ANCHOR (for size
        comparison — user can see if anchor is same or different size)
      - Red/blue/pink/light-blue circles: data cells coloured by RS codeword
      - Black squares: filtered cells (no data)

    The HORIZONTAL encoding uses VERTICAL growth (taller squares) so that
    size differences are easy to spot when scanning left-to-right.
    The user LEFT-clicks any data cell where they observe a TALLER square
    (GROWN state = taller than the ANCHOR reference in that row).
    RIGHT-click ends the row and moves to the next.

    Returns a list of extracted bits (same format as extract_bits),
    or the string 'REPICK' if the user requested re-picking corners.
    """
    try:
        import matplotlib
        matplotlib.use('TkAgg')
        import matplotlib.pyplot as plt
        from matplotlib.patches import Rectangle, Circle
        import numpy as np
    except ImportError:
        log('  WARNING: matplotlib/numpy not available')
        return []

    sq   = cfg.RECT_SIZE
    gap  = cfg.RECT_SPACING
    cell = sq + gap

    # Use pre-built (possibly distortion-corrected) image if provided;
    # otherwise build from level_map as normal.
    if img_array_override is not None:
        img_array = img_array_override
    else:
        img_array = _build_display_image_from_level_map(level_map, w, h, cfg.QUANT_LEVEL)

    # Estimate cell size in scan pixels from the bilinear transform
    p00 = grid_to_scan(0, 0)
    p01 = grid_to_scan(0, 1)
    scan_cell = math.hypot(p01[0] - p00[0], p01[1] - p00[1])
    scan_sq = scan_cell * sq / cell
    half_sq = scan_sq / 2.0

    all_bits = []
    bit_idx = 0  # global bit counter for RS codeword colouring
    RS_BITS = (cfg.MESSAGE_SIZE + cfg.RS_ERROR_BYTES) * 8  # 304
    MSG_BITS = cfg.MESSAGE_SIZE * 8                         # 240
    RS_PARITY_BITS = cfg.RS_ERROR_BYTES * 8                 # 64

    # Accumulate completed-row bits across the session for live hex display.
    # completed_rows_bits[gt_row] = list of Manchester bits for that row.
    # Current row's live bits are computed on the fly from grown_cols.
    completed_rows_bits = {}

    def _bits_to_hex(bit_list):
        """Pack bits (MSB-first) into bytes; return uppercase hex string."""
        result = []
        for i in range(0, len(bit_list), 8):
            chunk = bit_list[i:i+8]
            chunk = chunk + [0] * (8 - len(chunk))
            val = 0
            for b in chunk:
                val = (val << 1) | b
            result.append(val)
        return bytes(result).hex().upper()

    def _assemble_global_bits(current_gt_row, current_cells_info, current_grown_cols):
        """
        Build the full bit stream by combining completed rows (GT order)
        with the current row's live decode.  Splits into per-codeword
        lists and returns a structured result for display.

        Since we now process rows in GT order (0, 1, 2, ...), completed
        rows are always before the current row in the stream.

        Returns list of dicts, one per codeword:
          [{'index': 0, 'msg_bits': [...], 'rs_bits': [...],
            'msg_hex': str, 'rs_hex': str, 'ascii': str}, ...]
        """
        # Assemble bits in GT row order (0..R-1)
        stream = []
        for gt_r in range(grid_rows):
            if gt_r == current_gt_row:
                # Use live bits from current row
                prev_st = Config.NORMAL
                for c in current_cells_info:
                    if c['role'] == 'ANCHOR':
                        prev_st = Config.NORMAL
                        continue
                    if c['role'] == 'FILTERED':
                        continue
                    if c['role'] == 'DATA':
                        st = Config.GROWN if c['col'] in current_grown_cols else Config.NORMAL
                        stream.append(1 if st != prev_st else 0)
                        prev_st = st
            elif gt_r in completed_rows_bits:
                stream.extend(completed_rows_bits[gt_r])
            # Rows after current_gt_row are not yet processed — skip

        # Split stream into codewords, showing full message space with placeholders
        codewords = []
        cw_idx = 0
        pos = 0
        while pos < len(stream):
            cw_bits = stream[pos:pos + RS_BITS]
            msg_part = cw_bits[:MSG_BITS]
            rs_part  = cw_bits[MSG_BITS:RS_BITS]

            # Build hex with '..' placeholders for missing bytes
            # Message: 30 bytes (240 bits), RS: 8 bytes (64 bits)
            msg_hex_full = _bits_to_padded_hex(msg_part, cfg.MESSAGE_SIZE)
            rs_hex_full  = _bits_to_padded_hex(rs_part, cfg.RS_ERROR_BYTES)

            # Live ASCII decode of message bits (ignore RS), non-printable → '.'
            ascii_str = _bits_to_ascii(msg_part)

            codewords.append({
                'index':    cw_idx,
                'msg_bits': msg_part,
                'rs_bits':  rs_part,
                'msg_hex':  msg_hex_full,
                'rs_hex':   rs_hex_full,
                'ascii':    ascii_str,
                'complete': len(cw_bits) == RS_BITS,
            })
            pos += RS_BITS
            cw_idx += 1

        # If stream is empty, still show empty codeword placeholder
        if not codewords:
            codewords.append({
                'index': 0,
                'msg_bits': [],
                'rs_bits':  [],
                'msg_hex':  '.. ' * cfg.MESSAGE_SIZE,
                'rs_hex':   '.. ' * cfg.RS_ERROR_BYTES,
                'ascii':    '.' * cfg.MESSAGE_SIZE,
                'complete': False,
            })

        return codewords

    def _bits_to_padded_hex(bit_list, expected_bytes):
        """Convert bits to hex, padding unfilled bytes with '..' placeholders."""
        result = []
        for i in range(expected_bytes):
            bit_start = i * 8
            if bit_start + 8 <= len(bit_list):
                # Full byte available
                val = 0
                for b in bit_list[bit_start:bit_start + 8]:
                    val = (val << 1) | b
                result.append(f'{val:02X}')
            elif bit_start < len(bit_list):
                # Partial byte (pad with zeros, show with lowercase to indicate partial)
                chunk = bit_list[bit_start:]
                chunk = chunk + [0] * (8 - len(chunk))
                val = 0
                for b in chunk:
                    val = (val << 1) | b
                result.append(f'{val:02x}')
            else:
                # No bits yet for this byte
                result.append('..')
        return ' '.join(result)

    def _bits_to_ascii(bit_list):
        """Convert bits to ASCII string for display. Non-printable → '·'."""
        chars = []
        for i in range(0, len(bit_list) - 7, 8):
            val = 0
            for b in bit_list[i:i + 8]:
                val = (val << 1) | b
            if 32 <= val <= 126:
                chars.append(chr(val))
            else:
                chars.append('·')
        # Pad with '·' for unfilled bytes
        total_bytes = len(bit_list) // 8
        expected = cfg.MESSAGE_SIZE
        while len(chars) < expected:
            chars.append('·')
        return ''.join(chars)

    # Row ordering: GT row 0 has the smallest BMP y (bottom of image).
    # The encoder processes rows 0, 1, 2, ... (bottom to top in BMP).
    # We process in the same order so bits accumulate naturally.
    # Display mapping: visual_row = R-1-gt_row maps GT row to bilinear coords
    # (where visual row 0 = top of display = GT row R-1).

    log(f'\n=== SPRS Human Horizontal Decode ===')
    log(f'  Grid: {grid_cols}×{grid_rows}  scan_cell≈{scan_cell:.1f}px')
    log(f'  RS codeword: {RS_BITS} bits ({MSG_BITS} msg + {RS_PARITY_BITS} RS)')
    log(f'  Processing: GT row 0 (bottom) → GT row {grid_rows-1} (top), matching encoder order')

    # Process rows in GT/encoder order (0, 1, 2, ..., R-1 = bottom to top)
    rows_display_order = list(range(grid_rows))  # 0, 1, 2, ..., R-1
    rows_bits = {}  # gt_row → row_bits list
    all_rows_grown   = {}  # gt_row → set of grown cols  (persists across windows)
    all_rows_anchors = {}  # gt_row → set of anchor cols (persists across windows)
    user_quit = False
    user_repick = False  # set True when REPICK button is clicked
    user_go_vert = False  # set True when →VERT button is clicked
    skip_to_bit = -1  # when >= 0, auto-complete rows until bit_idx reaches this

    def _sprs_state_style_h(is_anchor, is_grown):
        """(edgecolor, facecolor) matching the BLIND transparent-square palette."""
        if is_anchor:
            return '#00BB00', '#00BB0050'   # dark green  — anchor
        if is_grown:
            return '#FF8C00', '#FF8C0059'   # orange      — grown
        return '#90EE90', '#90EE9048'       # light green — normal/no-change

    def _draw_previous_rows_h(ax_target, current_gt_row):
        """
        Overlay transparent squares for every completed row except the current one.
        WHY: lets the user see accumulated grown/normal decisions across the grid
        while working on a new row, matching the context view in BLIND mode.
        """
        for prev_row, grown_set in all_rows_grown.items():
            if prev_row == current_gt_row:
                continue
            anchor_set = all_rows_anchors.get(prev_row, set())
            visual_row = grid_rows - 1 - prev_row
            for col in range(grid_cols):
                is_outer = (prev_row == 0 or prev_row == grid_rows - 1 or
                            col == 0 or col == grid_cols - 1)
                if is_outer:
                    continue
                cx, cy = grid_to_scan(visual_row, col)
                ec, fc = _sprs_state_style_h(col in anchor_set, col in grown_set)
                ax_target.add_patch(Rectangle(
                    (cx - half_sq, cy - half_sq), scan_sq, scan_sq,
                    linewidth=1.0, edgecolor=ec, facecolor=fc,
                    alpha=0.55, zorder=2))

    for display_idx, gt_row in enumerate(rows_display_order):
        if user_quit or user_repick or user_go_vert:
            break
        # Build the list of cells in this row with their roles
        # GT data from gt_row, display positions from visual_row = R-1-gt_row
        visual_row = grid_rows - 1 - gt_row
        usable_list = [grid_GT[gt_row][col]['usable_HORIZONTAL'] for col in range(grid_cols)]
        anchor_indices = find_anchor_indices(usable_list)

        row_first_bit = bit_idx  # bit_idx at start of this row's DATA cells
        cells_info = []
        for col in range(grid_cols):
            gt = grid_GT[gt_row][col]
            cx, cy = grid_to_scan(visual_row, col)
            info = {
                'gt_row': gt_row, 'col': col,
                'cx': cx, 'cy': cy,
                'usable': gt['usable_HORIZONTAL'],
                'anchor': gt.get('ANCHOR', False) or (col in anchor_indices),
                'filtered': not gt['usable_HORIZONTAL'],
            }
            # Determine role for display
            if info['anchor']:
                info['role'] = 'ANCHOR'
            elif info['filtered']:
                info['role'] = 'FILTERED'
            else:
                info['role'] = 'DATA'
                # Assign colour based on RS codeword cycle position:
                #   even codeword (0,2,4..) message bits → red
                #   even codeword RS parity bits → pink
                #   odd codeword (1,3,5..) message bits → blue
                #   odd codeword RS parity bits → light blue
                cw_phase = bit_idx // RS_BITS
                bit_in_cw = bit_idx % RS_BITS
                is_even_cw = (cw_phase % 2 == 0)
                is_rs_parity = (bit_in_cw >= MSG_BITS)
                if is_even_cw:
                    info['cw_color'] = '#FF69B4' if is_rs_parity else 'red'
                else:
                    info['cw_color'] = '#87CEEB' if is_rs_parity else 'blue'
                info['bit_idx'] = bit_idx
                bit_idx += 1
            cells_info.append(info)

        # Count data cells in this row
        n_data = sum(1 for c in cells_info if c['role'] == 'DATA')
        if n_data == 0:
            log_file(f'  GT Row {gt_row} (display {display_idx}): no data cells, skipping')
            continue

        # ── SKIP mode: auto-complete row with no clicks (all NORMAL) ───
        # When skip_to_bit is set, we fast-forward through rows whose last
        # DATA bit_idx is still below the target.  Once the target bit lands
        # in this row (or we've passed it), resume interactive mode.
        row_last_bit = bit_idx - 1  # bit_idx was incremented past last DATA cell
        if skip_to_bit >= 0 and row_last_bit < skip_to_bit:
            # Auto-complete: no clicks → all NORMAL → Manchester bits all 0
            prev_state = Config.NORMAL
            row_bits = []
            for c in cells_info:
                if c['role'] == 'ANCHOR':
                    prev_state = Config.NORMAL
                    continue
                if c['role'] == 'FILTERED':
                    continue
                if c['role'] == 'DATA':
                    row_bits.append(0)  # NORMAL→NORMAL = 0
                    # prev_state stays NORMAL
            rows_bits[gt_row] = row_bits
            completed_rows_bits[gt_row] = row_bits
            log_file(f'  GT Row {gt_row:3d}: SKIPPED (auto-complete, {n_data} data → all 0)')
            continue

        # If we reach here and skip was active, we've arrived at the target row
        if skip_to_bit >= 0:
            cur_cw = skip_to_bit // RS_BITS
            label = 'RED' if cur_cw % 2 == 0 else 'BLU'
            print(f'  ── Arrived at CW{cur_cw} ({label}) start ──')
            skip_to_bit = -1  # resume interactive

        # ── Draw the row ──────────────────────────────────────────────
        # Compute zoom bounds: full row width, centered vertically on the row
        row_ys = [c['cy'] for c in cells_info]
        row_xs = [c['cx'] for c in cells_info]
        y_center = sum(row_ys) / len(row_ys)
        x_min = min(row_xs) - scan_cell * 2
        x_max = max(row_xs) + scan_cell * 2
        y_min = y_center - scan_cell * 3
        y_max = y_center + scan_cell * 3

        # Zoomed view: show ~12 cells at a time, scrollable via toolbar
        cells_visible = 12
        x_span_zoomed = scan_cell * cells_visible
        x_start_zoomed = x_min

        fig, ax = plt.subplots(1, 1, figsize=(20, 6))
        ax.imshow(img_array)
        # Start zoomed in to the first ~12 cells
        ax.set_xlim(max(0, x_start_zoomed), min(w, x_start_zoomed + x_span_zoomed))
        ax.set_ylim(min(h, y_max), max(0, y_min))

        # Enable matplotlib's built-in pan/zoom (the toolbar buttons)
        # User can use the pan tool or scroll to move along the row
        fig.canvas.toolbar_visible = True

        # Light-blue grid lines — help orient within the full mosaic while zoomed in
        _draw_grid_lines_sprs(ax, grid_to_scan, grid_rows, grid_cols)

        # Draw a red filled EXIT box at the left edge (always visible at start)
        exit_box_x = max(0, x_min) + scan_cell * 0.3
        exit_box_y = y_center
        exit_box_size = scan_cell * 1.2
        exit_rect = Rectangle((exit_box_x - exit_box_size/2, exit_box_y - exit_box_size/2),
                               exit_box_size, exit_box_size,
                               linewidth=3, edgecolor='red',
                               facecolor='red', alpha=0.7)
        ax.add_patch(exit_rect)
        ax.text(exit_box_x, exit_box_y, 'EXIT', ha='center', va='center',
                fontsize=8, color='white', fontweight='bold')

        # Draw a SKIP>> button next to EXIT — skips to next codeword boundary
        # Compute what the next codeword label would be
        cur_cw_phase = row_first_bit // RS_BITS
        next_cw_phase = cur_cw_phase + 1
        next_cw_label = 'BLU' if next_cw_phase % 2 == 1 else 'RED'
        skip_box_x = exit_box_x
        skip_box_y = exit_box_y - exit_box_size * 1.4
        skip_color = '#0044FF' if next_cw_label == 'BLU' else '#CC0000'
        skip_rect = Rectangle((skip_box_x - exit_box_size/2, skip_box_y - exit_box_size/2),
                               exit_box_size, exit_box_size,
                               linewidth=3, edgecolor=skip_color,
                               facecolor=skip_color, alpha=0.7)
        ax.add_patch(skip_rect)
        ax.text(skip_box_x, skip_box_y, f'SKIP\n→{next_cw_label}', ha='center', va='center',
                fontsize=6, color='white', fontweight='bold')

        # Draw a green REPICK button below SKIP — restarts corner picking
        repick_box_x = exit_box_x
        repick_box_y = skip_box_y - exit_box_size * 1.4
        repick_rect = Rectangle((repick_box_x - exit_box_size/2, repick_box_y - exit_box_size/2),
                                 exit_box_size, exit_box_size,
                                 linewidth=3, edgecolor='#00AA00',
                                 facecolor='#00AA00', alpha=0.7)
        ax.add_patch(repick_rect)
        ax.text(repick_box_x, repick_box_y, 'RE-\nPICK', ha='center', va='center',
                fontsize=6, color='white', fontweight='bold')

        # Draw a cyan →VERT button below REPICK — skip to vertical decode
        vert_box_x = exit_box_x
        vert_box_y = repick_box_y - exit_box_size * 1.4
        vert_rect = Rectangle((vert_box_x - exit_box_size/2, vert_box_y - exit_box_size/2),
                                exit_box_size, exit_box_size,
                                linewidth=3, edgecolor='#00CED1',
                                facecolor='#00CED1', alpha=0.7)
        ax.add_patch(vert_rect)
        ax.text(vert_box_x, vert_box_y, '→\nVERT', ha='center', va='center',
                fontsize=6, color='white', fontweight='bold')

        # Draw previous rows' squares (context overlay)
        _draw_previous_rows_h(ax, gt_row)

        # Draw cell markers for this row as transparent squares (BLIND style)
        clickable_cells = []   # data cells that can be clicked
        fill_patches    = {}   # col → Rectangle patch (for toggling grown state)

        for c in cells_info:
            cx, cy = c['cx'], c['cy']

            if c['role'] == 'FILTERED':
                ax.plot(cx, cy, 'kx', markersize=4, alpha=0.5)

            elif c['role'] == 'ANCHOR':
                ec, fc = _sprs_state_style_h(True, False)
                ax.add_patch(Rectangle((cx - half_sq, cy - half_sq),
                                       scan_sq, scan_sq,
                                       linewidth=2.0, edgecolor=ec,
                                       facecolor=fc, zorder=3))
                ax.text(cx, cy, 'A', ha='center', va='center',
                        fontsize=7, color='lime', fontweight='bold', zorder=4)

            elif c['role'] == 'DATA':
                # Draw as light-green (normal) square; toggling to grown turns it orange
                ec, fc = _sprs_state_style_h(False, False)
                rect = Rectangle((cx - half_sq, cy - half_sq),
                                  scan_sq, scan_sq,
                                  linewidth=1.5, edgecolor=ec,
                                  facecolor=fc, zorder=3)
                ax.add_patch(rect)
                fill_patches[c['col']] = rect
                clickable_cells.append(c)

        # Green dashed squares: cell after each anchor (first data cell in run)
        for i, c in enumerate(cells_info):
            if c['role'] == 'ANCHOR' and i + 1 < len(cells_info):
                next_c = cells_info[i + 1]
                if next_c['role'] == 'DATA':
                    nx, ny = next_c['cx'], next_c['cy']
                    ax.add_patch(Rectangle((nx - half_sq, ny - half_sq),
                                           scan_sq, scan_sq,
                                           linewidth=1.5, edgecolor='lime',
                                           facecolor='none', linestyle='--',
                                           zorder=4))

        # ── Helper: build live hex + ASCII display text annotations ──
        # Uses matplotlib text objects in figure coordinates (fixed position,
        # not affected by pan/zoom).  Shows one hex line + one ASCII line
        # per codeword, with full-width placeholders for unfilled bytes.
        hex_texts = []  # list of text objects to update/remove

        def update_hex_display():
            """Recompute global bit stream and update colored hex + ASCII."""
            nonlocal hex_texts
            for t in hex_texts:
                t.remove()
            hex_texts = []

            codewords = _assemble_global_bits(gt_row, cells_info, grown_cols)
            total_bits = sum(len(cw['msg_bits']) + len(cw['rs_bits']) for cw in codewords)

            ax.set_title(
                f'GT Row {gt_row}/{grid_rows-1} (from bottom)  |  '
                f'{len(grown_cols)} grown / {n_data} data  |  '
                f'{total_bits} bits total  |  RIGHT-click=done',
                fontsize=10)

            # Show only the current RED and BLUE codewords (the pair being decoded).
            # Determine which pair based on the first DATA bit in this row.
            cur_pair = row_first_bit // RS_BITS // 2  # pair 0 = CW0+CW1, pair 1 = CW2+CW3, ...
            red_idx = cur_pair * 2       # even = RED
            blu_idx = cur_pair * 2 + 1   # odd  = BLUE

            # Label colours match the codeword identity; hex + ASCII are white
            display_cws = [
                {'cw_idx': red_idx, 'label': 'RED', 'label_color': '#FF0000',
                 'rs_label_color': '#FF69B4'},
                {'cw_idx': blu_idx, 'label': 'BLU', 'label_color': '#4488FF',
                 'rs_label_color': '#87CEEB'},
            ]

            y_pos = 0.94
            for dcw in display_cws:
                ci = dcw['cw_idx']
                # Find the matching assembled codeword, or create empty placeholder
                cw = None
                for c in codewords:
                    if c['index'] == ci:
                        cw = c
                        break
                if cw is None:
                    cw = {
                        'index': ci, 'msg_bits': [], 'rs_bits': [],
                        'msg_hex': '.. ' * cfg.MESSAGE_SIZE,
                        'rs_hex':  '.. ' * cfg.RS_ERROR_BYTES,
                        'ascii':   '·' * cfg.MESSAGE_SIZE,
                        'complete': False,
                    }

                n_msg = len(cw['msg_bits'])
                n_rs  = len(cw['rs_bits'])
                status = f'{n_msg+n_rs}/{RS_BITS}'

                # Label in codeword colour
                t_label = fig.text(0.01, y_pos,
                                   f'CW{ci} {dcw["label"]} [{status}]',
                                   fontsize=6.5, fontfamily='monospace',
                                   color=dcw['label_color'],
                                   bbox=dict(boxstyle='round,pad=0.15',
                                             fc='#222222', alpha=0.9),
                                   transform=fig.transFigure)
                hex_texts.append(t_label)

                # Message hex in white
                t_msg = fig.text(0.17, y_pos, cw['msg_hex'],
                                 fontsize=6, fontfamily='monospace',
                                 color='white',
                                 bbox=dict(boxstyle='round,pad=0.1',
                                           fc='#1a1a1a', alpha=0.9),
                                 transform=fig.transFigure)
                hex_texts.append(t_msg)

                # RS parity hex in pink / light blue
                t_rs = fig.text(0.78, y_pos, cw['rs_hex'],
                                fontsize=6, fontfamily='monospace',
                                color=dcw['rs_label_color'],
                                bbox=dict(boxstyle='round,pad=0.1',
                                          fc='#1a1a1a', alpha=0.9),
                                transform=fig.transFigure)
                hex_texts.append(t_rs)

                # ASCII line below hex — white text
                y_pos -= 0.028
                t_ascii = fig.text(0.17, y_pos,
                                   f'ASCII: {cw["ascii"]}',
                                   fontsize=6.5, fontfamily='monospace',
                                   color='#CCCCCC',
                                   bbox=dict(boxstyle='round,pad=0.1',
                                             fc='#111111', alpha=0.9),
                                   transform=fig.transFigure)
                hex_texts.append(t_ascii)

                y_pos -= 0.032  # gap before next codeword

        # Initial title
        ax.set_title(
            f'GT Row {gt_row}/{grid_rows-1} (from bottom)  |  '
            f'{n_data} data  |  0 grown  |  '
            f'Scroll/pan → RIGHT-click=done',
            fontsize=10)
        # Use explicit subplot margins — tight_layout + subplots_adjust can
        # clash on tall/narrow figures causing 'bottom >= top' errors.
        plt.subplots_adjust(left=0.08, right=0.95, bottom=0.03, top=0.82)

        # ── Collect clicks ────────────────────────────────────────────
        grown_cols = set()

        # Show initial hex state from completed rows (before any clicks on this row)
        update_hex_display()

        print(f'  GT row {gt_row} (from bottom): {n_data} data cells — '
              f'scroll/pan to see row, click GROWN, right-click=done')

        try:
            while True:
                pts = plt.ginput(n=1, timeout=0, mouse_add=1, mouse_pop=2,
                                 mouse_stop=3)
                if not pts:
                    break  # right-click or close
                click_x, click_y = pts[0]

                # Check EXIT box
                if (abs(click_x - exit_box_x) < exit_box_size and
                    abs(click_y - exit_box_y) < exit_box_size):
                    print('  EXIT clicked — stopping row processing')
                    user_quit = True
                    break

                # Check SKIP box — jump to next codeword boundary
                if (abs(click_x - skip_box_x) < exit_box_size and
                    abs(click_y - skip_box_y) < exit_box_size):
                    skip_to_bit = next_cw_phase * RS_BITS
                    grown_cols.clear()  # discard partial clicks on this row
                    print(f'  SKIP clicked — jumping to CW{next_cw_phase} '
                          f'({next_cw_label}) at bit {skip_to_bit}')
                    break

                # Check REPICK box — restart corner picking
                if (abs(click_x - repick_box_x) < exit_box_size and
                    abs(click_y - repick_box_y) < exit_box_size):
                    print('  REPICK clicked — restarting corner picking')
                    user_repick = True
                    break

                # Check →VERT box — skip remaining H rows, jump to vertical
                if (abs(click_x - vert_box_x) < exit_box_size and
                    abs(click_y - vert_box_y) < exit_box_size):
                    print('  →VERT clicked — finishing H, jumping to vertical decode')
                    user_go_vert = True
                    break

                # Find nearest data cell
                best_dist = float('inf')
                best_cell = None
                for dc in clickable_cells:
                    d = math.hypot(dc['cx'] - click_x, dc['cy'] - click_y)
                    if d < best_dist:
                        best_dist = d
                        best_cell = dc

                if best_cell and best_dist < scan_cell * 0.7:
                    col_clicked = best_cell['col']
                    bcx, bcy = best_cell['cx'], best_cell['cy']

                    if col_clicked in grown_cols:
                        # Toggle OFF (back to normal/light-green)
                        grown_cols.discard(col_clicked)
                        if col_clicked in fill_patches:
                            ec, fc = _sprs_state_style_h(False, False)
                            fill_patches[col_clicked].set_edgecolor(ec)
                            fill_patches[col_clicked].set_facecolor(fc)
                    else:
                        # Toggle ON (grown/orange)
                        grown_cols.add(col_clicked)
                        if col_clicked in fill_patches:
                            ec, fc = _sprs_state_style_h(False, True)
                            fill_patches[col_clicked].set_edgecolor(ec)
                            fill_patches[col_clicked].set_facecolor(fc)

                    # Update live hex display with global bit stream
                    update_hex_display()
                    fig.canvas.draw_idle()

        except Exception:
            pass

        plt.close(fig)

        # ── Convert clicks to Manchester bits for this row ────────────
        prev_state = Config.NORMAL
        row_bits = []

        for c in cells_info:
            if c['role'] == 'ANCHOR':
                prev_state = Config.NORMAL
                continue
            if c['role'] == 'FILTERED':
                continue
            if c['role'] == 'DATA':
                state = Config.GROWN if c['col'] in grown_cols else Config.NORMAL
                bit = 1 if state != prev_state else 0
                row_bits.append(bit)
                prev_state = state

        rows_bits[gt_row] = row_bits
        completed_rows_bits[gt_row] = row_bits  # for live hex display in next rows
        all_rows_grown[gt_row]   = set(grown_cols)
        all_rows_anchors[gt_row] = {c['col'] for c in cells_info if c['role'] == 'ANCHOR'}
        n_grown = len(grown_cols)
        log_file(f'  GT Row {gt_row:3d} (display {display_idx+1}): {n_data} data, {n_grown} grown → '
                 f'{"".join(str(b) for b in row_bits)}')

    # ── Assemble bits in GT row order (0..R-1) for Manchester decode ───
    all_bits = []
    rows_completed = sorted(rows_bits.keys())
    for gt_r in range(grid_rows):
        if gt_r in rows_bits:
            all_bits.extend(rows_bits[gt_r])

    n_rows_done = len(rows_bits)
    n_rows_total = grid_rows
    log(f'\n  Rows completed: {n_rows_done}/{n_rows_total}')
    log(f'  Total H bits from human decode: {len(all_bits)}')

    # Log hex per codeword
    pos = 0
    cw_idx = 0
    while pos < len(all_bits):
        cw_bits = all_bits[pos:pos + RS_BITS]
        msg_part = cw_bits[:MSG_BITS]
        rs_part  = cw_bits[MSG_BITS:RS_BITS]
        label = 'RED' if cw_idx % 2 == 0 else 'BLU'
        log(f'  CW{cw_idx} {label}: msg={_bits_to_hex(msg_part)}  '
            f'rs={_bits_to_hex(rs_part)}  '
            f'({len(msg_part)}+{len(rs_part)}/{RS_BITS} bits)')
        pos += RS_BITS
        cw_idx += 1
    if user_quit:
        log(f'  User exited early at display row {display_idx+1} (GT row {gt_row})')
        log(f'  GT rows with data: {sorted(rows_bits.keys())}')
    if user_go_vert:
        # Auto-complete all remaining unprocessed rows as all-NORMAL (bit=0)
        # so that the full H bit count is available for V phase offset calculation.
        log(f'  →VERT: auto-completing remaining H rows as all-NORMAL')
        for gt_r in range(grid_rows):
            if gt_r in rows_bits:
                continue
            usable_h = [grid_GT[gt_r][c]['usable_HORIZONTAL'] for c in range(grid_cols)]
            anch = find_anchor_indices(usable_h)
            rb = []
            for c in range(grid_cols):
                gt = grid_GT[gt_r][c]
                is_anchor = gt.get('ANCHOR', False) or (c in anch)
                if is_anchor:
                    continue
                if not gt['usable_HORIZONTAL']:
                    continue
                rb.append(0)  # NORMAL→NORMAL = 0
            rows_bits[gt_r] = rb
        # Re-assemble with the auto-completed rows
        all_bits = []
        for gt_r in range(grid_rows):
            if gt_r in rows_bits:
                all_bits.extend(rows_bits[gt_r])
        n_rows_done = len(rows_bits)
        log(f'  →VERT: {n_rows_done}/{n_rows_total} rows now filled, '
            f'{len(all_bits)} total H bits')
    if user_repick:
        log(f'  User requested REPICK at GT row {gt_row}')
        return 'REPICK'
    return all_bits




def sprs_human_vertical_decode(quant_img, w, h, off, cfg, level_map,
                                grid_GT, grid_rows, grid_cols,
                                grid_to_scan, h_bits_len, log, log_file,
                                img_array_override=None):
    """
    Human-assisted vertical bit decode for SPRS mode.

    Mirrors the horizontal decode but scans columns instead of rows.
    For each column of the grid (left to right), iterate cells in GT row
    order (0, 1, 2, ..., R-1) which is bottom to top in the BMP/display.

    The VERTICAL encoding uses HORIZONTAL growth (wider squares).
    The user LEFT-clicks any data cell where they observe a WIDER square
    (GROWN state = wider than the ANCHOR reference in that column).
    RIGHT-click ends the column and moves to the next.

    This is an independent V-channel decode -- codeword numbering starts
    at CW0 = RED, with no phase offset from H.  The phase alignment is
    handled later by the RS decoder in main().

    h_bits_len is passed through for logging only.

    Returns a list of extracted bits, or 'REPICK' to restart corners.
    """
    try:
        import matplotlib
        matplotlib.use('TkAgg')
        import matplotlib.pyplot as plt
        from matplotlib.patches import Rectangle, Circle
        import numpy as np
    except ImportError:
        log('  WARNING: matplotlib/numpy not available')
        return []

    sq   = cfg.RECT_SIZE
    gap  = cfg.RECT_SPACING
    cell = sq + gap

    if img_array_override is not None:
        img_array = img_array_override
    else:
        img_array = _build_display_image_from_level_map(level_map, w, h, cfg.QUANT_LEVEL)

    # Estimate cell size in scan pixels -- use both directions
    p00 = grid_to_scan(0, 0)
    p10 = grid_to_scan(1, 0)
    p01 = grid_to_scan(0, 1)
    scan_cell_v = math.hypot(p10[0] - p00[0], p10[1] - p00[1])
    scan_cell_h = math.hypot(p01[0] - p00[0], p01[1] - p00[1])
    scan_cell = scan_cell_v  # vertical step between rows in a column
    scan_sq = scan_cell * sq / cell
    half_sq = scan_sq / 2.0

    all_bits = []
    v_bit_idx = 0  # V-stream bit counter, 0-based, clean CW numbering
    RS_BITS = (cfg.MESSAGE_SIZE + cfg.RS_ERROR_BYTES) * 8  # 304
    MSG_BITS = cfg.MESSAGE_SIZE * 8                         # 240
    RS_PARITY_BITS = cfg.RS_ERROR_BYTES * 8                 # 64

    # Accumulate completed-column bits for live hex display.
    completed_cols_bits = {}

    def _bits_to_hex(bit_list):
        """Pack bits (MSB-first) into bytes; return uppercase hex string."""
        result = []
        for i in range(0, len(bit_list), 8):
            chunk = bit_list[i:i+8]
            chunk = chunk + [0] * (8 - len(chunk))
            val = 0
            for b in chunk:
                val = (val << 1) | b
            result.append(val)
        return bytes(result).hex().upper()

    def _assemble_global_v_bits(current_gt_col, current_cells_info, current_grown_rows):
        """
        Build the full V bit stream by combining completed columns (GT order)
        with the current column's live decode.  Clean CW numbering from 0.
        """
        stream = []
        for gt_c in range(grid_cols):
            if gt_c == current_gt_col:
                # Live bits from current column -- replay Manchester in GT row order
                prev_st = Config.NORMAL
                for c in current_cells_info:
                    if c['role'] == 'ANCHOR':
                        prev_st = Config.NORMAL
                        continue
                    if c['role'] == 'FILTERED':
                        continue
                    if c['role'] == 'DATA':
                        st = Config.GROWN if c['gt_row'] in current_grown_rows else Config.NORMAL
                        stream.append(1 if st != prev_st else 0)
                        prev_st = st
            elif gt_c in completed_cols_bits:
                stream.extend(completed_cols_bits[gt_c])
            # Columns after current not yet processed -- skip

        # Split stream into codewords -- clean numbering from CW0
        codewords = []
        cw_idx = 0
        pos = 0
        while pos < len(stream):
            cw_bits = stream[pos:pos + RS_BITS]
            msg_part = cw_bits[:MSG_BITS]
            rs_part  = cw_bits[MSG_BITS:RS_BITS]
            codewords.append({
                'index':    cw_idx,
                'msg_bits': msg_part,
                'rs_bits':  rs_part,
                'msg_hex':  _bits_to_padded_hex(msg_part, cfg.MESSAGE_SIZE),
                'rs_hex':   _bits_to_padded_hex(rs_part, cfg.RS_ERROR_BYTES),
                'ascii':    _bits_to_ascii(msg_part),
                'complete': len(cw_bits) == RS_BITS,
            })
            pos += RS_BITS
            cw_idx += 1

        if not codewords:
            codewords.append({
                'index': 0,
                'msg_bits': [],
                'rs_bits':  [],
                'msg_hex':  '.. ' * cfg.MESSAGE_SIZE,
                'rs_hex':   '.. ' * cfg.RS_ERROR_BYTES,
                'ascii':    '.' * cfg.MESSAGE_SIZE,
                'complete': False,
            })
        return codewords

    def _bits_to_padded_hex(bit_list, expected_bytes):
        """Convert bits to hex, padding unfilled bytes with '..' placeholders."""
        result = []
        for i in range(expected_bytes):
            bit_start = i * 8
            if bit_start + 8 <= len(bit_list):
                val = 0
                for b in bit_list[bit_start:bit_start + 8]:
                    val = (val << 1) | b
                result.append(f'{val:02X}')
            elif bit_start < len(bit_list):
                chunk = bit_list[bit_start:]
                chunk = chunk + [0] * (8 - len(chunk))
                val = 0
                for b in chunk:
                    val = (val << 1) | b
                result.append(f'{val:02x}')
            else:
                result.append('..')
        return ' '.join(result)

    def _bits_to_ascii(bit_list):
        """Convert bits to ASCII string for display. Non-printable -> '.'."""
        chars = []
        for i in range(0, len(bit_list) - 7, 8):
            val = 0
            for b in bit_list[i:i + 8]:
                val = (val << 1) | b
            if 32 <= val <= 126:
                chars.append(chr(val))
            else:
                chars.append('.')
        while len(chars) < cfg.MESSAGE_SIZE:
            chars.append('.')
        return ''.join(chars)

    # Column ordering: encoder processes columns 0, 1, 2, ...
    # Within each column: rows 0, 1, 2, ... (bottom to top in BMP).
    # Display: visual_row = R-1-gt_row  so GT row 0 = bottom of display (high y).

    log(f'\n=== SPRS Human Vertical Decode ===')
    log(f'  Grid: {grid_cols} x {grid_rows}  '
        f'scan_cell_v={scan_cell_v:.1f}px  scan_cell_h={scan_cell_h:.1f}px')
    log(f'  RS codeword: {RS_BITS} bits ({MSG_BITS} msg + {RS_PARITY_BITS} RS)')
    log(f'  H bits from horizontal pass: {h_bits_len}')
    log(f'  V codewords: clean numbering from CW0 (phase offset handled by RS decoder)')
    log(f'  Processing: GT col 0 -> col {grid_cols-1}, within each: GT row 0 (bottom) -> row {grid_rows-1} (top)')

    cols_display_order = list(range(grid_cols))  # 0, 1, 2, ..., C-1
    cols_bits = {}   # gt_col -> col_bits list
    all_cols_grown   = {}  # gt_col → set of grown rows  (persists across windows)
    all_cols_anchors = {}  # gt_col → set of anchor rows (persists across windows)
    user_quit = False
    user_repick = False
    skip_to_bit = -1

    def _sprs_state_style_v(is_anchor, is_grown):
        if is_anchor:
            return '#00BB00', '#00BB0050'
        if is_grown:
            return '#FF8C00', '#FF8C0059'
        return '#90EE90', '#90EE9048'

    def _draw_previous_cols_v(ax_target, current_gt_col):
        for prev_col, grown_set in all_cols_grown.items():
            if prev_col == current_gt_col:
                continue
            anchor_set = all_cols_anchors.get(prev_col, set())
            for gt_row in range(grid_rows):
                is_outer = (gt_row == 0 or gt_row == grid_rows - 1 or
                            prev_col == 0 or prev_col == grid_cols - 1)
                if is_outer:
                    continue
                visual_row = grid_rows - 1 - gt_row
                cx, cy = grid_to_scan(visual_row, prev_col)
                ec, fc = _sprs_state_style_v(gt_row in anchor_set, gt_row in grown_set)
                ax_target.add_patch(Rectangle(
                    (cx - half_sq, cy - half_sq), scan_sq, scan_sq,
                    linewidth=1.0, edgecolor=ec, facecolor=fc,
                    alpha=0.55, zorder=2))

    for display_idx, gt_col in enumerate(cols_display_order):
        if user_quit or user_repick:
            break

        # Build the list of cells in this column with their roles.
        # Iterate in GT row order (0..R-1) for correct bit ordering.
        usable_list = [grid_GT[gt_row][gt_col]['usable_VERTICAL'] for gt_row in range(grid_rows)]
        anchor_indices = find_anchor_indices(usable_list)

        col_first_bit = v_bit_idx
        cells_info = []  # in GT row order: 0, 1, 2, ..., R-1
        for gt_row in range(grid_rows):
            gt = grid_GT[gt_row][gt_col]
            visual_row = grid_rows - 1 - gt_row
            cx, cy = grid_to_scan(visual_row, gt_col)
            info = {
                'gt_col': gt_col, 'gt_row': gt_row,
                'cx': cx, 'cy': cy,
                'usable': gt['usable_VERTICAL'],
                'anchor': gt.get('ANCHOR', False) or (gt_row in anchor_indices),
                'filtered': not gt['usable_VERTICAL'],
            }
            if info['anchor']:
                info['role'] = 'ANCHOR'
            elif info['filtered']:
                info['role'] = 'FILTERED'
            else:
                info['role'] = 'DATA'
                # Clean V codeword colouring -- CW0=RED, CW1=BLUE, ...
                cw_phase = v_bit_idx // RS_BITS
                bit_in_cw = v_bit_idx % RS_BITS
                is_even_cw = (cw_phase % 2 == 0)
                is_rs_parity = (bit_in_cw >= MSG_BITS)
                if is_even_cw:
                    info['cw_color'] = '#FF69B4' if is_rs_parity else 'red'
                else:
                    info['cw_color'] = '#87CEEB' if is_rs_parity else 'blue'
                info['v_bit_idx'] = v_bit_idx
                v_bit_idx += 1
            cells_info.append(info)

        n_data = sum(1 for c in cells_info if c['role'] == 'DATA')
        if n_data == 0:
            log_file(f'  GT Col {gt_col} (display {display_idx}): no data cells, skipping')
            continue

        # -- SKIP mode: auto-complete column with all NORMAL --------
        col_last_bit = v_bit_idx - 1
        if skip_to_bit >= 0 and col_last_bit < skip_to_bit:
            col_bits = []
            for c in cells_info:
                if c['role'] == 'ANCHOR' or c['role'] == 'FILTERED':
                    continue
                if c['role'] == 'DATA':
                    col_bits.append(0)  # NORMAL -> NORMAL = 0
            cols_bits[gt_col] = col_bits
            completed_cols_bits[gt_col] = col_bits
            log_file(f'  GT Col {gt_col:3d}: SKIPPED (auto-complete, {n_data} data -> all 0)')
            continue

        if skip_to_bit >= 0:
            cur_cw = skip_to_bit // RS_BITS
            label = 'RED' if cur_cw % 2 == 0 else 'BLU'
            print(f'  -- Arrived at CW{cur_cw} ({label}) start --')
            skip_to_bit = -1

        # -- Draw the column ----------------------------------------
        # Zoom: show the column vertically with some horizontal context.
        col_ys = [c['cy'] for c in cells_info]
        col_xs = [c['cx'] for c in cells_info]
        x_center = sum(col_xs) / len(col_xs)
        y_lo = min(col_ys) - scan_cell * 2   # top of display (low y)
        y_hi = max(col_ys) + scan_cell * 2   # bottom of display (high y)
        x_lo = x_center - scan_cell_h * 3
        x_hi = x_center + scan_cell_h * 3

        # Show ~12 cells at a time. Start at BOTTOM (GT row 0 = high y)
        # because the encoder scans row 0 -> R-1 (bottom -> top).
        cells_visible = 12
        y_span_zoomed = scan_cell * cells_visible

        fig, ax = plt.subplots(1, 1, figsize=(10, 14))
        ax.imshow(img_array)
        ax.set_xlim(max(0, x_lo), min(w, x_hi))
        # y axis: matplotlib image has y increasing downward.
        # GT row 0 has the HIGHEST cy (bottom of display).
        # Start view at bottom (high y) and show y_span_zoomed upward.
        view_bot = min(h, y_hi)
        view_top = max(0, view_bot - y_span_zoomed)
        ax.set_ylim(view_bot, view_top)

        fig.canvas.toolbar_visible = True

        # Light-blue grid lines — help orient within the full mosaic while zoomed in
        _draw_grid_lines_sprs(ax, grid_to_scan, grid_rows, grid_cols)

        # -- Buttons: EXIT, SKIP, REPICK -- arranged horizontally at top
        # Place at the top of the VISIBLE area (view_top region)
        btn_y = view_top + scan_cell * 0.5
        btn_size = scan_cell * 1.0
        btn_x_start = x_center - btn_size * 2.5

        # EXIT button (red)
        exit_box_x = btn_x_start
        exit_box_y = btn_y
        exit_rect = Rectangle((exit_box_x - btn_size/2, exit_box_y - btn_size/2),
                               btn_size, btn_size,
                               linewidth=3, edgecolor='red',
                               facecolor='red', alpha=0.7)
        ax.add_patch(exit_rect)
        ax.text(exit_box_x, exit_box_y, 'EXIT', ha='center', va='center',
                fontsize=7, color='white', fontweight='bold')

        # SKIP button
        cur_cw_phase = col_first_bit // RS_BITS
        next_cw_phase = cur_cw_phase + 1
        next_cw_label = 'BLU' if next_cw_phase % 2 == 1 else 'RED'
        skip_box_x = btn_x_start + btn_size * 1.5
        skip_box_y = btn_y
        skip_color = '#0044FF' if next_cw_label == 'BLU' else '#CC0000'
        skip_rect = Rectangle((skip_box_x - btn_size/2, skip_box_y - btn_size/2),
                               btn_size, btn_size,
                               linewidth=3, edgecolor=skip_color,
                               facecolor=skip_color, alpha=0.7)
        ax.add_patch(skip_rect)
        ax.text(skip_box_x, skip_box_y, f'SKIP\n->{next_cw_label}', ha='center', va='center',
                fontsize=5, color='white', fontweight='bold')

        # REPICK button (green)
        repick_box_x = btn_x_start + btn_size * 3.0
        repick_box_y = btn_y
        repick_rect = Rectangle((repick_box_x - btn_size/2, repick_box_y - btn_size/2),
                                 btn_size, btn_size,
                                 linewidth=3, edgecolor='#00AA00',
                                 facecolor='#00AA00', alpha=0.7)
        ax.add_patch(repick_rect)
        ax.text(repick_box_x, repick_box_y, 'RE-\nPICK', ha='center', va='center',
                fontsize=5, color='white', fontweight='bold')

        # Draw previous columns' squares (context overlay)
        _draw_previous_cols_v(ax, gt_col)

        # -- Draw cell markers as transparent squares (BLIND style) --------
        clickable_cells = []
        fill_patches = {}     # gt_row -> Rectangle patch (for toggling)

        for c in cells_info:
            cx, cy = c['cx'], c['cy']

            if c['role'] == 'FILTERED':
                ax.plot(cx, cy, 'kx', markersize=4, alpha=0.5)

            elif c['role'] == 'ANCHOR':
                ec, fc = _sprs_state_style_v(True, False)
                ax.add_patch(Rectangle((cx - half_sq, cy - half_sq),
                                       scan_sq, scan_sq,
                                       linewidth=2.0, edgecolor=ec,
                                       facecolor=fc, zorder=3))
                ax.text(cx, cy, 'A', ha='center', va='center',
                        fontsize=7, color='lime', fontweight='bold', zorder=4)

            elif c['role'] == 'DATA':
                ec, fc = _sprs_state_style_v(False, False)
                rect = Rectangle((cx - half_sq, cy - half_sq),
                                  scan_sq, scan_sq,
                                  linewidth=1.5, edgecolor=ec,
                                  facecolor=fc, zorder=3)
                ax.add_patch(rect)
                fill_patches[c['gt_row']] = rect
                clickable_cells.append(c)

        # Green dashed squares after each anchor
        for i, c in enumerate(cells_info):
            if c['role'] == 'ANCHOR' and i + 1 < len(cells_info):
                next_c = cells_info[i + 1]
                if next_c['role'] == 'DATA':
                    nx, ny = next_c['cx'], next_c['cy']
                    ax.add_patch(Rectangle((nx - half_sq, ny - half_sq),
                                           scan_sq, scan_sq,
                                           linewidth=1.5, edgecolor='lime',
                                           facecolor='none', linestyle='--',
                                           zorder=4))

        # -- Live hex + ASCII display -------------------------------
        hex_texts = []

        def update_hex_display():
            nonlocal hex_texts
            for t in hex_texts:
                t.remove()
            hex_texts = []

            codewords = _assemble_global_v_bits(gt_col, cells_info, grown_rows)
            total_bits = sum(len(cw['msg_bits']) + len(cw['rs_bits']) for cw in codewords)

            ax.set_title(
                f'V Col {gt_col}/{grid_cols-1}  |  '
                f'{len(grown_rows)} grown / {n_data} data  |  '
                f'{total_bits} V bits  |  Bottom->Top  |  RIGHT-click=done',
                fontsize=10)

            # Show the current RED + BLUE codeword pair
            cur_pair = col_first_bit // RS_BITS // 2
            red_idx = cur_pair * 2
            blu_idx = cur_pair * 2 + 1

            display_cws = [
                {'cw_idx': red_idx, 'label': 'RED', 'label_color': '#FF0000',
                 'rs_label_color': '#FF69B4'},
                {'cw_idx': blu_idx, 'label': 'BLU', 'label_color': '#4488FF',
                 'rs_label_color': '#87CEEB'},
            ]

            y_pos = 0.94
            for dcw in display_cws:
                ci = dcw['cw_idx']
                cw = None
                for c in codewords:
                    if c['index'] == ci:
                        cw = c
                        break
                if cw is None:
                    cw = {
                        'index': ci, 'msg_bits': [], 'rs_bits': [],
                        'msg_hex': '.. ' * cfg.MESSAGE_SIZE,
                        'rs_hex':  '.. ' * cfg.RS_ERROR_BYTES,
                        'ascii':   '.' * cfg.MESSAGE_SIZE,
                        'complete': False,
                    }

                n_msg = len(cw['msg_bits'])
                n_rs  = len(cw['rs_bits'])
                status = f'{n_msg+n_rs}/{RS_BITS}'

                t_label = fig.text(0.01, y_pos,
                                   f'V-CW{ci} {dcw["label"]} [{status}]',
                                   fontsize=6.5, fontfamily='monospace',
                                   color=dcw['label_color'],
                                   bbox=dict(boxstyle='round,pad=0.15',
                                             fc='#222222', alpha=0.9),
                                   transform=fig.transFigure)
                hex_texts.append(t_label)

                t_msg = fig.text(0.17, y_pos, cw['msg_hex'],
                                 fontsize=6, fontfamily='monospace',
                                 color='white',
                                 bbox=dict(boxstyle='round,pad=0.1',
                                           fc='#1a1a1a', alpha=0.9),
                                 transform=fig.transFigure)
                hex_texts.append(t_msg)

                t_rs = fig.text(0.78, y_pos, cw['rs_hex'],
                                fontsize=6, fontfamily='monospace',
                                color=dcw['rs_label_color'],
                                bbox=dict(boxstyle='round,pad=0.1',
                                          fc='#1a1a1a', alpha=0.9),
                                transform=fig.transFigure)
                hex_texts.append(t_rs)

                y_pos -= 0.028
                t_ascii = fig.text(0.17, y_pos,
                                   f'ASCII: {cw["ascii"]}',
                                   fontsize=6.5, fontfamily='monospace',
                                   color='#CCCCCC',
                                   bbox=dict(boxstyle='round,pad=0.1',
                                             fc='#111111', alpha=0.9),
                                   transform=fig.transFigure)
                hex_texts.append(t_ascii)

                y_pos -= 0.032

        # Initial title
        ax.set_title(
            f'V Col {gt_col}/{grid_cols-1}  |  '
            f'{n_data} data  |  0 grown  |  '
            f'Bottom->Top (scroll up)  |  RIGHT-click=done',
            fontsize=10)
        # Explicit margins -- avoid tight_layout + subplots_adjust clash
        plt.subplots_adjust(left=0.06, right=0.97, bottom=0.03, top=0.82)

        # -- Collect clicks -----------------------------------------
        grown_rows = set()   # set of gt_row indices marked GROWN

        update_hex_display()

        print(f'  V col {gt_col} (from left): {n_data} data cells (bottom->top) -- '
              f'scroll UP to follow encoding order, click WIDER squares, right-click=done')

        try:
            while True:
                pts = plt.ginput(n=1, timeout=0, mouse_add=1, mouse_pop=2,
                                 mouse_stop=3)
                if not pts:
                    break  # right-click or close
                click_x, click_y = pts[0]

                # Check EXIT
                if (abs(click_x - exit_box_x) < btn_size and
                    abs(click_y - exit_box_y) < btn_size):
                    print('  EXIT clicked -- stopping column processing')
                    user_quit = True
                    break

                # Check SKIP
                if (abs(click_x - skip_box_x) < btn_size and
                    abs(click_y - skip_box_y) < btn_size):
                    skip_to_bit = next_cw_phase * RS_BITS
                    grown_rows.clear()
                    print(f'  SKIP clicked -- jumping to V-CW{next_cw_phase} '
                          f'({next_cw_label}) at V-bit {skip_to_bit}')
                    break

                # Check REPICK
                if (abs(click_x - repick_box_x) < btn_size and
                    abs(click_y - repick_box_y) < btn_size):
                    print('  REPICK clicked -- restarting corner picking')
                    user_repick = True
                    break

                # Find nearest data cell
                best_dist = float('inf')
                best_cell = None
                for dc in clickable_cells:
                    d = math.hypot(dc['cx'] - click_x, dc['cy'] - click_y)
                    if d < best_dist:
                        best_dist = d
                        best_cell = dc

                if best_cell and best_dist < scan_cell * 0.7:
                    row_clicked = best_cell['gt_row']
                    bcx, bcy = best_cell['cx'], best_cell['cy']

                    if row_clicked in grown_rows:
                        # Toggle OFF (back to light green)
                        grown_rows.discard(row_clicked)
                        if row_clicked in fill_patches:
                            ec, fc = _sprs_state_style_v(False, False)
                            fill_patches[row_clicked].set_edgecolor(ec)
                            fill_patches[row_clicked].set_facecolor(fc)
                    else:
                        # Toggle ON (orange)
                        grown_rows.add(row_clicked)
                        if row_clicked in fill_patches:
                            ec, fc = _sprs_state_style_v(False, True)
                            fill_patches[row_clicked].set_edgecolor(ec)
                            fill_patches[row_clicked].set_facecolor(fc)

                    update_hex_display()
                    fig.canvas.draw_idle()

        except Exception:
            pass

        plt.close(fig)

        # -- Convert clicks to Manchester bits for this column ------
        # Iterate in GT row order (0..R-1) to match encoder.
        prev_state = Config.NORMAL
        col_bits = []

        for c in cells_info:
            if c['role'] == 'ANCHOR':
                prev_state = Config.NORMAL
                continue
            if c['role'] == 'FILTERED':
                continue
            if c['role'] == 'DATA':
                state = Config.GROWN if c['gt_row'] in grown_rows else Config.NORMAL
                bit = 1 if state != prev_state else 0
                col_bits.append(bit)
                prev_state = state

        cols_bits[gt_col] = col_bits
        completed_cols_bits[gt_col] = col_bits
        all_cols_grown[gt_col]   = set(grown_rows)
        all_cols_anchors[gt_col] = {c['gt_row'] for c in cells_info if c['role'] == 'ANCHOR'}
        n_grown = len(grown_rows)
        log_file(f'  GT Col {gt_col:3d} (display {display_idx+1}): {n_data} data, {n_grown} grown -> '
                 f'{"".join(str(b) for b in col_bits)}')

    # -- Assemble bits in GT column order (0..C-1) ------------------
    all_bits = []
    for gt_c in range(grid_cols):
        if gt_c in cols_bits:
            all_bits.extend(cols_bits[gt_c])

    n_cols_done = len(cols_bits)
    log(f'\n  Columns completed: {n_cols_done}/{grid_cols}')
    log(f'  Total V bits from human decode: {len(all_bits)}')

    # Log hex per codeword (clean V numbering)
    pos = 0
    cw_idx = 0
    while pos < len(all_bits):
        cw_bits = all_bits[pos:pos + RS_BITS]
        msg_part = cw_bits[:MSG_BITS]
        rs_part  = cw_bits[MSG_BITS:RS_BITS]
        label = 'RED' if cw_idx % 2 == 0 else 'BLU'
        log(f'  V-CW{cw_idx} {label}: msg={_bits_to_hex(msg_part)}  '
            f'rs={_bits_to_hex(rs_part)}  '
            f'({len(msg_part)}+{len(rs_part)}/{RS_BITS} bits)')
        pos += RS_BITS
        cw_idx += 1
    if user_quit:
        log(f'  User exited early at display col {display_idx+1} (GT col {gt_col})')
        log(f'  GT cols with data: {sorted(cols_bits.keys())}')
    if user_repick:
        log(f'  User requested REPICK at GT col {gt_col}')
        return 'REPICK'
    return all_bits



# =============================================================================
# BLIND MODE — GT-free human-assisted decode
# =============================================================================

def blind_prompt_params():
    """
    Prompt the user for encoding parameters that would normally come from GTmeta.
    Returns (square, gap, delta, grid_rows, grid_cols).
    """
    print('\n' + '='*70)
    print('  BLIND MODE — No GT metadata available')
    print('  Please enter the encoding parameters used when the image was created.')
    print('='*70)

    def _ask_int(prompt, default):
        while True:
            raw = input(f'  {prompt} [{default}]: ').strip()
            if not raw:
                return default
            try:
                return int(raw)
            except ValueError:
                print(f'    Invalid — enter an integer or press Enter for {default}')

    square    = _ask_int('Square size in pixels (--square)',    40)
    gap       = _ask_int('Gap between squares   (--gap)',       16)
    delta     = _ask_int('Growth amount pixels  (--delta)',      3)
    grid_rows = _ask_int('Number of grid rows   (--rows)',       0)
    grid_cols = _ask_int('Number of grid cols   (--cols)',       0)

    if grid_rows <= 0 or grid_cols <= 0:
        print('  ERROR: grid_rows and grid_cols must be > 0')
        return None

    print(f'\n  Using: square={square} gap={gap} delta={delta} '
          f'grid={grid_cols}×{grid_rows}')
    return square, gap, delta, grid_rows, grid_cols


def blind_build_default_grid(grid_rows, grid_cols, square):
    """
    Build a synthetic grid_GT where every cell is usable and the outer ring
    plus first-of-run interior cells are anchors.  This is the starting point
    before the user refines it via anchor picking.
    """
    grid = []
    for row in range(grid_rows):
        grid_row = []
        for col in range(grid_cols):
            is_outer = (row == 0 or row == grid_rows - 1 or
                        col == 0 or col == grid_cols - 1)
            grid_row.append({
                'row': row, 'col': col,
                'top_x': 0, 'top_y': 0,   # not used in BLIND mode
                'base_w': square, 'base_h': square,
                'color': 0xFFFF if is_outer else 0x0000,
                'HORIZONTAL_state': 0,
                'VERTICAL_state':   0,
                'usable': True,
                'usable_HORIZONTAL': True,
                'usable_VERTICAL':   True,
                'ANCHOR': is_outer,
                'ANCHOR_HORIZONTAL': False,
                'ANCHOR_VERTICAL':   False,
                'GAP_HORIZONTAL': False,
                'GAP_VERTICAL':   False,
            })
        grid.append(grid_row)

    # Mark interior H anchors (first of each row's usable run)
    for row in range(1, grid_rows - 1):
        usable = [grid[row][col]['usable_HORIZONTAL'] for col in range(grid_cols)]
        for col in find_anchor_indices(usable):
            grid[row][col]['ANCHOR'] = True
            grid[row][col]['ANCHOR_HORIZONTAL'] = True

    # Mark interior V anchors (first of each column's usable run)
    for col in range(1, grid_cols - 1):
        usable = [grid[row][col]['usable_VERTICAL'] for row in range(grid_rows)]
        for row in find_anchor_indices(usable):
            grid[row][col]['ANCHOR'] = True
            grid[row][col]['ANCHOR_VERTICAL'] = True

    return grid


def blind_outer_ring_picker(quant_img, w, h, off, cfg, level_map,
                            grid_rows, grid_cols, grid_to_scan,
                            log, log_file, img_array_override=None):
    """
    Step 2 of BLIND mode: outer ring anchor verification.

    Shows outer ring cells pre-marked green.  User clicks to toggle off any
    that are missing or damaged in the print.  First does bottom row left→right,
    top row left→right, then left col bottom→up, right col bottom→up.

    Returns set of (row, col) for confirmed outer-ring anchors.
    """
    try:
        import matplotlib
        matplotlib.use('TkAgg')
        import matplotlib.pyplot as plt
        from matplotlib.patches import Rectangle, Circle
        import numpy as np
    except ImportError:
        log('  WARNING: matplotlib/numpy not available')
        return None

    sq   = cfg.RECT_SIZE
    gap  = cfg.RECT_SPACING
    cell = sq + gap

    if img_array_override is not None:
        img_array = img_array_override
    else:
        img_array = _build_display_image_from_level_map(level_map, w, h, cfg.QUANT_LEVEL)

    p00 = grid_to_scan(0, 0)
    p01 = grid_to_scan(0, 1)
    scan_cell = math.hypot(p01[0] - p00[0], p01[1] - p00[1])
    half_sq = (scan_cell * sq / cell) / 2.0

    # Start with all outer ring cells as anchors
    outer_anchors = set()
    for col in range(grid_cols):
        outer_anchors.add((0, col))
        outer_anchors.add((grid_rows - 1, col))
    for row in range(grid_rows):
        outer_anchors.add((row, 0))
        outer_anchors.add((row, grid_cols - 1))

    # Four passes: bottom row, top row, left col, right col
    passes = [
        ('Bottom row (L→R)', [(0, col) for col in range(grid_cols)]),
        ('Top row (L→R)',    [(grid_rows - 1, col) for col in range(grid_cols)]),
        ('Left col (B→T)',   [(row, 0) for row in range(grid_rows)]),
        ('Right col (B→T)',  [(row, grid_cols - 1) for row in range(grid_rows)]),
    ]

    removed = set()
    user_quit = False

    for pass_name, cells_rc in passes:
        if user_quit:
            break

        # Get scan positions
        cells = []
        for (row, col) in cells_rc:
            visual_row = grid_rows - 1 - row
            cx, cy = grid_to_scan(visual_row, col)
            cells.append({'row': row, 'col': col, 'cx': cx, 'cy': cy})

        all_cx = [c['cx'] for c in cells]
        all_cy = [c['cy'] for c in cells]
        margin = scan_cell * 2.0

        # Figure out if this is a row (horizontal strip) or column (vertical strip)
        span_x = max(all_cx) - min(all_cx)
        span_y = max(all_cy) - min(all_cy)
        is_horizontal = span_x >= span_y

        if is_horizontal:
            fig_w, fig_h = min(20, max(10, len(cells) * 0.8)), 4
        else:
            fig_w, fig_h = 5, min(18, max(8, len(cells) * 0.8))

        fig, ax = plt.subplots(1, 1, figsize=(fig_w, fig_h))
        ax.imshow(img_array, aspect='equal')
        ax.set_xlim(min(all_cx) - margin, max(all_cx) + margin)
        ax.set_ylim(max(all_cy) + margin, min(all_cy) - margin)
        ax.set_title(f'BLIND Outer Ring — {pass_name}  '
                     f'(LEFT=toggle off  RIGHT=done  close=quit)', fontsize=10)

        patches = {}
        for c in cells:
            cx, cy = c['cx'], c['cy']
            key = (c['row'], c['col'])
            is_on = key not in removed
            rect = Rectangle((cx - half_sq, cy - half_sq),
                             half_sq * 2, half_sq * 2,
                             linewidth=2,
                             edgecolor='green' if is_on else 'red',
                             facecolor='#00ff0040' if is_on else '#ff000020',
                             alpha=0.6)
            ax.add_patch(rect)
            ax.text(cx, cy, 'A' if is_on else 'X', ha='center', va='center',
                    fontsize=7, fontweight='bold',
                    color='white' if is_on else 'red')
            patches[key] = (rect, ax.texts[-1])

        fig.tight_layout()

        programmatic_close = [False]   # mutable flag visible to both callbacks

        def on_click(event):
            nonlocal user_quit
            if event.inaxes != ax:
                return
            if event.button == 3:
                # WHY: set flag before plt.close() so on_close knows this is a
                # deliberate "advance to next pass" action, not a cancel.
                programmatic_close[0] = True
                plt.close(fig)
                return
            if event.button != 1:
                return
            ex, ey = event.xdata, event.ydata
            best_d, best_c = float('inf'), None
            for c in cells:
                d = math.hypot(c['cx'] - ex, c['cy'] - ey)
                if d < half_sq * 2.0 and d < best_d:
                    best_d = d
                    best_c = c
            if best_c is None:
                return
            key = (best_c['row'], best_c['col'])
            rect_patch, text_patch = patches[key]
            if key in removed:
                removed.discard(key)
                rect_patch.set_edgecolor('green')
                rect_patch.set_facecolor('#00ff0040')
                text_patch.set_text('A')
                text_patch.set_color('white')
            else:
                removed.add(key)
                rect_patch.set_edgecolor('red')
                rect_patch.set_facecolor('#ff000020')
                text_patch.set_text('X')
                text_patch.set_color('red')
            fig.canvas.draw_idle()

        def on_close(event):
            nonlocal user_quit
            # WHY: plt.close() called from on_click (right-click advance) also
            # fires close_event.  Only treat the close as a cancel when it was
            # NOT triggered programmatically by the right-click handler.
            if not programmatic_close[0]:
                user_quit = True

        fig.canvas.mpl_connect('button_press_event', on_click)
        fig.canvas.mpl_connect('close_event', on_close)
        plt.show(block=True)

        n_removed_pass = sum(1 for key in removed if key in set(cells_rc))
        log_file(f'  {pass_name}: {n_removed_pass} cells removed')

    if user_quit:
        log('  Outer ring picking cancelled')
        return None

    confirmed = outer_anchors - removed
    log(f'  Outer ring confirmed: {len(confirmed)} anchors '
        f'({len(removed)} removed)')
    return confirmed


def blind_combined_role_and_grown_picker(quant_img, w, h, off, cfg, level_map,  # noqa: C901
                                          grid_rows, grid_cols, grid_to_scan,
                                          outer_anchors, log, log_file,
                                          img_array_override=None):
    """
    BLIND mode Steps 3+4: interior role marking AND grown-cell picking in a
    single UI pass per row (H) then per column (V).

    Cell states (left-click cycles in order):
      GROWN      — orange square   — cell grew (taller in H, wider in V);
                   emits a Manchester bit relative to prev_state;
                   sets prev_state = GROWN.
      NO_CHANGE  — light green square — cell did not grow;
                   emits a Manchester bit relative to prev_state;
                   sets prev_state = NORMAL.
      ANCHOR     — dark green square + ↑ ← arrows — reference reset;
                   resets prev_state = NORMAL in BOTH H and V passes;
                   no bit emitted.
      OFF        — grey outline — not yet decided;
                   skipped entirely (no bit, prev_state unchanged).
                   WHY: leaving prev_state unchanged means the decode
                   position never shifts spuriously on undecided cells.

    Only GROWN and NO_CHANGE cells contribute bits.  The live hex/ASCII panel
    therefore only advances as cells are explicitly decided — not on every
    click regardless of state.

    ANCHOR notes:
      The ← arrow marks the H Manchester reference reset.
      The ↑ arrow marks the V Manchester reference reset.
      Anchors set in the H pass carry forward into the V pass automatically.

    Outer ring cells (outer_anchors) are drawn as fixed green squares and are
    not clickable.  Light-blue grid lines show the full grid layout.

    Previously completed rows/columns are drawn as faint transparent overlays
    on each new window so the full grid context is always visible.

    Buttons — H pass (left edge):
      EXIT  (red)  — cancel entire decode
      →VERT (cyan) — finish H now, jump straight to V pass

    Buttons — V pass (top edge):
      EXIT  (red)  — cancel entire decode

    RIGHT-click advances to the next row / column.

    Returns (interior_roles, h_rows_bits, v_all_bits) where:
      interior_roles — {(row, col): 'ANCHOR'} for user-marked anchors
      h_rows_bits    — list of Manchester bits from the H pass
      v_all_bits     — list of Manchester bits from the V pass
    Returns None on cancel.
    """
    try:
        import matplotlib
        matplotlib.use('TkAgg')
        import matplotlib.pyplot as plt
        from matplotlib.patches import Circle, Rectangle
        import numpy as np
    except ImportError:
        log('  WARNING: matplotlib/numpy not available')
        return None

    sq   = cfg.RECT_SIZE
    gap  = cfg.RECT_SPACING
    cell = sq + gap

    if img_array_override is not None:
        img_array = img_array_override
    else:
        img_array = _build_display_image_from_level_map(level_map, w, h, cfg.QUANT_LEVEL)

    p00 = grid_to_scan(0, 0)
    p01 = grid_to_scan(0, 1)
    p10 = grid_to_scan(1, 0)
    scan_cell_h = math.hypot(p01[0] - p00[0], p01[1] - p00[1])
    scan_cell_v = math.hypot(p10[0] - p00[0], p10[1] - p00[1])
    scan_sq_h   = scan_cell_h * sq / cell
    scan_sq_v   = scan_cell_v * sq / cell
    half_sq_h   = scan_sq_h / 2.0
    half_sq_v   = scan_sq_v / 2.0
    circle_r    = min(half_sq_h, half_sq_v) * 0.55

    RS_BITS  = (cfg.MESSAGE_SIZE + cfg.RS_ERROR_BYTES) * 8   # 304
    MSG_BITS = cfg.MESSAGE_SIZE * 8                           # 240

    # STATES: OFF | GROWN | NO_CHANGE | ANCHOR
    #
    # Visual style (transparent squares — same palette as SPRS mode):
    #   GROWN      → orange edge + orange fill       (#FF8C00, ~35% alpha)
    #   NO_CHANGE  → light green edge + fill          (#90EE90, ~28% alpha)
    #   ANCHOR     → dark green edge + fill + ← ↑ arrows (#00BB00, ~31% alpha)
    #   OFF        → grey outline only, no fill       (#556688)
    #
    # Manchester bit rules (applied in _row_to_bits_live / _col_to_bits_live):
    #   GROWN      → st = Config.GROWN;  emit bit = (st != prev_st); prev_st = GROWN
    #   NO_CHANGE  → st = Config.NORMAL; emit bit = (st != prev_st); prev_st = NORMAL
    #   ANCHOR     → prev_st = NORMAL; no bit emitted
    #   OFF        → skipped entirely; prev_st unchanged
    #
    # WHY skip OFF instead of treating it as NORMAL: emitting a spurious 0-bit
    # for every undecided cell would shift the codeword alignment on every click,
    # making the live hex panel jump.  Skipping lets the decode accumulate
    # cleanly as the user works through the row.

    # Pre-guess: col=1 of each interior row as ANCHOR (same as encoder default).
    # WHY: col 0 is the outer ring anchor; col 1 is always the first interior
    # anchor in the all-usable case.  Pre-guessing saves the user a click per row.
    cell_states = {}
    for row in range(1, grid_rows - 1):
        cell_states[(row, 1)] = 'ANCHOR'

    user_quit    = False
    user_go_vert = False

    h_rows_bits     = []
    h_rows_bits_dict = {}   # gt_row → row_bits, built as rows are completed
    v_all_bits      = []

    # ── Shared live-decode helpers ────────────────────────────────────────

    def _bits_to_padded_hex(bit_list, expected_bytes):
        result = []
        for i in range(expected_bytes):
            bit_start = i * 8
            if bit_start + 8 <= len(bit_list):
                val = 0
                for b in bit_list[bit_start:bit_start + 8]:
                    val = (val << 1) | b
                result.append(f'{val:02X}')
            elif bit_start < len(bit_list):
                chunk = bit_list[bit_start:] + [0] * (8 - len(bit_list) + bit_start)
                val = 0
                for b in chunk:
                    val = (val << 1) | b
                result.append(f'{val:02x}')
            else:
                result.append('..')
        return ' '.join(result)

    def _bits_to_ascii(bit_list):
        chars = []
        for i in range(0, len(bit_list) - 7, 8):
            val = 0
            for b in bit_list[i:i + 8]:
                val = (val << 1) | b
            chars.append(chr(val) if 32 <= val <= 126 else '\xb7')
        while len(chars) < cfg.MESSAGE_SIZE:
            chars.append('\xb7')
        return ''.join(chars)

    def _row_to_bits_live(gt_row, anchor_set):
        """
        Compute Manchester bits for gt_row from the current cell state string.

        Only GROWN and NO_CHANGE cells emit bits — in the order they appear
        left-to-right.  ANCHOR resets prev_st to NORMAL (no bit emitted).
        OFF cells are skipped entirely: no bit, prev_st unchanged.

        WHY skip OFF: OFF means the user has not yet decided that cell.
        Including it as NORMAL would emit a spurious 0-bit and shift every
        subsequent bit in the stream, making the live hex display jump on
        every click.  Skipping OFF lets the decode accumulate cleanly as
        the user works through the row.
        """
        prev_st = Config.NORMAL
        bits = []
        for col in range(grid_cols):
            if col in anchor_set:
                prev_st = Config.NORMAL
                continue
            is_outer = (gt_row == 0 or gt_row == grid_rows - 1 or
                        col == 0 or col == grid_cols - 1)
            if is_outer:
                # Outer ring cells that are confirmed anchors already handled above;
                # non-anchor outer cells are structural and never emit data bits.
                continue
            state = cell_states.get((gt_row, col), 'OFF')
            if state == 'OFF':
                continue          # not yet decided — skip, leave prev_st alone
            st = Config.GROWN if state == 'GROWN' else Config.NORMAL
            bits.append(1 if st != prev_st else 0)
            prev_st = st
        return bits

    def _assemble_h_stream_live(current_gt_row, current_anchor_set):
        """Combine completed-row bits + current row's live bits into one stream."""
        stream = []
        for gt_r in range(grid_rows):
            if gt_r == current_gt_row:
                stream.extend(_row_to_bits_live(current_gt_row, current_anchor_set))
            elif gt_r in h_rows_bits_dict:
                stream.extend(h_rows_bits_dict[gt_r])
        return stream

    def _col_to_bits_live(gt_col, anchor_set_rows):
        """
        Compute Manchester bits for gt_col from the current cell state string.

        Mirrors _row_to_bits_live: only GROWN/NO_CHANGE emit bits, ANCHOR
        resets prev_st, OFF is skipped with prev_st unchanged.
        """
        prev_st = Config.NORMAL
        bits = []
        for gt_row in range(grid_rows):
            if gt_row in anchor_set_rows:
                prev_st = Config.NORMAL
                continue
            is_outer = (gt_row == 0 or gt_row == grid_rows - 1 or
                        gt_col == 0 or gt_col == grid_cols - 1)
            if is_outer:
                continue
            state = cell_states.get((gt_row, gt_col), 'OFF')
            if state == 'OFF':
                continue
            st = Config.GROWN if state == 'GROWN' else Config.NORMAL
            bits.append(1 if st != prev_st else 0)
            prev_st = st
        return bits

    def _assemble_v_stream_live(current_gt_col, current_anchor_rows, v_cols_bits_done):
        """Combine completed-col bits + current col's live bits."""
        stream = []
        for gt_c in range(grid_cols):
            if gt_c == current_gt_col:
                stream.extend(_col_to_bits_live(current_gt_col, current_anchor_rows))
            elif gt_c in v_cols_bits_done:
                stream.extend(v_cols_bits_done[gt_c])
        return stream

    def _build_codeword_panels(stream):
        """
        Split stream into RS codewords; return list of panel dicts for display.
        Shows up to 2 codewords (the current pair being decoded).
        """
        codewords = []
        pos = 0
        cw_idx = 0
        while pos < len(stream) or cw_idx == 0:
            cw_bits = stream[pos:pos + RS_BITS] if pos < len(stream) else []
            msg_part = cw_bits[:MSG_BITS]
            rs_part  = cw_bits[MSG_BITS:RS_BITS]
            codewords.append({
                'index':    cw_idx,
                'msg_hex':  _bits_to_padded_hex(msg_part, cfg.MESSAGE_SIZE),
                'rs_hex':   _bits_to_padded_hex(rs_part, cfg.RS_ERROR_BYTES),
                'ascii':    _bits_to_ascii(msg_part),
                'n_bits':   len(cw_bits),
                'complete': len(cw_bits) == RS_BITS,
            })
            pos += RS_BITS
            cw_idx += 1
            if pos >= len(stream):
                break
        return codewords

    def _draw_hex_panel(fig, stream, label_prefix):
        """
        Draw a fixed-position hex/ASCII panel at the top of the figure.
        Returns list of text objects to .remove() on next update.
        """
        codewords = _build_codeword_panels(stream)
        texts = []
        y = 0.97
        for cw in codewords[-2:]:   # show last 2 codewords (most recently filling)
            ci   = cw['index']
            stat = f'{cw["n_bits"]}/{RS_BITS}'
            t1 = fig.text(0.01, y,
                          f'{label_prefix} CW{ci} [{stat}]',
                          fontsize=6, fontfamily='monospace', color='#AADDFF',
                          bbox=dict(boxstyle='round,pad=0.1', fc='#1a1a1a', alpha=0.9),
                          transform=fig.transFigure)
            t2 = fig.text(0.18, y, cw['msg_hex'],
                          fontsize=5.5, fontfamily='monospace', color='white',
                          bbox=dict(boxstyle='round,pad=0.08', fc='#1a1a1a', alpha=0.9),
                          transform=fig.transFigure)
            t3 = fig.text(0.79, y, cw['rs_hex'],
                          fontsize=5.5, fontfamily='monospace', color='#FF88AA',
                          bbox=dict(boxstyle='round,pad=0.08', fc='#1a1a1a', alpha=0.9),
                          transform=fig.transFigure)
            y -= 0.026
            t4 = fig.text(0.18, y, f'ASCII: {cw["ascii"]}',
                          fontsize=6, fontfamily='monospace', color='#CCCCCC',
                          bbox=dict(boxstyle='round,pad=0.08', fc='#111111', alpha=0.9),
                          transform=fig.transFigure)
            y -= 0.030
            texts.extend([t1, t2, t3, t4])
        return texts

    # ── Shared drawing helpers ────────────────────────────────────────────

    def _draw_grid_lines(ax_target):
        """Light-blue grid lines for the full image, drawn at half-cell spacing."""
        lc, la, lw = '#5599FF', 0.35, 0.6
        for row in range(grid_rows + 1):
            r_frac = max(0.0, min(grid_rows - 1.0, row - 0.5))
            xs = [grid_to_scan(grid_rows - 1 - r_frac, c)[0] for c in range(grid_cols)]
            ys = [grid_to_scan(grid_rows - 1 - r_frac, c)[1] for c in range(grid_cols)]
            ax_target.plot(xs, ys, color=lc, alpha=la, linewidth=lw, zorder=1)
        for col in range(grid_cols + 1):
            c_frac = max(0.0, min(grid_cols - 1.0, col - 0.5))
            xs = [grid_to_scan(grid_rows - 1 - r, c_frac)[0] for r in range(grid_rows)]
            ys = [grid_to_scan(grid_rows - 1 - r, c_frac)[1] for r in range(grid_rows)]
            ax_target.plot(xs, ys, color=lc, alpha=la, linewidth=lw, zorder=1)

    def _draw_anchor_arrows(ax_target, cx, cy, r):
        """
        Draw ← and ↑ arrows pointing at (cx,cy).
        WHY: ← signals H reference reset, ↑ signals V reference reset.
        In matplotlib image coords y increases downward, so "up" = decreasing y.
        """
        arr_len = r * 1.1
        kw = dict(arrowstyle='->', color='lime', lw=1.2, mutation_scale=7, zorder=5)
        ax_target.annotate('', xy=(cx - r, cy),
                            xytext=(cx - r - arr_len, cy), arrowprops=kw)
        ax_target.annotate('', xy=(cx, cy - r - arr_len),
                            xytext=(cx, cy - r), arrowprops=kw)

    # ── Cell visual style ────────────────────────────────────────────────────
    # All cells are drawn as filled transparent squares sized to the grid cell
    # footprint so the original image is visible through them.
    #
    # Colour scheme (transparent fills so image shows through):
    #   ANCHOR     → dark green edge + dark green fill  (lime, alpha≈0.30)
    #   NO_CHANGE  → light green edge + light green fill (alpha≈0.28)
    #   GROWN      → orange edge + orange fill           (alpha≈0.35)
    #   OFF        → no fill, faint grey edge only       (alpha≈0.25)
    #
    # WHY squares not circles: squares cover the actual cell footprint, so
    # colour overlays line up with the printed squares in the image.

    def _state_style(state):
        """Return (edgecolor, facecolor) for a given cell state."""
        if state == 'ANCHOR':
            return '#00BB00', '#00BB0050'   # dark green, ~31% alpha fill
        if state == 'NO_CHANGE':
            return '#90EE90', '#90EE9048'   # light green, ~28% alpha fill
        if state == 'GROWN':
            return '#FF8C00', '#FF8C0059'   # orange, ~35% alpha fill
        return '#556688', 'none'            # OFF — no fill

    STATE_CYCLE = ['OFF', 'GROWN', 'NO_CHANGE', 'ANCHOR']

    def _next_state(cur):
        idx = STATE_CYCLE.index(cur) if cur in STATE_CYCLE else 0
        return STATE_CYCLE[(idx + 1) % len(STATE_CYCLE)]

    def _draw_all_decided_cells(ax_target, skip_rows=None, skip_cols=None):
        """
        Draw transparent square overlays for every cell in cell_states that has
        a non-OFF state, across the whole grid.  Cells in skip_rows or skip_cols
        are omitted because they will be drawn as interactive patches instead.

        WHY: shows the accumulated decisions from all previous rows/cols so the
        user can see the full context while working on the current row/col.
        """
        skip_rows = set(skip_rows or [])
        skip_cols = set(skip_cols or [])
        for (row, col), state in cell_states.items():
            if row in skip_rows or col in skip_cols:
                continue
            if state == 'OFF':
                continue
            visual_row = grid_rows - 1 - row
            cx, cy = grid_to_scan(visual_row, col)
            ec, fc = _state_style(state)
            ax_target.add_patch(Rectangle(
                (cx - half_sq_h, cy - half_sq_v), scan_sq_h, scan_sq_v,
                linewidth=1.2, edgecolor=ec, facecolor=fc, zorder=2))

    # ── H pass: interior rows only (bottom → top) ─────────────────────────
    # WHY skip outer ring rows (0 and grid_rows-1): they contain no interior
    # cells, so opening a window for them forces an extra right-click and
    # creates an accidental-close cancel trap with zero useful work.
    h_row_order = list(range(1, grid_rows - 1))

    print(f'\n  Interior marking + H decode — rows bottom→top')
    log(f'\n  BLIND combined: H pass (interior rows, bottom→top)')

    for display_idx, gt_row in enumerate(h_row_order):
        if user_quit or user_go_vert:
            break

        visual_row = grid_rows - 1 - gt_row

        # Build all cells for this row (outer ring displayed but not clickable)
        row_cells = []
        for col in range(grid_cols):
            cx, cy = grid_to_scan(visual_row, col)
            is_outer = (gt_row == 0 or gt_row == grid_rows - 1 or
                        col == 0 or col == grid_cols - 1)
            row_cells.append({
                'row': gt_row, 'col': col, 'cx': cx, 'cy': cy,
                'is_outer': is_outer,
                'is_outer_anchor': (gt_row, col) in outer_anchors,
            })

        interior_cells = [c for c in row_cells if not c['is_outer']]
        if not interior_cells:
            continue

        all_cx   = [c['cx'] for c in row_cells]
        all_cy   = [c['cy'] for c in row_cells]
        y_center = sum(all_cy) / len(all_cy)
        margin_x = scan_cell_h * 2.5
        margin_y = scan_cell_v * 3.0

        fig, ax = plt.subplots(1, 1, figsize=(20, 6))
        ax.imshow(img_array, aspect='equal')
        ax.set_xlim(min(all_cx) - margin_x, min(all_cx) - margin_x + scan_cell_h * 14)
        ax.set_ylim(y_center + margin_y, y_center - margin_y)
        fig.canvas.toolbar_visible = True
        _draw_grid_lines(ax)

        # Left-edge buttons
        btn_x    = min(all_cx) - scan_cell_h * 1.5
        btn_size = scan_cell_h * 1.0

        exit_y = y_center
        ax.add_patch(Rectangle((btn_x - btn_size/2, exit_y - btn_size/2),
                                btn_size, btn_size, linewidth=2,
                                edgecolor='red', facecolor='#CC0000',
                                alpha=0.85, zorder=6))
        ax.text(btn_x, exit_y, 'EXIT', ha='center', va='center',
                fontsize=7, color='white', fontweight='bold', zorder=7)

        vert_y = exit_y - btn_size * 1.5
        ax.add_patch(Rectangle((btn_x - btn_size/2, vert_y - btn_size/2),
                                btn_size, btn_size, linewidth=2,
                                edgecolor='#00CED1', facecolor='#009999',
                                alpha=0.85, zorder=6))
        ax.text(btn_x, vert_y, '→\nVERT', ha='center', va='center',
                fontsize=6, color='white', fontweight='bold', zorder=7)

        # Draw decided cells from ALL other rows as transparent background context
        _draw_all_decided_cells(ax, skip_rows=[gt_row])

        # Cell markers for current row
        patches = {}
        for c in row_cells:
            cx, cy = c['cx'], c['cy']
            key    = (c['row'], c['col'])
            if c['is_outer']:
                ec = 'lime' if c['is_outer_anchor'] else 'red'
                fc = '#00ff0040' if c['is_outer_anchor'] else '#ff000020'
                ax.add_patch(Rectangle((cx - half_sq_h, cy - half_sq_v),
                                        scan_sq_h, scan_sq_v,
                                        linewidth=1.5, edgecolor=ec,
                                        facecolor=fc, zorder=3))
                continue
            state = cell_states.get(key, 'OFF')
            ec, fc = _state_style(state)
            # WHY Rectangle not Circle: squares match the actual printed cell
            # footprint and their transparent fill lets the image show through.
            rect = Rectangle((cx - half_sq_h, cy - half_sq_v),
                              scan_sq_h, scan_sq_v,
                              linewidth=1.8, edgecolor=ec, facecolor=fc, zorder=4)
            ax.add_patch(rect)
            patches[key] = rect
            if state == 'ANCHOR':
                _draw_anchor_arrows(ax, cx, cy, circle_r)

        plt.subplots_adjust(left=0.06, right=0.97, bottom=0.03, top=0.82)

        # Build initial anchor/grown sets for live decode
        def _build_h_sets(current_row):
            # Anchor set: outer ring confirmed anchors + user-clicked ANCHOR cells.
            # WHY no find_anchor_indices here: in BLIND mode the user is choosing
            # anchors manually — auto-injecting anchors from usable runs would
            # override those choices and produce wrong bit boundaries.
            a_set = {col for col in range(grid_cols)
                     if (current_row, col) in outer_anchors}
            a_set.update(col for col in range(1, grid_cols - 1)
                         if cell_states.get((current_row, col), 'OFF') == 'ANCHOR')
            return a_set

        hex_texts = []

        def _refresh_hex(cur_row):
            nonlocal hex_texts
            for t in hex_texts:
                t.remove()
            a_set = _build_h_sets(cur_row)
            stream = _assemble_h_stream_live(cur_row, a_set)
            n_decided = sum(1 for c in interior_cells
                            if cell_states.get((c['row'], c['col']), 'OFF')
                            in ('GROWN', 'NO_CHANGE'))
            n_grown   = sum(1 for c in interior_cells
                            if cell_states.get((c['row'], c['col']), 'OFF') == 'GROWN')
            ax.set_title(
                f'BLIND H Row {display_idx+1}/{len(h_row_order)}  (GT row {gt_row})  |  '
                f'{n_grown} grown / {n_decided} decided  |  {len(stream)} H bits  |  '
                f'RIGHT-click=next row',
                fontsize=9)
            hex_texts = _draw_hex_panel(fig, stream, 'H')
            fig.canvas.draw_idle()

        _refresh_hex(gt_row)

        programmatic_close = [False]

        def on_click(event, _interior=interior_cells, _patches=patches,
                     _ax=ax, _fig=fig,
                     _btn_x=btn_x, _btn_size=btn_size,
                     _exit_y=exit_y, _vert_y=vert_y,
                     _gt_row=gt_row):
            nonlocal user_quit, user_go_vert
            if event.inaxes != _ax:
                return
            if event.button == 3:
                programmatic_close[0] = True
                plt.close(_fig)
                return
            if event.button != 1:
                return
            ex, ey = event.xdata, event.ydata

            if abs(ex - _btn_x) < _btn_size and abs(ey - _exit_y) < _btn_size:
                user_quit = True
                programmatic_close[0] = True
                plt.close(_fig)
                return
            if abs(ex - _btn_x) < _btn_size and abs(ey - _vert_y) < _btn_size:
                user_go_vert = True
                programmatic_close[0] = True
                plt.close(_fig)
                return

            best_d, best_c = float('inf'), None
            for c in _interior:
                d = math.hypot(c['cx'] - ex, c['cy'] - ey)
                if d < min(half_sq_h, half_sq_v) * 1.8 and d < best_d:
                    best_d = d
                    best_c = c
            if best_c is None:
                return

            key  = (best_c['row'], best_c['col'])
            rect = _patches.get(key)
            if rect is None:
                return

            cur   = cell_states.get(key, 'OFF')
            nxt   = _next_state(cur)
            cell_states[key] = nxt
            ec, fc = _state_style(nxt)
            rect.set_edgecolor(ec)
            rect.set_facecolor(fc)
            if nxt == 'ANCHOR':
                _draw_anchor_arrows(_ax, best_c['cx'], best_c['cy'], circle_r)

            _refresh_hex(_gt_row)

        def on_close(event):
            nonlocal user_quit
            if not programmatic_close[0]:
                user_quit = True

        fig.canvas.mpl_connect('button_press_event', on_click)
        fig.canvas.mpl_connect('close_event', on_close)
        plt.show(block=True)

        if user_quit:
            break

        # Compute and store Manchester bits for this row
        a_set = _build_h_sets(gt_row)
        row_bits = _row_to_bits_live(gt_row, a_set)
        h_rows_bits_dict[gt_row] = row_bits

        n_grown = sum(1 for c in range(grid_cols)
                      if cell_states.get((gt_row, c), 'OFF') == 'GROWN')
        log_file(f'  H GT Row {gt_row:3d}: {len(a_set)} anchors, {n_grown} grown → '
                 f'{"".join(str(b) for b in row_bits)}')

    # Assemble H bits in GT row order
    for gt_r in range(grid_rows):
        if gt_r in h_rows_bits_dict:
            h_rows_bits.extend(h_rows_bits_dict[gt_r])

    if user_quit:
        log('  BLIND combined picker cancelled during H pass')
        return None

    log(f'\n  H pass complete: {len(h_rows_bits)} bits from {len(h_rows_bits_dict)} rows')
    if user_go_vert:
        log('  →VERT: jumped to V pass early')

    # ── V pass: interior cols only (left → right) ─────────────────────────
    # WHY skip outer ring cols (0 and grid_cols-1): same reason as H pass —
    # no interior cells to mark, extra right-click required, cancel trap.
    v_col_order  = list(range(1, grid_cols - 1))
    v_cols_bits  = {}
    user_quit_v  = False

    print(f'\n  Interior marking + V decode — cols left→right, cells bottom→top')
    log(f'\n  BLIND combined: V pass (interior cols, left→right)')

    for display_idx, gt_col in enumerate(v_col_order):
        if user_quit_v:
            break

        col_cells = []
        for gt_row in range(grid_rows):
            visual_row = grid_rows - 1 - gt_row
            cx, cy     = grid_to_scan(visual_row, gt_col)
            is_outer   = (gt_row == 0 or gt_row == grid_rows - 1 or
                          gt_col == 0 or gt_col == grid_cols - 1)
            col_cells.append({
                'row': gt_row, 'col': gt_col, 'cx': cx, 'cy': cy,
                'is_outer': is_outer,
                'is_outer_anchor': (gt_row, gt_col) in outer_anchors,
            })

        interior_cells_v = [c for c in col_cells if not c['is_outer']]
        if not interior_cells_v:
            continue

        all_cx   = [c['cx'] for c in col_cells]
        all_cy   = [c['cy'] for c in col_cells]
        x_center = sum(all_cx) / len(all_cx)
        margin_x = scan_cell_h * 3.0
        margin_y = scan_cell_v * 2.5

        fig, ax = plt.subplots(1, 1, figsize=(6, 20))
        ax.imshow(img_array, aspect='equal')
        # WHY max(all_cy): start view at the bottom of the column (largest y =
        # visual bottom in BMP space) so the user works bottom→top, matching
        # SPRS V decode and the H-pass row order.
        y_end = max(all_cy) + margin_y
        ax.set_xlim(x_center - margin_x, x_center + margin_x)
        ax.set_ylim(y_end, y_end - scan_cell_v * 14)
        fig.canvas.toolbar_visible = True
        _draw_grid_lines(ax)

        # Bottom-edge EXIT button — visible when the view opens at the bottom of the column
        btn_y    = max(all_cy) + scan_cell_v * 1.5
        btn_size = scan_cell_h * 1.0
        btn_cx   = x_center

        ax.add_patch(Rectangle((btn_cx - btn_size/2, btn_y - btn_size/2),
                                btn_size, btn_size, linewidth=2,
                                edgecolor='red', facecolor='#CC0000',
                                alpha=0.85, zorder=6))
        ax.text(btn_cx, btn_y, 'EXIT', ha='center', va='center',
                fontsize=7, color='white', fontweight='bold', zorder=7)

        # Draw decided cells from ALL other cols as transparent background context
        _draw_all_decided_cells(ax, skip_cols=[gt_col])

        # Cell markers for current column
        patches_v = {}
        for c in col_cells:
            cx, cy = c['cx'], c['cy']
            key    = (c['row'], c['col'])
            if c['is_outer']:
                ec = 'lime' if c['is_outer_anchor'] else 'red'
                fc = '#00ff0040' if c['is_outer_anchor'] else '#ff000020'
                ax.add_patch(Rectangle((cx - half_sq_h, cy - half_sq_v),
                                        scan_sq_h, scan_sq_v,
                                        linewidth=1.5, edgecolor=ec,
                                        facecolor=fc, zorder=3))
                continue
            state = cell_states.get(key, 'OFF')
            ec, fc = _state_style(state)
            rect = Rectangle((cx - half_sq_h, cy - half_sq_v),
                              scan_sq_h, scan_sq_v,
                              linewidth=1.8, edgecolor=ec, facecolor=fc, zorder=4)
            ax.add_patch(rect)
            patches_v[key] = rect
            if state == 'ANCHOR':
                _draw_anchor_arrows(ax, cx, cy, circle_r)

        plt.subplots_adjust(left=0.08, right=0.95, bottom=0.03, top=0.82)

        def _build_v_sets(current_col):
            # Anchor set: outer ring confirmed anchors + user-clicked ANCHOR cells.
            # WHY no find_anchor_indices here: same reason as _build_h_sets —
            # auto-injecting anchors overrides the user's manual choices.
            a_set = {gt_row for gt_row in range(grid_rows)
                     if (gt_row, current_col) in outer_anchors}
            a_set.update(gt_row for gt_row in range(1, grid_rows - 1)
                         if cell_states.get((gt_row, current_col), 'OFF') == 'ANCHOR')
            return a_set

        hex_texts_v = []

        def _refresh_hex_v(cur_col):
            nonlocal hex_texts_v
            for t in hex_texts_v:
                t.remove()
            a_set = _build_v_sets(cur_col)
            stream = _assemble_v_stream_live(cur_col, a_set, v_cols_bits)
            n_decided = sum(1 for c in interior_cells_v
                            if cell_states.get((c['row'], c['col']), 'OFF')
                            in ('GROWN', 'NO_CHANGE'))
            n_grown   = sum(1 for c in interior_cells_v
                            if cell_states.get((c['row'], c['col']), 'OFF') == 'GROWN')
            ax.set_title(
                f'BLIND V Col {display_idx+1}/{len(v_col_order)}  (GT col {gt_col})  |  '
                f'{n_grown} grown / {n_decided} decided  |  {len(stream)} V bits  |  '
                f'RIGHT-click=next col',
                fontsize=9)
            hex_texts_v = _draw_hex_panel(fig, stream, 'V')
            fig.canvas.draw_idle()

        _refresh_hex_v(gt_col)

        programmatic_close_v = [False]

        def on_click_v(event, _interior=interior_cells_v, _patches=patches_v,
                       _ax=ax, _fig=fig,
                       _btn_cx=btn_cx, _btn_size=btn_size, _btn_y=btn_y,
                       _gt_col=gt_col):
            nonlocal user_quit_v
            if event.inaxes != _ax:
                return
            if event.button == 3:
                programmatic_close_v[0] = True
                plt.close(_fig)
                return
            if event.button != 1:
                return
            ex, ey = event.xdata, event.ydata

            if abs(ex - _btn_cx) < _btn_size and abs(ey - _btn_y) < _btn_size:
                user_quit_v = True
                programmatic_close_v[0] = True
                plt.close(_fig)
                return

            best_d, best_c = float('inf'), None
            for c in _interior:
                d = math.hypot(c['cx'] - ex, c['cy'] - ey)
                if d < min(half_sq_h, half_sq_v) * 1.8 and d < best_d:
                    best_d = d
                    best_c = c
            if best_c is None:
                return

            key  = (best_c['row'], best_c['col'])
            rect = _patches.get(key)
            if rect is None:
                return

            cur = cell_states.get(key, 'OFF')
            nxt = _next_state(cur)
            cell_states[key] = nxt
            ec, fc = _state_style(nxt)
            rect.set_edgecolor(ec)
            rect.set_facecolor(fc)
            if nxt == 'ANCHOR':
                _draw_anchor_arrows(_ax, best_c['cx'], best_c['cy'], circle_r)

            _refresh_hex_v(_gt_col)

        def on_close_v(event):
            nonlocal user_quit_v
            if not programmatic_close_v[0]:
                user_quit_v = True

        fig.canvas.mpl_connect('button_press_event', on_click_v)
        fig.canvas.mpl_connect('close_event', on_close_v)
        plt.show(block=True)

        if user_quit_v:
            break

        # Compute and store Manchester bits for this column
        a_set = _build_v_sets(gt_col)
        col_bits = _col_to_bits_live(gt_col, a_set)
        v_cols_bits[gt_col] = col_bits

        n_grown_v = sum(1 for r in range(grid_rows)
                        if cell_states.get((r, gt_col), 'OFF') == 'GROWN')
        log_file(f'  V GT Col {gt_col:3d}: {len(a_set)} anchors, {n_grown_v} grown → '
                 f'{"".join(str(b) for b in col_bits)}')

    # Assemble V bits in GT col order (all cols, not just interior)
    for gt_c in range(grid_cols):
        if gt_c in v_cols_bits:
            v_all_bits.extend(v_cols_bits[gt_c])

    if user_quit_v:
        log('  BLIND combined picker: V pass cancelled — returning partial V bits')

    log(f'\n  V pass complete: {len(v_all_bits)} bits from {len(v_cols_bits)} cols')

    # Build interior_roles dict from final cell_states (for grid_GT construction)
    interior_roles = {
        (row, col): 'ANCHOR'
        for (row, col), state in cell_states.items()
        if state == 'ANCHOR'
        and row != 0 and row != grid_rows - 1
        and col != 0 and col != grid_cols - 1
    }

    n_a = len(interior_roles)
    n_g = sum(1 for s in cell_states.values() if s == 'GROWN')
    n_nc = sum(1 for s in cell_states.values() if s == 'NO_CHANGE')
    log(f'\n  Combined picker done: {n_a} anchors  {n_g} grown  {n_nc} no-change')
    log(f'  H bits: {len(h_rows_bits)}   V bits: {len(v_all_bits)}')

    return interior_roles, h_rows_bits, v_all_bits

def blind_build_grid_from_roles(outer_anchors, interior_roles,
                                 grid_rows, grid_cols, square):
    """
    Build grid_GT from user's outer ring picks and interior role assignments.

    Outer ring cells in outer_anchors → ANCHOR + usable.
    Interior cells with role='ANCHOR' → ANCHOR + usable in both directions.
    Interior cells with role='FILTER' → not usable in either direction.
    Everything else → usable DATA.

    After initial assignment, run sync logic: demote isolated singles in
    each row/column (runs of length 1 → not usable in that direction).
    """
    grid = []
    for row in range(grid_rows):
        grid_row = []
        for col in range(grid_cols):
            is_outer_anchor = (row, col) in outer_anchors
            is_outer = (row == 0 or row == grid_rows - 1 or
                        col == 0 or col == grid_cols - 1)
            interior_role = interior_roles.get((row, col), 'DATA') if not is_outer else None

            if is_outer_anchor:
                usable = True
                anchor = True
            elif is_outer:
                # Outer ring cell NOT confirmed as anchor → filtered
                usable = False
                anchor = False
            elif interior_role == 'ANCHOR':
                usable = True
                anchor = True
            elif interior_role == 'FILTER':
                usable = False
                anchor = False
            else:
                usable = True
                anchor = False

            grid_row.append({
                'row': row, 'col': col,
                'top_x': 0, 'top_y': 0,
                'base_w': square, 'base_h': square,
                'color': 0xFFFF if anchor else 0x0000,
                'HORIZONTAL_state': 0,
                'VERTICAL_state':   0,
                'usable': usable,
                'usable_HORIZONTAL': usable,
                'usable_VERTICAL':   usable,
                'ANCHOR': anchor,
                'ANCHOR_HORIZONTAL': anchor,
                'ANCHOR_VERTICAL':   anchor,
                'GAP_HORIZONTAL': False,
                'GAP_VERTICAL':   False,
            })
        grid.append(grid_row)

    # Sync: demote isolated singles per direction (runs of 1 usable cell
    # cannot form anchor+data pair)
    for row in range(grid_rows):
        usable_h = [grid[row][col]['usable_HORIZONTAL'] for col in range(grid_cols)]
        col = 0
        while col < grid_cols:
            if usable_h[col]:
                run_start = col
                while col < grid_cols and usable_h[col]:
                    col += 1
                if col - run_start == 1:
                    grid[row][run_start]['usable_HORIZONTAL'] = False
            else:
                col += 1

    for col_i in range(grid_cols):
        usable_v = [grid[row][col_i]['usable_VERTICAL'] for row in range(grid_rows)]
        row = 0
        while row < grid_rows:
            if usable_v[row]:
                run_start = row
                while row < grid_rows and usable_v[row]:
                    row += 1
                if row - run_start == 1:
                    grid[run_start][col_i]['usable_VERTICAL'] = False
            else:
                row += 1

    # Update base usable
    for row in range(grid_rows):
        for col in range(grid_cols):
            c = grid[row][col]
            c['usable'] = c['usable_HORIZONTAL'] or c['usable_VERTICAL']

    return grid


# =============================================================================
# MAIN
# =============================================================================

def main():
    args = parse_args()
    cfg  = Config()
    cfg.MODE            = args.mode
    cfg.BG_TOLERANCE    = args.tolerance
    cfg.QUANT_LEVEL     = args.quant_level
    cfg.FLOOD_TOLERANCE = args.flood_tolerance
    cfg.INTERACTIVE     = args.interactive
    cfg.DEBUG_FILE_PATH = args.debug_file_path

    # BLIND mode doesn't need GT files; all other modes do
    if cfg.MODE != 'BLIND' and (not args.GTmeta or not args.GT):
        print('ERROR: --GT and --GTmeta are required for all modes except BLIND')
        return

    os.makedirs(cfg.DEBUG_FILE_PATH.rstrip('\\/'), exist_ok=True)

    log_path = debug_path(cfg, 'debug_decode_log.txt')
    gt_log_path = debug_path(cfg, 'decode_01_gt_log.txt')
    open(log_path,    'w').close()
    open(gt_log_path, 'w').close()

    def log(msg):
        print(msg)
        with open(log_path, 'a', encoding='utf-8') as f:
            f.write(str(msg) + '\n')

    def log_file(msg):
        """Write to log file only — no console output."""
        with open(log_path, 'a', encoding='utf-8') as f:
            f.write(str(msg) + '\n')

    def log_gt(msg):
        with open(gt_log_path, 'a', encoding='utf-8') as f:
            f.write(str(msg) + '\n')

    log(f'=== MEASLES Decoder  mode={args.mode}  image={args.image} ===')
    log(f'  quant_level={cfg.QUANT_LEVEL}')

    # ── Step 1: Load GTmeta + reconstruct GT grid ──────────────────────────
    # BLIND mode skips GT — user provides params interactively.
    if cfg.MODE == 'BLIND':
        print('\n[Step 1] BLIND mode — no GT metadata')
        log('\n' + '='*70)
        log('[Step 1] BLIND mode — prompting user for encoding parameters')
        log('='*70)

        params = blind_prompt_params()
        if params is None:
            log('  FATAL: invalid parameters')
            return
        b_square, b_gap, b_delta, grid_rows, grid_cols = params
        cfg.RECT_SIZE    = b_square
        cfg.RECT_SPACING = b_gap
        cfg.DELTA        = b_delta
        cfg.BORDER_WIDTH = 50  # not used in BLIND (corner picker handles position)
        cfg.INTERACTIVE  = True

        log(f'  Config: square={cfg.RECT_SIZE} gap={cfg.RECT_SPACING} delta={cfg.DELTA}')
        log(f'  Grid: {grid_cols}×{grid_rows}')

        # Build a default all-usable grid as starting point
        grid_GT = blind_build_default_grid(grid_rows, grid_cols, cfg.RECT_SIZE)
        log(f'  Default grid built: all cells usable, outer ring anchored')

    else:
        print('\n[Step 1] Loading GTmeta and reconstructing GT grid...')
        log('\n' + '='*70)
        log('[Step 1] Loading GTmeta and reconstructing GT grid')
        log('='*70)
        with open(args.GTmeta) as f:
            meta = json.load(f)

        cfg_meta = meta['config']
        cfg.RECT_SIZE    = cfg_meta['square']
        cfg.RECT_SPACING = cfg_meta['gap']
        cfg.BORDER_WIDTH = cfg_meta['border']
        cfg.DELTA        = cfg_meta['delta']
        log(f'  GTmeta path : {args.GTmeta}')
        log(f'  Config      : square={cfg.RECT_SIZE} gap={cfg.RECT_SPACING} '
            f'border={cfg.BORDER_WIDTH} delta={cfg.DELTA}')
        log(f'  Grid size   : {meta["grid_cols"]} cols × {meta["grid_rows"]} rows '
            f'= {meta["grid_cols"]*meta["grid_rows"]} cells')
        log(f'  n_usable    : {meta["n_usable"]}   n_filtered: {meta["n_filtered"]}')

        # Log GT metadata to its own file
        log_gt('=== GTmeta config ===')
        log_gt(f'  square={cfg.RECT_SIZE} gap={cfg.RECT_SPACING} '
               f'border={cfg.BORDER_WIDTH} delta={cfg.DELTA}')
        log_gt(f'  grid_cols={meta["grid_cols"]}  grid_rows={meta["grid_rows"]}')
        log_gt(f'  n_usable={meta["n_usable"]}  n_filtered={meta["n_filtered"]}')

        grid_GT, grid_rows, grid_cols = load_gt_grid(meta, cfg, log_gt)
        log_gt('\n=== Full GT grid ===')
        for row in range(grid_rows):
            for col in range(grid_cols):
                c = grid_GT[row][col]
                log_gt(f'  [{row:3d},{col:3d}] '
                       f'top=({c["top_x"]},{c["top_y"]}) '
                       f'color={c["color"]:#06x} '
                       f'uH={int(c["usable_HORIZONTAL"])} '
                       f'uV={int(c["usable_VERTICAL"])} '
                       f'AH={int(c["ANCHOR_HORIZONTAL"])} '
                       f'AV={int(c["ANCHOR_VERTICAL"])} '
                       f'Hs={c["HORIZONTAL_state"]} '
                       f'Vs={c["VERTICAL_state"]}')

        log(f'  GT grid loaded: {grid_cols}×{grid_rows}  '
            f'(see decode_01_gt_log.txt for full structure)')
        n_ah = sum(1 for r in grid_GT for c in r if c['ANCHOR_HORIZONTAL'])
        n_av = sum(1 for r in grid_GT for c in r if c['ANCHOR_VERTICAL'])
        n_a  = sum(1 for r in grid_GT for c in r if c['ANCHOR'])
        log(f'  ANCHOR={n_a}  ANCHOR_H={n_ah}  ANCHOR_V={n_av}')

    # ── Step 2: Read encoded image ─────────────────────────────────────────
    print('\n[Step 2] Reading encoded image...')
    log('\n' + '='*70)
    log('[Step 2] Reading encoded image')
    log('='*70)
    img, w, h, off = read_bmp_16bit(args.image)
    h = abs(h)
    log(f'  Path         : {args.image}')
    log(f'  Dimensions   : {w}×{h}  pixel_offset={off}')
    log(f'  File size    : {len(img)} bytes')

    # ── Step 3: Greyscale debug image ──────────────────────────────────────
    print('\n[Step 3] Writing greyscale debug image...')
    log('\n' + '='*70)
    log('[Step 3] Greyscale debug image')
    log('='*70)
    write_grayscale_debug(img, w, h, off,
                          debug_path(cfg, 'decode_02_grayscale.bmp'))
    log('  → decode_02_grayscale.bmp  (perceptual lum: 0.299R + 0.587G + 0.114B)')

    # ── Step 4: Colour quantisation debug images ───────────────────────────
    print('\n[Step 4] Writing colour-quantised debug images...')
    log('\n' + '='*70)
    log('[Step 4] Colour quantisation debug images')
    log('='*70)
    log(f'  Generating quantised image at quant_level={cfg.QUANT_LEVEL} only')
    log(f'  (pass --quant_level N to compare different levels)')
    quant_images, level_map = write_quant_debug_images(img, w, h, off, cfg, log)
    # Select the image used for detection
    quant_img = quant_images[cfg.QUANT_LEVEL]
    log(f'  Selected for detection: quant_level={cfg.QUANT_LEVEL}  '
        f'(step = {255.0/(cfg.QUANT_LEVEL-1):.1f} grey units)')
    log(f'  Post-quantise threshold: lum ≤ midpoint(step0, step1) → pure black')
    log(f'  This eliminates anti-aliased grey bridge pixels in gaps')
    log(f'  Detection image = thresholded (decode_03_quant_{cfg.QUANT_LEVEL:02d}_thresh.bmp)')

    # ── SPRS Human-Assisted Decode Branch ─────────────────────────────────
    # SPRS mode always uses the human-assisted pipeline (4-corner picker +
    # row-by-row click decode).  The --interactive flag is not required.
    if cfg.MODE == 'SPRS':
        if not cfg.INTERACTIVE:
            log('  SPRS mode: enabling interactive mode automatically')
            cfg.INTERACTIVE = True
        _repick = True  # enter the loop
        h_bits = []
        v_bits = []
        while _repick:
            _repick = False
            print('\n' + '='*70)
            print('  STEP 1: CORNER PICKING')
            print('='*70)
            print('  You will pick 5 cell centres at each of the 4 image corners.')
            print('  For each corner, a window opens zoomed to that region.')
            print('')
            print('  Click order (5 clicks per corner):')
            print('    Corner 1 - TOP-LEFT (RED):     corner, right, right, down, down')
            print('    Corner 2 - TOP-RIGHT (GREEN):  corner, left, left, down, down')
            print('    Corner 3 - BOTTOM-RIGHT (BLUE): corner, left, left, up, up')
            print('    Corner 4 - BOTTOM-LEFT (YELLOW): corner, right, right, up, up')
            print('')
            print('  Each click has a colored guide circle (red/orange/yellow/green/blue).')
            print('  Click the CENTRE of each coloured square in order.')
            print('  Close the window to cancel.')
            print('='*70)

            print('\n[SPRS Human Decode] Launching 4-corner picker...')
            log('\n' + '='*70)
            log('[SPRS Human Decode] 4-corner picker + human bit extraction')
            log('='*70)

            corner_result = sprs_four_corner_picker(
                quant_img, w, h, off, cfg, level_map,
                grid_GT, grid_rows, grid_cols, log)

            if corner_result is None:
                log('  FATAL: corner picking cancelled — cannot decode')
                print('  FATAL: corner picking cancelled')
                return

            grid_to_scan = corner_result['grid_to_scan']
            log(f'  4-corner bilinear fit established with {len(corner_result["picks"])} points')

            # ── STEP 1b: BORDER MIDPOINT PICK + RECTIFICATION ────────────
            _base_img = _build_display_image_from_level_map(
                level_map, w, h, cfg.QUANT_LEVEL)
            _base_img, grid_to_scan = run_midpoint_pick_and_rectify(
                _base_img, grid_to_scan, grid_rows, grid_cols, w, h, cfg, log)

            print('\n' + '='*70)
            print('  STEP 2: ROW-BY-ROW HORIZONTAL DECODE')
            print('='*70)
            print('  Each row opens as a zoomed strip. Cells are transparent squares:')
            print('    Dark green  = ANCHOR (reference square — do NOT click)')
            print('    Light green = normal (not grown)')
            print('    Orange      = GROWN (taller than anchor)')
            print('')
            print('  LEFT-CLICK any square that is TALLER than the ANCHOR.')
            print('  (Growth is in HEIGHT — look for a vertical size difference.)')
            print('  Click again to toggle it back to normal.')
            print('')
            print('  Previously completed rows stay visible as faint overlays')
            print('  across the whole image so you can see the full context.')
            print('')
            print('  Controls:')
            print('    LEFT-CLICK  = toggle GROWN (orange) / normal (light green)')
            print('    RIGHT-CLICK = finish this row, move to next')
            print('    SCROLL      = pan left/right along the row')
            print('    Toolbar     = use matplotlib pan/zoom tools')
            print('')
            print('  Buttons (left edge of image):')
            print('    EXIT (red)      = stop decoding entirely')
            print('    SKIP (blue/red) = skip to next codeword boundary (RED→BLU or BLU→RED)')
            print('    RE-PICK (green) = restart from corner picking')
            print('    →VERT (cyan)    = skip remaining H rows, jump to vertical decode')
            print('')
            print('  Rows process BOTTOM to TOP (GT row 0 = bottom of image).')
            print('  Hex + ASCII decode panel updates live after every click.')
            print('='*70)

            print('\n[SPRS Human Decode] Launching horizontal row-by-row decode...')
            log('\n[SPRS Human Decode] Horizontal row-by-row decode')
            h_bits = sprs_human_horizontal_decode(
                quant_img, w, h, off, cfg, level_map,
                grid_GT, grid_rows, grid_cols,
                grid_to_scan, log, log_file,
                img_array_override=_base_img)

            if h_bits == 'REPICK':
                print('\n[SPRS Human Decode] Re-picking corners...')
                log('\n  REPICK requested — restarting corner picking')
                _repick = True
                continue

            log(f'\n  H bits extracted: {len(h_bits)}')

            # ── STEP 3: COLUMN-BY-COLUMN VERTICAL DECODE ─────────────────
            print('\n' + '='*70)
            print('  STEP 3: COLUMN-BY-COLUMN VERTICAL DECODE')
            print('='*70)
            print('  Each column opens as a zoomed strip. Cells are transparent squares:')
            print('    Dark green  = ANCHOR (reference square — do NOT click)')
            print('    Light green = normal (not grown)')
            print('    Orange      = GROWN (wider than anchor)')
            print('')
            print('  LEFT-CLICK any square that is WIDER than the ANCHOR.')
            print('  (Growth is in WIDTH — look for a horizontal size difference.)')
            print('  Click again to toggle it back to normal.')
            print('')
            print('  Previously completed columns stay visible as faint overlays')
            print('  across the whole image so you can see the full context.')
            print('')
            print('  Controls:')
            print('    LEFT-CLICK  = toggle GROWN (orange) / normal (light green)')
            print('    RIGHT-CLICK = finish this column, move to next')
            print('    SCROLL      = pan up/down along the column')
            print('    Toolbar     = use matplotlib pan/zoom tools')
            print('')
            print('  Buttons (top edge of image):')
            print('    EXIT (red)      = stop decoding entirely')
            print('    SKIP (blue/red) = skip to next codeword boundary (RED→BLU or BLU→RED)')
            print('    RE-PICK (green) = restart from corner picking')
            print('')
            print('  Columns process LEFT to RIGHT (GT col 0 = left).')
            print('  Within each column: BOTTOM to TOP (GT row 0 = bottom of image).')
            print('  The view starts zoomed to the bottom — scroll UP to see more.')
            print('  Hex + ASCII decode panel updates live after every click.')
            print('='*70)

            print('\n[SPRS Human Decode] Launching vertical column-by-column decode...')
            log('\n[SPRS Human Decode] Vertical column-by-column decode')
            v_bits = sprs_human_vertical_decode(
                quant_img, w, h, off, cfg, level_map,
                grid_GT, grid_rows, grid_cols,
                grid_to_scan, len(h_bits), log, log_file,
                img_array_override=_base_img)

            if v_bits == 'REPICK':
                print('\n[SPRS Human Decode] Re-picking corners (from V decode)...')
                log('\n  REPICK requested during V decode — restarting corner picking')
                _repick = True
                continue

        if _repick:
            # Should not happen — loop exited without completing
            pass

        log(f'\n  H bits extracted: {len(h_bits)}')
        log(f'  V bits extracted: {len(v_bits)}')

        # RS decode from the human-extracted bits (H, V, and combined)
        print('\n[SPRS Human Decode] RS decode from human bits...')
        log('\n' + '='*70)
        log('[SPRS Human Decode] RS decode')
        log('='*70)

        h_msg = bits_to_message(h_bits, cfg, log, log_file)

        log('\n--- RS decode from V bits ---')
        log(f'  V stream: independent channel, RS windows start at offset 0')
        v_msg = bits_to_message(v_bits, cfg, log, log_file, start_offset=0)

        message = h_msg if len(h_msg) >= len(v_msg) else v_msg
        if not message:
            log('\n--- RS decode from H+V combined ---')
            message = bits_to_message(h_bits + v_bits, cfg, log, log_file)

        log(f'\n  *** SPRS HUMAN DECODE RESULT ***')
        log(f'  H decoded ({len(h_msg)} bytes): {repr(h_msg[:60])}')
        log(f'  V decoded ({len(v_msg)} bytes): {repr(v_msg[:60])}')
        log(f'  Final     ({len(message)} bytes): {repr(message[:60])}')
        log(f'  Winner: {"H" if len(h_msg) >= len(v_msg) else "V"} channel')

        print(f'\n  H: {repr(h_msg[:60])}')
        print(f'  V: {repr(v_msg[:60])}')
        print(f'  → {repr(message[:60])}')

        # Write outputs
        print('\n[Output] Writing decoded message...')
        with open(args.message, 'wb') as f:
            f.write(message)
        log(f'  Message → {args.message}  ({len(message)} bytes)')

        with open(debug_path(cfg, 'decode_meta.json'), 'w') as f:
            json.dump({
                'mode': 'SPRS_HUMAN',
                'h_bits': len(h_bits),
                'v_bits': len(v_bits),
                'h_accuracy_pct': 0,
                'v_accuracy_pct': 0,
                'message': message.decode('utf-8', errors='replace'),
            }, f, indent=2)

        print('\n=== SPRS Human Decode complete ===')
        print(f'  H message: {repr(h_msg[:60])}')
        print(f'  V message: {repr(v_msg[:60])}')
        print(f'  Final:     {repr(message[:60])}')
        return

    # ── BLIND Human-Assisted Decode Branch ────────────────────────────────
    # Like SPRS but without GT info.  User provides encoding params, then
    # picks outer ring anchors, marks interior roles, and does SPRS-style decode.
    if cfg.MODE == 'BLIND':
        _repick = True
        h_bits = []
        v_bits = []
        while _repick:
            _repick = False

            # ── BLIND STEP 1: CORNER PICKING ──────────────────────────
            print('\n' + '='*70)
            print('  BLIND STEP 1: CORNER PICKING')
            print('='*70)
            print('  You will pick 5 cell centres at each of the 4 image corners.')
            print('  For each corner, a window opens zoomed to that region.')
            print('')
            print('  Click order (5 clicks per corner):')
            print('    Corner 1 - TOP-LEFT (RED):     corner, right, right, down, down')
            print('    Corner 2 - TOP-RIGHT (GREEN):  corner, left, left, down, down')
            print('    Corner 3 - BOTTOM-RIGHT (BLUE): corner, left, left, up, up')
            print('    Corner 4 - BOTTOM-LEFT (YELLOW): corner, right, right, up, up')
            print('')
            print('  Click the CENTRE of each coloured square in order.')
            print('  Close the window to cancel.')
            print('='*70)

            print('\n[BLIND Decode] Launching 4-corner picker...')
            log('\n' + '='*70)
            log('[BLIND Decode] 4-corner picker')
            log('='*70)

            corner_result = sprs_four_corner_picker(
                quant_img, w, h, off, cfg, level_map,
                grid_GT, grid_rows, grid_cols, log)

            if corner_result is None:
                log('  FATAL: corner picking cancelled — cannot decode')
                print('  FATAL: corner picking cancelled')
                return

            grid_to_scan = corner_result['grid_to_scan']
            log(f'  4-corner bilinear fit established with {len(corner_result["picks"])} points')

            # ── BLIND STEP 1b: BORDER MIDPOINT PICK + RECTIFICATION ──────
            _base_img = _build_display_image_from_level_map(
                level_map, w, h, cfg.QUANT_LEVEL)
            _base_img, grid_to_scan = run_midpoint_pick_and_rectify(
                _base_img, grid_to_scan, grid_rows, grid_cols, w, h, cfg, log)

            # ── BLIND STEP 2: OUTER RING VERIFICATION ─────────────────
            print('\n' + '='*70)
            print('  BLIND STEP 2: OUTER RING ANCHOR VERIFICATION')
            print('='*70)
            print('  All outer ring cells are pre-marked GREEN (anchor).')
            print('  Click to toggle OFF any that are missing or damaged.')
            print('')
            print('  Four passes: bottom row, top row, left col, right col.')
            print('')
            print('  Controls:')
            print('    LEFT-CLICK  = toggle cell off (red X) or back on (green A)')
            print('    RIGHT-CLICK = done with this pass, move to next')
            print('    Close window = cancel')
            print('='*70)

            print('\n[BLIND Decode] Outer ring verification...')
            log('\n[BLIND Decode] Outer ring anchor verification')

            outer_anchors = blind_outer_ring_picker(
                quant_img, w, h, off, cfg, level_map,
                grid_rows, grid_cols, grid_to_scan,
                log, log_file,
                img_array_override=_base_img)

            if outer_anchors is None:
                log('  FATAL: outer ring picking cancelled')
                print('  FATAL: outer ring picking cancelled')
                return

            # ── BLIND STEP 3+4+5: COMBINED ROLE MARKING + DECODE ──────
            print('\n' + '='*70)
            print('  BLIND STEP 3: COMBINED ROLE MARKING + GROWN CELL PICKING')
            print('='*70)
            print('  Each interior cell is shown as a transparent SQUARE.')
            print('  LEFT-CLICK cycles through FOUR states:')
            print('')
            print('    1st click → GROWN      (orange fill)      — cell grew taller (H) / wider (V)')
            print('    2nd click → NO CHANGE  (light green fill) — cell did NOT grow')
            print('    3rd click → ANCHOR     (dark green fill + ← ↑ arrows)')
            print('    4th click → OFF        (grey outline)     — skip; no bit emitted')
            print('')
            print('  ANCHOR meaning:')
            print('    ← arrow  — this cell resets the H (row) Manchester reference')
            print('    ↑ arrow  — this cell resets the V (column) Manchester reference')
            print('    An ANCHOR resets in BOTH directions simultaneously.')
            print('    Anchors set in the H pass carry into the V pass automatically.')
            print('')
            print('  Bit rules:')
            print('    GROWN / NO CHANGE — emit one Manchester bit relative to prev cell')
            print('    ANCHOR            — reset reference to NORMAL; no bit emitted')
            print('    OFF               — skip entirely; prev state unchanged')
            print('    WHY: OFF does not emit a bit so the hex panel only advances')
            print('         as you explicitly decide each cell.')
            print('')
            print('  The hex + ASCII decode panel at the top updates after every click.')
            print('  It shows the RS codeword stream built from decided cells only.')
            print('')
            print('  Outer ring cells (green squares) are fixed — not clickable.')
            print('  Light-blue grid lines show the full grid layout.')
            print('  Previously completed rows stay visible as faint overlays.')
            print('')
            print('  H pass: rows bottom→top (outer ring rows skipped).')
            print('  V pass: cols left→right, view starts at BOTTOM of each column.')
            print('          Scroll UP to work through cells bottom→top.')
            print('')
            print('  Controls:')
            print('    LEFT-CLICK         = cycle state (GROWN → NO CHANGE → ANCHOR → OFF)')
            print('    RIGHT-CLICK        = done with this row/col, advance to next')
            print('    EXIT (red)         = cancel decode entirely')
            print('    →VERT (cyan, H only) = finish H now, jump straight to V pass')
            print('='*70)

            print('\n[BLIND Decode] Launching combined role marking + decode...')
            log('\n[BLIND Decode] Combined interior role marking + grown cell picking')

            combined_result = blind_combined_role_and_grown_picker(
                quant_img, w, h, off, cfg, level_map,
                grid_rows, grid_cols, grid_to_scan,
                outer_anchors, log, log_file,
                img_array_override=_base_img)

            if combined_result is None:
                log('  FATAL: interior role marking cancelled')
                print('  FATAL: interior role marking cancelled')
                return

            interior_roles, h_bits, v_bits = combined_result

        if _repick:
            pass

        log(f'\n  H bits extracted: {len(h_bits)}')
        log(f'  V bits extracted: {len(v_bits)}')

        # RS decode
        print('\n[BLIND Decode] RS decode from human bits...')
        log('\n' + '='*70)
        log('[BLIND Decode] RS decode')
        log('='*70)

        h_msg = bits_to_message(h_bits, cfg, log, log_file)

        log('\n--- RS decode from V bits ---')
        log(f'  V stream: independent channel, RS windows start at offset 0')
        v_msg = bits_to_message(v_bits, cfg, log, log_file, start_offset=0)

        message = h_msg if len(h_msg) >= len(v_msg) else v_msg
        if not message:
            log('\n--- RS decode from H+V combined ---')
            message = bits_to_message(h_bits + v_bits, cfg, log, log_file)

        log(f'\n  *** BLIND DECODE RESULT ***')
        log(f'  H decoded ({len(h_msg)} bytes): {repr(h_msg[:60])}')
        log(f'  V decoded ({len(v_msg)} bytes): {repr(v_msg[:60])}')
        log(f'  Final     ({len(message)} bytes): {repr(message[:60])}')
        log(f'  Winner: {"H" if len(h_msg) >= len(v_msg) else "V"} channel')

        print(f'\n  H: {repr(h_msg[:60])}')
        print(f'  V: {repr(v_msg[:60])}')
        print(f'  → {repr(message[:60])}')

        # Write outputs
        print('\n[Output] Writing decoded message...')
        with open(args.message, 'wb') as f:
            f.write(message)
        log(f'  Message → {args.message}  ({len(message)} bytes)')

        with open(debug_path(cfg, 'decode_meta.json'), 'w') as f:
            json.dump({
                'mode': 'BLIND_HUMAN',
                'h_bits': len(h_bits),
                'v_bits': len(v_bits),
                'h_accuracy_pct': 0,
                'v_accuracy_pct': 0,
                'message': message.decode('utf-8', errors='replace'),
            }, f, indent=2)

        print('\n=== BLIND Decode complete ===')
        print(f'  H message: {repr(h_msg[:60])}')
        print(f'  V message: {repr(v_msg[:60])}')
        print(f'  Final:     {repr(message[:60])}')
        return

    # ── Step 5: Border detection + corner square ───────────────────────────
    print('\n[Step 5] Detecting border and top-left white corner square...')
    log('\n' + '='*70)
    log('[Step 5] Border detection + top-left white corner square')
    log('='*70)
    log(f'  Using: thresholded quant image (decode_03_quant_{cfg.QUANT_LEVEL:02d}_thresh.bmp)')
    log(f'  Phase A: scan 4 edges on thresholded image for dark pixels')
    log(f'    dark_thresh=18 (max RGB component), sample_step=8')
    log(f'    Theil-Sen robust line fit → outer corners → inset by border={cfg.BORDER_WIDTH}px')
    log(f'  Phase B: search ~1.5× cell around inner_rect TL for white seed → flood-fill [0,0]')
    binfo = detect_border_and_corner(quant_img, quant_img, w, h, off, cfg,
                                     grid_cols, grid_rows, log,
                                     level_map=level_map)
    write_border_corner_debug(quant_img, w, h, off, binfo,
                              debug_path(cfg, 'decode_05_border_corner.bmp'))
    log(f'  Result: rotation={binfo["rotation_deg"]:.4f}°  '
        f'confidence={binfo["confidence"]:.3f}')
    log(f'  Inner rect: {tuple(round(v) for v in binfo["inner_rect"])}')
    log(f'  Top samples={len(binfo["top_pts"])}  Bot={len(binfo["bot_pts"])}  '
        f'Left={len(binfo["left_pts"])}  Right={len(binfo["right_pts"])}')
    if binfo['corner_sq']:
        csq = binfo['corner_sq']
        log(f'  Corner [0,0]: centre=({csq["cx"]:.1f},{csq["cy"]:.1f})  '
            f'size=({csq["w"]}×{csq["h"]})  n_pixels={csq["n_pixels"]}')
    else:
        log('  Corner [0,0]: NOT FOUND')
    log('  → decode_05_border_corner.bmp  (RED=top  BLUE=bot  GREEN=left  '
        'YELLOW=right  CYAN=inner_rect  WHITE=corner)')

    if binfo['corner_sq'] is None:
        log('  WARNING: no corner square found')
        print('  WARNING: no corner square found. Check decode_05_border_corner.bmp')
        if cfg.MODE == 'SPRS':
            log('  SPRS mode: corner square not required — human picker will handle alignment')
        elif not cfg.INTERACTIVE:
            log('  FATAL: no corner square and not interactive — cannot decode')
            return
        # Fall through to interactive picker with no auto-detected corner

    # ── Step 5b: Corner validation + interactive picker ───────────────────
    # Validate the auto-detected corner by checking that the outer ring
    # positions are white.  If too many fail, offer interactive picking.
    corner_valid = False
    if binfo['corner_sq'] is not None:
        n_ok, n_total, fail_list = validate_corner(binfo, level_map, w, h, cfg, log)
        log(f'  Corner validation: {n_ok}/{n_total} outer-ring checks passed')
        if fail_list:
            log(f'    Failed: {", ".join(fail_list[:10])}')
        corner_valid = (n_ok >= n_total * 2 // 3)
        if not corner_valid:
            log('  Corner validation FAILED — auto-detected corner may be wrong')
    elif binfo['corner_sq'] is not None:
        corner_valid = True  # can't validate without level_map, trust it

    if cfg.INTERACTIVE and not corner_valid:
        print('\n  Corner validation failed — launching interactive picker...')
        log('  Launching interactive corner picker')
        if cfg.MODE == 'SPRS':
            # Use the W-B-AW guided SPRS picker for better initial zoom
            log('  Using SPRS-specific picker (W-B-AW guided zoom)')
            binfo = interactive_corner_picker_sprs(quant_img, w, h, off, binfo, cfg,
                                                    level_map, log)
        else:
            binfo = interactive_corner_picker(quant_img, w, h, off, binfo, cfg,
                                              level_map, log)
        if binfo.get('user_picks'):
            log(f'  Using user-picked corner at '
                f'({binfo["corner_sq"]["cx"]:.1f},{binfo["corner_sq"]["cy"]:.1f})')
            # Re-validate with user picks
            n_ok2, n_total2, _ = validate_corner(binfo, level_map, w, h, cfg, log)
            log(f'  User corner validation: {n_ok2}/{n_total2} passed')
    elif cfg.INTERACTIVE and corner_valid:
        log('  Corner validation passed — skipping interactive picker')
    elif not corner_valid:
        log('  Corner validation failed — use --interactive to pick manually')

    if binfo['corner_sq'] is None:
        if cfg.MODE == 'SPRS':
            # Synthesise a dummy corner from inner_rect so BFS can proceed.
            # The inner_rect TL is a reasonable estimate of grid [0,0].
            ix0, iy0, ix1, iy1 = binfo['inner_rect']
            sq = cfg.RECT_SIZE
            dummy_cx = ix0 + sq / 2.0
            dummy_cy = iy0 + sq / 2.0
            binfo['corner_sq'] = {
                'cx': dummy_cx, 'cy': dummy_cy,
                'w': sq, 'h': sq, 'n_pixels': sq * sq,
                'synthesised': True,
            }
            log(f'  SPRS: no corner found — synthesised from inner_rect TL '
                f'at ({dummy_cx:.1f},{dummy_cy:.1f})')
            print(f'  SPRS: synthesised corner at ({dummy_cx:.1f},{dummy_cy:.1f})')
        else:
            log('  FATAL: no corner available — cannot decode')
            return

    # ── Step 6: BFS square discovery ──────────────────────────────────────
    print('\n[Step 6] BFS grid discovery...')
    log('\n' + '='*70)
    log('[Step 6] BFS square discovery')
    log('='*70)
    sq   = cfg.RECT_SIZE
    gap  = cfg.RECT_SPACING
    cell = sq + gap
    csq_sz = binfo['corner_sq']
    _corner_dim = max(csq_sz.get('w', sq), csq_sz.get('h', sq)) if csq_sz else sq
    _img_scale  = max(0.15, min(3.0, _corner_dim / sq))
    log(f'  Seed: [0,0] centroid=({binfo["corner_sq"]["cx"]:.1f},'
        f'{binfo["corner_sq"]["cy"]:.1f})')
    log(f'  Cell nominal={cell}px  img_scale={_img_scale:.4f}  '
        f'scaled_cell={cell*_img_scale:.2f}px  rotation={binfo["rotation_deg"]:.4f}°')
    log(f'  Flood-fill size filter: min={max(9,int((sq*_img_scale)**2*0.08)):.0f}  '
        f'max={int((sq*_img_scale)**2*6.0):.0f} px  (scaled to image resolution)')
    log(f'  Level map: level==0 for black test, exact level match for flood-fill')
    matched = bfs_discover_grid(quant_img, w, h, off, binfo,
                                grid_GT, grid_rows, grid_cols, cfg, log, log_file,
                                level_map=level_map)

    filled  = sum(1 for r in matched for sq_ in r if sq_ is not None)
    n_flood = sum(1 for r in matched for sq_ in r
                  if sq_ is not None and not sq_.get('synthesised'))
    n_filt  = sum(1 for r in matched for sq_ in r
                  if sq_ is not None and sq_.get('filtered'))
    n_syn   = sum(1 for r in matched for sq_ in r
                  if sq_ is not None and sq_.get('synthesised') and not sq_.get('filtered'))
    log(f'  Filled: {filled}/{grid_rows*grid_cols}  '
        f'(flood-fill={n_flood}  synthesised={n_syn}  filtered_black={n_filt}  '
        f'missing={grid_rows*grid_cols - filled})')

    # Coverage text map
    log('\n  Coverage map  (F=flood-fill  S=synthesised  X=filtered-black  .=OOB):')
    for r in range(grid_rows):
        s = f'  R{r:02d}: '
        for c in range(min(grid_cols, 60)):
            sq_ = matched[r][c]
            if sq_ is None:
                s += '.'
            elif sq_.get('filtered'):
                s += 'X'
            elif sq_.get('synthesised'):
                s += 'S'
            else:
                s += 'F'
        if grid_cols > 60:
            s += f'… (+{grid_cols-60} more)'
        log(s)

    # ── Step 7: Pre-state-measurement grid debug images ───────────────────
    print('\n[Step 7] Writing pre-state grid debug images...')
    log('\n' + '='*70)
    log('[Step 7] Grid role debug images (before state measurement)')
    log('='*70)
    log('  Legend: GREEN=anchor  YELLOW=potential_data  BLACK=filtered')
    write_pre_state_grids(quant_img, w, h, off, matched, grid_GT,
                          grid_rows, grid_cols, cfg, log)

    # ── Step 8: Measure GROWN/NORMAL states ───────────────────────────────
    print('\n[Step 8] Measuring GROWN/NORMAL states...')
    log('\n' + '='*70)
    log('[Step 8] Measuring GROWN / NORMAL states')
    log('='*70)
    log(f'  DELTA={cfg.DELTA}px  rotation={binfo["rotation_deg"]:.4f}°')
    log(f'  Method: pixel-count two-stage classifier (anchor pixel count as NORMAL ref)')
    log(f'    Stage-1: pixel_count bucketed by anchor_size × multiplier')
    log(f'    Stage-2: rotation-corrected width vs height for middle bucket')
    h_acc, v_acc = measure_states(matched, grid_GT, grid_rows, grid_cols, cfg,
                                  binfo['rotation_deg'], log, log_file)
    log(f'\n  *** State accuracy summary:  H={h_acc:.1f}%  V={v_acc:.1f}% ***')
    if h_acc < 60 or v_acc < 60:
        log('  WARNING: accuracy < 60% — check GTmeta, mode, or image distortion')
    elif h_acc < 80 or v_acc < 80:
        log('  NOTICE: accuracy < 80% — RS correction will likely fix this')
    else:
        log('  Good accuracy — RS decode should succeed cleanly')

    # ── Step 8b: State pixel debug image ────────────────────────────────────
    # Paint each square's actual flood-fill pixels using the measured state.
    # RED=(N,N) YELLOW=(G,G) BLUE=(N,G) GREEN=(G,N) BLACK=filtered
    print('\n[Step 8b] Writing state pixel debug image...')
    log('\n[Step 8b] State pixel debug image')
    log('  Legend: RED=(N,N)  YELLOW=(G,G)  BLUE=(N,G)  GREEN=(G,N)  BLACK=filtered')
    write_state_pixel_debug(quant_img, w, h, off, matched, grid_rows, grid_cols,
                            cfg, debug_path(cfg, 'decode_08_states.bmp'), log)

    # ── Step 8c: Matched grid dump (for alignment debugging) ──────────────
    dump_path = debug_path(cfg, 'decode_08_grid_dump.txt')
    write_matched_grid_dump(matched, grid_GT, grid_rows, grid_cols, cfg, dump_path)
    log(f'  → decode_08_grid_dump.txt  (per-cell scan vs GT alignment, '
        f'see gt_err column — should be small in Perfect mode, '
        f'large+constant in Rotated mode)')

    # ── Step 9: Post-state grid debug images ──────────────────────────────
    print('\n[Step 9] Writing post-state grid debug images...')
    log('\n' + '='*70)
    log('[Step 9] Post-state grid debug images')
    log('='*70)
    log('  Legend: GREEN=anchor  RED=grown  YELLOW=normal  BLACK=filtered')
    log('    white dot inside square = bit 0   black dot = bit 1')
    write_post_state_grids(quant_img, w, h, off, matched, grid_GT,
                           grid_rows, grid_cols, cfg, log)

    # ── Step 10: Manchester + RS decode ───────────────────────────────────
    print('\n[Step 10] Manchester + RS decode...')
    log('\n' + '='*70)
    log('[Step 10] Manchester + RS decode')
    log('='*70)
    log('  Differential Manchester: bit=1 if state≠prev_state else 0')
    log('  RS window = 304 bits (38 bytes = 30 msg + 8 ECC), try all windows')

    h_bits = extract_bits(matched, grid_GT, grid_rows, grid_cols,
                          'HORIZONTAL', log, log_file)
    v_bits = extract_bits(matched, grid_GT, grid_rows, grid_cols,
                          'VERTICAL', log, log_file)

    log(f'\n  Total H bits extracted: {len(h_bits)}')
    log(f'  Total V bits extracted: {len(v_bits)}')

    log('\n--- RS decode from H bits ---')
    h_msg = bits_to_message(h_bits, cfg, log, log_file)
    log('\n--- RS decode from V bits ---')
    # H and V are independent channels — both encode from bit 0 of the
    # RS codeword, so V windows also start at offset 0.
    log(f'  V stream: independent channel, RS windows start at offset 0')
    v_msg = bits_to_message(v_bits, cfg, log, log_file, start_offset=0)

    message = h_msg if len(h_msg) >= len(v_msg) else v_msg
    if not message:
        log('\n--- RS decode from H+V combined ---')
        message = bits_to_message(h_bits + v_bits, cfg, log, log_file)

    log(f'\n  *** DECODE RESULT ***')
    log(f'  H decoded ({len(h_msg)} bytes): {repr(h_msg[:60])}')
    log(f'  V decoded ({len(v_msg)} bytes): {repr(v_msg[:60])}')
    log(f'  Final     ({len(message)} bytes): {repr(message[:60])}')
    log(f'  Winner: {"H" if len(h_msg) >= len(v_msg) else "V"} channel')

    print(f'  H: {repr(h_msg[:60])}')
    print(f'  V: {repr(v_msg[:60])}')
    print(f'  → {repr(message[:60])}')

    # ── Write outputs ──────────────────────────────────────────────────────
    print('\n[Output] Writing decoded message...')
    log('\n' + '='*70)
    log('[Output] Writing files')
    log('='*70)
    with open(args.message, 'wb') as f:
        f.write(message)
    log(f'  Message → {args.message}  ({len(message)} bytes)')

    with open(debug_path(cfg, 'decode_meta.json'), 'w') as f:
        json.dump({
            'mode':   args.mode,
            'h_bits': len(h_bits),
            'v_bits': len(v_bits),
            'h_accuracy_pct': round(h_acc, 1),
            'v_accuracy_pct': round(v_acc, 1),
            'message': message.decode('utf-8', errors='replace'),
        }, f, indent=2)
    log(f'  decode_meta.json → {debug_path(cfg, "decode_meta.json")}')

    log('\n' + '='*70)
    log('=== Decoding complete ===')
    log('='*70)
    log(f'  Mode          : {args.mode}')
    log(f'  H accuracy    : {h_acc:.1f}%  V accuracy: {v_acc:.1f}%')
    log(f'  Message bytes : {len(message)}')
    log(f'  Debug outputs : {cfg.DEBUG_FILE_PATH}')
    log('  Files written:')
    log('    decode_01_gt_log.txt              GT grid structure dump')
    log('    decode_02_grayscale.bmp           greyscale of input image')
    log('    decode_03_quant_NN.bmp            raw quantised image')
    log('    decode_03_quant_NN_thresh.bmp     thresholded detection image')
    log('    decode_03_rectified.bmp           rectified (de-warped) image')
    log('    decode_04_encoding.bmp            H debug from measured decode states')
    log('    decode_04v_encoding.bmp           V debug from measured decode states')
    log('    decode_05_border_corner.bmp       border + corner square overlay')
    log('    decode_07h_grid.bmp               H grid roles after BFS')
    log('    decode_07v_grid.bmp               V grid roles after BFS')
    log('    decode_08_states.bmp              per-cell (H,V) state pixel footprints')
    log('    decode_08_grid_dump.txt           per-cell alignment diagnostics')
    log('    decode_09h_grid.bmp               H grid roles after measurement')
    log('    decode_09v_grid.bmp               V grid roles after measurement')
    log('    decode_meta.json                  accuracy + decoded message')
    log('    debug_decode_log.txt              full step-by-step log')

    print('\n=== Decoding complete ===')
    print(f'  Debug output → {cfg.DEBUG_FILE_PATH}')
    print(f'    decode_01_gt_log.txt              GT grid structure dump')
    print(f'    decode_02_grayscale.bmp           greyscale of input image')
    print(f'    decode_03_quant_NN.bmp            raw quantised image')
    print(f'    decode_03_quant_NN_thresh.bmp     thresholded detection image')
    print(f'    decode_03_rectified.bmp           rectified (de-warped) image')
    print(f'    decode_04_encoding.bmp            H debug from measured decode states')
    print(f'    decode_04v_encoding.bmp           V debug from measured decode states')
    print(f'    decode_05_border_corner.bmp       border + corner square overlay')
    print(f'    decode_07h_grid.bmp               H grid roles after BFS')
    print(f'    decode_07v_grid.bmp               V grid roles after BFS')
    print(f'    decode_08_states.bmp              per-cell (H,V) state pixel footprints')
    print(f'    decode_08_grid_dump.txt           per-cell alignment diagnostics')
    print(f'    decode_09h_grid.bmp               H grid roles after measurement')
    print(f'    decode_09v_grid.bmp               V grid roles after measurement')
    print(f'    decode_meta.json                  accuracy + decoded message')
    print(f'    debug_decode_log.txt              full decode log')


if __name__ == '__main__':
    main()