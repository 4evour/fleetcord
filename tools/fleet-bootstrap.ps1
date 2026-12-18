<#
.SYNOPSIS
  Start the three DSH Fleet sidecars that a reboot wipes out.
.DESCRIPTION
  The task cards only update while these three processes run:
    * fleetd.py parse-reports --watch     (writes state.json from session logs)
    * fleet_health_monitor.py --interval 90 (lint/guard audit every 90 s)
    * sidecar-watchdog.py                 (revives parse-reports if it dies)

  Identity rule (N3 review round 3): "already running" is decided ONLY from the
  file each sidecar writes itself under this FLEET_HOME:
    * <home>/heartbeat.json            watcher
    * <home>/health-monitor.pid        health monitor (JSON)
    * <home>/sidecar-watchdog.pid      resident watchdog (JSON)
  All three are checked by tools/fleet_identity.py (pid + process creation time +
  sid/home/script). This script NEVER enumerates the process table and never
  matches command lines. A legacy/unreadable identity is reported as
  `unverified`: it is not adopted, not overwritten, and not killed; restart the
  sidecars once manually.

  This bootstrap is idempotent: it starts only what has no live identity
  (hidden window, logs under <fleet home>/logs). It never stops or kills
  anything. Output is one JSON object.

  Parallel homes: each FLEET_HOME has its own identity files and per-home
  lifetime locks, so several homes (same checkout) can each run one watcher.

  By default it does NOT touch Windows scheduled tasks. -Register creates (or
  replaces) the ONLOGON task "DSH-Fleet-Sidecars"; combine with -WhatIf to only
  print the command that would run. -DryRun only reports what is missing.

  ASCII only on purpose: Windows PowerShell 5.1 reads BOM-less scripts as ANSI.

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File tools\fleet-bootstrap.ps1

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File tools\fleet-bootstrap.ps1 -Register -WhatIf

.NOTES
  Acceptance (docs/fleet-next-phase.md 2.5): <=120 s after login,
  `python tools/fleet_sidecar_guard.py --json` says verdict=ok and each of the
  three identity files names one live process.
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [switch]$Register,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$TaskName = "DSH-Fleet-Sidecars"
$MonitorInterval = 90

# -WhatIf is honored only for the scheduled-task registration. Clearing the
# preference for the rest of the body keeps cmdlet/module ShouldProcess chatter
# ("What if: Set Alias ..." from the CimCmdlets autoload) out of the JSON.
$whatIfRequested = [bool]$WhatIfPreference
$WhatIfPreference = $false

# Detached launch (same idea as D:\local-review\winspawn.spawn_detached_hidden):
# the child gets real log file handles, stdin=DEVNULL, CREATE_NO_WINDOW and a
# hidden STARTUPINFO, so it survives this PowerShell and shows no console.
# A plain Start-Process -RedirectStandardOutput keeps the child attached to a
# PowerShell-owned pipe, which a scheduled task would have to keep pumping.
$Launcher = @'
import os, subprocess, sys
script, out, err = sys.argv[1], sys.argv[2], sys.argv[3]
args = sys.argv[4:]
flags = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
info = subprocess.STARTUPINFO()
info.dwFlags |= 1  # STARTF_USESHOWWINDOW
info.wShowWindow = 0  # SW_HIDE
env = dict(os.environ)
# Match sidecar-watchdog.py: redirected stdout on a zh-CN host is otherwise GBK
# and fleetd's task lines contain check marks -> UnicodeEncodeError.
env['PYTHONIOENCODING'] = 'utf-8'
env['PYTHONUTF8'] = '1'
with open(out, 'ab') as stdout, open(err, 'ab') as stderr:
    proc = subprocess.Popen([sys.executable, script] + args, stdin=subprocess.DEVNULL,
                            stdout=stdout, stderr=stderr, creationflags=flags,
                            startupinfo=info, close_fds=True, env=env)
print(proc.pid)
'@

function Write-Result {
    param($Value)
    $Value | ConvertTo-Json -Depth 8
}

