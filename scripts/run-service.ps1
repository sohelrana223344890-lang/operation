param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('bot')]
    [string]$Service,
    [string]$PythonPath
)

$ErrorActionPreference = 'Continue'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$BotDir = Join-Path $Root 'bot'
$RuntimeDir = Join-Path $Root 'runtime'
$LogsDir = Join-Path $Root 'logs'
$PidFile = Join-Path $RuntimeDir "$Service.supervisor.pid"
$script:PrintingQr = $false
$utf8 = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8
New-Item -ItemType Directory -Force -Path $RuntimeDir, $LogsDir | Out-Null
Set-Content -LiteralPath $PidFile -Value $PID -Encoding ASCII

function Write-ServiceLog([string]$Line) {
    $dailyLog = Join-Path $LogsDir "$Service-$(Get-Date -Format 'yyyy-MM-dd').log"
    $formatted = "$(Get-Date -Format 'HH:mm:ss') [PID:$PID] $Line"
    Write-Host $formatted
    Add-Content -LiteralPath $dailyLog -Value $formatted -Encoding UTF8
}

function Write-ServiceOutput([string]$Line) {
    if ($Line -eq 'OPERATION_QR_OUTPUT_BEGIN') {
        $script:PrintingQr = $true
        return
    }
    if ($Line -eq 'OPERATION_QR_OUTPUT_END') {
        $script:PrintingQr = $false
        return
    }
    if ($script:PrintingQr) {
        Write-Host $Line
        return
    }
    Write-ServiceLog $Line
}

try {
    $restartCount = 0
    while ($true) {
        Write-ServiceLog "▶ $Service service চালু হচ্ছে (attempt $($restartCount + 1)/4)।"
        if (-not $PythonPath -or -not (Test-Path -LiteralPath $PythonPath)) {
            Write-ServiceLog '❌ Bot virtualenv Python executable পাওয়া যায়নি।'
            exit 2
        }
        Push-Location $BotDir
        try {
            & $PythonPath -u -m app.main 2>&1 | ForEach-Object {
                Write-ServiceOutput ([string]$_)
            }
            $serviceExitCode = $LASTEXITCODE
        }
        finally {
            Pop-Location
        }

        if ($restartCount -ge 3) {
            Write-ServiceLog "❌ $Service ৩ বার restart চেষ্টা করেও চালু হয়নি। Log দেখে সমস্যা ঠিক করে START.bat আবার চালান।"
            break
        }

        $restartCount++
        $delay = [Math]::Min(2 * $restartCount, 6)
        Write-ServiceLog "⚠️ $Service বন্ধ হয়েছে (exit $serviceExitCode); $delay সেকেন্ড পরে restart $restartCount/3 হবে।"
        Start-Sleep -Seconds $delay
    }
}
finally {
    if (Test-Path -LiteralPath $PidFile) {
        $savedPid = (Get-Content -Raw -LiteralPath $PidFile).Trim()
        if ($savedPid -eq [string]$PID) {
            Remove-Item -LiteralPath $PidFile -Force
        }
    }
}
