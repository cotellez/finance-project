# Repair the Finance daily briefing scheduled tasks.
#
# Why this exists (2026-12-03)
# ----------------------------
# Both tasks were registered with the action <Command>python</Command>
# (bare name). Task Scheduler could not resolve "python" and failed the
# run instantly with 0x80070002 (ERROR_FILE_NOT_FOUND) - proven with a
# controlled probe task: bare "python" -> 0x80070002, absolute path ->
# 0x00000000. No STATUS.txt / latest.txt / run.log entry was written
# because Python never started.
#
# This script rewrites the action to the absolute interpreter path and
# removes the battery gates that can silently refuse a run
# (0x800710E0) plus enables "run as soon as possible after a missed
# start" so a 07:00 briefing still runs if the PC was off.
#
# Must run ELEVATED: the existing tasks were registered from an admin
# context, so Set-ScheduledTask returns Access denied otherwise.
#
# Usage (elevated PowerShell):
#   Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File','C:\Users\cotel\projects\finance-project\scripts\fix_scheduled_tasks.ps1'

$ErrorActionPreference = 'Stop'
$log = Join-Path $env:TEMP 'fix_scheduled_tasks.log'

function Write-Log([string]$message) {
    $line = "$(Get-Date -Format o) $message"
    Write-Output $line
    Add-Content -LiteralPath $log -Value $line -Encoding utf8
}

# --- Elevation check ------------------------------------------------------
$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Log 'NOT ELEVATED: re-run this script from an Administrator PowerShell (see header).'
    exit 1
}

$python = 'C:\Users\cotel\AppData\Local\Programs\Python\Python312\python.exe'
$repo = 'C:\Users\cotel\projects\finance-project'
$script = Join-Path $repo 'scripts\daily_review.py'
$tasks = @('Finance Daily Briefing', 'PM Finance Daily Briefing')

if (-not (Test-Path -LiteralPath $python)) { Write-Log "python not found: $python"; exit 1 }
if (-not (Test-Path -LiteralPath $script)) { Write-Log "script not found: $script"; exit 1 }

Write-Log "python: $python"
Write-Log "script: $script"

foreach ($name in $tasks) {
    $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if (-not $task) {
        Write-Log "$name : not found (skipped)"
        continue
    }

    $action = New-ScheduledTaskAction -Execute $python -Argument "-X utf8 `"$script`"" -WorkingDirectory $repo
    $settings = $task.Settings
    $settings.DisallowStartIfOnBatteries = $false
    $settings.StopIfGoingOnBatteries = $false
    $settings.StartWhenAvailable = $true
    $settings.ExecutionTimeLimit = 'PT30M'

    try {
        Set-ScheduledTask -TaskName $name -Action $action -Settings $settings | Out-Null
        $after = Get-ScheduledTask -TaskName $name
        Write-Log ("{0} : OK -> {1} {2}" -f $name, $after.Actions[0].Execute, $after.Actions[0].Arguments)
        Write-Log ("{0} : battery-block={1} catch-up={2} time-limit={3}" -f `
            $name, $after.Settings.DisallowStartIfOnBatteries, $after.Settings.StartWhenAvailable, $after.Settings.ExecutionTimeLimit)
    }
    catch {
        Write-Log ("{0} : FAILED -> {1}" -f $name, $_.Exception.Message)
    }
}

Write-Log 'Done. Log written to: ' + $log
