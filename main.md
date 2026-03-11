# MEASLES Steganography — AI Agent Specification

Specification for rebuilding the system from scratch. User-facing docs in [README.md](README.md). Human walkthrough in [human.md](human.md).

## Overview

**MEASLES** — Manchester-Encoded Artistic Steganography with Local Edge Structure.

A 30-byte message (e.g. a tinyURL) is Reed-Solomon encoded (38 bytes = 304 bits) and hidden inside a 16-bit RGB565 BMP image as a grid of coloured squares. Each square can grow slightly in height (horizontal channel) and/or width (vertical channel) to encode a bit. The result looks like a coloured mosaic of the original photograph.

**Single encoding path — white outer ring.** The outermost row and column of squares are forced to pure white, guaranteeing high-contrast anchors in every row and column regardless of photo content.

**Independent H and V channels.** Both encode the same 304-bit RS codeword starting from bit 0. The decoder can recover the message from either channel independently.

---

## Architecture

```
                ┌──────────────────────────────────────────┐
  message.txt → │  ENCODER  (stenography_MEASLES_encode.py)│ → encoded.bmp
  source.bmp  → │                                          │ → GT.bmp, GTmeta.json
                └──────────────────────────────────────────┘

                ┌──────────────────────────────────────────┐
  encoded.bmp → │  DECODER  (stenography_MEASLES_decode.py)│ → decoded_message.txt
  GT.bmp      → │  Automated pipeline  OR                  │
  GTmeta.json → │  SPRS / BLIND human-assisted             │
                └──────────────────────────────────────────┘
```

Shared modules: `error_correction.py` (Reed-Solomon), `image_bmp.py` (16-bit RGB565 BMP I/O).

---

## File format

All images are **16-bit RGB565 BMP** (2 bytes per pixel, little-endian). BMP is bottom-up: file row 0 = visual bottom.

Pixel access via `image_bmp.py`: `get_pixel_at(data, w, h, off, x, y)`, `set_pixel_at(...)`, `rgb565_to_components(pixel)` → (R5, G6, B5), `components_to_rgb565(r, g, b)` → uint16.

The `offset` parameter is the byte position where pixel data starts in the BMP file (after the header, typically 54 bytes).

---

## CLI

### Encoder

```powershell
python stenography_MEASLES_encode.py `
  --message      '.\tinyurl_message.txt' `
  --image        'IMAGE\source.bmp' `
  --square       40 `
  --gap          16 `
  --border       50 `
  --delta        3 `
  --bg_tolerance 6 `
  --GT           'IMAGE\source_GT.bmp' `
  --GTmeta       'IMAGE\source_GTmeta.json' `
  --encoded_bmp  'IMAGE\source_EN.bmp' `
  --debug_file_path 'DEBUG_ENC_OUTPUTS\'
```

| Argument | Type | Default | Description |
|---|---|---|---|
| `--message` | path | required | ASCII text file with message to encode |
| `--image` | path | required | Input 16-bit RGB565 BMP |
| `--square` | int | 40 | Square side length in pixels |
| `--gap` | int | 16 | Gap between squares in pixels |
| `--border` | int | 50 | Black border width in pixels |
| `--delta` | int | 3 | Growth amount in pixels |
| `--bg_tolerance` | int | 6 | Near-black threshold for colour filtering |
| `--GT` | path | required | Output ground-truth BMP (outer ring white, no growth) |
| `--GTmeta` | path | required | Output ground-truth metadata JSON |
| `--encoded_bmp` | path | required | Output encoded BMP with growth applied |
| `--debug_file_path` | path | `DEBUG_ENC_OUTPUTS` | Directory for debug images and log |

### Decoder

```powershell
python stenography_MEASLES_decode.py `
  --mode         SPRS `
  --message      '.\decoded_message.txt' `
  --image        'IMAGE\scan.bmp' `
  --GT           'IMAGE\source_GT.bmp' `
  --GTmeta       'IMAGE\source_GTmeta.json' `
  --quant_level  8 `
  --interactive `
  --debug_file_path 'DEBUG_DEC_OUTPUTS\'
