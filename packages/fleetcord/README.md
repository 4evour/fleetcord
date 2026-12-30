# dsh-fleet · 指挥台（DSH 插件）

一个干净窗口里管多个 DSH 会话：左边是任务/会话列表，中间是主对话（宿主原生视图，唯一输入框），主对话负责委派、验收、返工与按固定 markdown 汇报。

当前版本是 **MVP-B″ + 任务表**：侧边栏入口、常驻面板、左栏「任务 / 会话」双视图、中栏宿主原生主对话、**右栏点任务滑出的宿主原生 worker 会话**（`SessionProvider` + `conversation.content` Factory，零宿主补丁）。

任务表由边车 `tools/fleetd.py parse-reports --watch` 写入：它扫 `<DSH_HOME>/sessions` 的会话日志，把主对话里 `**汇报 · T01 …**` 固定格式块 upsert 进 `state.json`（状态、轮次、✅/❌ 计数）；插件左栏每 5 秒读 `/fleet/api/state` 刷新，并支持「全部 / 进行中 / 待拍板 / 已完成」过滤。host 不再订阅 `session/event` 解析（解析规则改动只需重启边车，不必重启 DSH）。任务卡只在汇报带 `- **会话**：session-…` 时才绑定 worker（显示「未绑定 worker」时不跳转）；缺验收行且缺「结论+下一步」的不完整汇报不生成任务；轮次只从「证据」（或验收）行读取，不会被「下一步」里的下一轮带高。

## 任务表边车（迁移后必需）

host 侧的事件解析 effect 已删除；不启动边车，新汇报不会进入任务表。边车与 DSH 是两个进程，重启 DSH 不需要重启边车，反之亦然。

新任务建议用 `python tools/fleetd.py report --task T07 --status verifying --acceptance 3/5 --note …` 直接写结构化卡片（只改显式传入字段，卡片带 `source="fleetd-report"`）；`parse-reports` 降级为旧会话兜底，并跳过这些卡片，避免聊天文本汇报覆盖命令上报结果（watch 日志里的 `skipped_report_source=N` 可观察）。宿主的 `/fleet/api/state` POST 会按白名单重建 task、丢掉 `source` 等未知字段，所以 sidecar 另用仅自己读写的 `report-authority.json` 记「这张卡由 report 写」；解析器同时认 `source` 与这份账本。解析器的 200 卡上限只裁聊天解析卡：report 卡不计入、也不会被裁，所以满 200 卡后新建的 report 卡不会被下一次扫描写回时丢掉。

**依赖**：Python 3.9+、`zstandard`（读会话日志的 zstd 帧）；隐藏窗口启动用仓内 `tools/winspawn.py`，不依赖仓库外的目录。

```powershell
python -m pip install zstandard
```

**手动启动**（停在哪个终端就跑到 Ctrl+C；stdout 重定向到哪都行，watch 自己写 `heartbeat.json`）：

```powershell
cd <repo>
python tools/fleetd.py parse-reports --watch        # 默认每 3 秒扫一次
python tools/fleetd.py parse-reports                # 只扫一次，排查用
python tools/fleetd.py parse-reports --all --full   # 全量重放（忽略 offsets）
```

**常驻心跳汇报（T212）**：`python tools/fleetd.py watch` 每轮（默认 30s）检查 `state\fleet_watch\targets.json` 里 `workspaces[]` 绑定的 worker：turn 起止、工具切换、卡片字段变化立即推一行；无变化每 `heartbeat_minutes`（默认 10，0=关闭）推一行摘要；没有非终态/在跑任务时完全静默。`notify` 可选（缺省 `commanderSessionId`/`lead`），走现有 relay 队列；`state\fleet_watch\heartbeat-ledger.json` 记 `lastPushedAt/lastState`，重启不重复推，失败下一轮重试。配置示例见 `docs\fleet-operator-playbook.md` §4.2。

