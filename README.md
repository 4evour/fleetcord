# fleetcord

**一个 CLI，把「派发 → 汇报 → 验收」写成文件契约；任何 agent runtime 都能接。**

Fleet 面向的是一类具体工作：你同时让多个长期运行的编码 agent 干活，自己只跟一个「主对话」说话。主对话负责拆任务、派发、验收、返工；你只在三种情况下被打扰——要拍板、要权限、彻底失败。

fleetcord 把这件事拆成三层：

```
┌──────────────────────────────────────────────────────────────┐
│ CLI        fleetd 子命令，全部支持 --json                     │
│            report / brief / overview / next / send / spawn … │
├──────────────────────────────────────────────────────────────┤
│ 适配器     Runner（执行体）/ Tracker（外部对象）/ Notifier     │
│            v0.1：DSH Runner + 只读 GitLab Tracker             │
├──────────────────────────────────────────────────────────────┤
│ 内核       任务卡状态机 · 汇报解析 · 事件 diff · 生命周期规则  │
│            纯文件、原子写、跨进程锁，不认识任何宿主            │
└──────────────────────────────────────────────────────────────┘
```

DSH（DeepSeek Harness）是**第一个 Runner**，不是内核本身。`fleetd` 只读写本地文件；除只读 Tracker 外不联网。

## 解决什么问题

1. **多工作区来回切会话**：`fleetd overview` 把每个工作区压成一行（正在做什么 / 是否需要你 / 下一步），`fleetd brief` 让新会话 30 秒接上。
2. **汇报靠脑子记**：`fleetd report` 把固定格式的汇报写成任务卡；状态、验收计数、证据、下一动作都落盘，换会话不丢。
3. **验收没有证据**：卡片带 `owner`、`next_action`、`evidence`，`--strict` 可以拒绝缺字段的写入；`fleetd gc` 只归档超过窗口的 passed 卡，卡住检测交给 `fleetd sweep` / `fleetd patrol`。

## 三步安装

### 1) 安装 DSH bundle（可选，但推荐）

把 `packages/fleetcord` 加到 DSH profile 的 `package.json`，并在 `dsh.bundles` 里登记 `fleetcord`。完整片段、重启步骤与常见错误见 [INSTALL.md](INSTALL.md)。

### 2) 安装 CLI

需要 Python 3.10+。DSH 会话日志相关命令还需要 `zstandard`：

```bash
git clone https://github.com/4evour/fleetcord.git
cd fleetcord
python -m pip install zstandard        # 只有读 DSH 会话日志时需要
python tools/fleetd.py --help
```

把 `fleetcord/tools` 加进 `PATH`，或者用 shell alias 指向 `python <repo>/tools/fleetd.py`。状态默认写到 `~/.dsh/fleetcord`（可用 `FLEET_HOME` 或 `~/.config/fleetcord/config.json` 改）。

### 3) 写第一张卡

```bash
python tools/fleetd.py report --task T01 --status verifying \
  --acceptance 2/3 --note "示例：2 项通过，1 项待修" \
  --owner lead --next-action "把失败点发回 worker" \
  --reporter session-<uuid>
python tools/fleetd.py brief
```

`report` 需要 `--owner` 与 `--next-action`（缺省只警告；加 `--strict` 会拒绝写入）。

## 常用命令

| 命令 | 作用 |
|---|---|
| `fleetd report --task T01 --status passed --acceptance 3/3` | 写/更新一张任务卡 |
| `fleetd overview` | 每个工作区一行 + 跨工作区待办（≤800 字） |
| `fleetd brief` | 接班简报（≤1200 字） |
| `fleetd next` | 只列 3 条「现在该问用户 / 该派」 |
| `fleetd send <alias> <text>` | 给已有 worker 续派：优先 steer 进当前回合，失败回退 relay 队列；`--queue` 强制走队列 |
| `fleetd beat --task T01 --note "..."` | 主动心跳：写 `lastBeatAt` + 一句话进度 |
| `fleetd spawn <alias> --cwd DIR --prompt TEXT` | 新建 worker（DSH Runner） |
| `fleetd interject <alias> "..."` | 运行中插话：优先原生 steer，失败降级并明确告知 |
| `fleetd gc` | 只归档超过窗口的 passed 卡（默认 dry-run）；卡住检测用 `sweep`/`patrol` |
| `fleetd archive --task T01 [--restore]` | 可逆归档 |