```

| Argument | Type | Default | Description |
|---|---|---|---|
| `--mode` | choice | required | `Perfect` / `Rotated` / `RS` / `SPRS` / `BLIND` |
| `--message` | path | required | Output text file for decoded message |
| `--image` | path | required | Encoded BMP to decode |
| `--GT` | path | — | Ground-truth BMP (not required for BLIND mode) |
| `--GTmeta` | path | — | Ground-truth metadata JSON (not required for BLIND mode) |
| `--quant_level` | int | 8 | Grey quantisation step count |
| `--interactive` | flag | off | Enable manual corner picker / human decode |
| `--debug_file_path` | path | `DEBUG_DEC_OUTPUTS` | Directory for debug images and log |

Legacy flags accepted but unused: `--tolerance`, `--flood_tolerance`.

---

## Config

### Encoder Config

```python
class Config:
    RECT_SIZE    = 40     # square side in pixels        (--square)
    RECT_SPACING = 16     # gap between squares          (--gap)
    DELTA        = 3      # growth amount in pixels       (--delta)
    BORDER_WIDTH = 50     # black border width            (--border)
    BG_TOLERANCE = 6      # near-black threshold          (--bg_tolerance)
    MESSAGE_SIZE   = 30   # message bytes (fits a tinyURL)
    RS_ERROR_BYTES = 8    # RS parity bytes → 38 bytes = 304 bits

    # Colour usability: L1 distance thresholds in RGB565 component space
    # L1_from_black = R + G + B;  L1_from_white = (31-R) + (63-G) + (31-B)
    COLOR_L1_MIN_FROM_BLACK = 32  # rejects darkest quarter of L1 range (max=125)
    COLOR_L1_MIN_FROM_WHITE = 0   # disabled; outer ring provides white anchors

    NORMAL = 0
    GROWN  = 1
```

### Decoder Config

```python
class Config:
    RECT_SIZE    = None   # loaded from GTmeta
    RECT_SPACING = None
    DELTA        = None
    BORDER_WIDTH = None
    MESSAGE_SIZE   = 30
    RS_ERROR_BYTES = 8
    NORMAL = 0
    GROWN  = 1
    QUANT_LEVEL = 8       # grey quantisation steps  (--quant_level)
    INTERACTIVE = False   # manual picker / human decode (--interactive)
    MODE        = None    # Perfect / Rotated / RS / SPRS / BLIND
