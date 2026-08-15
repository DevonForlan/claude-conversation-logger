param(
    [string]$SettingsPath = (Join-Path $env:USERPROFILE ".claude\settings.json"),
    [string]$HooksDir = (Join-Path $env:USERPROFILE ".claude\hooks")
)

$sourceScript = Join-Path $PSScriptRoot "claude-conversation-logger.js"
if (-not (Test-Path $sourceScript)) {
    Write-Error "Could not find $sourceScript. Make sure install.ps1 and claude-conversation-logger.js are in the same folder."
    exit 1
}

$nodeExe = (Get-Command node -ErrorAction SilentlyContinue).Source
if (-not $nodeExe) {
    Write-Error "Could not find 'node' on PATH. Install Node.js first: https://nodejs.org/"
    exit 1
}

New-Item -ItemType Directory -Path $HooksDir -Force | Out-Null
$destScript = Join-Path $HooksDir "claude-conversation-logger.js"
Copy-Item -Path $sourceScript -Destination $destScript -Force
Write-Output "Copied logger script to $destScript"

$hookEntry = [ordered]@{
    hooks = @(
        [ordered]@{
            type    = "command"
            command = $nodeExe
            args    = @($destScript)
            timeout = 15
            async   = $true
        }
    )
}

if (Test-Path $SettingsPath) {
    $settings = Get-Content $SettingsPath -Raw | ConvertFrom-Json
} else {
    New-Item -ItemType Directory -Path (Split-Path $SettingsPath -Parent) -Force | Out-Null
    $settings = [PSCustomObject]@{}
}

if (-not ($settings.PSObject.Properties.Name -contains "hooks")) {
    $settings | Add-Member -NotePropertyName "hooks" -NotePropertyValue ([PSCustomObject]@{})
}
if (-not ($settings.hooks.PSObject.Properties.Name -contains "Stop")) {
    $settings.hooks | Add-Member -NotePropertyName "Stop" -NotePropertyValue @()
}

$alreadyInstalled = $settings.hooks.Stop | Where-Object {
    $_.hooks | Where-Object { $_.args -and (($_.args -join " ") -like "*claude-conversation-logger.js*") }
}

if ($alreadyInstalled) {
    Write-Output "Stop hook already present in $SettingsPath, left unchanged."
} else {
    $settings.hooks.Stop = @($settings.hooks.Stop) + $hookEntry
    $settings | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $SettingsPath -Encoding UTF8
    Write-Output "Added Stop hook to $SettingsPath"
}

Write-Output ""
Write-Output "Install complete. From now on, every project you use Claude Code in will get a Markdown log under <project>/.claude/conversation-logs/."
Write-Output "Consider adding '.claude/conversation-logs/' to each project's .gitignore so logs don't get committed."
