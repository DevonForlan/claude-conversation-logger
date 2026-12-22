# Installs or updates the archive worker for the current user. No admin rights. Safe to run again.
# Does not edit settings.json: the Stop hook keeps its existing path, only the script behind it is replaced.
param([string]$Python)
if (-not $Python) { $Python = & python -c "import sys, os; print(os.path.join(sys.base_prefix, 'python.exe'))" }   # never a project's venv
$ErrorActionPreference = 'Stop'
$root = Join-Path $env:USERPROFILE '.claude\cc-archive'
$bin  = Join-Path $root 'bin'
$hook = Join-Path $env:USERPROFILE '.claude\hooks\claude-conversation-logger.js'
New-Item -ItemType Directory -Force $bin, (Join-Path $root 'outbox\pending') | Out-Null

$worker = Join-Path $bin 'cc_archive.py'
if (Get-ScheduledTask -TaskName ClaudeArchiveWorker -ErrorAction SilentlyContinue) { Stop-ScheduledTask -TaskName ClaudeArchiveWorker }
Copy-Item (Join-Path $PSScriptRoot 'cc_archive.py') $worker -Force
Copy-Item (Join-Path $PSScriptRoot 'cc_term_record.py') $bin -Force
if (Test-Path $hook) { Copy-Item $hook "$hook.bak" -Force }
Copy-Item (Join-Path $PSScriptRoot 'claude-conversation-logger.js') $hook -Force

$pythonw = Join-Path (Split-Path $Python) 'pythonw.exe'
$me = "$env:USERDOMAIN\$env:USERNAME"
$who = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited
$common = @{ AllowStartIfOnBatteries = $true; DontStopIfGoingOnBatteries = $true; StartWhenAvailable = $true; MultipleInstances = 'IgnoreNew' }

Register-ScheduledTask -Force -TaskName ClaudeArchiveWorker -Principal $who `
  -Action (New-ScheduledTaskAction -Execute $pythonw -Argument "`"$worker`" worker") `
  -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $me) `
  -Settings (New-ScheduledTaskSettingsSet @common -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)) | Out-Null
Register-ScheduledTask -Force -TaskName ClaudeArchiveWatchdog -Principal $who `
  -Action (New-ScheduledTaskAction -Execute $pythonw -Argument "`"$worker`" watchdog") `
  -Trigger (New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)) `
  -Settings (New-ScheduledTaskSettingsSet @common -ExecutionTimeLimit (New-TimeSpan -Minutes 4)) | Out-Null
Start-ScheduledTask -TaskName ClaudeArchiveWorker

# Optional screen recording: "claude-rec" instead of "claude".
$venv = Join-Path $root 'venv\Scripts\python.exe'
$cmdDir = Join-Path $env:USERPROFILE '.local\bin'
if ((Test-Path $venv) -and (Test-Path $cmdDir)) {
  "@`"$venv`" `"$(Join-Path $bin 'cc_term_record.py')`" claude %*" | Out-File (Join-Path $cmdDir 'claude-rec.cmd') -Encoding ascii
}
'installed'
