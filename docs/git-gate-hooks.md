# Git 提交 / 推送门禁钩子（commit & push gate hooks）

> 目的：让 `tools/gate.py` 的 review 门禁不再依赖"人记得跑"。
> 装上之后：`git commit` 会先过快速检查（A），`git push` 会先过完整 review（B），
> 不通过就**物理上**提交/推送不出去。
>
> **T412（2026-12-14）**：`--no-verify` / `SKIP_PUSH_GATE=1` 已从"跳过"改成"拒绝"。
> 门禁通过后签发推送回执，远端 pre-receive 拒收没有回执的分支更新。
> 规则、例外、临时关闭与风险见 `docs/hard-gates.md` 的「1.1 / 1.2」。

- 工具仓：`<fleet-home>`（本文件 `docs/git-gate-hooks.md`）
- 脚本：`tools/precommit-gate.ps1`、`tools/prepush-gate.ps1`、`tools/gate-hook-common.ps1`
- 安装器：`python tools/gate.py --install-hooks <repo>`（等价子命令 `install-hooks <repo>`）
- 卸载器：`python tools/gate.py --uninstall-hooks <repo>`
- 运行日志：`state/gate-hooks/precommit.log`、`state/gate-hooks/prepush.log`
- 注册表：`state/gate-hooks/repos.json`

---

## 1. 装到哪两个仓库、钩子实际落在哪

| 仓库 | 分支 | `core.hooksPath` | 钩子实际路径 | 备份 |
|---|---|---|---|---|
| 前端 `<frontend-worktree>` | `<feature-branch>` | `.husky/_`（**相对路径**，仓库本地配置） | `<frontend-worktree>\.husky\_\pre-commit`<br>`<frontend-worktree>\.husky\_\pre-push` | `pre-commit.bak-<timestamp>`<br>`pre-push.bak-<timestamp>` |
| 后端 `<backend-worktree>` | `<deploy-branch>` | `%USERPROFILE%/.dsh/git-hooks`（`~/.gitconfig` **全局**配置） | `%USERPROFILE%\.dsh\git-hooks\pre-commit`<br>`%USERPROFILE%\.dsh\git-hooks\pre-push` | 无（安装时该目录不存在/为空） |

关键点（也是踩坑点）：

1. **两个都是 worktree**。`.git/hooks` 在 common-dir（`<frontend-repo>\.git\hooks`、`<backend-repo>\.git\hooks`），但
   仓库都设了 `core.hooksPath`，git 只认 `hooksPath` 指向的目录，`.git/hooks` 里的东西一律不执行。
   安装器用 `git rev-parse --path-format=absolute --git-path hooks` 让 git 自己算出目录，所以两边都没写错位置。
2. 前端 `hooksPath` 是相对路径 `.husky/_`：git 在执行钩子时 cwd 是工作区根目录，因此解析成
   **worktree 自己的** `.husky\_`。每个 frontend worktree 的 `.husky/_` 是独立的 → **换 worktree 要重新装一次**。
3. `.husky/_` 是 gitignore 的（`*`），所以往里写文件**不会**弄脏 `git status`，也不会产生业务仓库改动。
4. 本机**没有 `pwsh`**（PowerShell 7 未安装），只有 Windows PowerShell 5.1。
   钩子按文档优先用 `pwsh`，找不到就回退 `<SystemRoot>/System32/WindowsPowerShell/v1.0/powershell.exe`，
   否则钩子会直接把所有 commit 搞挂（`pwsh: not found` → exit 127）。

### 钩子内容（最小转发 + 链式保留）

```sh
#!/bin/sh
# fleetcord-gate-hook: pre-commit hook  (installed <timestamp>)
# ...
HOOK_DIR=$(cd "$(dirname "$0")" && pwd)
HOOK_NAME=$(basename "$0")
GATE_PS="<fleet-home>/tools/precommit-gate.ps1"
PREV_HOOK="pre-commit.bak-<timestamp>"

if command -v pwsh >/dev/null 2>&1; then PS=pwsh
elif [ -x "<SystemRoot>/.../powershell.exe" ]; then PS="<SystemRoot>/.../powershell.exe"
else PS=powershell
fi

# 1) fleetcord 门禁
"$PS" -NoProfile -ExecutionPolicy Bypass -File "$GATE_PS" "$@"
RC=$?; [ "$RC" -ne 0 ] && exit "$RC"

# 2) 再跑安装前既有的钩子（husky 的 lint-staged 等），保证它原来的 $0 语义
if [ -n "$PREV_HOOK" ] && [ -f "$HOOK_DIR/$PREV_HOOK" ]; then
  ( cd "$HOOK_DIR" && sh -c '. "$1"' "$HOOK_DIR/$HOOK_NAME" "$HOOK_DIR/$PREV_HOOK" ) || exit $?
fi
exit 0
```