function Get-IdentityStatus {
    # One subprocess call to the shared Python identity helper. No CIM, no
    # process enumeration, no command-line matching.
    if ([string]::IsNullOrEmpty($Python)) { return $null }
    $identity = Join-Path $Tools "fleet_identity.py"
    if (-not (Test-Path -LiteralPath $identity -PathType Leaf)) { return $null }
    try {
        $raw = @(& $Python $identity status --home $FleetHome --tools $Tools `
        --legacy-monitor-pidfile $LegacyMonitorPidfile --json 2>$null) | Out-String
    } catch {
        return $null
    }
    if ([string]::IsNullOrWhiteSpace($raw)) { return $null }
    try {
        return ($raw | ConvertFrom-Json)
    } catch {
        return $null
    }
}

function Get-SidecarEntry {
    param($Status, [string]$Name)
    if ($null -eq $Status) { return $null }
    return @($Status.sidecars | Where-Object { $_.name -eq $Name })[0]
}

function Wait-SidecarIdentity {
    # The launcher returns before the sidecar has imported. Wait until its own
    # identity file names the pid we just started (bounded, no process table).
    param([string]$Name, [int]$ProcessId, [int]$TimeoutSeconds = 20)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        $status = Get-IdentityStatus
        $entry = Get-SidecarEntry -Status $status -Name $Name
        if ($null -ne $entry -and [int]$entry.pid -eq $ProcessId -and
            (@('ok', 'stale', 'starting') -contains [string]$entry.state)) {
            return $entry
        }
        Start-Sleep -Milliseconds 300
    }
    return $null
}

function Start-Sidecar {
    param($Spec)
    $out = $Spec.OutLog
    $err = $Spec.ErrLog
    $launcherArgs = @("-c", $Launcher, $Spec.Script, $out, $err) + @($Spec.Args)
    $pidText = @(& $Python @launcherArgs) | Select-Object -Last 1
    if ($null -eq $pidText) {
        throw "launcher produced no pid"
    }
    $pidText = ([string]$pidText).Trim()
    $newPid = 0
    if (-not [int]::TryParse($pidText, [ref]$newPid)) {
        throw "launcher did not return a pid (got: $pidText)"
    }
    return $newPid
}

$Tools = $PSScriptRoot
$Repo = Split-Path -Parent $Tools
$DshHome = $env:DSH_HOME
if ([string]::IsNullOrEmpty($DshHome)) { $DshHome = Join-Path $env:USERPROFILE ".dsh" }
$FleetHome = $env:FLEET_HOME
if ([string]::IsNullOrEmpty($FleetHome)) { $FleetHome = Join-Path $DshHome "dsh-fleet" }
$AuditDir = $env:FLEET_AUDIT_DIR
if ([string]::IsNullOrEmpty($AuditDir)) { $AuditDir = Join-Path $Repo "state\ux-audit" }
$LegacyMonitorPidfile = Join-Path $AuditDir "health-monitor.pid"
$LogDir = Join-Path $FleetHome "logs"

$Python = $null
$workingPython = $null
$pythonCommands = @(Get-Command python.exe -All -ErrorAction SilentlyContinue)
$pythonCommands += @(Get-Command python -All -ErrorAction SilentlyContinue)
foreach ($candidate in $pythonCommands) {
    if ([string]::IsNullOrEmpty($candidate.Source)) { continue }
    try {
        & $candidate.Source -c "import sys" 2>$null | Out-Null
        if ($LASTEXITCODE -ne 0) { continue }
        if ([string]::IsNullOrEmpty($workingPython)) {
            $workingPython = $candidate.Source
        }
        # Fleet needs zstandard for session logs; prefer an interpreter that
        # has it rather than stopping at the first runnable one.
        & $candidate.Source -c "import zstandard" 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) {
            $Python = $candidate.Source
            break
        }
    } catch {
        # Skip the Microsoft Store app-execution alias and other non-working
        # candidates; try the next Python on PATH.
    }
}
if ([string]::IsNullOrEmpty($Python)) { $Python = $workingPython }
$specs = @(
    [pscustomobject]@{
        Name = "parse-reports"
        Script = (Join-Path $Tools "fleetd.py")
        Args = @("parse-reports", "--watch")
        OutLog = (Join-Path $FleetHome "fleetd-watch.out.log")
        ErrLog = (Join-Path $FleetHome "fleetd-watch.err.log")
    },
    [pscustomobject]@{
        Name = "health-monitor"
        Script = (Join-Path $Tools "fleet_health_monitor.py")
        Args = @("--interval", [string]$MonitorInterval)
        OutLog = (Join-Path $LogDir "health-monitor.log")
        ErrLog = (Join-Path $LogDir "health-monitor.err.log")
    },
    [pscustomobject]@{
        Name = "sidecar-watchdog"
        Script = (Join-Path $Tools "sidecar-watchdog.py")
        Args = @()
        OutLog = (Join-Path $LogDir "sidecar-watchdog.log")
        ErrLog = (Join-Path $LogDir "sidecar-watchdog.err.log")
    }
)

$started = @()
$alreadyRunning = @()
$wouldStart = @()
$failed = @()
$sidecars = @()

$VendoredWinspawn = Join-Path $Tools "winspawn.py"
if (-not (Test-Path -LiteralPath $VendoredWinspawn -PathType Leaf)) {
    $failed += "dependency-missing:winspawn.py"
}
if (-not [string]::IsNullOrEmpty($Python)) {
    $hasZstandard = $false
    try {
        & $Python -c "import zstandard" 2>$null | Out-Null
        $hasZstandard = ($LASTEXITCODE -eq 0)
    } catch {
        $hasZstandard = $false
    }
    if (-not $hasZstandard) { $failed += "python-missing-zstandard" }
}

# Serialize the check+start window against another bootstrap (logon task plus a
# manual run). The lock is held until the identity of every just-started
# sidecar has been observed, so the second runner sees them and skips.
$StartLock = $null
if (-not $DryRun) {
    New-Item -ItemType Directory -Force -Path $FleetHome | Out-Null
    $startLockPath = Join-Path $FleetHome "start.lock"
    $lockDeadline = (Get-Date).AddSeconds(20)
    while ((Get-Date) -lt $lockDeadline) {
        try {
            $StartLock = [System.IO.File]::Open(
                $startLockPath,
                [System.IO.FileMode]::OpenOrCreate,
                [System.IO.FileAccess]::ReadWrite,
                [System.IO.FileShare]::None)
            break
        } catch {
            Start-Sleep -Milliseconds 200
        }
    }
    if ($null -eq $StartLock) { $failed += "start-lock-timeout" }
}

try {
    if ([string]::IsNullOrEmpty($Python)) {
        $failed += "python-not-found"
    }

    $status = Get-IdentityStatus
    if ($null -eq $status) {
        # Cannot prove identity => cannot prove idempotency. Fail closed instead
        # of possibly starting a duplicate sidecar.
        $failed += "identity-status-unavailable"
    }

    $canStart = ($failed.Count -eq 0) -and (-not $DryRun)
    if (-not $DryRun) {
        New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
    }

    foreach ($spec in $specs) {
        $missingScript = -not (Test-Path -LiteralPath $spec.Script -PathType Leaf)
        $entry = Get-SidecarEntry -Status $status -Name $spec.Name
        $identityState = "missing"
        if ($null -ne $entry) { $identityState = [string]$entry.state }
        $resultEntry = [ordered]@{
            name = $spec.Name
            status = "unknown"
            state = $identityState
            pids = @()
            count = 0
            script = $spec.Script
            log = $spec.OutLog
            errorLog = $spec.ErrLog
        }
        if ($missingScript) {
            $resultEntry["status"] = "script-missing"
            $failed += ($spec.Name + ":script-missing")
        } elseif (@('ok', 'stale') -contains $identityState) {
            $resultEntry["status"] = "already-running"
            $resultEntry["pids"] = @([int]$entry.pid)
            $resultEntry["count"] = 1
            $resultEntry["source"] = [string]$entry.source
            $alreadyRunning += $spec.Name
        } elseif ($identityState -eq "unverified") {
            # Never adopt, overwrite or kill an identity we cannot verify. One
            # manual restart after an upgrade resolves this.
            $resultEntry["status"] = "unverified"
            if ($null -ne $entry.pid) { $resultEntry["pids"] = @([int]$entry.pid) }
            $resultEntry["source"] = [string]$entry.source
            $resultEntry["detail"] = [string]$entry.detail
            $failed += ($spec.Name + ":unverified")
        } elseif ($DryRun) {
            $resultEntry["status"] = "would-start"
            $wouldStart += $spec.Name
        } elseif (-not $canStart) {
            $resultEntry["status"] = "not-started"
            $resultEntry["detail"] = [string]$entry.detail
        } else {
            try {
                $newPid = Start-Sidecar -Spec $spec
                $observed = Wait-SidecarIdentity -Name $spec.Name -ProcessId $newPid
                if ($null -ne $observed) {
                    $resultEntry["status"] = "started"
                    $resultEntry["pids"] = @([int]$newPid)
                    $resultEntry["count"] = 1
                    $resultEntry["source"] = [string]$observed.source
                    $started += $spec.Name
                } else {
                    $resultEntry["status"] = "start-unverified"
                    $resultEntry["pids"] = @([int]$newPid)
                    $resultEntry["detail"] = "started pid did not publish a matching identity within 20s"
                    $failed += ($spec.Name + ":start-unverified")
                }
            } catch {
                $resultEntry["status"] = "start-failed"
                $resultEntry["error"] = $_.Exception.Message
                $failed += ($spec.Name + ":start-failed")
            }
        }
        $sidecars += $resultEntry
    }

    # Final counts come from the identity files only (no process table).
    if (-not $DryRun -and $failed.Count -eq 0) {
        $finalStatus = Get-IdentityStatus
        if ($null -ne $finalStatus) {
            for ($index = 0; $index -lt $specs.Count; $index++) {
                $entry = Get-SidecarEntry -Status $finalStatus -Name $specs[$index].Name
                if ($null -ne $entry -and (@('ok', 'stale') -contains [string]$entry.state)) {
                    $sidecars[$index]["count"] = 1
                    $sidecars[$index]["pids"] = @([int]$entry.pid)
                    $sidecars[$index]["state"] = [string]$entry.state
                    $sidecars[$index]["source"] = [string]$entry.source
                } else {
                    $sidecars[$index]["count"] = 0
                    $sidecars[$index]["pids"] = @()
                    if ($null -ne $entry) { $sidecars[$index]["state"] = [string]$entry.state }
                }
            }
        }
    }
} finally {
    if ($null -ne $StartLock) {
        $StartLock.Dispose()
    }
}

$registerInfo = [ordered]@{
    requested = [bool]$Register
    taskName = $TaskName
    whatIf = $whatIfRequested
    action = ('powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + $PSCommandPath + '"')
    exitCode = $null
    output = @()
}
if ($Register -and -not $whatIfRequested) {
    $registerLog = @()
    $registerCode = 1
    # schtasks.exe stays the primary path. On hosts where it is denied even for
    # the current user's own task ("Access is denied" from /Create /F), fall back
    # to the Task Scheduler cmdlets, which use the same per-user ACL successfully.
    $savedEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $schtasksOutput = & schtasks.exe /Create /TN $TaskName /SC ONLOGON /RL LIMITED /TR $registerInfo["action"] /F 2>&1
        $registerCode = $LASTEXITCODE
        $registerLog += @($schtasksOutput | ForEach-Object { "schtasks: " + [string]$_ })
    } catch {
        $registerLog += ("schtasks: " + $_.Exception.Message)
    } finally {
        $ErrorActionPreference = $savedEap
    }
    if ($registerCode -ne 0) {
        try {
            $registerUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
            $taskAction = New-ScheduledTaskAction -Execute "powershell.exe" -Argument ('-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + $PSCommandPath + '"')
            $taskTrigger = New-ScheduledTaskTrigger -AtLogOn -User $registerUser
            $taskPrincipal = New-ScheduledTaskPrincipal -UserId $registerUser -LogonType Interactive -RunLevel Limited
            Register-ScheduledTask -TaskName $TaskName -Action $taskAction -Trigger $taskTrigger -Principal $taskPrincipal -Force -ErrorAction Stop | Out-Null
            $registerCode = 0
            $registerLog += ("Register-ScheduledTask: registered " + $TaskName)
        } catch {
            $registerLog += ("Register-ScheduledTask: " + $_.Exception.Message)
        }
    }
    $registerInfo["exitCode"] = $registerCode
    $registerInfo["output"] = @($registerLog)
    if ($registerCode -ne 0) { $failed += "register-failed" }
}

$countsOk = $true
foreach ($entry in $sidecars) {
    if ($entry["count"] -lt 1) { $countsOk = $false }
}
if ($DryRun) { $countsOk = $true }

$identityInfo = $null
if ($null -ne $status) {
    $identityInfo = [ordered]@{
        home = $status.home
        running = @($status.running)
        unverified = @($status.unverified)
        missing = @($status.missing)    }
}

$result = [ordered]@{
    ok = (($failed.Count -eq 0) -and $countsOk)
    action = "fleet-bootstrap"
    at = (Get-Date).ToString("o")
    repo = $Repo
    home = $FleetHome
    logDir = $LogDir
    python = $Python
    dryRun = [bool]$DryRun
    monitorInterval = $MonitorInterval
    auditDir = $AuditDir
    legacyMonitorPidfile = $LegacyMonitorPidfile
    identity = $identityInfo
    sidecars = $sidecars
    countsOk = $countsOk
    started = @($started)
    alreadyRunning = @($alreadyRunning)
    wouldStart = @($wouldStart)
    failed = @($failed)
    register = $registerInfo
}

Write-Result $result
if ($result["ok"]) { exit 0 } else { exit 1 }
