# Creates a "Compliance Agent v2" desktop shortcut (.lnk) that launches the app with the
# project's venv (pythonw.exe - no console window).
# ported from legacy tools/make_shortcut.ps1
#
# Run once from the project folder (or again after moving the folder):
#     powershell -ExecutionPolicy Bypass -File tools\make_shortcut.ps1

param(
    [string]$OutputDir = "",
    [string]$Name = "Compliance Agent v2"
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$pythonw = Join-Path $root ".venv\Scripts\pythonw.exe"
$script = Join-Path $root "Compliance Agent.pyw"
$icon = Join-Path $root "src\compliance_agent\gui\icon.ico"

if (-not (Test-Path $pythonw)) {
    Write-Error "Not found: $pythonw - run tools\setup.ps1 first (see docs\guides\setup.md)."
    exit 1
}
if (-not (Test-Path $script)) {
    Write-Error "Not found: $script"
    exit 1
}

if ([string]::IsNullOrWhiteSpace($OutputDir)) {
    # Handles both standard and OneDrive-redirected Windows Desktops.
    $targetDir = [Environment]::GetFolderPath("Desktop")
} else {
    $targetDir = $OutputDir
    if (-not (Test-Path $targetDir)) {
        New-Item -ItemType Directory -Path $targetDir -Force | Out-Null
    }
}

$link = Join-Path $targetDir "$Name.lnk"
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($link)
$shortcut.TargetPath = $pythonw
$shortcut.Arguments = '"' + $script + '"'
$shortcut.WorkingDirectory = $root
$shortcut.Description = "Compliance Agent v2 - product compliance against client requirements"
if (Test-Path $icon) {
    $shortcut.IconLocation = "$icon,0"
}
$shortcut.Save()
Write-Host "Shortcut created: $link"
