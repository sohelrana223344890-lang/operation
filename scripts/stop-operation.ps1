$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$RuntimeDir = Join-Path $Root 'runtime'
$runnerPath = Join-Path $PSScriptRoot 'run-service.ps1'
$stopFailed = $false

foreach ($service in @('bot', 'whatsapp')) {
    $pidFile = Join-Path $RuntimeDir "$service.supervisor.pid"
    if (-not (Test-Path -LiteralPath $pidFile)) {
        Write-Host "ℹ️ $service-এর চলমান PID file নেই।" -ForegroundColor Yellow
        continue
    }

    $savedPid = (Get-Content -Raw -LiteralPath $pidFile).Trim()
    if ($savedPid -notmatch '^\d+$') {
        Write-Host "⚠️ $service PID file সঠিক নয়; শুধু ওই file সরানো হয়েছে।" -ForegroundColor Yellow
        Remove-Item -LiteralPath $pidFile -Force
        continue
    }

    $processInfo = Get-CimInstance Win32_Process -Filter "ProcessId = $savedPid" -ErrorAction SilentlyContinue
    if (-not $processInfo) {
        Write-Host "ℹ️ $service আগেই বন্ধ; পুরোনো PID পরিষ্কার করা হলো।" -ForegroundColor Yellow
        Remove-Item -LiteralPath $pidFile -Force
        continue
    }

    $hasRunnerPath = $processInfo.CommandLine.IndexOf(
        $runnerPath,
        [StringComparison]::OrdinalIgnoreCase
    ) -ge 0
    $hasServiceArgument = $processInfo.CommandLine.IndexOf(
        "-Service $service",
        [StringComparison]::OrdinalIgnoreCase
    ) -ge 0
    if (-not $hasRunnerPath -or -not $hasServiceArgument) {
        Write-Host "❌ PID যাচাই মেলেনি; নিরাপত্তার জন্য $service process বন্ধ করা হয়নি।" -ForegroundColor Red
        $stopFailed = $true
        continue
    }

    & taskkill.exe /PID ([int]$savedPid) /T /F | Out-Null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "✅ $service এবং তার child process বন্ধ হয়েছে।" -ForegroundColor Green
        Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
    }
    else {
        Write-Host "❌ $service process বন্ধ করা যায়নি।" -ForegroundColor Red
        $stopFailed = $true
    }
}

if ($stopFailed) {
    exit 1
}
