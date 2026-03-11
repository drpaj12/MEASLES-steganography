# MEASLES Code Structure — Developer Walkthrough

This explains how the code is organised and how the pieces fit together. Read this to understand what each file and function does and how data flows through the system.

---

## The big picture

You have a photograph. You want to hide a 30-byte message (like a tinyURL) inside it so that even after printing and photographing it again, someone can decode the message.

The **encoder** turns the photo into a mosaic of coloured squares with a black border. Some squares are made slightly bigger (by a few pixels) to encode bits. The **decoder** detects those size differences and recovers the message.

Each square can grow independently in two directions — taller (horizontal channel) or wider (vertical channel). Both channels carry the same message, giving you two independent shots at recovery.

---

## Files

| File | Lines | What it does |
|---|---|---|
| `image_bmp.py` | ~170 | Low-level 16-bit RGB565 BMP reading, writing, pixel access |
| `error_correction.py` | ~70 | Reed-Solomon encode/decode wrapping `reedsolo` |
| `stenography_MEASLES_encode.py` | ~930 | The encoder: photo → encoded mosaic |
| `stenography_MEASLES_decode.py` | ~6800 | The decoder: encoded mosaic → message |
| `main.md` | | AI agent spec: enough detail to rebuild from scratch |
| `human.md` | | This file — code structure walkthrough |
| `README.md` | | User-facing quick start |
| `COMMANDS.md` | | Copy-pasteable PowerShell commands |

---

## How the image is structured

```
┌────────────────────────────────────┐
│         BLACK BORDER (50px)        │
│  ┌──┐   ┌──┐   ┌──┐   ┌──┐       │
│  │WH│   │WH│   │WH│   │WH│  ...  │ ← outer ring = always white
│  └──┘   └──┘   └──┘   └──┘       │
│                                    │
│  ┌──┐   ┌──┐   ┌───┐  ┌──┐       │
│  │WH│   │AN│   │GRO│  │ D│  ...  │ ← AN=anchor, GRO=grown, D=data
│  └──┘   └──┘   └───┘  └──┘       │
│                                    │
│  ...                               │
└────────────────────────────────────┘
```

Each square is `square` pixels wide (default 40), with `gap`-pixel black spaces between them (default 16). Everything sits inside a `border`-pixel black border (default 50). The grid is `grid[row][col]` where row 0 is at the top of BMP y-space (visual bottom of the image).

---

## How encoding works

### 1. Build the mosaic

Each square takes its colour from the brightest pixel in that region of the original photo, then scales it to maximum brightness while keeping the hue. This makes the mosaic as bright as possible — better contrast against the black gaps, especially after printing. Squares that are still too close to pure black after brightening get filtered out. The outer ring is forced to pure white.

### 2. Mark anchors

The first cell of each contiguous usable run (≥2 cells) becomes an ANCHOR. Anchors are always exactly `square × square` pixels — they're the reference the decoder compares against to detect growth.

The entire outer ring is also forced to ANCHOR. This guarantees every row and column starts and ends with an anchor, even if the interior is all filtered.

### 3. Manchester encode

This is the core scheme. For each data cell in sequence:
- **bit = 0**: cell gets the SAME state as the previous cell
- **bit = 1**: cell gets the OPPOSITE state (NORMAL ↔ GROWN)

Anchors reset the chain to NORMAL. The encoder does two independent passes:
- **Horizontal**: row by row, left to right. `bit_idx` starts at 0.
- **Vertical**: column by column, top to bottom. `bit_idx` resets to 0.

Both passes encode the same 304 bits, cycling (`bit_idx % 304`) to fill all capacity.

### 4. Render with growth

A GROWN square is rendered bigger by `delta` pixels — but in the **crossed** direction:
- `HORIZONTAL_state = GROWN` → square is TALLER (height += delta)
- `VERTICAL_state = GROWN` → square is WIDER (width += delta)

This crossing means when scanning left-to-right, height differences pop out. When scanning top-to-bottom, width differences pop out.

