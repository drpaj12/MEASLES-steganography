# get-feature-paths.ps1
# Returns JSON with all relevant paths for the current feature branch.
# Called by /speckit.plan and /speckit.tasks prompts.
#
# Usage: .\get-feature-paths.ps1
# Optional: .\get-feature-paths.ps1 -FeatureSlug "003-my-feature"

param(
    [string]$FeatureSlug = ''
)

. "$PSScriptRoot\common.ps1"

if (-not $FeatureSlug) {
    $FeatureSlug = Get-FeatureSlug
}

$featureDir = Get-FeatureDir $FeatureSlug
$specPath   = Get-SpecPath   $FeatureSlug
$planPath   = Get-PlanPath   $FeatureSlug
$tasksPath  = Get-TasksPath  $FeatureSlug

if (-not (Test-Path $specPath)) {
    Write-Fail "Spec not found: $specPath"
    Write-Fail "Run /speckit.specify first."
    exit 1
}

@{
    BRANCH        = $FeatureSlug
    FEATURE_DIR   = $featureDir
    FEATURE_SPEC  = $specPath
    IMPL_PLAN     = $planPath
    TASKS         = $tasksPath
    SPECS_DIR     = $SpecsDir
    CONSTITUTION  = (Join-Path $MemoryDir 'constitution.md')
    PLAN_TEMPLATE = (Join-Path $TemplatesDir 'plan-template.md')
    TASK_TEMPLATE = (Join-Path $TemplatesDir 'tasks-template.md')
    MAIN_SPEC     = (Join-Path $ProjectRoot 'main.md')
    COMMANDS_MD   = (Join-Path $ProjectRoot 'COMMANDS.md')
} | ConvertTo-Json