```

---

## Grid cell data structure

Both encoder and decoder use `grid[row][col]` — a 2-D list of dicts. Coordinates are in the padded image. `top_x, top_y` = pixel position of the square's top-left corner at NORMAL (un-grown) size.

```python
{
    'row': int, 'col': int,
    'top_x': int, 'top_y': int,
    'base_w': int, 'base_h': int,     # always RECT_SIZE × RECT_SIZE
    'color': int,                      # RGB565 average; outer ring = pure white (0xFFFF)

    'HORIZONTAL_state': 0|1,           # NORMAL=0 or GROWN=1
    'VERTICAL_state':   0|1,

    'usable': bool,                    # colour passes L1 filter
    'usable_HORIZONTAL': bool,         # also non-isolated in row
    'usable_VERTICAL':   bool,         # also non-isolated in column

    'ANCHOR': bool,                    # True = anchor in EITHER direction (unified)
    'ANCHOR_HORIZONTAL': bool,         # first of usable run ≥2 in row
    'ANCHOR_VERTICAL':   bool,         # first of usable run ≥2 in column
    'GAP_HORIZONTAL': bool,            # not usable in H → state randomised
    'GAP_VERTICAL':   bool,            # not usable in V → state randomised
}
```

ANCHOR cells have both states forced to NORMAL and are always rendered at base `sq × sq` size. They provide the decoder's NORMAL×NORMAL pixel-count reference.

---

## Encoder pipeline

### Step 1 — Read message and RS-encode

Read message bytes from `--message` file. Pad/truncate to `MESSAGE_SIZE` (30 bytes). Reed-Solomon encode → 38 bytes → `bytes_to_bits` → 304 bits.

### Step 2 — Read source image

`read_bmp_16bit(--image)` → (data, width, height, offset). Height is `abs(h)`.

### Step 3 — Pad image to fit grid

```
grid_cols = (width  - 2 * border) // (square + gap)
grid_rows = (height - 2 * border) // (square + gap)
required_width  = 2 * border + grid_cols * square + (grid_cols - 1) * gap
required_height = 2 * border + grid_rows * square + (grid_rows - 1) * gap
```

If image is undersized, centre it on a black canvas of the required size. Write `encode_01_original.bmp`.

### Step 4 — Build grid and compute square colours

For each `(row, col)`:
```
top_x = border + col * (square + gap)
top_y = border + row * (square + gap)
```
Find the brightest pixel (by weighted luminance) in the `square × square` region, then scale its RGB565 components to maximum brightness while preserving colour ratios. WHY: maximises contrast against the black gaps and border, improving detection robustness after printing/photographing. Write `encode_02_grayscale.bmp`.

### Step 5 — Filter usable squares and force outer ring

**Colour filter** (`_color_is_usable`): L1 distance from black and white in RGB565 component space. Cell is usable when both exceed thresholds.

**Outer ring override**: all cells on row 0, last row, col 0, last col forced to `usable=True`, colour overridden to pure white.

**Sync flags** (`sync_usable_flags`): copy `usable` → directional flags, then scan each row/column for contiguous usable runs. Runs of length 1 are demoted to `usable_*=False` (cannot form anchor+data pair).

Write `encode_03_binarize.bmp` (white=usable, black=filtered).

### Step 5b — Mark unified anchor cells

`mark_anchor_cells(grid, grid_cols, grid_rows)`:

1. Force entire outer ring to `ANCHOR=True`.
2. For each interior row: find `usable_HORIZONTAL` runs ≥ 2, mark first cell `ANCHOR=True`.
3. For each interior column: find `usable_VERTICAL` runs ≥ 2, mark first cell `ANCHOR=True`.
4. For every `ANCHOR=True` cell: force `HORIZONTAL_state=NORMAL`, `VERTICAL_state=NORMAL`.

`find_anchor_indices(usable_list)` returns the set of indices that are the first element of each contiguous run of ≥ 2 `True` values.

### Step 6 — Manchester encode

`manchester_encode_grid(grid, grid_cols, grid_rows, bits, config)`:

Differential Manchester coding. For each non-anchor, non-gap usable cell:
```python
bit = bits[bit_idx % len(bits)]   # cycling
new_state = (1 - prev_state) if bit else prev_state
```

ANCHOR cells reset `prev_state` to NORMAL without consuming a bit. GAP cells get `random.randint(0, 1)`.

**Two independent passes:**
1. Horizontal: row by row, left → right. `bit_idx` starts at 0.
2. Vertical: column by column, top → bottom. `bit_idx` **resets to 0**. Both channels encode the identical 304-bit RS codeword from bit 0.

**Growth direction is crossed**: `HORIZONTAL_state=GROWN` → rendered taller (height += delta). `VERTICAL_state=GROWN` → rendered wider (width += delta). WHY: size change is perpendicular to scan direction, making growth easier to detect both visually and algorithmically.

Write `encode_04_encoding.bmp` (H) and `encode_04v_encoding.bmp` (V): GREEN=ANCHOR, BLACK=FILTERED, RED=GROWN, YELLOW=NORMAL, white dot=bit 0, black dot=bit 1.

### Step 7 — Render and write outputs

`render_gt`: flat colour mosaic, outer ring white, no growth → `--GT`.

`render_encoded`: colour mosaic with crossed growth applied, clamped to stay within border → `--encoded_bmp`.

```python
w = sq + (delta if rect['VERTICAL_state']   == Config.GROWN else 0)
h = sq + (delta if rect['HORIZONTAL_state'] == Config.GROWN else 0)
x1 = min(tx + w, width  - border)
y1 = min(ty + h, height - border)
```

### Step 8 — Write GTmeta JSON

`make_meta` → JSON dict with `config`, `width`, `height`, `grid_cols`, `grid_rows`, `n_usable`, `n_filtered`, and the full serialised `grid` 2-D array (all keys including `usable_*`, `ANCHOR_*`, `GAP_*`, `*_state`, `color`).

---

## Decoder pipeline

### Step 1 — Load GTmeta and reconstruct GT grid

Load encoder's JSON. Reconstruct `grid_GT[row][col]` with all flags. GT provides **structure only** (which cells are anchors, data, filtered) — never pixel positions in RS/SPRS modes.

**Critical rule**: all pixel operations on the scan image use positions from `matched[row][col]` (scan space), never from `grid_GT` (original image space).

### Step 2 — Read encoded image

`read_bmp_16bit(--image)` → scan image data.

### Step 3 — Greyscale + quantisation + level map

Write `decode_02_grayscale.bmp`. Quantise to N grey levels. Write `decode_03_quant_NN.bmp`.

Apply **midpoint threshold**: pixels with luminance ≤ midpoint(step 0, step 1) → black. WHY: collapses interpolated bridge pixels between squares that would otherwise cause flood-fill leaking. Write `decode_03_quant_NN_thresh.bmp`.

Build **level map** — flat integer array `level_map[y * w + x]` = quantisation index (0..N-1). Level 0 = black. All subsequent detection uses exact integer comparison on this map, making flood-fill colour-independent.

---

## SPRS Human-Assisted Branch (`--mode SPRS --interactive`)

Bypasses automated Steps 5–9. GT metadata is still required for grid structure.

### Step A — 4-corner picker (`sprs_four_corner_picker`)

For each of TL, TR, BR, BL: show zoomed level-map view with 5 rainbow guide circles (red, orange, yellow, green, blue) at estimated cell positions. User clicks 5 cell centres per corner. 20 total picks fit a bilinear perspective transform: `grid_to_scan(gt_row, col)` → (scan_x, scan_y).

Row mapping: GT row 0 has smallest BMP y (visual bottom). User picks TL at visual top = GT row R-1. Transform accounts for this.

Each click draws a coloured crosshair at the exact click position. Window closes automatically after the 5th click.

### Step A2 — Border midpoint pick + rectification (`run_midpoint_pick_and_rectify`)

User clicks the centre of the anchor square at each of 4 border midpoints in order: top → bottom → left → right. A horizontal line is drawn for top/bottom clicks; a vertical line for left/right.

Two-pass rectification (`build_rectified_image`):

**Pass 1 — Perspective correction (bilinear warp):** for each output pixel `(ox, oy)`, map to fractional `(visual_row, col)` uniformly across the canvas. Look up source via `grid_to_scan(visual_row, col)` with bilinear interpolation. Straightens trapezoid/perspective distortion.

**Pass 2 — Radial undistortion (Brown-Conrady k1):** after Pass 1, the grid is linear in output space. Predicted midpoint positions are exact linear grid positions. Compute `r_u` (predicted distance from output centre) and `r_d` (actual midpoint distance from clicks scaled to output pixels) for each of the 4 midpoints. Solve `k1 = (r_d/r_u - 1) / r_u²` for each, average.

For each output pixel at radius `r_d`: Newton-solve `r_u*(1 + k1*r_u²) = r_d` for `r_u` (4 iterations). Sample `perspective_corrected` at `r_u`. This pulls bowed edges inward, leaving the centre unchanged.

**Corner normalisation**: divide all source coordinates by `corner_scale` (the `r_u/r_d` ratio at the image corner) so the corners still reach the canvas edge after radial correction. WHY: without this, barrel correction pulls corners inward, producing a black border in the output.

Write `decode_03_rectified.bmp`.

### Step B — Row-by-row horizontal decode (`sprs_human_horizontal_decode`)

For each row (GT rows 0 → R-1, bottom to top): open zoomed strip showing all cells as transparent squares:
- Dark green = ANCHOR (reference)
- Light green = normal (not grown)
- Orange = GROWN (taller than anchor)

User left-clicks a cell to toggle it GROWN (orange) or back to normal (light green). Previously completed rows remain visible as faint context overlays across the full grid. Right-click to finish the row.

Live hex/ASCII decode panel updates after every click, showing the running RS codeword stream.

Controls: EXIT (stop all), SKIP (jump to next RS codeword boundary), RE-PICK (restart corners), →VERT (skip remaining H rows, auto-fill NORMAL, proceed to vertical).

After the window closes, the row's Manchester bits are computed and stored. All completed rows are accumulated in `all_rows_grown` / `all_rows_anchors` for use as context overlays in subsequent row windows.

### Step C — Column-by-column vertical decode (`sprs_human_vertical_decode`)

Same pattern but vertical. Columns left-to-right, cells bottom-to-top (GT row order 0→R-1). User clicks cells that appear WIDER than anchor. Transparent square overlays match SPRS H style. Independent CW numbering from CW0 (no phase offset from H). View starts at bottom of image. Previously completed columns remain visible as context overlays.

### Step D — RS decode

Try H alone (offset 0), V alone (offset 0), pick longer result. Fall back to H+V combined.

---

## BLIND Human-Assisted Branch (`--mode BLIND`)

The decoder skips GT loading entirely. No `--GT` or `--GTmeta` required.

### Step 0 — Parameter prompt (`blind_prompt_params`)

User enters: square (default 40), gap (default 16), delta (default 3), grid_rows, grid_cols. These would normally come from GTmeta.

### Step 1 — 4-corner picker + rectification

Same as SPRS Steps A and A2 above.

### Step 2 — Outer ring verification (`blind_outer_ring_picker`)

Four passes: bottom row, top row, left col, right col. All outer ring cells pre-marked green (anchor). User LEFT-clicks to toggle off any missing or damaged cells. RIGHT-click advances each pass.

### Step 3 — Combined role marking + grown cell picking, H pass (`blind_combined_role_and_grown_picker`)

Interior rows are shown bottom→top. Each cell is a transparent square. Left-click cycles through four states:

| State | Colour | Bit behaviour |
|---|---|---|
| GROWN | Orange | `st = GROWN`; emit `1 if st != prev_st else 0`; `prev_st = GROWN` |
| NO_CHANGE | Light green | `st = NORMAL`; emit `1 if st != prev_st else 0`; `prev_st = NORMAL` |
| ANCHOR | Dark green + ↑ ← arrows | `prev_st = NORMAL`; no bit emitted |
| OFF | Grey outline | Skipped entirely; `prev_st` unchanged |

**WHY skip OFF instead of treating as NORMAL**: emitting a spurious 0-bit for every undecided cell shifts the codeword alignment on every click, causing the live hex panel to jump. Skipping OFF leaves `prev_st` unchanged so the decode only advances when the user explicitly decides a cell.

Only GROWN and NO_CHANGE cells emit bits. ANCHOR resets `prev_st = NORMAL` in both the H and V directions simultaneously. The ← arrow indicates the H reference reset; ↑ indicates the V reference reset.

The pre-guess sets col 1 of each interior row as ANCHOR (matching the encoder default of first-interior-cell = anchor).

Cell states set during the H pass carry forward into the V pass automatically. Previously completed rows remain visible as faint context overlays.

Right-click advances. EXIT cancels. →VERT jumps to V pass early.

**`_row_to_bits_live` algorithm** (called on every click to refresh the hex panel):
```python
prev_st = NORMAL
for col in range(grid_cols):
    if col in anchor_set:       # outer ring or user-clicked ANCHOR
        prev_st = NORMAL
        continue
    if is_outer_ring_col:       # structural; never a data bit
        continue
    state = cell_states.get((gt_row, col), 'OFF')
    if state == 'OFF':
        continue                # skip; prev_st unchanged
    st = GROWN if state == 'GROWN' else NORMAL
    bits.append(1 if st != prev_st else 0)
    prev_st = st
