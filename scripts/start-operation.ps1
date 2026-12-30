$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$BotDir = Join-Path $Root 'bot'
$BridgeDir = Join-Path $Root 'whatsapp_bridge'
$RuntimeDir = Join-Path $Root 'runtime'
$LogsDir = Join-Path $Root 'logs'

function Stop-WithMessage([string]$Message) {
    Write-Host "❌ $Message" -ForegroundColor Red
    exit 1
}

function Resolve-Python {
    $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($launcher) {
        return @{
            Path = $launcher.Source
            Prefix = @('-3')
        }
    }
    $python = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($python) {
        return @{
            Path = $python.Source
            Prefix = @()
        }
    }
    return $null
}

function Get-EnvValue([string]$Name) {
    $pattern = '(?m)^\s*' + [regex]::Escape($Name) + '\s*=\s*(.*?)\s*$'
    $match = [regex]::Match((Get-Content -Raw -LiteralPath $EnvFile), $pattern)
    if (-not $match.Success) {
        return ''
    }
    return $match.Groups[1].Value.Trim().Trim('"').Trim("'")
}

function Test-Environment {
    $invalid = @()
    foreach ($name in @('BOT_TOKEN', 'ADMIN_PASSWORD', 'EMPLOYEE_PASSWORD', 'MASTER_ADMIN_PASSWORD')) {
        $value = Get-EnvValue $name
        if ([string]::IsNullOrWhiteSpace($value) -or $value -like 'put_your_*' -or $value -like 'change_this_*') {
            $invalid += $name
        }
    }
    return $invalid
}

