# 启动文档解析模块 Web 服务（FastAPI + 审核前端，默认 8020）
# 用法：.\scripts\start-web.ps1 [-Port 8020] [-Host 127.0.0.1]
param(
    [int]$Port = 8020,
    [string]$ListenHost = '127.0.0.1'
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path $PSScriptRoot -Parent
$BackendDir = Join-Path $ProjectRoot 'backend'
$LogDir = Join-Path $ProjectRoot 'storage\logs'

if (-not (Test-Path $BackendDir)) {
    throw "backend 目录不存在: $BackendDir"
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
    Write-Log "端口 $Port 已在监听 (PID $($listening.OwningProcess))，跳过启动"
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
    throw '未找到 python。请安装 Python 3.12 或设置环境变量 DOCPARS_PYTHON'
}

$env:PYTHONIOENCODING = 'utf-8'
Set-Location $BackendDir

Write-Log "启动 uvicorn ${ListenHost}:$Port (python=$Python, cwd=$BackendDir)"

$uvicornArgs = @(
    '-m', 'uvicorn', 'app:app',
    '--host', $ListenHost,
    '--port', "$Port"
)

try {
    & $Python @uvicornArgs 2>&1 | ForEach-Object {
        $text = $_.ToString()
        Add-Content -Path $LogFile -Value $text -Encoding UTF8
        Write-Host $text
    }
    exit $LASTEXITCODE
}
catch {
    Write-Log "启动失败: $_"
    exit 1
}
