# fleetcord git gate hooks - shared helpers
#
# Dot-sourced by tools/precommit-gate.ps1 and tools/prepush-gate.ps1.
# Windows PowerShell 5.1 compatible (no pwsh-only syntax on this host).
# This file is saved as UTF-8 **with BOM** so that 5.1 parses the Chinese
# messages correctly.

function Get-FleetHome {
    if ($env:FLEETCORD_HOME -and (Test-Path -LiteralPath $env:FLEETCORD_HOME)) {
        return $env:FLEETCORD_HOME
    }
    return (Split-Path -Parent $PSScriptRoot)
}

function Get-GateStateDir {
    $dir = Join-Path (Get-FleetHome) 'state\gate-hooks'
    if (-not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
    return $dir
}

# One line per hook run, so "did the gate actually run?" is answerable later.
function Write-GateLog {
    param(
        [Parameter(Mandatory = $true)][string] $Kind,
        [Parameter(Mandatory = $true)][string] $Line
    )
    try {
        $file = Join-Path (Get-GateStateDir) ($Kind + '.log')
        $stamp = (Get-Date).ToString('yyyy-MM-ddTHH:mm:ssK')
        Add-Content -LiteralPath $file -Value ($stamp + ' ' + $Line) -Encoding UTF8
        if ((Get-Item -LiteralPath $file).Length -gt 524288) {
            Move-Item -LiteralPath $file -Destination ($file + '.1') -Force
        }
    } catch {
        # logging must never break a commit
    }
}

# Run a native program with captured output and an optional hard timeout.
# Returns @{ExitCode; Out; Err; TimedOut; Seconds}.
function Invoke-Native {
    param(
        [Parameter(Mandatory = $true)][string] $Exe,
        [string[]] $Arguments = @(),
        [string] $WorkingDirectory = '',
        [int] $TimeoutSec = 0,
        [hashtable] $Environment = @{}
    )

    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $Exe
    $parts = @()
    foreach ($a in $Arguments) {
        $s = [string] $a
        if ($s -eq '') { $parts += '""'; continue }
        if ($s -match '[\s"]') {
            $s = '"' + ($s -replace '"', '\"') + '"'
        }
        $parts += $s
    }
    $psi.Arguments = ($parts -join ' ')
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true
    if ($WorkingDirectory) { $psi.WorkingDirectory = $WorkingDirectory }
    foreach ($k in $Environment.Keys) {
        $psi.EnvironmentVariables[[string] $k] = [string] $Environment[$k]
    }
    $psi.StandardOutputEncoding = New-Object System.Text.UTF8Encoding($false)
    $psi.StandardErrorEncoding = New-Object System.Text.UTF8Encoding($false)

    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    try {
        $p = [System.Diagnostics.Process]::Start($psi)
    } catch {
        return [pscustomobject]@{
            ExitCode = -1; Out = ''; Err = ($_.Exception.Message)
            TimedOut = $false; Seconds = 0.0
        }
    }

    $outTask = $p.StandardOutput.ReadToEndAsync()
    $errTask = $p.StandardError.ReadToEndAsync()
    $timedOut = $false
    if ($TimeoutSec -gt 0) {
        if (-not $p.WaitForExit($TimeoutSec * 1000)) {
            $timedOut = $true
            try { & taskkill /PID $p.Id /T /F 2>&1 | Out-Null } catch { }
            try { if (-not $p.HasExited) { $p.Kill() } } catch { }
        }
    }
    try { $p.WaitForExit() } catch { }
    $sw.Stop()

    $out = ''
    $err = ''
    try { $out = $outTask.Result } catch { }
    try { $err = $errTask.Result } catch { }

    $code = -1
    try { $code = $p.ExitCode } catch { }
    try { $p.Dispose() } catch { }

    return [pscustomobject]@{
        ExitCode = $code
        Out = [string] $out
        Err = [string] $err
        TimedOut = $timedOut
        Seconds = [math]::Round($sw.Elapsed.TotalSeconds, 1)
    }
}

function Get-RepoRoot {
    $out = & git rev-parse --show-toplevel 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $out) { return '' }
    $root = ([string] $out).Trim()
    if (-not $root) { return '' }
    return ($root -replace '/', '\')
}

# frontend: nuxt/vue repo (package.json + pnpm-lock.yaml or app/); backend: go.mod.
# Anything else (e.g. the fleetcord tool repo) is 'unknown' -> the hooks pass.
function Get-RepoType {
    param([Parameter(Mandatory = $true)][string] $Root)
    if (Test-Path -LiteralPath (Join-Path $Root 'go.mod')) { return 'backend' }
    $hasPkg = Test-Path -LiteralPath (Join-Path $Root 'package.json')
    $hasLock = Test-Path -LiteralPath (Join-Path $Root 'pnpm-lock.yaml')
    $hasNuxt = Test-Path -LiteralPath (Join-Path $Root 'nuxt.config.ts')
    $hasApp = Test-Path -LiteralPath (Join-Path $Root 'app')
    if ($hasNuxt) { return 'frontend' }
    if (($hasPkg -or $hasLock) -and $hasApp) { return 'frontend' }
    return 'unknown'
}

function Normalize-RepoPath {
    param([string] $Path)
    if (-not $Path) { return '' }
    $full = [System.IO.Path]::GetFullPath($Path)
    return $full.TrimEnd('\', '/').Replace('/', '\').ToLowerInvariant()
}

# Repos opt in through state/gate-hooks/repos.json, written by
#   python tools/gate.py --install-hooks <repo>
# That registry is what keeps the shared ~/.dsh/git-hooks dir from gating
# unrelated repositories. When the registry is missing we fall back to the
# plain repo-type detection (the documented default).
function Test-GateScope {
    param(
        [Parameter(Mandatory = $true)][string] $Root,
        [Parameter(Mandatory = $true)][string] $Type
    )
    if ($env:FLEETCORD_GATE_ALL -eq '1') { return $true }
    $registry = Join-Path (Get-GateStateDir) 'repos.json'
    if (-not (Test-Path -LiteralPath $registry)) { return $true }
    try {
        $doc = Get-Content -LiteralPath $registry -Raw -Encoding UTF8 | ConvertFrom-Json
    } catch {
        return $true
    }
    if (-not $doc -or -not $doc.repos) { return $true }
    $want = Normalize-RepoPath $Root
    foreach ($entry in @($doc.repos)) {
        if ((Normalize-RepoPath ([string] $entry.path)) -eq $want) { return $true }
    }
    return $false
}

function Test-GateOptOut {
    param([Parameter(Mandatory = $true)][string] $Root)
    $value = & git -C $Root config --bool --get fleetcord.gateHooks 2>$null
    if ($LASTEXITCODE -ne 0) { return $false }
    return (([string] $value).Trim().ToLowerInvariant() -eq 'false')
}

function Get-StagedFiles {
    param([Parameter(Mandatory = $true)][string] $Root)
    $raw = & git -C $Root diff --cached --name-only --diff-filter=ACMR -z 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $raw) { return @() }
    $text = [string] $raw
    $files = @()
    foreach ($item in ($text -split "`0")) {
        $f = $item.Trim()
        if ($f) { $files += $f }
    }
    return $files
}

function Format-GateSeconds {
    param([double] $Seconds)
    return ('{0:0.0}s' -f $Seconds)
}

# Resolve a program through PATH once. ProcessStartInfo with UseShellExecute=$false
# cannot launch .cmd shims, so node/eslint/vitest are invoked through node.exe.
function Get-ProgramPath {
    param([Parameter(Mandatory = $true)][string] $Name)
    $cmd = Get-Command $Name -ErrorAction SilentlyContinue
    if ($cmd) { return [string] $cmd.Source }
    return ''
}
