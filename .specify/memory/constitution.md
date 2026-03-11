# MEASLES Project Constitution

*Version 1.0 — established at project inception*

---

## Article 1 — Platform

1.1 All scripts MUST be PowerShell (`.ps1`). No bash, no WSL, no Linux paths.

1.2 Python is always invoked as `.\.venv\Scripts\python.exe` from the project root.
    Never use a bare `python` or `python3` call.

1.3 Virtual environments MUST be created with `python -m venv .venv` and activated
    before any pip install or script execution.

---

## Article 2 — Image Format

2.1 All BMP images used by the encoder and decoder MUST be **16-bit RGB565** format.

2.2 The outer ring (row 0, last row, col 0, last col) of every encoded image MUST be
    forced to pure white (0xFFFF) with `usable=True`. This is non-negotiable and
    ensures reliable BFS anchor detection.

2.3 There is ONE encoding path. The dual-path encoder (standard + white-variant) has
    been removed. All outputs carry the white outer ring.

---

## Article 3 — Error Correction

3.1 All messages MUST be encoded with Reed-Solomon using:
    - MESSAGE_SIZE   = 30 bytes
    - RS_ERROR_BYTES =  8 bytes
    - Encoded block  = 38 bytes = 304 bits

3.2 The reedsolo library is the only permitted RS implementation.

---

## Article 4 — Code Quality

4.1 Every Python module MUST pass `python -m py_compile` with zero errors before
    being committed or distributed.

4.2 Debug output file paths MUST use the `--debug_file_path` argument; hard-coded
    paths are prohibited.

4.3 All numeric magic constants (DELTA, BG_TOLERANCE, BORDER_WIDTH, etc.) MUST be
    exposed as command-line arguments with documented defaults.

---

## Article 5 — Specification Primacy

5.1 `main.md` is the authoritative technical specification. When code and spec
    disagree, the spec wins and the code must be updated.

5.2 `COMMANDS.md` contains the canonical copy-paste commands. Any new encoder or
    decoder argument MUST be reflected in COMMANDS.md before release.

5.3 Specifications in `.specify/specs/` evolve alongside code. Outdated specs MUST
    be updated, not ignored.

---

## Article 6 — Testing

6.1 After any encoder change, run the Perfect-mode decode on the output image and
    verify the recovered message matches the input before committing.

6.2 If the decoded message accuracy falls below 90% in Perfect mode, the change is
    not releasable.

---

## Article 7 — Amendment Process

7.1 Changes to this constitution require explicit documentation of the rationale.

7.2 Backwards compatibility of the GTmeta JSON schema must be assessed for any
    encoder change.
