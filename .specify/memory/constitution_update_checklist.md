# Constitution Update Checklist

Use this checklist whenever a proposed change touches a constitutional principle.

## Before Proposing a Change

- [ ] Have you read the full constitution (`constitution.md`)?
- [ ] Does the change conflict with any existing article?
- [ ] Have you documented *why* the change is needed?
- [ ] Have you assessed backwards compatibility of GTmeta JSON?

## Impact Assessment

- [ ] **Platform (Art. 1)**: Does this change require a new OS dependency or shell?
- [ ] **Image format (Art. 2)**: Does this change the BMP format, bit depth, or outer-ring rule?
- [ ] **Error correction (Art. 3)**: Does this change MESSAGE_SIZE, RS_ERROR_BYTES, or the RS library?
- [ ] **Code quality (Art. 4)**: Does all modified code pass `py_compile`?
- [ ] **Spec primacy (Art. 5)**: Have `main.md` and `COMMANDS.md` been updated to match?
- [ ] **Testing (Art. 6)**: Has a Perfect-mode round-trip test been run and passed?

## Sign-off

- [ ] Change documented in the spec (`main.md`)
- [ ] COMMANDS.md updated if new arguments added
- [ ] Constitution amended with version bump and rationale if article changed
- [ ] `py_compile` passes on all `.py` files
