param([switch]$NoBrowser, [switch]$SkipFrontendBuild)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$app = 'research-pilot-workbench'
if ($env:RESEARCH_PLATFORM_ENABLED -eq '1') {
    foreach ($line in Get-Content -LiteralPath $env:RESEARCH_SKILLS_CONFIG) {
        if ($line -match '^(RESEARCH_PORT|DEMO_FRONTEND_PORT)=([0-9]{1,5})$' -and ![Environment]::GetEnvironmentVariable($Matches[1])) {
            [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2])
        }
    }
}
$frontPort = if ($env:DEMO_FRONTEND_PORT) { [int]$env:DEMO_FRONTEND_PORT } elseif ($env:RESEARCH_PLATFORM_ENABLED -eq '1') { 5180 } else { 5171 }
if ($frontPort -lt 1024 -or $frontPort -gt 65535) { throw 'Invalid frontend port.' }
$front = "http://127.0.0.1:$frontPort"
. (Join-Path $root 'scripts/demo_services.ps1')
$runtime = $DemoRuntime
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
    if ($env:RESEARCH_MODEL_SWITCH -eq '1' -and $health -and $health.instance -ne $env:RESEARCH_INSTANCE) {
        throw "Existing service does not match this platform profile and history. Close the previous ResearchPilot API first."
    }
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

    if ($env:RESEARCH_MODEL_SWITCH -eq '1') {
        $env:RESEARCH_SKILLS_CONFIG = (Resolve-Path -LiteralPath $env:RESEARCH_SKILLS_CONFIG).Path
        $env:RESEARCH_DATA_DIR = [IO.Path]::GetFullPath($env:RESEARCH_DATA_DIR)
        $profileStamp = (Get-Item -LiteralPath $env:RESEARCH_SKILLS_CONFIG).LastWriteTimeUtc.Ticks
        $identity = "$($env:RESEARCH_DATA_DIR)|$($env:RESEARCH_SKILLS_CONFIG)|$frontPort|accounts-v5-local|$profileStamp|$($env:NODE_ENV)|$($env:HOST)|$($env:UVICORN_HOST)|$($env:RESEARCH_ACCOUNTS)|$($env:RESEARCH_DEPLOYMENT)|$($env:APP_ENV)|$($env:RESEARCH_ENV)|$($env:ENVIRONMENT)|$($env:RESEARCH_HOST)".ToLowerInvariant()
        $sha = [Security.Cryptography.SHA256]::Create()
        $env:RESEARCH_INSTANCE = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($identity))).Replace('-','')
        $sha.Dispose()
    }
    $previewState = Read-Json "$front/__demo_status"
    if ($previewState.app -ne $app) {
        Assert-FreePort $frontPort 'Frontend'
        $previewState = $null
    }
    $port = if ($env:RESEARCH_PORT) { [int]$env:RESEARCH_PORT } elseif ($env:RESEARCH_PLATFORM_ENABLED -eq '1') { 8040 } else { 8027 }
    if ($port -lt 1024 -or $port -gt 65535 -or $port -eq $frontPort) { throw 'Invalid backend port.' }
    $localProfile = Join-Path $root '.env.local-first'
    if ($env:RESEARCH_PLATFORM_ENABLED -eq '1' -and $port -eq 8040 -and
        $env:RESEARCH_SKILLS_CONFIG -ne $localProfile -and
        !(Test-Path -LiteralPath (Join-Path $env:RESEARCH_DATA_DIR 'tasks.sqlite3'))) {
        throw 'Historical tasks.sqlite3 not found. Refusing to start an empty workbench.'
    }
    $env:DEMO_FRONTEND_PORT = "$frontPort"
    $backend = "http://127.0.0.1:$port"
    Assert-PreviewTarget $previewState $backend
    $python = $env:RESEARCH_PYTHON
    if (!$python) {
        $python = @((Join-Path $root '.venv/Scripts/python.exe'), (Join-Path $root '../../.venv/Scripts/python.exe')) |
            Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    }
    if (!$python) { $python = (Get-Command python.exe -ErrorAction Stop).Source }
    if (!(Test-Api $backend)) {
        Assert-FreePort $port 'ResearchPilot API'
        $env:RESEARCH_PORT = "$port"
        $env:PYTHONUTF8 = '1'
        if (Get-DemoProcess (Read-DemoRecord 'backend')) { throw 'This worktree already has a managed backend. Stop it before starting a different instance.' }
        $service = Start-DemoProcess 'backend' $python $root '-m scripts.run_skills_demo' $log
        Wait-Ready { Test-Api $backend } $service 'ResearchPilot API' 'backend'
    }
    Write-Host "ResearchPilot API ready at $backend"
    if ($env:RESEARCH_LOCAL_FIRST -eq '1') {
        $status = Read-Json "$backend/health"
        Write-Host "Retrieval: $($status.retrieval_backend) | ERP connector: $($status.erp_enabled) | Sandbox: $($status.sandbox_enabled) | Feishu: $($status.feishu_mode)"
        try {
            $models = (Invoke-RestMethod 'http://127.0.0.1:11434/api/tags' -TimeoutSec 3).models
            Write-Host "Ollama API ready. Installed: $($models.name -join ', ')"
        } catch { Write-Host "Ollama offline. Open Model Management after installation or restart." }
    }

    # Do not pass backend model credentials into Vite, npm or the browser.
    Remove-Item Env:RESEARCH_OPENAI_API_KEY,Env:RESEARCH_COMPAT_API_KEY,Env:RESEARCH_RETAIL_BOT_APP_SECRET -ErrorAction SilentlyContinue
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
        $arguments = '"' + $vite + '" preview --configLoader native --host 127.0.0.1 --port ' + $frontPort
        if (Get-DemoProcess (Read-DemoRecord 'frontend')) { throw 'This worktree already has a managed frontend. Stop it before starting a different instance.' }
        $preview = Start-DemoProcess 'frontend' $node $PSScriptRoot $arguments $log
        Wait-Ready { Test-Preview $backend } $preview 'Frontend' 'frontend'
    }
    Write-Host "Frontend ready at $front"
    if (!$NoBrowser) { Start-Process $front }
    if ($env:RESEARCH_RETAIL_BOT -eq '1') {
        try { Start-DemoBot $python }
        catch { Write-Warning $_.Exception.Message }
    }
} finally {
    if ($acquired) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
