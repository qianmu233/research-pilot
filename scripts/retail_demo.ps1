param([ValidateSet('Bot','Stop','StopBot')][string]$Mode='Bot')
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/demo_services.ps1"

if ($Mode -eq 'Stop') {
    Stop-DemoServices @('retail-bot','frontend','backend')
} elseif ($Mode -eq 'StopBot') {
    Stop-DemoServices @('retail-bot')
} else {
    $python = $env:RESEARCH_PYTHON
    if (!$python) { $python = (Get-Command python.exe -ErrorAction Stop).Source }
    Start-DemoBot $python
}
