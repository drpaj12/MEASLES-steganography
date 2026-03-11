# check-task-prerequisites.ps1
# Validates that spec.md and plan.md exist for the current feature.
# Called by /speckit.tasks before generating the task breakdown.
# Exits with code 1 and a clear error if prerequisites are missing.
#
# Usage: .\check-task-prerequisites.ps1

. "$PSScriptRoot\common.ps1"

$slug    = Get-FeatureSlug
$spec    = Get-SpecPath  $slug
$plan    = Get-PlanPath  $slug
$tasks   = Get-TasksPath $slug
$ok      = $true

Write-Step "Checking prerequisites for feature: $slug"

if (-not (Test-Path $spec)) {
    Write-Fail "Missing: $spec — run /speckit.specify first"
    $ok = $false
} else {
    Write-Done "spec.md found"
}

if (-not (Test-Path $plan)) {
    Write-Fail "Missing: $plan — run /speckit.plan first"
    $ok = $false
} else {
    Write-Done "plan.md found"
}

# Also verify python files compile
Write-Step "Checking Python syntax..."
$pyFiles = @(
    'stenography_MEASLES_encode.py',
    'stenography_MEASLES_decode.py',
    'error_correction.py',
    'image_bmp.py'
)
$python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    Write-Warn ".venv not found — skipping py_compile check (run setup_venv.ps1)"
} else {
    foreach ($f in $pyFiles) {
        $fp = Join-Path $ProjectRoot $f
        if (Test-Path $fp) {
            & $python -m py_compile $fp
            if ($LASTEXITCODE -eq 0) { Write-Done "$f OK" }
            else { Write-Fail "$f FAILED py_compile"; $ok = $false }
        }
    }
}

if (-not $ok) {
    Write-Fail "Prerequisites not met. Resolve the issues above before generating tasks."
    exit 1
}

Write-Done "All prerequisites satisfied — ready for /speckit.tasks"

@{
    BRANCH       = $slug
    FEATURE_SPEC = $spec
    IMPL_PLAN    = $plan
    TASKS        = $tasks
    CONSTITUTION = (Join-Path $MemoryDir 'constitution.md')
} | ConvertTo-Json
