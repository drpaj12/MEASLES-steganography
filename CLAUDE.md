# MEASLES Steganography — Agent Context

## Project Overview
MEASLES (Mosaic Encoding And Steganographic Layer Encoding System) is a printed-image
steganography system. A short message (≤30 bytes, e.g. a tinyURL) is encoded into the
colour variation of a mosaic-tile photo print using differential Manchester coding and
Reed-Solomon error correction, then decoded from a photo of the print.

## Critical Platform Constraint
**Windows PowerShell only.** There are no bash/Linux scripts. All helper scripts are
`.ps1` and all Python is invoked via `.\.venv\Scripts\python.exe`.

## Repository Layout
```
MEASLES_SDD\
  stenography_MEASLES_encode.py   encoder — single white-border path
  stenography_MEASLES_decode.py   decoder — BFS white-corner pipeline
  error_correction.py             Reed-Solomon helpers
  image_bmp.py                    16-bit RGB565 BMP utilities
  requirements.txt                Python dependencies
  tinyurl_message.txt             Example 30-byte input message
  main.md                         FULL technical specification (primary reference)
  README.md                       User-facing documentation
  COMMANDS.md                     Copy-paste PowerShell command reference
  IMAGE\                          Source BMP images go here
  DEBUG_ENC_OUTPUTS\              Encoder debug images written here
  DEBUG_DEC_OUTPUTS\              Decoder debug images written here
  .specify\                       Spec Kit SDD scaffolding
  .github\prompts\                Spec Kit slash-command prompts
```

## Primary Reference
Always read `main.md` first — it is the authoritative technical specification and
takes precedence over any conflicting information in other files.

## Encoding Pipeline (summary)
1. Load 16-bit RGB565 BMP source image
2. Detect mosaic grid (square size, gap, border)
3. Filter unusable squares (too dark / too white)
4. Force outer ring to pure white (guarantees anchor detection)
5. Sync usable flags → horizontal / vertical Manchester runs
6. Encode message with Reed-Solomon → 304 bits
7. Apply differential Manchester encoding (GROWN / NORMAL states)
8. Write GT (ground truth), GTmeta (JSON), encoded BMP

## Decoding Pipeline (summary, 10 steps)
1. Load GTmeta → reconstruct GT grid
2. Read encoded/scanned image
3. Greyscale debug image
4. Quantize at 8 levels (4–32) — use --quant_level to tune
5. Border detection + BFS seed at white outer-ring corner [0,0]
6. BFS grid discovery with rotation-corrected step vectors
7. Pre-state debug images (H + V)
8. Measure GROWN/NORMAL states via edge-offset comparison
9. Post-state debug images with bit-dot overlays
10. Manchester decode → RS decode → write message

## Decode Modes
All four modes (Perfect / Rotated / RS / SPRS) use identical code paths.
SPRS = print → photograph → GIMP crop → BMP decode.

## Key Parameters
| Parameter     | Typical value | Notes                              |
|---------------|---------------|------------------------------------|
| --square      | 40            | Cell size in pixels                |
| --gap         | 16            | Gap between cells                  |
| --border      | 50            | White border width                 |
| --delta       | 3             | GROWN state pixel offset           |
| --bg_tolerance| 6             | Flood-fill stop threshold          |
| --quant_level | 16            | Quantisation levels for decode     |

## Constitution
See `.specify/memory/constitution.md` for non-negotiable project principles.
