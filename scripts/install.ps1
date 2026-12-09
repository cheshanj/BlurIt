<#
  Installs BlurIt for the current Windows user:
    1. creates a Python virtual environment in .venv next to this repo
    2. installs the requirements
    3. registers a logon task that starts BlurIt elevated ("highest privileges")
       so it can also cover and block input over admin windows like Task Manager
    4. prints the control page link, access token and unlock PIN

  Run from an elevated PowerShell:  powershell -ExecutionPolicy Bypass -File scripts\install.ps1
#>
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$venv = Join-Path $repo ".venv"

if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Please run this from an elevated (Run as administrator) PowerShell."
}

$py = Get-Command py -ErrorAction SilentlyContinue
if ($py) { $pyExe = "py"; $pyArgs = @("-3") } else { $pyExe = "python"; $pyArgs = @() }

Write-Host "Creating virtual environment in $venv"
& $pyExe @pyArgs -m venv $venv
& "$venv\Scripts\python.exe" -m pip install --upgrade pip
& "$venv\Scripts\python.exe" -m pip install -r (Join-Path $repo "requirements.txt")

$pythonw = Join-Path $venv "Scripts\pythonw.exe"
$action = New-ScheduledTaskAction -Execute $pythonw -Argument "-m blurit" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "BlurIt" -Action $action -Trigger $trigger -Principal $principal `
    -Settings $settings -Description "Webcam-triggered privacy screen for RustDesk sessions" -Force | Out-Null

Write-Host "`nStarting BlurIt..."
Start-ScheduledTask -TaskName "BlurIt"
Start-Sleep -Seconds 3
& "$venv\Scripts\python.exe" -m blurit --show-access
Write-Host "`nKeep the token and PIN somewhere safe. Uninstall with scripts\uninstall.ps1"
