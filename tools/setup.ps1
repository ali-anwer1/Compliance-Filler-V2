# One-step Windows setup for Compliance Agent v2:
#   1. Checks Python 3.11+
#   2. Creates .venv (if missing) and installs pinned packages from requirements.txt
#   3. Registers src\ in .venv\Lib\site-packages\compliance_agent.pth
#   4. Generates src\compliance_agent\gui\icon.ico (if missing)
#   5. Creates the "Compliance Agent v2" Desktop shortcut
#
# Usage:
#     powershell -ExecutionPolicy Bypass -File tools\setup.ps1

param(
    [string]$Python = "",
    [switch]$NoShortcut
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$venvDir = Join-Path $root ".venv"
$venvPy = Join-Path $venvDir "Scripts\python.exe"
$reqs = Join-Path $root "requirements.txt"
$srcDir = Join-Path $root "src"
$iconPath = Join-Path $root "src\compliance_agent\gui\icon.ico"

function Resolve-Python([string]$Requested) {
    $candidates = @()
    if (-not [string]::IsNullOrWhiteSpace($Requested)) {
        $candidates += , @($Requested)
    } else {
        if (Get-Command "py" -ErrorAction SilentlyContinue) {
            $candidates += , @("py", "-3")
        }
        if (Get-Command "python" -ErrorAction SilentlyContinue) {
            $candidates += , @("python")
        }
    }

    foreach ($cmd in $candidates) {
        $exe = $cmd[0]
        $prefix = if ($cmd.Count -gt 1) { $cmd[1..($cmd.Count - 1)] } else { @() }
        try {
            $ver = & $exe @prefix -c "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}'); raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
            if ($LASTEXITCODE -eq 0) {
                return @{ Exe = $exe; Prefix = $prefix; Version = ($ver | Select-Object -Last 1).Trim() }
            }
        } catch {
            continue
        }
    }
    return $null
}

$pyInfo = Resolve-Python $Python
if ($null -eq $pyInfo) {
    Write-Error "Python 3.11 or newer was not found. Install Python 3.11+ (with Tk enabled) and re-run tools\setup.ps1 (see docs\guides\setup.md)."
    exit 1
}

Write-Host "Using Python $($pyInfo.Version) ($($pyInfo.Exe))"

if (-not (Test-Path $venvPy)) {
    Write-Host "Creating virtual environment in .venv..."
    & $pyInfo.Exe @($pyInfo.Prefix) -m venv $venvDir
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $venvPy)) {
        Write-Error "Failed to create .venv."
        exit 1
    }
}

Write-Host "Installing dependencies from requirements.txt..."
& $venvPy -m pip install -r $reqs
if ($LASTEXITCODE -ne 0) {
    Write-Error "Failed to install dependencies from requirements.txt."
    exit 1
}

# Register src\ in the venv so `python -m compliance_agent` and Compliance Agent.pyw work cleanly.
$sitePackages = Join-Path $venvDir "Lib\site-packages"
$pthFile = Join-Path $sitePackages "compliance_agent.pth"
if (Test-Path $sitePackages) {
    # Write without a UTF-8 BOM so Python 3.11 and 3.12 also read the .pth path cleanly.
    [System.IO.File]::WriteAllText(
        $pthFile,
        "$srcDir`r`n",
        (New-Object System.Text.UTF8Encoding($false))
    )
}

if (-not (Test-Path $iconPath)) {
    Write-Host "Generating application icon..."
    & $venvPy (Join-Path $root "tools\make_icon.py")
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Failed to generate icon.ico."
        exit 1
    }
}

if (-not $NoShortcut) {
    & (Join-Path $root "tools\make_shortcut.ps1")
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}

Write-Host ""
Write-Host "Setup complete."
Write-Host "Double-click the 'Compliance Agent v2' shortcut on your Desktop to open the app."
