param([switch]$NoBrowser, [switch]$SkipFrontendBuild)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$app = 'research-pilot-workbench'
$frontPort = 5171
$front = "http://127.0.0.1:$frontPort"
$runtime = Join-Path $PSScriptRoot '.runtime'
$log = Join-Path $runtime ([Guid]::NewGuid().ToString('N'))

function Read-Json($uri) {
    try { return Invoke-RestMethod -Uri $uri -TimeoutSec 3 } catch { return $null }
}

function Test-Page($uri, $marker) {
    try {
        $page = Invoke-WebRequest -Uri $uri -UseBasicParsing -TimeoutSec 3
        return $page.StatusCode -eq 200 -and $page.Content.Contains($marker)
    } catch { return $false }
}

function Assert-FreePort([int]$port, [string]$service) {
    $listeners = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    if ($listeners.Port -contains $port) {
        $owners = @(netstat.exe -ano -p TCP | Select-String ":$port\s+\S+\s+LISTENING\s+(\d+)" |
            ForEach-Object { $_.Matches[0].Groups[1].Value } | Sort-Object -Unique)
        $detail = if ($owners) { ' (PID: ' + ($owners -join ', ') + ')' } else { '' }
        throw "$service cannot use port $port${detail}: the existing listener did not identify as this service."
    }
}

function Assert-PreviewTarget($status, $backend) {
    if ($status -and $status.backend -ne $backend) {
        throw "Port $frontPort is already serving $app with backend $($status.backend). Requested $backend. Stop that project preview before switching the backend."
    }
}

function Start-LoggedProcess($executable, $workingDirectory, $arguments, $name) {
    $null = New-Item -ItemType Directory -Force -Path $log
    $process = Start-Process -FilePath $executable -WorkingDirectory $workingDirectory -ArgumentList $arguments `
        -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $log "$name.log") `
        -RedirectStandardError (Join-Path $log "$name-error.log")
    [ordered]@{pid=$process.Id; executable=$executable; workingDirectory=$workingDirectory; arguments=$arguments;
        frontend=$front; backend=$backend; startedAt=(Get-Date -Format o)} |
        ConvertTo-Json | Set-Content -LiteralPath (Join-Path $log "$name-start.json") -Encoding UTF8
    return $process
}

function Wait-Ready([scriptblock]$test, $process, [string]$name, [string]$kind) {
    $deadline = [DateTime]::UtcNow.AddSeconds(100)
    do {
        if ($process.HasExited) {
            $detail = if ($kind -eq 'frontend') {
                @(Get-Content -LiteralPath (Join-Path $log 'frontend-error.log') -Tail 8 -ErrorAction SilentlyContinue) -join "`n"
            } else { '' }
            throw "$name exited during startup (exit code $($process.ExitCode), PID $($process.Id)). Logs: $log`n$detail"
        }
        if (& $test) { return }
        Start-Sleep -Milliseconds 350
    } while ([DateTime]::UtcNow -lt $deadline)
    if (!$process.HasExited) { Stop-Process -InputObject $process }
    throw "$name readiness check timed out. Logs: $log"
}

function Test-Api($base) {
    $health = Read-Json "$base/health"
    return $health.status -eq 'ok' -and $health.skills_enabled -eq $true -and $health.workbench_mode -eq $true
}

function Test-Preview($backend) {
    $status = Read-Json "$front/__demo_status"
    return $status.app -eq $app -and $status.backend -eq $backend -and
        (Test-Page $front '<div id="root"></div>') -and (Test-Api $front)
}