function Get-FileHashValue([string[]]$Paths) {
    $parts = foreach ($path in $Paths) {
        (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash
    }
    return ($parts -join ':')
}

function Wait-ServiceReady([string]$Name, [int]$ProcessId) {
    $logPath = Join-Path $LogsDir "$Name-$(Get-Date -Format 'yyyy-MM-dd').log"
    $readyPattern = switch ($Name) {
        'bot' { 'Run polling for bot @' }
        'whatsapp' {
            'WhatsApp QR is available to the Master Admin in Telegram\.|WhatsApp connected \(listen-only\)\.'
        }
    }

    for ($check = 0; $check -lt 90; $check++) {
        $process = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction SilentlyContinue
        if (-not $process) {
            return $false
        }
        if (Test-Path -LiteralPath $logPath) {
            $ready = Select-String -LiteralPath $logPath -Pattern "\[PID:$ProcessId\].*($readyPattern)" -Quiet -ErrorAction SilentlyContinue
            if ($ready) {
                return $true
            }
        }
        Start-Sleep -Seconds 1
    }
    return $false
}

function Start-ServiceWindow([string]$Name, [string]$PythonPath) {
    $pidPath = Join-Path $RuntimeDir "$Name.supervisor.pid"
    if (Test-Path -LiteralPath $pidPath) {
        $savedPid = (Get-Content -Raw -LiteralPath $pidPath).Trim()
        $existing = Get-CimInstance Win32_Process -Filter "ProcessId = $savedPid" -ErrorAction SilentlyContinue
        if ($existing -and $existing.CommandLine -match 'run-service\.ps1' -and $existing.CommandLine -match "-Service\s+$Name(\s|$)") {
            Write-Host "ℹ️ $Name আগেই চালু আছে। STOP.bat দিয়ে বন্ধ করে আবার শুরু করুন।" -ForegroundColor Yellow
            return $true
        }
        Remove-Item -LiteralPath $pidPath -Force -ErrorAction SilentlyContinue
    }

    $runner = Join-Path $PSScriptRoot 'run-service.ps1'
    $arguments = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -Service {1}' -f $runner, $Name
    if ($Name -eq 'bot') {
        $arguments += ' -PythonPath "{0}"' -f $PythonPath
    }
    $window = Start-Process -FilePath 'powershell.exe' -ArgumentList $arguments -WorkingDirectory $Root -PassThru
    $supervisorStarted = $false
    for ($check = 0; $check -lt 20; $check++) {
        Start-Sleep -Milliseconds 250
        if (Test-Path -LiteralPath $pidPath) {
            $supervisorStarted = (Get-Content -Raw -LiteralPath $pidPath).Trim() -eq [string]$window.Id
            if ($supervisorStarted) {
                break
            }
        }
    }
    if ($supervisorStarted) {
        if (Wait-ServiceReady $Name $window.Id) {
            Write-Host "✅ $Name service ready (PID $($window.Id))." -ForegroundColor Green
            return $true
        }
        Write-Host "❌ $Name service ৯০ সেকেন্ডে ready হয়নি। $LogsDir-এর log দেখুন।" -ForegroundColor Red
        return $false
    }
    Write-Host "❌ $Name window শুরু হয়নি। $LogsDir-এর log দেখুন।" -ForegroundColor Red
    return $false
}

Set-Location $Root
New-Item -ItemType Directory -Force -Path $RuntimeDir, $LogsDir | Out-Null

$legacyWhatsappPidPath = Join-Path $RuntimeDir 'whatsapp.supervisor.pid'
if (Test-Path -LiteralPath $legacyWhatsappPidPath) {
    $legacyWhatsappPid = (Get-Content -Raw -LiteralPath $legacyWhatsappPidPath).Trim()
    $legacyWhatsappProcess = Get-CimInstance Win32_Process -Filter "ProcessId = $legacyWhatsappPid" -ErrorAction SilentlyContinue
    if ($legacyWhatsappProcess -and $legacyWhatsappProcess.CommandLine -match 'run-service\.ps1' -and $legacyWhatsappProcess.CommandLine -match '-Service\s+whatsapp(\s|$)') {
        Stop-WithMessage 'পুরোনো আলাদা WhatsApp service এখনো চলছে। আগে STOP.bat চালান; নতুন bot নিজেই bridge চালাবে।'
    }
    Remove-Item -LiteralPath $legacyWhatsappPidPath -Force -ErrorAction SilentlyContinue
}

$python = Resolve-Python
if (-not $python) {
    Write-Host '❌ Python 3 পাওয়া যায়নি। https://www.python.org/downloads/windows/ থেকে Python 3.11 বা নতুন সংস্করণ ইনস্টল করুন; installer-এ "Add Python to PATH" টিক দিন।' -ForegroundColor Red
    exit 1
}
$pythonPrefix = $python.Prefix
$pythonVersion = & $python.Path @pythonPrefix --version 2>&1
if ($LASTEXITCODE -ne 0) {
    Stop-WithMessage 'Python চালানো যাচ্ছে না। Python 3 ইনস্টলেশন যাচাই করুন।'
}
$pythonVersionMatch = [regex]::Match([string]$pythonVersion, 'Python\s+(\d+)\.(\d+)')
if (-not $pythonVersionMatch.Success -or [int]$pythonVersionMatch.Groups[1].Value -ne 3 -or [int]$pythonVersionMatch.Groups[2].Value -lt 11) {
    Stop-WithMessage 'Python 3.11 বা নতুন সংস্করণ প্রয়োজন। https://www.python.org/downloads/windows/ থেকে আপডেট করুন।'
}
Write-Host "✅ $pythonVersion পাওয়া গেছে।" -ForegroundColor Green

$node = Get-Command node.exe -ErrorAction SilentlyContinue
$npm = Get-Command npm.cmd -ErrorAction SilentlyContinue
if (-not $node -or -not $npm) {
    Write-Host '❌ Node.js/npm পাওয়া যায়নি। https://nodejs.org/en/download থেকে LTS সংস্করণ ইনস্টল করে PC restart করুন।' -ForegroundColor Red
    exit 1
}
$nodeVersion = & $node.Source --version 2>&1
if ($LASTEXITCODE -ne 0) {
    Stop-WithMessage 'Node.js চালানো যাচ্ছে না। Node.js installation যাচাই করুন।'
}
$nodeVersionMatch = [regex]::Match([string]$nodeVersion, '^v?(\d+)')
if (-not $nodeVersionMatch.Success -or [int]$nodeVersionMatch.Groups[1].Value -lt 20) {
    Stop-WithMessage 'Node.js 20 বা নতুন LTS সংস্করণ প্রয়োজন। https://nodejs.org/en/download থেকে আপডেট করুন।'
}
Write-Host "✅ Node.js $nodeVersion পাওয়া গেছে।" -ForegroundColor Green

$EnvFile = Join-Path $BotDir '.env'
$ExampleEnv = Join-Path $BotDir '.env.example'
if (-not (Test-Path -LiteralPath $EnvFile)) {
    Copy-Item -LiteralPath $ExampleEnv -Destination $EnvFile
    Write-Host '📝 bot\.env তৈরি হয়েছে। টোকেন ও তিনটি পাসওয়ার্ড বসিয়ে Notepad বন্ধ করুন।' -ForegroundColor Yellow
    Start-Process -FilePath 'notepad.exe' -ArgumentList "`"$EnvFile`"" -Wait
}
$invalidSettings = Test-Environment
if ($invalidSettings.Count -gt 0) {
    Write-Host "📝 bot\.env-এ টোকেন/পাসওয়ার্ড বসান: $($invalidSettings -join ', ')" -ForegroundColor Yellow
    Start-Process -FilePath 'notepad.exe' -ArgumentList "`"$EnvFile`"" -Wait
    $invalidSettings = Test-Environment
}
if ($invalidSettings.Count -gt 0) {
    Stop-WithMessage "bot\.env এখনো সম্পূর্ণ নয়: $($invalidSettings -join ', '). আসল টোকেন/পাসওয়ার্ড কোডে লিখবেন না।"
}

$venvPython = Join-Path $BotDir '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $venvPython)) {
    Write-Host '⏳ Python virtual environment তৈরি হচ্ছে...'
    Push-Location $BotDir
    try {
        & $python.Path @pythonPrefix -m venv '.venv'
        if ($LASTEXITCODE -ne 0) {
            Stop-WithMessage 'Python virtual environment তৈরি হয়নি। Python installation যাচাই করুন।'
        }
    }
    finally {
        Pop-Location
    }
}

