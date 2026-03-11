# setup_venv.ps1
# Run once to create the Python virtual environment and install all dependencies.
# Usage (from project root):  .\setup_venv.ps1

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

Write-Host "=== MEASLES: Virtual environment setup ===" -ForegroundColor Cyan

if (-not (Test-Path ".venv")) {
    Write-Host "  Creating .venv ..." -ForegroundColor Yellow
    python -m venv .venv
    Write-Host "  .venv created." -ForegroundColor Green
} else {
    Write-Host "  .venv already exists." -ForegroundColor Yellow
}

Write-Host "  Installing dependencies from requirements.txt ..." -ForegroundColor Cyan
& ".\.venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
& ".\.venv\Scripts\pip.exe" install -r requirements.txt

Write-Host ""
Write-Host "=== Setup complete ===" -ForegroundColor Green
Write-Host "Activate with:  .\.venv\Scripts\Activate.ps1"
Write-Host "Then run:       .\encode.ps1   or   .\decode.ps1"
