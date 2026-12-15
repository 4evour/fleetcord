#requires -version 5.1
<#
.SYNOPSIS
    fleetcord fast pre-commit gate (target: <= 60 seconds).

.DESCRIPTION
    Called by the git pre-commit hook installed with
        python D:/fleetcord/tools/gate.py --install-hooks <repo>

    Frontend repo (package.json / pnpm-lock.yaml / nuxt.config.ts):
        * eslint on the files that are actually staged
        * relevant unit tests (npx vitest run tests/unit) when the staging area
          touches app/** or tests/**

    Backend repo (go.mod):
        * gofmt -l on the staged Go files
        * go build on the affected packages (falls back to `go vet` on timeout)

    Any failure -> actionable repair hint + exit 1, so the commit is blocked.

    Escape hatches:
        SKIP_COMMIT_GATE=1        skip this run (prints one line)
        git config fleetcord.gateHooks false   skip for this repository
        FLEETCORD_PRECOMMIT_BUDGET_SEC=<n>     change the 60s budget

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

# Keep Chinese readable when the hook output is captured (CI / agent shell)
# while leaving the native console code page alone for a real terminal.
if ([Console]::IsOutputRedirected) {
    try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }
}

. (Join-Path $PSScriptRoot 'gate-hook-common.ps1')

$TAG = '[pre-commit]'
$script:Total = [System.Diagnostics.Stopwatch]::StartNew()
$script:BudgetSec = 60
if ($env:FLEETCORD_PRECOMMIT_BUDGET_SEC -and $env:FLEETCORD_PRECOMMIT_BUDGET_SEC -match '^\d+$') {
    $script:BudgetSec = [int] $env:FLEETCORD_PRECOMMIT_BUDGET_SEC
}
$script:Strict = ($env:FLEETCORD_PRECOMMIT_STRICT -eq '1')
$script:Failures = New-Object System.Collections.ArrayList

function Add-Failure {
    param(
        [Parameter(Mandatory = $true)][string] $Title,
        [string] $Detail = '',
        [string] $Repair = ''
    )
    [void] $script:Failures.Add([pscustomobject]@{ Title = $Title; Detail = $Detail; Repair = $Repair })
}

function Get-RemainingSec {
    return [math]::Round($script:BudgetSec - $script:Total.Elapsed.TotalSeconds, 1)
}

function Show-NativeOutput {
    param([object] $Result)
    $text = (([string] $Result.Out) + "`n" + ([string] $Result.Err)).Trim()
    return $text
}

function Invoke-FrontendChecks {
    param([string] $Root, [string[]] $Staged)

    $lintExt = @('.js', '.jsx', '.ts', '.tsx', '.vue', '.mjs', '.cjs')
    $skipRe = '(^|[\\/])(node_modules|\.nuxt|\.output|dist|coverage|\.husky)([\\/]|$)'
    $targets = New-Object System.Collections.ArrayList
    foreach ($f in $Staged) {
        $ext = [System.IO.Path]::GetExtension($f).ToLowerInvariant()
        if ($lintExt -notcontains $ext) { continue }
        if ($f -match $skipRe) { continue }
        if (-not (Test-Path -LiteralPath (Join-Path $Root $f))) { continue }
        [void] $targets.Add($f)
    }

    $steps = @()
    if ($targets.Count -eq 0) {
        Write-Host "$TAG 暂存区没有 JS/TS/Vue 文件，跳过 eslint"
        $steps += 'eslint:skip'
    } else {
        $node = Get-ProgramPath 'node'
        $eslintJs = Join-Path $Root 'node_modules\eslint\bin\eslint.js'
        if (-not $node -or -not (Test-Path -LiteralPath $eslintJs)) {
            Write-Host "$TAG 未找到 node 或 node_modules/eslint/bin/eslint.js（依赖没装？），跳过 eslint"
            $steps += 'eslint:missing'
        } else {
            Write-Host ("$TAG eslint {0} 个文件" -f $targets.Count)
            $chunk = 25
            $failed = New-Object System.Collections.ArrayList
            for ($i = 0; $i -lt $targets.Count; $i += $chunk) {
                $end = [math]::Min($i + $chunk - 1, $targets.Count - 1)
                $slice = @($targets[$i..$end])
                $timeout = [int] [math]::Max(20, [math]::Min(90, (Get-RemainingSec)))
                $r = Invoke-Native -Exe $node -Arguments (@($eslintJs) + $slice) -WorkingDirectory $Root -TimeoutSec $timeout
                if ($r.TimedOut) {
                    Add-Failure -Title ("eslint 超时（{0}s）" -f $timeout) -Detail (Show-NativeOutput $r) `
                        -Repair ("npx eslint --fix " + ($slice -join ' '))
                } elseif ($r.ExitCode -ne 0) {
                    foreach ($s in $slice) { [void] $failed.Add($s) }
                    Add-Failure -Title "eslint 报错" -Detail (Show-NativeOutput $r) `
                        -Repair ("npx eslint --fix " + (($slice) -join ' '))
                }
            }
            if ($failed.Count -gt 0) {
                $steps += ('eslint:fail(' + $failed.Count + ')')
            } else {
                $steps += 'eslint:ok'
            }
        }
    }

    # unit tests only when the change actually touches app/** or tests/**
    $touchedCode = @($Staged | Where-Object { $_ -match '^(app|tests)[\\/]' })
    if ($touchedCode.Count -eq 0) {
        Write-Host "$TAG 暂存区未触及 app/** 或 tests/**，跳过相关单测"
        $steps += 'vitest:skip'
    } else {
        $node = Get-ProgramPath 'node'
        $vitestMjs = Join-Path $Root 'node_modules\vitest\vitest.mjs'
        $remaining = Get-RemainingSec
        if (-not $node -or -not (Test-Path -LiteralPath $vitestMjs)) {
            Write-Host "$TAG 未找到 node 或 node_modules/vitest/vitest.mjs，跳过相关单测"
            $steps += 'vitest:missing'
        } elseif ($remaining -lt 10 -and -not $script:Strict) {
            Write-Host ("$TAG 预算只剩 {0}s，跳过相关单测（手动跑：npx vitest run tests/unit）" -f $remaining)
            $steps += 'vitest:budget-skip'
        } else {
            $timeout = 180
            if ($env:FLEETCORD_VITEST_TIMEOUT_SEC -and $env:FLEETCORD_VITEST_TIMEOUT_SEC -match '^\d+$') {
                $timeout = [int] $env:FLEETCORD_VITEST_TIMEOUT_SEC
            }
            Write-Host "$TAG vitest run tests/unit（暂存区触及 app/** 或 tests/**）"
            $r = Invoke-Native -Exe $node -Arguments (@($vitestMjs, 'run', 'tests/unit', '--reporter=dot')) `
                -WorkingDirectory $Root -TimeoutSec $timeout
            if ($r.TimedOut) {
                if ($script:Strict) {
                    Add-Failure -Title ("vitest 超时（{0}s）" -f $timeout) -Detail (Show-NativeOutput $r) `
                        -Repair 'npx vitest run tests/unit --reporter=verbose'
                } else {
                    Write-Host ("$TAG vitest 超时（{0}s），按非阻塞处理（FLEETCORD_PRECOMMIT_STRICT=1 可改为阻塞）" -f $timeout)
                }
                $steps += 'vitest:timeout'
            } elseif ($r.ExitCode -ne 0) {
                Add-Failure -Title '相关单测失败（vitest run tests/unit）' -Detail (Show-NativeOutput $r) `
                    -Repair 'npx vitest run tests/unit --reporter=verbose'
                $steps += 'vitest:fail'
            } else {
                $steps += 'vitest:ok'
            }
        }
    }
    return $steps
}

function Invoke-BackendChecks {
    param([string] $Root, [string[]] $Staged)

    $steps = @()
    $goFiles = @($Staged | Where-Object { $_ -like '*.go' })
    $existing = @()
    foreach ($f in $goFiles) {
        if (Test-Path -LiteralPath (Join-Path $Root $f)) { $existing += $f }
    }

    if ($existing.Count -gt 0) {
        $gofmt = (Get-Command gofmt -ErrorAction SilentlyContinue)
        if (-not $gofmt) {
            $goroot = & go env GOROOT 2>$null
            if ($goroot) {
                $cand = Join-Path ([string] $goroot).Trim() 'bin\gofmt.exe'
                if (Test-Path -LiteralPath $cand) { $gofmt = $cand }
            }
        }
        if (-not $gofmt) {
            Write-Host "$TAG 找不到 gofmt，跳过格式检查"
            $steps += 'gofmt:missing'
        } else {
            $exe = $gofmt
            if ($gofmt -is [System.Management.Automation.CommandInfo]) { $exe = $gofmt.Source }
            $badFiles = @()
            $fmtError = $null
            # gofmt 把 CRLF 也当成"待格式化"；本仓库 core.autocrlf=true，工作区与历史 blob 都是 CRLF，
            # 直接查会把每一笔 Go 提交都误拦。所以先按 LF 复制到临时目录再查。
            $tmpRoot = $env:TEMP
            if (-not $tmpRoot -or -not (Test-Path -LiteralPath $tmpRoot)) {
                $tmpRoot = [System.IO.Path]::GetTempPath()
            }
            $probeDir = Join-Path $tmpRoot ('fleetcord-gofmt-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
            try {
                New-Item -ItemType Directory -Path $probeDir -Force | Out-Null
                $map = @{}
                $copies = @()
                $idx = 0
                $utf8 = New-Object System.Text.UTF8Encoding($false)
                foreach ($f in $existing) {
                    $idx++
                    $name = ('{0:d4}.go' -f $idx)
                    $target = Join-Path $probeDir $name
                    $bytes = [System.IO.File]::ReadAllBytes((Join-Path $Root $f))
                    $txt = $utf8.GetString($bytes)
                    if ($txt.Length -gt 0 -and [int] $txt[0] -eq 0xFEFF) { $txt = $txt.Substring(1) }
                    $txt = $txt -replace "`r`n", "`n"
                    [System.IO.File]::WriteAllText($target, $txt, $utf8)
                    $map[$name] = $f
                    $copies += $target
                }
                $chunk = 80
                for ($i = 0; $i -lt $copies.Count; $i += $chunk) {
                    $end = [math]::Min($i + $chunk - 1, $copies.Count - 1)
                    $slice = @($copies[$i..$end])
                    $r = Invoke-Native -Exe ([string] $exe) -Arguments (@('-l') + $slice) -WorkingDirectory $Root -TimeoutSec 30
                    if ($r.ExitCode -ne 0) {
                        $fmtError = Show-NativeOutput $r
                        break
                    }
                    foreach ($line in (([string] $r.Out) -split "`r?`n")) {
                        $item = $line.Trim()
                        if (-not $item) { continue }
                        $base = Split-Path -Leaf $item
                        if ($map.ContainsKey($base)) { $badFiles += $map[$base] } else { $badFiles += $item }
                    }
                }
            } catch {
                $fmtError = $_.Exception.Message
            } finally {
                Remove-Item -LiteralPath $probeDir -Recurse -Force -ErrorAction SilentlyContinue
            }

            if ($fmtError) {
                Add-Failure -Title 'gofmt 执行失败' -Detail $fmtError `
                    -Repair ('gofmt -w ' + ($existing -join ' '))
                $steps += 'gofmt:error'
            } elseif ($badFiles.Count -gt 0) {
                Add-Failure -Title ("gofmt 未格式化（{0} 个文件）" -f $badFiles.Count) `
                    -Detail (($badFiles -join "`n")) `
                    -Repair ('gofmt -w ' + ($badFiles -join ' '))
                $steps += ('gofmt:fail(' + $badFiles.Count + ')')
            } else {
                $steps += 'gofmt:ok'
            }
        }
    } else {
        $steps += 'gofmt:skip'
    }

    # affected packages: the directories of the staged Go files
    $dirs = @()
    foreach ($f in ($Staged | Where-Object { $_ -like '*.go' })) {
        $d = Split-Path -Parent $f
        if (-not $d -or $d -eq '.') { $dirs += '.' } else { $dirs += ($d -replace '\\', '/') }
    }
    $dirs = @($dirs | Sort-Object -Unique)
    $rootTouched = ($dirs -contains '.')
    $moduleTouched = (@($Staged | Where-Object { $_ -eq 'go.mod' -or $_ -eq 'go.sum' }).Count -gt 0)
    $pkgs = @()
    if ($rootTouched -or $moduleTouched -or $dirs.Count -eq 0) {
        $pkgs = @('./...')
    } else {
        foreach ($d in $dirs) { $pkgs += ('./' + $d) }
    }
    Write-Host ("$TAG go build {0}" -f ($pkgs -join ' '))

    $go = Get-ProgramPath 'go'
    if (-not $go) {
        Write-Host "$TAG 找不到 go，跳过编译检查"
        $steps += 'build:missing'
        return $steps
    }

    # -o <临时目录>：main 包编译出来的 .exe 写进临时目录，不会在仓库里留
    # 未跟踪产物（不带 -o 时 go build 会把 xxx.exe 丢到当前目录，弄脏工作区）。
    $tmpRoot = $env:TEMP
    if (-not $tmpRoot -or -not (Test-Path -LiteralPath $tmpRoot)) {
        $tmpRoot = [System.IO.Path]::GetTempPath()
    }
    $outDir = Join-Path $tmpRoot ('fleetcord-gobuild-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
    try {
        New-Item -ItemType Directory -Path $outDir -Force | Out-Null
    } catch { }

    $buildTimeout = [int] [math]::Max(30, [math]::Min(180, (Get-RemainingSec)))
    # -o <临时目录> 只在有 main 包时才加：只有库包时 go build -o 会报
    # "no main packages to build"，而 main 包不加 -o 又会把 xxx.exe 丢到仓库根目录。
    $hasMain = $true
    $names = & $go list -f '{{.Name}}' @pkgs 2>$null
    if ($LASTEXITCODE -eq 0 -and $names) {
        $hasMain = (@($names) -contains 'main')
    }
    try {
        if ($hasMain) {
            $buildArgs = @('build', '-o', $outDir) + $pkgs
        } else {
            $buildArgs = @('build') + $pkgs
        }
        $r = Invoke-Native -Exe $go -Arguments $buildArgs -WorkingDirectory $Root -TimeoutSec $buildTimeout
    } finally {
        Remove-Item -LiteralPath $outDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    $text = Show-NativeOutput $r
    if ($r.TimedOut) {
        Write-Host ("$TAG go build 超过 {0}s，退化为 go vet 受影响包" -f $buildTimeout)
        $vetTimeout = [int] [math]::Max(20, [math]::Min(120, (Get-RemainingSec)))
        $vr = Invoke-Native -Exe $go -Arguments (@('vet') + $pkgs) -WorkingDirectory $Root -TimeoutSec $vetTimeout
        if ($vr.ExitCode -ne 0 -or $vr.TimedOut) {
            if ($vr.TimedOut -and -not $script:Strict) {
                Write-Host ("$TAG go vet 也超时（{0}s），按非阻塞处理" -f $vetTimeout)
                $steps += 'build:timeout'
            } else {
                Add-Failure -Title 'go vet 失败（go build 超时后的退路）' -Detail (Show-NativeOutput $vr) `
                    -Repair ('go vet ' + ($pkgs -join ' '))
                $steps += 'vet:fail'
            }
        } else {
            $steps += 'build:timeout-vet-ok'
        }
    } elseif ($r.ExitCode -ne 0) {
        if ($text -match 'no (non-test )?Go files' -and $text -notmatch '\.go:[0-9]+') {
            Write-Host "$TAG 受影响目录只有测试文件，go build 无事可做"
            $steps += 'build:only-tests'
        } else {
            Add-Failure -Title 'go build 失败' -Detail $text -Repair ('go build ' + ($pkgs -join ' '))
            $steps += 'build:fail'
        }
    } else {
        $steps += 'build:ok'
    }
    return $steps
}

function Invoke-Gate {
    $root = Get-RepoRoot
    if (-not $root) {
        Write-Host "$TAG 当前目录不在 git 仓库中，放行"
        return 0
    }
    $type = Get-RepoType $root
    if ($type -eq 'unknown') {
        Write-Host "$TAG 非前端/后端仓库（无 go.mod，也无 package.json + app/），放行"
        return 0
    }
    if (-not (Test-GateScope $root $type)) {
        Write-Host ("$TAG 该仓库不在 fleetcord 门禁注册表中，放行（启用：python {0} --install-hooks `"{1}`"）" -f `
            (Join-Path (Get-FleetHome) 'tools\gate.py'), $root)
        return 0
    }
    if (Test-GateOptOut $root) {
        Write-Host "$TAG 已按 git config fleetcord.gateHooks=false 跳过提交门禁"
        return 0
    }
    if ($env:SKIP_COMMIT_GATE -eq '1') {
        Write-Host "$TAG 已按 SKIP_COMMIT_GATE 跳过提交门禁"
        Write-GateLog -Kind precommit -Line ("repo=$root type=$type result=skip reason=SKIP_COMMIT_GATE")
        return 0
    }

    $staged = @(Get-StagedFiles $root)
    if ($staged.Count -eq 0) {
        Write-Host "$TAG 暂存区为空（如 --allow-empty），无事可查，放行"
        Write-GateLog -Kind precommit -Line ("repo=$root type=$type staged=0 result=pass elapsed=" + (Format-GateSeconds $script:Total.Elapsed.TotalSeconds))
        return 0
    }

    Write-Host ("$TAG {0} 仓库，暂存 {1} 个文件，预算 {2}s" -f $type, $staged.Count, $script:BudgetSec)

    if ($type -eq 'frontend') {
        $steps = Invoke-FrontendChecks -Root $root -Staged $staged
    } else {
        $steps = Invoke-BackendChecks -Root $root -Staged $staged
    }

    $elapsed = Format-GateSeconds $script:Total.Elapsed.TotalSeconds
    $stepsText = ($steps -join ',')

    if ($script:Failures.Count -gt 0) {
        Write-Host ''
        Write-Host '============================================================'
        Write-Host ("$TAG 提交被拦截：{0} 项检查失败" -f $script:Failures.Count)
        $i = 0
        foreach ($f in $script:Failures) {
            $i++
            Write-Host ''
            Write-Host ("  {0}) {1}" -f $i, $f.Title)
            if ($f.Detail) {
                $lines = @(([string] $f.Detail) -split "`r?`n")
                $tail = $lines
                if ($lines.Count -gt 30) { $tail = $lines[($lines.Count - 30)..($lines.Count - 1)] }
                foreach ($ln in $tail) { Write-Host ("     " + $ln) }
            }
            if ($f.Repair) { Write-Host ("     修复建议: " + $f.Repair) }
        }
        Write-Host ''
        Write-Host '  如确认要临时跳过本次检查：SKIP_COMMIT_GATE=1 git commit ...'
        Write-Host '  本仓库长期关闭门禁：git config fleetcord.gateHooks false'
        Write-Host '============================================================'
        Write-GateLog -Kind precommit -Line ("repo=$root type=$type staged={0} steps={1} result=block elapsed={2}" -f $staged.Count, $stepsText, $elapsed)
        return 1
    }

    Write-Host ("$TAG 通过（{0} 个文件，{1}，{2}）" -f $staged.Count, $elapsed, $stepsText)
    Write-GateLog -Kind precommit -Line ("repo=$root type=$type staged={0} steps={1} result=pass elapsed={2}" -f $staged.Count, $stepsText, $elapsed)
    return 0
}

try {
    $code = Invoke-Gate
} catch {
    # Never turn a gate bug into "nobody can commit anywhere": fail open, loudly.
    Write-Host ("$TAG 门禁自身异常，已放行（避免阻塞提交）：{0}" -f $_.Exception.Message)
    Write-GateLog -Kind precommit -Line ("result=error-failopen error=" + $_.Exception.Message)
    $code = 0
}
exit $code
