# Stop doc-pars web service (default port 8020)
param(
    [int]$Port = 8020
)

$ErrorActionPreference = 'Stop'

$listening = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
if (-not $listening.Count) {
    Write-Host "Port $Port is not listening. Web service is not running."
    exit 0
}

$pids = $listening | Select-Object -ExpandProperty OwningProcess -Unique
foreach ($procId in $pids) {
    try {
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $procId"
        if (-not $proc.CommandLine -or $proc.CommandLine -notmatch "\buvicorn\b" -or $proc.CommandLine -notmatch "app:app") {
            Write-Host "Refusing to stop unrelated listener PID $procId"
            exit 1
        }
        Stop-Process -Id $procId -ErrorAction Stop
        Write-Host "Stopped web service (PID $procId, port $Port)"
    }
    catch {
        Write-Host "Failed to stop PID ${procId}: $_"
        exit 1
    }
}

exit 0
