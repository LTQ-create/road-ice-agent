param(
    [Parameter(Mandatory)][string]$Text,
    [Parameter(Mandatory)][string]$OutputPath,
    [double]$Rate = 1.06
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$synthType = [Windows.Media.SpeechSynthesis.SpeechSynthesizer,Windows.Media.SpeechSynthesis,ContentType=WindowsRuntime]
$streamType = [Windows.Media.SpeechSynthesis.SpeechSynthesisStream,Windows.Media.SpeechSynthesis,ContentType=WindowsRuntime]
$voice = $synthType::AllVoices | Where-Object { $_.DisplayName -eq 'Microsoft Kangkang' } | Select-Object -First 1
if (-not $voice) { throw 'Microsoft Kangkang is unavailable in Windows Speech Synthesis.' }
$synth = [Activator]::CreateInstance($synthType)
try {
    $synth.Voice = $voice
    $synth.Options.SpeakingRate = $Rate
    $toTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name.StartsWith('IAsyncOperation')
    } | Select-Object -First 1
    $operation = $synth.SynthesizeTextToStreamAsync($Text)
    $task = $toTask.MakeGenericMethod($streamType).Invoke($null, @($operation))
    $task.Wait()
    $stream = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($task.Result)
    $target = [IO.File]::Create([IO.Path]::GetFullPath($OutputPath))
    try { $stream.CopyTo($target) } finally { $target.Dispose(); $stream.Dispose() }
} finally { $synth.Dispose() }
