# Stops BlurIt and removes its logon task. Settings in %APPDATA%\BlurIt are kept.
$ErrorActionPreference = "SilentlyContinue"
Stop-ScheduledTask -TaskName "BlurIt"
Unregister-ScheduledTask -TaskName "BlurIt" -Confirm:$false
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -match "-m blurit" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Write-Host "BlurIt removed. Delete %APPDATA%\BlurIt to remove its settings too."
