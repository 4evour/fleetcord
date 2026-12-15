# MR 描述门禁：`tools/mr-lint.py`

一句话：**建 MR 后立刻跑**，必须项全过（exit 0）才算「描述合格」；任一必须项失败（exit 2）就补描述，别等人来问。

## 什么时候跑

1. **建 MR 后第一件事**——描述写完、点「请 review」之前；
2. 每次改描述之后（补 Issue 关联、补验证方式后重跑一次）；
3. 合并前抽查（和本地 review / AICR 并列，不互相替代）。

## 用法

```powershell
# 按项目 id / iid
python tools\mr-lint.py --project 2160 --iid 571

# 按完整 project path
python tools\mr-lint.py --project fofa/core/frontend/fofa-frontend-v5 --iid 571

# 按 MR 链接（/ -/merge_requests/<iid> 都认）
python tools\mr-lint.py --url https://git.gobies.org/fofa/core/frontend/fofa-frontend-v5/-/merge_requests/571

# 机器可读
python tools\mr-lint.py --project 784 --iid 1275 --json
```

- token 复用现有取法：从 `git -C <repo> remote get-url origin` 的凭据里提取（同 `tools/aicr-watch.py`），前端项目在同 host 上自动复用；`--repo` 可指定别的仓库，`--host` 可覆盖 host。**token 不会被打印**，也不进 JSON。
- **只读**：只调用 `GET /api/v4/projects/:id/merge_requests/:iid`，不修改描述、不评论、不改状态。

## 检查项与判定规则

| 级别 | 检查 | 判定规则 | 证据 |
|---|---|---|---|
| **必须** | 关联 Issue | 同一行出现 `Relates to` / `Closes` / `Fixes` / `Resolves` / `Implements` / `Refs` / `References` + `#<数字>`；或出现 `Projects_MGMT/<...>#<数字>`（中间空格可有可无） | 命中的那一行原文 |
| **必须** | 改动说明小节 | 标题行命中 `改动` / `变更` / `改了什么` 任一（如 `## 改动`、`## 变更`、`### 改了什么`） | 命中的标题 |
| **必须** | 验证小节 | 标题命中 `验证` / `测试` / `自测`，且该小节内（含标题）出现**具体命令**或**结果** | `## 验证 → <命中行>` |
| 建议 | 已知限制小节 | 标题命中 `已知限制` / `已知问题` / `已知风险` / `限制与风险`；缺失只 WARN | 命中的标题 |
| 建议 | 标题不是单词 | 标题不能只是 `fix` / `update` / `修改` / `修复` / `更新` / `bugfix` / `fix bug` 等；`fix(result): …` 算合格 | 标题原文 |

**验证小节认什么：**

- 命令关键字：`pytest`、`vitest`、`jest`、`playwright`、`cypress`、`eslint`、`tsc`/`vue-tsc`、`go test`/`go vet`/`go build`、`ruff`/`flake8`/`mypy`、`mvn`、`gradle`、`pnpm`/`npm`/`yarn`/`npx`、`curl`、`docker compose`、`python -m` 等；
- 结果：`54 文件 / 677 用例通过`、`677 passed`、`exit 0`、`0 告警` 等；
- **不认**：`都测过了`、`见截图`、`没问题`（没有可复核的命令或结果）。
- `## 未验证` 不算验证小节；`## 无头浏览器验证结果（Playwright Chromium）` 算（`无头` 不是「未验证」）。

**Issue 关联不认什么：** 只写 `#4072`、只贴 `https://…/-/issues/4072`、`关联需求单：<url>` 都不算，必须带关联词（或 `Projects_MGMT/... #n` 形式）。这是历史 MR 被拦下的原因。

> 口径边界：改动小节只认 `改动` / `变更` / `改了什么`。`## 修改内容` 目前**不认**——按门禁口径请改成三者之一；这是有意严格，避免「小节名字对、内容随便」的擦边。

## 输出

人读报告（每项 PASS/FAIL/WARN + 证据句 + 失败项的「怎么修」）：

```text
必须项（3）
  [PASS] 关联 Issue     描述里有 Relates to / Closes / Fixes + #<数字>，或 Projects_MGMT/... #<数字>
         证据：Relates to Projects_MGMT/featuredesign#4072
  ...
结论：PASS — 必须项 3/3 通过，建议项 2/2 通过（exit 0）
```

`--json` 输出：`project_id` / `project_path` / `iid` / `title` / `state` / `web_url` / `checks[]`（含 `id`、`level`、`status`、`evidence`、`hint`）/ `summary` / `verdict` / `exit_code`。

## 退出码

| 退出码 | 含义 | 怎么处理 |
|---|---|---|
| `0` | 所有必须项通过（建议项可能仍有 WARN） | 可以请人 review |
| `2` | 至少一个必须项失败 | 按 FAIL 的「怎么修」补描述，重跑至 0 |
| `3` | **未校验**：参数用法错、找不到凭据、API 401/403/404、网络错误 | 不是通过也不是失败；修好环境后重跑，**不得当 0 使用** |

`2 = 需修改` 与 `tools/gate.py` 语义一致；`3 = 未校验` 对齐 gate.py「没审过不算过」。

## 怎么修（复制即用）

```markdown
## 关联 Issue

Relates to Projects_MGMT/featuredesign#4072

## 改了什么

- `app/components/.../Xxx.vue`：证书区在受限 / 读取失败时显示对应提示

## 验证

- `npx vitest run tests/unit` → 54 文件 / 677 用例通过
- `npx eslint <改动文件>` → 0 告警

## 已知限制

- 本轮不处理 xxx；确实没有就写「无」
```

标题写成 `fix(result): 证书区区分受限与读取失败 (#4072)`，不要只写 `fix`。


## 未覆盖的风险

- **只查形式，不查真假**：描述写了 `## 改了什么` / 验证命令，不代表内容与 diff 一致；内容真实性仍靠本地 review 与 AICR。
- **不校验 Issue 归属**：不判断 `#4072` 是否与本 MR 同一需求、是否 closed、是否属于 `Projects_MGMT` 下正确项目；双向关联（Issue 的 `related_merge_requests`）仍需按 `docs/mr-aicr-protocol.md` ④ 的命令核。
- **不校验截图/流水线**：截图可访问性、pipeline 绿不绿不在本工具范围。
- **跨行关联不认**：关键字一行、`#<n>` 在下一行时不通过（`Projects_MGMT/... #n` 形式可覆盖常见写法）。
- **口径严格的历史误判**：老 MR 用 `## 修改内容` 会被判缺小节；按本门禁请统一成 `改动/变更/改了什么`。
- **依赖 git remote 凭据**：没有带 token 的 https remote（纯 ssh、凭证过期）时只能 exit 3；需 `--repo` 指向一个带凭据的仓库。