---

## How decoding works

### BLIND mode — no GT metadata

For when you have the printed/photographed image but not the GTmeta.json file. You know the encoding parameters (square size, gap, delta, grid dimensions) but not which cells were filtered in the original.

1. **Enter params** — the decoder prompts for square, gap, delta, rows, cols in the terminal.

2. **4-corner picker + rectification** — same as SPRS: 5 clicks × 4 corners, then 4 border midpoint clicks for two-pass rectification (perspective warp + radial undistortion). Output: `decode_03_rectified.bmp`.

3. **Outer ring verification** — four passes: bottom row, top row, left col, right col. All outer ring cells pre-marked green. Click to toggle off any missing/damaged cells.

4. **Combined role marking + decode (H pass)** — interior rows shown bottom→top. Left-click cycles each cell through four states:

   | State | Colour | Bit behaviour |
   |---|---|---|
   | GROWN | Orange | Emits a bit; `prev_st = GROWN` |
   | NO_CHANGE | Light green | Emits a bit; `prev_st = NORMAL` |
   | ANCHOR | Dark green + ↑ ← | Resets `prev_st = NORMAL`; no bit |
   | OFF | Grey outline | Skipped; `prev_st` unchanged |

   Only GROWN and NO_CHANGE cells emit bits. OFF cells are skipped entirely — `prev_st` is left unchanged so the decode position never shifts on undecided cells. The live hex panel only advances as cells are explicitly decided. Previously completed rows remain visible as transparent overlays for context. Right-click advances.

5. **Combined role marking + decode (V pass)** — same window, same four-state cycle, now iterating columns. H-pass decisions remain visible as overlays.

6. **RS decode** — H and V bits decoded independently. Longer result wins.

### Automated pipeline (Perfect, Rotated, RS modes)

1. **Find the border** — scan inward from all four edges, fit lines to the black border, get the rotation angle.

2. **Find the corner** — locate the [0,0] white corner square by flood-filling near the inner top-left.

3. **Walk the grid** — BFS from the corner, stepping east and south. At each predicted position, flood-fill on a "level map" (every pixel reduced to an integer quantisation level). This gives colour-independent pixel counts.

4. **Measure states** — compare each square's pixel count to its nearest anchor:
   - Much smaller than anchor → NORMAL × NORMAL
   - Much larger → GROWN × GROWN
   - In between → one direction grew. Use width/height ratio (corrected for rotation) to decide which.

5. **Decode** — replay Manchester decoding, try RS decode on each 304-bit window. Try H and V channels independently at offset 0.

### Human-assisted SPRS mode

For printed-and-photographed images where automated detection struggles:

1. **4-corner picker** — click 5 cell centres at each corner (20 clicks total). A bilinear transform maps (row, col) → scan coordinates. Rainbow crosshairs confirm each click.

2. **Border midpoint pick + rectification** — click 4 border midpoints (top, bottom, left, right). Two-pass rectification: perspective warp then radial Brown-Conrady undistortion. Corner normalisation ensures no black border in output. Output: `decode_03_rectified.bmp`.

3. **Row-by-row H decode** — for each row: transparent square overlays (dark green=anchor, light green=normal, orange=grown). Left-click to toggle grown/normal. Previously completed rows remain visible as context. Right-click to advance. Live hex/ASCII decode updates after every click.

4. **Column-by-column V decode** — same for columns. Left-click cells that are WIDER than the anchor. Previously completed columns remain visible as context.

5. **RS decode** — H and V bits decoded independently.

---

## Data flow diagram

```
Message bytes (30)
    │
    ▼
RS encode → 304 bits
    │
    ▼
Manchester encode into grid[row][col]
    │  H pass: row by row, bit_idx from 0, cycling
    │  V pass: col by col, bit_idx resets to 0, cycling
    ▼
Render: GROWN cells get +delta pixels (crossed)
    │  H_state=GROWN → taller
    │  V_state=GROWN → wider
    ▼
encoded.bmp + GT.bmp + GTmeta.json
```