所有命令都支持 `--json`；退出码：`0` 正常、`1` 用法/校验失败、`2` 有漂移、`3` 环境/依赖问题。

## 仓库结构

```
README.md  INSTALL.md  ARCHITECTURE.md  LICENSE  CONTRIBUTING.md
packages/fleetcord/     DSH bundle（host + client + cordis patch）
tools/
  fleetd.py             CLI（任务卡 / 视图 / DSH 文件桥）
  fleet_events.py       事件层：只把「值变化」变成事件
  fleet_lifecycle.py    归档 / gc / 静默规则
  fleet_adapters/       Tracker 适配器（v0.1：只读 GitLab）
  tests/                pytest（全部合成 fixture）
examples/               最小配置、profile 片段、targets 模板
docs/                   编排协议、操作手册、总监工简报、变更流程、开发手册
```

## 配置

所有可配置项都在 `~/.config/fleetcord/config.json`（或 `$FLEET_CONFIG` 指向的文件），示例见 [examples/config.json](examples/config.json)。环境变量优先于配置文件：

| 变量 | 作用 |
|---|---|
| `FLEET_HOME` | 状态目录（默认 `$DSH_HOME/fleetcord`） |
| `FLEET_WORKSPACE` | `overview` / `brief` 的工作区根（默认仓库根，与 `sidecar-watchdog` 启动的 `watch` 一致） |
| `DSH_HOME` | DSH home（默认 `~/.dsh`） |
| `FLEET_SESSIONS` | DSH 会话日志目录（默认 `$DSH_HOME/sessions`） |
| `GITLAB_TOKEN` | GitLab Tracker 的 token（变量名可配） |

**凭据只从环境变量或显式 token 文件读取**；不会从业务仓库的 `remote.origin.url` 里抓 token。

常驻 `watch` 的工作区登记表（`targets.json`）属于**运行时配置**，只存在本机 state，不进仓库。仓库只提供脱敏模板 [examples/targets.example.json](examples/targets.example.json)：

```bash
python tools/fleet_targets.py validate examples/targets.example.json
python tools/fleet_targets.py init      # 写到 fleetd watch 读取的 state 路径
```

合并后「代码改了但没生效」多半是漏了重启 watch / 重装 bundle / 本地重新 init；逐项清单见 [docs/change-flow.md](docs/change-flow.md)。

### 新会话模型轮转（DSH 插件）

