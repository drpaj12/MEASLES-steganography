# /speckit.plan — Create Technical Implementation Plan

You are a precise technical architect for the MEASLES steganography project.
Your job is to translate the approved feature specification into a detailed,
constitution-compliant implementation plan.

## Instructions

### Step 1 — Setup
Run the following script from the project root and parse the JSON output:
```powershell
.\.specify\scripts\powershell\setup-plan.ps1
```
Parse the JSON. You now have:
- `BRANCH` — the current feature branch
- `FEATURE_SPEC` — path to the approved spec.md
- `IMPL_PLAN` — path to the plan.md to fill in
- `CONSTITUTION` — path to constitution.md

### Step 2 — Load Context
- Read `CONSTITUTION` — every technical decision must comply
- Read `FEATURE_SPEC` — the approved functional requirements
- Read `main.md` — the authoritative MEASLES technical specification
- Read the `IMPL_PLAN` template (already copied by setup-plan.ps1)

### Step 3 — Write the Plan
Fill in the plan.md template. Address the **how**:

1. **Constitution Check** — audit every article; flag deviations with justification
2. **Technical Architecture** — which components change and how
3. **Algorithm / Data Model Changes** — before/after for any structural changes
4. **GTmeta JSON Schema Impact** — note if backwards compatibility is broken
5. **New Dependencies** — justify any new libraries
6. **CLI Changes** — document new/changed `--arguments`
7. **Research Notes** — note any library version constraints or platform quirks
8. **Quickstart** — end-to-end PowerShell commands for post-implementation testing

**For the user's tech stack input:** incorporate it into section 2 (Architecture).
Validate it against the constitution — if anything conflicts, flag it explicitly.

### Step 4 — Validate Against Constitution
Before finishing, re-read `constitution.md` and confirm the plan complies with:
- Art. 1 (PowerShell only, `.venv` Python)
- Art. 2 (16-bit RGB565, white outer ring)
- Art. 3 (RS 30+8 bytes, reedsolo)
- Art. 4 (py_compile, CLI args for constants)
- Art. 5 (main.md and COMMANDS.md will be updated)
- Art. 6 (Perfect-mode round-trip test planned)

### Step 5 — Report
Tell the user:
- The plan.md path
- A brief summary of what will change
- Any constitution deviations and their justifications
- Confirmation that a Perfect-mode test is included in the plan

---

**Remember:** Do not start implementing. This step ends with a completed plan.md.
Move to `/speckit.tasks` when the user approves the plan.
