# decode.ps1
# Convenience wrapper for the MEASLES decoder.
# Set $MODE and edit image paths, then run:
#   .\.venv\Scripts\Activate.ps1
#   .\decode.ps1

# ---- Choose mode: Perfect | Rotated | RS | SPRS ----
$MODE = "Perfect"

# ---- File paths (edit to match your encoded image) ----
$IMAGE      = "IMAGE\me_working_2013_EN.bmp"   # for Perfect / Rotated / RS
# $IMAGE    = "IMAGE\scan.bmp"                  # for SPRS (scanned/photographed print)
$GT         = "IMAGE\me_working_2013_GT.bmp"
$GTMETA     = "IMAGE\me_working_2013_GTmeta.json"
$MESSAGE    = ".\decoded_message.txt"
$DEBUG_PATH = "DEBUG_DEC_OUTPUTS\"

# ---- Detection parameters ----
$TOLERANCE   = 6
$QUANT_LEVEL = 8    # default 8 (aligns with stronger black filter); try 12 or 16 if border detection fails

$env:STENO_DEBUG = '1'

& ".\.venv\Scripts\python.exe" stenography_MEASLES_decode.py `
    --mode            $MODE `
    --message         $MESSAGE `
    --image           $IMAGE `
    --GT              $GT `
    --GTmeta          $GTMETA `
    --tolerance       $TOLERANCE `
    --quant_level     $QUANT_LEVEL `
    --debug_file_path $DEBUG_PATH