```
encoded.bmp + GTmeta.json
    │
    ▼
Quantise → level map (integer indices, colour-independent)
    │
    ▼
Border detect → corner find → BFS grid walk
    │
    ▼
matched[row][col] with pixel counts and blob bounds
    │
    ▼
Pixel-count classifier → GROWN/NORMAL states
    │
    ▼
Manchester decode → bits
    │  H bits: RS decode at offset 0
    │  V bits: RS decode at offset 0
    ▼
Best result → decoded message
```

---

## The three coordinate systems

This is where people get tripped up. There are three:

1. **Grid coordinates** — `(row, col)`. Used in `grid_GT` and `matched`. Row 0 = top of BMP y-space = visual bottom. Row increases downward in BMP space (upward visually).

2. **GT pixel coordinates** — `grid_GT[row][col]['top_x'/'top_y']`. In the original encoded image resolution (e.g. 5334 × 3630 px). Only valid for the original image.

3. **Scan pixel coordinates** — `matched[row][col]['cx'/'cy'/'bounds']`. In the scan image resolution (e.g. 3000 × 2042 px). All drawing and measurement on the scan image uses these.

**The critical rule**: never use GT pixel positions for anything on the scan image. GT provides structure (which cells are anchors vs data). Scan provides positions and measurements.

---

## Manchester encoding in detail

Here's a worked example:

```
Bits to encode:    1  0  1  1  0
Anchor state:      N
                   ↓
Cell 1 (bit=1):   G  (opposite of N → changed)
Cell 2 (bit=0):   G  (same as G → no change)
Cell 3 (bit=1):   N  (opposite of G → changed)
Cell 4 (bit=1):   G  (opposite of N → changed)
Cell 5 (bit=0):   G  (same as G → no change)
```

On decode, compare each cell to its predecessor:
```
N→G = different → bit 1 ✓
G→G = same      → bit 0 ✓
G→N = different → bit 1 ✓
N→G = different → bit 1 ✓
G→G = same      → bit 0 ✓
```

Anchors reset the chain to NORMAL. Filtered/GAP cells are skipped — no bit emitted, predecessor unchanged. In BLIND mode, OFF cells are also skipped with no effect on `prev_st`.

---

## RS codeword cycling

The 304-bit codeword cycles to fill all grid capacity:

```python
bit = bits[bit_idx % 304]
```

A typical grid has 800+ data cells per direction. The 304 bits repeat ~2.6 times. The decoder tries each 304-bit window: bits 0–303, 304–607, etc. Each window is a complete RS codeword that can independently decode the message.

---

## The two-stage classifier

**Stage 1** — compare pixel count to anchor reference. If `r = delta/sq`:
- Below `anchor × (1 + r/2)` → definitely NORMAL × NORMAL
- Above `anchor × (1 + r + r²/2)` → definitely GROWN × GROWN
- In between → exactly one direction grew, go to Stage 2

**Stage 2** — un-rotate the blob's width and height to grid-axis space. If taller than wide → HORIZONTAL grew (H uses height). If wider than tall → VERTICAL grew.

Stage 1 is scale-invariant (ratios cancel). Stage 2 uses a 2×delta signal (comparing width vs height), which is robust to noise.

---

## Function reference

### Encoder

| Function | What it does |
|---|---|
| `pad_image` | Expand image if too small for border + grid |
| `build_grid` | Create grid[row][col] with averaged colours |
| `_color_is_usable` | L1 distance filter for near-black/white |
| `filter_and_force_outer_ring` | Mark unusable cells, force outer ring white |
| `sync_usable_flags` | Propagate usable → directional, demote singletons |
| `mark_anchor_cells` | Set ANCHOR for outer ring + run starts, force NORMAL |
| `find_anchor_indices` | First cell of each contiguous usable run ≥ 2 |
| `manchester_encode_grid` | Differential Manchester encode: H then V (independent) |
| `render_gt` | Paint flat mosaic, no growth |
| `render_encoded` | Paint mosaic with crossed growth, clamped to border |
| `write_grayscale_debug` | Debug: greyscale luminance mosaic |
| `write_binarize_debug` | Debug: white=usable, black=filtered |
| `write_encoding_debug` | Debug: per-direction roles + bit dots |
| `make_meta` | Serialise grid + config to JSON |

