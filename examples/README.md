# 示例配置

本目录只放**脱敏模板**：所有值都是合成占位符，可以复制后按本机情况修改。真实运行态（本地路径、真实会话 id、真实 MR）由使用者在本机生成，不进 git。

| 文件 | 用途 | 落到哪里 |
|---|---|---|
| `config.json` | CLI 配置：状态目录、DSH runner、只读 Tracker、评审脚本 | `~/.config/fleetcord/config.json` |
| `profile.package.json` | DSH profile 片段：用 `file:` 依赖挂载 bundle | profile 的 `package.json` |
| `targets.example.json` | 常驻 watch 的工作区登记表模板 | `~/.dsh/fleetcord/state/fleet_watch/targets.json` |
| `model-balancer.example.json` | DSH 插件的新会话模型轮转配置模板 | `~/.dsh/dsh-fleet/model-balancer.json` |

`targets.example.json` 的结构由测试守着；改模板时请同时改 `tools/fleet_targets.py` 的校验规则。

## targets.example.json

常驻 watch 每轮读取这个登记表，决定「盯哪些工作区 / 哪些 MR / 推送谁」。它是**运行时配置**，只存在本机，不进仓库：

```bash
# 1) 先校验模板结构（不会写任何文件）
python tools/fleet_targets.py validate examples/targets.example.json

# 2) 生成到本机 state（已存在则拒绝覆盖，除非 --force）
python tools/fleet_targets.py init

# 3) 替换占位符后做严格校验（占位符、未知字段都会报错）
python tools/fleet_targets.py validate ~/.dsh/fleetcord/state/fleet_watch/targets.json --strict
```

`init` 默认写到 `fleetd watch` 实际读取的路径：`FLEET_WORKSPACES_FILE` 优先；否则 `$FLEET_WORKSPACE/state/fleet_watch/targets.json`。`FLEET_WORKSPACE` 未设置时取 `config.json` 的 `core.workspace` → `$FLEET_HOME`（或 `core.home`）→ `$DSH_HOME/fleetcord`（`DSH_HOME` 默认 `~/.dsh`）依次回落。需要写到别处用 `--dest PATH`。

### 字段

顶层：

| 字段 | 必填 | 类型 | 说明 |
|---|---|---|---|
| `workspaces` | 是 | 数组 | 工作区列表；为空时 watch 不采集任何工作区 |
| `stale_minutes` | 否 | 数字 > 0 | worker 静默阈值（分钟），默认 20 |
| `beat_notify` | 否 | `off` / `dead-only` / `all` | 心跳通知策略，默认 `dead-only`：只推 dead，`beat-stale` 只写日志；`all` 恢复旧行为，`off` 全关。`fleetd beat --config <mode>` 会写这个键（别名如 `none`/`on` 也接受） |

`workspaces[]`：

| 字段 | 必填 | 类型 | 说明 |
|---|---|---|---|
| `name` | 是 | 字符串 | 输出里显示的工作区名（建议带上 MR 号，便于人眼定位） |
| `path` | 是 | 字符串 | 该工作区在本机的**绝对路径**；Tracker / 部署事实都从这里取 |
| `session` | 是 | 字符串 | 绑定的常驻会话：fleetd 别名或 session id |
| `worker` | 否 | 字符串 | 负责该工作区的 fleetd 别名，用于静默判断 |
| `mrs` | 否 | 数组 | `[{"project": "group/repo", "iid": "12"}]`；采集 MR/pipeline 事实 |
| `review_gate` | 否 | 布尔 | 默认 `true`；`false` 关闭本地 review 缺失检查（该提交未经 review 不再记为待办） |
| `notify` | 否 | 字符串 | 预留：按工作区推送的别名或 session id；当前公开版用 `fleetd watch --notify <alias>` 指定全局推送目标 |
| `heartbeat_minutes` | 否 | 数字 | 预留：无变化时的摘要间隔（分钟）；当前公开版 `fleetd watch` 不读取，`0` 表示关闭 |
| `deploy_branch` | 否 | 字符串 | 部署分支；用于「部署完成待验收」检测 |

`notify` / `heartbeat_minutes` 是为按工作区推送/心跳预留的字段：校验器接受它们，方便模板与后续版本共用，但在支持这两个字段的 watch 版本之前不会改变运行行为。当前公开版请用 `fleetd watch --notify` 指定推送目标。

`project` 用 GitLab 的 `namespace/project` 路径（≥ 2 段，不含域名）；`iid` 是该项目内的 MR 序号，字符串或整数均可。

### 注意

- `path` 必须是本机绝对路径，`~` 不会被 watch 展开；克隆/工作树移动后要回来改这里。
- `session` / `worker` / `notify` 写 fleetd 别名时，别名要先在 `targets.json`（alias 表）里存在；也可以直接写 session id。
- 这个文件由 watch 每轮重读，改完不需要重启；用 `python tools/fleetd.py watch --once --json` 确认 `workspaces` 与事件符合预期。**改了 fleetd 代码**才需要重启常驻进程。生效步骤见 [docs/change-flow.md](../docs/change-flow.md)。

## model-balancer.example.json

DSH 插件用它决定新会话的模型候选池与轮转状态文件，默认路径是 `$DSH_HOME/dsh-fleet/model-balancer.json`（`DSH_HOME` 默认 `~/.dsh`）。每来一个全新普通顶层会话都会重读配置；改 `providers` 不需要重启 DSH。默认轮转从候选数组第 2 项开始，状态默认写到同目录 `model-balancer-state.json`。字段与行为见 [packages/fleetcord/README.md](../packages/fleetcord/README.md#新会话模型轮转)。

## 脱敏约定

提交示例前自查，以下内容应为 0：

- 内网域名 / 内网 IP、内部 GitLab 地址
- 本机业务仓的真实路径（示例只用 `<...>` 占位符或合成值）
- 真实 session UUID（示例统一用 `session-00000000-0000-0000-0000-000000000000` 这类全零占位）
- 真实项目号 / 需求单号 / MR 序号（除非明显是 `acme/web`、`12` 这种合成值）
- 内部系统名、真实用户名、任何密钥形状（`glpat-` / `ghp_` / `sk-` / `AKIA` 等）
