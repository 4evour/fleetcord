# 硬门禁清单

> 判据：下面任一条不满足，**不得声称「可合并 / 已交付」**。
> 清单按执行顺序排列：提交 → 建 MR → 描述校验 → 本地评审 → 推送（客户端）→ 远端收包（pre-receive）→ AICR/流水线 → 合并。

```text
写代码
  └─[1] 提交钩子 pre-commit          通过才允许 commit
       └─ 建 MR
            ├─[2] Issue 关联          mr-lint 必须项，exit 0
            ├─[3] 描述必要章节        mr-lint 必须项，exit 0
            └─[4] 本地门禁 review     gate.py 必须留下 exit 0 产物
                  └─[5] 推送钩子 pre-push  通过才允许 push，并签发回执
                        └─[6] 远端 pre-receive 没有回执 / 带绕过开关 → 拒收
                              └─ AICR + pipeline 全绿 → 请人合并
```

---

## 1. 提交钩子（pre-commit / pre-push）

| 项 | 内容 |
|---|---|
| 判据 | `pre-commit`：暂存区前端改动 `eslint` + 相关单测 / 后端 `gofmt` + 编译通过；`pre-push`：本地门禁 `gate.py` exit 0，并签发推送回执（T412） |
| 命令 | 安装：`python tools\gate.py --install-hooks <仓库路径>`；脚本：`tools/precommit-gate.ps1`、`tools/prepush-gate.ps1` |
| 失败处理 | 按提示修到钩子放行；**不要**用 `--no-verify` / `SKIP_PUSH_GATE=1` 绕过推送（T412 起设置即拒绝）。`SKIP_COMMIT_GATE=1` 仍可跳过 pre-commit 的快速检查，但推送时设置它会被 pre-push 拒绝，且 pre-push 会重新跑完整 review。临时关闭见 1.2 |
| 不能替代 | 钩子只管「提交/推送这一下」，不替代 MR 描述校验与 AICR |

## 1.1 推送绕过检测与远端回执（T412）

背景：上周用 `git push --no-verify` + `SKIP_PUSH_GATE=1` 可以静默绕过 pre-push，
未过本地评审的提交进了远端 MR。T412 把这两条路都堵死：客户端**拒绝**绕过开关，
远端 **pre-receive** 拒收没有门禁回执的分支更新。

### 规则清单

| # | 触发条件 | 客户端 `prepush-gate.ps1` | 远端 `pre-receive` |
|---|---|---|---|
| 1 | `SKIP_PUSH_GATE` / `SKIP_COMMIT_GATE` 已设置（非空） | exit 1，`DENY rule=skip-env` | 本地传输会继承该环境变量：exit 1，`REJECT ... bypass switch set` |
| 2 | 能取到 `--no-verify`（`$HookArgs`、`FLEET_GIT_PUSH_ARGS` / `GIT_PUSH_ARGS` / `FLEET_GIT_ARGS`、`FLEET_NO_VERIFY=1`） | exit 1，`DENY rule=no-verify` | — |
| 3 | 取不到 `--no-verify`（git 根本没执行客户端钩子，所以没跑 `gate.py`、没签发回执） | 不执行 | exit 1，`REJECT ... no gate receipt` |
| 4 | 目标分支是 `refs/heads/main`、`refs/heads/dev`、`refs/heads/next/*` 且 `FLEET_ALLOW_PUSH != 1` | exit 1，`DENY rule=protected-branch` | 回执里没有 `allowPush` 也拒收 |
| 5 | `FLEETCORD_GATE_PRINT_CMD=1`（原调试放行口） | 只打印将执行的命令，exit 1，`DENY rule=print-only` | — |
| 6 | `gate.py` 退出非 0（2 / 3 / 超时） | exit 1，不签发回执 | 无回执 → 拒收 |
| 7 | `gate.py` 退出 0 | 对每个待推 ref 签发回执，exit 0 | 校验签名/ref/有效期后放行，打印 `[fleet-gate] accepted` |

> 关于「命令行含 `--no-verify`（能取到则判断，取不到则跳过）」：
> git 不会把 `push` 的 argv 传给钩子，而且 `--no-verify` 会让客户端钩子**完全不执行**，
> 所以任何客户端脚本都不可能"看见"它。T412 的做法是把这一点变成结构性保证：
> 没有执行门禁就没有回执，远端一定拒收。**不是检测不到就放行。**

