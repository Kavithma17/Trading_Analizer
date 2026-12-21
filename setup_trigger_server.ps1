$ErrorActionPreference = "Stop"

# Starts analyzer.trigger (the cron-job.org trigger server) every time you sign in to Windows.
# Tailscale Funnel forwards https://<laptop>.ts.net to it on 127.0.0.1:8766.

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$pythonw = Join-Path $root ".venv\Scripts\pythonw.exe"
$taskName = "Trading Analyzer Trigger Server"

if (-not (Test-Path $pythonw)) {
    throw "Project Python was not found. Set up the project environment first."
}

$action = New-ScheduledTaskAction `
    -Execute $pythonw `
    -Argument "-m analyzer.trigger" `
    -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User ([Security.Principal.WindowsIdentity]::GetCurrent().Name)
$principal = New-ScheduledTaskPrincipal `
    -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) `
    -LogonType Interactive `
    -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet `
    -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask `
    -TaskName $taskName `
    -Action $action `
    -Trigger $trigger `
    -Principal $principal `
    -Settings $settings `
    -Description "Runs the trigger server that lets cron-job.org start the 4-hour scan (via Tailscale Funnel)." `
    -Force | Out-Null

Write-Host "Installed scheduled task: $taskName (starts when you sign in)"
