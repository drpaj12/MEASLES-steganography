# MEASLES Steganography

**Author:** Peter Jamieson  
**Date:** February 2026

Encode and decode a text message inside a 16-bit **R5G6B5** BMP image using
Manchester-Encoded Artistic Steganography with Local Edge Structure (MEASLES).

The encoded image looks like a coloured mosaic of the original photograph.
The hidden message survives printing, photographing, and moderate
rotation/scaling.

## Citation

If you use this work, please cite:

@article{jamieson2026measles,
  author    = {Jamieson, Peter},
  title     = {MMEASLES: Manchester-Encoded Artistic Steganography with Local Edge Structure for Print–Scan Steganography and an AI-Assisted Engineering Case Study},
  journal   = {TBD},
  year      = {2026},
  note      = {Software available at
               \url{https://github.com/drpaj12/MEASLES-steganography}}
}

---

## Architecture

```
               ┌─────────────────┐
  message.txt →│  ENCODER        │→ encoded.bmp, GT.bmp, GTmeta.json
  source.bmp  →│  (single path)  │→ debug images + log
               └─────────────────┘

               ┌─────────────────┐
  encoded.bmp →│  DECODER        │→ decoded_message.txt
  GT.bmp      →│  (auto or human)│→ debug images + log
  GTmeta.json →│                 │
               └─────────────────┘
```

### Encoding

A 30-byte message is Reed-Solomon encoded to 38 bytes (304 bits). Bits are
hidden in a grid of coloured squares overlaid on the photograph. Each square
can grow right (horizontal bit) and/or down (vertical bit) by `--delta`
pixels. The outer ring of squares is always pure white.

Bits use **differential Manchester coding**: bit=1 when a cell's state
(GROWN/NORMAL) differs from its predecessor; bit=0 when it matches. The
first cell of each usable run is an ANCHOR (always NORMAL) and resets the
reference state without consuming a bit.

### Decoding — Automated Pipeline

1. Quantise input to N grey levels → build integer level map.
2. Detect black border (Theil-Sen fit) → locate [0,0] white corner.
3. BFS grid discovery with self-calibrating affine transform.
4. Measure GROWN/NORMAL via two-stage pixel-count classifier.
5. Differential Manchester decode → RS error correction → message.

### Decoding — SPRS Human-Assisted (`--mode SPRS --interactive`)

For physically printed+photographed images where automated detection
struggles. GT metadata (`--GT`, `--GTmeta`) is still required.

**Step 1 — 4-corner picker:**  
User clicks 5 cell centres at each of the 4 image corners (20 clicks total).
A bilinear perspective transform maps every (row, col) to scan coordinates.
Rainbow-coloured crosshairs confirm each click in order.

**Step 1b — Border midpoint pick + rectification:**  
User clicks the centre of the anchor square at each border midpoint
(top, bottom, left, right). The decoder builds a two-pass rectified image:
- Pass 1 — perspective (bilinear warp using the corner picks)
- Pass 2 — radial Brown-Conrady undistortion (k1 solved from midpoint offsets),
  normalised so the image corners are preserved (no black border).  
Output: `decode_03_rectified.bmp`.

**Step 2 — Row-by-row horizontal decode:**  
Each row opens a zoomed strip. All cells are shown as transparent squares
(dark green = ANCHOR, light green = normal, orange = grown). Left-click a cell
to toggle it GROWN (orange) or back to normal. Previously decided rows remain
visible as context overlays. Right-click to finish the row. Live Manchester +
RS hex/ASCII decode updates after every click.

**Step 3 — Column-by-column vertical decode:**  
Same as Step 2 but for columns. Left-click cells that are WIDER than the
anchor. Previously decided columns remain visible as overlays.

**Step 4 — RS decode:**  
H and V bit streams are independently Reed-Solomon decoded. The longer
successful decode wins.

### Decoding — BLIND Human-Assisted (`--mode BLIND`)

For printed+photographed images where no GT metadata is available.

**Step 0 — Terminal prompts:**  
Enter encoding parameters (square, gap, delta, rows, cols) or press Enter
for defaults.

**Step 1 — 4-corner picker + rectification:**  
Same as SPRS Steps 1 and 1b above.

**Step 2 — Outer ring verification:**  
All outer ring cells are pre-marked green (anchor). User toggles off any
that are missing or damaged. Four passes: bottom row, top row, left col,
right col. Right-click to advance.

**Step 3 — Combined role marking + grown cell picking (H pass):**  
Interior rows are shown bottom→top. Each cell is a transparent square.
Left-click cycles through four states:

| State | Colour | Meaning |
|---|---|---|
| GROWN | Orange | Cell grew taller (H) / wider (V) |
| NO CHANGE | Light green | Cell did not grow |
| ANCHOR | Dark green + ↑ ← arrows | Resets Manchester reference in both H and V |
| OFF | Grey outline | Skip this cell (no bit emitted, reference unchanged) |

Only GROWN and NO CHANGE cells emit bits. OFF cells are skipped entirely —
the reference state is held until the next decided cell. ANCHOR resets
`prev_state` to NORMAL without emitting a bit. Cell states carry from the
H pass into the V pass automatically.

A live hex + ASCII decode panel updates after every click, showing the
RS codeword stream assembled from only the decided cells so far. The decode
position does not jump on each click — it only advances as cells are
explicitly decided.

**Step 4 — Combined role marking + grown cell picking (V pass):**  
Same window, now iterating columns left→right. All H-pass decisions remain
visible as faint overlays.

**Step 5 — RS decode:**  
Same as SPRS Step 4.

---

## Detection: Level Map

All grid detection uses a **quantisation level map** — an integer array
where each pixel stores its quantisation index (0..N-1). Level 0 = black
(gap/background).

This replaces earlier approaches (bg_tolerance, flood_tolerance,
colour-match flood-fill) because exact integer comparison is
colour-independent: the same physical square size yields the same pixel
count regardless of its RGB colour.

---

## Quick Start

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### Encode

```powershell
python stenography_MEASLES_encode.py `
    --message '.\tinyurl_message.txt' `
    --image 'IMAGE\me_working_2013.bmp' `
    --square 40 --gap 20 --border 50 --delta 8 --bg_tolerance 6 `
    --GT 'IMAGE\me_working_2013_GT.bmp' `
    --GTmeta 'IMAGE\me_working_2013_GTmeta.json' `
    --encoded_bmp 'IMAGE\me_working_2013_EN.bmp' `
    --debug_file_path 'DEBUG_ENC_OUTPUTS\'
```

### Decode

```powershell
python stenography_MEASLES_decode.py `
    --mode Perfect `
    --message '.\decoded_message.txt' `
    --image 'IMAGE\me_working_2013_EN.bmp' `
    --GT 'IMAGE\me_working_2013_GT.bmp' `
    --GTmeta 'IMAGE\me_working_2013_GTmeta.json' `
    --quant_level 8 `
    --debug_file_path 'DEBUG_DEC_OUTPUTS\'
```

---

## Encode Arguments

| Argument | Description | Default |
|---|---|---|
| `--message` | ASCII text file with message to encode | **Required** |
| `--image` | 16-bit RGB565 BMP source image | **Required** |
| `--GT` | Output ground-truth BMP (outer ring white, no growth) | **Required** |
| `--GTmeta` | Output ground-truth metadata JSON | **Required** |
| `--encoded_bmp` | Output encoded BMP with growth applied | **Required** |
| `--square` | Square size in pixels | 40 |
| `--gap` | Gap between squares in pixels | 16 |
| `--border` | Black border width in pixels | 50 |
| `--delta` | Growth amount in pixels | 3 |
| `--bg_tolerance` | Near-black threshold for colour filtering | 6 |
| `--debug_file_path` | Directory for debug output files | `DEBUG_ENC_OUTPUTS\` |

## Decode Arguments

| Argument | Description | Default |
|---|---|---|
| `--mode` | `Perfect` / `Rotated` / `RS` / `SPRS` / `BLIND` | **Required** |
| `--message` | Output text file for decoded message | **Required** |
| `--image` | Encoded BMP to decode | **Required** |
| `--GT` | Ground-truth BMP (not needed for BLIND) | — |
| `--GTmeta` | Ground-truth metadata JSON (not needed for BLIND) | — |
| `--quant_level` | Grey quantisation steps for grid detection | 8 |
| `--interactive` | Enable manual corner picker / human-assisted decode | off |
| `--debug_file_path` | Directory for debug output files | `DEBUG_DEC_OUTPUTS\` |

Legacy flags (accepted but unused): `--tolerance`, `--flood_tolerance`.

---

## Decode Modes

| Mode | Typical source | GT needed |
|---|---|---|
| `Perfect` | Direct digital copy of encoded BMP | Yes |
| `Rotated` | Encoded BMP rotated ≤5° | Yes |
| `RS` | Rotated + scaled (still ≥ 2000×2000 px) | Yes |
| `SPRS` | Printed → photographed → cropped → saved as BMP | Yes |
| `BLIND` | Printed → photographed, no GT available | No |

With `--interactive`:
- **RS mode**: Launches 5-click corner picker if auto-detection fails.
- **SPRS mode**: Launches full human-assisted decode (Steps 1–4 above).
- **BLIND mode**: Always fully interactive (no automated path).

---

## Debug Output Files

| File | Description |
|---|---|
| `decode_01_gt_log.txt` | GT grid structure dump |
| `decode_02_grayscale.bmp` | Greyscale of input image |
| `decode_03_quant_NN.bmp` | Raw quantised image |
| `decode_03_quant_NN_thresh.bmp` | Thresholded detection image |
| `decode_03_rectified.bmp` | De-warped image after midpoint rectification |
| `decode_04_encoding.bmp` | H debug from measured decode states |
| `decode_04v_encoding.bmp` | V debug from measured decode states |
| `decode_05_border_corner.bmp` | Border + corner square overlay |
| `decode_07h_grid.bmp` | H grid roles after BFS |
| `decode_07v_grid.bmp` | V grid roles after BFS |
| `decode_08_states.bmp` | Per-cell (H,V) state pixel footprints |
| `decode_08_grid_dump.txt` | Per-cell alignment diagnostics |
| `decode_09h_grid.bmp` | H grid roles after measurement |
| `decode_09v_grid.bmp` | V grid roles after measurement |
| `decode_meta.json` | Accuracy + decoded message |
| `debug_decode_log.txt` | Full step-by-step log |

### Encoder debug colour key (`encode_04_encoding.bmp`)

| Colour | Meaning |
|---|---|
| Green | ANCHOR square (sets reference state, no bit consumed) |
| Black | FILTERED square (colour too close to black or isolated) |
| Red | GROWN data square (larger by delta pixels) |
| Yellow | NORMAL data square (base size) |
| White dot | Encoded bit = 0 (no state transition) |
| Black dot | Encoded bit = 1 (state transition) |

### Decoder state debug (`decode_08_states.bmp`)

| Colour | (H, V) state |
|---|---|
| Red | (NORMAL, NORMAL) |
| Yellow | (GROWN, GROWN) |
| Blue | (NORMAL, GROWN) |
| Green | (GROWN, NORMAL) |
| Black | Filtered / no data |

### Interactive cell overlay colour key (SPRS + BLIND)

| Colour | State | Meaning |
|---|---|---|
| Dark green fill | ANCHOR | Resets Manchester reference; no bit |
| Orange fill | GROWN | Cell grew (taller for H, wider for V) |
| Light green fill | NO CHANGE / normal | Cell did not grow |
| Grey outline only | OFF (BLIND) | Not yet decided; skipped |

---

## Files

| File | Description |
|---|---|
| `stenography_MEASLES_encode.py` | Encoder script |
| `stenography_MEASLES_decode.py` | Decoder script |
| `error_correction.py` | Reed-Solomon encode/decode helpers |
| `image_bmp.py` | 16-bit RGB565 BMP read/write utilities |
| `tinyurl_message.txt` | Example input message |
| `requirements.txt` | Python dependencies |
| `README.md` | This file |
| `COMMANDS.md` | Copy-pasteable PowerShell commands |

---

## Troubleshooting

1. **Check `decode_05_border_corner.bmp`** — Is the white corner square correctly
   identified? If not, all downstream steps fail. Use `--interactive`.
2. **Check `decode_03_quant_08_thresh.bmp`** — Are gaps cleanly black between all
   squares? Grey bridge pixels cause flood-fill leaking. Try `--quant_level 16`.
3. **Check `decode_08_states.bmp`** — Do the flood-fill footprints look right?
   Uniform red/yellow/blue/green patches = good. Fragmented = bad threshold.
4. **SPRS/BLIND images**: The hex panel only advances as you decide cells — if it
   is not moving, make sure you are marking cells GROWN or NO CHANGE, not OFF.
5. **BLIND mode**: If you don't know the grid dimensions, count the squares along
   the top row (cols) and left column (rows) in the printed image.
6. **Rectification**: If the image border disappears after rectification, the
   radial correction is being over-applied. Check that border midpoint clicks
   land on the outermost anchor squares, not inside them.

---

## Comment Rules

Code comments follow three rules:

- **Rule 1:** Names explain *What*
- **Rule 2:** Code explains *How*
- **Rule 3:** Comments explain *Why*