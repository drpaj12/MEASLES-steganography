# create-new-feature.ps1
# Creates a new git branch and scaffolds the spec directory for a feature.
#
# Usage: .\create-new-feature.ps1 -FeatureName "my feature description"
# Returns JSON: { "FEATURE_SPEC": "...", "SPECS_DIR": "...", "BRANCH": "..." }

param(
    [Parameter(Mandatory=$true)]
    [string]$FeatureName
)

. "$PSScriptRoot\common.ps1"

# Derive a slug: lowercase, spaces → hyphens, strip special chars
$slug = $FeatureName.ToLower() -replace '[^a-z0-9\s-]', '' -replace '\s+', '-'

# Find next sequence number
$existing = Get-ChildItem $SpecsDir -Directory -ErrorAction SilentlyContinue |
            Select-Object -ExpandProperty Name |
            Where-Object { $_ -match '^\d{3}-' } |
            Sort-Object
$seq = 1
if ($existing) {
    $last = ($existing[-1] -split '-')[0]
    $seq  = [int]$last + 1
}
$branchName = '{0:D3}-{1}' -f $seq, $slug

Write-Step "Creating branch: $branchName"
git -C $ProjectRoot checkout -b $branchName 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Warn "Branch already exists or git error — continuing"
}

# Create feature spec directory
$featureDir = Join-Path $SpecsDir $branchName
New-Item -ItemType Directory -Path $featureDir -Force | Out-Null

# Copy spec template
$templatePath = Join-Path $TemplatesDir 'spec-template.md'
$specPath     = Join-Path $featureDir   'spec.md'
Copy-Item $templatePath $specPath -Force

# Replace placeholder title
(Get-Content $specPath) -replace '\[FEATURE NAME\]', $FeatureName | Set-Content $specPath
(Get-Content $specPath) -replace '\[NNN-feature-slug\]', $branchName | Set-Content $specPath
(Get-Content $specPath) -replace '\[YYYY-MM-DD\]', (Get-Date -Format 'yyyy-MM-dd') | Set-Content $specPath

Write-Done "Spec created: $specPath"

# Return JSON for agent to parse
@{
    BRANCH       = $branchName
    SPECS_DIR    = $SpecsDir
    FEATURE_SPEC = $specPath
} | ConvertTo-Json
