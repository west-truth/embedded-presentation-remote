param([switch]$NoTunnel)

$ErrorActionPreference = 'Stop'
$lab = Join-Path $env:LOCALAPPDATA 'team8-voice'
$runtime = Join-Path $lab 'kev/llama-b12676-vulkan/llama-server.exe'
$logs = Join-Path $lab 'service-logs'
[void][IO.Directory]::CreateDirectory($logs)

function Start-Model($port, $modelName, $weights, $options) {
    $url = "http://127.0.0.1:$port/v1/models"
    $known = try { (Invoke-RestMethod $url -TimeoutSec 2).data.id } catch { @() }
    if ($known -contains $modelName) { return }
    if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
        throw "Port $port is already in use by another service."
    }
    $item = Get-Item -LiteralPath $weights
    $arguments = @('-m', $item.Name, '--alias', $modelName, '--host', '127.0.0.1',
                   '--port', $port, '-ngl', '99', '-np', '1', '--no-webui') + $options
    $worker = Start-Process -FilePath $runtime -WorkingDirectory $item.DirectoryName -ArgumentList $arguments `
        -WindowStyle Hidden -PassThru -RedirectStandardOutput "$logs/$modelName.out" `
        -RedirectStandardError "$logs/$modelName.err"
    foreach ($attempt in 1..60) {
        if ($worker.HasExited) { throw "Model startup failed. See $logs/$modelName.err" }
        try { if ((Invoke-RestMethod $url -TimeoutSec 2).data.id -contains $modelName) { return } } catch {}
        Start-Sleep -Milliseconds 750
    }
    throw "Model startup timed out. See $logs/$modelName.err"
}

Start-Model 18764 'kev-4b' (Join-Path $lab 'kev/Kev-4B-Q4_K_M.gguf') @('-c', '2048')
$gemma = Join-Path $env:USERPROFILE '.lmstudio/models/lmstudio-community/gemma-4-E4B-it-GGUF/gemma-4-E4B-it-Q4_K_M.gguf'
Start-Model 18763 'team8-gemma-e4b' $gemma @('-c', '1536', '-b', '256', '-ub', '128',
                                            '--threads', '2', '--threads-batch', '2',
                                            '--reasoning', 'off', '--reasoning-budget', '0')
$python = (Get-Command python).Source
& $python (Join-Path $PSScriptRoot 'decision_server.py') --warmup
if ($LASTEXITCODE) { throw "Model warm-up failed." }

$port = Get-NetTCPConnection -LocalPort 18765 -State Listen -ErrorAction SilentlyContinue
if (-not $port) {
    Start-Process -FilePath $python -WorkingDirectory $PSScriptRoot -ArgumentList @('-u', 'decision_server.py') `
        -WindowStyle Hidden -RedirectStandardOutput "$logs/gateway.out" -RedirectStandardError "$logs/gateway.err"
    Start-Sleep -Milliseconds 600
}
foreach ($model in @('kev','gemma')) {
    $health = Invoke-RestMethod "http://127.0.0.1:18765/health/$model" -TimeoutSec 4
    if ($health.service -ne 'team8-voice' -or $health.model -ne $model) { throw "Unexpected gateway on port 18765." }
}
Write-Output 'PC slide models ready.'
if ($NoTunnel) { return }

$forward = '127.0.0.1:18765:127.0.0.1:18765'
$board = 'team8@100.104.176.13'
$existing = Get-CimInstance Win32_Process -Filter "Name='ssh.exe'" |
    Where-Object { $_.CommandLine -like "*$forward*" -and $_.CommandLine -like "*$board*" }
if ($existing) { Write-Output 'The SSH connection to the Pi is already running.'; return }
Write-Output 'Keep this window open while using PC voice control. Press Ctrl+C to disconnect.'
& ssh -NT -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 `
    -o ServerAliveCountMax=3 -R $forward $board
