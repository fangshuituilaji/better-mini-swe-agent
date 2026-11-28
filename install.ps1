$ErrorActionPreference = "Stop"

$RepoUrl = if ($env:BETTER_MINI_REPO) { $env:BETTER_MINI_REPO } else { "https://github.com/fangshuituilaji/better-mini-swe-agent.git" }
$Ref = if ($env:BETTER_MINI_REF) { $env:BETTER_MINI_REF } else { "main" }
$PkgName = "better-mini-swe-agent"

function Find-Uv {
    $cmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $candidates = @(
        (Join-Path $env:USERPROFILE ".local\bin\uv.exe"),
        (Join-Path $env:USERPROFILE ".cargo\bin\uv.exe")
    )
    foreach ($c in $candidates) {
        if (Test-Path $c) { return $c }
    }
    return $null
}

$UvBin = Find-Uv
if (-not $UvBin) {
    Write-Host "[better-mini-swe-agent] uv not found; installing uv..."
    irm https://astral.sh/uv/install.ps1 | iex
    $env:PATH = "$(Join-Path $env:USERPROFILE '.local\bin');$(Join-Path $env:USERPROFILE '.cargo\bin');$env:PATH"
    $UvBin = Find-Uv
    if (-not $UvBin) {
        throw "Failed to locate uv.exe after installation."
    }
}

Write-Host "[better-mini-swe-agent] Installing $PkgName from $RepoUrl ($Ref)..."
& $UvBin tool install --force --upgrade --python ">=3.10" --from "git+$RepoUrl@$Ref" $PkgName

$LocalBin = Join-Path $env:USERPROFILE ".local\bin"
$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ($UserPath -notlike "*$LocalBin*") {
    $NewPath = if ($UserPath) { "$UserPath;$LocalBin" } else { $LocalBin }
    [Environment]::SetEnvironmentVariable("Path", $NewPath, "User")
}
if ($env:PATH -notlike "*$LocalBin*") {
    $env:PATH = "$LocalBin;$env:PATH"
}

$MiniCmd = Get-Command mini -ErrorAction SilentlyContinue
if ($MiniCmd) {
    $prevSilent = $env:MSWEA_SILENT_STARTUP
    $env:MSWEA_SILENT_STARTUP = "1"
    try {
        $Ver = & $MiniCmd.Source --version
    } finally {
        $env:MSWEA_SILENT_STARTUP = $prevSilent
    }
    Write-Host "[better-mini-swe-agent] Installed: $Ver"
} else {
    Write-Host "[better-mini-swe-agent] Installed $PkgName. Restart your terminal if 'mini' is not yet in PATH."
}

Write-Host ""
Write-Host "Quick start:"
Write-Host "  mini                       # Launch Better Mini SWE Agent TUI"
Write-Host "  mini-extra provider list   # View built-in presets & local gateways"
Write-Host "  mini-extra provider add    # Configure a provider or custom endpoint"
Write-Host "  /provider                  # Switch or add providers inside the TUI"