**重启后自愈**（推荐；三个边车一起）：`tools/fleet-bootstrap.ps1` 读取本 `FLEET_HOME` 下三个边车进程自己写的身份文件（`heartbeat.json`、`health-monitor.pid`、`sidecar-watchdog.pid`），缺哪个就用隐藏窗口补哪个；已在跑的不重复起（幂等），输出一段 JSON 状态。身份只由文件 + pid 存活 + 进程创建时间决定，不遍历全局进程表、不匹配命令行。**一个 `FLEET_HOME` 同时只允许 1 个 watcher / monitor / watchdog；同一 checkout 的不同 `FLEET_HOME` 可以并行各跑 1 套**（各自的身份文件与 lifetime lock 相互隔离）。

```powershell
cd <repo>
powershell -NoProfile -ExecutionPolicy Bypass -File tools\fleet-bootstrap.ps1
# 只看会做什么、不启动：加 -DryRun
# 只预览计划任务命令、不注册：加 -Register -WhatIf
```

一次性安装（**默认不注册计划任务**，需要你本人执行一次；之后每次登录自动跑）。把 `<repo>` 换成仓库绝对路径（计划任务不接受相对路径）：

```powershell
schtasks /Create /TN "DSH-Fleet-Sidecars" /SC ONLOGON /RL LIMITED `
  /TR "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File <repo>\tools\fleet-bootstrap.ps1" /F
# 也可以让脚本自己注册（同样需要你主动加 -Register）：
powershell -NoProfile -ExecutionPolicy Bypass -File tools\fleet-bootstrap.ps1 -Register
```

- 日志与心跳：`health-monitor` / `sidecar-watchdog` 写 `~/.dsh/dsh-fleet/logs/<name>.log` 与 `<name>.err.log`（追加）；`parse-reports` 的 stdout 仍写 `fleetd-watch.out.log`，但存活判定以 watch 自己写的 `heartbeat.json` 为准（`home`/`sid`/`alias`/`pid`/`createdAt`/`lastBeatAt`/`cycle`/`scriptFingerprint`；pid 复用用进程创建时间校验）。`fleet_sidecar_guard.py` / `fleet_state_lint.py` / `sidecar-watchdog.py` / bootstrap 共用 `fleet_identity.py`。所以手动启动、相对路径、把 stdout 指到别处都不会被误判。旧版边车没有身份文件时标 `unverified`：不接管、不起第二个、也不杀；升级后人工重启一次即可。
- 注册后每次登录都会跑一遍 bootstrap；已在跑就什么都不做。
- **升级注意**：旧版边车没有 `heartbeat.json`/`.pid` 身份文件。bootstrap 会把「旧 monitor 的 audit-dir pidfile」「旧 watchdog 的新鲜日志」「旧 watcher 的新鲜日志/parse.lock」判为 `unverified`（不重复启动、不强杀），所以升级时请先人工停掉旧的 watcher/monitor/watchdog 一次，再跑 bootstrap；旧日志停止更新约 60 秒后自动判定为 down 并启动新的一套（也可稍后重跑 bootstrap）。新代码启动后写自己的身份文件，之后不再需要人工干预。
- **验收标准**：重启并登录后 ≤120 秒，`python tools/fleet_sidecar_guard.py --json` 的 `verdict=ok`，三个身份文件各指向 1 个存活进程；`state/ux-audit/health-monitor.jsonl` 有新行；连续 3 天无人干预无异常告警。
- 一键复验（会先按本 `FLEET_HOME` 的身份停掉三个边车再启动；运维测试，不属于 `python -m unittest`）。**`-Restart` 只会停身份匹配的进程**；请用隔离的 `FLEET_HOME`/`FLEET_AUDIT_DIR` 跑，避免碰到 live 边车：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\tests\verify-bootstrap.ps1 -Restart
# 只问 bootstrap 会做什么、不启动/不停止任何进程（可贴着 live 边车跑）：
powershell -NoProfile -ExecutionPolicy Bypass -File tools\tests\verify-bootstrap.ps1 -DryRun
# 同时验证两个 bootstrap 并发启动不会产生重复进程：
powershell -NoProfile -ExecutionPolicy Bypass -File tools\tests\verify-bootstrap.ps1 -Restart -Race
```

