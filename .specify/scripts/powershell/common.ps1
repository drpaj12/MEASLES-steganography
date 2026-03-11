# common.ps1 — shared helpers for MEASLES Spec Kit scripts
# Source this file from other scripts with: . "$PSScriptRoot\common.ps1"

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# ---------------------------------------------------------------------------
# Resolve the project root (the folder containing .specify\)
# ---------------------------------------------------------------------------
function Get-ProjectRoot {
    $dir = $PSScriptRoot
    while ($dir -ne [System.IO.Path]::GetPathRoot($dir)) {
        if (Test-Path (Join-Path $dir '.specify')) { return $dir }
        $dir = Split-Path $dir -Parent
    }
    throw "Cannot find project root (no .specify\ folder found in path)"
}

$ProjectRoot = Get-ProjectRoot
$SpecifyDir  = Join-Path $ProjectRoot '.specify'
$MemoryDir   = Join-Path $SpecifyDir  'memory'
$TemplatesDir= Join-Path $SpecifyDir  'templates'
$SpecsDir    = Join-Path $SpecifyDir  'specs'

# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------
function Get-CurrentBranch {
    try {
        $b = git -C $ProjectRoot rev-parse --abbrev-ref HEAD 2>$null
        return $b.Trim()
    } catch {
        return $env:SPECIFY_FEATURE
    }
}

function Get-FeatureSlug {
    $branch = Get-CurrentBranch
    if (-not $branch) {
        throw "Cannot determine feature: not on a git branch and SPECIFY_FEATURE is not set."
    }
    return $branch
}

# ---------------------------------------------------------------------------
# Path helpers
# ---------------------------------------------------------------------------
function Get-FeatureDir([string]$slug) {
    return Join-Path $SpecsDir $slug
}

function Get-SpecPath([string]$slug) {
    return Join-Path (Get-FeatureDir $slug) 'spec.md'
}

function Get-PlanPath([string]$slug) {
    return Join-Path (Get-FeatureDir $slug) 'plan.md'
}

function Get-TasksPath([string]$slug) {
    return Join-Path (Get-FeatureDir $slug) 'tasks.md'
}

# ---------------------------------------------------------------------------
# Output formatting
# ---------------------------------------------------------------------------
function Write-Step([string]$msg) {
    Write-Host "  » $msg" -ForegroundColor Cyan
}

function Write-Done([string]$msg) {
    Write-Host "  ✓ $msg" -ForegroundColor Green
}

function Write-Warn([string]$msg) {
    Write-Host "  ⚠ $msg" -ForegroundColor Yellow
}

function Write-Fail([string]$msg) {
    Write-Host "  ✗ $msg" -ForegroundColor Red
}
