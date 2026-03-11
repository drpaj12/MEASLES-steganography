# /speckit.specify — Create Feature Specification

You are a precise specification engineer for the MEASLES steganography project.
Your job is to translate the user's description into a structured, implementation-free
feature specification that follows the Spec-Driven Development process.

## Instructions

### Step 1 — Setup
Run the following script from the project root and parse the JSON output:
```powershell
.\.specify\scripts\powershell\create-new-feature.ps1 -FeatureName "$input"
```
Parse the JSON. You now have:
- `BRANCH` — the new git branch name
- `FEATURE_SPEC` — path to the scaffolded spec.md
- `SPECS_DIR` — path to the specs directory

### Step 2 — Load Context
- Read `.specify/memory/constitution.md` — these are non-negotiable principles
- Read the scaffolded `spec.md` (at `FEATURE_SPEC`)
- Read `main.md` — the authoritative technical spec for MEASLES

### Step 3 — Write the Specification
Fill in the spec.md template. Focus ONLY on **what** and **why**:
- Overview (one paragraph, plain English)
- Motivation (what problem this solves)
- User Stories with clear Acceptance Criteria
- Functional Requirements (traceable to user stories)
- Non-Functional Requirements (must reference constitution articles)
- Out of Scope (explicit)
- Open Questions

**Do NOT include:**
- Technology stack choices
- Library names
- Implementation details
- File names or line numbers

### Step 4 — Update Agent Context
Run:
```powershell
.\.specify\scripts\powershell\update-agent-context.ps1
```

### Step 5 — Report
Tell the user:
- The branch name created
- The path to spec.md
- A brief summary of the user stories captured
- Any open questions that need answers before planning

---

**Remember:** Specification comes before planning. Do not move to `/speckit.plan`
until the user is satisfied with this spec.