### 回执（receipt）是什么

- 门禁 exit 0 后，`tools/gate_receipt.py` 为每个待推 ref 生成
  `%FLEETCORD_HOME%\state\gate-hooks\receipts\<sha>-<branch>.json`；
- 内容是 `repo / branch / old / new / result / allowPush / iat / exp / mac`，
  `mac` = HMAC-SHA256（key：`%FLEETCORD_HOME%\state\gate-hooks\receipt.key`）；
- 默认 30 分钟有效；验签失败、过期、ref 对不上、`result != pass` 都会被远端拒收；
- 回执只在**门禁真的 exit 0** 时签发；tag 推送、删分支、无新提交不产生回执也不需要回执。

### 远端 pre-receive：安装一次（本地 bare / 自建远端）

```powershell
# 在“接收端”的 bare 仓库上装（不是 clone；客户端 --no-verify 跳不过它）
python tools\remote-gate.py install <bare-repo 绝对路径>

# 只对受保护分支强制回执（默认 all：所有分支更新都要回执）
python tools\remote-gate.py install <bare> --require-receipts protected

# 查看 / 卸载
python tools\remote-gate.py status    <bare>
python tools\remote-gate.py uninstall <bare>
```

策略文件：`<bare>/fleetcord-gate.json`：

```json
{
  "version": 1,
  "requireReceipts": "all",
  "protectedBranches": ["main", "dev", "next/*"]
}
```

`requireReceipts`：`all`（默认）/ `protected` / `off`。

> 真实 GitLab 远端：pre-receive 需要部署在**服务器**上，且要能读到同一把回执 key。
> 若做不到（key 只在本机），远端这一层就退化为"服务端分支保护 + 必须的
> pipeline/AICR"，客户端 T412 规则仍然生效，但 `--no-verify` 到真实远端的
> 最终防线是服务端保护规则。见 `state/gate-hardening-report.md` 的「残留缺口」。

### 允许的例外（白名单）

| 例外 | 范围 | 说明 |
|---|---|---|
| `FLEET_ALLOW_PUSH=1` | 只解除受保护分支限制 | **不跳过 review**；门禁仍须 exit 0；回执记录 `allowPush=1`，推送日志留痕 |
| `git config fleetcord.gateHooks false` | 只关闭**当前仓库**的客户端门禁 | 只是不跑客户端 review；**不会**让远端收下没有回执的推送 |
| tag 推送 / 删分支 / 无新提交 | 不跑 review | 不产生新的代码路径（原有行为） |
| `FLEETCORD_GATE_PRINT_CMD=1` | 调试 | 只打印命令并**拦截**，不再放行 |

> 结论：**没有任何环境变量可以静默跳过推送门禁。** 要停用必须显式改仓库配置
> 或卸载远端门禁，而且这两件事都会留下可见痕迹。

## 1.2 临时关闭（含风险）

| 场景 | 命令 | 风险 / 边界 |
|---|---|---|
| 单仓库临时不跑客户端门禁 | `git -C <repo> config fleetcord.gateHooks false`；恢复：`git -C <repo> config --unset fleetcord.gateHooks` | 该仓库的 pre-push 直接放行、不评审、不签发回执；**对装了 pre-receive 的远端等于推不上去**。忘恢复会让门禁长期失效，恢复后要重跑 `gate.py` |
| 卸载远端门禁（拆机 / 退役） | `python tools\remote-gate.py uninstall <bare>` | **这是真正拆掉最后一道防线**：之后任何人 `--no-verify` 都能推。只允许在仓库退役时做，且在变更单里写明 |
| 删除回执 key | ❌ 不要做 | 验签失败是 fail-closed，会把所有人的推送全部拦死 |
| 改 `core.hooksPath` / 删钩子 | ❌ 不要做 | 会让 husky 等既有钩子一起失效；远端回执仍会拒收，问题更难排查 |

> `--no-verify`、`SKIP_PUSH_GATE=1`、`SKIP_COMMIT_GATE=1` **不属于**临时关闭手段；
> 它们现在是拒绝信号，会在客户端或远端直接 exit 1。