function Test-CurrentBuild {
    if (!(Test-Path -LiteralPath 'dist/index.html' -PathType Leaf)) { return $false }
    $index = Get-Item -LiteralPath 'dist/index.html'
    $bundles = [regex]::Matches([IO.File]::ReadAllText($index.FullName), '(?:src|href)="/(assets/[^"]+)"')
    if (!$bundles.Count) { return $false }
    foreach ($asset in $bundles) {
        if (!(Test-Path -LiteralPath (Join-Path 'dist' $asset.Groups[1].Value) -PathType Leaf)) { return $false }
    }
    if ($SkipFrontendBuild) { return $true }
    $inputs = @(Get-Item -LiteralPath 'src','index.html','package.json','package-lock.json','vite.config.js')
    $inputs += @(Get-ChildItem -LiteralPath 'src' -Recurse)
    if (Test-Path -LiteralPath 'public') {
        $inputs += Get-Item -LiteralPath 'public'
        $inputs += @(Get-ChildItem -LiteralPath 'public' -Recurse)
    }
    $inputs += @('benchmarks/retail_final/summary.json','benchmarks/retail_final/recovery.json','benchmarks/retail_final/retail-live-report.md','benchmarks/retail_final/retail-live-chart.png','benchmarks/retrieval_resume_v1/summary.json' |
        ForEach-Object { Get-Item -LiteralPath (Join-Path $root $_) })

    return !($inputs | Where-Object LastWriteTimeUtc -gt $index.LastWriteTimeUtc | Select-Object -First 1)
}

# Serialize launchers on this desktop. Existing listeners are inspected before any build or spawn.
$mutex = [Threading.Mutex]::new($false, "Local\DemoFrontend$frontPort")
$acquired = $false
try {
    try { $acquired = $mutex.WaitOne([TimeSpan]::FromMinutes(7)) }
    catch [Threading.AbandonedMutexException] { $acquired = $true }
    if (!$acquired) { throw "Another launcher is still preparing $app." }

    $previewState = Read-Json "$front/__demo_status"
    if ($previewState.app -ne $app) {
        Assert-FreePort $frontPort 'Frontend'
        $previewState = $null
    }
    $port = if ($env:RESEARCH_PORT) { [int]$env:RESEARCH_PORT } else { 8027 }
    $backend = "http://127.0.0.1:$port"
    Assert-PreviewTarget $previewState $backend
    if (!(Test-Api $backend)) {
        Assert-FreePort $port 'ResearchPilot API'
        $python = $env:RESEARCH_PYTHON
        if (!$python) {
            $python = @((Join-Path $root '.venv/Scripts/python.exe'), (Join-Path $root '../../.venv/Scripts/python.exe')) |
                Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
        }
        if (!$python) { $python = (Get-Command python.exe -ErrorAction Stop).Source }
        $env:RESEARCH_PORT = "$port"
        $env:PYTHONUTF8 = '1'
        $service = Start-LoggedProcess $python $root '-m scripts.run_skills_demo' 'backend'
        Wait-Ready { Test-Api $backend } $service 'ResearchPilot API' 'backend'
    }
    Write-Host "ResearchPilot API ready at $backend"

    $node = (Get-Command node.exe -ErrorAction Stop).Source
    $vite = Join-Path $PSScriptRoot 'node_modules/vite/bin/vite.js'
    Push-Location $PSScriptRoot
    try {
        if (!(Test-Path -LiteralPath $vite)) {
            $npm = (Get-Command npm.cmd -ErrorAction Stop).Source
            & $npm ci --no-audit --no-fund --ignore-scripts
            if ($LASTEXITCODE -ne 0) { throw 'Frontend dependency installation failed' }
        }
        if (Test-CurrentBuild) {
            Write-Host 'Reusing frontend build.'
        } else {
            & $node $vite build --configLoader native
            if ($LASTEXITCODE -ne 0) { throw 'Frontend build failed' }
        }
    } finally { Pop-Location }

    if ($previewState) {
        if (!(Test-Preview $backend)) { throw "The existing preview at $front failed its backend readiness check." }
        Write-Host "Reusing frontend preview at $front"
    } else {
        $env:DEMO_BACKEND_URL = $backend
        $arguments = '"' + $vite + '" preview --configLoader native'
        $preview = Start-LoggedProcess $node $PSScriptRoot $arguments 'frontend'
        Wait-Ready { Test-Preview $backend } $preview 'Frontend' 'frontend'
    }
    Write-Host "Frontend ready at $front"
    if (!$NoBrowser) { Start-Process $front }
} finally {
    if ($acquired) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
