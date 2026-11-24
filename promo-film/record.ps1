param(
    [ValidateSet('original', 'agent')][string]$Edition = 'original',
    [double]$Rate = 1.06
)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$lineFile = if ($Edition -eq 'agent') { 'agent-lines.json' } else { 'lines.json' }
$voiceDir = if ($Edition -eq 'agent') { 'audio/agent/lines' } else { 'audio/lines' }
New-Item -ItemType Directory -Path $voiceDir -Force | Out-Null
$lines = Get-Content -Raw -Encoding UTF8 $lineFile | ConvertFrom-Json
foreach ($line in $lines) {
    $path = Join-Path $voiceDir ($line.id + '.wav')
    .\speak.ps1 -Text $line.text -OutputPath $path -Rate $Rate
    Get-Item -LiteralPath $path | Select-Object Name,Length
}
