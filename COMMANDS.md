# MEASLES Commands Reference
# Manchester-Encoded Artistic Steganography with Local Edge Structure
# Single encoding path — white outer ring always applied.

## Encode

```powershell
cd 'n:\My Drive\TEACHING\ECE384\PYTHON_DEV\MEASLES_SDD'
.\.venv\Scripts\Activate.ps1
& 'n:\My Drive\TEACHING\ECE384\PYTHON_DEV\MEASLES_SDD\.venv\Scripts\python.exe' stenography_MEASLES_encode.py `
    --message      '.\tinyurl_message.txt' `
    --image        'IMAGE\sticker.bmp' `
    --square       15 `
    --gap          7 `
    --border       10 `
    --delta        3 `
    --bg_tolerance 5 `
    --GT           'IMAGE\sticker_GT.bmp' `
    --GTmeta       'IMAGE\sticker_GTmeta.json' `
    --encoded_bmp  'IMAGE\sticker_EN.bmp' `
    --debug_file_path 'DEBUG_ENC_OUTPUTS\'
```

---

## Decode — Perfect (digital copy)

```powershell
& python stenography_MEASLES_decode.py `
    --mode         Perfect `
    --message      '.\decoded_message.txt' `
    --image        'IMAGE\sticker_EN.bmp' `
    --GT           'IMAGE\sticker_GT.bmp' `
    --GTmeta       'IMAGE\sticker_GTmeta.json' `
    --quant_level  8 `
    --debug_file_path 'DEBUG_DEC_OUTPUTS\'
```

---

## Decode — Rotated (≤5° rotation)

```powershell
& python stenography_MEASLES_decode.py `
    --mode         Rotated `
    --message      '.\decoded_message.txt' `
    --image        'IMAGE\sticker_EN_rot.bmp' `
    --GT           'IMAGE\sticker_GT.bmp' `
    --GTmeta       'IMAGE\sticker_GTmeta.json' `
    --quant_level  8 `
    --debug_file_path 'DEBUG_DEC_OUTPUTS\'
```

---

## Decode — RS (Rotated + Scaled)

```powershell
& python stenography_MEASLES_decode.py `
    --mode         RS `
    --message      '.\decoded_message.txt' `
    --image        'IMAGE\sticker_EN_rot_scale.bmp' `
    --GT           'IMAGE\sticker_GT.bmp' `
    --GTmeta       'IMAGE\sticker_GTmeta.json' `
    --quant_level  8 `
    --interactive `
    --debug_file_path 'DEBUG_DEC_OUTPUTS\'
```

---

## Decode — SPRS Human-Assisted (printed → photographed)

```powershell
& python stenography_MEASLES_decode.py `
    --mode         SPRS `
    --message      '.\decoded_message.txt' `
    --image        'IMAGE\scan.bmp' `
    --GT           'IMAGE\sticker_GT.bmp' `
    --GTmeta       'IMAGE\sticker_GTmeta.json' `
    --quant_level  8 `
    --interactive `
    --debug_file_path 'DEBUG_SPRS_OUTPUTS\'
```

### SPRS workflow

**Step 1 — 4-corner picker (5 clicks × 4 corners):**

Click 5 cell centres at each corner in this order:

| Corner | Colour | Click sequence |
|---|---|---|
| TOP-LEFT | RED | corner, right, right, down, down |
| TOP-RIGHT | GREEN | corner, left, left, down, down |
| BOTTOM-RIGHT | BLUE | corner, left, left, up, up |
| BOTTOM-LEFT | YELLOW | corner, right, right, up, up |

Rainbow crosshairs confirm each click. A bilinear perspective transform is
built from the 20 points.

**Step 1b — Border midpoint pick + rectification:**

Click the centre of the anchor square at each of the 4 border midpoints:
top edge → bottom edge → left edge → right edge.

The decoder performs two-pass rectification:
- Pass 1 — perspective correction (bilinear warp from corner picks)
- Pass 2 — radial barrel undistortion (Brown-Conrady k1, solved from
  midpoint offsets), normalised so image corners are preserved.

Output: `decode_03_rectified.bmp`. Verify this looks straight and complete
before continuing.

**Step 2 — Row-by-row horizontal decode:**

Each row opens as a zoomed strip. Cells are transparent squares:
- Dark green = ANCHOR (reference square — do not click)
- Light green = normal (not grown)
- Orange = GROWN (taller than anchor)

Left-click any square that is TALLER than the ANCHOR in that row.
Click again to toggle it back to normal. Previously completed rows remain
visible as faint context overlays. Right-click to finish the row and advance.

Controls:

| Input | Action |
|---|---|
| Left-click | Toggle cell GROWN / normal |
| Right-click | Finish row, advance to next |
| Scroll / toolbar | Pan along the row |
| EXIT (red) | Stop decoding entirely |
| SKIP (blue/red) | Skip to next codeword boundary (RED→BLU or BLU→RED) |
| RE-PICK (green) | Restart from corner picking |
| →VERT (cyan) | Skip remaining H rows, jump to vertical decode |

Rows process bottom→top (GT row 0 = bottom of image). The live hex + ASCII
panel updates after every click.

**Step 3 — Column-by-column vertical decode:**

Same as Step 2 but for columns. Left-click squares that are WIDER than the
anchor. Columns process left→right; within each column, cells run bottom→top.

Controls:

| Input | Action |
|---|---|
| Left-click | Toggle cell GROWN / normal |
| Right-click | Finish column, advance to next |
| Scroll / toolbar | Pan up/down along the column |
| EXIT (red) | Stop decoding entirely |
| SKIP (blue/red) | Skip to next codeword boundary |
| RE-PICK (green) | Restart from corner picking |

**Step 4 — RS decode:**

Automatic. H and V bit streams are independently Reed-Solomon decoded.
Results printed to terminal and written to `.\decoded_message.txt`.

---

## Decode — BLIND (no GT metadata)

```powershell
& python stenography_MEASLES_decode.py `
    --mode         BLIND `
    --message      '.\decoded_message.txt' `
    --image        'IMAGE\scan.bmp' `
    --quant_level  8 `
    --debug_file_path 'DEBUG_BLIND_OUTPUTS\'
```

