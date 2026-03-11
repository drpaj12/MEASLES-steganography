# update-agent-context.ps1
# Updates CLAUDE.md to reflect the currently active feature branch.
# Called after /speckit.specify completes so the agent always has current context.
#
# Usage: .\update-agent-context.ps1

. "$PSScriptRoot\common.ps1"

$slug      = Get-FeatureSlug
$claudeMd  = Join-Path $ProjectRoot 'CLAUDE.md'
$spec      = Get-SpecPath  $slug
$plan      = Get-PlanPath  $slug
$tasks     = Get-TasksPath $slug

if (-not (Test-Path $claudeMd)) {
    Write-Warn "CLAUDE.md not found at $claudeMd — skipping update"
    exit 0
}

$content = Get-Content $claudeMd -Raw

# Replace or insert the Active Feature block
$block = @"
## Active Feature
**Branch:** ``$slug``
**Spec:** ``.specify\specs\$slug\spec.md``
**Plan:** ``.specify\specs\$slug\plan.md``
**Tasks:** ``.specify\specs\$slug\tasks.md``
"@

if ($content -match '## Active Feature') {
    # Replace existing block (from ## Active Feature to next ## heading)
    $content = $content -replace '(?s)## Active Feature.*?(?=\n## |\z)', "$block`n"
} else {
    # Append before last line
    $content = $content.TrimEnd() + "`n`n" + $block + "`n"
}

Set-Content $claudeMd $content -NoNewline
Write-Done "CLAUDE.md updated with active feature: $slug"

@{
    BRANCH       = $slug
    CLAUDE_MD    = $claudeMd
    FEATURE_SPEC = $spec
} | ConvertTo-Json
