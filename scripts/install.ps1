<#
  Installs BlurIt for the Windows user who runs this script. No admin needed.

    1. creates a Python virtual environment in .venv inside this BlurIt folder
    2. installs the requirements
    3. registers a "BlurIt" task that starts BlurIt when you log on
    4. starts it and prints the control page link, access token and unlock PIN

  Run it from a normal PowerShell window (NOT "Run as administrator", and not
  as a separate admin account), so everything is saved under your own user:

      powershell -ExecutionPolicy Bypass -File scripts\install.ps1
#>
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$venv = Join-Path $repo ".venv"
$me = [Security.Principal.WindowsIdentity]::GetCurrent()
$isAdmin = ([Security.Principal.WindowsPrincipal]$me).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

# Warn if this window runs as a different account than the one signed in at the screen.
$consoleUser = (Get-CimInstance Win32_ComputerSystem).UserName
if ($consoleUser -and ($consoleUser -ne $me.Name)) {
    Write-Warning "This window runs as '$($me.Name)', but '$consoleUser' is signed in at the screen."
    Write-Warning "BlurIt must run as the signed-in user. Open PowerShell normally (no 'Run as administrator') and run this again."
    $answer = Read-Host "Continue anyway? (y/N)"
    if ($answer -ne "y") { exit 1 }
}

# Find a real Python 3.10 or newer, preferring the newest. The "python"
# Microsoft Store shortcut in WindowsApps only opens the Store, so skip it.
$candidates = @()
foreach ($p in (Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe" -ErrorAction SilentlyContinue)) {
    $candidates += ,@($p.FullName)
}
foreach ($c in (Get-Command python -All -ErrorAction SilentlyContinue | Where-Object { $_.Source -notlike "*\WindowsApps\*" })) {
    $candidates += ,@($c.Source)
}
if (Get-Command py -ErrorAction SilentlyContinue) { $candidates += ,@("py", "-3") }

$pyExe = $null; $pyArgs = @(); $best = $null
foreach ($cand in $candidates) {
    $exe = $cand[0]; $rest = @($cand | Select-Object -Skip 1)
    try {
        $out = & $exe @rest -c "import sys; print('%d.%d.%d' % sys.version_info[:3])" 2>$null
    } catch { continue }
    if ($LASTEXITCODE -ne 0 -or -not $out) { continue }
    try { $ver = [version]("$out".Trim()) } catch { continue }
    if ($ver -lt [version]"3.10") { Write-Host "Skipping Python $ver at $exe (BlurIt needs 3.10 or newer)"; continue }
    if (-not $best -or $ver -gt $best) { $best = $ver; $pyExe = $exe; $pyArgs = $rest }
}
if (-not $pyExe) { throw "Python 3.10 or newer not found. Install it from https://www.python.org/downloads/windows/ (tick 'Add python.exe to PATH')." }
Write-Host "Using Python $best : $pyExe $pyArgs"

if (-not (Test-Path "$venv\Scripts\python.exe")) {
    Write-Host "Creating virtual environment in $venv"
    & $pyExe @pyArgs -m venv $venv
}
& "$venv\Scripts\python.exe" -m pip install --upgrade pip
& "$venv\Scripts\python.exe" -m pip install -r (Join-Path $repo "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

$pythonw = Join-Path $venv "Scripts\pythonw.exe"
$action = New-ScheduledTaskAction -Execute $pythonw -Argument "-m blurit" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $me.Name
# "Highest" only matters if this account is itself an administrator; for a
# standard user it simply runs with their normal rights.
$runLevel = if ($isAdmin) { "Highest" } else { "Limited" }
$principal = New-ScheduledTaskPrincipal -UserId $me.Name -LogonType Interactive -RunLevel $runLevel
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "BlurIt" -Action $action -Trigger $trigger -Principal $principal `
    -Settings $settings -Description "Webcam-triggered privacy screen for RustDesk sessions" -Force | Out-Null

Write-Host "`nStarting BlurIt..."
Start-ScheduledTask -TaskName "BlurIt"
Start-Sleep -Seconds 3
& "$venv\Scripts\python.exe" -m blurit --show-access
Write-Host "`nInstalled for $($me.Name). Settings and log: $env:APPDATA\BlurIt"
Write-Host "Keep the token and PIN somewhere safe. Uninstall with scripts\uninstall.ps1"