No `--GT` or `--GTmeta` required.

### BLIND workflow

**Step 0 — Terminal prompts:**

Enter encoding parameters when prompted. Press Enter to accept the default.

| Parameter | Default |
|---|---|
| Square size (px) | 40 |
| Gap (px) | 16 |
| Delta (px) | 3 |
| Grid rows | — |
| Grid cols | — |

If you do not know rows/cols, count squares along the top edge (cols) and
left edge (rows) in the printed image.

**Step 1 — 4-corner picker + rectification:**

Same as SPRS Steps 1 and 1b above.

**Step 2 — Outer ring verification:**

All outer ring cells are pre-marked green (anchor). Left-click to toggle off
any cells that are missing or visibly damaged in the scan. Four passes:
bottom row, top row, left col, right col. Right-click to advance each pass.

**Step 3 — Combined role marking + grown cell picking (H pass, rows bottom→top):**

Interior cells are shown as transparent squares. Left-click cycles each cell
through four states:

| Click | State | Colour | Bit behaviour |
|---|---|---|---|
| 1st | GROWN | Orange | Emits bit relative to prev state; prev_state = GROWN |
| 2nd | NO CHANGE | Light green | Emits bit relative to prev state; prev_state = NORMAL |
| 3rd | ANCHOR | Dark green + ↑ ← | Resets prev_state = NORMAL; no bit emitted |
| 4th | OFF | Grey outline | Skipped entirely; prev_state unchanged |

Key rules:
- Only GROWN and NO CHANGE cells emit bits. OFF cells are skipped with no
  effect on prev_state, so the decode position does not shift.
- ANCHOR resets the Manchester reference in both the H and V directions.
  The ↑ arrow marks the V reference reset; the ← arrow marks the H reset.
- Cell states set during the H pass carry forward into the V pass.
- The live hex + ASCII panel updates after every click and reflects only
  the decided cells — it only advances as you explicitly decide each cell.

Right-click to finish a row. EXIT to cancel. →VERT to jump to V pass early.

**Step 4 — Combined role marking + grown cell picking (V pass, cols left→right):**

Same window and same four-state cycle, now iterating columns. All H-pass
decisions remain visible as faint context overlays on the full image.

**Step 5 — RS decode:**

Same as SPRS Step 4. H and V bits decoded independently; longer result wins.

---

## Notes

- `--quant_level 8` works for most images. Try 16 or 24 if grid detection
  struggles (e.g. `decode_03_quant_08_thresh.bmp` shows grey bridges).
- `--interactive` enables manual corner picking (RS/SPRS) and human-assisted
  decode (SPRS). BLIND mode is always interactive.
- `--tolerance` and `--flood_tolerance` are accepted but no longer used.
- First checks after a failed automated decode:
  - `decode_05_border_corner.bmp` — correct corner identified?
  - `decode_03_quant_NN_thresh.bmp` — clean black gaps between squares?
  - `decode_08_states.bmp` — coherent colour patches per cell?
- In SPRS/BLIND mode the hex panel will not advance if cells are left as OFF.
  Mark each cell GROWN or NO CHANGE to populate the decode stream.