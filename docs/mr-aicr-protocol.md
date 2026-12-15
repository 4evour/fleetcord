# MR / AICR 协作规则（本地开发固定流程）

> 触发：任何提交到 MR、等待 AI Code Review（AICR）的场景。2026-12-01 定稿。

## 核心：**请求评审后冻结分支**

1. **MR 一旦触发 AICR（自动 webhook 或 `/code-review-by-mr`），立即冻结分支**：不提交、不推送、不做「顺手清理」、不处理建议级意见。
   **触发时机（R11/T222）**：**push 完立刻在 MR 评论 `/code-review-by-mr` 主动触发，不等流水线到 success/manual**（流水线太慢）；AICR 期间继续盯流水线，两边结果都报。
2. **只有 AICR 返回阻塞（BLOCKING）时才允许改**；改完**只推一次**，推完立刻重新请求评审，然后再次冻结。
3. **建议级（S*）意见**：要么明确回复「本轮不改，理由…」，要么等评审结论后单独开一轮——**绝不在评审进行中改**。
4. **每次推送都会重置 AICR 进度**：重复推送等于反复重跑评审，既浪费评审资源，也会让「已有任务在运行」成为常态。

## 触发命令（按仓库区分）

**AICR 的触发命令按仓库不同；写错不会触发，也不会报错，只会白等。**

| 仓库 | 触发命令 |
|---|---|
| `fofa/core/frontend/fofa-frontend-v5`（前端） | **`/frontend-code-review`** |
| `fofa/core/backend/backend`（后端） | **`/cr-beta`**（2026-12-10 起后端统一用这个；旧的 `/code-review-by-mr` 已停用） |

- **无效写法**：`!cr-review`、`/cr-review`、`cr-review` 这类简写**不会触发任何评审**——2026-12-01 就因为写了这种命令，白等了一整轮。
- 不确定时按上表逐字复制命令，别自己造缩写。

## 评审状态的唯一可信来源

- **直接读 MR 评论**：`glab api "projects/<id>/merge_requests/<iid>/notes?per_page=20&sort=desc"`，人工看「通过 / 打回」；
- **禁止把后台 watcher / 脚本输出当作决策依据**；任何「评审卡住/锁死」的判断必须先做一次直接查询，并校验返回非空；
- 需要等待时用「sleep + 同一条直查命令」，失败显式报错，不能把「查不到」当「没有结果」。
- **先看机器人有没有回帖，再谈结论**：触发成功后，机器人会先回一条「已开始 / 已有任务在运行，预计 …」的回执，之后才出「通过 / 打回」结论。**没有这条回执就说明没触发**（命令写错、写了无效简写、MR 已关闭等）。
  没回执时**3 分钟后重试一次**触发命令，并在卡片里记录「第 N 次触发 / 时间 / 回执内容」；连续两次没回执就升级给用户，不要继续空等。

## 30 分钟死线（2026-12-10 定）

触发 AICR 后 **30 分钟**没有任何结论，就重发一次触发命令；同一条 MR 连续两次到点仍无结论，升级给用户。

- 自动执行：`python tools\aicr-watch.py --retrigger --deadline-min 30`，它会读每个 MR 最近一次触发时间，超过死线且触发后没有结论就重发触发命令；
- 判断依据只看“触发时间之后有没有机器人结论”，不看评论总数（提交类通知不算结论）；
- 手动重启由用户执行时，话术相同：重发触发命令即可，不需要改代码。

## 修复轮次

- 每个 MR 最多 **3 轮**修复；每轮结束写卡记录：轮次、改了什么（文件:行）、验证命令与退出码、MR 回复链接；
- 3 轮仍不清零 → 升级给用户（给 2–3 个选项 + 推荐），不得无限循环。

## 数据红线（#3982 类）

- `local-dev/seed/assets/assets.jsonl` **只改现有行的列，不新增行**；`manifest.json` 不改；
- 需要新场景数据时，用**测试运行时注入 + teardown 清理**，不写进 seed。

## 提交前 5 条硬动作（AICR 历史语料导出，2026-12-10）

> 来源：1255 条 AICR 历史阻塞的统计。`error-corpus.md` 记「为什么被打回」，本节记「提交前必须做什么」，逐条过一遍再提交。

1. **AC 对用例**：派工/自查时，每条验收 AC 对一条端到端用例；覆盖率只是下限，不是证据。
2. **断言附证据**：MR 描述里每条断言都附可复核的证据链接（job / 命令 / commit）；拿不出链接的断言，改成「待确认」。
3. **第二条判定路径**：提交前自问「这处改动有没有第二条判定路径」——同一语义若在第二个入口还有一份判定，本次 MR 内合并，不允许两套并存。
4. **机制可证伪**：新增机制必须附一条能证伪它的用例；写不出这条用例，说明机制不该加。
5. **复杂度预算**：单 MR 净增 ≤150 行、新增抽象 ≤2 个、新增文件 ≤3 个；超出先在 MR 描述里写明理由并等 lead 点头（与 `error-corpus.md` 模式 B 的 ≤200 行旧预算冲突时，以本节的 ≤150 行为准）。

## 合并前 5 条核对清单（全绿才请求合并，T186）

> 顺序执行，五种事实缺一不可：任一条 ❌ 就停——1–4 未全绿**不请求合并**，第 5 条失败**直接停并上报**（数据红线）。**合并动作一律由人执行，AI 不自动合并。**