- 回滚：`schtasks /Delete /TN "DSH-Fleet-Sidecars" /F` 删除计划任务；停三个边车用 `python tools/fleet_identity.py stop --home <FLEET_HOME>`（只杀身份文件匹配的 pid；`unverified`/旧式纯数字 pidfile 会拒绝并返回非 0），health monitor 也可单独 `python tools/fleet_health_monitor.py --stop`；`state.json` 从写前备份恢复。要让聊天汇报重新覆盖命令上报的卡，重启 watcher 时加 `--overwrite-reported`（同时忽略 `source` 与 `report-authority.json`）。

**文件位置**（都在 `%USERPROFILE%\.dsh\dsh-fleet\`，或 `$env:DSH_HOME\dsh-fleet\`）：

| 文件 | 写入方 | 用途 |
|---|---|---|
| `state.json` | 边车（主）+ host `/fleet/api/state` | 任务表；两边都用 tmp+rename，`state.lock` 只被边车持有 |
| `report-authority.json` | `fleetd.py report` 独占 | 「这张卡由 report 写」的账本（id → reportedAt），宿主不读不写；用于宿主写回丢字段后仍让解析器跳过 |
| `parse-offsets.json` | 边车 | 每会话已读字节偏移、半行 pending、size/mtime |
| `heartbeat.json` | `fleetd.py parse-reports --watch` 独占 | 身份+存活心跳：`home`/`sid`/`alias`/`pid`/`createdAt`/`lastBeatAt`/`cycle`/`scriptFingerprint` 与最近一轮摘要；stdout 指到哪都不影响；正常退出标 `state="stopped"` |
| `health-monitor.pid` | `fleet_health_monitor.py` 独占 | 常驻 monitor 的 JSON 身份（kind/home/sid/pid/createdAt/commandFingerprint）；`--once` 不写不覆盖，正常退出删除，`--stop` 校验后才杀 |
| `sidecar-watchdog.pid` | `sidecar-watchdog.py` 独占 | 常驻 watchdog 的 JSON 身份；guard/lint/bootstrap 读它判断守护是否在跑 |
| `watcher.lock` / `health-monitor.lock` / `sidecar-watchdog.lock` | 各常驻边车 | 每个 home 的 lifetime OS 锁：同类只允许 1 个；进程退出自动释放，不需要清残留 |
| `state.lock` / `parse.lock` | 边车 | 跨进程写锁 / 防重复扫描；进程退出自动释放 |
| `relay-queue.jsonl` / `relay-log.jsonl` / `relay-dead.jsonl` | host + `fleetd.py send` | A2A 投递队列、投递日志、过期死信 |

`scriptFingerprint`（脚本路径+大小+mtime）与 `commandFingerprint`（启动命令）只作为审计/诊断记录，**不参与存活判定**；否则升级脚本后旧心跳会被整体判失效。存活判定只看 sid/kind/alias/home/script、pid 存活和进程创建时间。

**失败排查**：

- 左栏不出新卡：确认 watcher 在跑、`python tools/fleetd.py parse-reports` 单次输出里有 `reports=0`（或 `reports=N`）与 `state_written=yes`；没有就加 `--all --full` 重放历史，仍没有则看汇报是否满足格式（验收行，或结论+下一步）。
- `ModuleNotFoundError: No module named 'zstandard'`：`python -m pip install zstandard`。
- 想从头重放：删 `parse-offsets.json`，下一次扫描从字节 0 读；不会改 `state.json` 之外的东西。
- `sidecar-watchdog.py --once` 报 `stalled`：heartbeat 停了但同一 pid 的 watcher 进程还在（例如死循环/被挂起）。watchdog 故意不再起第二个；先看 `heartbeat.json` 与 `sidecar-watchdog.log`，确认后人工结束该 pid，下一轮 watchdog 才会补起。
- `sidecar-watchdog.py --once` / guard 报 `unverified`：没有可用身份文件，但本 home 仍有旧 watcher 的迹象（watch lock、刚更新的日志、parse.lock、旧式数字 pidfile）。不接管、不起第二个、不杀；确认后人工重启一次边车。旧式数字 pidfile 即使被无关进程复用也不再被当成 monitor（命令行文本不参与身份判定）。
- `fleet_health_monitor.py --stop` 报 `refusing to kill`：pidfile 里的 pid 身份（sid/kind/home/script/创建时间）不符，或仍是旧式纯数字 pidfile。确认进程身份后手工结束；不要强杀身份不明的 pid。
- 停用边车后新汇报不再入库；host 解析回退的代码片段、任务表备份/恢复、锁文件清理见 [`tools/ROLLBACK.md`](../../tools/ROLLBACK.md)。

## 新会话模型轮转

`agent/created`（只认 `source === 'startup'`）时，插件给**全新、普通、顶层、尚未记录 `model/selection`** 的会话调用 `agent.model.select(...)`，只给该会话追加一条模型选择事件；不调用 `session/selectModel`，所以不会改 `cordis.patch.yml` 里的全局默认模型。resume / clear / compact、subagent / side / rewind、`isSeeded` fork、`delegationDepth > 0` 与已有模型选择的会话都不会被改动；选择过程是同步的，不发送消息，也不调用 `followup` / `inject`。

候选池与游标在 `$DSH_HOME/dsh-fleet/model-balancer.json`，缺省用下面两个套餐（缺省不含 `opencode-go`，需要时自行加入 `providers`）：

```json
{
  "providers": [
    { "provider": "fi", "model": "deepseek-v4.1-flash", "reasoningEffort": "max" },
    { "provider": "opencode-go-2", "model": "deepseek-v4.1-flash", "reasoningEffort": "max" }
  ],
  "stateFile": "model-balancer-state.json"
}
```

- `providers` 按数组顺序轮转；配置在每次新会话时重读，后续加套餐只改这个文件，不用重启 DSH。`reasoningEffort` 可省略（省略即不写该字段）。
- `stateFile` 可选，相对路径相对配置文件目录，支持 `~` 展开；默认同目录 `model-balancer-state.json`。状态文件只含 `nextIndex`、累计分配数与最近一次分配（无凭据）。
- 没有状态文件（或 `nextIndex` 无效）时从候选数组**第 2 项**开始：默认池下即下一个新会话先分到 `opencode-go-2`，随后与 `fi` 交替。已有状态文件则接着游标继续。新增套餐后游标按新长度取模。
- 状态写入是 tmp + rename；写失败只告警并在内存继续轮转，下一次成功写入会追平。配置损坏时回退内置两套餐并告警，不会阻塞新会话。
- `GET /fleet/api/model-balancer`（与其它 `/fleet/api/*` 一样要求宿主鉴权）只读返回 `providers`、`nextIndex`、`nextProvider`、`assigned`、`lastAssignment`、`recent` 与最近 `warning`。
- 模板：[examples/model-balancer.example.json](../../examples/model-balancer.example.json)。

## 构建

需要本机有 `tsc`（TypeScript 5+）。构建脚本按 `$env:TSC` → 包内 `node_modules` → PATH 的顺序查找，不依赖任何本机绝对路径。

```powershell
cd packages/dsh-fleet
$env:TSC = '<本机 typescript/bin/tsc 路径>'   # 或把 tsc 放进 PATH，或安装本包依赖
node scripts/build.mjs          # 只构建到 build-staging/，不碰运行中的 client/client.js、lib/index.js
node scripts/build.mjs --sync   # 关闭 DSH 后使用：把 build-staging/ 同步到 lib/ 与 client/
node scripts/build.mjs --check  # 按文档生成期望简报 + 临时目录重建，CRLF 归一化后与已提交产物比对（不改写文件）
```

**为什么默认不直接写产物**：DSH 每 500ms 轮询插件 bundle 的 mtime/size，一变就热重载；Fleet 的 `main` 面板注册会瞬间消失，布局回落到原生会话页（看起来像「Fleet 自动退出」）。因此默认构建只写 `build-staging/`（已 gitignore），运行中的 DSH 不会被热重载；需要让改动生效时，先关闭 DSH 再跑 `--sync`，然后重启 DSH。

产物：`lib/index.js`（host，ESM）、`lib/briefing.generated.js`、`client/client.js`（`window.__ModuleLoader__` lazy-CJS，react 从宿主模块表取，不打包）。`build/` 是 tsc 中间产物，不入库；`src/briefing.generated.ts` 由 `docs/briefing-commander.md` 自动生成（编译输入，不是运行 bundle，默认构建会刷新它），也不要手改。换行符在生成与比对时统一按 LF 处理，CRLF 检出同样可复现。

## 测试

`node --test`（零额外依赖），覆盖 host 路由（fence / state / briefing 的 400、413、409、200、强制重注入、注入去重）、client 纯决策函数（键盘归属、按会话的注入状态、中栏绑定条件）与构建产物一致性。

```powershell
cd packages/dsh-fleet
$env:TSC = '<本机 typescript/bin/tsc 路径>'
npm test
```

`npm test` **不会**先重新构建：`tests/build.test.mjs` 直接校验「已提交产物 == 新鲜构建」。因此改完源码或 `docs/briefing-commander.md` 后，关闭 DSH 先 `node scripts/build.mjs --sync` 更新已提交产物，再跑测试；`--check` 未通过就说明产物已过期。

## 安装到某个 DSH profile（本地写操作，需本人确认）

```powershell
# 备份
Copy-Item "$env:USERPROFILE\.dsh\profiles\desktop\package.json" "$env:USERPROFILE\.dsh\profiles\desktop\package.json.bak-fleet"
# 安装（在仓库根目录执行；路径按本机实际位置替换）
dsh plugin --profile desktop add "file:<repo>/packages/dsh-fleet"
# 重启 DSH Desktop / dsh web，刷新页面；侧边栏出现「⚑ Fleet」
```

隔离环境自测（不动真实配置）：

```powershell
$env:DSH_HOME = '<repo>\.test-home-formal'
dsh web --port 61998 --no-open
dsh plugin --profile web add "file:<repo>/packages/dsh-fleet"
# 重启后打开打印出的带 token URL，点侧边栏 ⚑Fleet
```

## 回滚

```powershell
dsh plugin --profile desktop remove dsh-fleet
# 或还原备份
Copy-Item "$env:USERPROFILE\.dsh\profiles\desktop\package.json.bak-fleet" "$env:USERPROFILE\.dsh\profiles\desktop\package.json" -Force
```

宿主升级后需重新构建并核对兼容性（宿主不发布 d.ts，客户端 API 都是运行时结构镜像）。

## 设计文档（仓库内相对路径）

- 需求：[docs/requirements.md](../../docs/requirements.md)
- 编排协议 / 汇报规范：[docs/orchestrator-protocol.md](../../docs/orchestrator-protocol.md)
- 总监工简报（注入主对话，构建时生成）：[docs/briefing-commander.md](../../docs/briefing-commander.md)
- API 调研与实验：[docs/plugin-api-spike.md](../../docs/plugin-api-spike.md)、[docs/experiment-report.md](../../docs/experiment-report.md)

## 已知限制

- 右栏 worker 原生视图用 `sessions.retain(id)` + 面板 `SessionProvider` + `conversation.content` Factory（结构 B″，零补丁）。中栏同样用这套构造**绑定已设主对话**，所以中栏显示的就是简报注入的那个会话；未设主对话时中栏显示提示而不是宿主当前会话。隔离环境已验证：三栏渲染、交叉绑定（选中的 worker ≠ 当前主会话时右栏显示 worker 自己的内容）、双 composer 输入不串；**真实模型发送/流式/审批仍未验证**（隔离环境无凭据）。
- 汇报靠主对话按固定 markdown 模板输出，插件不渲染自定义卡片；任务状态由边车解析后写入 `state.json`（见「任务表边车」），解析失败只留普通展示，不阻塞聊天。
- 简报注入、注入去重/强制重注入、任务表持久化（`/fleet/api/state`）均已接 UI：左栏「任务」看状态/轮次/验收计数，「会话」页点「主」设主对话、点「启动指挥台」注入。
- 任务表的刷新是 5 秒轮询；会话/任务很多时轮询开销随之增加（本地单用户可接受）。
- 审批代答未实现（不自动批准是硬约束）。
- 主题：优先跟随系统深/浅色；尚未接宿主主题变量。
