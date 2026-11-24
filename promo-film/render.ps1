param(
    [ValidateSet('smoke', 'draft', 'core', 'final', 'agent')][string]$Mode = 'final',
    [string]$Browser = 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
    [string]$Ffmpeg,
    [int]$Concurrency = 4
)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
New-Item -ItemType Directory -Force -Path 'out', '.cache' | Out-Null
$remotion = Join-Path $PSScriptRoot 'node_modules/.bin/remotion.cmd'
$flags = @(
    '--codec=h264', '--pixel-format=yuv420p', '--image-format=jpeg', '--jpeg-quality=93',
    '--color-space=bt709', "--concurrency=$Concurrency", '--disable-telemetry', '--log=error'
)
if ($Browser -and ($Mode -ne 'agent' -or $PSBoundParameters.ContainsKey('Browser'))) {
    $flags += "--browser-executable=$Browser"
}

$entry = if ($Mode -eq 'smoke') { 'src/smoke.jsx' } else { 'src/film.jsx' }
$bundle = Join-Path $PSScriptRoot ".cache/render-$Mode"
& $remotion bundle $entry "--out-dir=$bundle" --disable-git-source --disable-telemetry --log=error
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

switch ($Mode) {
    'smoke' { & $remotion render $bundle Smoke out/smoke.mp4 @flags --audio-codec=aac }
    'draft' { & $remotion render $bundle PromoFilm out/animatic.mp4 @flags --audio-codec=aac --scale=0.5 --crf=22 }
    'core' { & $remotion render $bundle EvidenceSilent out/evidence-silent.mp4 @flags --scale=0.5 --crf=19 --muted }
    'final' { & $remotion render $bundle PromoFilm .cache/picture.mp4 @flags --crf=16 --muted }
    'agent' { & $remotion render $bundle RoadIceAgentPromo .cache/agent-picture.mp4 @flags --crf=17 --muted }
}
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
if ($Mode -notin @('final', 'agent')) { return }

if (-not $Ffmpeg) {
    $installed = Get-Command ffmpeg.exe -ErrorAction SilentlyContinue
    if ($installed) {
        $Ffmpeg = $installed.Source
    } else {
        $Ffmpeg = Join-Path (Split-Path $PSScriptRoot) '.cache/finland-reference/video-deps/imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v9.0.2.exe'
    }
}
$picture = if ($Mode -eq 'agent') { '.cache/agent-picture.mp4' } else { '.cache/picture.mp4' }
$mix = if ($Mode -eq 'agent') { 'public/agent-mix.wav' } else { 'public/mix.wav' }
$output = if ($Mode -eq 'agent') { 'out/路观冰哨 Agent.mp4' } else { 'out/这一趟，先去哪座桥.mp4' }
& $Ffmpeg -hide_banner -v error -y -i $picture -i $mix `
    -map 0:v:0 -map 1:a:0 -c:v copy -c:a aac -b:a 192k -ar 48000 -t 90 -movflags +faststart `
    -metadata:s:a:0 language=zho $output
exit $LASTEXITCODE