```

`anchor_set` is built exclusively from `outer_anchors` and user-clicked ANCHOR cells. `find_anchor_indices` is NOT called here — auto-injecting anchors from usable runs would override the user's manual choices.

### Step 4 — Combined role marking + grown cell picking, V pass

Same window, same four-state cycle, iterating columns left→right. All H-pass decisions remain visible as context overlays.

`_col_to_bits_live` mirrors `_row_to_bits_live` exactly, iterating `gt_row` instead of `col`.

### Step 5 — RS decode

Same as SPRS Step D.

---

## Automated pipeline (Steps 5–10)

### Step 5 — Black border detection + top-left white corner

**Phase A** — scan inward from all four edges at `sample_step=8` pixels. Skip white GIMP rotation fill (luminance > 180), record first dark pixel as border sample. Fit robust Theil-Sen lines. Intersect → outer corners. Inset by `BORDER_WIDTH` → inner corners. Top-edge slope → `rotation_deg`.

**Phase B** — estimate scale from `inner_rect` span vs nominal grid width. Predict [0,0] centre using scaled half-sq offset. Flood-fill nearest white blob → `corner_sq` with centroid, bounding box.

**Phase B2** — ring verification: step along top row and left column using `scaled_cell`, check each position is white.

Write `decode_05_border_corner.bmp`.

### Step 6 — BFS grid discovery

`img_scale = max(corner_sq.w, corner_sq.h) / sq` (clamped [0.15, 3.0]). `scaled_cell = cell × img_scale`.

Initial step vectors from scale and rotation:
```
step_east  = ( scaled_cell × cos(rot),  scaled_cell × sin(rot))
step_south = (-scaled_cell × sin(rot),  scaled_cell × cos(rot))
centre[r,c] = origin + c × step_east + r × step_south
```

After 5+ confirmed cells, switch to continuously-refitted affine transform.

Each cell: seed from predicted centre, flood-fill on level map (exact integer match, bbox-constrained). Black centre → `filtered=True`. Blob in size range → record centroid + bounds in `matched[row][col]`. Blob out of range → `synthesised=True` (predicted position, NORMAL state).

Bbox constraint: half-size `((sq + delta) × img_scale) / 2 + margin` centred on prediction. Margin ~15% of max square extent, minimum 4 px.

### Step 7 — Pre-state grid debug images

Write `decode_07h_grid.bmp`, `decode_07v_grid.bmp` at scan positions. GREEN=anchor, YELLOW=data, BLACK=filtered.

### Step 8 — Measure GROWN vs NORMAL

Two-stage pixel-count classifier (`measure_states`):

**Stage 1** — bucket by pixel count vs nearest anchor reference:
```
r = delta / sq
low_thr  = anchor_ref × (1 + r/2)       # midpoint NORMAL ↔ one-grown
high_thr = anchor_ref × (1 + r + r²/2)  # midpoint one-grown ↔ both-grown

