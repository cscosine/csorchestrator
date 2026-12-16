# Owned by the project template (cs-project-template): change it there.
# Creates .venv, installs the project with its dev tools, installs the pre-commit hooks.
# Usage: .\setup.ps1 [-Python <interpreter>] [-Pip]
param(
    # default: python when it is 3.11 or newer, otherwise the newest Python 3.14 ... 3.11 of the py launcher
    [string]$Python = "",
    # install with pip instead of uv: slower, and every project has its own copy of the packages
    [switch]$Pip
)
$ErrorActionPreference = "Stop"

function Invoke-Checked {
    & $args[0] $args[1..($args.Count - 1)]
    if ($LASTEXITCODE -ne 0) { throw "Failed: $args" }
}

function Test-RecentPython([string[]]$Command) {
    try {
        $exe, $rest = $Command
        & $exe @rest -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
        return $LASTEXITCODE -eq 0
    } catch { return $false }
}
$PythonArgs = @()
if (-not $Python) {
    $Python = "python"
    if (-not (Test-RecentPython @("python"))) {
        foreach ($minor in 14, 13, 12, 11) {
            if (Test-RecentPython @("py", "-3.$minor")) { $Python = "py"; $PythonArgs = @("-3.$minor"); break }
        }
    }
}

Write-Host "Using Python: $Python $PythonArgs"

& $Python @PythonArgs -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
if ($LASTEXITCODE -ne 0) {
    Write-Host "Error: Python 3.11 or newer is required."
    Write-Host "Found:"
    & $Python @PythonArgs --version
    exit 1
}

if (-not $Pip -and -not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host @"
Error: uv is not installed (or not on the PATH). Nothing was done.

This script installs the Python packages with uv, https://docs.astral.sh/uv/:
  - it keeps each package once on the disk, shared by all the projects; pip copies them all into each one (hundreds of MB)
  - it is much faster, from the second project on in seconds

Install it, once for all the projects, in one of these ways, then run this script again in a new terminal:
  winget install --id=astral-sh.uv -e   preferred: part of Windows, no Python; 'winget upgrade' updates it
  pipx install uv                       as good, where pipx is used already
Not pip: it ties uv to one Python.

Or go on without it, with pip:
  .\setup.ps1 -Pip
"@
    exit 1
}

Invoke-Checked $Python @PythonArgs -m venv .venv

.\.venv\Scripts\Activate.ps1

# the same .venv with either
$Installer = if ($Pip) { "pip" } else { "uv" }
function Install-Packages {
    if ($Installer -eq "uv") { Invoke-Checked uv pip install --python .venv @args }
    else { Invoke-Checked python -m pip install @args }
}
Write-Host "Installing with $Installer"

Install-Packages --upgrade pip setuptools wheel
Install-Packages "-e" ".[dev]"

Invoke-Checked pre-commit install

Write-Host "Setup complete."
Write-Host ""
Write-Host "Next:"
Write-Host "  .\.venv\Scripts\Activate.ps1"
Write-Host "  .\open-code.ps1   # VS Code with the venv"
