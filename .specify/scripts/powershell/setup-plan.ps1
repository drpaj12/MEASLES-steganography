# setup-plan.ps1
# Copies the plan template into the current feature's spec directory.
# Called automatically by /speckit.plan before the agent fills it in.
#
# Usage: .\setup-plan.ps1
# Returns JSON with paths for the agent.

. "$PSScriptRoot\common.ps1"

$slug       = Get-FeatureSlug
$featureDir = Get-FeatureDir $slug
$planPath   = Get-PlanPath   $slug
$template   = Join-Path $TemplatesDir 'plan-template.md'

if (-not (Test-Path $featureDir)) {
    Write-Fail "Feature directory not found: $featureDir"
    Write-Fail "Run /speckit.specify first."
    exit 1
}

if (Test-Path $planPath) {
    Write-Warn "plan.md already exists — will not overwrite: $planPath"
} else {
    Copy-Item $template $planPath
    (Get-Content $planPath) -replace '\[FEATURE NAME\]', $slug | Set-Content $planPath
    (Get-Content $planPath) -replace '\[NNN-feature-slug\]', $slug | Set-Content $planPath
    (Get-Content $planPath) -replace '\[YYYY-MM-DD\]', (Get-Date -Format 'yyyy-MM-dd') | Set-Content $planPath
    Write-Done "Plan template created: $planPath"
}

@{
    BRANCH       = $slug
    FEATURE_DIR  = $featureDir
    FEATURE_SPEC = (Get-SpecPath $slug)
    IMPL_PLAN    = $planPath
    SPECS_DIR    = $SpecsDir
    CONSTITUTION = (Join-Path $MemoryDir 'constitution.md')
} | ConvertTo-Json
