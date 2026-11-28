$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$speaker = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $speaker.SelectVoice('Microsoft Heami Desktop')
    $format = [System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(16000, 'Sixteen', 'Mono')
    $cases = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'cases.json') -Encoding UTF8 -Raw | ConvertFrom-Json
    foreach ($case in $cases) {
        if ($case.source -notlike '*new fixture*') { continue }
        $speaker.SetOutputToWaveFile((Join-Path $PSScriptRoot $case.wav), $format)
        $speaker.Speak($case.text)
        $speaker.SetOutputToNull()
    }
} finally {
    $speaker.Dispose()
}
Write-Output 'Synthetic Korean fixture audio created.'