count < low_thr   →  H=NORMAL, V=NORMAL
count ≥ high_thr  →  H=GROWN,  V=GROWN
otherwise         →  exactly one direction grown → Stage 2
```

Scale-invariant: both count and anchor_ref scale by s².

**Stage 2** — rotation tiebreaker for middle bucket:
```
true_w = h_extent × |cos θ| - v_extent × |sin θ|
true_h = v_extent × |cos θ| - h_extent × |sin θ|
true_h > true_w  →  H=GROWN  (taller = H encoding via height)
else              →  V=GROWN  (wider  = V encoding via width)
```

Anchor reference: nearest ANCHOR cell in same row (for H) or column (for V). Falls back to global median. Synthesised squares default to NORMAL×NORMAL.

### Step 9 — Post-state grid debug images

Write `decode_09h_grid.bmp`, `decode_09v_grid.bmp`. GREEN=anchor, RED=GROWN, YELLOW=NORMAL, BLACK=filtered, white dot=bit 0, black dot=bit 1.

### Step 10 — Manchester decode + RS decode

**Bit extraction** (`extract_bits`): for each outer (row for H, column for V), read anchor/usable structure from `grid_GT`. Replay differential Manchester on measured states:
```python
bit = 1 if state != prev_state else 0
```
Anchors reset chain. Filtered/GAP cells skipped.

**RS decode** (`bits_to_message`): try each 304-bit window starting from offset 0, stepping by 304. Call `rs_decode` on each. Return decoded message from first successful window.

**H channel**: offset 0. **V channel**: offset 0 (independent channel).

Pick longer successful decode. Fall back to H+V combined if neither alone works.

Write decoded message to `--message`.

---

## Key design decisions

### Independent H and V channels

The encoder resets `bit_idx = 0` before the V pass. Both channels encode the identical 304-bit RS codeword from bit 0. This means:
- H and V hex in the encode log are identical (for the same data cells).
- The decoder tries each channel independently at offset 0.
- No phase-offset calculation is needed.
- Either channel alone can recover the full message.

### Crossed growth directions

HORIZONTAL encoding uses height growth. VERTICAL encoding uses width growth. WHY: size difference is perpendicular to scan direction — easier for both automated measurement and human visual detection.

### White outer ring

Forces outermost row and column to pure white ANCHOR cells:
1. Every row and column has at least one anchor.
2. Corner [0,0] is always white — deterministic BFS seed.
3. Clean uniform border after printing.

### Level-map flood-fill

All detection uses integer level indices instead of RGB565 values. Exact integer match gives colour-independent pixel counts — same physical square size yields same count regardless of colour.

### Unified ANCHOR flag

A cell that is an anchor in either direction is `ANCHOR=True` in both. Both states forced NORMAL. Gives decoder an unambiguous NORMAL×NORMAL reference.

### BLIND anchor set — no auto-injection

In BLIND mode, `_row_to_bits_live` and `_col_to_bits_live` build the anchor set exclusively from confirmed outer ring cells and user-clicked ANCHOR cells. `find_anchor_indices` is deliberately not called in this path. WHY: calling it would auto-inject anchors at the start of every usable run, overriding the user's manual choices and producing wrong bit boundaries.

### OFF cells skipped in BLIND decode

BLIND mode has four cell states. OFF means "not yet decided" and is skipped entirely — no bit emitted, `prev_st` unchanged. WHY: treating OFF as NORMAL would emit a spurious 0-bit for every undecided cell, shifting the codeword alignment on every click and making the live hex panel jump to a different codeword position. Skipping lets the decode accumulate cleanly as the user works through the row.

---

## error_correction.py

```python
MESSAGE_SIZE   = 30   # bytes
RS_ERROR_BYTES = 8    # parity bytes → 38 bytes total = 304 bits

