param([int]$Port = 8000)
$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw 'Python environment missing. Follow README.md to create .venv and install requirements.'
}
if (-not (Test-Path -LiteralPath (Join-Path $projectRoot 'frontend\dist\index.html'))) {
    throw 'Frontend build missing. Run npm ci and npm run build in frontend first.'
}
Push-Location -LiteralPath $projectRoot
try {
    $env:PYTHONUTF8 = '1'
    Write-Host "Road Ice Agent: http://127.0.0.1:$Port (Ctrl+C to stop)"
    & $pythonPath -m uvicorn backend.app.server:app --host 127.0.0.1 --port $Port
} finally {
    Pop-Location
}
