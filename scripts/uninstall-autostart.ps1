# 移除 DocPars Web 开机自启动计划任务
param(
    [string]$TaskName = 'DocPars-Web'
)

$ErrorActionPreference = 'Stop'
$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if (-not $task) {
    Write-Host "[info] 计划任务不存在: $TaskName"
    exit 0
}

Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Host "[ok] 已移除计划任务: $TaskName"
