# Shared ownership records for the local Windows launchers.
$DemoRoot = Split-Path -Parent $PSScriptRoot
$DemoRuntime = Join-Path $DemoRoot 'frontend/.runtime'

function Get-DemoProcess($record) {
    if (!$record -or $record.pid -lt 1 -or !$record.started -or !$record.image) { return }
    try {
        $process = Get-Process -Id $record.pid -ErrorAction Stop
        if ($process.StartTime.ToUniversalTime().Ticks.ToString() -eq $record.started -and $process.Path -eq $record.image) {
            return $process
        }
    } catch { return }
}

function Read-DemoRecord($name) {
    $path = Join-Path $DemoRuntime "$name.json"
    if (Test-Path -LiteralPath $path -PathType Leaf) {
        Get-Content -LiteralPath $path -Raw | ConvertFrom-Json
    }
}

function Start-DemoProcess($name, $executable, $directory, $arguments, $logs) {
    $null = New-Item -ItemType Directory -Force -Path $logs
    $process = Start-Process -FilePath $executable -WorkingDirectory $directory -ArgumentList $arguments -WindowStyle Hidden `
        -PassThru -RedirectStandardOutput (Join-Path $logs "$name.log") -RedirectStandardError (Join-Path $logs "$name-error.log")
    if (!$process.HasExited) {
        $liveProcess = Get-Process -Id $process.Id -ErrorAction Stop
        $image = if ($liveProcess.Path) { $liveProcess.Path } else { (Get-Command $executable -ErrorAction Stop).Source }
        @{pid=$process.Id; started=$liveProcess.StartTime.ToUniversalTime().Ticks.ToString(); image=$image; logs=$logs} |
            ConvertTo-Json | Set-Content -LiteralPath (Join-Path $DemoRuntime "$name.json") -Encoding UTF8
    }
    return $process
}

function Use-DemoLock([scriptblock]$action) {
    $key = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($DemoRoot.ToLowerInvariant())).Replace('/','_')
    $mutex = [Threading.Mutex]::new($false, "Local\ResearchPilotDemo-$key")
    $locked = $false
    try {
        try { $locked=$mutex.WaitOne([TimeSpan]::FromSeconds(120)) }
        catch [Threading.AbandonedMutexException] { $locked=$true }
        if (!$locked) { throw 'Another demo launcher is active.' }
        & $action
    } finally {
        if ($locked) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }
}

function Start-DemoBot($python) {
    Use-DemoLock {
        $record = Read-DemoRecord 'retail-bot'
        $existingProcess = Get-DemoProcess $record
        if ($existingProcess) {
            Write-Host "Feishu bot already running (PID $($existingProcess.Id)). Logs: $($record.logs)"
            return
        }
        $logs = Join-Path $DemoRuntime ([Guid]::NewGuid().ToString('N'))
        $process = Start-DemoProcess 'retail-bot' $python $DemoRoot '-B -m scripts.run_retail_bot run' $logs
        for ($i=0; $i -lt 50; $i++) {
            $process.Refresh()
            if ($process.HasExited) {
                $reason = Get-Content -LiteralPath (Join-Path $logs 'retail-bot-error.log') -Tail 1
                if ($reason -notmatch '^[A-Z_]+$') { $reason = 'RETAIL_BOT_START_FAILED' }
                throw "Feishu bot unavailable ($reason). Use run_retail_bot.bat configure and then bind for first setup. Logs: $logs"
            }
            if (Select-String -LiteralPath (Join-Path $logs 'retail-bot.log') -Pattern '^Feishu SDK connected;' -Quiet) {
                Write-Host "Feishu SDK connected (PID $($process.Id)). Logs: $logs"
                return
            }
            Start-Sleep -Milliseconds 400
        }
        throw "Feishu SDK has not reported a connection yet. Check archived logs: $logs"
    }
}

function Stop-DemoServices([string[]]$names) {
    Use-DemoLock {
        foreach ($name in $names) {
            $record = Read-DemoRecord $name
            $process = Get-DemoProcess $record
            if (!$process) { Write-Host "$name has no running process owned by this launcher."; continue }
            # The venv python executable can have a child Python process on Windows.
            & taskkill.exe /PID $process.Id /T /F
            if ($LASTEXITCODE -ne 0 -and (Get-DemoProcess $record)) { throw "Could not stop $name." }
        }
    }
}