$requirements = Join-Path $BotDir 'requirements.txt'
$pythonMarker = Join-Path $BotDir '.venv\operation-requirements.sha256'
$pythonHash = Get-FileHashValue @($requirements)
if (-not (Test-Path -LiteralPath $pythonMarker) -or (Get-Content -Raw -LiteralPath $pythonMarker).Trim() -ne $pythonHash) {
    Write-Host '⏳ Python packages ইনস্টল/আপডেট হচ্ছে...'
    & $venvPython -m pip install -r $requirements
    if ($LASTEXITCODE -ne 0) {
        Stop-WithMessage 'Python package install ব্যর্থ। ইন্টারনেট সংযোগ ও উপরের pip error দেখুন।'
    }
    Set-Content -LiteralPath $pythonMarker -Value $pythonHash -Encoding ASCII
}
else {
    Write-Host '✅ Python packages আগে থেকেই প্রস্তুত।' -ForegroundColor Green
}

$lockFile = Join-Path $BridgeDir 'package-lock.json'
$nodeModules = Join-Path $BridgeDir 'node_modules'
$nodeMarker = Join-Path $nodeModules '.operation-package-lock.sha256'
if (-not (Test-Path -LiteralPath $lockFile)) {
    Stop-WithMessage 'whatsapp_bridge\package-lock.json পাওয়া যায়নি। Repo-তে package lock যোগ করুন।'
}
$nodeHash = Get-FileHashValue @($lockFile)
if (-not (Test-Path -LiteralPath $nodeMarker) -or (Get-Content -Raw -LiteralPath $nodeMarker).Trim() -ne $nodeHash) {
    Write-Host '⏳ WhatsApp bridge-এর Node packages ইনস্টল/আপডেট হচ্ছে...'
    Push-Location $BridgeDir
    try {
        & $npm.Source ci --ignore-scripts
        if ($LASTEXITCODE -ne 0) {
            Stop-WithMessage 'Node package install ব্যর্থ। ইন্টারনেট সংযোগ ও উপরের npm error দেখুন।'
        }
    }
    finally {
        Pop-Location
    }
    Set-Content -LiteralPath $nodeMarker -Value $nodeHash -Encoding ASCII
}
else {
    Write-Host '✅ Node packages আগে থেকেই প্রস্তুত।' -ForegroundColor Green
}

$siteExcel = Join-Path $Root 'ON AIR SITES DETAILS _250630.xlsx'
$keyExcel = Join-Path $Root '.xlsx'
$importMarker = Join-Path $BotDir 'data\startup-import.sha256'
if ((Test-Path -LiteralPath $siteExcel) -and (Test-Path -LiteralPath $keyExcel)) {
    $excelHash = Get-FileHashValue @($siteExcel, $keyExcel)
    $lastImportHash = if (Test-Path -LiteralPath $importMarker) {
        (Get-Content -Raw -LiteralPath $importMarker).Trim()
    } else {
        ''
    }
    if ($lastImportHash -ne $excelHash) {
        Write-Host '⏳ Excel থেকে Site ও Key ডাটাবেসে import হচ্ছে...'
        Push-Location $BotDir
        try {
            & $venvPython -m app.import_excel --sites $siteExcel --keys $keyExcel
            if ($LASTEXITCODE -ne 0) {
                Stop-WithMessage 'Excel import ব্যর্থ। workbook-এর নাম/format এবং importer error দেখুন।'
            }
        }
        finally {
            Pop-Location
        }
        Set-Content -LiteralPath $importMarker -Value $excelHash -Encoding ASCII
        Write-Host '✅ Excel import সম্পন্ন।' -ForegroundColor Green
    }
    else {
        Write-Host '✅ Excel data আগেই import হয়েছে; workbook বদলায়নি।' -ForegroundColor Green
    }
}
else {
    Write-Host 'ℹ️ Root-এ দুটি Excel workbook একসাথে পাওয়া যায়নি; Excel import বাদ দেওয়া হয়েছে।' -ForegroundColor Yellow
}

Write-Host ''
Write-Host '✅ Python ও Node setup সম্পন্ন। নিচের bot window-তে live log দেখুন।' -ForegroundColor Green
if (-not (Start-ServiceWindow 'bot' $venvPython)) {
    Stop-WithMessage 'Telegram bot polling শুরু হয়নি। Log ঠিক করে START.bat আবার চালান।'
}
Write-Host 'ℹ️ WhatsApp bridge bot থেকেই চালু/বন্ধ হবে। Master Admin → WhatsApp Connect দিয়ে QR scan করুন।' -ForegroundColor Cyan
