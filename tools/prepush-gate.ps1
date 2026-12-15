#requires -version 5.1
<#
.SYNOPSIS
    fleetcord full pre-push gate.

.DESCRIPTION
    Called by the git pre-push hook installed with
        python D:/fleetcord/tools/gate.py --install-hooks <repo>

    Runs
        python D:/fleetcord/tools/gate.py --repo <current repo> --timeout-min 25
    and blocks the push when the review exits non-zero (2 = request_changes,
    3 = never reviewed).  The review report path is printed so the operator can
    read exactly what was rejected.

    It only runs when there is something worth reviewing:
        * tag pushes          -> skip
        * branch deletions    -> skip
        * no new commits      -> skip

    Escape hatches:
        SKIP_PUSH_GATE=1                       skip this push (prints one line)
        git config fleetcord.gateHooks false   skip for this repository
        FLEETCORD_GATE_PRINT_CMD=1             print the command instead of running it

    IMPORTANT: this file must stay UTF-8 **with BOM** (see gate-hook-common.ps1).
    Windows PowerShell 5.1 decodes a BOM-less .ps1 with the ANSI code page (936
    on this host); a full-width char such as '）' left dangling then swallows the
    following closing quote, and the hook dies with
        Unexpected token '$TAG' in expression or statement.
    gate.py --install-hooks re-adds the BOM if it ever goes missing.
#>
[CmdletBinding()]
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]] $HookArgs
)

$ErrorActionPreference = 'Stop'

if ([Console]::IsOutputRedirected) {
    try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }
}

. (Join-Path $PSScriptRoot 'gate-hook-common.ps1')

$TAG = '[pre-push]'
$script:Total = [System.Diagnostics.Stopwatch]::StartNew()

# git feeds "<local ref> <local sha> <remote ref> <remote sha>" per line on stdin.
function Read-PushRefs {
    $refs = @()
    if (-not [Console]::IsInputRedirected) { return $refs }
    $raw = ''
    try { $raw = [Console]::In.ReadToEnd() } catch { return $refs }
    if (-not $raw) { return $refs }
    foreach ($line in ($raw -split "`n")) {
        $t = $line.Trim()
        if (-not $t) { continue }
        $p = $t -split '\s+'
        if ($p.Count -lt 4) { continue }
        $refs += [pscustomobject]@{
            LocalRef  = [string] $p[0]
            LocalSha  = [string] $p[1]
            RemoteRef = [string] $p[2]
            RemoteSha = [string] $p[3]
        }
    }
    return $refs
}

# -1 means "cannot tell", which is treated conservatively as "there is something".
function Get-NewCommitCount {
    param([object] $Ref, [string] $Root)
    $out = $null
    if ($Ref.RemoteSha -match '^0+$') {
        $out = & git -C $Root rev-list --count $Ref.LocalSha --not --remotes 2>$null
    } else {
        $out = & git -C $Root rev-list --count ("{0}..{1}" -f $Ref.RemoteSha, $Ref.LocalSha) 2>$null
    }
    if ($LASTEXITCODE -ne 0 -or -not $out) { return -1 }
    $n = 0
    if ([int]::TryParse(([string] $out).Trim(), [ref] $n)) { return $n }
    return -1
}