**为什么要有链式执行**：前端的 `.husky/_/pre-commit` 原本是 husky 的 39 字节分发器（`h` → `.husky/pre-commit` → `pnpm exec lint-staged`）。
直接覆盖会把 husky 的 lint-staged 弄没。所以安装器把旧钩子备份成 `.bak-<时间戳>`，新钩子在**门禁通过后**用
`sh -c '. "$1"' <原 $0> <备份>` 执行它——`$0` 保留成 `.../.husky/_/pre-commit`，husky 的 `h` 才能正确推出
`.../.husky/pre-commit`，且不会递归回自己。`FLEETCORD_HOOK_NO_CHAIN=1` 可关闭链式部分。

顺序选择：**先门禁、后 husky**。门禁失败时打印的是 fleet 门禁的可执行修复建议；
husky 的 `eslint --fix` 只在门禁通过后才跑（失败信息里已给出 `npx eslint --fix ...`）。

---

## 2. A. pre-commit：拦什么 / 耗时

入口：`tools/precommit-gate.ps1`（目标 ≤ 60s，`FLEETCORD_PRECOMMIT_BUDGET_SEC` 可改预算）

仓库类型判定（根目录）：`go.mod` → 后端；`nuxt.config.ts`，或（`package.json`/`pnpm-lock.yaml` 且存在 `app/`）→ 前端；其它 → 放行（如 fleetcord 自己）。

### 前端（`<frontend-worktree>`）

| 检查 | 触发条件 | 做什么 | 失败处理 |
|---|---|---|---|
| eslint | 暂存区有 `.js/.jsx/.ts/.tsx/.vue/.mjs/.cjs` 且不在 `node_modules/.nuxt/.output/dist/coverage/.husky` | `node node_modules/eslint/bin/eslint.js <暂存文件>`（每 25 个一批，只查**暂存**文件） | **exit 1**，打印报错 + `修复建议: npx eslint --fix <files>` |
| 相关单测 | 暂存区路径命中 `app/**` 或 `tests/**` | `node node_modules/vitest/vitest.mjs run tests/unit --reporter=dot` | **exit 1**，建议 `npx vitest run tests/unit --reporter=verbose` |
| — | 暂存区只涉及 `docs/`、`i18n/` 等 | 跳过单测（不误伤纯文档提交） | — |

### 后端（`<backend-worktree>`）

| 检查 | 触发条件 | 做什么 | 失败处理 |
|---|---|---|---|
| gofmt | 暂存区有 `.go` | `gofmt -l <暂存 .go 文件>`；**先把文件按 LF 复制到临时目录再查**（见下方"CRLF"说明） | **exit 1**，建议 `gofmt -w <files>` |
| go build | 总是 | `go build ./<受影响包>`（受影响包 = 暂存 .go 文件所在目录）；碰到 `go.mod`/`go.sum`/根目录文件则 `go build ./...` | **exit 1**，建议 `go build <pkgs>` |
| go vet | 仅当 go build 超时 | `go vet <受影响包>`（规格里的降级路径） | 失败则 **exit 1** |

**两个必须知道的后端细节**

- **CRLF**：本仓库 `core.autocrlf=true`，工作区和历史 blob 里的 `.go` 都是 CRLF，而 `gofmt` 会把 CRLF 当成"待格式化"。
  直接 `gofmt -l` 会把**每一笔** Go 提交都拦下来（误报）。所以钩子先把暂存文件按 LF 写进 `%TEMP%\fleetcord-gofmt-*` 再查，
  报错时映射回仓库路径并清理临时目录。这样报出来的都是**真正的格式问题**。
