# Task Breakdown: [FEATURE NAME]

**Branch:** `[NNN-feature-slug]`
**Plan:** `.specify/specs/[NNN-feature-slug]/plan.md`
**Date:** [YYYY-MM-DD]

> Legend: `[P]` = can run in parallel with adjacent `[P]` tasks

---

## Phase 1 — Setup & Validation

### Task 1.1: Verify environment
- **File(s):** `requirements.txt`, `.venv\`
- **Action:** Run `setup_venv.ps1`; confirm `py_compile` passes on all `.py` files
- **Done when:** No errors printed

### Task 1.2: Baseline round-trip test
- **File(s):** `IMAGE\`, `DEBUG_ENC_OUTPUTS\`, `DEBUG_DEC_OUTPUTS\`
- **Action:** Run `encode.ps1` then `decode.ps1` (Perfect mode)
- **Done when:** Decoded message matches `tinyurl_message.txt`

---

## Phase 2 — Implementation  *(ordered by dependency)*

### Task 2.1 [P]: [Task title]
- **User Story:** US-0X
- **File(s):** `[filename.py]`, lines ~[N]–[M]
- **Action:** [what to do]
- **Done when:** [acceptance condition]

### Task 2.2 [P]: [Task title]
- **User Story:** US-0X
- **File(s):** `[filename.py]`
- **Action:** [what to do]
- **Done when:** [acceptance condition]

### Task 2.3: [Task title — depends on 2.1 + 2.2]
- **User Story:** US-0X
- **File(s):** `[filename.py]`
- **Action:** [what to do]
- **Done when:** [acceptance condition]

---

## Phase 3 — Documentation

### Task 3.1: Update main.md
- **File(s):** `main.md`
- **Action:** Reflect any pipeline or parameter changes
- **Done when:** Spec matches implementation

### Task 3.2: Update COMMANDS.md
- **File(s):** `COMMANDS.md`
- **Action:** Add/update any new CLI arguments
- **Done when:** All arguments documented with examples

---

## Phase 4 — Validation Checkpoint

### Task 4.1: Full round-trip regression
- **Action:** Encode then decode (Perfect, Rotated, RS modes)
- **Done when:** All three modes recover the correct message

### Task 4.2: py_compile all files
- **Action:** `python -m py_compile stenography_MEASLES_encode.py stenography_MEASLES_decode.py error_correction.py image_bmp.py`
- **Done when:** Zero errors

---

## Summary

| Phase | Tasks | Parallel possible? |
|-------|-------|--------------------|
| 1     | 2     | No                 |
| 2     | [N]   | Yes (marked [P])   |
| 3     | 2     | Yes                |
| 4     | 2     | No                 |