function Find-ReviewReport {
    param([string] $Root, [string] $Text)
    $dir = ''
    foreach ($m in [regex]::Matches($Text, 'out=([^\r\n]+)')) {
        $dir = $m.Groups[1].Value.Trim()
    }
    if ($dir) {
        $json = Join-Path $dir 'review.json'
        if (Test-Path -LiteralPath $json) { return $json }
        if (Test-Path -LiteralPath $dir) { return $dir }
    }
    try {
        $common = (& git -C $Root rev-parse --git-common-dir 2>$null)
        if ($common) {
            $common = ([string] $common).Trim()
            if (-not [System.IO.Path]::IsPathRooted($common)) {
                $common = Join-Path $Root $common
            }
            $base = Join-Path ($common -replace '/', '\') 'local-review'
            if (Test-Path -LiteralPath $base) {
                $latest = Get-ChildItem -LiteralPath $base -Directory | Sort-Object LastWriteTime -Descending | Select-Object -First 1
                if ($latest) {
                    $json = Join-Path $latest.FullName 'review.json'
                    if (Test-Path -LiteralPath $json) { return $json }
                    return $latest.FullName
                }
            }
        }
    } catch { }
    return ''
}

function Invoke-Gate {
    $root = Get-RepoRoot
    if (-not $root) {
        Write-Host "$TAG 当前目录不在 git 仓库中，放行"
        return 0
    }
    $type = Get-RepoType $root
    if ($type -eq 'unknown') {
        Write-Host "$TAG 非前端/后端仓库，跳过完整门禁，放行"
        return 0
    }
    if (-not (Test-GateScope $root $type)) {
        Write-Host ("$TAG 该仓库不在 fleetcord 门禁注册表中，放行（启用：python {0} --install-hooks `"{1}`"）" -f `
            (Join-Path (Get-FleetHome) 'tools\gate.py'), $root)
        return 0
    }
    if (Test-GateOptOut $root) {
        Write-Host "$TAG 已按 git config fleetcord.gateHooks=false 跳过推送门禁"
        return 0
    }
    if ($env:SKIP_PUSH_GATE -eq '1') {
        Write-Host "$TAG 已按 SKIP_PUSH_GATE 跳过推送门禁"
        Write-GateLog -Kind prepush -Line ("repo=$root type=$type result=skip reason=SKIP_PUSH_GATE")
        return 0
    }

    $refs = @(Read-PushRefs)
    if ($refs.Count -eq 0) {
        Write-Host "$TAG 没有待推送引用（已是最新），跳过完整门禁"
        Write-GateLog -Kind prepush -Line ("repo=$root type=$type result=skip reason=no-refs")
        return 0
    }

    $branches = @()
    foreach ($r in $refs) {
        if ($r.LocalRef -like 'refs/tags/*' -or $r.RemoteRef -like 'refs/tags/*') { continue }
        if ($r.RemoteRef -notlike 'refs/heads/*') { continue }
        if ($r.LocalSha -match '^0+$') { continue }   # branch deletion
        $branches += $r
    }
    if ($branches.Count -eq 0) {
        Write-Host "$TAG 只推 tag 或只删分支，不跑完整门禁，放行"
        Write-GateLog -Kind prepush -Line ("repo=$root type=$type result=skip reason=tag-or-delete refs=" + ($refs.Count))
        return 0
    }

    $pending = @()
    foreach ($b in $branches) {
        $name = ($b.RemoteRef -replace '^refs/heads/', '')
        $n = Get-NewCommitCount -Ref $b -Root $root
        if ($n -eq 0) {
            Write-Host "$TAG 分支 $name 没有新提交，跳过"
            continue
        }
        if ($n -lt 0) {
            Write-Host "$TAG 分支 $name 无法判断新提交数，保守跑完整门禁"
        } else {
            Write-Host "$TAG 分支 $name 有 $n 个新提交"
        }
        $pending += $name
    }
    if ($pending.Count -eq 0) {
        Write-Host "$TAG 没有实际新提交，跳过完整门禁，放行"
        Write-GateLog -Kind prepush -Line ("repo=$root type=$type result=skip reason=no-new-commits")
        return 0
    }

    $gate = Join-Path (Get-FleetHome) 'tools\gate.py'
    if (-not (Test-Path -LiteralPath $gate)) {
        Write-Host "$TAG 找不到 $gate，跳过完整门禁"
        return 0
    }
    $py = $env:FLEETCORD_PYTHON
    if (-not $py) { $py = Get-ProgramPath 'python' }
    if (-not $py) {
        Write-Host "$TAG 找不到 python，跳过完整门禁"
        return 0
    }

    $argv = @($gate, '--repo', $root, '--timeout-min', '25')
    if ($env:FLEETCORD_GATE_PRINT_CMD -eq '1') {
        Write-Host ("$TAG [print] 实际会执行：{0} {1}" -f $py, ($argv -join ' '))
        Write-Host ("$TAG [print] cwd={0} branches={1}" -f $root, ($pending -join ','))
        Write-GateLog -Kind prepush -Line ("repo=$root type=$type result=print-cmd branches=" + ($pending -join ','))
        return 0
    }

    Write-Host ("$TAG 调用完整门禁（可能数分钟）：gate.py --repo {0} --timeout-min 25" -f $root)
    $envs = @{ 'PYTHONUTF8' = '1'; 'PYTHONIOENCODING' = 'utf-8' }
    $r = Invoke-Native -Exe $py -Arguments $argv -WorkingDirectory $root -TimeoutSec 1600 -Environment $envs
    $text = (([string] $r.Out) + "`n" + ([string] $r.Err)).Trim()
    if ($text) { Write-Host $text }

    if ($r.TimedOut) {
        Write-Host ''
        Write-Host "$TAG 推送被拦截：完整门禁超过 26 分钟仍未返回（已被终止）"
        Write-Host "$TAG 如确认要跳过：SKIP_PUSH_GATE=1 git push ..."
        Write-GateLog -Kind prepush -Line ("repo=$root type=$type result=block reason=timeout branches=" + ($pending -join ','))
        return 1
    }

    if ($r.ExitCode -eq 0) {
        Write-Host ("$TAG 通过（{0}，exit=0）" -f (Format-GateSeconds $script:Total.Elapsed.TotalSeconds))
        Write-GateLog -Kind prepush -Line ("repo=$root type=$type result=pass exit=0 elapsed=" + (Format-GateSeconds $script:Total.Elapsed.TotalSeconds) + " branches=" + ($pending -join ','))
        return 0
    }

    $report = Find-ReviewReport -Root $root -Text $text
    Write-Host ''
    Write-Host '============================================================'
    Write-Host ("$TAG 推送被拦截：review_exit={0}" -f $r.ExitCode)
    if ($r.ExitCode -eq 2) { Write-Host '  含义：request_changes（review.py 要求修改后再推）' }
    elseif ($r.ExitCode -eq 3) { Write-Host '  含义：not reviewed（门禁没跑完，视同未过）' }
    if ($report) { Write-Host ("  review 报告: " + $report) }
    Write-Host '  如确认要跳过本次门禁：SKIP_PUSH_GATE=1 git push ...'
    Write-Host '  本仓库长期关闭门禁：git config fleetcord.gateHooks false'
    Write-Host '============================================================'
    Write-GateLog -Kind prepush -Line ("repo=$root type=$type result=block exit={0} report={1} branches={2}" -f $r.ExitCode, $report, ($pending -join ','))
    return 1
}

try {
    $code = Invoke-Gate
} catch {
    Write-Host ("$TAG 门禁自身异常，已放行（避免阻塞推送）：{0}" -f $_.Exception.Message)
    Write-GateLog -Kind prepush -Line ("result=error-failopen error=" + $_.Exception.Message)
    $code = 0
}
exit $code
