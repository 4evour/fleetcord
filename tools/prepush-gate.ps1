#requires -version 5.1
<#
.SYNOPSIS
    fleetcord full pre-push gate (hardened, T412).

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
        * base..head has no file changes -> gate.py records a "no-diff skip"
          and exits 0; the push is allowed and a receipt is minted as usual.

    ---------------------------------------------------------------------
    T412 硬门禁：绕过开关现在是「拒绝信号」，不再放行
    ---------------------------------------------------------------------
    下列任一情况直接拒绝推送（exit 1，日志 result=deny）：

      1. 环境变量 SKIP_PUSH_GATE / SKIP_COMMIT_GATE 已设置（非空）。
         以前这两个变量是"跳过门禁"，现在设置即拒绝。
      2. 能取到命令行里的 --no-verify：
         $HookArgs、FLEET_GIT_PUSH_ARGS / GIT_PUSH_ARGS / FLEET_GIT_ARGS、
         或 FLEET_NO_VERIFY=1。
      3. 推送到受保护分支（refs/heads/main、refs/heads/dev、refs/heads/next/*）
         且没有显式设置 FLEET_ALLOW_PUSH=1。

    允许的例外（白名单，脚本与 docs/hard-gates.md 同步维护）：

      * FLEET_ALLOW_PUSH=1
          只解除"受保护分支"这一条；review 仍然必须通过。
          用错分支/用错时间要能在推送日志里查到。
      * git config fleetcord.gateHooks=false
          只临时关闭【本仓库】的客户端门禁，风险见 docs/hard-gates.md。
          远端 pre-receive 仍会拒收没有回执的推送，所以它不是"绕过"。
      * tag 推送 / 删分支 / 无新提交：不产生代码路径，不跑 review（原有行为）。
      * FLEETCORD_GATE_PRINT_CMD=1
          只打印将执行的命令，然后拦截（调试用，不再放行）。

    结构性保证（--no-verify 的真正防线）：
        `git push --no-verify` 会让 git 完全不执行本钩子——任何客户端钩子都
        看不到它。本脚本在"能取到"时拒绝；取不到时，因为门禁没有运行，
        就没有推送回执（receipt）。远端 pre-receive 门禁（tools/remote-gate.py
        安装）会拒收没有回执的分支更新。也就是说 --no-verify 不是
        "检测不到就放行"，而是"检测不到也过不去"。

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

function Test-EnvSet {
    param([Parameter(Mandatory = $true)][string] $Name)
    $value = [Environment]::GetEnvironmentVariable($Name)
    return ($null -ne $value -and ([string] $value).Trim() -ne '')
}

function Test-EnvIsOne {
    param([Parameter(Mandatory = $true)][string] $Name)
    $value = [Environment]::GetEnvironmentVariable($Name)
    return ($null -ne $value -and ([string] $value).Trim() -eq '1')
}

# Returns the sources that claim --no-verify. Empty array = not detected.
# Git does not pass its own argv to hooks, so this is a best-effort check:
# when nothing is visible the remote pre-receive gate is the real defence.
function Get-NoVerifyEvidence {
    $hits = @()
    $sources = @()
    if ($HookArgs -and $HookArgs.Count -gt 0) {
        $sources += [pscustomobject]@{ Name = 'hook-args'; Text = ($HookArgs -join ' ') }
    }
    foreach ($name in @('FLEET_GIT_PUSH_ARGS', 'GIT_PUSH_ARGS', 'FLEET_GIT_ARGS')) {
        $value = [Environment]::GetEnvironmentVariable($name)
        if ($null -ne $value -and ([string] $value).Trim() -ne '') {
            $sources += [pscustomobject]@{ Name = $name; Text = [string] $value }
        }
    }
    if (Test-EnvIsOne 'FLEET_NO_VERIFY') { $hits += 'FLEET_NO_VERIFY' }
    foreach ($source in $sources) {
        if ($source.Text -match '(^|[\s"])--no-verify([\s"=]|$)') {
            $hits += $source.Name
        }
    }
    return @($hits | Select-Object -Unique)
}

function Test-ProtectedBranch {
    param([string] $Name)
    if (-not $Name) { return $false }
    if ($Name -eq 'main' -or $Name -eq 'dev') { return $true }
    if ($Name -like 'next/*') { return $true }
    return $false
}

function Write-GateDeny {
    param(
        [Parameter(Mandatory = $true)][string] $Rule,
        [Parameter(Mandatory = $true)][string] $Detail
    )
    Write-Host ''
    Write-Host '============================================================'
    Write-Host ("$TAG DENY rule={0}" -f $Rule)
    Write-Host ("  {0}" -f $Detail)
    Write-Host "$TAG 推送被拒绝（T412 硬门禁）。--no-verify / SKIP_PUSH_GATE 已不可用。"
    Write-Host '  允许的例外见脚本头部注释与 docs/hard-gates.md。'
    Write-Host '============================================================'
    Write-GateLog -Kind prepush -Line ("result=deny rule={0} detail={1}" -f $Rule, $Detail)
    return 1
}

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
    # ---- T412: these checks run before every fail-open / skip path ----
    $skipSet = @()
    foreach ($name in @('SKIP_PUSH_GATE', 'SKIP_COMMIT_GATE')) {
        if (Test-EnvSet $name) { $skipSet += $name }
    }
    if ($skipSet.Count -gt 0) {
        return (Write-GateDeny -Rule 'skip-env' -Detail (
            "检测到绕过开关: {0}。这些变量现在是拒绝信号，不再跳过门禁。" -f ($skipSet -join ',')))
    }

    $noVerify = @(Get-NoVerifyEvidence)
    if ($noVerify.Count -gt 0) {
        return (Write-GateDeny -Rule 'no-verify' -Detail (
            "检测到 --no-verify（来源: {0}）。改为直接 `git push`，让门禁真正运行。" -f ($noVerify -join ',')))
    }

    $refs = @(Read-PushRefs)

    $branches = @()
    foreach ($r in $refs) {
        if ($r.LocalRef -like 'refs/tags/*' -or $r.RemoteRef -like 'refs/tags/*') { continue }
        if ($r.RemoteRef -notlike 'refs/heads/*') { continue }
        if ($r.LocalSha -match '^0+$') { continue }   # branch deletion
        $branches += $r
    }

    $allowPush = Test-EnvIsOne 'FLEET_ALLOW_PUSH'
    $protected = @()
    foreach ($b in $branches) {
        $name = ($b.RemoteRef -replace '^refs/heads/', '')
        if (Test-ProtectedBranch $name) { $protected += $name }
    }
    if ($protected.Count -gt 0 -and -not $allowPush) {
        return (Write-GateDeny -Rule 'protected-branch' -Detail (
            "目标分支受保护: {0}。确需直推请显式设置 FLEET_ALLOW_PUSH=1（只解除保护分支限制，review 仍要过）。" -f `
                (($protected | Select-Object -Unique) -join ',')))
    }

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
        Write-Host "$TAG 已按 git config fleetcord.gateHooks=false 跳过客户端门禁"
        Write-Host "$TAG 注意：远端 pre-receive 仍会拒收没有回执的推送"
        Write-GateLog -Kind prepush -Line ("repo=$root type=$type result=skip reason=gateHooks-false")
        return 0
    }

    if ($refs.Count -eq 0) {
        Write-Host "$TAG 没有待推送引用（已是最新），跳过完整门禁"
        Write-GateLog -Kind prepush -Line ("repo=$root type=$type result=skip reason=no-refs")
        return 0
    }

    if ($branches.Count -eq 0) {
        Write-Host "$TAG 只推 tag 或只删分支，不跑完整门禁，放行"
        Write-GateLog -Kind prepush -Line ("repo=$root type=$type result=skip reason=tag-or-delete refs=" + ($refs.Count))
        return 0
    }

    $pending = @()
    $pendingNames = @()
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
        $pending += [pscustomobject]@{ Name = $name; Ref = $b }
        $pendingNames += $name
    }
    if ($pending.Count -eq 0) {
        Write-Host "$TAG 没有实际新提交，跳过完整门禁，放行"
        Write-GateLog -Kind prepush -Line ("repo=$root type=$type result=skip reason=no-new-commits")
        return 0
    }

    $fleetHome = Get-FleetHome
    $gate = Join-Path $fleetHome 'tools\gate.py'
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
        Write-Host ("$TAG [print] cwd={0} branches={1}" -f $root, ($pendingNames -join ','))
        Write-GateLog -Kind prepush -Line ("repo=$root type=$type result=print-cmd branches=" + ($pendingNames -join ','))
        return (Write-GateDeny -Rule 'print-only' -Detail '调试模式只打印不执行，推送已被拦截；确认后去掉 FLEETCORD_GATE_PRINT_CMD 再推。')
    }

    Write-Host ("$TAG 调用完整门禁（可能数分钟）：gate.py --repo {0} --timeout-min 25" -f $root)
    $envs = @{ 'PYTHONUTF8' = '1'; 'PYTHONIOENCODING' = 'utf-8' }
    $r = Invoke-Native -Exe $py -Arguments $argv -WorkingDirectory $root -TimeoutSec 1600 -Environment $envs
    $text = (([string] $r.Out) + "`n" + ([string] $r.Err)).Trim()
    if ($text) { Write-Host $text }

    if ($r.TimedOut) {
        Write-Host ''
        Write-Host "$TAG 推送被拦截：完整门禁超过 26 分钟仍未返回（已被终止）"
        Write-Host "$TAG 这是门禁基础设施问题，请找 fleet 管理员；不要用 --no-verify（远端会拒收）。"
        Write-GateLog -Kind prepush -Line ("repo=$root type=$type result=block reason=timeout branches=" + ($pendingNames -join ','))
        return 1
    }

    if ($r.ExitCode -eq 0) {
        # Gate really passed: mint one short-lived receipt per approved ref so
        # the remote pre-receive gate can tell a reviewed push from a bypass.
        # The receipt tool ships next to this script; FLEETCORD_HOME may point
        # at a relocated copy, but the installed hook already points at this one.
        $receiptTool = Join-Path $PSScriptRoot 'gate_receipt.py'
        if (-not (Test-Path -LiteralPath $receiptTool)) {
            return (Write-GateDeny -Rule 'receipt-tool-missing' -Detail (
                "找不到 {0}，无法签发推送回执（远端会拒收）。" -f $receiptTool))
        }
        foreach ($p in $pending) {
            $b = $p.Ref
            $mintArgs = @($receiptTool, 'mint', '--home', $fleetHome, '--repo', $root,
                '--branch', $p.Name, '--old', [string] $b.RemoteSha, '--new', [string] $b.LocalSha,
                '--result', 'pass')
            if ($allowPush -and (Test-ProtectedBranch $p.Name)) { $mintArgs += '--allow-push' }
            $mint = Invoke-Native -Exe $py -Arguments $mintArgs -WorkingDirectory $root -TimeoutSec 60 -Environment $envs
            if ($mint.ExitCode -ne 0) {
                $mintText = (([string] $mint.Out) + "`n" + ([string] $mint.Err)).Trim()
                Write-Host $mintText
                return (Write-GateDeny -Rule 'receipt-mint' -Detail (
                    "门禁通过但回执签发失败（exit={0}）：{1}" -f $mint.ExitCode, $mintText))
            }
        }
        $flags = ''
        if ($allowPush -and $protected.Count -gt 0) {
            $flags = ' allowPush=1 protected=' + (($protected | Select-Object -Unique) -join ',')
        }
        # gate.py prints this marker only after proving with git tree equality
        # that base..head really has no file changes. It is not a bypass switch:
        # any diff, timeout or crash keeps the normal review exit code.
        $noDiff = ($text -match '(?m)^gate_result=no-diff\b')
        if ($noDiff) {
            Write-Host "$TAG no-diff 跳过（base..head 无文件差异），按通过放行"
        }
        Write-Host ("$TAG 通过（{0}，exit=0）" -f (Format-GateSeconds $script:Total.Elapsed.TotalSeconds))
        Write-Host ("$TAG 已签发推送回执：{0} 个 ref{1}" -f $pending.Count, $flags)
        $noDiffLog = ''
        if ($noDiff) { $noDiffLog = ' reason=no-diff' }
        Write-GateLog -Kind prepush -Line ("repo=$root type=$type result=pass exit=0 elapsed=" + (Format-GateSeconds $script:Total.Elapsed.TotalSeconds) + " branches=" + ($pendingNames -join ',') + " receipts=" + $pending.Count + $flags + $noDiffLog)
        return 0
    }

    $report = Find-ReviewReport -Root $root -Text $text
    Write-Host ''
    Write-Host '============================================================'
    Write-Host ("$TAG 推送被拦截：review_exit={0}" -f $r.ExitCode)
    if ($r.ExitCode -eq 2) { Write-Host '  含义：request_changes（review.py 要求修改后再推）' }
    elseif ($r.ExitCode -eq 3) { Write-Host '  含义：not reviewed（门禁没跑完，视同未过）' }
    if ($report) { Write-Host ("  review 报告: " + $report) }
    Write-Host '  不要用 --no-verify / SKIP_PUSH_GATE 绕过：会被拒绝并记录。'
    Write-Host '  本仓库长期关闭门禁：git config fleetcord.gateHooks false（风险见 docs/hard-gates.md）'
    Write-Host '============================================================'
    Write-GateLog -Kind prepush -Line ("repo=$root type=$type result=block exit={0} report={1} branches={2}" -f $r.ExitCode, $report, ($pendingNames -join ','))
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