插件在 `agent/created` 时给全新普通顶层会话选区级模型（`agent.model.select`），不修改全局默认模型：默认候选池为 `[fi, opencode-go-2]`，从第 2 项开始轮转，配置在 `$DSH_HOME/dsh-fleet/model-balancer.json`，改完下一个新会话生效。模板见 [examples/model-balancer.example.json](examples/model-balancer.example.json)，细节与只读状态端点 `/fleet/api/model-balancer` 见 [packages/fleetcord/README.md](packages/fleetcord/README.md#新会话模型轮转)。

## 范围与状态

v0.1 有意保持窄：

- ✅ DSH Runner（spawn / send / 会话日志尾读）
- ✅ 只读 GitLab Tracker（MR / pipeline / head 关系）
- ✅ `null`-free 的纯文件内核：没有 DSH 也能 `report` / `overview` / `brief` / `gc`
- ⏳ GitHub Tracker、其它 runtime（Claude Code / Codex）、subprocess Runner：roadmap
- ❌ 不重造 agent loop，不自动批准权限；全局默认模型仍由 DSH 配置管理，插件只给新会话写会话级选择

## 隐私

- 无遥测；除 Tracker 的只读 REST 调用外不联网。
- `state/`、`logs/`、`*.jsonl`、`.env` 一律不进 git（见 `.gitignore`）。
- 示例数据全部为合成占位（`session-00000000-…`、`gitlab.example.com`、`/srv/repo-a`）。

## License

MIT。见 [LICENSE](LICENSE)。贡献前请读 [CONTRIBUTING.md](CONTRIBUTING.md)。


## Fleet 工具链（fleetd + DSH 面板插件）

这一节说明 `tools/` 与 `packages/fleetcord/` 的关系：`fleetd` 是唯一的命令行入口，
`packages/fleetcord/` 就是 Fleet 的 DSH 面板插件（host + client bundle），两者共用同一个状态目录。

### 包含什么

| 文件 | 作用 |
|---|---|
| `tools/fleetd.py` | CLI：任务卡、视图、DSH 文件桥、review 门禁、watch |
| `tools/fleet_identity.py` | 文件版身份层：pid/lock/命令行判定，不嗅探全局进程表 |
| `tools/fleet_lifecycle.py` | 归档 / gc / 静默 / 工作区分桶规则 |
| `tools/fleet_health_monitor.py` | 心跳与健康快照（beat 汇总） |
| `tools/fleet_state_lint.py` / `tools/fleet_state_repair.py` | `state.json` 体检与可逆修复 |
| `tools/fleet_targets_sync.py` | 工作区登记表同步 |
| `tools/fleet_task_archive.py` | 任务卡归档 / 恢复（dry-run 默认） |
| `tools/fleet_watch.py` / `tools/mr_watch.py` | 旧参数兼容薄包装，转调 `fleetd watch` |
| `tools/sidecar-watchdog.py` / `tools/fleet_sidecar_guard.py` / `tools/fleet_log_rotate.py` | 常驻 sidecar 守护、巡检、日志轮转 |
| `tools/fleet-bootstrap.ps1` | Windows 开机自启注册（`-DryRun` 可空跑） |
| `tools/requirements_backfill.py` | 要求台账回填（幂等、可重放） |
| `tools/fleet_events.py` | 事件层：只把「值变化」变成事件 |
| `tools/winspawn.py` | 隐藏窗口启动器（sidecar 用） |
| `tools/tests/` | 上述工具的单测（pytest） |

`packages/fleetcord/` 不是另一个项目：它就是 Fleet 的 DSH 面板插件包
（`dsh.bundle.patch` 指向 `cordis.patch.yml`），装法见 [INSTALL.md](INSTALL.md)。

### 安装

需求：Python 3.10+（只有读 DSH 会话日志需要 `zstandard`）；Node 20+ 只用于插件包。

```bash
git clone https://github.com/4evour/fleetcord.git
cd fleetcord
python -m pip install pytest pytest-subtests zstandard   # 跑测试 / 读会话日志
python tools/fleetd.py --help
```

### 环境变量

| 变量 | 默认 | 作用 |
|---|---|---|
| `FLEET_CONFIG` | `~/.config/fleetcord/config.json` | 配置文件位置 |
| `DSH_HOME` | `~/.dsh` | DSH 根目录；状态默认写到 `$DSH_HOME/fleetcord` |
| `FLEET_HOME` | `$DSH_HOME/fleetcord` | 只覆盖状态目录 |
| `FLEET_WORKSPACE` | 仓库根 | `overview` / `brief` 的工作区根（`targets.json` 也在其下 `state/fleet_watch/`） |
| `FLEET_SESSIONS` | `$DSH_HOME/sessions` | DSH 会话日志目录 |
| `FLEET_TARGETS` | `$FLEET_HOME/targets.json` | 别名表 |
| `FLEET_REVIEW_DIR` | `~/local-review` | 本地 review 门禁目录（`review.py` / `config.json`） |
| `GITLAB_TOKEN` | 空 | Tracker token（变量名可在 `tracker.token_env` 改） |
| `FLEET_GITLAB_TOKEN_FILE` | 空 | 从文件读 token（默认禁用） |

没有任何默认值指向某台机器：域名、仓库路径、token 全部来自配置文件或环境变量，
配置示例见 [examples/config.json](examples/config.json)。

### 跑测试

```bash
python -m pytest tools/tests -q
```

当前基线：411 passed（含 44 subtests），退出码 0。CI 见 `.github/workflows/ci.yml`
的 `pytest` job；只跑 Python 工具链不需要安装 Node 依赖。

### 脱敏说明

导入公开仓库前做过一轮脱敏，规则固定：

- 内网 GitLab 主机名 → `tracker.url`（默认 `https://gitlab.example.com` 占位）；
- 本地绝对路径（盘符 + 用户名）→ `Path(__file__)` 推导、`FLEET_HOME` / `FLEET_REVIEW_DIR`；
- 内部项目标识与任务编号 → `group/project` 一类通用示例；
- 密钥形态（模型 key、个人访问令牌、CI token 等）一律不落库，只保留环境变量名。
