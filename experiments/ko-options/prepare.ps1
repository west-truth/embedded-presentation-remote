# Windows SAPI로 같은 문장을 다시 합성한다. 앞의 8개는 이전 실험 음성을 그대로 사용한다.
param([switch]$PagePhrases)
$ErrorActionPreference = 'Stop'
$work = Join-Path $env:LOCALAPPDATA 'team8-voice/evaluation/ko-options'
$old = Join-Path $PSScriptRoot '../natural-voice'
if ($PagePhrases) { $work = Join-Path $work 'phrases' }
[void][IO.Directory]::CreateDirectory("$work/wav")
$cases = @()
foreach ($row in (Get-Content -Raw -Encoding utf8 "$old/stt-transcripts.json" | ConvertFrom-Json)) {
    if ($PagePhrases) { break }
    if ($row.locale -ne 'ko') { continue }
    $answer = if ($row.expected_action -eq 'GOTO') { [string]$row.expected_page } else { $row.expected_action }
    Copy-Item "$old/$($row.wav)" "$work/$($row.wav)" -Force
    $cases += @{ id=$row.id; text=$row.spoken_text; expected=$answer; wav=$row.wav; split='previous' }
}
$lines = @(
    '2|두 번째 장으로 가 주세요', '12|열두 쪽을 다시 띄워 주세요', '22|스물두 번째 페이지 보여 줘',
    '2|이 페이지로 가 줘, 두 번째 페이지', '12|십이 페이지로 이동해 줘', '22|이십이 쪽으로 갈게요',
    '6|육 쪽 열어 줘', '16|열여섯 번째 슬라이드로 가 줘', '26|이십육 쪽을 띄워 주세요',
    '11|열한 번째 페이지로 가자', '21|이십일 쪽으로', '30|삼십 쪽 보여 줄래요',
    'NEXT|다음으로 한 장 넘겨 줘', 'PREVIOUS|직전 슬라이드로 돌아가자',
    'NEXT|이제 다음 페이지 볼게요', 'PREVIOUS|한 장만 뒤로 보내 주세요',
    'NONE|열두 쪽으로 가지 마', 'NONE|두 쪽하고 열두 쪽 중 어디였지',
    'NONE|다음 장은 조금 있다가 볼 거예요', 'NONE|삼십일 페이지 보여 줘',
    'NONE|십육 쪽에 그래프가 있어요', 'NONE|화면 그대로 잠깐 기다려 줘',
    'NONE|앞으로 두 장 넘겨 줘', 'NONE|열한 쪽 아니면 스물한 쪽이었던 것 같아'
)
if ($PagePhrases) {
    $lines = foreach ($pair in @('2|이|두', '6|육|여섯', '10|십|열', '12|십이|열두', '16|십육|열여섯',
                                '20|이십|스무', '21|이십일|스물한', '22|이십이|스물두', '26|이십육|스물여섯', '30|삼십|서른')) {
        $n, $sino, $native = $pair.Split('|')
        "$n|${sino} 페이지 보여 주세요"
        "$n|${native} 번째 페이지 보여 주세요"
    }
}
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SelectVoice('Microsoft Heami Desktop')
$format = [System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(16000, 'Sixteen', 'Mono')
for ($i=0; $i -lt $lines.Count; $i++) {
    $answer, $utterance = $lines[$i].Split('|')
    $id = 'new-{0:D2}' -f ($i+1)
    $s.SetOutputToWaveFile("$work/wav/$id.wav", $format)
    $s.Speak($utterance)
    $s.SetOutputToNull()
    $cases += @{ id=$id; text=$utterance; expected=$answer; wav="wav/$id.wav"; split='new' }
}
$s.Dispose()
[IO.File]::WriteAllText("$work/cases.json", (ConvertTo-Json $cases), [Text.UTF8Encoding]::new($false))
if (-not $PagePhrases) { Copy-Item "$work/cases.json" "$PSScriptRoot/cases.json" -Force }
