# Implementation Plan: [FEATURE NAME]

**Branch:** `[NNN-feature-slug]`
**Spec:** `.specify/specs/[NNN-feature-slug]/spec.md`
**Date:** [YYYY-MM-DD]

---

## 1. Constitution Check

> *Every plan must be grounded in the project constitution. Flag any deviations.*

| Article | Check                                              | Status |
|---------|----------------------------------------------------|--------|
| Art. 1  | PowerShell only, `.venv` Python                    | ✅ / ❌ |
| Art. 2  | 16-bit RGB565, white outer ring enforced           | ✅ / ❌ |
| Art. 3  | RS 30+8 bytes, reedsolo library                    | ✅ / ❌ |
| Art. 4  | py_compile passes, CLI args for all constants      | ✅ / ❌ |
| Art. 5  | main.md and COMMANDS.md will be updated            | ✅ / ❌ |
| Art. 6  | Perfect-mode round-trip test planned               | ✅ / ❌ |

**Constitution Deviation Justification** *(fill ONLY if any check is ❌)*:
[justification]

---

## 2. Technical Architecture

### 2.1 Components Affected

| Component                          | Change Type      | Notes                  |
|------------------------------------|------------------|------------------------|
| stenography_MEASLES_encode.py      | Modify / No-op   | [what changes]         |
| stenography_MEASLES_decode.py      | Modify / No-op   | [what changes]         |
| error_correction.py                | Modify / No-op   |                        |
| image_bmp.py                       | Modify / No-op   |                        |
| main.md                            | Update required  | Spec primacy (Art. 5)  |
| COMMANDS.md                        | Update required  | If new args added      |

### 2.2 New Dependencies

| Library | Version | Justification |
|---------|---------|---------------|
| [lib]   | [ver]   | [why]         |

*Add to `requirements.txt` if approved.*

---

## 3. Algorithm / Data Model Changes

> *Describe any changes to data structures, pipeline steps, or algorithms.*

### 3.1 [Change Title]

**Before:**
```
[existing behaviour]
```

**After:**
```
[new behaviour]
```

**Impact on GTmeta JSON schema:** [none / breaking / additive]

---

## 4. API / CLI Changes

> *List any new or modified command-line arguments.*

| Argument           | Type    | Default | Description                    |
|--------------------|---------|---------|--------------------------------|
| `--new_arg`        | int     | 0       | [what it does]                 |

---

## 5. Research Notes

> *Record any findings about library versions, platform quirks, or algorithm choices.*

[research findings]

---

## 6. Quickstart (Post-Implementation)

> *How does a new developer run this feature end-to-end?*

```powershell
# 1. Activate venv
.\.venv\Scripts\Activate.ps1

# 2. Encode
python stenography_MEASLES_encode.py [args]

# 3. Decode
python stenography_MEASLES_decode.py [args]
```

---

## 7. Implementation Checklist

- [ ] `py_compile` passes on all modified `.py` files
- [ ] `main.md` updated
- [ ] `COMMANDS.md` updated (if new args)
- [ ] Perfect-mode round-trip test passed
- [ ] `requirements.txt` updated (if new deps)