- **不留编译产物**：`go build` 在编译 main 包时会把 `xxx.exe` 写到当前目录（仓库根），弄脏工作区。
  钩子先 `go list -f {{.Name}}` 判断有没有 main 包：有就 `go build -o %TEMP%\fleetcord-gobuild-*`，
  没有就不加 `-o`（库包本来不产出文件），编译产物随临时目录一起删掉。

空暂存区（`git commit --allow-empty`、`git commit --amend` 无改动）直接放行，不做任何检查。

### 耗时实测（本机，warm cache）

| 场景 | 实测 |
|---|---|
| 空暂存区（allow-empty）整条 `git commit` 链路 | **1.8s**（其中钩子 0.3s） |
| 前端：eslint 1 个文件 | **1.96s** |
| 前端：eslint 5 个文件 | **2.02s** |
| 前端：`vitest run tests/unit`（54 文件 / 677 用例全绿） | **12s** |
| 前端：暂存 1 个 app/** 文件 + 有 lint 错误（eslint + vitest 都跑） | **11.8s**（`commit` 全程） |
| 后端：`gofmt -l` 5 个文件 | **0.94s** |
| 后端：`go build ./<单个受影响包>` | **1.6s** |
| 后端：`go build ./...`（全仓，最坏情况） | **19.6s** |
| 后端：真实仓库 + 真实暂存 `.go`（`apiv1/account_security.go`，gofmt+go build ./apiv1） | **2.5s** |

→ 常规提交落在 **2~15s**，最坏（前端改 app/** 触发全量单测；后端根目录文件触发全仓编译）≈ **20~33s**，都在 60s 预算内。

### 失败输出长什么样（真实输出）

```
[pre-commit] frontend 仓库，暂存 1 个文件，预算 60s
[pre-commit] eslint 1 个文件
[pre-commit] vitest run tests/unit（暂存区触及 app/** 或 tests/**）

============================================================
[pre-commit] 提交被拦截：1 项检查失败

  1) eslint 报错
     <frontend-worktree>\app\utils\gate-probe.ts
       3:3  error  Unexpected console statement. Only these console methods are allowed: error  no-console
     ✖ 1 problem (1 error, 0 warnings)
     修复建议: npx eslint --fix app/utils/gate-probe.ts

  如确认要临时跳过本次检查：SKIP_COMMIT_GATE=1 git commit ...
  本仓库长期关闭门禁：git config fleetcord.gateHooks false
============================================================
```

---

## 3. B. pre-push：拦什么 / 耗时

入口：`tools/prepush-gate.ps1`

1. 读 git 从 stdin 喂进来的引用表：`<local ref> <local sha> <remote ref> <remote sha>`。
2. **不跑**的情况（规格要求）：
   - 推的是 tag（`refs/tags/*`）→ 跳过；
   - 删分支（local sha 全 0）→ 跳过；
   - 分支没有实际新提交（`remote_sha..local_sha` 计数为 0，或新分支的提交已全部在远端）→ 跳过；
   - 没有待推送引用（`Everything up-to-date`）→ 跳过。
3. 需要跑时调用：

   ```
   python <fleet-home>\tools\gate.py --repo <当前仓库> --timeout-min 25
   ```

4. 退出码非 0（**2 = request_changes**、3 = 未审完、超时）→ 打印 `review 报告: <.../local-review/<stamp>/review.json>` 并 **exit 1**，推送被阻止。
5. 退出码 0 → 为每个待推 ref 签发**推送回执**（`tools/gate_receipt.py`，HMAC-SHA256，默认 30 分钟），放行。
6. **T412 绕过检测**：
   - 设置 `SKIP_PUSH_GATE` / `SKIP_COMMIT_GATE` → 钩子 exit 1（`DENY rule=skip-env`）；
   - 能取到 `--no-verify`（`$HookArgs` / `FLEET_GIT_PUSH_ARGS` 等）→ exit 1（`DENY rule=no-verify`）；
   - 取不到时 `--no-verify` 会让本钩子根本不执行，于是**没有回执**，
     远端 pre-receive 必然拒收（`REJECT ... no gate receipt`）；
   - `main` / `dev` / `next/*` 需要 `FLEET_ALLOW_PUSH=1` 才允许直推（review 仍要过）；
   - `FLEETCORD_GATE_PRINT_CMD=1` 只打印命令并**拦截**，不再放行。

耗时：真正跑门禁时就是 `gate.py` / `review.py` 的耗时（封顶 25 分钟 + 1 分钟余量，超时按失败处理）。
**不跑门禁的路径**都是 2 秒级：前端 dry-run 实测 **3.0s**、后端 **1.9s**（含 git 网络往返）。

---

## 4. 怎么跳过（T412 后：只有显式、可审计的例外）

| 场景 | 命令 |
|---|---|
| ~~跳过这一次提交检查~~ | ❌ 已禁用：`SKIP_COMMIT_GATE=1 git commit ...` 现在是**拒绝信号**（pre-commit 仍按原逻辑跳过，但 pre-push 会 `DENY rule=skip-env`）；不要再用 |
| ~~跳过这一次推送检查~~ | ❌ 已禁用：`SKIP_PUSH_GATE=1 git push ...` → `[pre-push] DENY rule=skip-env`，exit 1 |
| 受保护分支（main / dev / next/*）直推 | `FLEET_ALLOW_PUSH=1 git push ...`（只解除保护分支限制，review 仍要过，回执记 `allowPush=1`） |
| 长期关掉**某个仓库**的客户端门禁 | `git -C <repo> config fleetcord.gateHooks false`（恢复：`--unset fleetcord.gateHooks`）；不签发回执，装了 pre-receive 的远端仍会拒收 |
| 想让未注册的同类仓库也跑门禁 | `FLEETCORD_GATE_ALL=1`（绕过 `repos.json` 注册表） |
| 只打印 pre-push 会执行什么 | `FLEETCORD_GATE_PRINT_CMD=1 git push` → 打印命令后**拦截**（exit 1），确认后去掉再推 |
| 远端拒收无回执的推送 | 装一次：`python tools\remote-gate.py install <bare-repo>`（策略/卸载见 `docs/hard-gates.md` 1.1） |

环境变量（PowerShell 里用 `$env:X='1'`，Git Bash 里用 `X=1`）：

| 变量 | 作用 |
|---|---|
| `SKIP_COMMIT_GATE=1` | **T412 起是拒绝信号**（pre-push 会拒绝推送）；不要再当跳过开关用 |
| `SKIP_PUSH_GATE=1` | **T412 起是拒绝信号**（pre-push / 本地 pre-receive 拒绝） |
| `FLEET_ALLOW_PUSH=1` | 允许直推受保护分支（不跳过 review） |
| `FLEET_NO_VERIFY=1`、`FLEET_GIT_PUSH_ARGS` | 声明 "本次 push 带了 --no-verify"，会被拒绝（供包装脚本传递 argv） |
| `FLEETCORD_HOOK_NO_CHAIN=1` | 不再执行被备份的旧钩子（husky 的 lint-staged 等） |
| `FLEETCORD_PRECOMMIT_BUDGET_SEC` | pre-commit 预算，默认 60 |
| `FLEETCORD_PRECOMMIT_STRICT=1` | 超时/预算不足也判定失败（默认超时按放行 + 警告） |
| `FLEETCORD_VITEST_TIMEOUT_SEC` | 单测超时，默认 180 |
| `FLEETCORD_HOME` | 工具仓位置，默认 `<fleet-home>` |
| `FLEETCORD_PYTHON` | 指定 python，默认 PATH 里的 `python` |
| `FLEETCORD_GATE_PRINT_CMD=1` | pre-push 只打印将要执行的命令（然后拦截） |

> 内部异常（脚本自己报错）默认 **fail-open**：打印醒目警告并放行，避免一个脚本 bug 让全机器都无法提交。
> 全局 hooksPath 影响范围大，这个取舍是刻意的；日志里会留下 `result=error-failopen`。
> T412 的显式拒绝规则（绕过开关、保护分支）在 fail-open 之前执行，不受这个取舍影响。

---

## 5. 怎么卸载 / 恢复

### 方式一：用卸载器（推荐，会恢复备份）

```powershell
python <fleet-home>\tools\gate.py --uninstall-hooks "<frontend-worktree>"
python <fleet-home>\tools\gate.py --uninstall-hooks "<backend-worktree>"
```

行为：
- 文件里带 `fleetcord-gate-hook` 标记的钩子才动；
- 有 `.bak-<时间戳>` 备份的**移回原位**（前端会恢复成 husky 的 39 字节分发器），没有备份的直接删除；
- 从 `state/gate-hooks/repos.json` 移除该仓库。

### 方式二：纯手删（不恢复备份）

```powershell
Remove-Item '<frontend-worktree>\.husky\_\pre-commit','<frontend-worktree>\.husky\_\pre-push'
Remove-Item '%USERPROFILE%\.dsh\git-hooks\pre-commit','%USERPROFILE%\.dsh\git-hooks\pre-push'
```

手动恢复前端 husky 分发器：把 `pre-commit.bak-<时间戳>` 改回 `pre-commit`（内容就是 `. "$(dirname "$0")/h"`）。

### 方式三：把 `core.hooksPath` 改回去

```powershell
# 前端：core.hooksPath 原本是 .husky/_
git -C '<frontend-worktree>' config core.hooksPath .husky/_

# 后端：core.hooksPath 继承全局配置，删掉仓库级覆盖即可回到全局值
git -C '<backend-worktree>' config --unset core.hooksPath

# 想看/改全局值（注意：改全局会影响本机所有没覆盖它的仓库）
git config --global --get core.hooksPath
git config --global --unset core.hooksPath
```

> 注意：**不要**为了绕过门禁去改 `core.hooksPath`，那会让 husky 一起失效。
> 只跳过一次用 `SKIP_*`，只在单个仓库关闭用 `fleetcord.gateHooks=false`。

---


## 6. 已知风险 / 边界

1. **全局 `core.hooksPath` 的影响面**：后端的 `%USERPROFILE%/.dsh/git-hooks` 来自 `~/.gitconfig`（全局），
   本机**所有没自己设 hooksPath 的仓库**都会执行这两个钩子。为了不误伤，脚本用
   `state/gate-hooks/repos.json` 做注册表：只有 `--install-hooks` 装过的仓库才真跑检查，其它仓库打印一行
   "不在 fleetcord 门禁注册表中，放行"（约 1s 开销）。`FLEETCORD_GATE_ALL=1` 可关掉这层限制。
   - 副作用：注册表被删/改名 → 退化为"按仓库类型判定"，即任何 `go.mod` 仓库都会跑门禁（含 25 分钟 review）。
   - 想给别的 worktree 也装上：`python tools/gate.py --install-hooks "<path>"`，一条命令的事。
2. **worktree**：
   - 钩子目录按 `git rev-parse --path-format=absolute --git-path hooks` 解析，backend 的钩子目录在 common-dir 之外的全局路径，
     所以 backend 的**所有 worktree 共享同一份钩子文件**；但注册表只登记了安装时指定的 worktree，其它 worktree 仍是放行。
   - 前端的 `.husky/_` 是**每个 worktree 各自一份**（相对 hooksPath 解析到工作区根），换 worktree 必须重新 `--install-hooks`。
3. **husky 会重写 `.husky/_`**：前端 `package.json` 里 `prepare: husky`，跑 `pnpm install` / `husky` 时 husky 会重建
   `.husky/_` 的分发器，把我们的钩子覆盖回 39 字节 shim。**症状**：门禁突然不跑了。
   **处理**：重新执行 `python <fleet-home>\tools\gate.py --install-hooks "<frontend-worktree>"`
   （幂等；会把新的 shim 再备份一次并接上）。可顺手看一眼 `state/gate-hooks/precommit.log` 里最近是否有记录。
4. **本机没有 pwsh**：钩子按文档先找 `pwsh`，找不到回退 Windows PowerShell 5.1。装了 PowerShell 7 后不改钩子也会自动用上。
   回退时性能略差（启动 ~0.3s），但功能一致。
5. **门禁脚本自身出错 → fail-open**：打印警告并放行（日志 `result=error-failopen`）。这是为了避免一个脚本 bug
   让全机器都提交不了；如果要反过来（出错即拦），把 `tools/precommit-gate.ps1` 末尾 catch 里的 `$code = 0` 改成 1。
6. **pre-push 依赖 `D:\local-review\review.py`** 与 `python` 在 PATH 里；缺失时脚本会打印"找不到…跳过"并放行
   （同 fail-open 取舍）。`gate.py --timeout-min 25` 超时按失败拦。
7. **`git push --dry-run` 也会跑 pre-push**（实测确认），所以 dry-run 不是"零成本"验证：无新提交/只推 tag 时不跑 review，
   有真实新提交时 dry-run 也会触发完整 review。调试用 `FLEETCORD_GATE_PRINT_CMD=1`。
8. **链式钩子的顺序**：先门禁、后 husky。门禁失败时 husky 的 `eslint --fix` 不会执行；修复建议里已经给了 `npx eslint --fix`。
   只推 tag / 删分支不跑门禁是刻意的（tag 不产生新代码路径）。
9. **钩子文件里是绝对路径**（`<fleet-home>/tools/...`）：工具仓搬家或改名后旧钩子会失败（表现为 fail-open 警告或找不到脚本），
   重新 `--install-hooks` 即可。
10. **中文与编码**：两个 `.ps1` 保存为 **UTF-8 with BOM**（Windows PowerShell 5.1 必须）；
    输出被重定向（CI / agent 抓取）时脚本会把 `[Console]::OutputEncoding` 切到 UTF-8，真实终端保持系统代码页。
11. 本仓库约定：**安装器只写钩子文件与注册表**，不 commit / 不 push 业务仓库；验证用的临时文件（`app/utils/gate-probe.ts`）
    与后端空提交都已即时还原。
12. **存量未格式化文件是真实债务**：`<backend-worktree>\main.go` 的 import 顺序本来就不符合 `gofmt`
    （`gofmt -d main.go` 会要求把 `<internal-module>/...` 排到 `github.com/gogf/...` 前面）。一旦某笔提交暂存了 `main.go`，
    门禁会如实拦下并给 `gofmt -w main.go` 的建议。想提前清账：对暂存文件跑一次 `gofmt -w`。
13. **gofmt 查的是工作区内容（按 LF 归一化后）**：极端情况下"部分暂存"（`git add -p` 只暂存一部分）时，查到的是工作区版本，
    可能与将要提交的 blob 有差异；`.go` 文件很少这么用，先记在这里。
14. **T412：`--no-verify` 的真正防线在远端**：git 不把 `push` 的 argv 传给钩子，且 `--no-verify` 会让 pre-push 完全不执行。
    客户端能取到就拒（`DENY rule=no-verify`），取不到时靠"没有回执 → 远端 pre-receive 拒收"。
    因此**只装了客户端钩子、没装远端 pre-receive 的仓库/远端，仍可能被 `--no-verify` 推上去**（见 `docs/hard-gates.md` 1.1）。
15. **回执 key 是同一台机器的信任边界**：`%FLEETCORD_HOME%\state\gate-hooks\receipt.key` 本机可读，能读 key 的人可以伪造回执；
    真实 GitLab 远端读不到本机 state，要么在服务器上部署 pre-receive 并同步 key，要么由服务端分支保护 + pipeline/AICR 兜底。
16. **T412 的拒绝规则先于 fail-open**：`SKIP_*` / `--no-verify` / 保护分支三条在脚本最前面判断，脚本后面的异常兜底
    (`result=error-failopen`) 不会把它们放行。

---

## 7. 日常操作速查

```powershell
# 装 / 刷新（幂等）
python <fleet-home>\tools\gate.py --install-hooks "<frontend-worktree>"
python <fleet-home>\tools\gate.py --install-hooks "<backend-worktree>"

# 看最近有没有真的跑过门禁
Get-Content <fleet-home>\state\gate-hooks\precommit.log -Tail 10
Get-Content <fleet-home>\state\gate-hooks\prepush.log   -Tail 10

# 看某个仓库到底用哪个 hooks 目录
git -C "<frontend-worktree>" rev-parse --path-format=absolute --git-path hooks
git -C "<backend-worktree>"         rev-parse --path-format=absolute --git-path hooks

# 卸掉（恢复备份）
python <fleet-home>\tools\gate.py --uninstall-hooks "<frontend-worktree>"
python <fleet-home>\tools\gate.py --uninstall-hooks "<backend-worktree>"

# T412 推送门禁回归（7 条用例）
python -m pytest tools\tests\test_push_gate.py -q

# 远端 pre-receive（本地 bare / 自建远端）：装一次 / 看状态 / 卸
python <fleet-home>\tools\remote-gate.py install   <bare-repo>
python <fleet-home>\tools\remote-gate.py status    <bare-repo>
python <fleet-home>\tools\remote-gate.py uninstall <bare-repo>
```
