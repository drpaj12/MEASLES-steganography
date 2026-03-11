# encode.ps1
# Convenience wrapper for the MEASLES encoder.
# Edit the variables below then run:
#   .\.venv\Scripts\Activate.ps1
#   .\encode.ps1

# ---- Edit these ----
$MESSAGE    = ".\tinyurl_message.txt"
$IMAGE      = "IMAGE\me_working_2013.bmp"
$GT         = "IMAGE\me_working_2013_GT.bmp"
$GTMETA     = "IMAGE\me_working_2013_GTmeta.json"
$ENCODED    = "IMAGE\me_working_2013_EN.bmp"
$DEBUG_PATH = "DEBUG_ENC_OUTPUTS\"

# ---- Encoding parameters ----
$SQUARE       = 40
$GAP          = 16
$BORDER       = 50
$DELTA        = 3
$BG_TOLERANCE = 6

& ".\.venv\Scripts\python.exe" stenography_MEASLES_encode.py `
    --message         $MESSAGE `
    --image           $IMAGE `
    --square          $SQUARE `
    --gap             $GAP `
    --border          $BORDER `
    --delta           $DELTA `
    --bg_tolerance    $BG_TOLERANCE `
    --GT              $GT `
    --GTmeta          $GTMETA `
    --encoded_bmp     $ENCODED `
    --debug_file_path $DEBUG_PATH
