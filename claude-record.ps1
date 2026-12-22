# Loaded by the PowerShell profile: "claude" in an interactive terminal is recorded.
# An alias to a real program, not a function: PowerShell functions swallow the "--" argument.
# Skip once: $env:CC_NO_RECORD = 1. Remove: delete the marked line in $PROFILE.
$ccRecorder = Join-Path $env:USERPROFILE '.claude\cc-archive\venv\Scripts\claude-recorded.exe'
if (Test-Path $ccRecorder) { Set-Alias -Name claude -Value $ccRecorder -Scope Global }
Remove-Variable ccRecorder
