# Start doc-pars web service (FastAPI, default port 8020)
# Usage: .\scripts\start-web.ps1 [-Port 8020] [-ListenHost 127.0.0.1]
param(
    [int]$Port = 8020,
    [string]$ListenHost = '127.0.0.1'
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path $PSScriptRoot -Parent
$BackendDir = Join-Path $ProjectRoot 'backend'
$LogDir = Join-Path $ProjectRoot 'storage\logs'

if (-not (Test-Path $BackendDir)) {
    throw "backend directory not found: $BackendDir"
}

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$LogFile = Join-Path $LogDir ("web-{0:yyyyMMdd}.log" -f (Get-Date))

function Write-Log([string]$Message) {
    $line = "[{0:yyyy-MM-dd HH:mm:ss}] {1}" -f (Get-Date), $Message
    Add-Content -Path $LogFile -Value $line -Encoding UTF8
    Write-Host $line
}

$listening = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
    Select-Object -First 1
if ($listening) {
    Write-Log "Port $Port already in use (PID $($listening.OwningProcess)); skip start"
    exit 0
}

$Python = $env:DOCPARS_PYTHON
if (-not $Python) {
    $py312 = 'F:\Users\Administrator\AppData\Local\Programs\Python\Python312\python.exe'
    if (Test-Path $py312) { $Python = $py312 }
}
if (-not $Python) {
    $Python = (Get-Command python -ErrorAction SilentlyContinue).Source
}
if (-not $Python -or -not (Test-Path $Python)) {
    throw 'Python not found. Install Python 3.12 or set DOCPARS_PYTHON'
}

$env:PYTHONIOENCODING = 'utf-8'
Set-Location $BackendDir

Write-Log "Starting uvicorn on ${ListenHost}:$Port python=$Python cwd=$BackendDir"

$uvicornArgs = @(
    '-m', 'uvicorn', 'app:app',
    '--host', $ListenHost,
    '--port', "$Port"
)

$prevEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
try {
    & $Python @uvicornArgs 2>&1 | ForEach-Object {
        $text = $_.ToString()
        Add-Content -Path $LogFile -Value $text -Encoding UTF8
        Write-Host $text
    }
    exit $LASTEXITCODE
}
finally {
    $ErrorActionPreference = $prevEap
}