- [ ] **seed 契约（改过 `local-dev/` 才需要）**
```powershell
git diff --numstat origin/dev...HEAD -- local-dev   # 增=删，行数不变（不新增行）
wc -l local-dev/seed/assets/assets.jsonl            # 与改动前一致（当前 27）
bash local-dev/tests/seed-data.test                  # 必须 PASS
```
判据：**不新增 seed 行**（除非用户明确批准）；同一资产的 `ip/port/protocol/lastupdatetime` 在 ES 与 Doris 必须一致，**禁止用 `doris.ip` / `doris.id` 覆盖造出「两个不同资产」**；需要新场景时优先复用零引用的现有行。
- [ ] **① 本地 review exit 0，且产物存在**
  ```powershell
  python D:\local-review\review.py --repo <仓库根> --base auto --prelint --json
  Test-Path <review 输出里的 report 路径>   # 期望 True
  ```
  判据：exit **0**（approve）。2=request_changes（含 prelint 违规）、1=needs_verification、3=没跑或没产出报告，**都不算通过**；不准写「应该没问题」。

- [ ] **② AICR 最新结论（记 note id）**
  ```powershell
  glab api "projects/<id>/merge_requests/<iid>/notes?per_page=1&sort=desc" | ConvertFrom-Json | Select-Object id,created_at,body
  ```
  判据：最新一条是机器人「通过 / 打回」结论，把它的 **note id** 写进汇报；只有「已开始 / 已有任务在运行」回执不算结论，继续等或按冻结规则处理。

- [ ] **③ 流水线 job 状态**
  ```powershell
  glab api "projects/<id>/pipelines?ref=<branch>&per_page=1"
  glab api "projects/<id>/pipelines/<pipeline_id>/jobs?per_page=100"
  ```
  判据：部署前**必需作业全绿**。失败要贴 job 名 + 链接，不写「重试后应该会过」；必需作业未全绿**不得请求合并**。

- [ ] **④ 需求单关联（双向可查）**
  ```powershell
  glab mr view <iid>                                          # 描述须含 Closes/Relates to <group>/<project>#<iid>
  glab api "projects/<id>/issues/<issue_iid>/related_merge_requests"
  ```
  判据：MR 描述有关联句，且需求单的 `related_merge_requests` 里能看到本 MR（缺一边都不通过）。

- [ ] **⑤ seed / 数据红线**
  ```powershell
  git diff --numstat <base>..HEAD -- local-dev
  git diff --name-only <base>..HEAD -- local-dev/seed
  git diff --check
  ```
  判据：`local-dev/seed/assets/assets.jsonl` **只改现有行的列、不新增行**（增删行数相等，且不出现新资产行）；`manifest.json` 不在改动列表；`git diff --check` 无输出。需要新场景数据时用运行时注入 + teardown，不写进 seed。

**全绿后**：把上面的 ①②③ 证据（report 路径 + note id + pipeline/job 链接）贴进 MR 评论并**回读确认可见**，再请人合并。

## 交付前本地 review（lead 做）

1. `git diff` 逐文件看改动面；
2. 构建与定向测试，贴命令与退出码；
3. 集成测试包用 `-tags integration` 编译校验；
4. seed 红线用 `git diff --numstat <base>..HEAD -- local-dev` 证明；
5. `git diff --check` 无空白错误；
6. 通过后才推送并在 MR 回复评审。

## 本地 review 产物（硬门禁）

每一次代码改动都必须有一条 `python tools\fleetd.py review --repo <仓库根>` 的 **exit 0 产物**；首轮 `--base auto` 全量，之后 `--since <上一轮 head>` 增量（不带参数时按 `<git-common-dir>/local-review/last-reviewed-head` 自动选）。产物在 `<git-common-dir>/local-review/<时间戳>/`（`review.json` + `review.md`）。

- 没有产物 = 未评审，**不得声称已评审**；`fleetd watch` 会对没有 approve 产物的 MR head 推 `review-missing` 事件，`fleetd inbox` 也会列出来。
- exit 2 = 需修改；exit 1/3 = 未验证（照样不得声称已评审）。

## MR 描述门禁（硬门禁）

建 MR 后**立刻**跑 `python tools\mr-lint.py --project <id> --iid <iid>`（或 `--url <MR 链接>`）：Issue 关联 / 改动小节 / 验证小节三项必须全过（exit 0）；任一失败（exit 2）按报告补描述后重跑，**不得把「请人 review」当补描述的兜底**。细则见 `docs/mr-lint.md`，全部硬门禁汇总见 `docs/hard-gates.md`。

## 任务书模板句（可直接粘贴）

> 触发评审用 `<仓库对应命令>`（前端 `/frontend-code-review`、后端 `/cr-beta`）；触发后 3/5/8 分钟各查一次 MR 评论并记录回帖（出现「已开始 / 已有任务在运行」才算触发成功，没有回帖就在 3 分钟后重试一次）。

---

## 决策记录（2026-12-10）

| 决策 | 内容 |
|---|---|
| 本地 review 提速 | 只做「记录键 = 仓库+分支」的增量改造；分块并行、`--quick` 快检**暂不做** |
| `/cr-beta` 来源 | 由钉钉管理后台统一配置；后端仓库与钉钉管理后台仓库都使用这一条命令，旧的 `/code-review-by-mr` 停用 |
| 验收环境 | **不额外起 MR 预览环境**；AICR 通过后直接在 dev 环境验收（联调也在 dev 环境做） |
| 合并节奏 | 不自动合并；由用户在证据齐（AICR 通过 + 关键流水线 job 绿）后决定是否合并 |