## 2. MR 描述：必须关联 Issue

| 项 | 内容 |
|---|---|
| 判据 | 描述里出现 `Relates to` / `Closes` / `Fixes` 等关联词 + `#<数字>`，或 `Projects_MGMT/... #<数字>`；只写 `#4072`、只贴 issue 链接都不算 |
| 命令 | `python tools\mr-lint.py --project <id> --iid <iid>`（或 `--url <MR 链接>`）→ 检查项 `issue-link` 必须 PASS |
| 失败处理 | 加一行 `Relates to Projects_MGMT/<repo>#<issue>` 或 `Closes #<issue>`，重跑至 exit 0 |
| 背景 | `!571` 初次提交时没有任何 Issue 关联，靠人事后指出；这条现在自动校验 |

## 3. MR 描述：必要章节与标题

| 项 | 内容 |
|---|---|
| 判据（必须） | 有 `## 改动` / `## 变更` / `## 改了什么` 任一；有 `## 验证` / `## 测试` 且正文给出**具体命令或结果**（pytest / vitest / eslint / go test / `exit 0` / `N 用例通过`…） |
| 判据（建议，只 WARN） | 有 `## 已知限制`；标题不是 `fix` / `update` / `修改` 这类单词 |
| 命令 | 同 `mr-lint.py`，检查项 `changes-section` / `verify-section`（`known-limits` / `title` 为建议项） |
| 失败处理 | 按报告里的「怎么修」补小节；`## 修改内容` 不认，改成 `改动/变更/改了什么` |
| 说明 | 章节缺失 / 验证写「都测过了」→ exit 2；只有建议项不达标 → 仍 exit 0 |

## 4. 本地门禁（review 产物）

| 项 | 内容 |
|---|---|
| 判据 | 每次代码改动都要有一条 `python tools\gate.py --repo <仓库根>` 的 **exit 0 产物**（`<git-common-dir>/local-review/<时间戳>/review.json`） |
| 命令 | `python tools\gate.py --repo <仓库根>`；首轮 `--base auto` 全量，之后自动增量 |
| 失败处理 | exit 2 = 需修改；exit 1/3 = 未验证；**没有产物 = 未评审**，不得声称已评审 |
| 细化 | 见 `docs/mr-aicr-protocol.md`「本地 review 产物（硬门禁）」 |

---

## 退出码对照

| 工具 | 0 | 2 | 1 / 3 |
|---|---|---|---|
| `tools/gate.py` | 评审通过（approve） | 需修改（request_changes / prelint fail） | 未评审 / 出错 |
| `tools/mr-lint.py` | 全部必须项通过 | 至少一个必须项失败 | 3 = 未校验（参数/凭据/API 错误） |
| `tools/prepush-gate.ps1` | 门禁通过并签发回执 | — | 1 = 拒绝（绕过开关 / 保护分支 / review 未过 / 回执签发失败） |
| `tools/gate_receipt.py verify`（远端） | 回执有效，放行 | — | 1 = 拒收（无回执 / 签名不符 / 过期 / 保护分支未放行 / 带绕过开关） |

## 验证与回归

```powershell
# 自动化用例（7 条，含“设置 SKIP_PUSH_GATE 拒绝”与“正常通过放行”）
python -m pytest tools/tests/test_push_gate.py -q

```

## 相关文档

- `docs/mr-lint.md` — 检查项细则、输出、修法、未覆盖风险
- `docs/mr-aicr-protocol.md` — MR/AICR 固定流程、本地 review 产物、需求单双向关联
- `docs/git-gate-hooks.md` — 钩子安装/卸载、编码与 worktree 细节
- `tools/precommit-gate.ps1` / `tools/prepush-gate.ps1` — 钩子实现；安装/卸载用 `python tools\gate.py --install-hooks <repo>` / `--uninstall-hooks <repo>`
- `tools/gate_receipt.py` — 回执签发（客户端）与校验（远端 pre-receive）
- `tools/remote-gate.py` — 远端 pre-receive 门禁安装/卸载/状态
- `tools/tests/test_push_gate.py` — T412 自动化用例
