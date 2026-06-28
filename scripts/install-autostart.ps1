# Register scheduled task: start DocPars web on user logon (uvicorn :8020)
param(
    [int]$Port = 8020,
    [string]$TaskName = 'DocPars-Web'
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$StartScript = Join-Path $ProjectRoot 'scripts\start-web.ps1'

if (-not (Test-Path $StartScript)) {
    throw "Missing start script: $StartScript"
}

$psArgs = "-NoProfile -ExecutionPolicy Bypass -File `"$StartScript`" -Port $Port"
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $psArgs -WorkingDirectory $ProjectRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit ([TimeSpan]::Zero)
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description "DocPars web UI http://127.0.0.1:$Port" | Out-Null

Write-Host "[ok] Scheduled task registered: $TaskName"
Write-Host "     Trigger: At logon ($env:USERNAME)"
Write-Host "     URL:     http://127.0.0.1:$Port"
Write-Host "     Logs:    $ProjectRoot\storage\logs\web-YYYYMMDD.log"
Write-Host "     Test:    Start-ScheduledTask -TaskName $TaskName"
Write-Host "     Remove:  .\scripts\uninstall-autostart.ps1"
