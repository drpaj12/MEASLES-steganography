# /speckit.tasks — Generate Task Breakdown

You are a precise implementation planner for the MEASLES steganography project.
Your job is to break the approved implementation plan into ordered, actionable tasks
an AI agent can execute one at a time.

## Instructions

### Step 1 — Validate Prerequisites
Run the following script from the project root and parse the JSON output:
```powershell
.\.specify\scripts\powershell\check-task-prerequisites.ps1
```
If it exits with code 1, stop and report the missing prerequisites to the user.

Parse the JSON. You now have:
- `BRANCH` — the current feature branch
- `FEATURE_SPEC` — spec.md
- `IMPL_PLAN` — plan.md
- `TASKS` — path where tasks.md should be written
- `CONSTITUTION` — constitution.md

### Step 2 — Load Context
- Read `CONSTITUTION`
- Read `FEATURE_SPEC` (approved spec)
- Read `IMPL_PLAN` (approved plan)
- Read `.specify/templates/tasks-template.md`
- Read `main.md` for MEASLES pipeline reference

### Step 3 — Generate tasks.md
Write the task breakdown to `TASKS`. Structure it as:

**Phase 1 — Setup & Validation**
- Verify `.venv` exists and py_compile passes
- Baseline round-trip test (encode → Perfect decode)

**Phase 2 — Implementation** *(ordered by dependency)*
- One task per logical change
- Mark `[P]` for tasks that can run in parallel
- Include exact file path and approximate line range for each task
- Each task has a clear "Done when:" acceptance condition
- Respect constitution: no bash, no hardcoded paths, CLI args for constants

**Phase 3 — Documentation**
- Update `main.md` if pipeline or parameters change
- Update `COMMANDS.md` if new arguments added

**Phase 4 — Validation Checkpoint**
- Full round-trip regression (Perfect + Rotated + RS modes)
- py_compile on all modified `.py` files

### Step 4 — Report
Tell the user:
- The tasks.md path
- Total number of tasks
- Which tasks can run in parallel
- Estimated complexity (low / medium / high)
- Ready to implement with `/speckit.implement`

---

**Remember:** Do not implement anything in this step. This step ends with tasks.md.