rs_encode(data_bytes)     → 38-byte encoded block
rs_decode(encoded_bytes)  → 30-byte message (raises ReedSolomonError if uncorrectable)
bytes_to_bits(data)       → list of 0/1 (MSB first)
bits_to_bytes(bits)       → bytearray
get_message_bits()        → 304 (total bits per encoded block)
```

Uses `reedsolo.RSCodec`. Can correct up to 4 byte errors per 38-byte block.

## image_bmp.py

```python
read_bmp_16bit(path)                          → (data, w, h, offset)
write_bmp_file(path, data)
get_pixel_at(data, w, h, off, x, y)          → uint16
set_pixel_at(data, w, h, off, x, y, val)
rgb565_to_components(pixel)                   → (R5, G6, B5)
components_to_rgb565(r, g, b)                 → uint16
get_bmp_row_size(w, bpp=16)                   → padded row size in bytes
copy_bmp_header_and_patch(src, new_w, new_h, new_pix_size) → header bytearray
filter_usable_squares(grid, cols, rows)       → (grid, n_usable, n_filtered)
```

---

## Debug file reference

### Encoder (`DEBUG_ENC_OUTPUTS/`)

| File | Contents |
|---|---|
| `encode_01_original.bmp` | Source image after padding |
| `encode_02_grayscale.bmp` | Greyscale square colour mosaic |
| `encode_03_binarize.bmp` | White=usable, Black=filtered |
| `encode_04_encoding.bmp` | H encoding: GREEN=anchor RED=grown YELLOW=normal |
| `encode_04v_encoding.bmp` | V encoding: same legend |
| `debug_encode_log.txt` | Full encode log |

### Decoder (`DEBUG_DEC_OUTPUTS/`)

| File | Contents |
|---|---|
| `decode_01_gt_log.txt` | GT grid data structure |
| `decode_02_grayscale.bmp` | Greyscale of input image |
| `decode_03_quant_NN.bmp` | Raw quantised image |
| `decode_03_quant_NN_thresh.bmp` | Thresholded (detection image) |
| `decode_03_rectified.bmp` | De-warped image after two-pass midpoint rectification |
| `decode_04_encoding.bmp` | H debug from measured states |
| `decode_04v_encoding.bmp` | V debug from measured states |
| `decode_05_border_corner.bmp` | Border + corner overlay |
| `decode_07h_grid.bmp` | H roles before measurement |
| `decode_07v_grid.bmp` | V roles before measurement |
| `decode_08_states.bmp` | Per-cell state pixel footprints |
| `decode_08_grid_dump.txt` | Per-cell alignment diagnostics |
| `decode_09h_grid.bmp` | H roles after measurement |
| `decode_09v_grid.bmp` | V roles after measurement |
| `decode_meta.json` | Accuracy, decoded message |
| `debug_decode_log.txt` | Full decode log |

---

## Decode modes

| Mode | Typical source | GT needed |
|---|---|---|
| `Perfect` | Direct digital copy of encoded BMP | Yes |
| `Rotated` | Encoded BMP rotated ≤5° | Yes |
| `RS` | Rotated + scaled (still ≥ 2000×2000 px) | Yes |
| `SPRS` | Printed → photographed → cropped → saved as BMP | Yes |
| `BLIND` | Like SPRS but no GT files — user builds grid interactively | No |

With `--interactive`:
- **RS**: launches 5-click corner picker if auto-detection uncertain.
- **SPRS**: launches full human-assisted decode (Steps A–D above).
- **BLIND**: always interactive. Does not require `--GT` or `--GTmeta`.

---

## Comment rules

Code comments follow three rules:
- **Rule 1**: Names explain *what*
- **Rule 2**: Code explains *how*
- **Rule 3**: Comments explain *why*