### Decoder — automated

| Function | What it does |
|---|---|
| `load_gt_grid` | Reconstruct grid_GT from GTmeta JSON |
| `quantise_to_grey` | N-level grey quantisation of scan image |
| `build_level_map` | Integer level array for colour-independent flood-fill |
| `threshold_level_map` | Collapse near-black bridge pixels to level 0 |
| `detect_border_and_corner` | Border lines → rotation → corner square |
| `_flood_fill_level_match` | Level-map flood-fill within bounding box |
| `validate_corner` | Check corner square blob is plausible |
| `interactive_corner_picker` | Manual 5-click corner picker (RS mode) |
| `bfs_discover_grid` | Walk grid from corner, flood-fill each cell |
| `_fit_affine` | Fit affine transform from confirmed cell positions |
| `measure_states` | Two-stage pixel-count classifier |
| `extract_bits` | Differential Manchester decode from measured states |
| `_gt_bits` | Extract ground-truth bits for accuracy comparison |
| `bits_to_message` | Try RS decode on each 304-bit window |

### Decoder — SPRS human-assisted

| Function | What it does |
|---|---|
| `sprs_four_corner_picker` | Human 4-corner bilinear transform (5 clicks × 4 corners) |
| `pick_border_midpoints` | 4-click border midpoint picker with line guides |
| `build_rectified_image` | Two-pass rectification: perspective warp + radial undistortion |
| `run_midpoint_pick_and_rectify` | Orchestrates midpoint pick → rectify → write debug BMP |
| `sprs_human_horizontal_decode` | Row-by-row H bit extraction with transparent square overlays |
| `sprs_human_vertical_decode` | Column-by-column V bit extraction with transparent square overlays |

### Decoder — BLIND human-assisted

| Function | What it does |
|---|---|
| `blind_prompt_params` | Prompt user for encoding parameters (square, gap, delta, rows, cols) |
| `blind_build_default_grid` | Synthetic grid_GT where every interior cell is usable |
| `blind_outer_ring_picker` | Outer ring anchor verification (4 passes) |
| `blind_combined_role_and_grown_picker` | Combined H+V role marking and grown-cell picking |
| `blind_build_grid_from_roles` | Build grid_GT from outer ring + interior role picks |
| `_build_display_image_from_level_map` | Convert level map to displayable RGB array |

---

## Level map: why it matters

The level map is the key innovation that makes flood-fill colour-independent. Instead of comparing RGB565 pixel values with a tolerance, every pixel is reduced to a single integer (0..N-1). The flood-fill expands by exact integer match.

This means a white square and a dark red square of the same physical size produce the same pixel count. No tolerance tuning needed. The earlier approach used `--tolerance` and `--flood_tolerance` which were colour-dependent and required manual adjustment.

---

## BLIND decode: why OFF skips instead of emits

In BLIND mode, cells start as OFF (undecided). If OFF were treated as NORMAL, every undecided cell would emit a 0-bit and advance `prev_st`. The total bit count for a row would be fixed at the start (all non-anchor cells), and every click to GROWN or ANCHOR would reshuffle the downstream bits, causing the live hex panel to jump to a different codeword position on every click.

By skipping OFF entirely — no bit, `prev_st` unchanged — the bit stream only grows as the user decides each cell. The hex panel fills in cleanly from left to right as the row is worked through.

---

## Comment rules

The codebase follows three rules:
- **Rule 1**: Names explain *what* — function and variable names are descriptive
- **Rule 2**: Code explains *how* — the implementation is the documentation
- **Rule 3**: Comments explain *why* — only add comments when the reason isn't obvious