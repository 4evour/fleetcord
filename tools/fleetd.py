#!/usr/bin/env python
# 并发约定：同一时间只允许一个 worker 编辑本文件；改动前后必须跑 py_compile + pytest。
# Concurrency convention: ONE worker at a time may edit this file. Before and after
# every edit run `python -m py_compile tools/fleetd.py` and `python -m pytest tools/tests -q`.
# Reason: T180/T181/T184 edited it concurrently on 2026-12-01 and broke `report`
# (`NameError: apply_report_contract`); the same window left `ls` and `watch`
# unimplemented while their thin wrappers already pointed at them.
"""fleetd — Fleet sidecar CLI.

Why this exists: the DSH host drains `~/.dsh/fleetcord/relay-queue.jsonl` every
1.5 s and injects each line into the target live session. That file bridge lets
the commander (or any local script) wake conversations without the browser
cookie. `send` only queues the line: delivery needs the DSH host (plugin loaded)
and a live target session. When the target is offline, the host keeps the line
and retries it (about 30 minutes, at-least-once); `log` shows every attempt and
lines that expire are moved to `relay-dead.jsonl`. This tool only writes/reads
those files, so updating it does NOT require restarting DSH.

Commands
  status                 one line per tracked conversation: last activity + last assistant snippet
  send <target> <text> [--queue]
                         deliver a message: native DSH steer into the running turn,
                         relay queue as fallback; `--queue` forces the next-turn relay
                         (target = T02 / alias / session id)
  log [-n N]             tail relay-log.jsonl
  targets                print the alias table
  register <alias> <session-id>
                         register an existing DSH session under an alias (then `send` works)
  spawn <alias> --cwd DIR --title TITLE --prompt TEXT [--task T07]
        [--no-cwd-guard]
                         create a new DSH session, register it under <alias>, deliver the
                         first prompt and bind the created Session to its task card. The
                         alias is an internal id only (ascii, [a-z0-9][a-z0-9_-]{0,31});
                         `--title` is REQUIRED and must be human-readable Chinese (P1-2:
                         spawn and register share this one policy; omitting the title is a
                         usage error with a suggested title, never a silent alias copy).
                         T368: `--cwd` must equal the first path on the task book's
                         【工作区】 line (`--cwd-guard` is on by default; `--no-cwd-guard`
                         disables the path match only, the directory-exists check always
                         stays on)
  backfill-worker [--apply] [--json]
                         fill `workerSessionId` on cards that still have none, matching
                         the card title against targets.json aliases (exact, then
                         normalized for case/space/punctuation); dry-run by default,
                         `--apply` writes. Never overwrites an existing binding
  report --task T07 --status verifying [--acceptance 3/5] [--note TEXT]
         [--evidence PATH ...] [--title TEXT] [--worker ALIAS] [--round N]
         [--reporter SESSION] [--force] [--strict-evidence] [--json] [--dry-run]
         [--owner ALIAS] [--next-action TEXT] [--object KIND=VALUE] [--strict]
                         upsert ONE task card from explicit fields (replaces the markdown
                         report block for new work; only named fields are touched).
                         Card contract: owner + one-line next_action warn when missing,
                         `--strict` refuses the write instead of warning
  confirm --task T07 [--note TEXT] [--json]
                         stamp the user's explicit OK (`userConfirmedAt`) on one card;
                         `archive` refuses cards without it (T228)
  archive --task T07 [--restore] [--user-confirmed] [--force --reason TEXT] [--json]
                         mark one card as archived (or clear the mark) without
                         deleting it. Gate: the card must carry `userConfirmedAt`
                         (`fleetd confirm` or `--user-confirmed`); a forced
                         exception needs `--force --reason` and is audited in
                         `archive-overrides.jsonl`. The host also auto-archives
                         terminal cards older than FLEET_ARCHIVE_HOURS (default 24)
  gc [--dry-run | --apply] [--archive-hours H] [--task T07] [--json]
                         lifecycle cleanup (dry-run is the default): archive passed
                         cards older than H. Exit 0=clean 2=drift 3=state error
  sweep [--json] [--apply] [--task T07] [--session SESSION]
        [--minutes M] [--strikes N] [--no-nudge]
                         list cards whose bound worker's log ends with `turn/end`
                         but is not accepted yet; --apply only marks them
                         `verifying` + note "worker 已结束，待验收" (never
                         passed/failed). Offline: reads session logs directly.
                         Silent-worker net: past M minutes (default 3) and after N
                         consecutive sightings (default 2) it queues the forced
                         `fleetd report` reminder to the worker and tells the lead
  digest [--since ISO] [--json] [--minutes N]
                         list completed/failed/blocked/new-output changes since
                         the last digest (or the explicit timestamp)
  overview [--json] [--write]
                         工作区总览（≤800 字）：每个工作区一行（正在做什么 / 是否需要你 /
                         下一步）+ 跨工作区待办 ≤5 条；--write 覆盖 state\\overview.md
  next [--limit N] [--json]
                         极简：只列 3 条「现在就该问用户 / 就该派」，不排队、不做依赖图
  brief [--json]        接班简报（≤2000 字）：当前在忙 / 各工作区 / 待决策 / 硬规矩 / 待你确认；
                         可直接作为新总监工会话的首条消息
  req add --quote "原话" --requirement "可验收的一句话" [--card T07] [--status S] [--evidence PATH]
  req list [--pending] [--status S] [--json]
  req confirm --id R01 [--json]
  req landed --id R01 --evidence PATH [--evidence PATH ...] [--json]
  req status --id R01 --status pending|landed|blocked [--json]
  req audit [--json]     用户要求台账（state\\requirements.json）：未落地 / 已落地但未经用户确认 /
                         已落地无 evidence；brief ⑦ 与 overview 末行读同一份审计，watch 只在变化时推
  patrol [--minutes N] [--json] [--task T07] [--dry-run]
                         detect blocked/stalled workers and remind the commander
                         about completed/blocked cards nobody reported;
                         --dry-run only prints (no ledger, no relay write)
  beat --once [--stale-seconds N] [--dead-seconds N] [--no-notify] [--dry-run] [--json]
  beat --task T07 --note "一句话进度" [--json]
                         worker heartbeat. `--once`: read every bound worker's session
                         log (last event time/kind + open tool call) into
                         state/fleet_watch/beats.jsonl; idle > 5 min -> beat-stale,
                         > 15 min -> beat-dead. Only beat-dead notifies lead by default
                         (beat-stale is log-only; FLEET_BEAT_NOTIFY=all restores both).
                         `--task/--note`: active one-line progress, writes card
                         lastBeatAt + beats.jsonl. `--config off|dead-only|all` saves
                         the policy in the workspace registry.
  interject <alias|session> "一句话指令" [--wait-seconds N] [--json]
                         deliver one instruction into the CURRENT turn through DSH
                         `session/prompt` mode=steer (same turn, next step). Falls
                         back to cancel+resend, then the relay queue, and says so
                         (degraded/exit 3). A session blocked on ask_user_question is
                         refused immediately with "建议换人" (exit 2), never queued.
  preflight --repo PATH [--base REF] [--json] [--timeout-min N]
                         push 前硬前置检查：非 Go 仓库直接 skipped（exit 0）；Go 仓库依次跑
                         go build ./...、go vet ./...、golangci-lint --new-from-rev=<base>，
                         全过 0 / 有违规 2 / 命令缺失、超时或基线取不到 3
  push --repo PATH [--remote NAME] [--branch NAME] [--force-with-lease]
         [--no-review-gate] [--no-preflight] [--dry-run] [--json]
                         先跑 preflight（Go 仓库），再查同 head 的 review approve 产物，都过才
                         git push；--no-preflight 是唯一豁免（stderr 警告 + 写推送日志），
                         --no-review-gate 只跳过 review 产物，两者互不替代
  parse-reports          scan today's session logs and upsert `**汇报 · T01 …**` blocks into state.json
  parse-reports --watch  same, every --interval seconds (default 3), so parser edits need no DSH restart

Why `parse-reports` lives here: the DSH host used to subscribe to `session/event` and
parse report blocks in-process, so every rule tweak needed a DSH restart. The host now
keeps only the stable routes (`/fleet/api/state`, health, relay, briefing) and the file
bridge; this sidecar owns the report parser. It never overwrites a card written by
`report` (`source="fleetd-report"`): the watch log prints `skipped_report_source=<n>`
so the migration is observable.

Files owned by this command (all under `<dsh home>/fleetcord`):
  state.json          task table; written atomically (tmp + rename) under `state.lock`
                      by both `report` and `parse-reports`
  parse-offsets.json  per-session byte offset + pending line + size/mtime (incremental scan)
  report-authority.json  sidecar-owned "this card was written by `report`" ledger; the DSH
                      host never reads or rewrites it, so the parser's skip rule survives a
                      host state round-trip that drops unknown task fields
  state.lock          advisory cross-process lock for state writes (OS lock, auto-released)
  parse.lock          advisory lock so two scans cannot process the same bytes twice
  heartbeat.json      watcher-owned liveness proof (pid/creation time/loop time); the audit
                      tools and sidecar-watchdog read it instead of the stdout log mtime
  spawn-queue.jsonl   `spawn` writes one request line here; the host plugin drains it
  spawn-result.jsonl  the host plugin appends one result line per request (`spawn` reads it)
  spawn-dead.jsonl    host-side dead-letter for unparsable spawn lines (diagnostics only)
  relay-queue.jsonl   report/turn-end wake-ups for the commander; the host plugin
                      drains it and wakes that session on its next turn
  report-notify.jsonl append-only dedupe ledger for those wake-ups: one line per
                      taskId:round (pending|sent|dead), last line for a key wins
  relay-wake.jsonl    host-owned turn-end ledger; read here so the host and this
                      sidecar claim the same taskId:round key exactly once
  relay-dead.jsonl    wake-ups that exhausted MAX_NOTIFY_ATTEMPTS (shared with the host)
  state/fleet_watch/beats.jsonl       latest per-worker heartbeat snapshot (one line
                      per bound worker, rewritten by `beat --once`, updated by `beat --task`)
  state/fleet_watch/beat-events.jsonl append-only beat-stale/beat-dead audit trail
  state/fleet_watch/interject.jsonl   append-only interject outcome (mid-turn? degraded?
                      splice target, new turn, response snippet)
  state/fleet_watch/heartbeat-ledger.json  per-workspace watch heartbeat dedupe
                      (lastPushedAt/lastState; survives restarts)

Environment overrides (tests / side-by-side verification):
  FLEET_CONFIG   path to config.json (default ~/.config/fleetcord/config.json)
  DSH_HOME       base dir (default ~/.dsh); state lives in <DSH_HOME>/fleetcord
  FLEET_HOME     override just the fleetcord dir
  FLEET_SESSIONS override the session-log directory (default <DSH_HOME>/sessions)
  FLEET_LOCK_TIMEOUT  seconds `report` waits for state.lock (default 10)
  FLEET_REVIEW_DIR    local review gate directory (default ~/local-review)
"""
import argparse
import base64
import contextlib
import datetime
import glob
import hashlib
import hmac
import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import time
import traceback
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid

import zstandard as zstd

try:
    import fleet_identity
except ImportError:  # a single-file copy still supports register/send/spawn/report
    fleet_identity = None


def lifecycle():
    """Lazy import of the lifecycle rules (`fleet_lifecycle`), passing `fd=self`.

    Deferred on purpose: `fleet_lifecycle` never imports `fleetd` at module load,
    so `python tools\\fleetd.py` stays a single script (no double-loaded module)
    while `fleetd gc`, the watch loop and the tests share one rule set.
    """
    import fleet_lifecycle
    return fleet_lifecycle

FLEET_CONFIG_ENV = "FLEET_CONFIG"
DEFAULT_CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".config", "fleetcord", "config.json")


def _load_fleet_config():
    """Read `~/.config/fleetcord/config.json` (or $FLEET_CONFIG); never raise."""
    path = os.environ.get(FLEET_CONFIG_ENV) or DEFAULT_CONFIG_PATH
    try:
        with open(os.path.expanduser(path), encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


CONFIG = _load_fleet_config()


def config_get(section, key, default=None):
    """`config_get("tracker", "url")` with empty strings treated as unset."""
    value = CONFIG.get(section)
    if isinstance(value, dict):
        candidate = value.get(key)
        if candidate is not None and candidate != "":
            return candidate
    return default


def _config_path(section, key, default=""):
    value = config_get(section, key, default)
    return os.path.expanduser(str(value)) if value else ""


DSH_HOME = os.environ.get("DSH_HOME") or os.path.join(os.path.expanduser("~"), ".dsh")
HOME = os.environ.get("FLEET_HOME") or os.path.join(DSH_HOME, "dsh-fleet")
SESSIONS = os.environ.get("FLEET_SESSIONS") or os.path.join(DSH_HOME, "sessions")
QUEUE = os.path.join(HOME, "relay-queue.jsonl")
RELAY_LOG = os.path.join(HOME, "relay-log.jsonl")
# New-Session bridge (B′): fleetd writes spawn requests, the host plugin drains
# them and appends results. Independent files from the relay queue on purpose.
SPAWN_QUEUE = os.path.join(HOME, "spawn-queue.jsonl")
SPAWN_RESULT = os.path.join(HOME, "spawn-result.jsonl")
# Alias reservations that still wait for a durable spawn receipt; every fleetd
# command reconciles them so a late spawn/expired cannot leak an alias forever.
SPAWN_PENDING = os.path.join(HOME, "spawn-pending.jsonl")
MAX_SPAWN_PROMPT = 64 * 1024
MAX_SPAWN_TITLE = 200
SPAWN_ALIAS_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
# P1-2: `spawn` 与 `register` 共用同一条命名策略——别名是内部标识，必须 ascii；
# 中文/人类可读内容一律进 title。任何入口都不许把中文塞进 alias。
ALIAS_POLICY_HELP = ("别名只作内部标识：必须匹配 [a-z0-9][a-z0-9_-]{0,31}；"
                     "中文请写进 --title（人类可读标题）")


def validate_alias(alias, source="alias"):
    """Normalize + enforce the one alias policy used by spawn and register."""
    value = (alias or "").strip().lower()
    if value == "":
        raise SystemExit("%s is empty — %s" % (source, ALIAS_POLICY_HELP))
    if not SPAWN_ALIAS_RE.match(value):
        raise SystemExit("%s %r 不合法 — %s" % (source, alias, ALIAS_POLICY_HELP))
    return value

TARGETS_FILE = (os.environ.get("FLEET_TARGETS")
                or os.path.join(os.path.dirname(os.path.abspath(__file__)), "targets.json"))

STATE_FILE = "state.json"
OFFSETS_FILE = "parse-offsets.json"
STATE_LOCK_FILE = "state.lock"
PARSE_LOCK_FILE = "parse.lock"
HEARTBEAT_FILE = "heartbeat.json"
WATCH_LOCK_FILE = "watcher.lock"
WATCH_STOP_FILE = "watcher.stop"
WATCH_ALIAS = "parse-reports"


def state_path():
    return os.path.join(HOME, STATE_FILE)


def offsets_path():
    return os.path.join(HOME, OFFSETS_FILE)


def state_lock_path():
    return os.path.join(HOME, STATE_LOCK_FILE)


def parse_lock_path():
    return os.path.join(HOME, PARSE_LOCK_FILE)


def heartbeat_path():
    return os.path.join(HOME, HEARTBEAT_FILE)


def watch_lock_path():
    return os.path.join(HOME, WATCH_LOCK_FILE)


def watch_stop_path():
    return os.path.join(HOME, WATCH_STOP_FILE)


def write_watch_heartbeat(cycle, interval, state="running", result=None, error=None,
                          started_epoch=None):
    """Write this watcher's own liveness proof.

    Identity is the file the watcher writes itself (``fleet_identity``): pid +
    process creation time + loop time, under this ``FLEET_HOME``. No tool needs
    to sniff the global process table or stdout redirection.
    """
    if fleet_identity is None:
        return  # standalone copy: no identity file (one manual restart is documented)
    extra = None
    if result is not None:
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
        summary = (
            "[%s] #%d sessions=%d read=%d events=%d reports=%d state_written=%s "
            "skipped_report_source=%d skipped_stale_round=%d"
            % (stamp, cycle, result.get("session_files", 0), result.get("files_read", 0),
               result.get("events", 0), result.get("reports", 0),
               "yes" if result.get("state_written") else "no",
               int(result.get("skipped_report_source") or 0),
               int(result.get("skipped_stale_round") or 0))
        )
        extra = {
            "summary": summary,
            "sessions": int(result.get("session_files") or 0),
            "filesRead": int(result.get("files_read") or 0),
            "events": int(result.get("events") or 0),
            "reports": int(result.get("reports") or 0),
            "stateWritten": bool(result.get("state_written")),
        }
    if error:
        extra = dict(extra or {})
        extra["error"] = str(error)[:500]
    payload = fleet_identity.build_identity(
        WATCH_ALIAS, "watcher", HOME, os.path.abspath(__file__),
        pid=os.getpid(), cycle=cycle, interval_seconds=interval,
        state=state, extra=extra, created_at_epoch=started_epoch,
    )
    try:
        fleet_identity.write_json_atomic(heartbeat_path(), payload)
    except OSError:
        pass  # liveness evidence must never break the parser


def mark_watch_stopped(cycle, interval, started_epoch):
    """Clean exit: mark the heartbeat stopped, and drop a stale stop request."""
    write_watch_heartbeat(cycle, interval, state="stopped", started_epoch=started_epoch)
    try:
        os.unlink(watch_stop_path())
    except OSError:
        pass


class FleetdError(Exception):
    """Fatal, operator-actionable failure (bad state file, lock timeout, ...)."""


def load_targets():
    try:
        with open(TARGETS_FILE, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except OSError:
        return {}


def resolve_target(name, targets):
    key = name.strip()
    if key.lower() in targets:
        return targets[key.lower()]
    for alias, session_id in targets.items():
        if alias.lower() == key.lower():
            return session_id
    if key.startswith("session-") or len(key) >= 30:
        return key
    raise SystemExit("unknown target: %s (run `fleetd targets`)" % name)


# T216: the commander session is addressed through two aliases. They used to
# drift (lead pointed at the retired session while state.commanderSessionId had
# moved), so heartbeats silently targeted an offline session until the fallback
# kicked in. Keep both aliases checked against the single source of truth.
COMMANDER_ROUTE_ALIASES = ("lead", "commander")


def commander_route_issues(state, targets):
    """Return human-readable drift between state.commanderSessionId and aliases.

    An empty list means `lead`, `commander` and `state.commanderSessionId` all
    name the same Session. `session-<uuid>` and `<uuid>` forms compare equal.
    """
    issues = []
    commander = state.get("commanderSessionId") if isinstance(state, dict) else None
    commander = commander.strip() if isinstance(commander, str) else ""
    if not commander:
        issues.append("state.commanderSessionId is empty")
        return issues
    if not isinstance(targets, dict):
        issues = ["targets.json is not a JSON object"]
        targets = {}
    for alias in COMMANDER_ROUTE_ALIASES:
        value = targets.get(alias)
        value = value.strip() if isinstance(value, str) else ""
        if not value:
            issues.append("targets.%s is missing" % alias)
        elif session_key(value) != session_key(commander):
            issues.append("targets.%s=%s != state.commanderSessionId=%s"
                          % (alias, value, commander))
    return issues


def session_key(session_id):
    """`session-<uuid>` and a bare `<uuid>` name the same Session (host/client agree)."""
    return session_id[8:] if session_id.startswith("session-") else session_id


def find_session_file(session_id):
    key = session_key(session_id)
    for path in glob.glob(os.path.join(SESSIONS, "*", "*", "session.v4.jsonl.zstd")):
        if session_key(os.path.basename(os.path.dirname(path))) == key:
            return path
    return None


def text_of(content, limit):
    if isinstance(content, str):
        return content[:limit]
    parts = []
    try:
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text") or "")
    except TypeError:
        pass
    return ("\n".join(parts))[:limit]


def tail_events(path, want_front=0, want_back=0):
    """Stream a multi-frame zstd session log; keep the last `want_back` events."""
    decompressor = zstd.ZstdDecompressor()
    tail = []
    with open(path, "rb") as handle:
        with decompressor.stream_reader(handle) as reader:
            buf = b""
            while True:
                chunk = reader.read(1 << 16)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        tail.append(json.loads(line.decode("utf-8", "replace")))
                    except ValueError:
                        continue
                    if len(tail) > 80:
                        tail = tail[-80:]
    return tail


# ---------------------------------------------------------------------------
# 会话标题：别名只是内部标识，老板看到的是「这个会话在干什么」。
#
# P1-2 起 `spawn --title` 必填，且必须是中文人类可读（别名形状/纯 ascii 直接报错）。
# 模型推荐标题仍可由「卡片标题 > 任务书首句」现算，但只出现在错误提示里，不再
# 静默替代 `--title`。展示侧（status / targets --titles）把 alias 翻译成中文：
# 卡片 workerSessionId 绑定 > 会话日志里的 `session/title`（DSH 的 GUI 标题）> 空。
# ---------------------------------------------------------------------------
SESSION_TITLE_SCAN_BYTES = 16 * 1024 * 1024
DEFAULT_TITLE_MAX_CHARS = 24
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def validate_human_title(title, source="--title"):
    """P1-2: 标题必须中文人类可读；别名形状或纯 ascii 的标题直接拒绝。

    老板在 GUI/汇报里看到的是标题，不是 alias。`spawn` 以前允许把别名抄进
    `--title`，于是 `fe-563b` 成了「任务名」；这里把那条路堵死。
    """
    value = (title or "").strip()
    if value == "":
        raise SystemExit(
            "%s 不能为空：标题必须是中文人类可读（%s）" % (source, ALIAS_POLICY_HELP))
    if CJK_RE.search(value):
        return value
    if SPAWN_ALIAS_RE.match(value.lower()):
        raise SystemExit(
            "%s「%s」是别名形状，不是给人看的标题（%s）。例：--title \"T394 · 证书前端第4轮\""
            % (source, value, ALIAS_POLICY_HELP))
    raise SystemExit(
        "%s「%s」没有中文：标题必须中文人类可读（老板在 GUI 里看的是标题，不是别名）"
        % (source, value))



def safe_state():
    """读 state.json；只读展示用途，读不到就退化成空 dict（不写任何东西）。"""
    try:
        state = _decode_state(_read_state_bytes())
    except (FleetdError, OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def card_titles_by_session():
    """workerSessionId -> 卡片标题（键是去掉 session- 前缀的会话 id）。"""
    out = {}
    for task in safe_state().get("tasks") or []:
        if not isinstance(task, dict):
            continue
        session = str(task.get("workerSessionId") or "").strip()
        title = str(task.get("title") or "").strip()
        if session and title:
            out[session_key(session)] = title
    return out


def card_title_for_task(task_id):
    """卡片标题；任务号自己当标题（新建卡的默认值）时返回空串。"""
    want = str(task_id or "").strip().upper()
    if want == "":
        return ""
    best = ""
    for task in safe_state().get("tasks") or []:
        if not isinstance(task, dict) or str(task.get("id") or "").strip().upper() != want:
            continue
        candidate = str(task.get("title") or "").strip()
        if candidate and candidate.upper() != want:
            best = candidate
    return best


def scan_session_log(path):
    """一次流式扫描拿到「最后事件类型 + 最后助手摘要 + 会话标题」。

    与 `tail_events` 的区别：`session/title` 事件通常出现在会话开头（DSH 在
    用户发第一条消息后就定标题），只读尾部会漏掉，所以这里整文件扫描，并用
    SESSION_TITLE_SCAN_BYTES 封顶避免超大日志拖慢 `status`。
    """
    last_kind, last_assistant, title = "", "", ""
    try:
        with open(path, "rb") as handle:
            reader = zstd.ZstdDecompressor().stream_reader(handle)
            buf = b""
            consumed = 0
            while consumed < SESSION_TITLE_SCAN_BYTES:
                chunk = reader.read(1 << 16)
                if not chunk:
                    break
                consumed += len(chunk)
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line.decode("utf-8", "replace"))
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    kind = event.get("type") or ""
                    if kind:
                        last_kind = kind
                    if kind == "assistant/message":
                        snippet = text_of(
                            (((event.get("data") or {}).get("message") or {}).get("content")), 160)
                        if snippet.strip():
                            last_assistant = snippet.replace("\n", " ")
                    elif kind == "session/title":
                        candidate = str(((event.get("data") or {}).get("title")) or "").strip()
                        if candidate:
                            title = candidate
    except (OSError, zstd.ZstdError):
        return last_kind, last_assistant, title
    return last_kind, last_assistant, title


def display_session_title(session_id, card_titles=None):
    """一个会话给人看的标题；卡片 > 日志 > 空串（调用方决定怎么兜底）。"""
    key = session_key(str(session_id or ""))
    hit = (card_titles or {}).get(key)
    if hit:
        return hit
    path = find_session_file(str(session_id or ""))
    if path:
        _kind, _snippet, title = scan_session_log(path)
        if title:
            return title
    return ""


def command_status(_args):
    targets = load_targets()
    titles = card_titles_by_session()
    for alias in sorted(targets):
        session_id = targets[alias]
        path = find_session_file(session_id)
        if path is None:
            print("%s  (log not found)  %s" % (alias, session_id))
            continue
        # 2026-12-03（T220）：带上日期。以前只印 HH:MM:SS，11-29 的时间会被读成
        # 「今天 15:19–16:44」（T219 报告 §1.2 的误读根因）。
        mtime = datetime.datetime.fromtimestamp(os.path.getmtime(path)).strftime("%m-%d %H:%M")
        last_kind, last_assistant, log_title = scan_session_log(path)
        title = titles.get(session_key(session_id)) or log_title
        # 标题紧跟在 last= 列之后：`_worker_status_map` 只解析前四列，加列不影响它。
        label = ("「%s」  " % title) if title else ""
        print("%s  %s  last=%s  %s%s" % (alias, mtime, last_kind, label, last_assistant))
    return 0


SEND_STEER_TIMEOUT_SECONDS = 5.0


def _send_via_steer(session_id, text, timeout=SEND_STEER_TIMEOUT_SECONDS):
    """Deliver into the target's live turn through DSH's native `mode=steer`.

    Returns `(token, detail)` when DSH accepted the steer request, and
    `(None, reason)` when the caller must fall back to the relay queue. The
    queue is the old behaviour (delivered on the next turn), so a failed steer
    never loses the message: it only costs one turn of latency.
    """
    token = uuid.uuid4().hex[:12]
    message_text = "%s\n[fleetd-send %s]" % (text, token)
    base_url = dsh_base_url(None)
    try:
        row = dsh_session_row(session_id, base_url=base_url, timeout=timeout)
    except DshApiError as exc:
        return None, "DSH API unavailable: %s" % exc
    if row is None:
        return None, "session is not live in DSH (closed, or never resumed)"
    if _session_row_active_questions(row):
        return None, "session is blocked on an interactive question"
    try:
        if _pending_question_events(session_id):
            return None, "session has an unanswered ask_user_question"
    except Exception:  # noqa: BLE001 - evidence read must never block delivery
        pass
    request = {
        "requestId": DSH_PROMPT_REQUEST_PREFIX + token,
        "sessionId": session_id,
        "mode": "steer",
        "content": [{"type": "text", "text": message_text}],
    }
    try:
        dsh_rpc("session/prompt", {"request": request}, base_url=base_url)
    except DshApiError as exc:
        return None, "steer rejected: %s" % exc
    return token, "steer"


def command_send(args):
    targets = load_targets()
    session_id = resolve_target(args.target, targets)
    message_file = getattr(args, "file", None)
    if message_file:
        with open(message_file, encoding="utf-8-sig") as handle:
            text = handle.read().strip()
    else:
        text = " ".join(args.text).strip()
    if text == "":
        raise SystemExit("text is empty")
    if not getattr(args, "queue", False):
        token, detail = _send_via_steer(session_id, text)
        if token is not None:
            print("steered -> %s (%s): %s" % (args.target, session_id[:18], text[:80]))
            print("delivered into the current turn (mode=steer); token=%s" % token)
            try:
                _append_jsonl(interject_log_path(), {
                    "schema": INTERJECT_SCHEMA,
                    "at": iso_now(),
                    "completedAt": iso_now(),
                    "target": args.target,
                    "sessionId": session_id,
                    "text": text,
                    "token": token,
                    "midTurn": True,
                    "degraded": False,
                    "path": "steer",
                    "api": {"available": True, "error": None},
                    "result": {"ok": True, "accepted": True},
                })
            except Exception:  # noqa: BLE001 - logging must not fail a delivery
                pass
            return 0
        print("steer unavailable (%s); falling back to the relay queue" % detail)
    os.makedirs(HOME, exist_ok=True)
    record = {
        "id": "fleetd-" + datetime.datetime.now().strftime("%Y%m%d%H%M%S%f"),
        "sessionId": session_id,
        "text": text,
    }
    with open(QUEUE, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    print("queued -> %s (%s): %s" % (args.target, session_id[:18], text[:80]))
    print(
        "not delivered yet: the host retries while the target has no live session; "
        "`fleetd log` shows attempts and `relay-dead.jsonl` holds lines that expired"
    )
    return 0


def command_log(args):
    if not os.path.exists(RELAY_LOG):
        print("no relay log yet")
        return 0
    with open(RELAY_LOG, "r", encoding="utf-8") as handle:
        lines = handle.readlines()
    for line in lines[-args.lines:]:
        sys.stdout.write(line)
    return 0


def command_targets(args):
    targets = load_targets()
    if getattr(args, "check", False):
        try:
            state = _decode_state(_read_state_bytes())
            issues = commander_route_issues(state, targets)
        except (FleetdError, OSError) as error:
            state = {}
            issues = ["state.json unreadable: %s" % error]
        commander = state.get("commanderSessionId") if isinstance(state, dict) else None
        payload = {
            "ok": not issues,
            "commanderSessionId": commander,
            "lead": targets.get("lead"),
            "commander": targets.get("commander"),
            "issues": issues,
            "stateFile": state_path(),
            "targetsFile": TARGETS_FILE,
        }
        if getattr(args, "json", False):
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        elif issues:
            print("route: DRIFT")
            print("  state.commanderSessionId = %s" % (commander or "-"))
            for issue in issues:
                print("  - %s" % issue)
        else:
            print("route: ok  commander=%s  lead=commander=state" % commander)
        return 0 if not issues else 2
    # 别名是内部标识，`--titles` 把每个别名翻成中文标题（卡片 > 会话 GUI 标题）。
    titles = card_titles_by_session() if getattr(args, "titles", False) else None
    for alias, session_id in sorted(load_targets().items()):
        if titles is None:
            print("%s  %s" % (alias, session_id))
            continue
        title = display_session_title(session_id, titles)
        print("%s  %s  %s" % (alias, session_id,
                              title or "（无中文标题：先建卡，或 spawn 时给中文 --title）"))
    return 0


def write_targets(targets):
    """Atomically replace targets.json with a per-writer temp file."""
    os.makedirs(os.path.dirname(TARGETS_FILE), exist_ok=True)
    tmp = "%s.tmp-%d-%s" % (TARGETS_FILE, os.getpid(), uuid.uuid4().hex[:8])
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(targets, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    os.replace(tmp, TARGETS_FILE)


def register_alias(alias, session_id, force=False):
    """Add one alias to targets.json; existing entries are never rewritten.

    With --force the alias is moved to the new session / the session is moved to
    the new alias. Without it a conflicting alias or an already registered
    session is an operator error (never a silent rename).
    """
    alias = validate_alias(alias)
    # Same lock as state writes: two parallel spawn/register calls must not
    # read the same targets.json and overwrite each other's new alias.
    with file_lock(TARGETS_FILE + ".lock"):
        previous = load_targets()
        targets = dict(previous)
        for existing_alias, existing_id in targets.items():
            if existing_alias.lower() == alias:
                if existing_id == session_id:
                    # Retrying the printed command re-uses the same reserved
                    # session id; that is the recovery path, not a conflict.
                    return previous, targets
                if not force:
                    raise SystemExit(
                        "alias %s already points to %s (use --force to move it)"
                        % (existing_alias, existing_id[:18])
                    )
            if existing_id == session_id and existing_alias.lower() != alias and not force:
                raise SystemExit(
                    "session already registered as %s (use --force to rename)"
                    % existing_alias
                )
            if existing_id == session_id and existing_alias.lower() != alias:
                del targets[existing_alias]
                break
        targets[alias] = session_id
        write_targets(targets)
    return previous, targets


def bind_alias(alias, session_id, expected=None):
    """Point an alias at a Session; `expected` rejects an operator-rebound alias."""
    with file_lock(TARGETS_FILE + ".lock"):
        targets = load_targets()
        current = targets.get(alias)
        if expected is not None and current is not None and current != expected:
            return False
        targets[alias] = session_id
        write_targets(targets)
    return True


def rollback_alias_reservation(alias, session_id, previous, expected=None):
    """Undo a failed spawn's alias reservation; later writers' entries are kept."""
    with file_lock(TARGETS_FILE + ".lock"):
        targets = load_targets()
        current = targets.get(alias)
        if expected is not None and current is not None and current != expected:
            return False
        if alias in previous:
            targets[alias] = previous[alias]
        else:
            targets.pop(alias, None)
        # --force may have moved this session id out of an older alias name.
        for old_alias, old_id in previous.items():
            if old_alias != alias and old_id == session_id and old_alias not in targets:
                targets[old_alias] = old_id
        write_targets(targets)
    return True


def read_pending():
    try:
        with open(SPAWN_PENDING, "r", encoding="utf-8") as handle:
            return [item for item in (json.loads(line) for line in handle if line.strip()) if isinstance(item, dict)]
    except (OSError, ValueError):
        return []


def write_pending(records):
    os.makedirs(os.path.dirname(SPAWN_PENDING), exist_ok=True)
    tmp = "%s.tmp-%d-%s" % (SPAWN_PENDING, os.getpid(), uuid.uuid4().hex[:8])
    with open(tmp, "w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    os.replace(tmp, SPAWN_PENDING)


def upsert_pending(entry):
    """Keep one reservation per alias; a retry replaces it but keeps the first snapshot."""
    with file_lock(SPAWN_PENDING + ".lock"):
        records = [item for item in read_pending() if item.get("alias") != entry.get("alias")]
        records.append(entry)
        write_pending(records)


def drop_pending(request_id):
    with file_lock(SPAWN_PENDING + ".lock"):
        write_pending([item for item in read_pending() if item.get("requestId") != request_id])


def drop_pending_alias(alias, session_id=None):
    """An operator rebind retires reservations for the old alias and the Session."""
    key = session_key(session_id) if session_id is not None else None
    with file_lock(SPAWN_PENDING + ".lock"):
        write_pending([
            item for item in read_pending()
            if item.get("alias") != alias
            and (key is None or session_key(item.get("sessionId") or "") != key)
        ])


def read_spawn_results():
    results = {}
    try:
        with open(SPAWN_RESULT, "r", encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict) and record.get("id"):
                    results[record["id"]] = record
    except OSError:
        return {}
    return results


# Failures that prove no Session was created; only those reclaim a reservation.
NOT_CREATED_CODES = ("spawn/expired", "spawn/create-failed", "spawn/cwd-not-found",
                     "spawn/cwd-conflict", "spawn/invalid-request")


def reconcile_spawn_pending(now=None):
    """Settle alias reservations against durable spawn receipts (and expiry).

    Settling also FINISHES the card binding of the settled reservation: `main()`
    reconciles before it dispatches ANY command, so a `--reuse-session-id` retry
    would otherwise find the record gone and could no longer tell that the card
    still names the worker from before the first attempt (review R2-1). The
    bindings are collected under the pending lock and written after it is
    released, so the pending and state locks are never nested.
    """
    settled = []
    with file_lock(SPAWN_PENDING + ".lock"):
        pending = read_pending()
        if not pending:
            return
        results = read_spawn_results()
        now = time.time() if now is None else now
        keep = []
        for entry in pending:
            session_id = entry.get("sessionId")
            result = results.get(entry.get("requestId"))
            if result is not None:
                if result.get("ok"):
                    actual = result.get("sessionId") or session_id
                    # The receipt proves the Session exists. An operator (or a
                    # competing spawn) that took the alias away only takes the
                    # NAME: the card binding does not depend on it, and the
                    # in-command alias-conflict exit already binds the card in
                    # the same situation. Settling here keeps recovery uniform
                    # (review R4 open question).
                    bind_alias(entry["alias"], actual, expected=session_id)
                    settled.append((entry, actual))
                elif result.get("code") in NOT_CREATED_CODES:
                    rollback_alias_reservation(entry["alias"], session_id, entry.get("previous") or {}, expected=session_id)
                else:
                    actual = result.get("sessionId")
                    if actual and actual != session_id and bind_alias(entry["alias"], actual, expected=session_id):
                        settled.append((entry, actual))
                        continue
                    keep.append(entry)
                continue
            # A session log proves delivery even without a receipt; a bare past
            # deadline proves the host will reject the request from now on.
            if find_session_file(session_id or "") is not None:
                # Same rule as the receipt branch: the log proves the Session
                # exists, so an alias taken by someone else must not cost the
                # card its binding.
                bind_alias(entry["alias"], session_id, expected=session_id)
                settled.append((entry, session_id))
            elif now >= float(entry.get("deadline") or 0) + 60:
                rollback_alias_reservation(entry["alias"], session_id, entry.get("previous") or {}, expected=session_id)
            else:
                keep.append(entry)
        write_pending(keep)
    for entry, session_id in settled:
        settle_spawn_pending_card(entry, session_id)


def settle_spawn_pending_card(entry, session_id):
    """Bind a settled spawn reservation to its card, like a retry would.

    The reservation carries everything the first attempt knew: which card it was
    for (`bindTaskId`), the round it promised (`targetRound`), and the worker the
    card named before it started (`cardWorkerBefore`). Replaying those through
    `bind_spawn_card` is what makes a timed-out spawn recoverable AFTER reconcile
    deleted the record.

    Reservations written before those fields existed fall back to the alias
    convention (`spawn t169` selects card T169), which is exactly how the first
    attempt picked the card; `spawn_card_update` still refuses to steal a card
    whose worker is neither the recorded pre-spawn worker nor unbound.

    Best-effort by contract: this runs from every fleetd command, so a card
    write failure must never fail the reconciling command.
    """
    task_id = entry.get("bindTaskId")
    if not (isinstance(task_id, str) and task_id.strip()):
        try:
            derived, source = derive_spawn_task_id(None, entry.get("alias"), "")
            task_id = card_bind_task_id(derived, source)
        except ReportError:
            task_id = None
    if not isinstance(task_id, str) or task_id.strip() == "":
        return None
    recorded = entry.get("cardWorkerBefore")
    recorded = recorded.strip() if isinstance(recorded, str) and recorded.strip() else None
    target = entry.get("targetRound")
    try:
        return bind_spawn_card(
            task_id, session_id,
            title=entry.get("title", None), workspace=entry.get("workspace", None),
            spawn_started_at=entry.get("startedAt", None),
            retry_of=session_id,
            target_round=target if isinstance(target, int) and target > 0 else None,
            retry_previous_worker=recorded)
    except (FleetdError, ReportError, OSError):
        return None


def command_register(args):
    """Register an existing DSH session under an alias so `send` can address it.

    Only validates and updates the alias table (targets.json); it does not create
    the session — the session must already exist under <DSH_HOME>/sessions.
    """
    session_id = args.session_id.strip()
    if not (session_id.startswith("session-") or len(session_id) >= 30):
        raise SystemExit("not a DSH session id: %s" % session_id)
    if find_session_file(session_id) is None:
        raise SystemExit(
            "session log not found: %s (looked under %s)" % (session_id, SESSIONS)
        )
    try:
        # P1-2: same alias policy as spawn; Chinese goes into a title, not an alias.
        register_alias(args.alias, session_id, force=args.force)
    except SystemExit as error:
        print("register: %s" % error, file=sys.stderr)
        return 1
    # An operator rebind wins over any stale spawn reservation for this alias.
    drop_pending_alias(args.alias.strip().lower(), session_id)
    alias = validate_alias(args.alias)
    print("registered %s -> %s" % (alias, session_id))
    print("next: fleetd send %s <task text>" % alias)
    return 0


# ---------------------------------------------------------------------------
# New-Session bridge (B′)
#
# fleetd cannot call the host's HTTPS routes (they are fenced by the signed
# connection cookie), so it appends one request line to `spawn-queue.jsonl`.
# The fleetcord host plugin drains that file, calls the internal
# `sessionController` service (create -> resolveAgent -> rename -> prompt) and
# appends one result line to `spawn-result.jsonl`. This process waits for that
# line, verifies the session log became addressable, then reuses `register`.
# ---------------------------------------------------------------------------

def _utf16_len(value):
    """The host validates JS string.length, so count UTF-16 code units."""
    return len(value.encode("utf-16-le")) // 2


# ---------------------------------------------------------------------------
# T368: the task book's 【工作区】 and `--cwd` must be the same directory.
#
# `--cwd` used to be the spawn-time session root only. When the task book said
# "work in D:\\backend\\.wt-m1" but `--cwd` was the tool repo, the worker had
# to follow a prose convention instead of the parameter. The guard below makes
# that convention executable: the first path on the 【工作区】 line must match
# `--cwd` after os.path.normcase(os.path.abspath(...)). Legacy task books
# without the field only warn (the directory-exists check still applies).
# ---------------------------------------------------------------------------
BRIEF_WORKSPACE_MARK = "【工作区】"
# The task-book template also spells the same field 【本机路径】 (T368-era
# template). Accept both so the guard does not silently downgrade a newer
# template to "legacy brief without a workspace".
BRIEF_WORKSPACE_RE = re.compile(
    r"^[ \t]*(?:[-*+][ \t]+)?\**[ \t]*(?:【工作区】|【本机路径】)\**[ \t]*[:：]?[ \t]*(.+)$",
    re.MULTILINE,
)
_PATH_TOKEN_RE = re.compile(
    r"`([^`\n]+)`|([A-Za-z]:[\\/][^\s`'\"“”‘’（）()\[\]【】<>;；,，、*?|]*)"
)


def _is_windows_path(value):
    return bool(re.match(r"^[A-Za-z]:[\\/]", value))


def _norm_workspace_path(path):
    """Absolute + normcase: the exact comparison form T368 requires."""
    return os.path.normcase(os.path.abspath(os.path.expanduser(str(path).strip())))


# Hard gate (user 2027-01-01): the rules/documentation repo is the workspace
# only for tasks that explicitly modify issue-to-merge itself. Dev/PR/maintenance
# workers must run inside their own repo worktree; otherwise their DSH session
# environment, branch and diff panel show the rules repo instead of the target.
ISSUE_TO_MERGE_REPO = _norm_workspace_path(
    os.environ.get(
        "ISSUE_TO_MERGE_REPO",
        os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "issue-to-merge",
        ),
    )
)


def parse_brief_workspaces(prompt):
    """Return the paths declared on the task book's workspace line, in order.

    The canonical field is 【工作区】; the T368-era template's 【本机路径】 is
    accepted as the same field. The first path is the directory `--cwd` must
    equal; the rest are hints (cross-repo tasks: only the first repo is
    writable). Both backticked and bare drive-letter paths are accepted in
    line order (backticks matter when the path contains spaces). `[]` means
    the field is absent (legacy task book).

    Only that line is parsed, so absolute paths in the injected `fleetd
    report` clause or elsewhere in the prompt never compete with it.
    """
    match = BRIEF_WORKSPACE_RE.search(prompt or "")
    if not match:
        return []
    line = match.group(1)
    raw = []
    for item in _PATH_TOKEN_RE.finditer(line):
        value = (item.group(1) or item.group(2) or "").strip()
        if _is_windows_path(value):
            raw.append(value)
    paths = []
    seen = set()
    for item in raw:
        if not _is_windows_path(item):
            continue
        key = _norm_workspace_path(item)
        if key in seen:
            continue
        seen.add(key)
        paths.append(item)
    return paths


def guard_spawn_cwd(prompt, cwd, enabled=True, allow_rules_repo=False):
    """Enforce `--cwd` == the first task-book 【工作区】 path (T368).

    Raises SystemExit(1) on a mismatch or a missing/non-directory `--cwd`.
    Returns the parsed paths (`[]` = legacy brief that only warned). With
    `enabled=False` the path match is skipped; `build_spawn_request` still
    rejects a missing directory.
    """
    cwd_norm = _norm_workspace_path(cwd)
    # Always enforced, including with --no-cwd-guard: a dev/PR worker must never
    # silently run in the rules repo. Only an explicit flag for tasks that modify
    # issue-to-merge itself may use it.
    if cwd_norm == ISSUE_TO_MERGE_REPO and not allow_rules_repo:
        print(
            "spawn: --cwd 指向规则仓 %s，拒绝派单（硬门）。\n"
            "  PR/开发/维护任务必须使用本单独立 worktree，例如\n"
            "  <worktrees>/<owner>__<repo>/<issue>，且任务书【工作区】写同一路径。\n"
            "  只有明确修改 issue-to-merge 仓库本身（规则/文档/工具/清理）的任务才可加\n"
            "  --allow-rules-repo；不能因为“方便”或沿用旧任务书把代码任务开在规则仓。\n"
            "  当前 --cwd: %s" % (ISSUE_TO_MERGE_REPO, cwd_norm),
            file=sys.stderr,
        )
        raise SystemExit(1)
    workspaces = parse_brief_workspaces(prompt)
    if not enabled:
        return workspaces
    if not os.path.isdir(cwd_norm):
        print(
            "spawn: --cwd 不存在或不是目录，拒绝派单：%s\n"
            "  建议: 先创建/确认工作区（代码任务用对应 worktree，工具/文档任务用工具仓根目录）。"
            % cwd_norm,
            file=sys.stderr,
        )
        raise SystemExit(1)
    if not workspaces:
        # Legacy compatibility: old task books have no 【工作区】 line. Do not
        # block them, but make the missing declaration visible on stderr.
        print(
            "spawn: 警告：任务书没有%s字段（旧任务书兼容，放行；也接受【本机路径】）。\n"
            "  --cwd 仍按目录校验：%s\n"
            "  建议: 新任务书补一行 `%s%s`，且与 --cwd 完全一致。"
            % (BRIEF_WORKSPACE_MARK, cwd_norm, BRIEF_WORKSPACE_MARK, cwd_norm),
            file=sys.stderr,
        )
        return []
    primary = workspaces[0]
    primary_norm = _norm_workspace_path(primary)
    if primary_norm != cwd_norm:
        print(
            "spawn: --cwd 与任务书【工作区】不一致，拒绝派单（--cwd-guard 默认开启）。\n"
            "  --cwd      : %s（解析后：%s）\n"
            "  【工作区】  : %s（解析后：%s）\n"
            "  建议: 按 lead 对任务性质的判断，把两者写成同一个绝对路径——代码任务用对应\n"
            "        worktree（如 D:\\backend\\.wt-m1），工具/文档/巡检用工具仓根目录，\n"
            "        评审工具用 D:\\local-review。确认只是排障时才加 --no-cwd-guard。"
            % (str(cwd).strip(), cwd_norm, primary, primary_norm),
            file=sys.stderr,
        )
        if len(workspaces) > 1:
            print(
                "  提示: 【工作区】还列了 %d 个路径（仅提示，不参与 cwd 判定）：%s"
                % (len(workspaces) - 1, "; ".join(workspaces[1:])),
                file=sys.stderr,
            )
        raise SystemExit(1)
    if len(workspaces) > 1:
        print(
            "spawn: 提示：【工作区】还列了 %d 个路径（只读/参考，不参与 cwd 判定）：%s"
            % (len(workspaces) - 1, "; ".join(workspaces[1:])),
            file=sys.stderr,
        )
    return workspaces


# ---------------------------------------------------------------------------
# spawn 的默认标题：不填 --title 时也必须给人看的中文名。
#
# 旧的 `--title required=True` 只逼着调用方把别名再抄一遍（fe-563b /
# cert-1282c）：参数校验过了，但老板在 GUI 里仍然看不出这个会话在干什么。
# 现在 --title 可省，缺省时按「卡片标题 > 任务书首句」生成；展示靠
# `status` / `targets --titles`（见文件前部的会话标题工具）。
# ---------------------------------------------------------------------------
PROMPT_TASK_LINE_RE = re.compile(r"^[ \t]*【(?:任务|目标|需求)】[ \t]*[:：]?[ \t]*(.+)$",
                                 re.MULTILINE)
TITLE_NOISE_RE = re.compile(r"[`*_>#]+")


def _clean_title_text(text):
    text = TITLE_NOISE_RE.sub(" ", text or "")
    text = re.sub(r"\s+", " ", text).strip(" -—·:：,，。;；、|")
    return text


def _truncate_title(text, limit=DEFAULT_TITLE_MAX_CHARS):
    """标题超长时优先断在标点（其次空格），不要切在半个词/半个句子上。"""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    head = text[:limit]
    floor = max(len(head) // 2, 0)
    for marks in ("，。、；：,.;:!！?？", " "):
        for index in range(len(head) - 1, floor, -1):
            if head[index] in marks:
                return head[:index].strip(" -—·:：,，。;；、|")
    return head.strip(" -—·:：,，。;；、|")


# 任务书开头这些段落是模板噪声，不能拿来当标题。
PROMPT_NOISE_PREFIXES = ("【交付", "【工作区", "【约束", "【验收", "【背景", "【硬性")


def prompt_title_candidate(prompt):
    """任务书里最适合当标题的一句：优先【任务】行，否则第一个像句子的非空行。"""
    match = PROMPT_TASK_LINE_RE.search(prompt or "")
    if match:
        candidate = _clean_title_text(match.group(1))
        if candidate:
            return candidate
    for line in (prompt or "").splitlines():
        candidate = _clean_title_text(line)
        if candidate.startswith(PROMPT_NOISE_PREFIXES):
            continue
        if len(candidate) >= 4 and not candidate.startswith(("http://", "https://", "```")):
            return candidate
    return ""


def derive_default_spawn_title(task_id, prompt, alias, card_title=""):
    """(--title 缺省) 返回 (中文标题, 来源说明)，便于在 stderr 说清楚标题从哪来。"""
    task_prefix = "%s · " % str(task_id).strip() if task_id else ""
    if card_title and CJK_RE.search(card_title):
        return task_prefix + _truncate_title(card_title), "卡片 %s 的标题" % task_id
    candidate = prompt_title_candidate(prompt)
    if candidate and CJK_RE.search(candidate):
        return task_prefix + _truncate_title(candidate), "任务书【任务】行"
    # 任务是英文/没有可读首句：给个诚实的中文占位，而不是把别名当标题。
    return "未命名任务（%s）" % alias, "兜底占位（任务书里没有中文首句）"


def build_spawn_request(alias, cwd, title, prompt, session_id=None, request_id=None):
    """Validate one spawn request and return the JSONL record.

    Alias follows the shared policy; the *human-readable* title rule is enforced
    by `command_spawn` (the CLI boundary) so internal callers/tests can still
    build a request without inventing a Chinese title.
    """
    alias = validate_alias(alias)
    cwd_path = os.path.abspath(os.path.expanduser(cwd))
    if not os.path.isdir(cwd_path):
        raise SystemExit("cwd is not a directory: %s" % cwd_path)
    title = title.strip()
    if title == "":
        raise SystemExit("title is empty")
    if _utf16_len(title) > MAX_SPAWN_TITLE:
        raise SystemExit("title is too long (max %d chars)" % MAX_SPAWN_TITLE)
    prompt = prompt.strip()
    if prompt == "":
        raise SystemExit("prompt is empty")
    if _utf16_len(prompt) > MAX_SPAWN_PROMPT:
        raise SystemExit(
            "prompt is too long (%d chars; max %d)" % (_utf16_len(prompt), MAX_SPAWN_PROMPT)
        )
    session_id = (session_id or "").strip()
    if session_id == "":
        session_id = "session-" + str(uuid.uuid4())
    elif not (session_id.startswith("session-") or re.fullmatch(r"[0-9a-fA-F-]{36}", session_id)):
        raise SystemExit("session id must be a UUID or start with session-: %s" % session_id)
    request_id = request_id or (
        "spawn-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    )
    return {
        "id": request_id,
        "alias": alias,
        "cwd": cwd_path,
        "title": title,
        "prompt": prompt,
        "sessionId": session_id,
        "createdAt": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def append_spawn_request(request):
    os.makedirs(HOME, exist_ok=True)
    line = (json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8")
    # One locked, single write: parallel spawns (different aliases) must not
    # interleave or lose a long request line.
    with file_lock(SPAWN_QUEUE + ".lock"):
        with open(SPAWN_QUEUE, "ab") as handle:
            handle.write(line)
            handle.flush()


def read_new_jsonl(path, offset):
    """Read complete JSONL records appended after `offset`; returns (offset, records).

    A partial trailing line is left for the next poll, so a reader that races an
    append never parses half a record.
    """
    if not os.path.exists(path):
        return offset, []
    size = os.path.getsize(path)
    if size < offset:
        offset = 0
    if size == offset:
        return offset, []
    with open(path, "rb") as handle:
        handle.seek(offset)
        data = handle.read()
    end = data.rfind(b"\n")
    if end < 0:
        return offset, []
    consumed = end + 1
    records = []
    for raw in data[:consumed].split(b"\n"):
        raw = raw.strip()
        if raw == b"":
            continue
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if isinstance(value, dict):
            records.append(value)
    return offset + consumed, records


def wait_spawn_result(request_id, start_offset, timeout, poll=0.3):
    """Wait for the host's result line whose id matches; None on timeout."""
    deadline = time.monotonic() + timeout
    offset = start_offset
    while True:
        offset, records = read_new_jsonl(SPAWN_RESULT, offset)
        for record in records:
            if record.get("id") == request_id:
                return record
        if time.monotonic() >= deadline:
            return None
        time.sleep(max(poll, 0.05))


def wait_session_log(session_id, timeout, poll=0.3):
    """Wait until `register` can address this session (its log file exists)."""
    deadline = time.monotonic() + timeout
    while True:
        if find_session_file(session_id) is not None:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(max(poll, 0.05))


def _reject_spawn_alias_conflict(targets, alias, session_id, force):
    if force:
        return
    alias = alias.lower()
    for existing_alias, existing_id in targets.items():
        if existing_alias.lower() == alias:
            if existing_id == session_id:
                return
            raise SystemExit(
                "alias %s already points to %s (use --force to move it)"
                % (existing_alias, existing_id[:18])
            )
        if existing_id == session_id:
            raise SystemExit(
                "session already registered as %s (use --force to rename)"
                % existing_alias
            )


def spawn_retry_command(request, bind_task_id=None, no_clause=False):
    """Replayable idempotent retry for a spawn whose outcome is unknown.

    Every recovery hint carries the card selection and the clause switch: `--task`
    decides which card receives the new Session, and a `--no-report-clause` spawn
    must not silently regain the clause when the operator replays the hint.
    """
    parts = ["fleetd", "spawn", request["alias"],
             "--cwd", shlex.quote(request["cwd"]),
             "--title", shlex.quote(request["title"]),
             "--prompt", "..."]
    if bind_task_id:
        parts.extend(["--task", bind_task_id])
    if no_clause:
        parts.append("--no-report-clause")
    parts.extend(["--reuse-session-id", request["sessionId"]])
    return " ".join(parts)


def apply_spawn_card_binding(task_id, session_id, title, workspace,
                            spawn_started_at=None, retry_of=None, target_round=None,
                            retry_previous_worker=None):
    """Bind the created Session to its card; returns (payload_card, warnings).

    Shared by BOTH success exits: a Session that exists deserves its binding even
    when the alias could not be bound, so the alias-conflict return must not skip
    the card write. Never raises: a card failure must not fail a created Session.
    """
    try:
        result = bind_spawn_card(task_id, session_id, title=title, workspace=workspace,
                                 spawn_started_at=spawn_started_at, retry_of=retry_of,
                                 target_round=target_round,
                                 retry_previous_worker=retry_previous_worker)
    except (FleetdError, OSError) as error:
        return {"ok": False, "taskId": task_id, "error": str(error)}, [str(error)]
    warnings = list(result.get("warnings") or [])
    return {
        "ok": True,
        "taskId": result["taskId"],
        "created": result["created"],
        "written": bool(result.get("written")),
        "workerSessionId": result["task"].get("workerSessionId"),
        "workerBound": bool(result.get("workerBound")),
        "workerRejected": result.get("workerRejected"),
        "changed": result["changed"],
        "warnings": warnings,
    }, warnings


def describe_card_binding(card, session_id):
    """One human line for whatever the card write actually did.

    Every renderer (success, partial failure) uses this so a rejected binding or
    a kept foreign worker can never be printed as "bound to <new Session>".
    """
    task_id = card.get("taskId")
    bound = card.get("workerSessionId") or ""
    # The card's real worker wins over the rejection reason: a rejected bind can
    # still leave the previous round's worker in place, and reporting "no worker"
    # there would be wrong.
    if bound != "" and session_key(bound) != session_key(session_id):
        if card.get("workerRejected"):
            return ("%s keeps its existing worker %s (new binding refused: %s)"
                    % (task_id, bound, card["workerRejected"]))
        return "%s keeps its existing worker %s" % (task_id, bound)
    if card.get("workerRejected"):
        return "%s has NO worker binding (%s)" % (task_id, card["workerRejected"])
    if card.get("written"):
        return "%s %s (workerSessionId=%s)" % (
            "created" if card.get("created") else "updated", task_id, bound or session_id)
    return "%s already bound to %s (left unchanged)" % (task_id, bound or session_id)


def _spawn_result_payload(request, result):
    return {
        "ok": bool(result.get("ok")),
        "code": result.get("code"),
        "message": result.get("message"),
        "sessionId": result.get("sessionId") or request["sessionId"],
        "title": result.get("title") or request["title"],
        "cwd": request["cwd"],
        "requestId": request["id"],
        "targetsFile": TARGETS_FILE,
    }


REPORT_CLAUSE_MARK = "【交付硬性要求】"
REPORT_CLAUSE_PLACEHOLDER = "<Txx>"
# Injected verbatim at the top of the first prompt. Every spawned worker must
# report or the round is treated as undelivered: without this, a worker that
# only writes a text summary leaves its card running and the commander has to
# sweep manually.
REPORT_CLAUSE_TEMPLATE = (
    "【交付硬性要求】任务结束时必须执行 python \"%s\" report --task %s%s "
    "--status <...> --acceptance <N/M> --note <...>，否则本轮按「未交付」处理，不进验收队列。"
)
# Why the round is injected: the commander wake-up is deduped on taskId:round, and
# a worker can finish before `spawn` gets to write the card. Without an explicit
# --round the report would inherit the PREVIOUS round and its wake-up would look
# like a duplicate.
REPORT_CLAUSE_ROUND = " --round %d"
SPAWN_TASK_ALIAS_RE = re.compile(r"^t-?(\d{1,4})$", re.IGNORECASE)
SPAWN_TASK_TITLE_RE = re.compile(r"(?<![A-Za-z0-9])T-?(\d{1,4})(?![0-9])", re.IGNORECASE)


def derive_spawn_task_id(explicit, alias, title):
    """Return (task_id | None, source): explicit --task > alias > title.

    `None` means nothing identified a card; the clause then keeps `<Txx>` and
    `spawn` prints a hint instead of guessing a task id that does not exist.

    `source` matters beyond the prompt: only `explicit` and `alias` may WRITE a
    card (`card_bind_task_id`). A title that merely mentions T123 ("帮 T123 补
    测试") must not rebind or revive that card's state.
    """
    if isinstance(explicit, str) and explicit.strip() != "":
        return normalize_task_id(explicit), "explicit"
    match = SPAWN_TASK_ALIAS_RE.match((alias or "").strip())
    if match is not None:
        return "T" + match.group(1), "alias"
    match = SPAWN_TASK_TITLE_RE.search(title or "")
    if match is not None:
        return "T" + match.group(1), "title"
    return None, "none"


# Sources allowed to create/update a card: the operator named the task (--task),
# or the alias IS the task id (`spawn t169`). A title mention is not a selection.
CARD_BIND_TASK_SOURCES = ("explicit", "alias")


def prospective_spawn_round(task_id, session_id=None, pending_entry=None):
    """Round the injected clause should ask the worker to report.

    Read before the host prompt so a fast worker still reports the right round.

    Only a retry of a card that ALREADY names this Session stays in the current
    round (`spawn_card_update` then keeps the card in flight and does not
    advance). A retry that still sees the worker from before the first attempt
    completes that attempt, so the clause must ask for the round the attempt
    promised — N+1 — instead of inheriting the previous round (review R2-2).
    `pending_entry` is the reservation the first attempt wrote: it may already
    have been settled by `main()`'s reconcile, in which case `targetRound` is
    gone and the card's own worker decides.
    """
    if not isinstance(task_id, str) or task_id == "":
        return None
    try:
        state = _decode_state(_read_state_bytes())
    except (FleetdError, OSError):
        return None
    entry = pending_entry if isinstance(pending_entry, dict) else {}
    target = entry.get("targetRound")
    target = target if isinstance(target, int) and target > 0 else None
    recorded = entry.get("cardWorkerBefore")
    recorded = recorded.strip() if isinstance(recorded, str) and recorded.strip() else ""
    for task in state.get("tasks") or []:
        if isinstance(task, dict) and str(task.get("id", "")).upper() == task_id.upper():
            try:
                current = int(task.get("round") or 0)
            except (TypeError, ValueError):
                current = 0
            if not session_id:
                return current + 1
            worker = task.get("workerSessionId")
            worker = worker.strip() if isinstance(worker, str) else ""
            if worker != "" and session_key(worker) == session_key(session_id):
                # The card already names this Session: the retry cannot advance
                # it, so the clause must ask for the card's current round.
                return max(current, 1)
            if target is not None:
                # The first attempt already decided the round this retry is for.
                # A card another writer pushed further keeps its newer round.
                return max(target, current, 1)
            if recorded != "" and worker != "" and session_key(recorded) == session_key(worker):
                # Same proof the binder uses (`still_pre_spawn_worker`): the card
                # still names the worker from before the first attempt, so this
                # retry finishes the attempt and opens the round it promised.
                return current + 1
            # Everything else only fills a binding, exactly like the binder: the
            # clause must not ask for a round the card will not reach.
            return max(current, 1)
    return 1


def card_worker_snapshot(task_id):
    """Worker the card names BEFORE a spawn attempt (None when unknown/unbound).

    Recorded in spawn-pending so a later `--reuse-session-id` retry can tell
    "the card still points at the worker from before this spawn" (finish the
    binding) from "another writer rebound the card meanwhile" (leave it).
    """
    if not isinstance(task_id, str) or task_id == "":
        return None
    try:
        state = _decode_state(_read_state_bytes())
    except (FleetdError, OSError):
        return None
    for task in state.get("tasks") or []:
        if isinstance(task, dict) and str(task.get("id", "")).upper() == task_id.upper():
            worker = task.get("workerSessionId")
            return worker.strip() if isinstance(worker, str) and worker.strip() else None
    return None


def card_bind_task_id(task_id, task_source):
    """Task id this spawn may write to, or None when only the clause may use it."""
    if task_id is None or task_source not in CARD_BIND_TASK_SOURCES:
        return None
    return task_id


def report_clause(task_id, round_number=None):
    round_arg = REPORT_CLAUSE_ROUND % round_number if isinstance(round_number, int) else ""
    return REPORT_CLAUSE_TEMPLATE % (os.path.abspath(__file__),
                                     task_id or REPORT_CLAUSE_PLACEHOLDER, round_arg)


def inject_report_clause(prompt, task_id, round_number=None):
    """Prepend the delivery clause; an existing generated clause is refreshed.

    The clause now names `--task` and `--round`, so a prompt reused from an
    earlier spawn must not keep the old ones: strip the generated first line and
    write the current values.
    """
    clause = report_clause(task_id, round_number)
    stripped = prompt.lstrip()
    if stripped.startswith(REPORT_CLAUSE_MARK):
        _, _, rest = stripped.partition("\n")
        rest = rest.lstrip("\n")
        if rest.strip() == "":
            return clause
        return clause + "\n\n" + rest
    if REPORT_CLAUSE_MARK in stripped[:200]:
        return stripped
    return clause + "\n\n" + stripped


def command_spawn(args):
    """Create a session through the host plugin, register it, deliver the prompt.

    Exit codes: 0 success; 1 usage / `--cwd` guard failure (task-book 【工作区】
    mismatch or a missing directory); 3 the host reported a spawn failure; 4 no
    result before --timeout (host/plugin not draining); 5 the session never
    became addressable (no session log for `register`).
    """
    prompt = args.prompt
    if args.prompt_file is not None:
        if args.prompt is not None:
            raise SystemExit("use --prompt or --prompt-file, not both")
        # utf-8-sig tolerates Windows editors that still write a BOM.
        with open(args.prompt_file, "r", encoding="utf-8-sig") as handle:
            prompt = handle.read()
    if prompt is None:
        raise SystemExit("--prompt or --prompt-file is required")
    # T368: the task book's first 【工作区】 path is the only directory this
    # worker may treat as its cwd. Compute it before any alias/card side effect.
    guard_spawn_cwd(
        prompt,
        args.cwd,
        enabled=bool(getattr(args, "cwd_guard", True)),
        allow_rules_repo=bool(getattr(args, "allow_rules_repo", False)),
    )

    # 显式给了 --title 就用；`--title ""` 仍是用法错误（不偷偷补默认值）。
    requested_title = getattr(args, "title", None)
    if requested_title is not None:
        requested_title = requested_title.strip()

    try:
        task_id, task_source = derive_spawn_task_id(
            getattr(args, "task", None), args.alias, requested_title)
    except ReportError as error:
        # `--task` is normalised here, so a typo is a usage error: fail cleanly
        # instead of raising a traceback out of `main`.
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "code": "usage/bad-task",
                              "message": str(error)}, ensure_ascii=False, indent=2))
        else:
            print("spawn: %s" % error, file=sys.stderr)
        return 1
    if requested_title is None:
        # P1-2: `--title` 必填。别名只作内部标识，绝不静默拿别名/占位标题顶替；
        # 报错里给出按「卡片 > 任务书首句」现算的建议标题，复制即可用。
        derived_title, title_source = derive_default_spawn_title(
            task_id, prompt, (args.alias or "").strip().lower(), card_title_for_task(task_id))
        message = ("缺少 --title：标题必须中文人类可读，别名 %s 只作内部标识。"
                   "建议：--title \"%s\"（来源：%s）"
                   % (args.alias, derived_title, title_source))
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "code": "usage/missing-title",
                              "message": message, "suggestedTitle": derived_title,
                              "suggestedTitleSource": title_source},
                             ensure_ascii=False, indent=2))
        else:
            print("spawn: %s" % message, file=sys.stderr)
        return 1
    try:
        args.title = validate_human_title(requested_title)
    except SystemExit as error:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "code": "usage/bad-title",
                              "message": str(error)}, ensure_ascii=False, indent=2))
        else:
            print("spawn: %s" % error, file=sys.stderr)
        return 1
    # Only an operator-selected task (--task) or the `spawn t169` convention may
    # write a card. A title mention still feeds the clause, but must not rebind
    # or revive a card the user never pointed at.
    bind_task_id = card_bind_task_id(task_id, task_source)
    no_clause = bool(getattr(args, "no_report_clause", False))
    # The reservation the FIRST attempt wrote (matched before any side effect):
    # it names the worker the card had before that attempt and the round the
    # attempt promised. Both are needed before the prompt is built, because the
    # injected clause names the round — and `main()` reconciles (and deletes the
    # record) before dispatching, so a retry may find nothing here.
    reuse_session_id = (getattr(args, "reuse_session_id", None) or "").strip()
    earlier = None
    if reuse_session_id != "":
        earlier = next((item for item in read_pending()
                        if item.get("alias") == (args.alias or "").strip().lower()
                        and item.get("sessionId") == reuse_session_id), None)
    clause_round = (prospective_spawn_round(bind_task_id, reuse_session_id or None,
                                            pending_entry=earlier)
                    if bind_task_id is not None else None)
    if not no_clause:
        # A card-binding spawn opens a round; the clause names it so a fast
        # worker's report cannot inherit the previous round's wake key.
        prompt = inject_report_clause(prompt, task_id, clause_round if bind_task_id else None)
    clause = {
        "injected": not no_clause,
        "taskId": None if no_clause else (task_id or REPORT_CLAUSE_PLACEHOLDER),
        "source": "off" if no_clause else task_source,
    }
    if not no_clause and task_id is None:
        print("spawn: task id not derived from alias/title; the clause uses %s — "
              "pass --task Txx or edit the prompt" % REPORT_CLAUSE_PLACEHOLDER, file=sys.stderr)
    elif bind_task_id is None and task_id is not None:
        print("spawn: card %s NOT bound — the task id came from the title only; "
              "pass --task %s to bind it" % (task_id, task_id), file=sys.stderr)

    request = build_spawn_request(
        args.alias, args.cwd, args.title, prompt,
        session_id=getattr(args, "reuse_session_id", None),
        request_id=getattr(args, "request_id", None),
    )
    # The host must not create the Session after this deadline: by then the CLI
    # has already given up and reported (or kept the alias as unknown).
    deadline = time.time() + args.timeout
    request["expiresAt"] = (
        datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=args.timeout)
    ).isoformat()

    if args.dry_run:
        _reject_spawn_alias_conflict(load_targets(), request["alias"], request["sessionId"], args.force)
        payload = {"ok": True, "dryRun": True, "queue": SPAWN_QUEUE, "request": request,
                   "reportClause": clause, "cardBinding": bind_task_id,
                   "cardRound": clause_round}
        if bind_task_id is not None:
            payload["card"] = {"taskId": bind_task_id, "action": "would-bind",
                               "workerSessionId": request["sessionId"]}
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print("dry-run: would append to %s" % SPAWN_QUEUE)
            if no_clause:
                print("report clause: off (--no-report-clause)")
            else:
                print("report clause: task=%s (from %s)" % (clause["taskId"], task_source))
            if bind_task_id is not None:
                print("card: %s would get workerSessionId=%s"
                      % (bind_task_id, request["sessionId"]))
            elif task_id is not None:
                print("card: none (task %s came from the title; pass --task to bind)"
                      % task_id)
            print("----- first prompt (%d chars, %d UTF-16 units) -----"
                  % (len(prompt), _utf16_len(prompt)))
            print(prompt)
            print("----- end of first prompt -----")
            print(json.dumps({key: value for key, value in request.items() if key != "prompt"},
                             ensure_ascii=False))
        return 0

    # Reserve the alias before any host side effect: a concurrent spawn of the
    # same alias fails here instead of creating a second Session.
    # A retry of the same reservation keeps the FIRST attempt's start time: the
    # card write uses it to tell "a report landed while we were spawning" from
    # "a previous round's card". Re-stamping it on the retry would make a report
    # that landed in between look older than the attempt, and the bind would
    # reset that report's status/round.
    # `earlier` (the first attempt's reservation, if any) was read above so the
    # clause round could use it; `request["alias"]`/`["sessionId"]` are the same
    # normalized values, so no second lookup is needed here.
    spawn_started_at = iso_now()
    if earlier is not None and isinstance(earlier.get("startedAt"), str):
        spawn_started_at = earlier["startedAt"]
    # Worker the card named BEFORE the first attempt: a retry may finish the
    # binding only while the card still names it (never steal a rebound card).
    if earlier is not None and "cardWorkerBefore" in earlier:
        card_worker_before = earlier.get("cardWorkerBefore")
    elif reuse_session_id != "":
        # Retry without a pending record: the pre-spawn worker is unknown, so a
        # bind must not assume the card still names it.
        card_worker_before = None
    else:
        card_worker_before = card_worker_snapshot(bind_task_id) if bind_task_id else None
    previous, _ = register_alias(request["alias"], request["sessionId"], force=args.force)
    # A retry of the same reservation must roll back to the state before the
    # FIRST attempt, otherwise the reservation itself is restored as "old value".
    if earlier is not None and "previous" in earlier:
        previous = earlier["previous"]
    try:
        upsert_pending({
            "alias": request["alias"],
            "sessionId": request["sessionId"],
            "requestId": request["id"],
            "deadline": deadline,
            "startedAt": spawn_started_at,
            "previous": previous,
            "cardWorkerBefore": card_worker_before,
            # Also the durable proof of WHAT to bind if the attempt's outcome is
            # unknown: `main()` reconciles this record away before any retry (or
            # any other command) runs, so reconcile must be able to finish the
            # card binding without the operator replaying `spawn` (review R2-1).
            "bindTaskId": bind_task_id,
            "targetRound": clause_round,
            "title": request["title"],
            "workspace": request["cwd"],
        })
    except OSError:
        # The reservation cannot be tracked; drop it instead of leaving a dangling alias.
        rollback_alias_reservation(request["alias"], request["sessionId"], previous,
                                   expected=request["sessionId"])
        raise

    start_offset = os.path.getsize(SPAWN_RESULT) if os.path.exists(SPAWN_RESULT) else 0
    try:
        append_spawn_request(request)
    except OSError:
        # The queue write failed, so nothing can be drained: drop the reservation,
        # but never clobber an alias an operator rebound in the meantime.
        if not rollback_alias_reservation(request["alias"], request["sessionId"], previous,
                                          expected=request["sessionId"]):
            print("  alias %s was rebound meanwhile; kept the operator binding" % request["alias"],
                  file=sys.stderr)
        drop_pending(request["id"])
        raise
    if not args.json:
        print("queued spawn %s -> %s (cwd=%s)" % (request["alias"], request["sessionId"], request["cwd"]))
        print("waiting for the host to create the session (timeout %ds)..." % args.timeout, flush=True)

    result = wait_spawn_result(request["id"], start_offset, args.timeout, args.poll)
    if result is None:
        # A late result may still land just after the CLI deadline; consume it so
        # a spawn/expired line can reclaim the reservation instead of leaking it.
        result = wait_spawn_result(request["id"], start_offset, 1.0, args.poll)
    if result is None:
        message = (
            "no spawn result for %s within %ds; %s was not drained"
            % (request["id"], args.timeout, SPAWN_QUEUE)
        )
        # No result is not proof of failure: the host may have delivered it and
        # lost the receipt. Keep the alias; the printed retry is idempotent for
        # the same session id, so the operator can recover in place.
        if args.json:
            print(json.dumps({"ok": False, "code": "wait/timeout", "message": message,
                              "request": request, "cardBinding": bind_task_id,
                              "retry": spawn_retry_command(request, bind_task_id, no_clause)},
                             ensure_ascii=False, indent=2))
        else:
            print("spawn: %s" % message, file=sys.stderr)
            print("  check: DSH is running with the rebuilt fleetcord plugin (spawn-queue support); "
                  "restart DSH once after deploy.", file=sys.stderr)
            print("  retry (idempotent): %s"
                  % spawn_retry_command(request, bind_task_id, no_clause), file=sys.stderr)
            print("  result unknown (the host may have delivered it): alias %s kept"
                  % request["alias"], file=sys.stderr)
        return 4

    if not result.get("ok"):
        code = result.get("code") or "spawn/unknown"
        message = result.get("message") or ""
        payload = _spawn_result_payload(request, result)
        payload["reportClause"] = clause
        payload["cardBinding"] = bind_task_id
        payload["cardRound"] = clause_round
        payload["card"] = None
        session_maybe = (payload["sessionId"]
                         and code not in NOT_CREATED_CODES
                         and code != "spawn/unsupported-host")
        # A post-create failure (prompt, step timeout) leaves a real Session
        # behind. Its card must be bound just like the success path, otherwise
        # the worker runs while the board still shows an unbound card.
        if (bind_task_id is not None and session_maybe
                and wait_session_log(payload["sessionId"], args.address_timeout, args.poll)):
            payload["card"], partial_warnings = apply_spawn_card_binding(
                bind_task_id, payload["sessionId"], payload["title"], request["cwd"],
                spawn_started_at=spawn_started_at,
                retry_of=getattr(args, "reuse_session_id", None),
                target_round=clause_round,
                retry_previous_worker=card_worker_before)
            for warning in partial_warnings:
                print("spawn: card %s warning: %s" % (bind_task_id, warning), file=sys.stderr)
            if not payload["card"].get("ok"):
                print("spawn: the created Session was not bound to card %s: %s"
                      % (bind_task_id, payload["card"].get("error")), file=sys.stderr)
        payload["retry"] = spawn_retry_command(
            dict(request, sessionId=payload["sessionId"] or request["sessionId"]),
            bind_task_id, no_clause)
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print("spawn failed [%s]: %s" % (code, message), file=sys.stderr)
            if payload["sessionId"]:
                print("  session id: %s" % payload["sessionId"], file=sys.stderr)
            if session_maybe:
                print("  a Session may exist: alias %s kept" % request["alias"], file=sys.stderr)
                card_info = payload.get("card") or {}
                if card_info.get("ok"):
                    print("  card:  " + describe_card_binding(
                        card_info, payload["sessionId"] or request["sessionId"]),
                        file=sys.stderr)
                print("  retry (idempotent): %s" % payload["retry"], file=sys.stderr)
            elif bind_task_id is not None:
                print("  retry (idempotent): %s" % payload["retry"], file=sys.stderr)
        # Only codes that prove no Session was created may drop the reservation.
        if code in NOT_CREATED_CODES or code == "spawn/unsupported-host":
            if not rollback_alias_reservation(request["alias"], request["sessionId"], previous,
                                              expected=request["sessionId"]):
                print("  alias %s was rebound meanwhile; kept the operator binding" % request["alias"],
                      file=sys.stderr)
            drop_pending(request["id"])
        elif payload["sessionId"] and payload["sessionId"] != request["sessionId"]:
            # create returned a different Session id: keep the alias addressable.
            drop_pending(request["id"])
            if bind_alias(request["alias"], payload["sessionId"], expected=request["sessionId"]):
                print("  alias %s bound to the actual Session: %s" % (request["alias"], payload["sessionId"]),
                      file=sys.stderr)
            else:
                print("  alias %s was rebound meanwhile; kept the operator binding" % request["alias"],
                      file=sys.stderr)
        return 3

    session_id = result.get("sessionId") or request["sessionId"]
    if not wait_session_log(session_id, args.address_timeout, args.poll):
        message = "session %s was created but its log did not appear within %ds (%s)" % (
            session_id, args.address_timeout, SESSIONS,
        )
        retry = spawn_retry_command(dict(request, sessionId=session_id),
                                    bind_task_id, no_clause)
        if args.json:
            print(json.dumps({"ok": False, "code": "wait/not-addressable", "message": message,
                              "request": request, "sessionId": session_id,
                              "cardBinding": bind_task_id, "retry": retry},
                             ensure_ascii=False, indent=2))
        else:
            print("spawn: %s" % message, file=sys.stderr)
            print("  the prompt may still be accepted; alias %s kept" % request["alias"], file=sys.stderr)
            print("  register it manually once the log appears: fleetd register %s %s"
                  % (request["alias"], session_id), file=sys.stderr)
            # The Session exists; replaying the spawn finishes alias + card once
            # the log shows up, so the card binding is not silently lost here.
            print("  or retry once the log appears: %s" % retry, file=sys.stderr)
        return 5

    payload = _spawn_result_payload(request, result)
    payload["reportClause"] = clause
    # Which card this spawn may write (None = title-only mention, not bound),
    # and the round its injected clause asks the worker to report.
    payload["cardBinding"] = bind_task_id
    payload["cardRound"] = clause_round
    if not bind_alias(request["alias"], session_id, expected=request["sessionId"]):
        drop_pending(request["id"])
        payload["ok"] = False
        payload["code"] = "spawn/alias-not-bound"
        payload["message"] = "alias %s was rebound meanwhile; the Session was not registered" % request["alias"]
        # The Session exists even though the alias belongs to someone else: the
        # card binding does not depend on the alias, so bind BEFORE serialising so
        # the JSON carries the same card/retry fields as the other exits.
        if bind_task_id is not None:
            payload["card"], card_warnings = apply_spawn_card_binding(
                bind_task_id, session_id, payload["title"], request["cwd"],
                spawn_started_at=spawn_started_at,
                retry_of=getattr(args, "reuse_session_id", None),
                target_round=clause_round,
                retry_previous_worker=card_worker_before)
            for warning in card_warnings:
                print("spawn: card %s warning: %s" % (bind_task_id, warning), file=sys.stderr)
        payload["retry"] = spawn_retry_command(dict(request, sessionId=session_id),
                                               bind_task_id, no_clause)
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print("spawn: Session %s was created but alias %s was rebound by an operator"
                  % (session_id, request["alias"]), file=sys.stderr)
            print("  not registered; use the session id directly: fleetd send %s <task text>" % session_id,
                  file=sys.stderr)
            if payload.get("card", {}) and payload["card"].get("ok"):
                print("  card:  " + describe_card_binding(payload["card"], session_id),
                      file=sys.stderr)
            print("  retry (idempotent): %s" % payload["retry"], file=sys.stderr)
        return 3
    # Bind the created Session to its card in the same success path as the alias:
    # the board opens `workerSessionId` on a card click, and a spawn that only
    # registered an alias left every new card pointing at the reporter instead.
    # The card write runs BEFORE reconcile settles (and deletes) this attempt's
    # reservation: reconcile would otherwise bind through its in-flight/retry
    # branch and a re-spawn would never open its new round.
    if bind_task_id is not None:
        payload["card"], card_warnings = apply_spawn_card_binding(
            bind_task_id, session_id, payload["title"], request["cwd"],
            spawn_started_at=spawn_started_at,
            retry_of=getattr(args, "reuse_session_id", None),
            target_round=clause_round,
            retry_previous_worker=card_worker_before)
        for warning in card_warnings:
            print("spawn: card %s warning: %s" % (bind_task_id, warning), file=sys.stderr)
        if not payload["card"].get("ok"):
            print("spawn: Session created but card %s was not bound: %s"
                  % (bind_task_id, payload["card"].get("error")), file=sys.stderr)
            # Retry the spawn instead of a `report --status running --force`:
            # the latter would reopen a card whose report already landed.
            print("  retry (idempotent): %s"
                  % spawn_retry_command(dict(request, sessionId=session_id),
                                        bind_task_id, no_clause), file=sys.stderr)
        elif (payload["card"].get("workerRejected")
              or (payload["card"].get("workerSessionId")
                  and session_key(payload["card"]["workerSessionId"]) != session_key(session_id))):
            print("spawn: card %s: %s"
                  % (bind_task_id, describe_card_binding(payload["card"], session_id)),
                  file=sys.stderr)
    # Settle this attempt's reservation only after its card is written: reconcile
    # would otherwise bind through the retry branch before the success path can
    # open the new round.
    reconcile_spawn_pending()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print("spawned %s -> %s" % (request["alias"], session_id))
        print("  title: %s" % payload["title"])
        print("  cwd:   %s" % request["cwd"])
        if clause["injected"]:
            print("  report clause: task=%s (from %s)" % (clause["taskId"], clause["source"]))
        else:
            print("  report clause: off (--no-report-clause)")
        if bind_task_id is None:
            if task_id is None:
                print("  card:  none (no task id derived; pass --task Txx to bind a card)")
            else:
                print("  card:  none (task %s came from the title; pass --task %s to bind it)"
                      % (task_id, task_id))
        elif payload.get("card", {}).get("ok"):
            print("  card:  " + describe_card_binding(payload["card"], session_id))
        else:
            print("  card:  %s NOT bound (see the warning above)" % task_id)
        print("  registered in %s" % TARGETS_FILE)
        print("  next:  fleetd send %s <task text>" % request["alias"])
    return 0


# ---------------------------------------------------------------------------
# Worker binding: `spawn` writes the new Session onto its card
#
# Why: `workerSessionId` only landed on a card when the worker's report carried
# `--worker`. `spawn --task Txx` created the Session and the alias but left the
# card unbound, so the board fell back to the reporter Session (the commander)
# and a card click could not open the child that actually did the work.
# `spawn` now binds the created Session on success; `backfill-worker` repairs
# cards created before that, matching card titles against targets.json aliases.
# ---------------------------------------------------------------------------

SPAWN_CARD_SOURCE = "fleetd-spawn"

# Marks that belong to the PREVIOUS output/round. A new round — a report or a
# re-spawn — must not inherit them: `archivedAt` hides the card from the default
# board, `userConfirmed*` would satisfy archive's user-OK gate for the old
# content, and `stale*` is gc's "nothing moved" verdict. Both writers clear the
# same set through one helper so they cannot drift apart.
STALE_CARD_MARKS = ("userConfirmedAt", "userConfirmedSource", "userConfirmedNote",
                    "archivedAt", "stale", "staleSince", "staleReason")


def clear_stale_card_marks(task):
    """Drop the previous round's lifecycle marks from one card (in place)."""
    for key in STALE_CARD_MARKS:
        task.pop(key, None)


def restore_report_fields_from_ledger(task, entry, note=True, evidence=True,
                                      workspace=True, waiting_on=True):
    """Restore report-owned fields that only `report-authority.json` still has.

    The host's state POST rebuilds a card from its whitelist and drops unknown
    fields, so `note` / `evidence` / `workspace` / `waiting_on` can survive only
    in the sidecar ledger. A value present on the card always wins; the ledger
    only fills gaps. Without this, a re-spawn that re-anchors the ledger would
    overwrite those fields with a card that no longer carries them.

    The flags let a writer that explicitly sets a field skip its restoration
    (`report --note ""` must not be refilled from the ledger copy).
    """
    if not isinstance(entry, dict):
        return
    if note and not task.get("note") and isinstance(entry.get("note"), str):
        task["note"] = entry["note"]
        if isinstance(entry.get("noteAt"), str):
            task["noteAt"] = entry["noteAt"]
    if evidence and not task.get("evidence") and isinstance(entry.get("evidence"), list):
        task["evidence"] = [dict(item) for item in entry["evidence"] if isinstance(item, dict)]
    if workspace and not task.get("workspace") and isinstance(entry.get("workspace"), str):
        task["workspace"] = entry["workspace"]
    if waiting_on and not task.get("waiting_on") and isinstance(entry.get("waiting_on"), str):
        task["waiting_on"] = entry["waiting_on"]


def spawn_card_update(state, task_id, session_id, title=None, workspace=None,
                      reporter=None, now_iso=None, authority_entry=None,
                      spawn_started_at=None, commander=None, info=None, retry_of=None,
                      target_round=None, retry_previous_worker=None):
    """Merge one spawn binding into `state["tasks"]`; returns (task, before, changed).

    Only binding-owned fields are written: `workerSessionId`, `status` and
    `reporterSessionId` (plus `title`/`workspace` when the caller named them).
    `note`, `acceptance` and `evidence` are report-owned and never touched, so a
    repeated spawn (or the retry printed after a timeout) cannot erase a report.
    Report-owned fields missing from the card are restored from `authority_entry`
    first (the ledger copy) before the re-anchor overwrites it.

    `spawn_started_at` protects the race the other way: the host prompts the
    worker before this bind runs, so a report can land in between. If the card
    already moved after the spawn started, or already names this Session as its
    worker/reporter, the bind keeps that status and its marks and only fills a
    missing binding instead of resetting the card to `running`.

    A binding the host would immediately blank is never written: the same
    `worker_bind_rejection` rule as `backfill-worker` runs against the merged
    card, so a Session that is this card's own reporter or the commander is left
    unbound and `info["workerRejected"]` says why. Writing it anyway would look
    bound now and silently disappear on the next host state POST.
    """
    now_iso = now_iso or iso_now()
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    existing = None
    for item in tasks:
        if isinstance(item, dict) and str(item.get("id", "")).upper() == task_id:
            existing = item
            break
    before = dict(existing) if existing is not None else None
    task = dict(existing) if existing is not None else {}
    task["id"] = existing.get("id") if existing is not None else task_id
    if existing is not None:
        restore_report_fields_from_ledger(task, authority_entry)
    previous_worker = ""
    in_flight = False
    # A report that landed AFTER this attempt started is the freshest truth
    # about the card; opening a round on top of it would throw that report away.
    report_landed_after_start = False
    if before is not None:
        raw_worker = before.get("workerSessionId")
        previous_worker = raw_worker.strip() if isinstance(raw_worker, str) else ""
        if previous_worker != "" and session_key(previous_worker) == session_key(session_id):
            in_flight = True
        previous_reporter = before.get("reporterSessionId")
        if (isinstance(previous_reporter, str) and previous_reporter.strip() != ""
                and session_key(previous_reporter.strip()) == session_key(session_id)):
            in_flight = True
        updated = before.get("updatedAt")
        if (isinstance(updated, str) and isinstance(spawn_started_at, str)
                and updated.endswith("Z") and spawn_started_at.endswith("Z")
                and updated > spawn_started_at):
            in_flight = True
            report_landed_after_start = True
        # A retry of the SAME Session cannot be a different worker's card: the
        # report that landed in between has no worker binding yet, so fill it
        # instead of opening a new round. `spawn-pending` is not enough here --
        # reconcile_spawn_pending() drops it as soon as the session log exists.
        # ANY retry of the reserved Session is in flight: `spawn-pending` is gone
        # once reconcile sees the log, so the first attempt's start time cannot be
        # trusted. Keeping the retry in flight means a card another worker bound
        # after attempt 1 is left alone.
        if (isinstance(retry_of, str) and retry_of.strip() != ""
                and session_key(retry_of.strip()) == session_key(session_id)):
            in_flight = True

    clean_title = title.strip() if isinstance(title, str) else ""
    # Decide the binding BEFORE any card mutation. The rejection rule depends on
    # the reporter this call would write, so probe with the prospective reporter:
    # a rejected binding must leave the card Byte-for-byte as it was (no title,
    # workspace, reporter, status or round change) instead of half-applying.
    probe = dict(task)
    if not (isinstance(probe.get("reporterSessionId"), str)
            and probe["reporterSessionId"].strip()):
        # An existing reporter is provenance (who reported), never overwritten;
        # only a card without one gets the spawning console.
        if isinstance(reporter, str) and reporter.strip() != "":
            probe["reporterSessionId"] = reporter.strip()
    rejected = worker_bind_rejection(session_id, probe, commander=commander)
    probe_reporter = probe.get("reporterSessionId")
    if (rejected == "worker-is-reporter" and existing is not None
            and isinstance(probe_reporter, str) and probe_reporter.strip() != ""
            and session_key(probe_reporter.strip()) == session_key(session_id)):
        # The worker reported before this bind wrote the card, so the card's
        # reporter IS this Session. The host would blank worker == reporter:
        # keep a different reporter instead of giving up the binding.
        candidates = [(before or {}).get("reporterSessionId"), commander]
        fallback = next((item.strip() for item in candidates
                         if isinstance(item, str) and item.strip() != ""
                         and session_key(item.strip()) != session_key(session_id)), None)
        if fallback is not None:
            probe["reporterSessionId"] = fallback
            rejected = worker_bind_rejection(session_id, probe, commander=commander)
            if rejected is None:
                reporter = fallback
    bound_now = False
    if rejected is not None:
        # Nothing to write: report the reason and keep whatever the card had.
        if info is not None:
            info["workerRejected"] = rejected
            info["workerBound"] = False
            info["workerSessionId"] = (before or {}).get("workerSessionId") or ""
        return (task if existing is not None else {"id": task_id}), before, []

    def bind_worker():
        """Write the binding; the legality probe already passed."""
        task["workerSessionId"] = session_id

    if existing is None:
        task["title"] = clean_title or task_id
        task["workspace"] = workspace or ""
        task["acceptance"] = {"passed": 0, "failed": 0}
        task["round"] = 1
        task["source"] = SPAWN_CARD_SOURCE
        task["status"] = "running"
        if isinstance(reporter, str) and reporter.strip() != "":
            task["reporterSessionId"] = reporter.strip()
        bind_worker()
        bound_now = True
        task["updatedAt"] = now_iso
    elif in_flight:
        # A report (or the same Session's earlier bind) landed first: keep its
        # status and lifecycle marks, only fill a binding nobody wrote yet.
        if not isinstance(task.get("reporterSessionId"), str) or task.get("reporterSessionId") == "":
            if isinstance(reporter, str) and reporter.strip() != "":
                task["reporterSessionId"] = reporter.strip()
                task["updatedAt"] = now_iso
        # A report that landed while we were spawning may be OUR worker's (same
        # round). Then the card still names the PREVIOUS worker: take the new one
        # and keep the report's status/note/marks. A card pushed past our round
        # by another writer keeps its foreign worker.
        try:
            card_round = int(task.get("round") or 0)
        except (TypeError, ValueError):
            card_round = 0
        same_round = (isinstance(target_round, int) and target_round > 0
                      and card_round == target_round)
        is_retry = (isinstance(retry_of, str) and retry_of.strip() != ""
                    and session_key(retry_of.strip()) == session_key(session_id))
        recorded = (retry_previous_worker.strip()
                    if isinstance(retry_previous_worker, str) else "")
        still_pre_spawn_worker = (bool(recorded)
                                  and session_key(recorded) == session_key(previous_worker))
        # Did a report already OPEN a round after this attempt began? Then the
        # round the attempt promised exists and must keep its status/marks.
        started = before.get("roundStartedAt")
        round_opened_after_start = (
            isinstance(started, str) and isinstance(spawn_started_at, str)
            and started.endswith("Z") and spawn_started_at.endswith("Z")
            and started > spawn_started_at)
        # Which round this bind opens, if any. A resumed attempt that never
        # reached the round it promised must open it NOW: its clause already
        # told the worker to report `--round N+1` (review R2-2). A reservation
        # written before `targetRound` existed falls back to the next round, but
        # only when the card has not opened one since the attempt started.
        opens_round = None
        if isinstance(target_round, int) and target_round > 0:
            if target_round == card_round + 1:
                opens_round = target_round
        elif is_retry and card_round > 0 and not round_opened_after_start:
            opens_round = card_round + 1
        # A RETRY of the same reserved Session runs when the first attempt could
        # not finish. Only rebind when the card still names the worker recorded
        # BEFORE that first attempt: a card another writer rebound meanwhile, or
        # one pushed past this attempt's round, keeps its foreign worker.
        if is_retry:
            should_rebind = (still_pre_spawn_worker
                             and (not isinstance(target_round, int)
                                  or target_round >= card_round))
        else:
            # A fresh spawn may only replace the worker it saw BEFORE the
            # attempt. Two overlapping spawns both compute the same target round;
            # the first one binds its Session, and without this guard the second
            # one (same_round) would steal the card from a worker that is still
            # running (review R4-2). A card another writer rebound keeps its
            # worker, exactly like the retry branch above.
            should_rebind = same_round and still_pre_spawn_worker
        if (should_rebind and previous_worker != ""
                and session_key(previous_worker) != session_key(session_id)):
            task["workerSessionId"] = session_id
            if opens_round is not None:
                # The attempt promised a NEW round: give it the same reset the
                # re-spawn branch below applies, or the worker's `--round N+1`
                # report would land on a card still showing the previous round.
                clear_stale_card_marks(task)
                task["status"] = "running"
                task["round"] = opens_round
                task["roundStartedAt"] = now_iso
                task.pop("waiting_on", None)
            elif not isinstance(task.get("roundStartedAt"), str):
                task["roundStartedAt"] = now_iso
            # Same ownership marker the fill-missing branch writes: the 200-card
            # cap must not evict a card this spawn just rebound.
            if not isinstance(task.get("source"), str) or task.get("source") == "":
                task["source"] = SPAWN_CARD_SOURCE
            bound_now = True
            task["updatedAt"] = now_iso
        elif previous_worker == "" and not task.get("workerSessionId"):
            # An UNBOUND card has no pre-spawn worker to compare, so it lands
            # here. The round the attempt promised must still be opened: the
            # injected clause already told the worker to report `--round N+1`
            # (review R3-2). Writing only the worker left the card on the old
            # round with its old status, and a worker that reports through chat
            # (or with --no-report-clause) never repaired it. The one exception
            # is a report that landed AFTER this attempt started: that report is
            # newer than the promise, so its status/round wins (same rule as the
            # in-flight rebind path above).
            bind_worker()
            bound_now = True
            if opens_round is not None and not report_landed_after_start:
                clear_stale_card_marks(task)
                task["status"] = "running"
                task["round"] = opens_round
                task["roundStartedAt"] = now_iso
                task.pop("waiting_on", None)
            elif same_round and not isinstance(task.get("roundStartedAt"), str):
                task["roundStartedAt"] = now_iso
        if bound_now:
            # The card may name this Session as its reporter (it reported before
            # we wrote the card); move the reporter aside so the host keeps the
            # binding we just wrote.
            current_reporter = task.get("reporterSessionId")
            if (isinstance(reporter, str) and reporter.strip() != ""
                    and session_key(reporter.strip()) != session_key(session_id)
                    and isinstance(current_reporter, str)
                    and current_reporter.strip() != ""
                    and session_key(current_reporter.strip()) == session_key(session_id)):
                task["reporterSessionId"] = reporter.strip()
            # A report that landed during the spawn may have built the card
            # without any fleetd marker; without one, a later parse pass at the
            # 200-card cap would evict the card this bind just filled.
            if not isinstance(task.get("source"), str) or task.get("source") == "":
                task["source"] = SPAWN_CARD_SOURCE
            task["updatedAt"] = now_iso
    else:
        if clean_title != "":
            task["title"] = clean_title
        if isinstance(workspace, str) and workspace.strip() != "":
            task["workspace"] = workspace
        if not (isinstance(task.get("reporterSessionId"), str)
                and task["reporterSessionId"].strip()):
            if isinstance(reporter, str) and reporter.strip() != "":
                task["reporterSessionId"] = reporter.strip()
        # The rejected case returned above, so this branch only runs for a
        # binding the host will keep.
        clear_stale_card_marks(task)
        task["status"] = "running"
        # A re-spawn opens a NEW round. The commander wake-up is deduped on
        # `taskId:round`; the injected clause now names this round, and keeping
        # the old one would still let a late report reuse a `sent` key.
        try:
            previous_round = int(before.get("round") or 0)
        except (TypeError, ValueError):
            previous_round = 0
        task["round"] = previous_round + 1
        # `waiting_on` is routing state for the PREVIOUS round: a card that was
        # waiting on the user would otherwise be classified as ask_user while a
        # fresh worker is running. The in-flight branch keeps it.
        task.pop("waiting_on", None)
        # Lets the parser tell a round-less block from the previous round apart.
        task["roundStartedAt"] = now_iso
        bind_worker()
        bound_now = True
        # A rebound chat card becomes fleetd-written: the 200-card cap must not
        # evict a card this tool just bound. `fleetd-report` stays authoritative
        # (a report card keeps its marker), so chat reports are unaffected here.
        if not isinstance(task.get("source"), str) or task.get("source") == "":
            task["source"] = SPAWN_CARD_SOURCE
        task["updatedAt"] = now_iso
    if info is not None:
        info["workerRejected"] = rejected
        info["workerBound"] = bound_now
        info["workerSessionId"] = task.get("workerSessionId") or ""
    changed = sorted(key for key in set(before or {}) | set(task)
                     if (before or {}).get(key) != task.get(key))
    return task, before, changed


def bind_spawn_card(task_id, session_id, title=None, workspace=None, reporter=None,
                    lock_timeout=None, spawn_started_at=None, retry_of=None,
                    target_round=None, retry_previous_worker=None):
    """Read-modify-write the spawn card under `state.lock`; returns a result dict.

    `reporter` defaults to `$DSH_SESSION_ID` (the console that ran `spawn`) and
    falls back to `state.commanderSessionId` when the host injected no id
    (T379: the spawner, not necessarily the commander, is the reporter).
    `spawn_started_at` is the ISO timestamp taken when `spawn` began:
    a card updated after it (or already naming this Session) is treated as a
    report that landed while the host was prompting the worker, so the bind does
    not reset it. A card write failure must not turn a created Session into a
    failed spawn: the caller warns and exits 0, and the alias stays addressable.

    After a successful write the card is re-anchored in `report-authority.json`.
    The host's state POST may drop `source`; without the anchor a re-spawned
    `report` card would lose its "fleetd owns this card" proof (`reportedAt`
    must equal `updatedAt`), and a later chat block could overwrite the new
    round. The anchor is the card's OWN `updatedAt`, not `now_iso`: the in-flight
    path can legitimately keep the previous timestamp (a report already landed),
    and anchoring at `now_iso` would leave the ledger describing no card.
    """
    task_id = normalize_task_id(task_id)
    timeout = report_lock_timeout() if lock_timeout is None else max(0.05, float(lock_timeout))
    with file_lock(state_lock_path(), timeout=timeout):
        for attempt in range(1, REPORT_WRITE_ATTEMPTS + 1):
            raw_before = _read_state_bytes()
            state = _decode_state(raw_before)
            now_iso = iso_now()
            warnings = []
            info = {}
            commander = state.get("commanderSessionId")
            resolved_reporter = reporter
            if resolved_reporter is None:
                # T379: the spawning session first, the commander as fallback.
                resolved_reporter = default_reporter(commander)
            task, before, changed = spawn_card_update(
                state, task_id, session_id, title=title, workspace=workspace,
                reporter=resolved_reporter, now_iso=now_iso,
                authority_entry=load_report_authority().get(task_id),
                spawn_started_at=spawn_started_at, commander=commander, info=info,
                retry_of=retry_of, target_round=target_round,
                retry_previous_worker=retry_previous_worker,
            )
            result = {
                "ok": True,
                "taskId": task["id"],
                # A rejected binding returns changed=[] without writing a card.
                "created": before is None and bool(changed),
                "changed": changed,
                "before": before,
                "task": task,
                "stateFile": state_path(),
                "warnings": warnings,
                "attempts": attempt,
                "written": False,
                "workerRejected": info.get("workerRejected"),
                "workerBound": bool(info.get("workerBound")),
                "workerSessionId": info.get("workerSessionId") or "",
            }

            # Ownership is decided on the OLD card: after this write the card's
            # updatedAt no longer matches the old ledger, so asking the NEW card
            # would answer "not report-owned" precisely when it WAS.
            old_entry = load_report_authority().get(task_id)
            was_report_owned = (before is not None
                                and (before.get("source") == "fleetd-report"
                                     or report_authority_covers(old_entry, before)))

            def reanchor():
                """Re-point the ledger at the card, only if it was report-owned.

                A fresh spawn card must NOT gain report authority here: that would
                make parse-reports skip it before any report exists (notably in
                --no-report-clause mode). A report card being re-spawned keeps its
                proof even after the host drops `source`.
                """
                if not was_report_owned:
                    return
                remember_report_authority(task_id, task.get("updatedAt") or now_iso,
                                          state["tasks"], warnings, task)

            if not changed:
                # The card already carries everything this bind would write.
                reanchor()
                return result
            _replace_task_in_state(state, task, now_iso)
            if _write_state_atomic(state, guard_raw=raw_before):
                result["written"] = True
                reanchor()
                return result
        raise FleetdError("state.json kept changing; gave up after %d attempts"
                          % REPORT_WRITE_ATTEMPTS)


# ---------------------------------------------------------------------------
# `backfill-worker`: bind historical cards that predate the spawn fix
#
# Data source is targets.json (`alias -> sessionId`) plus state.json. Matching
# is deliberately conservative: the card title must equal an alias, or equal it
# after normalization (case / spaces / punctuation). No fuzzy, id-based or
# prefix matching: a wrong binding is worse than an unbound card, because the
# board would open a conversation that never worked on the task.
# ---------------------------------------------------------------------------


def normalize_worker_match_key(value):
    """Key for the loose title<->alias match: NFKC + casefold + no space/punct."""
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"[\s\W_]+", "", text)


def worker_alias_index(targets):
    """Build (exact, normalized) alias -> Session maps from targets.json."""
    exact, normalized = {}, {}
    if not isinstance(targets, dict):
        return exact, normalized
    for alias, session_id in targets.items():
        if not isinstance(alias, str) or not isinstance(session_id, str):
            continue
        if alias.strip() == "" or session_id.strip() == "":
            continue
        exact[alias] = session_id
        key = normalize_worker_match_key(alias)
        if key == "":
            continue
        normalized.setdefault(key, []).append((alias, session_id))
    return exact, normalized


def match_worker_alias(title, exact, normalized):
    """Return (alias, session_id, kind:'exact'|'normalized', None) or (None, None, None, reason)."""
    title = title if isinstance(title, str) else ""
    if title in exact:
        return title, exact[title], "exact", None
    key = normalize_worker_match_key(title)
    if key == "":
        return None, None, None, "empty-title"
    candidates = normalized.get(key) or []
    # `session-abc` and `abc` are the same Session; only distinct Sessions make
    # the match ambiguous, otherwise one alias spelling would block the bind.
    if len({session_key(str(session_id)) for _alias, session_id in candidates}) > 1:
        return None, None, None, "ambiguous-alias"
    if candidates:
        alias, session_id = candidates[0]
        return alias, session_id, "normalized", None
    return None, None, None, "no-alias-match"


def worker_bind_rejection(session_id, task, commander=None, index=None):
    """Why this Session must not become the card's worker (None = bindable).

    Mirrors the host/client rule (`sanitizeTaskBindings`): a binding that names
    the commander, the card's own reporter, or a Session that has no directory is
    blanked on the next state round-trip. Refusing the write keeps the dry-run
    honest instead of reporting a fill that would vanish.
    """
    if not isinstance(session_id, str) or session_id.strip() == "":
        return "empty-session"
    key = session_key(session_id.strip())
    reporter = task.get("reporterSessionId") if isinstance(task, dict) else None
    if isinstance(commander, str) and commander.strip() != "" and key == session_key(commander.strip()):
        return "worker-is-commander"
    if isinstance(reporter, str) and reporter.strip() != "" and key == session_key(reporter.strip()):
        return "worker-is-reporter"
    if index is not None and key not in index:
        return "session-missing"
    return None


def plan_worker_backfill(tasks, targets, index=None, commander=None):
    """Pure plan: which unbound cards match an alias, and why the others do not.

    Only empty `workerSessionId` cards are candidates: an existing binding is
    never overwritten, not even when the title matches another alias. When the
    sessions tree could not be scanned (`index is None`) nothing is a candidate:
    without the directory list no id can be proven to name a real Session.
    """
    exact, normalized = worker_alias_index(targets)
    plan = {"matched": [], "skipped": [], "alreadyBound": 0, "unbound": 0}
    for task in tasks:
        if not isinstance(task, dict):
            continue
        task_id = str(task.get("id") or "")
        worker = task.get("workerSessionId")
        worker = worker.strip() if isinstance(worker, str) else ""
        if worker != "":
            plan["alreadyBound"] += 1
            continue
        plan["unbound"] += 1
        title = task.get("title") if isinstance(task.get("title"), str) else ""
        if index is None:
            # Refuse rather than guess: the host's sanitizeTaskBindings is also
            # blind here, so a wrong binding written now would survive.
            plan["skipped"].append({"taskId": task_id, "title": title, "alias": None,
                                    "sessionId": None, "match": None,
                                    "reason": "session-index-unavailable"})
            continue
        alias, session_id, kind, reason = match_worker_alias(title, exact, normalized)
        entry = {"taskId": task_id, "title": title, "alias": alias,
                 "sessionId": session_id, "match": kind}
        if session_id is None:
            entry["reason"] = reason
            plan["skipped"].append(entry)
            continue
        rejection = worker_bind_rejection(session_id, task, commander=commander, index=index)
        if rejection is not None:
            entry["reason"] = rejection
            plan["skipped"].append(entry)
            continue
        canonical = index.get(session_key(session_id.strip())) if index is not None else None
        entry["workerSessionId"] = canonical or session_id.strip()
        plan["matched"].append(entry)
    return plan


def load_targets_strict():
    """`load_targets()` for writers: malformed JSON is an environment error, not a traceback.

    `load_targets` deliberately returns {} on OSError so read-only callers keep
    working; a `backfill-worker --apply` must not plan against a half-read alias
    table, so this variant raises `FleetdError` with the path and a hint.
    """
    try:
        with open(TARGETS_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    except OSError as error:
        raise FleetdError("cannot read %s: %s" % (TARGETS_FILE, error))
    except ValueError as error:
        raise FleetdError("%s is not valid JSON (%s); fix or restore it, then retry"
                          % (TARGETS_FILE, error))
    if not isinstance(data, dict):
        raise FleetdError("%s must contain a JSON object mapping alias -> session id"
                          % TARGETS_FILE)
    return data


def run_worker_backfill(targets, dry_run=True, lock_timeout=None):
    """Plan and (unless `dry_run`) fill empty worker bindings; returns counts.

    The whole read-modify-write happens under `state.lock` with the same
    optimistic guard as the other state writers, so a card a worker bound while
    the plan was computed is re-read as "already bound" instead of overwritten.

    The alias table is re-read INSIDE the lock and the fresh copy wins: `spawn`/
    `register` rewrite `targets.json` under `targets.lock` without touching
    `state.lock`, so a snapshot taken before the lock could bind a card to a
    Session the operator has already re-pointed. `targetsSnapshotUsed` records
    whether the caller's snapshot was stale.
    """
    timeout = report_lock_timeout() if lock_timeout is None else max(0.05, float(lock_timeout))
    # Hold the alias lock across read -> plan -> state write: `register`/`spawn`
    # only take this lock, so re-reading inside `state.lock` alone still lets a
    # concurrent re-point slip in. spawn never holds both at once (no deadlock).
    with file_lock(TARGETS_FILE + ".lock", timeout=timeout), \
            file_lock(state_lock_path(), timeout=timeout):
        for attempt in range(1, REPORT_WRITE_ATTEMPTS + 1):
            raw_before = _read_state_bytes()
            state = _decode_state(raw_before)
            tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
            index = session_dir_index()
            fresh_targets = load_targets_strict()
            stale_snapshot = isinstance(targets, dict) and fresh_targets != targets
            plan = plan_worker_backfill(
                tasks, fresh_targets, index=index, commander=state.get("commanderSessionId"))
            cards = sum(1 for task in tasks if isinstance(task, dict))
            result = {
                "ok": index is not None,
                "dryRun": bool(dry_run),
                "stateFile": state_path(),
                "targetsFile": TARGETS_FILE,
                "targetsSnapshotUsed": "fresh" if stale_snapshot else "caller",
                "sessionsScanned": index is not None,
                "refused": None if index is not None else "session-index-unavailable",
                "before": {"cards": cards, "bound": plan["alreadyBound"],
                           "unbound": plan["unbound"]},
                "matched": plan["matched"],
                "skipped": plan["skipped"],
                "applied": 0,
                "attempts": attempt,
            }
            result["after"] = dict(result["before"])
            if dry_run or not plan["matched"]:
                return result
            wanted = {entry["taskId"].upper(): entry["workerSessionId"]
                      for entry in plan["matched"]}
            now_iso = iso_now()
            applied = 0
            for task in tasks:
                if not isinstance(task, dict):
                    continue
                worker = task.get("workerSessionId")
                if isinstance(worker, str) and worker.strip() != "":
                    continue
                replacement = wanted.get(str(task.get("id") or "").upper())
                if replacement is None:
                    continue
                task["workerSessionId"] = replacement
                if not isinstance(task.get("source"), str) or task.get("source") == "":
                    task["source"] = SPAWN_CARD_SOURCE
                applied += 1
            result["applied"] = applied
            result["after"] = {"cards": cards,
                               "bound": plan["alreadyBound"] + applied,
                               "unbound": plan["unbound"] - applied}
            if applied == 0:
                return result
            state["version"] = 2
            state["tasks"] = tasks
            state["updatedAt"] = now_iso
            if _write_state_atomic(state, guard_raw=raw_before):
                result["written"] = True
                return result
            # A lock-unaware writer changed state.json between read and rename:
            # plan again on the fresh content so nothing is double-applied.
        raise FleetdError("state.json kept changing; gave up after %d attempts"
                          % REPORT_WRITE_ATTEMPTS)


def command_backfill_worker(args):
    """Exit codes: 0 planned/applied; 3 state, lock or unreadable-sessions failure."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    try:
        targets = load_targets_strict()
        result = run_worker_backfill(targets, dry_run=not getattr(args, "apply", False))
    except (FleetdError, OSError) as error:
        print("backfill-worker: %s" % error, file=sys.stderr)
        return 3
    if getattr(args, "json", False):
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("state:   %s" % result["stateFile"])
        print("targets: %s (%d aliases, %s)"
              % (result["targetsFile"], len(worker_alias_index(targets)[0]),
                 "re-read under the state lock" if result.get("targetsSnapshotUsed") == "fresh"
                 else "caller snapshot"))
        print("sessions: %s" % ("scanned" if result["sessionsScanned"]
                               else "UNAVAILABLE (%s)" % SESSIONS))
        print("before:  %d cards, bound=%d unbound=%d"
              % (result["before"]["cards"], result["before"]["bound"],
                 result["before"]["unbound"]))
        print("matched: %d" % len(result["matched"]))
        for entry in result["matched"]:
            print("  %-6s -> %-22s %s  (%s)"
                  % (entry["taskId"], entry["alias"], entry["workerSessionId"], entry["match"]))
        print("skipped: %d" % len(result["skipped"]))
        for entry in result["skipped"]:
            title = entry.get("title") or ""
            if len(title) > 48:
                title = title[:45] + "..."
            print("  %-6s %-26s title=%s" % (entry["taskId"], entry["reason"], title))
        if result["dryRun"]:
            print("dry-run: 将回填 %d 张卡（未写 state.json）；确认后加 --apply"
                  % len(result["matched"]))
        else:
            print("applied: %d" % result["applied"])
            print("after:   bound=%d unbound=%d"
                  % (result["after"]["bound"], result["after"]["unbound"]))
    if not result["sessionsScanned"]:
        print("backfill-worker: cannot scan %s; refusing to change state.json" % SESSIONS,
              file=sys.stderr)
        return 3
    return 0



# ---------------------------------------------------------------------------
# Report parser (ported 1:1 from packages/fleetcord/src/index.ts)
#
# Semantics that must stay byte-compatible with the host implementation:
#   heading  `**汇报 · T01 标题** · `状态` · 时间`
#   fields   **结论** / **验收** / **证据** / **下一步** / **会话**, tolerating
#            `- `, `* `, `• ` and `1. ` / `1) ` list markers.
#   status   待拍板/需决策 → needs_decision; 失败/无法通过/中断 → failed;
#            已暂停/暂停 → paused; 未通过/返工 (negations stripped) → rework;
#            failed count > 0 → verifying; 通过/已交付/完成 → passed;
#            otherwise running.
#   counts   "N 项通过 / M 项未过" wins, else ✅✔✓ and ❌✖✗× symbol counts.
#   round    only 证据 (or 验收) may name it — 下一步 often names the NEXT round.
#   worker   only an explicit 会话 line, `session-…` or a bare subagent UUID.
#   reporter the session whose log emitted the block; never a worker guess.
# ---------------------------------------------------------------------------

HEADING_RE = re.compile(r"^\s*\*\*汇报\s*·\s*([A-Za-z]+-?\d+)\s+([^*]+?)\*\*(.*)$")
FIELD_MARKER_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s*")
BACKTICK_RE = re.compile(r"`([^`]*)`")
PASSED_COUNT_RE = re.compile(r"(\d+)\s*项通过")
FAILED_COUNT_RE = re.compile(r"(\d+)\s*项未过")
PASSED_SYMBOLS_RE = re.compile(r"[✅✔✓]")
FAILED_SYMBOLS_RE = re.compile(r"[❌✖✗×]")
ROUND_RE = re.compile(r"第\s*(\d+)\s*轮")
WORKER_RE = re.compile(
    r"session-[0-9A-Za-z_-]+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)
DECISION_RE = re.compile(r"待拍板|需.*决策|待决策|需要决策|需.*拍板|需.*决定")
# An explicit "blocked" status is actionable even when the report also names a
# failed attempt: the commander must unblock, not accept a failure.
BLOCKED_RE = re.compile(r"阻塞|卡住|卡死")
FAILED_RE = re.compile(r"失败|无法完成|已放弃|中断|无法通过|未能通过|没有通过|不能通过")
# An explicit pause outranks a rework/mismatch word: the operator stopped it.
PAUSED_RE = re.compile(r"已暂停|暂停")
REWORK_RE = re.compile(r"未通过|未完成|不通过|返工")
PASSED_RE = re.compile(r"通过|已交付|完成")
NEGATED_DECISION_RE = re.compile(r"(?:无需|无须|不需|不用|不必|不需要)(?:你)?(?:决策|拍板|决定)")
# Allows a long insertion inside one clause, but stops at punctuation, contrast
# words and decision keywords (same character class as the host regex).
NEGATED_REWORK_RE = re.compile(r"(?:无需|无须|不需|不用|不必|不需要)[^，。；;、\n但然却决拍定]*返工")


def report_field(lines, label):
    """First line that starts with `**label**`, list markers tolerated."""
    needle = "**" + label + "**"
    for line in lines:
        stripped = FIELD_MARKER_RE.sub("", line, count=1)
        if not stripped.startswith(needle):
            continue
        return re.sub(r"^[：:]\s*", "", stripped[len(needle):]).strip()
    return None


def report_status(status_text, failed):
    text = status_text or ""
    if DECISION_RE.search(NEGATED_DECISION_RE.sub("", text)):
        return "needs_decision"
    if BLOCKED_RE.search(text):
        return "blocked"
    if FAILED_RE.search(text):
        return "failed"
    if PAUSED_RE.search(text):
        return "paused"
    if REWORK_RE.search(NEGATED_REWORK_RE.sub("", text)):
        return "rework"
    if failed > 0:
        return "verifying"
    if PASSED_RE.search(text):
        return "passed"
    # Unknown status word: stay neutral rather than claiming success.
    return "running"


def parse_reports(text):
    """Parse every complete fixed-format report block in one assistant message."""
    if "汇报" not in text:
        return []
    reports = []
    current = None

    def flush():
        nonlocal current
        if current is None:
            return
        heading, body = current
        current = None
        task_id, raw_title, header_rest = heading.group(1), heading.group(2), heading.group(3)
        acceptance_text = report_field(body, "验收")
        conclusion = report_field(body, "结论")
        next_step = report_field(body, "下一步")
        # Complete with a verdict line, or with both conclusion and next step.
        # Truncated blocks and casual mentions stay plain chat.
        if acceptance_text is None and (conclusion is None or next_step is None):
            return
        status_match = BACKTICK_RE.search(header_rest)
        acceptance = acceptance_text or ""
        passed_match = PASSED_COUNT_RE.search(acceptance)
        failed_match = FAILED_COUNT_RE.search(acceptance)
        passed = int(passed_match.group(1)) if passed_match else len(PASSED_SYMBOLS_RE.findall(acceptance))
        failed = int(failed_match.group(1)) if failed_match else len(FAILED_SYMBOLS_RE.findall(acceptance))
        evidence = report_field(body, "证据") or ""
        round_match = ROUND_RE.search(evidence + " " + acceptance)
        session_text = report_field(body, "会话") or ""
        worker_match = WORKER_RE.search(session_text)
        reports.append({
            "taskId": task_id.upper(),
            "title": raw_title.strip().replace("`", ""),
            "status": report_status(status_match.group(1) if status_match else None, failed),
            "round": int(round_match.group(1)) if round_match else None,
            "workerSessionId": worker_match.group(0) if worker_match else None,
            "conclusion": report_field(body, "结论") or "",
            "nextStep": report_field(body, "下一步") or "",
            "acceptance": {"passed": passed, "failed": failed},
        })

    for line in re.split(r"\r?\n", text):
        heading = HEADING_RE.match(line)
        if heading is not None:
            flush()
            current = (heading, [])
            continue
        if current is not None:
            current[1].append(line)
    flush()
    return reports


def assistant_message_text(event):
    """Model-facing text of an `assistant/message` event (None for other types)."""
    if not isinstance(event, dict) or event.get("type") != "assistant/message":
        return None
    data = event.get("data")
    if not isinstance(data, dict):
        return None
    message = data.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if not isinstance(content, list):
        return None
    parts = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
    return "\n".join(parts) if parts else None


def report_reporter_for(worker, emitter, existing):
    """Reporter to store on the card so `worker` survives the host sanitizer.

    A report emitted BY the bound worker (or `report --reporter <worker>`) would
    otherwise carry `worker == reporter`, which both this tool's `valid_worker`
    and the host's `sanitizeTaskBindings` blank — silently dropping the binding
    and, with it, the commander wake-up. When the report did not explicitly
    rebind the worker, keep the card's previous reporter instead.
    """
    if not isinstance(worker, str) or worker.strip() == "":
        return emitter
    # NOTE: an explicit 会话 line naming the emitting session is still
    # worker == reporter; the host would blank it, so keep the previous reporter.

    if not isinstance(emitter, str) or emitter.strip() == "":
        return emitter
    if session_key(worker) != session_key(emitter):
        return emitter
    previous = existing.get("reporterSessionId") if isinstance(existing, dict) else None
    if (isinstance(previous, str) and previous.strip() != ""
            and session_key(previous.strip()) != session_key(worker)):
        return previous.strip()
    return emitter


def clamp_round(value, existing):
    """Rounds are monotonic: a stale block must not move a card backwards."""
    try:
        parsed = int(value) if value is not None else None
    except (TypeError, ValueError):
        parsed = None
    try:
        current = int(existing.get("round") or 0) if isinstance(existing, dict) else 0
    except (TypeError, ValueError):
        current = 0
    if parsed is None:
        return current if current > 0 else 1
    if parsed < 1:
        return max(1, current)
    return max(parsed, current)


def upsert_reports(tasks, reports, session_id, now_iso, event_seq=None, index=None, stats=None,
                   respect_reported=True, authority=None):
    """Upsert parsed reports into the task table (host-compatible semantics).

    Cards written by `fleetd report` are the authority for that task: a legacy
    chat block must not overwrite them. The rule matches either the task's
    `source="fleetd-report"` field or the sidecar-owned `report-authority.json`
    ledger (the host's state POST drops unknown task fields, so `source` alone
    is not durable). The skip count lands in `stats["skipped_report_source"]`
    so the watch log shows the migration state (`skipped_report_source=<n>`).
    """
    by_id = {}
    index = session_dir_index() if index is None else index
    if not respect_reported:
        authority = {}
    elif authority is None:
        # Callers that apply several events under one state lock pass the ledger
        # once (`apply_report_events`); tests and one-off calls load it here.
        authority = load_report_authority()
    for task in tasks:
        if isinstance(task, dict) and isinstance(task.get("id"), str):
            by_id[task["id"]] = task
    for report in reports:
        task_id = report["taskId"]
        existing = by_id.get(task_id)
        # Only an EXPLICIT `report` blocks a chat block here. spawn-bound cards
        # stay chat-reportable (that is often their only summary); the 200-card
        # cap below protects both kinds via `fleetd_owned_task`.
        if respect_reported and existing is not None and report_owned_task(existing, authority):
            if stats is not None:
                stats["skipped_report_source"] = stats.get("skipped_report_source", 0) + 1
            continue
        previous_seq = None
        if existing is not None:
            seq_map_existing = existing.get("lastEventSeqBySession")
            if isinstance(seq_map_existing, dict):
                previous_seq = seq_map_existing.get(session_id)
        # Seq only orders events within one session; equal seq is not stale.
        if previous_seq is not None and event_seq is not None and event_seq < previous_seq:
            continue
        seq_map = {}
        if existing is not None and isinstance(existing.get("lastEventSeqBySession"), dict):
            seq_map = dict(existing["lastEventSeqBySession"])
        if event_seq is not None:
            seq_map[session_id] = event_seq
        # A block for an OLDER round belongs to the previous worker: applying it
        # would let it complete or rebind a round the operator just re-spawned.
        # Quarantine it instead of clamping-and-applying.
        parsed_round = report.get("round")
        current_round = 0
        if isinstance(existing, dict):
            try:
                current_round = int(existing.get("round") or 0)
            except (TypeError, ValueError):
                current_round = 0
        round_started = existing.get("roundStartedAt") if isinstance(existing, dict) else None
        stale_by_round = (parsed_round is not None and current_round > 0
                          and int(parsed_round) < current_round)
        # A block with NO round that predates the round start belongs to the
        # previous worker just as well: the spawn stamped when its round opened.
        stale_by_time = (parsed_round is None and isinstance(round_started, str)
                         and round_started.endswith("Z") and isinstance(now_iso, str)
                         and now_iso.endswith("Z") and now_iso < round_started)
        # Generation guard: once a round is open with a bound worker, only that
        # worker's blocks belong to it. A round-less block from any other session
        # is the previous worker finishing late (its event time is necessarily
        # AFTER roundStartedAt, so time alone cannot tell).
        stale_by_worker = False
        card_worker = existing.get("workerSessionId") if isinstance(existing, dict) else ""
        if (parsed_round is None and isinstance(round_started, str)
                and isinstance(card_worker, str) and card_worker.strip() != ""
                and session_key(session_id) != session_key(card_worker.strip())):
            explicit_worker = report.get("workerSessionId")
            if not (isinstance(explicit_worker, str) and explicit_worker.strip() != ""
                    and session_key(explicit_worker.strip()) == session_key(card_worker.strip())):
                stale_by_worker = True
        if stale_by_round or stale_by_time or stale_by_worker:
            if stats is not None:
                stats["skipped_stale_round"] = stats.get("skipped_stale_round", 0) + 1
            continue
        # Rounds are monotonic here too: a stale chat block (a copied 第 N 轮)
        # must not move a fresh spawn card backwards and reuse a sent wake key.
        round_value = clamp_round(report.get("round"), existing)
        worker = (
            report.get("workerSessionId")
            or (existing.get("workerSessionId") if existing is not None else "")
            or ""
        )
        # The report's 会话 line is the only authority, but a wrong/deleted id
        # must not become a dead jump target: blank it here, and the state-level
        # sanitize pass below covers ids already stored by older writers.
        reporter_for_card = report_reporter_for(worker, session_id, existing)
        if index is not None:
            if not valid_worker(worker, reporter=reporter_for_card, index=index):
                worker = ""
            else:
                # Store the spelling the session snapshot actually uses.
                worker = index.get(session_key(worker)) or worker
        # Rebuild from the EXISTING card and overwrite only the fields a chat
        # block owns (the same set `report_task_update` writes for an explicit
        # report). Rebuilding from a fixed dict used to drop everything else:
        # review evidence (R3-3), archivedAt/userConfirmedAt, owner/next_action,
        # objects, lastBeat* (R4-1). A chat block is a summary, not a lifecycle
        # event, so the round-scoped marks stay untouched here; only `report`,
        # archive/restore and gc change them.
        task = dict(existing) if isinstance(existing, dict) else {}
        task.update({
            "id": task_id,
            "title": report["title"],
            "workspace": (existing.get("workspace") if existing is not None else "") or "",
            # A report's emitter is normally the commander; only an explicit
            # 会话 field (or a previous binding) sets the worker.
            "workerSessionId": worker,
            "reporterSessionId": reporter_for_card,
            "status": report["status"],
            "round": round_value,
            "updatedAt": now_iso,
            "acceptance": dict(report["acceptance"]),
        })
        if seq_map:
            task["lastEventSeqBySession"] = seq_map
        # Keep the fleetd ownership marker: a chat summary updates the card, but
        # it must not erase "fleetd wrote this" (the 200-card cap protects it, and
        # a spawn card stays chat-reportable because report_owned_task only counts
        # explicit reports).
        # `--overwrite-reported` deliberately restores the legacy writer: that
        # pass owns the card again, so the report marker must vanish (otherwise
        # the next normal scan would keep skipping the card).
        existing_source = existing.get("source") if isinstance(existing, dict) else None
        # The round start is the only way to tell a round-less block from the
        # PREVIOUS round apart; a rebuild must not drop it.
        if isinstance(existing, dict) and isinstance(existing.get("roundStartedAt"), str):
            task["roundStartedAt"] = existing["roundStartedAt"]
        if current_round > 0 and round_value > current_round:
            # A chat block that opens a new round starts it now.
            task["roundStartedAt"] = now_iso
        if respect_reported and isinstance(existing_source, str) and existing_source in (
                "fleetd-report", SPAWN_CARD_SOURCE):
            task["source"] = existing_source
        else:
            # `--overwrite-reported` owns the card again, and a foreign/absent
            # marker must not survive a rebuild either.
            task.pop("source", None)
        by_id[task_id] = task
    ordered = sorted(by_id.values(), key=lambda item: str(item.get("id", "")))
    if not respect_reported:
        # `--overwrite-reported` restores the legacy writer: the parser owns the
        # whole table again, so the pre-existing 200-card cap applies unchanged.
        return ordered[:200]
    # `fleetd report` is the authority for a card, so the cap only counts
    # chat-parsed cards and never evicts a report-owned one. Before this, a full
    # table plus one new report card lost the report card on the next parser pass
    # (the slice ran over the sorted union of both kinds).
    report_owned = []
    parsed = []
    for task in ordered:
        (report_owned if fleetd_owned_task(task, authority) else parsed).append(task)
    return sorted(report_owned + parsed[:200], key=lambda item: str(item.get("id", "")))


# ---------------------------------------------------------------------------
# Cross-process locks (advisory OS locks; released automatically on exit)
# ---------------------------------------------------------------------------

try:  # Windows
    import msvcrt
except ImportError:  # pragma: no cover - depends on platform
    msvcrt = None
try:  # POSIX
    import fcntl
except ImportError:  # pragma: no cover - depends on platform
    fcntl = None


@contextlib.contextmanager
def file_lock(path, timeout=10.0):
    """Exclusive advisory lock; raises FleetdError instead of waiting forever.

    Windows uses msvcrt.locking, POSIX uses flock. The lock dies with the
    process, so a crash cannot leave a lock that needs manual cleanup; the file
    itself only carries a human-readable holder line for debugging.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    handle = open(path, "a+b")
    acquired = False
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                if msvcrt is not None:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise FleetdError(
                        "could not acquire %s within %.1fs (another fleetd writer?)" % (path, timeout)
                    )
                time.sleep(0.05)
        try:
            if msvcrt is not None:
                handle.seek(0)
            else:
                handle.seek(0)
            handle.truncate()
            handle.write(("%d %s\n" % (os.getpid(), iso_now())).encode("ascii", "replace"))
            handle.flush()
        except OSError:
            pass  # holder text is diagnostic only
        yield
    finally:
        if acquired:
            try:
                if msvcrt is not None:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


# ---------------------------------------------------------------------------
# State + offsets files
# ---------------------------------------------------------------------------

def iso_now():
    return iso_from_ms(int(time.time() * 1000))


def iso_from_ms(milliseconds):
    """Epoch milliseconds -> JS `Date#toISOString()` shape (UTC, millis)."""
    try:
        milliseconds = int(milliseconds)
        seconds, millis = divmod(milliseconds, 1000)
        stamp = datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc)
        return stamp.strftime("%Y-%m-%dT%H:%M:%S") + ".%03dZ" % millis
    except (TypeError, ValueError, OverflowError, OSError):
        # A malformed log timestamp must not abort the whole scan.
        return "1970-01-01T00:00:00.000Z"


def empty_state():
    return {
        "version": 2,
        "commanderSessionId": None,
        "briefings": {},
        "tasks": [],
        "hiddenSessions": [],
        "updatedAt": iso_now(),
    }


def session_dir_index():
    """One directory pass: {canonical session id: on-disk directory name}.

    Returns None when the sessions tree cannot be scanned completely, so callers
    never mistake an unreadable tree for "every worker was deleted".
    """
    index = {}
    try:
        workspaces = os.scandir(SESSIONS)
    except OSError:
        return None
    with workspaces:
        for workspace in workspaces:
            if not workspace.is_dir():
                continue
            try:
                entries = os.scandir(workspace.path)
            except OSError:
                return None
            with entries:
                for entry in entries:
                    if entry.is_dir():
                        index[session_key(entry.name)] = entry.name
    return index


def session_dir_exists(session_id):
    """Whether a session id has an on-disk Session directory.

    Used by `fleet_state_repair --set-worker` to refuse a typo without loading
    the whole state machine (`valid_worker` additionally rejects the
    reporter/commander, which is not this check's job).
    """
    if not isinstance(session_id, str) or session_id.strip() == "":
        return False
    index = session_dir_index()
    return bool(index is not None and session_key(session_id.strip()) in index)


def valid_worker(worker, reporter=None, commander=None, index=None):
    """A worker binding is valid only when it exists and is not the reporter/commander."""
    index = session_dir_index() if index is None else index
    if index is None or not isinstance(worker, str) or worker == "":
        return False
    key = session_key(worker)
    if key not in index:
        return False
    if reporter is not None and session_key(reporter) == key:
        return False
    if commander is not None and session_key(commander) == key:
        return False
    return True


def sanitize_tasks(tasks, commander=None, index=None):
    """Blank impossible worker bindings and normalize them to the on-disk spelling.

    One directory index per scan keeps this O(tasks) instead of re-globbing the
    sessions tree per task card. Returns True when anything changed.
    """
    index = session_dir_index() if index is None else index
    if index is None:
        return False
    changed = False
    for task in tasks:
        if not isinstance(task, dict):
            continue
        worker = task.get("workerSessionId") or ""
        reporter = task.get("reporterSessionId") or None
        if worker == "":
            continue
        if not valid_worker(worker, reporter, commander, index=index):
            task["workerSessionId"] = ""
            changed = True
            continue
        actual = index.get(session_key(worker))
        if actual is not None and actual != worker:
            task["workerSessionId"] = actual
            changed = True
    return changed


def _read_state_bytes():
    try:
        with open(state_path(), "rb") as handle:
            return handle.read()
    except FileNotFoundError:
        return None


def _decode_state(raw):
    if raw is None or raw.strip() == b"":
        return empty_state()
    try:
        state = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as error:
        raise FleetdError("state.json is not valid JSON: %s" % error)
    if not isinstance(state, dict):
        raise FleetdError("state.json must contain a JSON object")
    if state.get("version") not in (1, 2):
        raise FleetdError("unsupported state.json version: %r" % (state.get("version"),))
    if not isinstance(state.get("tasks"), list):
        state["tasks"] = []
    for key, fallback in (("commanderSessionId", None), ("briefings", {}), ("hiddenSessions", [])):
        state.setdefault(key, fallback)
    return state


def _write_state_atomic(state, guard_raw=None):
    """Write state.json via tmp + rename.

    When `guard_raw` is given, the current file must still equal it at replace
    time; otherwise the write is abandoned (returns False) so the caller can
    re-apply on top of a lock-unaware writer's newer content.
    """
    os.makedirs(HOME, exist_ok=True)
    tmp = state_path() + ".tmp-fleetd-" + str(os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        if _read_state_bytes() != guard_raw:
            return False
        os.replace(tmp, state_path())
        return True
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


def _replace_task_in_state(state, task, now_iso):
    """Put `task` at its id's slot (or append it) and bump the state timestamp.

    Shared by `report` and the spawn binding so both writers keep the table
    id-sorted and version 2; sorting is what makes the JSON diff stable.
    """
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    task_id = str(task.get("id", "")).upper()
    new_tasks = []
    replaced = False
    for item in tasks:
        if (not replaced and isinstance(item, dict)
                and str(item.get("id", "")).upper() == task_id):
            new_tasks.append(task)
            replaced = True
        else:
            new_tasks.append(item)
    if not replaced:
        new_tasks.append(task)
    new_tasks.sort(key=lambda item: str(item.get("id", "")) if isinstance(item, dict) else str(item))
    state["version"] = 2
    state["tasks"] = new_tasks
    state["updatedAt"] = now_iso


def apply_report_events(events, attempts=5, respect_reported=True):
    """Apply ordered report events to state.json under the cross-process lock.

    The state read-modify-write is protected by `state.lock`. Before the atomic
    rename we re-read the raw file: if another writer (the DSH host still has
    non-parser writers, e.g. briefing records) changed it meanwhile, the write is
    discarded and re-applied on top of the fresh state. That optimistic retry
    narrows the host-vs-sidecar race to the tiny window between the final read
    and rename; the host itself does not take this lock.
    """
    items = [event for event in events if event.get("reports")]
    if not items:
        return {"written": False, "tasks": None, "attempts": 0, "skipped_report_source": 0,
                "skipped_stale_round": 0, "notified": 0}
    with file_lock(state_lock_path(), timeout=10.0):
        index = session_dir_index()
        # One ledger read per apply pass: `report` cannot write it while we hold
        # state.lock, so re-reading it per event only extends the lock hold time.
        authority = load_report_authority() if respect_reported else {}
        for attempt in range(1, attempts + 1):
            stats = {"skipped_report_source": 0, "skipped_stale_round": 0}
            raw_before = _read_state_bytes()
            state = _decode_state(raw_before)
            tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
            new_tasks = tasks
            for event in items:
                new_tasks = upsert_reports(
                    new_tasks,
                    event["reports"],
                    event["sessionId"],
                    iso_from_ms(event["timeMs"]),
                    event.get("seq"),
                    index=index,
                    stats=stats,
                    respect_reported=respect_reported,
                    authority=authority,
                )
            repaired = sanitize_tasks(new_tasks, commander=state.get("commanderSessionId"),
                                      index=index)
            if new_tasks == tasks and not repaired and state.get("version") == 2:
                return {"written": False, "tasks": tasks, "attempts": attempt,
                        "skipped_report_source": stats["skipped_report_source"],
                        "skipped_stale_round": stats["skipped_stale_round"],
                        "notified": 0}
            state["version"] = 2
            state["tasks"] = new_tasks
            state["updatedAt"] = iso_now()
            if _write_state_atomic(state, guard_raw=raw_before):
                # Path ②: a chat report block changed a card -> wake the
                # commander once per taskId+round, exactly like `fleetd report`.
                before_by_id = {str(item.get("id", "")).upper(): item
                                for item in tasks if isinstance(item, dict)}
                after_by_id = {str(item.get("id", "")).upper(): item
                               for item in new_tasks if isinstance(item, dict)}
                commander = state.get("commanderSessionId")
                commander_key = session_key(commander) if isinstance(commander, str) and commander else None
                notified = 0
                for event in items:
                    # A report block written BY the commander is its own summary;
                    # waking it about itself would be pure noise. Worker-authored
                    # blocks still wake it.
                    if commander_key is not None and session_key(event.get("sessionId") or "") == commander_key:
                        continue
                    for report in event["reports"]:
                        task_id = str(report["taskId"]).upper()
                        task = after_by_id.get(task_id)
                        if task is None or before_by_id.get(task_id) == task:
                            continue
                        outcome = notify_report(task, commander, via="parse",
                                                reporter=event.get("sessionId"))
                        if outcome.get("state") == "sent":
                            notified += 1
                retry_pending_notifications(tasks=new_tasks, commander_session_id=commander)
                return {"written": True, "tasks": new_tasks, "attempts": attempt,
                        "skipped_report_source": stats["skipped_report_source"],
                        "skipped_stale_round": stats["skipped_stale_round"],
                        "notified": notified}
            # A lock-unaware writer (the DSH host) changed state.json between
            # our read and rename; retry on top of the new content.
    raise FleetdError("state.json kept changing; gave up after %d attempts" % attempts)


# ---------------------------------------------------------------------------
# Explicit report writes (`fleetd report`)
#
# The markdown block parser below stays as the fallback for old sessions, but
# new work writes one card from explicit fields. Rules that matter:
#   * only fields named on the command line are touched; everything else on the
#     task (and in state.json) is preserved;
#   * the write reuses the sidecar's `state.lock` + atomic tmp+rename, with the
#     same optimistic guard against the host's lock-unaware writer;
#   * a terminal card (passed/failed/paused) is only revived with --force;
#   * cards written here carry `source="fleetd-report"`, and `parse-reports`
#     refuses to overwrite them (migration authority without a second store).
# ---------------------------------------------------------------------------

REPORT_TERMINAL_STATUSES = frozenset({"passed", "failed", "paused"})
REPORT_REVIVE_STATUSES = frozenset({"running", "verifying"})
# Order matters only for the help text below.
REPORT_STATUS_WORDS = (
    ("running", ("进行中", "执行中")),
    ("verifying", ("验收中", "评审中")),
    ("blocked", ("阻塞", "卡住", "卡死")),
    ("passed", ("已完成", "已通过", "通过")),
    ("failed", ("失败", "无法通过", "中断")),
    ("paused", ("已暂停", "暂停")),
    ("rework", ("未通过", "返工")),
    ("needs_decision", ("待拍板", "需决策")),
)
def _build_report_status_aliases():
    aliases = {}
    for status, words in REPORT_STATUS_WORDS:
        aliases[status] = status
        for word in words:
            aliases[word] = status
    return aliases


REPORT_STATUS_ALIASES = _build_report_status_aliases()
REPORT_TASK_ID_RE = re.compile(r"^[A-Za-z]+-?\d+$")
REPORT_ACCEPTANCE_RE = re.compile(r"^\s*(\d+)\s*/\s*(\d+)\s*$")
MAX_REPORT_NOTE = 2000
MAX_REPORT_EVIDENCE = 20
REPORT_WRITE_ATTEMPTS = 5
REPORT_LOCK_TIMEOUT = 10.0


class ReportError(Exception):
    """Invalid `report` input: exit 1 and never touch state.json."""


def report_status_help():
    internal = [status for status, _words in REPORT_STATUS_WORDS]
    words = [word for _status, labels in REPORT_STATUS_WORDS for word in labels]
    return "%s (or Chinese: %s)" % ("/".join(internal), "/".join(words))


def normalize_report_status(value):
    if not isinstance(value, str) or value.strip() == "":
        raise ReportError("--status is required; legal values: %s" % report_status_help())
    key = value.strip()
    status = REPORT_STATUS_ALIASES.get(key) or REPORT_STATUS_ALIASES.get(key.lower())
    if status is None:
        raise ReportError("unknown status %r; legal values: %s" % (value, report_status_help()))
    return status


def normalize_task_id(value):
    if not isinstance(value, str) or value.strip() == "":
        raise ReportError("--task is required (for example T07)")
    task_id = value.strip().upper()
    if not REPORT_TASK_ID_RE.match(task_id):
        raise ReportError("invalid task id %r (expected letters + number, e.g. T07 or FLEET-7)" % value)
    return task_id


def parse_report_acceptance(value):
    """`N/M` -> {passed: N, failed: M-N}; the parser's shape, total-based input."""
    if not isinstance(value, str):
        raise ReportError("--acceptance must look like N/M (passed/total)")
    match = REPORT_ACCEPTANCE_RE.match(value)
    if match is None:
        raise ReportError("--acceptance must look like N/M (passed/total), got %r" % value)
    passed, total = int(match.group(1)), int(match.group(2))
    if passed > total:
        raise ReportError("--acceptance: passed (%d) cannot exceed total (%d)" % (passed, total))
    return {"passed": passed, "failed": total - passed}


def normalize_report_note(value):
    if not isinstance(value, str):
        raise ReportError("--note must be text")
    if len(value) > MAX_REPORT_NOTE:
        raise ReportError("--note is too long (%d chars; max %d)" % (len(value), MAX_REPORT_NOTE))
    return value


MAX_REPORT_OWNER = 64
MAX_REPORT_NEXT_ACTION = 300


def normalize_report_owner(value):
    """`--owner` is an alias (targets.json), never a session id or a sentence."""
    if not isinstance(value, str):
        raise ReportError("--owner must be an alias")
    owner = value.strip()
    if owner == "":
        raise ReportError("--owner is empty; pass the alias that owns the next step")
    if len(owner) > MAX_REPORT_OWNER:
        raise ReportError("--owner is too long (%d chars; max %d)" % (len(owner), MAX_REPORT_OWNER))
    if re.search(r"\s", owner):
        raise ReportError("--owner must be one alias token (no spaces): %r" % value)
    lowered = owner.lower()
    if lowered.startswith("session-") or re.match(r"^[0-9a-f]{8}-[0-9a-f]{4}-", lowered):
        raise ReportError("--owner must be a targets.json alias, not a session id: %r" % owner)
    return owner


def normalize_report_next_action(value):
    """One line, short, non-empty: the card must say what happens next."""
    if not isinstance(value, str):
        raise ReportError("--next-action must be text")
    text = value.strip()
    if text == "":
        raise ReportError("--next-action is empty; write one sentence about the next step")
    if "\n" in text or "\r" in text:
        raise ReportError("--next-action must be one line (use --note for the long story)")
    if len(text) > MAX_REPORT_NEXT_ACTION:
        raise ReportError("--next-action is too long (%d chars; max %d)"
                          % (len(text), MAX_REPORT_NEXT_ACTION))
    return text


def apply_report_fields(task, owner, next_action, now_iso):
    """Optional card metadata: owner, one-line next action (the soft contract).

    Nothing here is mandatory (T180 converged scope): a worker can always write
    its card, and the fields only make `fleetd ls` / the sidebar more readable.
    """
    if owner is not None:
        task["owner"] = normalize_report_owner(owner)
        task["ownerAt"] = now_iso
    if next_action is not None:
        task["next_action"] = normalize_report_next_action(next_action)
        task["nextActionAt"] = now_iso
    return task


def apply_report_contract(task, owner, next_action, now_iso, strict=False, warnings=None):
    """Apply owner/next_action, then enforce the documented soft card contract.

    The CLI help promises: missing `owner` / `next_action` *warn*, and `--strict`
    refuses the write instead of warning. `warnings` is the caller's list so the
    message reaches `report --json` and the state ledger; a strict miss raises
    `ReportError` before `_write_state_atomic`, so state stays untouched.
    """
    warnings = warnings if warnings is not None else []
    apply_report_fields(task, owner, next_action, now_iso)
    missing = []
    if not isinstance(task.get("owner"), str) or task["owner"].strip() == "":
        missing.append("owner")
    if not isinstance(task.get("next_action"), str) or task["next_action"].strip() == "":
        missing.append("next_action")
    if not missing:
        return task
    names = "、".join(missing)
    label = "、".join("待补充负责人" if name == "owner" else "待补充下一步"
                     for name in missing)
    message = ("card contract: %s 缺失（%s）；侧栏显示「%s」，"
               "建议 `python tools/fleetd.py report --task %s --owner <alias> --next-action \"<一句话>\"`"
               % (names, label, label.split("、")[0], task.get("id") or "?"))
    if strict:
        raise ReportError("card contract: %s 缺失（%s）；--strict 拒绝写入，补上再报"
                          % (names, label))
    warnings.append(message)
    return task


def resolve_report_worker(value, reporter, index, commander=None):
    """Resolve `--worker ALIAS|SESSION`; "" unbinds. Never guesses a session."""
    if not isinstance(value, str):
        raise ReportError("--worker must be an alias or session id")
    key = value.strip()
    if key == "":
        return ""
    targets = load_targets()
    session_id = targets.get(key.lower()) or key
    if not (session_id.startswith("session-") or len(session_id) >= 30):
        raise ReportError("unknown worker %r (use a targets.json alias or a session id)" % value)
    if index is None:
        raise ReportError("cannot scan %s to validate the worker session" % SESSIONS)
    actual = index.get(session_key(session_id))
    if actual is None:
        raise ReportError("worker session not found under %s: %s" % (SESSIONS, session_id))
    if session_key(actual) == session_key(reporter):
        raise ReportError("--worker cannot be the reporting session (%s); use --worker \"\" to unbind"
                          % reporter)
    if isinstance(commander, str) and commander.strip() != "":
        if session_key(actual) == session_key(commander):
            raise ReportError(
                "--worker cannot be the commander session (%s): the parser/host clear that binding; "
                "use --worker \"\" to unbind" % commander)
    return actual


def merge_report_evidence(existing, paths, now_iso, strict_evidence, warnings):
    """Union old + new evidence paths (absolute, de-duplicated, capped)."""
    if not isinstance(paths, (list, tuple)) or len(paths) == 0:
        raise ReportError("--evidence needs at least one path")
    entries = []
    seen = set()
    if isinstance(existing, list):
        for item in existing:
            if isinstance(item, str) and item.strip() != "" and item not in seen:
                # The plugin/host accept bare string evidence; keep it instead
                # of dropping it when a new report appends a dict path.
                entries.append({"path": item})
                seen.add(item)
            elif isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"] not in seen:
                entries.append(dict(item))
                seen.add(item["path"])
    for raw in paths:
        if not isinstance(raw, str) or raw.strip() == "":
            raise ReportError("--evidence path is empty")
        path = os.path.abspath(os.path.expanduser(raw.strip()))
        if path in seen:
            continue
        if not os.path.exists(path):
            if strict_evidence:
                raise ReportError("evidence path not found: %s" % path)
            warnings.append("evidence path not found (recorded anyway): %s" % path)
        entries.append({"path": path, "recordedAt": now_iso})
        seen.add(path)
    if len(entries) > MAX_REPORT_EVIDENCE:
        raise ReportError("too many evidence paths (%d; max %d)" % (len(entries), MAX_REPORT_EVIDENCE))
    return entries


# T379: the session id the DSH host injects into every tool process it starts.
REPORTER_ENV = "DSH_SESSION_ID"


def injected_session_id(env=None):
    """`$DSH_SESSION_ID` when it names a session, else None (T379).

    Only a `session-…` value is trusted: an empty string, a placeholder or a
    stray value from some other tool must not become a card's reporter.
    """
    source = os.environ if env is None else env
    value = source.get(REPORTER_ENV)
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value.startswith("session-") or len(value) == len("session-"):
        return None
    return value


def default_reporter(commander, env=None):
    """Reporter when `--reporter` is absent: `$DSH_SESSION_ID` > commander (T379).

    The injected id names the session that actually ran the command, so a
    worker's report is attributed to the worker and the commander wake-up
    survives. The commander stays the fallback for callers without the variable
    (scheduled tasks, old scripts, an older host), which is the pre-T379
    behaviour. Self-writes still end as `skipped/self` in `notify_report`
    because both ids then resolve to the same session.
    """
    injected = injected_session_id(env)
    return commander if injected is None else injected


def report_task_update(state, task_id, status, title=None, acceptance=None, note=None,
                       evidence=None, worker=None, round_number=None, reporter=None,
                       force=False, strict_evidence=False, index=None, now_iso=None,
                       warnings=None, objects=None, workspace=None, waiting_on=None,
                       owner=None, next_action=None, strict=False):
    """Merge one explicit report into `state["tasks"]`; returns (task, before, changed).

    `None` means "not given" for every optional field. An empty `worker` is the
    documented way to unbind a worker, so it is deliberately different from None.
    `workspace=""` / `waiting_on=""` clear the field (same "explicit empty" rule).
    """
    now_iso = now_iso or iso_now()
    warnings = warnings if warnings is not None else []
    normalized = normalize_report_status(status)
    if reporter is None:
        # T379: the injected session first, the commander only as a fallback.
        reporter = default_reporter(state.get("commanderSessionId"))
    if not isinstance(reporter, str) or reporter.strip() == "":
        raise ReportError(
            "--reporter is required: state.json has no commanderSessionId (pass --reporter SESSION)")
    reporter = reporter.strip()

    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    existing = None
    for task in tasks:
        if isinstance(task, dict) and str(task.get("id", "")).upper() == task_id:
            existing = task
            break
    before = dict(existing) if existing is not None else None
    # A report for an OLDER round belongs to the previous worker: it may only
    # merge informational fields, so it must not trip the revive guard either.
    # Only an EXPLICITLY smaller --round is stale: a round-less `fleetd report`
    # is operator intent for the card's CURRENT round and must land (including
    # `--worker ""` to unbind), even when another worker opened that round.
    stale_round = False
    if round_number is not None and existing is not None:
        try:
            given_round = int(str(round_number).strip())
        except (TypeError, ValueError):
            given_round = None
        try:
            current_round = int((existing or {}).get("round") or 0)
        except (TypeError, ValueError):
            current_round = 0
        if given_round is not None and current_round > 0 and given_round < current_round:
            stale_round = True
    if existing is not None and not stale_round:
        previous = existing.get("status")
        if (previous in REPORT_TERMINAL_STATUSES and normalized in REPORT_REVIVE_STATUSES
                and not force):
            raise ReportError(
                "%s is already terminal (%s); %s would revive it, pass --force"
                % (task_id, previous, normalized))

    task = dict(existing) if existing is not None else {}
    task["id"] = existing.get("id") if existing is not None else task_id
    # `note`/`evidence`/`workspace`/`waiting_on` are report-owned but not in the
    # host's task whitelist: a state POST drops them. Restore them from the
    # sidecar ledger before applying this write so the card does not lose
    # information silently; an explicitly passed field always wins.
    if existing is not None:
        restore_report_fields_from_ledger(
            task, load_report_authority().get(task_id),
            note=note is None, evidence=evidence is None,
            workspace=workspace is None, waiting_on=waiting_on is None,
        )
    if title is not None:
        title = title.strip()
        if title == "":
            raise ReportError("--title is empty")
        task["title"] = title
    elif existing is None:
        task["title"] = task_id
    if existing is None:
        task.setdefault("workspace", "")
        task.setdefault("workerSessionId", "")
    # Round FIRST: a report that names an OLDER round belongs to the previous
    # worker, so it must not write status/acceptance/worker/reporter — that would
    # let a stale report complete or rebind the round just re-spawned. Rounds are
    # monotonic; informational fields (title/note/evidence) still land.
    if round_number is not None:
        try:
            value = int(str(round_number).strip())
        except (TypeError, ValueError):
            raise ReportError("--round must be a positive integer, got %r" % (round_number,))
        if value < 1:
            raise ReportError("--round must be a positive integer, got %r" % (round_number,))
        try:
            current = int((existing or {}).get("round") or 0)
        except (TypeError, ValueError):
            current = 0
        stale_round = current > 0 and value < current
        if value > current:
            # A report opening a new round starts that round now: the time-based
            # stale guard for round-less blocks measures from here.
            task["roundStartedAt"] = now_iso
        task["round"] = max(value, current)
    elif existing is None:
        task["round"] = 1
    if acceptance is not None and not stale_round:
        task["acceptance"] = parse_report_acceptance(acceptance)
    elif existing is None:
        task["acceptance"] = {"passed": 0, "failed": 0}
    if note is not None:
        task["note"] = normalize_report_note(note)
        task["noteAt"] = now_iso
    if evidence is not None:
        task["evidence"] = merge_report_evidence(
            task.get("evidence") if isinstance(task.get("evidence"), list) else None,
            evidence, now_iso, strict_evidence, warnings)
    if worker is not None and not stale_round:
        task["workerSessionId"] = resolve_report_worker(
            worker, reporter, index, commander=state.get("commanderSessionId"))
    if objects is not None:
        task["objects"] = normalize_report_objects(task.get("objects"), objects)
    if workspace is not None:
        task["workspace"] = workspace
    if waiting_on is not None and not stale_round:
        if waiting_on == "":
            task.pop("waiting_on", None)
        else:
            task["waiting_on"] = waiting_on
    if stale_round:
        # Keep the card's round/status/acceptance/worker/reporter as they were.
        task["status"] = (before or {}).get("status") or task.get("status") or normalized
        for keep in ("acceptance", "workerSessionId", "reporterSessionId", "round"):
            if before is not None and keep in before:
                task[keep] = before[keep]
    else:
        task["status"] = normalized
        task["reporterSessionId"] = reporter
        # A worker reporting its own card would carry worker == reporter, which the
        # host's sanitizeTaskBindings blanks; keep the previous reporter so the
        # binding (and the commander wake-up) survives.
        existing_worker = (before or {}).get("workerSessionId") if before else ""
        if (isinstance(existing_worker, str) and existing_worker.strip() != ""
                and session_key(existing_worker.strip()) == session_key(reporter)):
            previous_reporter = (before or {}).get("reporterSessionId")
            if (isinstance(previous_reporter, str) and previous_reporter.strip() != ""
                    and session_key(previous_reporter.strip()) != session_key(reporter)):
                task["reporterSessionId"] = previous_reporter.strip()
    if not stale_round:
        # Only a report FOR THIS ROUND claims the card: a stale one must not take
        # report authority (chat would be skipped) nor the round's wake key.
        task["source"] = "fleetd-report"
        task["reportedAt"] = now_iso
        task["updatedAt"] = now_iso
        # A new report is a new output/round: an earlier user confirmation, a 24h
        # archive fold and gc's "nothing moved" marks all belong to the old round.
        clear_stale_card_marks(task)
    # A stale report changes informational fields only and deliberately keeps
    # `updatedAt`: bumping it would break reportedAt == updatedAt for a card whose
    # `source` was dropped (its only ownership proof is the ledger).
    # Card metadata: owner alias + one-line next_action (+ workspace). T180
    # converged scope: nothing here is mandatory, so a worker can always write
    # its card; a missing field only warns (`--strict` refuses before the write).
    apply_report_contract(task, owner, next_action, now_iso, strict=strict, warnings=warnings)

    if before is None:
        changed = sorted(task.keys())
    else:
        changed = sorted(key for key in set(before) | set(task)
                         if before.get(key) != task.get(key))
    return task, before, changed


def normalize_report_objects(existing, given):
    """卡片的外部对象列表：`mr=<project>!<iid>` / `branch=<name>` / `head=<sha>` / `worker=<alias>`。"""
    out = [str(item) for item in (existing or []) if isinstance(item, str)]
    for spec in given or []:
        text = str(spec).strip()
        if "=" not in text:
            raise ReportError("--object needs <kind>=<value>, got %r" % (spec,))
        kind, _, value = text.partition("=")
        kind, value = kind.strip().lower(), value.strip()
        if kind not in ("mr", "branch", "head", "worker") or not value:
            raise ReportError("--object kind must be mr|branch|head|worker with a value, got %r" % (spec,))
        if kind == "mr" and "!" not in value:
            raise ReportError("--object mr needs <project>!<iid>, got %r" % (value,))
        if text not in out:
            out.append(text)
    return out


def report_lock_timeout():
    raw = os.environ.get("FLEET_LOCK_TIMEOUT")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return REPORT_LOCK_TIMEOUT
    return max(0.05, value)


REPORT_AUTHORITY_FILE = "report-authority.json"


def report_authority_path():
    return os.path.join(HOME, REPORT_AUTHORITY_FILE)


def load_report_authority():
    """task id -> {"reportedAt": iso}; corrupt/missing file means "no authority"."""
    try:
        with open(report_authority_path(), "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    tasks = data.get("tasks") if isinstance(data, dict) else None
    if not isinstance(tasks, dict):
        return {}
    return {key: value for key, value in tasks.items() if isinstance(value, dict)}


def write_report_authority(tasks):
    os.makedirs(HOME, exist_ok=True)
    tmp = report_authority_path() + ".tmp-fleetd-" + str(os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump({"version": 1, "tasks": tasks}, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, report_authority_path())
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


def report_authority_covers(entry, task):
    """True when the card still matches the last explicit report.

    The host's `/fleet/api/state` POST path rebuilds tasks from a whitelist, so
    `source` can vanish from state.json; it does preserve `updatedAt`. Only an
    exact `updatedAt == reportedAt` proves the card still holds what report
    wrote. Equality also rejects the stale-snapshot case: the client POSTs a
    task list cached up to 5 s earlier, and such an older card keeps its old
    updatedAt, so a `>=` test would wrongly keep skipping chat reports.
    """
    if not isinstance(entry, dict):
        return False
    reported_at = entry.get("reportedAt")
    if not isinstance(reported_at, str) or reported_at == "":
        return False
    updated_at = task.get("updatedAt")
    if not isinstance(updated_at, str) or updated_at == "":
        return False
    return reported_at == updated_at


def report_owned_task(task, authority):
    """True when an EXPLICIT `fleetd report` owns this card.

    Only this predicate decides whether a chat block may not overwrite the card:
    `report` carries authoritative fields (status/acceptance/note), so a chat
    summary must not replace them. Proofs: the `source` field (durable until the
    host's state POST rebuilds the card from its whitelist) and the sidecar-owned
    `report-authority.json` entry.

    A spawn-bound card is deliberately NOT report-owned: it carries no report
    yet, so a chat report may still update it (the parser preserves the worker
    binding). See `fleetd_owned_task` for "fleetd wrote this card".
    """
    if not isinstance(task, dict):
        return False
    if task.get("source") == "fleetd-report":
        return True
    task_id = str(task.get("id", "")).upper()
    return report_authority_covers(authority.get(task_id), task)


def fleetd_owned_task(task, authority):
    """True when ANY fleetd writer wrote this card (`report` or `spawn`).

    Used where the question is "is this card sidecar data?" rather than "may a
    chat block overwrite it". Today the only caller is the 200-card cap; archive/
    restore, review evidence and repair ask the narrower `report_owned_task`.
    """
    if not isinstance(task, dict):
        return False
    if task.get("source") in ("fleetd-report", SPAWN_CARD_SOURCE):
        return True
    task_id = str(task.get("id", "")).upper()
    return report_authority_covers(authority.get(task_id), task)


def remember_report_authority(task_id, now_iso, tasks, warnings, task=None):
    """Persist the sidecar-owned authority ledger after a successful state write.

    Besides the id it keeps the report-owned note/evidence, because the host's
    state POST rebuilds tasks from its whitelist and drops those fields. Only
    ids still present in the table are kept (small, self-pruning). A failed
    ledger write must not turn a successful report into an error: the task's
    `source` field still carries the rule until the next host rewrite, so warn.
    """
    authority = load_report_authority()
    entry = {"reportedAt": now_iso, "updatedAt": now_iso}
    if isinstance(task, dict):
        if isinstance(task.get("note"), str):
            entry["note"] = task["note"]
            entry["noteAt"] = task.get("noteAt") if isinstance(task.get("noteAt"), str) else now_iso
        if isinstance(task.get("evidence"), list):
            entry["evidence"] = [item for item in task["evidence"] if isinstance(item, dict)]
        # Same host-whitelist reason as note/evidence: `workspace`/`waiting_on`
        # would otherwise be dropped by a `/fleet/api/state` POST round-trip.
        if isinstance(task.get("workspace"), str) and task.get("workspace"):
            entry["workspace"] = task["workspace"]
        if isinstance(task.get("waiting_on"), str) and task.get("waiting_on"):
            entry["waiting_on"] = task["waiting_on"]
    authority[task_id] = entry
    live = {str(task.get("id", "")).upper() for task in tasks if isinstance(task, dict)}
    authority = {key: value for key, value in authority.items() if key in live}
    try:
        write_report_authority(authority)
    except OSError as error:
        warnings.append("report-authority.json not updated (source field still applies): %s" % error)


# ---------------------------------------------------------------------------
# Report -> commander wake-up (relay queue, hook + next-turn delivery)
#
# A finished worker must not wait for the operator. The instant a card lands
# (explicit `fleetd report`, or the markdown parser) ONE notice is queued for
# the commander session in `relay-queue.jsonl`; the host's existing 1.5 s relay
# drain delivers it with `followup`, which wakes the agent for its next turn.
# This is the gptme pattern (the completion hook fires and the orchestrator is
# alerted next round instead of polling) on an AutoGen-style mailbox: the queue
# is the inbox, `relay-dead.jsonl` is the dead-letter queue, and neither side
# throws into the other's turn.
#
# Idempotency key = `<TASK>:<round>`, claimed once per card per round. Both the
# sidecar ledger (`report-notify.jsonl`) and the host-owned turn-end ledger
# (`relay-wake.jsonl`) are read, so an explicit report and the host's
# turn-end notice cannot both wake the commander for the same round: the first
# trigger claims the key, the later one sees it and stays silent. Ledgers are
# append-only (`state` = pending|sent|dead|skipped|ignored); the last line per
# key wins, which needs no cross-process rewrite and tolerates a torn line.
#
# Self-write guard (T114): a report whose reporter resolves to the commander is
# NOT a wake-up — the commander writing its own summary must not wake itself.
# Such a trigger is recorded as `skipped` (reason self/no worker/worker is
# commander) and queues nothing. A markdown block written by the commander
# itself never wakes it either; only worker-authored blocks and worker-reporter
# `report` calls do.
#
# Reporter identity (T379): `--reporter` is not the only source any more. When
# it is absent the reporter is `$DSH_SESSION_ID` (what the host injects into
# every tool process) and only then `state.commanderSessionId`. Before T379 the
# commander was the unconditional default, so a worker's `fleetd report` wrote
# `reporterSessionId == commander`, the guard above called it a self-write and
# the wake-up was `skipped/self` — the lead never heard the worker finished.
# The guard itself is unchanged: `DSH_SESSION_ID == commander` is still `self`.
#
# Degradation: a queue append that fails records the key as `pending` with an
# attempt counter; the next `report`/scan retries it. After
# MAX_NOTIFY_ATTEMPTS the key is dead-lettered to `relay-dead.jsonl` (the same
# file the host uses for expired relay lines) and the ledger says so. The card
# itself is already durable in state.json, so a lost notice can cost a wake-up,
# never a card.
# ---------------------------------------------------------------------------

REPORT_NOTIFY_FILE = "report-notify.jsonl"
REPORT_NOTIFY_LOCK_FILE = "report-notify.lock"
REPORT_WAKE_FILE = "relay-wake.jsonl"
MAX_NOTIFY_ATTEMPTS = 5

# R1: append-only "待办摘要" (pending summary). The DSH host writes turn-end
# suppressions here, the sidecar writes blocked/unreported reminders and the
# relay fallback. Last line per key wins; `state=resolved` removes an item.
PENDING_SUMMARY_FILE = "pending-summary.jsonl"
# R2: block notices get their own dedupe ledger, keyed by task+round+last
# activity so a later stall is a new event, not a replay.
BLOCK_NOTIFY_FILE = "blocked-notify.jsonl"
BLOCK_NOTIFY_LOCK_FILE = "blocked-notify.lock"
# R4/R5: digest cursor + one-shot reminder ledger.
DIGEST_CURSOR_FILE = "digest-cursor.json"
REMINDER_FILE = "reminder-alerts.jsonl"
UNREPORTED_MINUTES_DEFAULT = 10
BLOCK_MINUTES_DEFAULT = 10


def relay_queue_path():
    return os.path.join(HOME, "relay-queue.jsonl")


def relay_dead_path():
    return os.path.join(HOME, "relay-dead.jsonl")


def notify_ledger_path():
    return os.path.join(HOME, REPORT_NOTIFY_FILE)


def notify_lock_path():
    return os.path.join(HOME, REPORT_NOTIFY_LOCK_FILE)


def wake_ledger_path():
    return os.path.join(HOME, REPORT_WAKE_FILE)


def pending_summary_path():
    return os.path.join(HOME, PENDING_SUMMARY_FILE)


def block_notify_path():
    return os.path.join(HOME, BLOCK_NOTIFY_FILE)


def block_notify_lock_path():
    return os.path.join(HOME, BLOCK_NOTIFY_LOCK_FILE)


def reminder_ledger_path():
    return os.path.join(HOME, REMINDER_FILE)


def digest_cursor_path():
    return os.path.join(HOME, DIGEST_CURSOR_FILE)


def report_notify_key(task):
    """Idempotency key: one wake-up per task card per round."""
    try:
        round_number = int(task.get("round") or 0)
    except (TypeError, ValueError):
        round_number = 0
    return "%s:%d" % (str(task.get("id", "")).upper(), round_number)


def notify_message_id(key):
    """Stable relay id, so the host can also drop a replay of this same notice."""
    return "fleet-report-" + key.replace(":", "-r").lower()


def read_notify_entries(path):
    """key -> last ledger line for that key; a torn/corrupt line is ignored."""
    entries = {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                key = entry.get("key") if isinstance(entry, dict) else None
                if isinstance(key, str) and key != "":
                    entries[key] = entry
    except OSError:
        return entries
    return entries


NOTIFY_TERMINAL_STATES = ("sent", "dead", "ignored")


def notify_terminal_entry(key, ledger=None, wake=None):
    """A terminal (`sent`/`dead`/`ignored`) entry for `key` from either ledger."""
    ledger = read_notify_entries(notify_ledger_path()) if ledger is None else ledger
    wake = read_notify_entries(wake_ledger_path()) if wake is None else wake
    for entry in (ledger.get(key), wake.get(key)):
        if isinstance(entry, dict) and entry.get("state") in NOTIFY_TERMINAL_STATES:
            return entry
    return None


def append_notify_entry(path, entry):
    os.makedirs(HOME, exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def report_notify_text(task):
    acceptance = task.get("acceptance") if isinstance(task.get("acceptance"), dict) else {}
    worker = task.get("workerSessionId") or "-"
    return "【Fleet 汇报】%s 第%s轮 状态=%s ✅%s/❌%s worker=%s；请查看并验收。" % (
        str(task.get("id", "")).upper(),
        task.get("round"),
        task.get("status"),
        acceptance.get("passed", 0),
        acceptance.get("failed", 0),
        worker,
    )


def enqueue_relay_notice(session_id, text, message_id, extra=None):
    record = {"id": message_id, "sessionId": session_id, "text": text}
    if isinstance(extra, dict):
        record.update(extra)
    os.makedirs(HOME, exist_ok=True)
    with open(relay_queue_path(), "a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def dead_letter_notice(entry, reason):
    try:
        append_notify_entry(relay_dead_path(), {
            "at": iso_now(),
            "id": entry.get("messageId"),
            "reason": reason,
            "key": entry.get("key"),
            "taskId": entry.get("taskId"),
            "round": entry.get("round"),
            "attempts": entry.get("attempts"),
            "sessionId": entry.get("sessionId"),
            "via": entry.get("via"),
        })
    except OSError:
        pass  # the ledger still records `dead`; never stall the report on this


def record_skipped_notify(task, commander_session_id, via, reporter, reason, warnings=None):
    """Record a deliberate non-notification (`state=skipped`) in the ledger.

    Skipped is NOT terminal for the sidecar's own dedupe: if a real worker
    later reports the same taskId+round, that report still notifies. It only
    documents why this trigger stayed silent. Never overwrite a terminal key.
    """
    key = report_notify_key(task)
    entry = {
        "key": key,
        "taskId": str(task.get("id", "")).upper(),
        "round": task.get("round"),
        "messageId": notify_message_id(key),
        "sessionId": commander_session_id,
        "reporterSessionId": reporter,
        "via": via,
        "state": "skipped",
        "reason": reason,
        "attempts": 0,
        "at": iso_now(),
    }
    try:
        with file_lock(notify_lock_path(), timeout=5.0):
            ledger = read_notify_entries(notify_ledger_path())
            terminal = notify_terminal_entry(key, ledger=ledger)
            if terminal is not None:
                return {"state": "duplicate", "key": key, "via": terminal.get("via")}
            append_notify_entry(notify_ledger_path(), entry)
    except (FleetdError, OSError) as error:
        if warnings is not None:
            warnings.append("notify skip not recorded: %s" % error)
    return {"state": "skipped", "key": key, "reason": reason}


def notify_report(task, commander_session_id, via="report", pending=None, warnings=None,
                  reporter=None):
    """Queue ONE wake-up for `task` into the commander's inbox.

    Returns a small dict whose `state` is `sent`, `duplicate`, `pending`,
    `dead` or `skipped`. `duplicate` is the idempotency win: the key was
    already claimed by this sidecar or by the host's turn-end notice.

    Self-write guard (T114): a card written BY the commander must never wake
    the commander. The reporter is `--reporter`, else `$DSH_SESSION_ID`, else
    `state.commanderSessionId` (T379); the card also needs a real worker binding
    that is not the commander. Skipped triggers are recorded as `state=skipped`
    instead of silently vanishing.
    """
    if not isinstance(task, dict):
        return {"state": "skipped", "reason": "no task"}
    if not isinstance(commander_session_id, str) or commander_session_id.strip() == "":
        return {"state": "skipped", "reason": "no commander session pinned"}
    if not isinstance(reporter, str) or reporter.strip() == "":
        stored_reporter = task.get("reporterSessionId")
        reporter = stored_reporter if isinstance(stored_reporter, str) else commander_session_id
    worker = task.get("workerSessionId")
    worker = worker if isinstance(worker, str) else ""
    commander_key = session_key(commander_session_id.strip())
    skip_reason = None
    if session_key(reporter.strip()) == commander_key:
        skip_reason = "self"
    elif worker.strip() == "":
        skip_reason = "no worker"
    elif session_key(worker.strip()) == commander_key:
        skip_reason = "worker is commander"
    if skip_reason is not None:
        return record_skipped_notify(task, commander_session_id, via, reporter, skip_reason, warnings)
    key = report_notify_key(task)
    message_id = notify_message_id(key)
    # `attempts` is only meaningful after the ledger is read; keep a defined
    # value for the error paths below the lock.
    attempts = 0
    try:
        with file_lock(notify_lock_path(), timeout=5.0):
            ledger = read_notify_entries(notify_ledger_path())
            terminal = notify_terminal_entry(key, ledger=ledger)
            if terminal is not None:
                return {"state": "duplicate", "key": key, "via": terminal.get("via")}
            # A key already waiting for a retry keeps counting, even when the
            # caller (an explicit `report`) did not pass the pending entry: that
            # is what bounds the retries instead of looping forever.
            stored = ledger.get(key)
            if not isinstance(pending, dict) and isinstance(stored, dict) \
                    and stored.get("state") == "pending":
                pending = stored
            previous = pending if isinstance(pending, dict) else {}
            try:
                attempts = int(previous.get("attempts") or 0) + 1
            except (TypeError, ValueError):
                attempts = 1
            base = {
                "key": key,
                "taskId": str(task.get("id", "")).upper(),
                "round": task.get("round"),
                "messageId": message_id,
                "sessionId": commander_session_id,
                "reporterSessionId": reporter,
                "via": via,
                "status": task.get("status"),
                "attempts": attempts,
            }
            text = report_notify_text(task)
            append_notify_entry(notify_ledger_path(), dict(base, state="pending", at=iso_now(), text=text))
            try:
                enqueue_relay_notice(commander_session_id, text, message_id, {
                    "source": "fleet-report",
                    "taskId": base["taskId"],
                    "round": base["round"],
                })
            except OSError as error:
                reason = "relay queue write failed: %s" % error
                append_notify_entry(notify_ledger_path(), dict(base, state="pending", at=iso_now(), error=reason))
                if attempts >= MAX_NOTIFY_ATTEMPTS:
                    dead = dict(base, state="dead", at=iso_now(), reason=reason)
                    append_notify_entry(notify_ledger_path(), dead)
                    dead_letter_notice(dead, reason)
                    return {"state": "dead", "key": key, "attempts": attempts, "error": reason}
                return {"state": "pending", "key": key, "attempts": attempts, "error": reason}
            append_notify_entry(notify_ledger_path(), dict(base, state="sent", at=iso_now()))
            # R4/R5: a delivered report clears the "nobody told the commander"
            # reminder for this card; the card itself stays on the board.
            resolve_pending_summary(task_id=base["taskId"], kinds=("unreported",))
            resolve_reminder_entries(base["taskId"], base.get("round"),
                                     "resolved: a report was delivered")
            return {"state": "sent", "key": key, "messageId": message_id}
    except FleetdError as error:
        # A stuck notify lock must not fail the report itself.
        if warnings is not None:
            warnings.append("commander wake not queued (notify lock): %s" % error)
        return {"state": "pending", "key": key, "attempts": attempts, "error": str(error)}
    except OSError as error:
        if warnings is not None:
            warnings.append("commander wake not queued (ledger write): %s" % error)
        return {"state": "pending", "key": key, "attempts": attempts, "error": str(error)}


def retry_pending_notifications(tasks=None, commander_session_id=None, warnings=None):
    """Re-attempt every `pending` notify intent whose key is not yet terminal.

    Called once per scan cycle (and after an explicit report), so a queue file
    that was temporarily unwritable is retried up to MAX_NOTIFY_ATTEMPTS, then
    dead-lettered instead of retrying forever. A pending key whose card is gone
    is dropped: there is nothing left to wake the commander about.
    """
    ledger = read_notify_entries(notify_ledger_path())
    pending = {key: entry for key, entry in ledger.items()
               if isinstance(entry, dict) and entry.get("state") == "pending"}
    if not pending:
        return []
    if tasks is None:
        try:
            state = _decode_state(_read_state_bytes())
        except (OSError, ValueError):
            state = {}
        tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
        if commander_session_id is None:
            commander_session_id = state.get("commanderSessionId")
    by_id = {str(task.get("id", "")).upper(): task for task in tasks if isinstance(task, dict)}
    results = []
    for key in sorted(pending):
        entry = pending[key]
        if notify_terminal_entry(key, ledger=ledger) is not None:
            continue
        task = by_id.get(str(entry.get("taskId", "")).upper())
        if task is None:
            continue
        results.append(notify_report(
            task,
            entry.get("sessionId") or commander_session_id,
            via=entry.get("via") or "report",
            pending=entry,
            warnings=warnings,
            reporter=entry.get("reporterSessionId"),
        ))
    return results


# ---------------------------------------------------------------------------
# Proactive reporting (R1-R5)
#
# R1  every turn-end decision reaching the host is recorded; suppressed ones
#     also land in `pending-summary.jsonl` (append-only, last line per key wins).
# R2  a worker that is explicitly blocked, or whose last event is older than
#     `FLEET_BLOCK_MINUTES` (default 10) while the card is non-terminal, gets a
#     "阻塞通知" queued for the commander.
# R3  the host relay resumes an idle/closed session before giving up; if it
#     cannot, the item stays in the pending summary (the command-center pinned
#     reminder) and the relay log says why.
# R4  `fleetd digest [--since ISO] [--json]` lists status changes since the
#     previous digest (or the explicit timestamp).
# R5  completed/blocked items that nobody reported for `FLEET_UNREPORTED_MINUTES`
#     (default 10) get a pinned reminder + one queued message to the commander.
# ---------------------------------------------------------------------------

def _read_jsonl(path):
    entries = []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict):
                    entries.append(entry)
    except OSError:
        return entries
    return entries


def parse_iso_timestamp(value):
    """ISO-8601 (with `Z`/offset) or epoch ms -> aware datetime, else None."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.datetime.fromtimestamp(float(value) / 1000.0).astimezone()
    if not isinstance(value, str) or value.strip() == "":
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        stamp = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.astimezone()
    return stamp


def iso_from_timestamp(value):
    stamp = parse_iso_timestamp(value)
    return stamp.isoformat(timespec="seconds") if stamp is not None else None


def minutes_since(value, now=None):
    stamp = parse_iso_timestamp(value)
    if stamp is None:
        return None
    now = now or datetime.datetime.now().astimezone()
    return max(0.0, (now - stamp).total_seconds() / 60.0)


def positive_minutes_from_env(name, default):
    raw = os.environ.get(name)
    if not isinstance(raw, str) or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def unreported_minutes_from_env(default=UNREPORTED_MINUTES_DEFAULT):
    return positive_minutes_from_env("FLEET_UNREPORTED_MINUTES", default)


def block_minutes_from_env(default=BLOCK_MINUTES_DEFAULT):
    return positive_minutes_from_env("FLEET_BLOCK_MINUTES", default)


# -- R1: pending summary ----------------------------------------------------

def read_pending_summary():
    """Open pending-summary items, last line per key wins (`resolved` removes)."""
    latest = {}
    for entry in _read_jsonl(pending_summary_path()):
        key = entry.get("key")
        if not isinstance(key, str) or key == "":
            continue
        if entry.get("state") == "resolved":
            latest.pop(key, None)
        else:
            latest[key] = entry
    return sorted(latest.values(),
                  key=lambda item: str(item.get("updatedAt") or item.get("at") or ""))


def append_pending_summary(entry):
    """Append one summary line; never breaks the caller when HOME is unwritable."""
    record = dict(entry)
    record.setdefault("at", iso_now())
    record.setdefault("updatedAt", record["at"])
    try:
        append_notify_entry(pending_summary_path(), record)
    except OSError:
        pass
    return record


def pending_key(kind, task_id, round_number, extra=None):
    key = "%s:%s:%s" % (kind, str(task_id).upper(), int(round_number or 0))
    if extra is not None:
        key += ":" + str(extra)
    return key


def open_pending_summary(kind, task=None, reason="", extra=None, **fields):
    task_id = str((task or {}).get("id", "")).upper()
    round_number = (task or {}).get("round") or 0
    entry = {
        "key": pending_key(kind, task_id, round_number, extra),
        "kind": kind,
        "taskId": task_id,
        "round": round_number,
        "title": (task or {}).get("title") or "",
        "status": (task or {}).get("status") or "",
        "workerSessionId": (task or {}).get("workerSessionId") or "",
        "reason": reason,
        "state": "open",
    }
    entry.update(fields)
    return append_pending_summary(entry)


def resolve_pending_summary(task_id=None, kinds=None, key=None, reason="delivered"):
    """Resolve matching open summary items; returns the keys it closed."""
    resolved = []
    for entry in read_pending_summary():
        if key is not None and entry.get("key") != key:
            continue
        if task_id is not None and entry.get("taskId") != str(task_id).upper():
            continue
        if kinds is not None and entry.get("kind") not in kinds:
            continue
        append_notify_entry(pending_summary_path(), {
            "key": entry.get("key"),
            "kind": entry.get("kind"),
            "taskId": entry.get("taskId"),
            "round": entry.get("round"),
            "state": "resolved",
            "reason": reason,
            "at": iso_now(),
            "resolvedAt": iso_now(),
        })
        resolved.append(entry.get("key"))
    return resolved


# -- R2: blocked detection + notification -----------------------------------

def _task_last_activity_ms(task):
    for field in ("lastActivityAt", "lastActivityMs", "updatedAt", "reportedAt", "noteAt"):
        value = task.get(field)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return int(value)
        stamp = parse_iso_timestamp(value)
        if stamp is not None:
            return int(stamp.timestamp() * 1000)
    return None


def detect_blocked_tasks(tasks, commander=None, threshold_minutes=None, now=None,
                         task_filter=None, session_filter=None, index=None,
                         read_summary=None, include_ended=False):
    """Find workers that are explicitly blocked or silent past the threshold.

    `session/turn` is the discriminator: a log whose newest boundary is
    `turn/end` is a completed worker (the sweep/turn-end path owns it), not a
    stalled one. `turn=start` or no boundary with a stale last event is a stall.
    Pure decisions plus read-only session-log access; never writes state.
    """
    threshold_minutes = (block_minutes_from_env() if threshold_minutes is None
                         else max(0.0, float(threshold_minutes)))
    now = now or datetime.datetime.now().astimezone()
    now_iso = now.isoformat(timespec="seconds")
    index = session_file_index() if index is None else index
    read_summary = session_turn_state if read_summary is None else read_summary
    commander_key = session_key(commander) if isinstance(commander, str) and commander.strip() else None
    blocked, skipped = [], []
    stats = {"cards": 0, "nonTerminal": 0, "sessionsRead": 0, "blocked": 0,
             "active": 0, "ended": 0}
    for task in tasks:
        if not isinstance(task, dict):
            continue
        stats["cards"] += 1
        task_id = str(task.get("id", "")).upper()
        status = str(task.get("status") or "")
        if task_filter and task_id not in task_filter:
            continue
        explicit = status == "blocked"
        if status in REPORT_TERMINAL_STATUSES:
            continue
        stats["nonTerminal"] += 1
        worker = task.get("workerSessionId")
        worker = worker if isinstance(worker, str) else ""
        if worker.strip() == "":
            if explicit:
                stamp_ms = _task_last_activity_ms(task)
                entry = {
                    "taskId": task_id, "title": task.get("title") or "",
                    "status": status, "round": task.get("round") or 0,
                    "workerSessionId": "", "lastEvent": None,
                    "lastActivityMs": stamp_ms,
                    "lastActivityAt": iso_from_ms(stamp_ms) if stamp_ms else None,
                    "detectedAt": now_iso,
                    "reason": "explicit-blocked",
                    "detail": "卡片状态为 blocked（无 worker 绑定）",
                }
                blocked.append(entry)
                stats["blocked"] += 1
            else:
                skipped.append({"taskId": task_id, "reason": "no worker binding"})
            continue
        if commander_key is not None and session_key(worker) == commander_key:
            skipped.append({"taskId": task_id, "workerSessionId": worker,
                            "reason": "worker binding is the commander session"})
            continue
        if session_filter and session_key(worker) != session_key(session_filter):
            continue
        path = index.get(session_key(worker))
        summary = None
        last_ms = _task_last_activity_ms(task)
        if path is not None:
            stats["sessionsRead"] += 1
            summary = read_summary(path)
            if summary.get("error") is None:
                if summary.get("lastTimeMs") is not None:
                    last_ms = summary["lastTimeMs"]
                else:
                    try:
                        last_ms = int(os.path.getmtime(path) * 1000)
                    except OSError:
                        pass
        elif not explicit:
            skipped.append({"taskId": task_id, "workerSessionId": worker,
                            "reason": "session log not found under %s" % SESSIONS})
            continue
        if summary is not None and summary.get("error") is not None and not explicit:
            skipped.append({"taskId": task_id, "workerSessionId": worker,
                            "path": path, "reason": summary["error"]})
            continue
        last_at = iso_from_ms(last_ms) if last_ms is not None else None
        age = minutes_since(last_at, now=now) if last_at else None
        turn = (summary or {}).get("turn")
        last_event = (summary or {}).get("lastType")
        entry = {
            "taskId": task_id, "title": task.get("title") or "",
            "status": status, "round": task.get("round") or 0,
            "workerSessionId": worker, "sessionPath": path,
            "lastEvent": last_event, "lastActivityMs": last_ms,
            "lastActivityAt": last_at, "detectedAt": now_iso,
        }
        if explicit:
            entry["reason"] = "explicit-blocked"
            entry["detail"] = "卡片状态为 blocked"
            blocked.append(entry)
            stats["blocked"] += 1
            continue
        if turn == "ended" and not include_ended:
            stats["ended"] += 1
            skipped.append({"taskId": task_id, "workerSessionId": worker,
                            "reason": "turn/end with no acceptance: completion path, not a stall"})
            continue
        if age is None:
            skipped.append({"taskId": task_id, "workerSessionId": worker,
                            "reason": "no readable last-event time"})
            continue
        if age < threshold_minutes:
            stats["active"] += 1
            continue
        entry["reason"] = "no-activity"
        entry["ageMinutes"] = round(age, 1)
        entry["detail"] = "最后事件 %s 于 %s，已 %.0f 分钟无活动（阈值 %g 分钟）" % (
            last_event or "unknown", last_at or "unknown", age, threshold_minutes)
        blocked.append(entry)
        stats["blocked"] += 1
    blocked.sort(key=lambda item: (item["reason"], item["taskId"]))
    return blocked, skipped, stats


def blocked_notify_key(entry):
    stamp = entry.get("lastActivityMs")
    return "BLOCK:%s:%d:%s" % (str(entry.get("taskId", "")).upper(),
                               int(entry.get("round") or 0),
                               int(stamp) if isinstance(stamp, (int, float)) else 0)


def blocked_notify_text(entry, age_minutes=None):
    age = entry.get("ageMinutes")
    if age is None:
        age = age_minutes
    age_text = "%.0f 分钟" % age if isinstance(age, (int, float)) else "未知"
    return ("【Fleet 阻塞通知】%s 第%s轮 状态=%s；原因=%s；最后活动=%s（%s 无活动）；worker=%s；"
            "请查看并处理（fleetd digest 可看变化）。" % (
                str(entry.get("taskId", "")).upper(),
                entry.get("round") or 0,
                entry.get("status") or "unknown",
                entry.get("reason") or "unknown",
                entry.get("lastActivityAt") or "unknown",
                age_text,
                entry.get("workerSessionId") or "-",
            ))


def _report_notice_covers(entry):
    """True when a delivered report already told the commander about this stall."""
    task = {"id": entry.get("taskId"), "round": entry.get("round")}
    delivered = notify_terminal_entry(report_notify_key(task))
    if not isinstance(delivered, dict) or delivered.get("state") != "sent":
        return False
    delivered_at = parse_iso_timestamp(delivered.get("at"))
    activity = parse_iso_timestamp(entry.get("lastActivityAt"))
    if delivered_at is None or activity is None:
        return False
    if delivered.get("status") != "blocked":
        return False
    return delivered_at.timestamp() >= activity.timestamp() - 2.0


def resolve_block_notice(entry, reason):
    """Mark the block notice for this stall resolved and clear the pinned item."""
    key = blocked_notify_key(entry)
    append_notify_entry(block_notify_path(), {
        "key": key,
        "taskId": str(entry.get("taskId", "")).upper(),
        "round": int(entry.get("round") or 0),
        "state": "resolved",
        "reason": reason,
        "at": iso_now(),
        "resolvedAt": iso_now(),
    })
    resolve_pending_summary(task_id=entry.get("taskId"), kinds=("block",), reason=reason)
    return key


def _entry_is_stalled_eligible(entry, state):
    """True when the T369 stall rule will mark this card in the same patrol pass."""
    task = _task_by_id(state, entry.get("taskId")) if isinstance(state, dict) else None
    if not isinstance(task, dict):
        return False
    if str(task.get("status") or "") not in lifecycle().STALLED_STATUSES:
        return False
    if entry.get("reason") != "no-activity":
        return False
    return entry.get("lastEvent") != "turn/end"


def notify_blocked(entry, commander_session_id, warnings=None, state=None):
    """Queue ONE block notice for the commander (or record why it was suppressed)."""
    task_id = str(entry.get("taskId", "")).upper()
    round_number = int(entry.get("round") or 0)
    if state is not None and _task_is_terminal_or_archived(_task_by_id(state, task_id)):
        key = resolve_block_notice(entry, "resolved: task terminal/archived before delivery")
        return {"state": "resolved", "taskId": task_id, "key": key,
                "reason": "task-terminal"}
    # T369 symmetric dedupe: `sweep --apply` may already have told the lead that
    # this exact epoch went stalled (the card carries the key). One incident must
    # yield one message regardless of which command saw it first.
    if state is not None:
        stalled_key = lifecycle().stalled_epoch_key(
            task_id, round_number, entry.get("lastActivityMs"))
        card = _task_by_id(state, task_id)
        if isinstance(card, dict) and str(card.get("stalledNotifyKey") or "") == stalled_key:
            return {"state": "duplicate", "taskId": task_id,
                    "reason": "stalled notice already sent for this epoch"}
    if _report_notice_covers(entry):
        return {"state": "duplicate", "taskId": task_id, "reason": "report already delivered"}
    if not isinstance(commander_session_id, str) or commander_session_id.strip() == "":
        open_pending_summary("block", {"id": task_id, "round": round_number,
                                       "title": entry.get("title"),
                                       "status": entry.get("status"),
                                       "workerSessionId": entry.get("workerSessionId")},
                             reason="no commander session pinned",
                             lastActivityAt=entry.get("lastActivityAt"),
                             detail=entry.get("detail"))
        return {"state": "skipped", "taskId": task_id, "reason": "no commander session pinned"}
    key = blocked_notify_key(entry)
    message_id = "fleet-block-" + key.replace(":", "-").lower()
    attempts = 0
    try:
        with file_lock(block_notify_lock_path(), timeout=5.0):
            ledger = read_notify_entries(block_notify_path())
            previous = ledger.get(key) or {}
            if previous.get("state") in NOTIFY_TERMINAL_STATES + ("resolved",):
                return {"state": "duplicate", "taskId": task_id, "key": key}
            attempts = int(previous.get("attempts") or 0) + 1 if previous.get("state") == "pending" else 1
            base = {
                "key": key, "taskId": task_id, "round": round_number,
                "messageId": message_id, "sessionId": commander_session_id,
                "via": "blocked", "attempts": attempts,
                "reason": entry.get("reason"), "lastActivityAt": entry.get("lastActivityAt"),
                "detectedAt": entry.get("detectedAt"),
            }
            text = blocked_notify_text(entry)
            if state is not None and _entry_is_stalled_eligible(entry, state):
                # T369: the same epoch is a "stalled worker"; this notice is the
                # one lead message for it, so say what the card carries.
                text += "（T369：卡片已标 ⚠stalled，worker 有新事件后自动清除）"
            try:
                enqueue_relay_notice(commander_session_id, text, message_id, {
                    "source": "fleet-block", "taskId": task_id, "round": round_number,
                    "kind": "blocked", "ledger": "blocked", "ledgerKey": key,
                })
            except OSError as error:
                reason = "relay queue write failed: %s" % error
                append_notify_entry(block_notify_path(), dict(base, state="pending", at=iso_now(), error=reason))
                open_pending_summary("block", {"id": task_id, "round": round_number,
                                               "title": entry.get("title"),
                                               "status": entry.get("status"),
                                               "workerSessionId": entry.get("workerSessionId")},
                                     reason=reason, lastActivityAt=entry.get("lastActivityAt"),
                                     detail=entry.get("detail"), notifyState="pending")
                if attempts >= MAX_NOTIFY_ATTEMPTS:
                    append_notify_entry(block_notify_path(), dict(base, state="dead", at=iso_now(), reason=reason))
                    return {"state": "dead", "taskId": task_id, "key": key, "error": reason}
                return {"state": "pending", "taskId": task_id, "key": key, "error": reason}
            append_notify_entry(block_notify_path(), dict(base, state="sent", at=iso_now(), text=text))
            resolve_pending_summary(task_id=task_id, kinds=("block",))
            return {"state": "sent", "taskId": task_id, "key": key, "messageId": message_id}
    except FleetdError as error:
        if warnings is not None:
            warnings.append("block notice not queued: %s" % error)
        open_pending_summary("block", {"id": task_id, "round": round_number,
                                       "title": entry.get("title"),
                                       "status": entry.get("status"),
                                       "workerSessionId": entry.get("workerSessionId")},
                             reason="notify lock: %s" % error,
                             lastActivityAt=entry.get("lastActivityAt"),
                             detail=entry.get("detail"))
        return {"state": "pending", "taskId": task_id, "key": key, "error": str(error)}


# -- R4: digest -------------------------------------------------------------

def _digest_category(status):
    if status == "passed":
        return "completed"
    if status in ("failed", "paused"):
        return "failed"
    if status == "blocked":
        return "blocked"
    return "produced"


def _task_evidence_count(task):
    evidence = task.get("evidence")
    return len(evidence) if isinstance(evidence, list) else 0


def collect_digest(state, since, now=None, threshold_minutes=None, task_filter=None):
    """Changes since `since`: completed / failed / blocked / produced + pending."""
    now = now or datetime.datetime.now().astimezone()
    since_stamp = parse_iso_timestamp(since)
    if since_stamp is None:
        raise FleetdError("--since must be ISO-8601, e.g. 2026-11-30T10:00:00+08:00")
    since_ms = since_stamp.timestamp()
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    completed, failed, blocked, produced = [], [], [], []
    seen = set()
    for task in tasks:
        if not isinstance(task, dict):
            continue
        task_id = str(task.get("id", "")).upper()
        if task_filter and task_id not in task_filter:
            continue
        stamp = parse_iso_timestamp(task.get("updatedAt") or task.get("reportedAt"))
        if stamp is None or stamp.timestamp() < since_ms - 1.0:
            continue
        status = str(task.get("status") or "")
        item = {
            "taskId": task_id,
            "title": task.get("title") or "",
            "status": status,
            "round": task.get("round") or 0,
            "workerSessionId": task.get("workerSessionId") or "",
            "updatedAt": iso_from_ms(int(stamp.timestamp() * 1000)),
            "note": task.get("note") or "",
            "evidenceCount": _task_evidence_count(task),
            "acceptance": task.get("acceptance") if isinstance(task.get("acceptance"), dict) else {},
        }
        category = _digest_category(status)
        if category == "completed":
            completed.append(item)
        elif category == "failed":
            failed.append(item)
        elif category == "blocked":
            blocked.append(item)
        else:
            produced.append(item)
        seen.add(task_id)
    # A worker that finished but never wrote a card still changed state: the
    # host's turn-end ledger is the only durable trace. Surface it as
    # "completed awaiting acceptance" instead of losing it because state.json
    # still says running.
    for entry in _read_jsonl(wake_ledger_path()):
        if entry.get("state") != "sent" or entry.get("via") != "turn-end":
            continue
        stamp = parse_iso_timestamp(entry.get("at"))
        if stamp is None or stamp.timestamp() < since_ms - 1.0:
            continue
        task_id = str(entry.get("taskId", "")).upper()
        if not task_id:
            continue
        if task_filter and task_id not in task_filter:
            continue
        existing = next((item for item in completed if item.get("taskId") == task_id), None)
        if existing is not None:
            continue
        if task_id in seen:
            terminal = [item for item in completed + failed + blocked
                        if item.get("taskId") == task_id]
            if terminal:
                continue
            produced = [item for item in produced if item.get("taskId") != task_id]
        completed.append({
            "taskId": task_id,
            "title": "",
            "status": "awaiting-acceptance",
            "round": entry.get("round") or 0,
            "workerSessionId": entry.get("workerSessionId") or "",
            "updatedAt": iso_from_ms(int(stamp.timestamp() * 1000)),
            "note": "worker 已结束本轮但未写卡（turn-end 通知已送达）",
            "evidenceCount": 0,
            "acceptance": {},
            "source": "turn-end",
        })
        seen.add(task_id)
    # A stalled card may not have been re-reported, so its state.json timestamp
    # is old. The detection itself is the change worth surfacing.
    detected, skipped, stats = detect_blocked_tasks(
        tasks, commander=state.get("commanderSessionId"),
        threshold_minutes=threshold_minutes, now=now, task_filter=task_filter)
    for entry in detected:
        stamp = parse_iso_timestamp(entry.get("lastActivityAt") or entry.get("detectedAt"))
        if stamp is not None and stamp.timestamp() < since_ms - 1.0:
            continue
        entry = dict(entry, category="blocked")
        if entry["taskId"] in seen:
            blocked = [item for item in blocked if item.get("taskId") != entry["taskId"]]
            # A running card that is also reported this window belongs to the
            # actionable "blocked" bucket, not to a vanilla "new output" row.
            produced = [item for item in produced if item.get("taskId") != entry["taskId"]]
        blocked.append(entry)
        seen.add(entry["taskId"])
    # T369: a stalled card is current state, not a change since `since`; list
    # every card the last patrol marked so `digest` keeps showing ⚠stalled until
    # the worker resumes (then the mark is cleared and the row disappears).
    stalled = []
    now_ms = int(now.timestamp() * 1000)
    for task in tasks:
        if not isinstance(task, dict):
            continue
        task_id = str(task.get("id", "")).upper()
        if task_filter and task_id not in task_filter:
            continue
        anchor = task.get("stalledAt")
        if not isinstance(anchor, str) or anchor.strip() == "":
            continue
        stamp = parse_iso_timestamp(anchor)
        if stamp is None:
            continue
        status = str(task.get("status") or "")
        if status in REPORT_TERMINAL_STATUSES or task.get("archivedAt"):
            continue
        stalled.append({
            "taskId": task_id,
            "title": task.get("title") or "",
            "status": status,
            "round": task.get("round") or 0,
            "workerSessionId": task.get("workerSessionId") or "",
            "stalledAt": iso_from_ms(int(stamp.timestamp() * 1000)),
            "ageMinutes": round(max(0.0, (now_ms - stamp.timestamp() * 1000) / 60000.0), 1),
            "reason": task.get("stalledReason") or "no-activity",
            "key": task.get("stalledNotifyKey") or "",
        })
    stalled.sort(key=lambda item: (-item["ageMinutes"], item["taskId"]))
    if stalled:
        # One incident, one row: the same mid-turn silence must not be listed as
        # both "阻塞" (the old no-activity detector) and "停摆" (the card mark).
        stalled_ids = {item["taskId"] for item in stalled}
        blocked = [item for item in blocked
                   if str(item.get("taskId", "")).upper() not in stalled_ids]
    pending = []
    for entry in read_pending_summary():
        stamp = parse_iso_timestamp(entry.get("at") or entry.get("updatedAt"))
        if stamp is not None and stamp.timestamp() < since_ms - 1.0:
            continue
        pending.append(entry)
    notices = []
    for entry in _read_jsonl(block_notify_path()):
        if entry.get("state") != "sent":
            continue
        stamp = parse_iso_timestamp(entry.get("at"))
        if stamp is not None and stamp.timestamp() >= since_ms - 1.0:
            notices.append(entry)
    return {
        "ok": True,
        "since": since_stamp.isoformat(timespec="seconds"),
        "generatedAt": now.isoformat(timespec="seconds"),
        "completed": completed,
        "failed": failed,
        "blocked": blocked,
        "stalled": stalled,
        "produced": produced,
        "pending": pending,
        "blockNotices": notices,
        "blockedSkipped": skipped,
        "stats": stats,
        "counts": {
            "completed": len(completed),
            "failed": len(failed),
            "blocked": len(blocked),
            "stalled": len(stalled),
            "produced": len(produced),
            "pending": len(pending),
            "total": len(completed) + len(failed) + len(blocked) + len(produced),
        },
    }


def read_digest_cursor():
    try:
        with open(digest_cursor_path(), "r", encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def write_digest_cursor(payload):
    try:
        with file_lock(os.path.join(HOME, "digest-cursor.lock"), timeout=2.0):
            tmp = digest_cursor_path() + ".tmp-%d" % os.getpid()
            with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, digest_cursor_path())
    except (OSError, FleetdError):
        pass


def resolve_digest_since(explicit):
    since = parse_iso_timestamp(explicit)
    if since is not None:
        return since, "explicit"
    cursor = read_digest_cursor().get("lastRunAt")
    since = parse_iso_timestamp(cursor)
    if since is not None:
        return since, "cursor"
    # First run: a bounded 24h window beats "everything since the epoch".
    return (datetime.datetime.now().astimezone() - datetime.timedelta(hours=24)), "default-24h"


def print_digest(payload):
    print("Fleet digest since %s (generated %s)" % (payload["since"], payload["generatedAt"]))
    labels = (("completed", "完成"), ("failed", "失败"), ("blocked", "阻塞"), ("produced", "新产出"))
    for key, label in labels:
        items = payload.get(key) or []
        print("%s %d:" % (label, len(items)))
        for item in items:
            detail = ""
            if item.get("reason"):
                detail = "  原因=%s" % item["reason"]
            if item.get("note"):
                detail += "  note=%s" % str(item["note"])[:120]
            if item.get("evidenceCount"):
                detail += "  evidence=%s" % item["evidenceCount"]
            print("  %s  %s  round=%s  %s%s" % (
                item.get("taskId"), item.get("status"), item.get("round"),
                item.get("title", ""), detail))
    stalled = payload.get("stalled") or []
    print("停摆 %d:" % len(stalled))
    for item in stalled:
        age = item.get("ageMinutes")
        label = "⚠stalled(%s)" % (_fmt_age(age) if age is not None else "?")
        print("  %s  %s  %s  round=%s  %s" % (
            item.get("taskId"), item.get("status"), label,
            item.get("round"), item.get("reason") or ""))
    pending = payload.get("pending") or []
    print("待办摘要 %d:" % len(pending))
    for item in pending:
        print("  %s  %s  %s" % (item.get("taskId"), item.get("kind"),
                                item.get("reason") or ""))
    return payload


# -- R5: unreported reminder ------------------------------------------------

def _sent_times(entries):
    latest = {}
    for entry in entries:
        if entry.get("state") != "sent":
            continue
        stamp = parse_iso_timestamp(entry.get("at"))
        if stamp is None:
            continue
        key = str(entry.get("taskId", "")).upper()
        if key and (key not in latest or stamp > latest[key]):
            latest[key] = stamp
    return latest


def _task_is_terminal_or_archived(task):
    """True when a reminder/block notice must be dropped for this card."""
    if not isinstance(task, dict):
        return True
    if task.get("archivedAt"):
        return True
    return str(task.get("status") or "") in REPORT_TERMINAL_STATUSES


def _task_by_id(state, task_id):
    tasks = state.get("tasks") if isinstance(state, dict) and isinstance(state.get("tasks"), list) else []
    wanted = str(task_id).upper()
    for task in tasks:
        if isinstance(task, dict) and str(task.get("id", "")).upper() == wanted:
            return task
    return None


def resolve_reminder_entries(task_id, round_number, reason, ledger=None):
    """Close every unresolved reminder key for one task+round (including old keys)."""
    resolved = []
    entries = read_notify_entries(reminder_ledger_path()) if ledger is None else ledger
    for key, entry in entries.items():
        if not isinstance(entry, dict):
            continue
        if entry.get("state") not in ("pending", "sent"):
            continue
        if str(entry.get("taskId", "")).upper() != str(task_id).upper():
            continue
        if int(entry.get("round") or 0) != int(round_number or 0):
            continue
        append_notify_entry(reminder_ledger_path(), {
            "key": key,
            "taskId": str(task_id).upper(),
            "round": int(round_number or 0),
            "state": "resolved",
            "reason": reason,
            "at": iso_now(),
            "resolvedAt": iso_now(),
        })
        resolved.append(key)
    if resolved:
        resolve_pending_summary(task_id=task_id, kinds=("unreported",), reason=reason)
    return resolved


def resolve_stale_reminders(state):
    """Resolve unanswered reminders whose card is already terminal/archived/gone."""
    resolved = []
    entries = read_notify_entries(reminder_ledger_path())
    for key, entry in entries.items():
        if not isinstance(entry, dict) or entry.get("state") not in ("pending", "sent"):
            continue
        task = _task_by_id(state, entry.get("taskId"))
        if not _task_is_terminal_or_archived(task):
            continue
        resolved.extend(resolve_reminder_entries(
            entry.get("taskId"), entry.get("round"),
            "stale: task is terminal/archived (delivery revalidation)",
            ledger={key: entry}))
    return resolved


def compute_unreported(tasks, minutes=None, now=None, task_filter=None,
                       blocked=None, state=None):
    """Completed/blocked cards older than `minutes` with no delivered notice."""
    minutes = unreported_minutes_from_env() if minutes is None else max(0.0, float(minutes))
    now = now or datetime.datetime.now().astimezone()
    task_filter = task_filter or set()
    delivered_reports = _sent_times(_read_jsonl(notify_ledger_path()))
    delivered_blocks = _sent_times(_read_jsonl(block_notify_path()))
    if blocked is None:
        blocked, _skipped, _stats = detect_blocked_tasks(
            tasks, commander=(state or {}).get("commanderSessionId"),
            now=now, task_filter=task_filter)
    blocked_by_id = {str(item.get("taskId", "")).upper(): item for item in blocked}
    items = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        task_id = str(task.get("id", "")).upper()
        if task_filter and task_id not in task_filter:
            continue
        if _task_is_terminal_or_archived(task):
            continue
        status = str(task.get("status") or "")
        blocked_item = blocked_by_id.get(task_id)
        # T369: a stalled notice already told the lead about this epoch; an
        # "unreported" reminder would be the second message for one incident.
        if blocked_item is not None:
            stalled_key = lifecycle().stalled_epoch_key(
                task_id, blocked_item.get("round"), blocked_item.get("lastActivityMs"))
            if str(task.get("stalledNotifyKey") or "") == stalled_key:
                continue
        # R5 covers work that is waiting for the commander (completed but not
        # accepted, blocked, or bounced). A passed/failed/archived card is done:
        # a reminder sent before the operator updated it must not be re-sent.
        if status not in ("verifying", "needs_decision", "rework", "blocked") \
                and blocked_item is None:
            continue
        stamp = parse_iso_timestamp(
            (blocked_item or {}).get("lastActivityAt")
            or task.get("updatedAt") or task.get("reportedAt"))
        if stamp is None:
            continue
        age = (now - stamp).total_seconds() / 60.0
        if age < minutes:
            continue
        delivered_at = max(
            [value for value in (delivered_reports.get(task_id), delivered_blocks.get(task_id))
             if value is not None],
            default=None,
        )
        if delivered_at is not None and delivered_at.timestamp() >= stamp.timestamp() - 2.0:
            continue
        kind = "block" if (status == "blocked" or blocked_item is not None) else status
        items.append({
            "taskId": task_id,
            "title": task.get("title") or "",
            "status": status,
            "round": task.get("round") or 0,
            "workerSessionId": task.get("workerSessionId") or "",
            "kind": kind,
            "reason": (blocked_item or {}).get("reason")
            or ("%s 已 %s 分钟" % (status, int(age))),
            "lastActivityAt": stamp.isoformat(timespec="seconds"),
            "ageMinutes": round(age, 1),
            "detail": (blocked_item or {}).get("detail") or "",
        })
    return items


def reminder_key(item):
    """Stable one-unresolved-reminder key per card+round (not per activity time)."""
    return "REMINDER:%s:%d" % (str(item.get("taskId", "")).upper(),
                               int(item.get("round") or 0))


def find_unresolved_reminder(ledger, task_id, round_number):
    """Any sent/pending reminder for this card+round, including legacy keys."""
    task_key = str(task_id).upper()
    round_key = int(round_number or 0)
    for entry in ledger.values():
        if not isinstance(entry, dict) or entry.get("state") not in ("pending", "sent"):
            continue
        if str(entry.get("taskId", "")).upper() != task_key:
            continue
        if int(entry.get("round") or 0) != round_key:
            continue
        return entry
    return None


def reminder_text(item):
    return ("【Fleet 提醒】%s 第%s轮 状态=%s 已 %.0f 分钟未汇报（原因=%s）；"
            "请立即运行 fleetd digest 查看变化并主动汇报。" % (
                item.get("taskId"), item.get("round") or 0, item.get("status"),
                float(item.get("ageMinutes") or 0), item.get("reason") or "-"))


def remind_unreported(items, commander_session_id, warnings=None, state=None):
    """One unresolved reminder per card+round; re-check the card before delivery."""
    results = []
    ledger = read_notify_entries(reminder_ledger_path())
    for item in items:
        task_id = str(item.get("taskId", "")).upper()
        round_number = int(item.get("round") or 0)
        # Delivery-time revalidation: the card may have been accepted/archived
        # between the scan and this send. A terminal card is dropped and every
        # unresolved reminder key for it is marked `resolved`.
        if state is not None:
            current = _task_by_id(state, task_id)
            if _task_is_terminal_or_archived(current):
                resolved = resolve_reminder_entries(
                    task_id, round_number,
                    "resolved: task is terminal/archived before delivery")
                results.append({"taskId": task_id, "state": "resolved",
                                "reason": "task-terminal", "resolvedKeys": resolved})
                continue
        previous = find_unresolved_reminder(ledger, task_id, round_number)
        if previous is not None:
            # One unresolved reminder per card+round, even if lastActivityAt
            # changed or a legacy timestamped key exists.
            continue
        task = {"id": task_id, "round": round_number,
                "title": item.get("title"), "status": item.get("status"),
                "workerSessionId": item.get("workerSessionId")}
        pinned = open_pending_summary("unreported", task, reason=item.get("reason"),
                                      lastActivityAt=item.get("lastActivityAt"),
                                      ageMinutes=item.get("ageMinutes"),
                                      detail=item.get("detail"))
        if not isinstance(commander_session_id, str) or commander_session_id.strip() == "":
            results.append({"taskId": task_id, "state": "skipped",
                            "reason": "no commander session pinned", "pending": pinned.get("key")})
            continue
        key = reminder_key(item)
        message_id = "fleet-reminder-" + key.replace(":", "-").lower()
        attempts = int(previous.get("attempts") or 0) + 1 if previous and previous.get("state") == "pending" else 1
        base = {"key": key, "taskId": task_id, "round": round_number,
                "messageId": message_id, "sessionId": commander_session_id,
                "via": "reminder", "attempts": attempts}
        try:
            enqueue_relay_notice(commander_session_id, reminder_text(item), message_id, {
                "source": "fleet-reminder", "taskId": task_id,
                "round": round_number, "kind": "unreported",
                "ledger": "reminder", "ledgerKey": key,
            })
        except OSError as error:
            reason = "relay queue write failed: %s" % error
            append_notify_entry(reminder_ledger_path(), dict(base, state="pending", at=iso_now(), error=reason))
            if warnings is not None:
                warnings.append("unreported reminder not queued: %s" % error)
            results.append({"taskId": task_id, "state": "pending", "error": reason})
            continue
        # One terminal line per reminder key: the pinned pending-summary entry is
        # the durable "still open" marker, so the ledger does not need a
        # pre-write `pending` line for a successful send (that looked like a
        # duplicate write to the operator and is only meaningful on failure).
        append_notify_entry(reminder_ledger_path(), dict(base, state="sent", at=iso_now(),
                                                        text=reminder_text(item)))
        results.append({"taskId": task_id, "state": "sent", "messageId": message_id})
    return results


def patrol_once(minutes=None, notify=True, task_filter=None, now=None,
                threshold_minutes=None, dry_run=False, stalled_minutes=None):
    """One proactive pass: detect blocks, notify the commander, remind unreported."""
    try:
        state = _decode_state(_read_state_bytes())
    except FleetdError:
        state = empty_state()
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    commander = state.get("commanderSessionId")
    resolved_stale = resolve_stale_reminders(state) if notify else []
    blocked, skipped, stats = detect_blocked_tasks(
        tasks, commander=commander, threshold_minutes=threshold_minutes,
        now=now, task_filter=task_filter)
    block_results = []
    if notify:
        with_warnings = []
        for entry in blocked:
            block_results.append(notify_blocked(entry, commander, warnings=with_warnings,
                                                state=state))
        if with_warnings:
            skipped = list(skipped) + [{"reason": warning} for warning in with_warnings]
    unreported = compute_unreported(tasks, minutes=minutes, now=now,
                                    task_filter=task_filter, blocked=blocked, state=state)
    reminder_results = []
    if notify and unreported:
        reminder_results = remind_unreported(unreported, commander, state=state)
    # Silent-worker net: the same 2-strike rule `sweep` uses, so the watch loop
    # (which only runs patrol) still nudges a worker that ended its turn silently.
    # `reported`/`cleared` record the cards that were written after the turn end
    # (lead代写 included), so the output says why no alert fired.
    silence = {"strikes": lifecycle().sweep_strikes(None),
               "observed": [], "waiting": [], "nudged": [], "skipped": [],
               "reported": [], "cleared": [], "warnings": []}
    try:
        silence = lifecycle().patrol_silence(
            sys.modules[__name__], state, notify=notify, now=now, minutes=None,
            record=not dry_run)
    except (FleetdError, OSError) as error:
        silence["warnings"].append("silence net failed: %s" % error)
    # T369: worker still mid-turn but silent past the threshold -> mark the card
    # and tell the lead once per (taskId, round, last-event) epoch. `--dry-run`
    # never writes state; a later session event clears the mark on the next pass.
    stalled = {"minutes": lifecycle().stalled_minutes(stalled_minutes),
               "detected": [], "marked": [], "notified": [], "cleared": [],
               "skipped": [], "warnings": []}
    try:
        detected, stalled_skipped = lifecycle().detect_stalled_workers(
            sys.modules[__name__], tasks, minutes=stalled_minutes, now=now,
            task_filter=task_filter)
        stalled["detected"] = detected
        if not dry_run:
            applied = apply_stalled_marks(
                detected, notify=notify, commander=commander,
                minutes=stalled_minutes, now=now, task_filter=task_filter)
            for key in ("marked", "cleared", "notified", "skipped"):
                stalled[key] = applied[key]
            stalled["warnings"].extend(applied["warnings"])
        else:
            stalled["skipped"] = [{"taskId": item["taskId"], "reason": "dry-run: not recorded"}
                                  for item in detected]
    except (FleetdError, OSError) as error:
        stalled["warnings"].append("stalled detection failed: %s" % error)
    return {
        "ok": True,
        "generatedAt": (now or datetime.datetime.now().astimezone()).isoformat(timespec="seconds"),
        "thresholdMinutes": (block_minutes_from_env() if threshold_minutes is None
                             else threshold_minutes),
        "unreportedMinutes": (unreported_minutes_from_env() if minutes is None else minutes),
        "stats": stats,
        "blocked": blocked,
        "skipped": skipped,
        "blockNotified": block_results,
        "unreported": unreported,
        "reminded": reminder_results,
        "resolvedStale": resolved_stale,
        "silence": silence,
        "stalled": stalled,
        "pendingSummary": read_pending_summary(),
    }


def command_digest(args):
    try:
        state = _decode_state(_read_state_bytes())
    except FleetdError as error:
        print("digest: %s" % error, file=sys.stderr)
        return 1
    try:
        since, source = resolve_digest_since(getattr(args, "since", None))
    except FleetdError as error:
        print("digest: %s" % error, file=sys.stderr)
        return 1
    task_filter = {normalize_task_id(value) for value in getattr(args, "task", None) or []}
    now = datetime.datetime.now().astimezone()
    try:
        payload = collect_digest(state, since.isoformat(timespec="seconds"), now=now,
                                 threshold_minutes=getattr(args, "minutes", None),
                                 task_filter=task_filter)
    except FleetdError as error:
        print("digest: %s" % error, file=sys.stderr)
        return 1
    payload["sinceSource"] = source
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=True, indent=2))
    else:
        print_digest(payload)
    write_digest_cursor({"lastRunAt": payload["generatedAt"], "since": payload["since"]})
    return 0


def command_patrol(args):
    dry_run = bool(getattr(args, "dry_run", False))
    try:
        payload = patrol_once(
            minutes=getattr(args, "minutes", None),
            notify=not (getattr(args, "no_notify", False) or dry_run),
            task_filter={normalize_task_id(value) for value in getattr(args, "task", None) or []},
            dry_run=dry_run,
            stalled_minutes=getattr(args, "stalled_minutes", None),
        )
    except FleetdError as error:
        print("patrol: %s" % error, file=sys.stderr)
        return 1
    payload["dryRun"] = dry_run
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=True, indent=2))
        return 0
    blocked = payload["blocked"]
    unreported = payload["unreported"]
    prefix = "[dry-run] " if dry_run else ""
    print(prefix + "patrol: blocked=%d unreported=%d stalled=%d pending=%d (threshold=%g min, unreported=%g min)"
          % (len(blocked), len(unreported), len((payload.get("stalled") or {}).get("detected") or []),
             len(payload["pendingSummary"]),
             payload["thresholdMinutes"], payload["unreportedMinutes"]))
    for item in blocked:
        print("  blocked %s round=%s reason=%s last=%s"
              % (item["taskId"], item.get("round"), item.get("reason"),
                 item.get("lastActivityAt") or "-"))
    for item in unreported:
        print("  unreported %s status=%s age=%.0fm reason=%s"
              % (item["taskId"], item.get("status"), item.get("ageMinutes") or 0,
                 item.get("reason") or "-"))
    for item in payload["blockNotified"]:
        print("  notify %s -> %s" % (item.get("taskId"), item.get("state")))
    for item in payload["reminded"]:
        print("  remind %s -> %s" % (item.get("taskId"), item.get("state")))
    lifecycle().print_silence(payload.get("silence") or {}, prefix="  ")
    print_stalled(payload.get("stalled") or {}, prefix="  ")
    if not blocked and not unreported and not (payload.get("stalled") or {}).get("detected"):
        print("  nothing needs the commander's attention")
    return 0


def _round_of(value):
    """`--round` as an int, or None when it is not a plain positive integer."""
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 1 else None


def apply_report(task_id, status, title=None, acceptance=None, note=None, evidence=None,
                 worker=None, round_number=None, reporter=None, force=False,
                 dry_run=False, strict_evidence=False, lock_timeout=None, objects=None,
                 workspace=None, waiting_on=None, owner=None, next_action=None, strict=False):
    """Read-modify-write one task card under `state.lock`.

    Returns a result dict (never a bare task) so the CLI can show the dry-run
    diff and machine consumers get `before/after/changed`.
    """
    task_id = normalize_task_id(task_id)
    timeout = report_lock_timeout() if lock_timeout is None else max(0.05, float(lock_timeout))
    with file_lock(state_lock_path(), timeout=timeout):
        index = None
        if worker is not None and isinstance(worker, str) and worker.strip() != "":
            index = session_dir_index()
        for attempt in range(1, REPORT_WRITE_ATTEMPTS + 1):
            raw_before = _read_state_bytes()
            state = _decode_state(raw_before)
            now_iso = iso_now()
            warnings = []
            # T379: resolve the emitter ONCE per attempt and use the same value
            # for the card and for the wake-up guard, so a worker's report can
            # never be written as "the commander reported".
            reporter_value = reporter
            if reporter_value is None:
                reporter_value = default_reporter(state.get("commanderSessionId"))
            task, before, changed = report_task_update(
                state, task_id, status, title=title, acceptance=acceptance, note=note,
                evidence=evidence, worker=worker, round_number=round_number,
                reporter=reporter_value, force=force, strict_evidence=strict_evidence,
                index=index, now_iso=now_iso, warnings=warnings, objects=objects,
                workspace=workspace, waiting_on=waiting_on,
                owner=owner, next_action=next_action, strict=strict,
            )
            result = {
                "ok": True,
                "dryRun": bool(dry_run),
                "taskId": task["id"],
                "created": before is None,
                "changed": changed,
                "before": before,
                "task": task,
                "stateFile": state_path(),
                "warnings": warnings,
                "attempts": attempt,
                "staleRound": bool(
                    round_number is not None and before is not None
                    and _round_of(round_number) is not None
                    and _round_of(round_number) < (int(before.get("round") or 0))),
            }
            if dry_run:
                return result
            _replace_task_in_state(state, task, now_iso)
            new_tasks = state["tasks"]
            try:
                written = _write_state_atomic(state, guard_raw=raw_before)
            except OSError as error:
                raise FleetdError("cannot write %s: %s" % (state_path(), error))
            if written:
                if result["staleRound"]:
                    # A stale report merged informational fields only: leave the
                    # report ledger and the wake ledger untouched.
                    result["notify"] = {"state": "skipped", "reason": "stale-round"}
                    return result
                remember_report_authority(task_id, now_iso, new_tasks, result["warnings"], task)
                # A report is exactly the proof the silent-worker net waits for.
                # Clear the strikes for this card even when the reporter is the
                # lead (`--owner lead`), a non-worker alias, or a `--force`
                # revive: otherwise the next sweep could still nudge from stale
                # counts while the card already says "reported".
                try:
                    cleared = lifecycle().clear_silence_strikes(
                        sys.modules[__name__], task_id,
                        reason="report %s at %s" % (task_id, now_iso))
                except (FleetdError, OSError) as error:
                    result["warnings"].append("silence strikes not cleared: %s" % error)
                else:
                    if cleared:
                        result["silenceCleared"] = cleared
                # Wake the commander on the next relay tick (hook + next-turn
                # delivery); one notice per taskId+round, retried on failure.
                # The wake-up guard needs the REAL emitter: the card's
                # reporterSessionId may have been kept from a previous round so
                # the host sanitizer does not blank the worker binding. T379:
                # that emitter is `--reporter`, else `$DSH_SESSION_ID`, else the
                # commander — the same resolution the card got above.
                result["notify"] = notify_report(
                    task, state.get("commanderSessionId"), via="report",
                    warnings=result["warnings"], reporter=reporter_value,
                )
                if result["notify"].get("state") in ("pending", "dead"):
                    result["warnings"].append("commander wake %s: %s"
                                              % (result["notify"]["state"],
                                                 result["notify"].get("error")))
                elif (result["notify"].get("state") == "skipped"
                        and result["notify"].get("reason") == "no commander session pinned"):
                    # Self/no-worker skips are normal; only an unpinned commander
                    # is worth telling the operator about.
                    result["warnings"].append("commander wake skipped: %s"
                                              % result["notify"].get("reason"))
                retry_pending_notifications(
                    tasks=new_tasks, commander_session_id=state.get("commanderSessionId"),
                    warnings=result["warnings"],
                )
                return result
        raise FleetdError("state.json kept changing; gave up after %d attempts" % REPORT_WRITE_ATTEMPTS)


def report_payload(result):
    return {
        "ok": True,
        "dryRun": result["dryRun"],
        "taskId": result["taskId"],
        "created": result["created"],
        "changed": result["changed"],
        "before": result["before"],
        "after": result["task"],
        "stateFile": result["stateFile"],
        "warnings": result["warnings"],
        # How the commander wake-up was handed off: sent/duplicate/pending/dead.
        "notify": result.get("notify"),
    }


def command_report(args):
    """Exit codes: 0 written (or dry-run), 1 invalid input, 3 state/lock failure.

    Display must never turn a successful write into a failure: on a GBK console
    (cp936, the default on zh-CN Windows) the check-mark line raised
    UnicodeEncodeError after state.json had already been written. The human line
    is ASCII-only and the JSON is ASCII-escaped; as a last resort both streams
    replace unencodable characters instead of raising.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    workspace_value = None
    waiting_on_value = None
    try:
        if getattr(args, "workspace", None) is not None:
            workspace_value = normalize_workspace(args.workspace)
        if getattr(args, "waiting_on", None) is not None:
            waiting_on_value = normalize_waiting_on(args.waiting_on)
    except ReportError as error:
        print("report: %s" % error, file=sys.stderr)
        return 1
    try:
        result = apply_report(
            task_id=args.task, status=args.status, title=args.title,
            acceptance=args.acceptance, note=args.note, evidence=args.evidence,
            worker=args.worker, round_number=getattr(args, "round_number", None),
            reporter=args.reporter, force=args.force, dry_run=args.dry_run,
            strict_evidence=getattr(args, "strict_evidence", False),
            objects=getattr(args, "object", None),
            workspace=workspace_value, waiting_on=waiting_on_value,
            owner=getattr(args, "owner", None),
            next_action=getattr(args, "next_action", None),
            strict=getattr(args, "strict", False),
        )
    except ReportError as error:
        print("report: %s" % error, file=sys.stderr)
        return 1
    except FleetdError as error:
        print("report: error: %s" % error, file=sys.stderr)
        return 3
    except OSError as error:
        # Unreadable state.json / unwritable state.lock are state failures (3),
        # not invalid input (1): automation must be able to tell them apart.
        print("report: state/lock error: %s" % error, file=sys.stderr)
        return 3
    for warning in result["warnings"]:
        print("warn: %s" % warning, file=sys.stderr)
    if args.json:
        print(json.dumps(report_payload(result), ensure_ascii=True, indent=2))
        return 0
    task = result["task"]
    acceptance = task.get("acceptance") or {}
    if result["dryRun"]:
        print("dry-run: %s %s (state not written)"
              % (result["taskId"], "created" if result["created"] else "updated"))
        print("  changed: %s" % (", ".join(result["changed"]) or "(none)"))
        print("  after:   %s" % json.dumps(task, ensure_ascii=True, sort_keys=True))
        return 0
    print("%s %s  status=%s  round=%s  passed=%s  failed=%s%s" % (
        "created" if result["created"] else "updated",
        result["taskId"], task.get("status"), task.get("round"),
        acceptance.get("passed", 0), acceptance.get("failed", 0),
        ("  worker=" + task["workerSessionId"]) if task.get("workerSessionId") else "",
    ))
    if result["changed"]:
        print("  changed: %s" % ", ".join(result["changed"]))
    if task.get("workspace"):
        print("  workspace: %s" % task["workspace"])
    if task.get("waiting_on"):
        print("  waiting_on: %s" % WAITING_ON_VALUES.get(task["waiting_on"], task["waiting_on"]))
    if task.get("owner"):
        print("  owner:   %s" % task["owner"])
    if task.get("next_action"):
        print("  next:    %s" % _short(task["next_action"], 90))
    print("  state:   %s" % result["stateFile"])
    return 0


# ---------------------------------------------------------------------------
# Archive / restore (visibility without deletion)
#
# `archivedAt` is a durable mark on the card; the host timer and the client
# filter both read it, and neither they nor `archive` ever remove a task.
#   * archive: state write only. `updatedAt` is NOT touched, so the card keeps
#     its age and round; a new report or an explicit restore is the way back.
#   * restore: clear `archivedAt` and bump `updatedAt`, otherwise the host's
#     sweep would immediately re-archive the same old terminal card. The bump
#     changes the report-authority anchor (`reportedAt == updatedAt` is what
#     proves the card still holds what `report` wrote), so restore re-anchors
#     that entry in the same step; archive only mirrors `archivedAt` into it.
# Cards written by the chat parser have no authority entry and need none.
#
# T228 gate: `archive` is the human "this is done, fold it" action, so it now
# requires proof that the user saw the result and said OK. `fleetd confirm`
# stamps `userConfirmedAt`; `archive --user-confirmed` does both in one write.
# Without that stamp `archive` exits 1 and the card stays passed/verifying.
# `--force --reason "..."` is the only bypass; every use is appended to
# `archive-overrides.jsonl` so the exception is auditable. `--restore` is not
# gated (it is the recovery path, and refusing it would trap the card).
# ---------------------------------------------------------------------------

ARCHIVE_OVERRIDES_FILE = "archive-overrides.jsonl"
MAX_ARCHIVE_REASON = 500


def archive_overrides_path():
    """Append-only audit ledger for `archive --force` exceptions."""
    return os.path.join(HOME, ARCHIVE_OVERRIDES_FILE)


class ArchiveConfirmationError(ReportError):
    """Archive refused: the card has no userConfirmedAt (T228)."""


def _user_confirmed_at(task):
    stamp = task.get("userConfirmedAt") if isinstance(task, dict) else None
    return stamp if isinstance(stamp, str) and stamp.strip() != "" else ""


def _sync_archive_authority(task, tasks, anchor_iso, restore, warnings):
    """Keep report-authority.json consistent with an archive/restore write.

    Without this, a restore's `updatedAt` bump would break the coverage rule
    (`reportedAt == updatedAt`) and the next chat report could overwrite a
    report-owned card. Archive keeps the anchor and only records the flag.
    """
    task_id = str(task.get("id", "")).upper()
    authority = load_report_authority()
    entry = authority.get(task_id)
    # Only an explicit report owns the ledger entry. A spawn-only card must not
    # gain report authority here: the ledger would make report_owned_task() skip
    # its chat summaries forever (it has no report of its own yet).
    report_owned = task.get("source") == "fleetd-report" or isinstance(entry, dict)
    if not report_owned:
        return
    if restore:
        # Restore re-anchors reportedAt/updatedAt. Seed the note/evidence from
        # the existing ledger entry: the card itself may have lost those fields
        # in a host state round-trip, and remember_report_authority copies from
        # `task`, so re-anchoring with a bare card would erase them.
        merged = dict(task)
        restore_report_fields_from_ledger(merged, entry)
        remember_report_authority(task_id, anchor_iso, tasks, warnings, merged)
    elif not isinstance(entry, dict):
        # `source` says report-owned but the ledger entry is missing (a host
        # rewrite can drop unknown task fields). Recreate it anchored at the
        # UNCHANGED updatedAt: archive must not widen the coverage window.
        updated = task.get("updatedAt")
        anchor = updated if isinstance(updated, str) and updated != "" else anchor_iso
        remember_report_authority(task_id, anchor, tasks, warnings, task)
    authority = load_report_authority()
    entry = authority.get(task_id)
    if not isinstance(entry, dict):
        return
    archived = task.get("archivedAt")
    if isinstance(archived, str) and archived != "":
        entry["archivedAt"] = archived
    else:
        entry.pop("archivedAt", None)
    try:
        write_report_authority(authority)
    except OSError as error:
        warnings.append("report-authority.json not updated: %s" % error)


def archive_task(task_id, restore=False, now_iso=None, lock_timeout=None,
                 user_confirmed=False, force=False, reason=None):
    """Set/clear `archivedAt` on one card under `state.lock`; never deletes it.

    T228 gate: an unarchived card is only folded when it carries
    `userConfirmedAt` (set by `fleetd confirm` or `archive --user-confirmed`).
    Refusal raises ArchiveConfirmationError before any write, so the card keeps
    its passed/verifying state. `force` requires a non-empty `reason` and
    appends one audit line to `archive-overrides.jsonl`; `restore` is ungated.

    Returns a result dict, including `changed` so an idempotent repeat is
    observable. Unknown task ids raise ReportError (operator error), matching
    the `report` command's exit-code split.
    """
    task_id = normalize_task_id(task_id)
    reason = " ".join(str(reason or "").split())
    if force and not reason:
        raise ReportError('archive --force requires --reason "..." so the exception is auditable')
    if len(reason) > MAX_ARCHIVE_REASON:
        raise ReportError("--reason is too long (%d chars; max %d)"
                          % (len(reason), MAX_ARCHIVE_REASON))
    timeout = report_lock_timeout() if lock_timeout is None else max(0.05, float(lock_timeout))
    with file_lock(state_lock_path(), timeout=timeout):
        for attempt in range(1, REPORT_WRITE_ATTEMPTS + 1):
            raw_before = _read_state_bytes()
            state = _decode_state(raw_before)
            tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
            target = None
            for task in tasks:
                if isinstance(task, dict) and str(task.get("id", "")).upper() == task_id:
                    target = task
                    break
            if target is None:
                raise ReportError("task %s not found in %s" % (task_id, state_path()))
            now_iso = now_iso or iso_now()
            warnings = []
            current = target.get("archivedAt")
            archived_now = isinstance(current, str) and current != ""
            confirmed_now = _user_confirmed_at(target)
            forced = False
            if restore:
                changed = archived_now
                if changed:
                    target.pop("archivedAt", None)
                    # A restored card starts a new acceptance cycle; the old
                    # user confirmation must not authorize a later archive.
                    for confirmed_key in ("userConfirmedAt", "userConfirmedSource", "userConfirmedNote"):
                        target.pop(confirmed_key, None)
                    # Grace window: the 24h sweep must not refold the card at once.
                    target["updatedAt"] = now_iso
            else:
                if not archived_now and not confirmed_now and not user_confirmed and not force:
                    raise ArchiveConfirmationError(
                        "task %s has no userConfirmedAt: report the content+evidence to the user, "
                        "wait for an explicit OK, then run `fleetd confirm --task %s` "
                        "(or `fleetd archive --task %s --user-confirmed`); archiving refused "
                        '(use --force --reason "..." for an audited exception)'
                        % (task_id, task_id, task_id))
                changed = not archived_now
                if user_confirmed and not confirmed_now:
                    # One-step path: the caller is recording the user's explicit OK
                    # in the same write that folds the card.
                    target["userConfirmedAt"] = now_iso
                    target["userConfirmedSource"] = "archive --user-confirmed"
                    changed = True
                if not archived_now:
                    target["archivedAt"] = now_iso
                    if force and not confirmed_now:
                        forced = True
                        target["archiveForcedAt"] = now_iso
                        target["archiveForceReason"] = reason
            result = {
                "ok": True,
                "taskId": task_id,
                "restored": bool(restore),
                "changed": bool(changed),
                "archivedAt": None if restore else target.get("archivedAt"),
                "userConfirmedAt": target.get("userConfirmedAt"),
                "forced": forced,
                "overrideLog": None,
                "task": target,
                "stateFile": state_path(),
                "warnings": warnings,
                "attempts": attempt,
            }
            if not changed:
                return result
            state["version"] = 2
            state["tasks"] = tasks
            state["updatedAt"] = now_iso
            if _write_state_atomic(state, guard_raw=raw_before):
                _sync_archive_authority(target, tasks, now_iso, bool(restore), warnings)
                if forced:
                    audit_path = archive_overrides_path()
                    try:
                        _append_jsonl(audit_path, {
                            "at": now_iso,
                            "taskId": task_id,
                            "status": target.get("status"),
                            "title": target.get("title"),
                            "reason": reason,
                            "archivedAt": target.get("archivedAt"),
                            "via": "fleetd archive --force",
                        })
                    except OSError as error:
                        raise FleetdError(
                            "state archived but the --force audit log failed: %s" % error)
                    result["overrideLog"] = audit_path
                return result
        raise FleetdError("state.json kept changing; gave up after %d attempts"
                          % REPORT_WRITE_ATTEMPTS)


def confirm_task(task_id, note=None, now_iso=None, lock_timeout=None,
                 source="fleetd confirm"):
    """Stamp `userConfirmedAt` on one card: the explicit user OK `archive` requires.

    Idempotent: repeating keeps the first timestamp; `note` (what the user
    confirmed) is stored on the card and can be added later.
    """
    task_id = normalize_task_id(task_id)
    if note is not None:
        note = normalize_report_note(note).strip() or None
    timeout = report_lock_timeout() if lock_timeout is None else max(0.05, float(lock_timeout))
    with file_lock(state_lock_path(), timeout=timeout):
        for attempt in range(1, REPORT_WRITE_ATTEMPTS + 1):
            raw_before = _read_state_bytes()
            state = _decode_state(raw_before)
            tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
            target = None
            for task in tasks:
                if isinstance(task, dict) and str(task.get("id", "")).upper() == task_id:
                    target = task
                    break
            if target is None:
                raise ReportError("task %s not found in %s" % (task_id, state_path()))
            now_iso = now_iso or iso_now()
            confirmed_now = _user_confirmed_at(target)
            changed = False
            if not confirmed_now:
                target["userConfirmedAt"] = now_iso
                target["userConfirmedSource"] = source
                changed = True
            if note is not None and target.get("userConfirmedNote") != note:
                target["userConfirmedNote"] = note
                changed = True
            result = {
                "ok": True,
                "taskId": task_id,
                "changed": bool(changed),
                "alreadyConfirmed": bool(confirmed_now),
                "userConfirmedAt": target.get("userConfirmedAt"),
                "userConfirmedNote": target.get("userConfirmedNote"),
                "task": target,
                "stateFile": state_path(),
                "attempts": attempt,
            }
            if not changed:
                return result
            state["version"] = 2
            state["tasks"] = tasks
            state["updatedAt"] = now_iso
            if _write_state_atomic(state, guard_raw=raw_before):
                return result
        raise FleetdError("state.json kept changing; gave up after %d attempts"
                          % REPORT_WRITE_ATTEMPTS)


def archive_payload(result):
    return {
        "ok": True,
        "taskId": result["taskId"],
        "restored": result["restored"],
        "changed": result["changed"],
        "archivedAt": result["archivedAt"],
        "userConfirmedAt": result["task"].get("userConfirmedAt"),
        "forced": bool(result.get("forced")),
        "overrideLog": result.get("overrideLog"),
        "after": result["task"],
        "stateFile": result["stateFile"],
        "warnings": result["warnings"],
    }


def confirm_payload(result):
    return {
        "ok": True,
        "taskId": result["taskId"],
        "changed": result["changed"],
        "alreadyConfirmed": result["alreadyConfirmed"],
        "userConfirmedAt": result["userConfirmedAt"],
        "userConfirmedNote": result["userConfirmedNote"],
        "after": result["task"],
        "stateFile": result["stateFile"],
    }


def command_confirm(args):
    """Exit codes: 0 confirmed/unchanged, 1 invalid input or unknown task, 3 state failure."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    try:
        result = confirm_task(getattr(args, "task", ""), note=getattr(args, "note", None))
    except ReportError as error:
        print("confirm: %s" % error, file=sys.stderr)
        return 1
    except FleetdError as error:
        print("confirm: error: %s" % error, file=sys.stderr)
        return 3
    except OSError as error:
        print("confirm: state/lock error: %s" % error, file=sys.stderr)
        return 3
    if getattr(args, "json", False):
        print(json.dumps(confirm_payload(result), ensure_ascii=True, indent=2))
        return 0
    if not result["changed"]:
        print("unchanged %s (already user-confirmed at %s)"
              % (result["taskId"], result["userConfirmedAt"]))
        return 0
    print("confirmed %s  userConfirmedAt=%s  state=%s"
          % (result["taskId"], result["userConfirmedAt"], result["stateFile"]))
    return 0


def command_archive(args):
    """Exit codes: 0 written/unchanged, 1 invalid input/unknown task/gate, 3 state failure."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    try:
        result = archive_task(
            task_id=args.task,
            restore=bool(getattr(args, "restore", False)),
            user_confirmed=bool(getattr(args, "user_confirmed", False)),
            force=bool(getattr(args, "force", False)),
            reason=getattr(args, "reason", None),
        )
    except ReportError as error:
        print("archive: %s" % error, file=sys.stderr)
        return 1
    except FleetdError as error:
        print("archive: error: %s" % error, file=sys.stderr)
        return 3
    except OSError as error:
        print("archive: state/lock error: %s" % error, file=sys.stderr)
        return 3
    for warning in result["warnings"]:
        print("warn: %s" % warning, file=sys.stderr)
    if getattr(args, "json", False):
        print(json.dumps(archive_payload(result), ensure_ascii=True, indent=2))
        return 0
    if not result["changed"]:
        print("unchanged %s (%s)" % (
            result["taskId"], "not archived" if result["restored"] else "already archived"))
        return 0
    if result["restored"]:
        print("restored %s  state=%s" % (result["taskId"], result["stateFile"]))
    else:
        print("archived %s  archivedAt=%s  userConfirmedAt=%s  state=%s"
              % (result["taskId"], result["archivedAt"],
                 result["userConfirmedAt"] or "-", result["stateFile"]))
        if result.get("forced"):
            print("warn: archived with --force (audit: %s)" % result.get("overrideLog"),
                  file=sys.stderr)
    return 0


# ---------------------------------------------------------------------------
# Lifecycle garbage collection (`fleetd gc`)
#
# Rules live in `fleet_lifecycle` (shared with the watch loop and patrol):
#   * passed + older than --archive-hours (24h)        -> archive (kept, queryable)
# `gc` intentionally has ONE rule. `--stale-minutes` / `--paused-hours` /
# `--archive-paused` were never wired and are not accepted by the CLI;
# stale/paused hints live in `fleetd overview` / `fleetd inbox`, not here.
# Dry-run is the default; only `--apply` writes state.json (under state.lock).
# ---------------------------------------------------------------------------

def command_gc(args):
    """Exit codes: 0 clean, 2 drift (dry-run plan / skipped apply), 3 state failure."""
    return lifecycle().command_gc(sys.modules[__name__], args)


def load_offsets():
    try:
        with open(offsets_path(), "r", encoding="utf-8") as handle:
            raw = handle.read()
    except FileNotFoundError:
        return {"version": 1, "sessions": {}}, None
    try:
        offsets = json.loads(raw)
    except ValueError:
        # A corrupt offsets file is recoverable: full reread of every session.
        return {"version": 1, "sessions": {}}, None
    if not isinstance(offsets, dict):
        return {"version": 1, "sessions": {}}, None
    if not isinstance(offsets.get("sessions"), dict):
        offsets["sessions"] = {}
    offsets.setdefault("version", 1)
    return offsets, raw


def save_offsets(offsets, previous_raw):
    os.makedirs(HOME, exist_ok=True)
    data = json.dumps(offsets, ensure_ascii=False, indent=2, sort_keys=True)
    if previous_raw is not None:
        try:
            if json.dumps(json.loads(previous_raw), ensure_ascii=False, indent=2, sort_keys=True) == data:
                return False
        except ValueError:
            pass
    tmp = offsets_path() + ".tmp-fleetd-" + str(os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, offsets_path())
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
    return True


# ---------------------------------------------------------------------------
# Incremental multi-frame zstd scanning
# ---------------------------------------------------------------------------

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def _is_frame_start(prefix):
    if prefix[:4] == ZSTD_MAGIC:
        return True
    # Skippable frames: 0x184D2A50..0x184D2A5F, little-endian.
    if len(prefix) >= 4 and prefix[1:4] == b"\x2a\x4d\x18" and 0x50 <= prefix[0] <= 0x5F:
        return True
    return False


def _decompress_frames(data):
    """Decompress complete concatenated zstd frames.

    Returns (frames, consumed_bytes, error). `frames` holds complete frames as
    (start, end, payload); a trailing partial frame is not consumed, so the next
    scan retries it once the writer finishes it.

    Frame ends are found by scanning for the zstd magic instead of handing the
    remaining tail to zstd again for every frame (that is quadratic: a 76 MB /
    30k-frame log took minutes). A candidate boundary is accepted only when
    decompressing exactly [pos:candidate] yields one complete frame, so a magic
    byte sequence inside compressed payload cannot split a frame.
    """
    decompressor = zstd.ZstdDecompressor()
    view = memoryview(data)
    total = len(data)
    starts = [0]
    index = 1
    while True:
        index = data.find(ZSTD_MAGIC, index)
        if index < 0:
            break
        starts.append(index)
        index += 4
    starts.append(total)
    frames = []
    position = 0
    cursor = 1
    last_error = None
    while position < total:
        while cursor < len(starts) and starts[cursor] <= position:
            cursor += 1
        chosen = None
        for candidate in range(cursor, len(starts)):
            end = starts[candidate]
            obj = decompressor.decompressobj()
            try:
                payload = obj.decompress(view[position:end])
            except zstd.ZstdError as error:
                last_error = str(error)
                continue
            if obj.eof and len(obj.unused_data) == 0:
                chosen = (end, payload)
                cursor = candidate
                break
        if chosen is None:
            return frames, position, last_error
        frames.append((position, chosen[0], chosen[1]))
        position = chosen[0]
    return frames, position, None


def scan_session_file(path, record, force_full=False, since_ms=None):
    """Read newly appended frames of one session log.

    Returns (events, new_record, error). The stored byte offset is only trusted
    when the bytes there start a zstd frame; otherwise the whole session is
    re-read (covers offset drift, log rewrites and truncated files).
    `since_ms` filters by the event's own timestamp, so a long-lived file that
    was touched today cannot resurrect last week's report blocks.
    """
    stat = os.stat(path)
    size = stat.st_size
    try:
        offset = 0 if force_full else int(record.get("offset") or 0)
    except (TypeError, ValueError):
        offset = 0
    if offset < 0 or offset > size:
        offset = 0
    if offset > 0:
        with open(path, "rb") as handle:
            handle.seek(offset)
            prefix = handle.read(4)
        if not _is_frame_start(prefix):
            offset = 0  # not on a frame boundary -> full reread
    pending = b""
    if offset > 0:
        try:
            pending = base64.b64decode(record.get("pending") or "")
        except (ValueError, TypeError):
            pending = b""
    with open(path, "rb") as handle:
        handle.seek(offset)
        data = handle.read()
    frames, consumed, error = _decompress_frames(data)
    payload = pending + b"".join(frame[2] for frame in frames)
    parts = payload.split(b"\n")
    pending_new = parts.pop() if parts else b""
    events = []
    session_id = os.path.basename(os.path.dirname(path))
    fallback_time_ms = int(stat.st_mtime * 1000)
    for raw_line in parts:
        line = raw_line.strip()
        if not line:
            continue
        try:
            event = json.loads(line.decode("utf-8", "replace"))
        except ValueError:
            continue  # garbled line: ignore, never invent a task
        text = assistant_message_text(event)
        if text is None or "汇报" not in text:
            continue
        reports = parse_reports(text)
        if not reports:
            continue
        seq = event.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, (int, float)):
            seq = None
        event_time = event.get("time")
        if isinstance(event_time, bool) or not isinstance(event_time, (int, float)):
            event_time = fallback_time_ms
        if since_ms is not None and int(event_time) < since_ms:
            continue
        events.append({
            "sessionId": session_id,
            "seq": int(seq) if seq is not None else None,
            "timeMs": int(event_time),
            "reports": reports,
            "path": path,
        })
    new_offset = offset + consumed
    new_record = {
        "offset": new_offset,
        "pending": base64.b64encode(pending_new).decode("ascii") if pending_new else "",
        "size": new_offset,
        "mtime_ns": os.stat(path).st_mtime_ns,
    }
    return events, new_record, error


def discover_session_files(since_date=None, all_files=False):
    paths = glob.glob(os.path.join(SESSIONS, "*", "*", "session.v4.jsonl.zstd"))
    if all_files or since_date is None:
        return sorted(paths)
    cutoff = datetime.datetime.combine(since_date, datetime.time.min).timestamp()
    selected = []
    for path in paths:
        try:
            if os.path.getmtime(path) >= cutoff:
                selected.append(path)
        except OSError:
            continue
    return sorted(selected)


def session_file_index():
    """One glob pass: {session key: session.v4.jsonl.zstd path}."""
    paths = {}
    for path in glob.glob(os.path.join(SESSIONS, "*", "*", "session.v4.jsonl.zstd")):
        paths[session_key(os.path.basename(os.path.dirname(path)))] = path
    return paths


def session_turn_state(path):
    """Summarise one session log without modifying it.

    Returns {"events", "lastType", "lastTimeMs", "turn", "error", "warning"}.
    `turn` is "ended" only when the newest turn boundary event is `turn/end`,
    i.e. the worker is idle and will not append again until it is prompted.
    A partial trailing zstd frame is a warning (the committed frames still
    count); an unreadable file or a log with no complete frame is an error.
    """
    result = {"events": 0, "lastType": None, "lastTimeMs": None, "turnEndMs": None,
              "turnEndsMs": [], "turn": "unknown", "error": None, "warning": None}
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError as error:
        result["error"] = "log unreadable: %s" % error
        return result
    frames, _consumed, decompress_error = _decompress_frames(data)
    if decompress_error is not None:
        message = "zstd: %s" % decompress_error
        if frames:
            result["warning"] = message
        else:
            result["error"] = message
            return result
    if not frames:
        result["error"] = "no complete zstd frame in the log"
        return result
    last_turn = None
    for raw_line in b"".join(frame[2] for frame in frames).split(b"\n"):
        line = raw_line.strip()
        if not line:
            continue
        try:
            event = json.loads(line.decode("utf-8", "replace"))
        except ValueError:
            continue  # a garbled line never invents a turn boundary
        if not isinstance(event, dict):
            continue
        result["events"] += 1
        kind = event.get("type")
        if isinstance(kind, str) and kind != "":
            result["lastType"] = kind
            if kind in ("turn/end", "turn/start"):
                last_turn = kind
        stamp = event.get("time")
        if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
            result["lastTimeMs"] = int(stamp)
            if kind == "turn/end":
                # The silence net compares card writes against the actual turn
                # end, not against a later user/tool event that shares the log.
                result["turnEndMs"] = int(stamp)
                result["turnEndsMs"].append(int(stamp))
    if last_turn == "turn/end":
        result["turn"] = "ended"
    elif last_turn == "turn/start":
        result["turn"] = "running"
    else:
        result["turn"] = "unknown"
    return result


SWEEP_NOTE = "worker 已结束，待验收"
# Cards --apply may move to verifying. `verifying` is already in the acceptance
# queue and needs_decision is waiting for the operator: neither is rewritten.
SWEEP_MARK_STATUSES = frozenset({"queued", "dispatched", "running", "rework"})
SWEEP_KEEP_STATUSES = frozenset({"verifying", "needs_decision"})


def sweep_suggested_action(status):
    if status == "verifying":
        return "人工验收后 report passed/failed"
    if status == "needs_decision":
        return "先拍板，再派回 worker"
    if status in SWEEP_MARK_STATUSES:
        return "sweep --apply 标 verifying（不判 passed/failed）"
    return "检查卡片状态"


def _iso_from_ms(milliseconds):
    try:
        return datetime.datetime.fromtimestamp(int(milliseconds) / 1000.0).astimezone().isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def scan_worker_sessions(tasks, commander=None, task_filter=None, session_filter=None):
    """Find cards whose bound worker is idle at a `turn/end` but not terminal.

    Returns (candidates, skipped, stats). Only reads session logs; the caller
    decides whether to apply anything. Missing/corrupt logs are reported in
    `skipped` with a reason instead of aborting the whole sweep.
    """
    paths = session_file_index()
    candidates = []
    skipped = []
    stats = {"cards": 0, "nonTerminal": 0, "sessionsRead": 0, "ended": 0, "stillRunning": 0}
    for task in tasks:
        if not isinstance(task, dict):
            continue
        stats["cards"] += 1
        task_id = str(task.get("id", "")).upper()
        if task_filter and task_id not in task_filter:
            continue
        status = str(task.get("status") or "")
        worker = task.get("workerSessionId")
        worker = worker if isinstance(worker, str) else ""
        if worker.strip() == "" or status in REPORT_TERMINAL_STATUSES:
            continue
        stats["nonTerminal"] += 1
        if session_filter and session_key(worker) != session_key(session_filter):
            continue
        if isinstance(commander, str) and commander.strip() != "" \
                and session_key(worker) == session_key(commander):
            skipped.append({"taskId": task_id, "workerSessionId": worker,
                            "reason": "worker binding is the commander session"})
            continue
        path = paths.get(session_key(worker))
        if path is None:
            skipped.append({"taskId": task_id, "workerSessionId": worker,
                            "reason": "session log not found under %s" % SESSIONS})
            continue
        stats["sessionsRead"] += 1
        summary = session_turn_state(path)
        if summary["error"] is not None:
            skipped.append({"taskId": task_id, "workerSessionId": worker, "path": path,
                            "reason": summary["error"]})
            continue
        if summary["turn"] == "running":
            stats["stillRunning"] += 1
            continue
        if summary["turn"] != "ended":
            skipped.append({"taskId": task_id, "workerSessionId": worker, "path": path,
                            "reason": "no complete turn boundary in the log (last=%s)"
                                      % summary["lastType"]})
            continue
        stats["ended"] += 1
        last_ms = summary["lastTimeMs"]
        if last_ms is None:
            try:
                last_ms = int(os.path.getmtime(path) * 1000)
            except OSError:
                last_ms = None
        # The silent-worker rule is per ROUND: once the card was written after
        # the first turn/end of the current round, later turn/end events in the
        # same round are covered ("一旦…不再告警"). Fall back to the newest
        # turn/end for legacy cards without `roundStartedAt` (conservative).
        round_started = task.get("roundStartedAt")
        round_started_ms = None
        if isinstance(round_started, str) and round_started.strip() != "":
            parsed = parse_iso_timestamp(round_started)
            if parsed is not None:
                round_started_ms = int(parsed.timestamp() * 1000)
        turn_ends = [int(value) for value in (summary.get("turnEndsMs") or [])
                     if isinstance(value, (int, float)) and not isinstance(value, bool)]
        if round_started_ms is not None:
            first_turn_ends = [value for value in turn_ends if value >= round_started_ms]
        else:
            first_turn_ends = []
        first_turn_end_ms = min(first_turn_ends) if first_turn_ends \
            else summary.get("turnEndMs")
        entry = {
            "taskId": task_id,
            "title": task.get("title") or "",
            "status": status,
            "round": task.get("round") or 0,
            "workerSessionId": worker,
            "sessionPath": path,
            "lastEvent": summary["lastType"],
            "lastActivityAt": _iso_from_ms(last_ms),
            "lastActivityMs": last_ms,
            # The actual turn/end time (may differ from lastActivityAt when a
            # later user/tool event is the newest log line); the silent-worker
            # net compares card writes against this, not against the mtime.
            "turnEndAt": _iso_from_ms(summary.get("turnEndMs")) or _iso_from_ms(last_ms),
            "roundStartedAt": round_started if isinstance(round_started, str) else None,
            "roundFirstTurnEndAt": _iso_from_ms(first_turn_end_ms),
            "roundFirstTurnEndMs": first_turn_end_ms,
            "suggestedAction": sweep_suggested_action(status),
            "apply": status in SWEEP_MARK_STATUSES,
        }
        if summary["warning"] is not None:
            entry["warning"] = summary["warning"]
        candidates.append(entry)
    candidates.sort(key=lambda item: (item["status"] in SWEEP_KEEP_STATUSES, item["taskId"]))
    return candidates, skipped, stats


def apply_sweep_marks(candidates, note=SWEEP_NOTE, lock_timeout=None):
    """Move the selected cards to `verifying` and write `note`; nothing else.

    Deliberately never writes passed/failed: acceptance is the operator's call.
    Cards already `verifying`/`needs_decision` are returned as unchanged, and a
    card that changed status since the scan is skipped instead of overwritten.
    """
    wanted = {item["taskId"] for item in candidates if item.get("apply")}
    unchanged = [{"taskId": item["taskId"], "status": item["status"]}
                 for item in candidates if not item.get("apply")]
    if not wanted:
        return {"applied": [], "unchanged": unchanged, "warnings": []}
    timeout = report_lock_timeout() if lock_timeout is None else max(0.05, float(lock_timeout))
    applied = []
    warnings = []
    with file_lock(state_lock_path(), timeout=timeout):
        for _attempt in range(1, REPORT_WRITE_ATTEMPTS + 1):
            raw_before = _read_state_bytes()
            state = _decode_state(raw_before)
            now_iso = iso_now()
            tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
            applied = []
            changed_any = False
            for task in tasks:
                if not isinstance(task, dict):
                    continue
                task_id = str(task.get("id", "")).upper()
                if task_id not in wanted:
                    continue
                current = str(task.get("status") or "")
                if current in SWEEP_MARK_STATUSES:
                    task["status"] = "verifying"
                    task["note"] = note
                    task["noteAt"] = now_iso
                    task["updatedAt"] = now_iso
                    applied.append({"taskId": task_id, "from": current, "to": "verifying", "note": note})
                    changed_any = True
                else:
                    unchanged.append({"taskId": task_id, "status": current})
            if not changed_any:
                return {"applied": [], "unchanged": unchanged, "warnings": warnings}
            state["updatedAt"] = now_iso
            if _write_state_atomic(state, guard_raw=raw_before):
                # Sweep rewrote updatedAt; re-anchor report-authority so the
                # reportedAt == updatedAt proof still covers this card.
                for item in applied:
                    for task in tasks:
                        if str(task.get("id", "")).upper() == item["taskId"]:
                            _sync_archive_authority(task, tasks, now_iso, True, warnings)
                            break
                return {"applied": applied, "unchanged": unchanged, "warnings": warnings}
            warnings.append("state.json changed during the sweep; retried")
    raise FleetdError("state.json kept changing; gave up after %d attempts" % REPORT_WRITE_ATTEMPTS)


# -- T369: stalled-worker card mark + one lead notice per epoch ---------------

def _stalled_still_true(item, task, index):
    """Re-check one detection right before writing: the worker may have resumed.

    A line the worker wrote between the scan and the state write must win, so a
    stale scan can never paint `⚠stalled` onto an active card. Comparing the
    newest event time is enough: the card itself is not the evidence here.
    """
    if str(task.get("status") or "") not in lifecycle().STALLED_STATUSES:
        return False
    if isinstance(task.get("archivedAt"), str) and task["archivedAt"] != "":
        return False
    worker = task.get("workerSessionId")
    worker = worker.strip() if isinstance(worker, str) else ""
    if worker == "" or session_key(worker) != session_key(item.get("workerSessionId") or ""):
        return False
    try:
        if int(task.get("round") or 0) != int(item.get("round") or 0):
            return False
    except (TypeError, ValueError):
        return False
    path = index.get(session_key(worker))
    if path is None:
        return False
    summary = session_summary(path)
    if not isinstance(summary, dict):
        return False
    last_ms = summary.get("lastTimeMs")
    if not isinstance(last_ms, (int, float)) or isinstance(last_ms, bool):
        return False
    return int(last_ms) == int(item.get("lastActivityMs") or 0)


def _block_notice_covers_epoch(task_id, round_number, last_activity_ms):
    """True when a delivered `fleet-block` notice already covers this epoch.

    `detect_blocked_tasks` (run by patrol) reports the very same mid-turn
    silence for a running/queued/dispatched card, and its ledger key is also
    `taskId + round + lastActivityMs`. Sending a second "stalled" message for
    that epoch would be exactly the duplicate the T369 contract forbids, so the
    stalled path only writes the card mark in that case. `sweep --apply` (which
    has no block path) sends the dedicated stalled notice itself.
    """
    key = "BLOCK:%s:%d:%s" % (str(task_id).upper(), int(round_number or 0),
                              int(last_activity_ms or 0))
    entry = read_notify_entries(block_notify_path()).get(key)
    return isinstance(entry, dict) and entry.get("state") == "sent"


def apply_stalled_marks(items, notify=True, commander=None, minutes=None, now=None,
                        lock_timeout=None, warnings=None, index=None, task_filter=None):
    """Write/clear `stalledAt` + `stalledReason`; tell the lead once per epoch.

    Scope: the two observability fields plus the dedupe key — a card's `status`
    is never rewritten, so every status consumer (sweep's terminal rule, the
    views' needs-you mapping) keeps working. One atomic state write per pass
    under `state.lock`; a repeated pass over the same silence re-confirms the
    mark and sends nothing (`stalledNotifyKey` == the epoch key).

    `task_filter` limits BOTH marking and clearing: `sweep --task T07` must not
    wipe the marks of cards it did not scan. The notice is queued *inside* the
    lock, so two racing patrol processes cannot both notify: the loser reads the
    winner's `stalledNotifyKey` and stays silent.
    Returns `{marked, cleared, notified, skipped, warnings}`.
    """
    now = now or datetime.datetime.now().astimezone()
    warnings = warnings if warnings is not None else []
    detected = {}
    for item in items or []:
        if isinstance(item, dict):
            detected[str(item.get("taskId", "")).upper()] = item
    if index is None:
        index = session_file_index()
    index = index if isinstance(index, dict) else {}
    timeout = report_lock_timeout() if lock_timeout is None else max(0.05, float(lock_timeout))
    queued = {}
    with file_lock(state_lock_path(), timeout=timeout):
        for _attempt in range(1, REPORT_WRITE_ATTEMPTS + 1):
            raw_before = _read_state_bytes()
            state = _decode_state(raw_before)
            tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
            now_iso = now.isoformat(timespec="seconds")
            result = {"marked": [], "cleared": [], "notified": [], "skipped": [],
                      "warnings": warnings}
            changed_any = False
            for task in tasks:
                if not isinstance(task, dict):
                    continue
                task_id = str(task.get("id", "")).upper()
                if task_filter and task_id not in task_filter:
                    continue  # a filtered pass reports only what it scanned
                item = detected.get(task_id)
                if item is not None and not _stalled_still_true(item, task, index):
                    item = None  # the worker resumed between the scan and this write
                if item is None:
                    if task.get("stalledAt") or task.get("stalledReason"):
                        # Recovery signal: the session moved on (or the card left
                        # the in-flight set). Clearing is the observable event.
                        task.pop("stalledAt", None)
                        task.pop("stalledReason", None)
                        result["cleared"].append(task_id)
                        changed_any = True
                    continue
                anchor = item.get("stalledAt") or item.get("lastActivityAt") or ""
                reason = lifecycle().stalled_reason(item, minutes)
                if task.get("stalledAt") != anchor:
                    task["stalledAt"] = anchor
                    changed_any = True
                if task.get("stalledReason") != reason:
                    task["stalledReason"] = reason
                    changed_any = True
                key = item.get("key") or lifecycle().stalled_epoch_key(
                    task_id, item.get("round"), item.get("lastActivityMs"))
                result["marked"].append({
                    "taskId": task_id, "status": task.get("status"),
                    "round": int(item.get("round") or 0), "key": key,
                    "stalledAt": anchor, "lastEvent": item.get("lastEvent"),
                    "ageMinutes": item.get("ageMinutes"),
                })
                if not notify:
                    result["skipped"].append({"taskId": task_id, "reason": "notify disabled"})
                    continue
                if task.get("stalledNotifyKey") == key:
                    result["skipped"].append({
                        "taskId": task_id,
                        "reason": "already notified for this stall epoch"})
                    continue
                if not isinstance(commander, str) or commander.strip() == "":
                    result["skipped"].append({"taskId": task_id,
                                              "reason": "no commander session pinned"})
                    continue
                if _block_notice_covers_epoch(task_id, item.get("round"),
                                              item.get("lastActivityMs")):
                    result["skipped"].append({
                        "taskId": task_id,
                        "reason": "blocked notice already told the lead for this epoch"})
                    continue
                delivered = queued.get(key)
                if delivered is None:
                    message_id = "fleet-stalled-" + key.replace(":", "-").lower()
                    try:
                        enqueue_relay_notice(
                            commander, lifecycle().stalled_lead_text(item, minutes),
                            message_id, {
                                "source": "fleet-stalled", "kind": "stalled",
                                "taskId": task_id,
                                "round": int(item.get("round") or 0),
                                "workerSessionId": item.get("workerSessionId") or "",
                            })
                        delivered = "sent"
                    except OSError as error:
                        delivered = "error"
                        warnings.append("stalled notice %s not queued: %s" % (task_id, error))
                    queued[key] = delivered
                if delivered != "sent":
                    result["skipped"].append({"taskId": task_id,
                                              "reason": "stalled notice not queued"})
                    continue
                task["stalledNotifyKey"] = key
                changed_any = True
                result["notified"].append({
                    "taskId": task_id, "key": key,
                    "round": int(item.get("round") or 0), "stalledAt": anchor,
                    "messageId": "fleet-stalled-" + key.replace(":", "-").lower()})
            if not changed_any:
                return result
            state["updatedAt"] = now_iso
            if _write_state_atomic(state, guard_raw=raw_before):
                return result
            warnings.append("state.json changed while marking stalled; retried")
    raise FleetdError("state.json kept changing; gave up after %d attempts"
                      % REPORT_WRITE_ATTEMPTS)


def _stalled_age_label(value, now=None):
    age = _minutes_since_ms(_ms_of(value), now)
    return "⚠stalled(%s)" % _fmt_age(age)


def print_stalled(result, prefix="  "):
    """Human summary shared by `sweep` and `patrol`."""
    if not isinstance(result, dict):
        return
    detected = result.get("detected") or []
    notified = result.get("notified") or []
    cleared = result.get("cleared") or []
    if not detected and not notified and not cleared:
        return
    if detected:
        print("stalled: %d card(s) with the worker still mid-turn and silent >%gm"
              % (len(detected), float(result.get("minutes") or lifecycle().STALLED_MINUTES_DEFAULT)))
    for item in detected:
        print("%s%s %s status=%s 最后事件=%s @ %s（worker=%s）"
              % (prefix, item["taskId"], _stalled_age_label(item.get("stalledAt")),
                 item.get("status"), item.get("lastEvent") or "?",
                 item.get("lastActivityAt") or "?",
                 item.get("alias") or (item.get("workerSessionId") or "")[:18]))
    for entry in notified:
        print("%s%s 已通知 lead（第 %s 轮；停摆点 %s；同一停摆只通知一次）"
              % (prefix, entry["taskId"], entry.get("round"),
                 entry.get("stalledAt") or "-"))
    for entry in result.get("skipped") or []:
        if entry.get("reason") in ("notify disabled", "no commander session pinned",
                                   "stalled notice not queued"):
            print("%s%s 未通知 lead：%s" % (prefix, entry.get("taskId"), entry["reason"]))
    for task_id in cleared:
        print("%s%s worker 已恢复，已清除 ⚠stalled" % (prefix, task_id))
    for warning in result.get("warnings") or []:
        print("%swarn: %s" % (prefix, warning))


SWEEP_COLUMNS = ("TASK", "STATUS", "ROUND", "WORKER SESSION", "LAST ACTIVITY", "SUGGESTED ACTION")


def _print_sweep_table(candidates):
    rows = []
    for item in candidates:
        rows.append((
            item["taskId"],
            item["status"],
            str(item["round"]),
            item["workerSessionId"],
            item["lastActivityAt"] or "-",
            item["suggestedAction"],
        ))
    widths = [len(header) for header in SWEEP_COLUMNS]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    print("  ".join(header.ljust(widths[index]) for index, header in enumerate(SWEEP_COLUMNS)))
    print("  ".join("-" * width for width in widths))
    for row in rows:
        print("  ".join(cell.ljust(widths[index]) for index, cell in enumerate(row)))


def command_sweep(args):
    # `--json` carries Chinese titles/notes; a GBK console (cp936, the zh-CN
    # default) cannot encode every character (e.g. "↔") and would crash after
    # the silence ledger was already written. Backslash-replace keeps the JSON
    # valid (the escape is legal inside a JSON string) and never aborts a sweep.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    try:
        state = _decode_state(_read_state_bytes())
    except FleetdError as error:
        print("sweep: %s" % error, file=sys.stderr)
        return 1
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    task_filter = None
    if getattr(args, "task", None):
        task_filter = {normalize_task_id(value) for value in args.task}
    commander = state.get("commanderSessionId")
    candidates, skipped, stats = scan_worker_sessions(
        tasks, commander=commander, task_filter=task_filter,
        session_filter=getattr(args, "session", None),
    )
    applied = {"applied": [], "unchanged": [], "warnings": []}
    if getattr(args, "apply", False) and candidates:
        try:
            applied = apply_sweep_marks(candidates)
        except FleetdError as error:
            print("sweep --apply: %s" % error, file=sys.stderr)
            return 1
    # Silent-worker net (T180): the worker ended a turn and did not report. The
    # same pass runs inside patrol, so the watch loop enforces it too. A card
    # written after the turn ended (lead `report --owner lead`, worker report,
    # beat, parser) is reported: `reported` keeps the evidence for the output.
    silence = {"strikes": lifecycle().sweep_strikes(getattr(args, "strikes", None)),
               "observed": [], "waiting": [], "nudged": [], "skipped": [],
               "reported": [], "cleared": [], "warnings": []}
    try:
        reported = []
        silent = lifecycle().detect_silent_workers(
            sys.modules[__name__], tasks, candidates,
            minutes=getattr(args, "minutes", None), task_filter=task_filter,
            reported=reported)
        silence = lifecycle().record_and_escalate_silence(
            sys.modules[__name__], silent, notify=bool(getattr(args, "nudge", True)),
            strikes=getattr(args, "strikes", None), commander=commander,
            reported=reported)
        silence["silent"] = silent
    except (FleetdError, OSError) as error:
        silence["warnings"].append("silence net failed: %s" % error)
    # T369: a worker still mid-turn but silent past the threshold is a stall, not
    # a turn/end. `--apply` writes the card mark and tells the lead once per
    # epoch; the plain listing stays read-only (it only reports what it sees).
    stalled = {"minutes": lifecycle().stalled_minutes(getattr(args, "stalled_minutes", None)),
               "detected": [], "marked": [], "notified": [], "cleared": [],
               "skipped": [], "warnings": []}
    try:
        detected, _stalled_skipped = lifecycle().detect_stalled_workers(
            sys.modules[__name__], tasks,
            minutes=getattr(args, "stalled_minutes", None), task_filter=task_filter)
        stalled["detected"] = detected
        if getattr(args, "apply", False):
            applied_stalled = apply_stalled_marks(
                detected, notify=bool(getattr(args, "nudge", True)), commander=commander,
                minutes=getattr(args, "stalled_minutes", None), task_filter=task_filter)
            for key in ("marked", "cleared", "notified", "skipped"):
                stalled[key] = applied_stalled[key]
            stalled["warnings"].extend(applied_stalled["warnings"])
        else:
            stalled["skipped"] = [{"taskId": item["taskId"],
                                   "reason": "dry-run: not recorded (pass --apply)"}
                                  for item in detected]
    except (FleetdError, OSError) as error:
        stalled["warnings"].append("stalled detection failed: %s" % error)
    payload = {
        "ok": True,
        "generatedAt": iso_now(),
        "home": HOME,
        "sessions": SESSIONS,
        "apply": bool(getattr(args, "apply", False)),
        "stats": stats,
        "candidates": candidates,
        "skipped": skipped,
        "applied": applied["applied"],
        "unchanged": applied["unchanged"],
        "warnings": applied["warnings"],
        "silence": silence,
        "stalled": stalled,
    }
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if not candidates:
        print("sweep: no card is waiting for acceptance (%d cards, %d non-terminal, %d session logs read)"
              % (stats["cards"], stats["nonTerminal"], stats["sessionsRead"]))
    else:
        print("sweep: %d card(s) whose worker ended a turn but is not accepted yet "
              "(%d cards, %d non-terminal, %d session logs read)"
              % (len(candidates), stats["cards"], stats["nonTerminal"], stats["sessionsRead"]))
        _print_sweep_table(candidates)
    if skipped:
        print()
        print("skipped %d card(s):" % len(skipped))
        for item in skipped:
            print("  %s  %s  %s" % (item.get("taskId", "?"), item.get("workerSessionId", "?"),
                                    item.get("reason", "")))
    if applied["applied"]:
        print()
        for item in applied["applied"]:
            print("applied %s: %s -> %s (%s)" % (item["taskId"], item["from"], item["to"], item["note"]))
    elif getattr(args, "apply", False):
        print()
        print("apply: nothing changed (cards already verifying/needs_decision are left to the operator)")
    lifecycle().print_silence(silence)
    print_stalled(stalled)
    for warning in applied["warnings"]:
        print("  warning: %s" % warning, file=sys.stderr)
    for warning in silence.get("warnings") or []:
        print("  warning: %s" % warning, file=sys.stderr)
    for warning in stalled.get("warnings") or []:
        print("  warning: %s" % warning, file=sys.stderr)
    return 0


def scan_once(since_date=None, all_files=False, force_full=False, verbose=False,
              respect_reported=True):
    """One scan pass: decompress new bytes, apply reports, persist offsets."""
    if since_date is None and not all_files:
        since_date = datetime.date.today()
    since_ms = None
    if since_date is not None and not all_files:
        since_ms = int(datetime.datetime.combine(since_date, datetime.time.min).timestamp() * 1000)
    with file_lock(parse_lock_path(), timeout=30.0):
        offsets, previous_raw = load_offsets()
        sessions = offsets["sessions"]
        paths = discover_session_files(since_date, all_files)
        events = []
        read_count = 0
        errors = []
        for path in paths:
            try:
                stat = os.stat(path)
            except OSError as error:
                errors.append("%s: %s" % (path, error))
                continue
            record = sessions.get(path) or {}
            if not isinstance(record, dict):
                record = {}
            if (not force_full
                    and record.get("size") == stat.st_size
                    and record.get("mtime_ns") == stat.st_mtime_ns):
                continue
            try:
                file_events, new_record, error = scan_session_file(
                    path, record, force_full, since_ms=since_ms)
            except OSError as error:
                errors.append("%s: %s" % (path, error))
                continue
            read_count += 1
            sessions[path] = new_record
            events.extend(file_events)
            if error:
                errors.append("%s: %s" % (path, error))
                if verbose:
                    print("warn: %s: %s" % (path, error), file=sys.stderr)
        events.sort(key=lambda item: (item["timeMs"], item["seq"] if item["seq"] is not None else -1))
        report_count = sum(len(item["reports"]) for item in events)
        if force_full or read_count > 0:
            result = apply_report_events(events, respect_reported=respect_reported)
            offsets_saved = save_offsets(offsets, previous_raw)
        else:
            result = {"written": False, "tasks": None, "attempts": 0, "skipped_report_source": 0,
              "skipped_stale_round": 0,
                      "notified": 0}
            offsets_saved = False
    # Every watch cycle retries any wake-up whose queue append failed earlier;
    # after MAX_NOTIFY_ATTEMPTS it is dead-lettered instead of retried forever.
    retried_notifications = 0
    try:
        retried_notifications = len(retry_pending_notifications())
    except (OSError, FleetdError):
        retried_notifications = 0
    return {
        "session_files": len(paths),
        "files_read": read_count,
        "events": len(events),
        "reports": report_count,
        "state_written": bool(result.get("written")),
        "tasks": result.get("tasks"),
        "offsets_saved": offsets_saved,
        "skipped_report_source": int(result.get("skipped_report_source") or 0),
        "skipped_stale_round": int(result.get("skipped_stale_round") or 0),
        "notified": int(result.get("notified") or 0),
        "notifications_retried": retried_notifications,
        "errors": errors,
        "updated_task_ids": sorted({report["taskId"] for item in events for report in item["reports"]}),
    }


def _print_scan_result(result, verbose=False):
    line = (
        "parse-reports: sessions=%d read=%d events=%d reports=%d state_written=%s "
        "offsets_saved=%s skipped_report_source=%d skipped_stale_round=%d"
        % (
            result["session_files"],
            result["files_read"],
            result["events"],
            result["reports"],
            "yes" if result["state_written"] else "no",
            "yes" if result["offsets_saved"] else "no",
            result["skipped_report_source"],
            int(result.get("skipped_stale_round") or 0),
        )
    )
    print(line)
    tasks = result.get("tasks") or []
    wanted = set(result.get("updated_task_ids") or [])
    shown = 0
    for task in tasks:
        if wanted and task.get("id") not in wanted:
            continue
        acceptance = task.get("acceptance") or {}
        print(
            "  %s  %-14s round=%s worker=%s  ✅%s/❌%s  %s"
            % (
                task.get("id"),
                task.get("status"),
                task.get("round"),
                task.get("workerSessionId") or "-",
                acceptance.get("passed", 0),
                acceptance.get("failed", 0),
                task.get("title", ""),
            )
        )
        shown += 1
        if shown >= 20:
            print("  ... (more tasks omitted)")
            break
    for error in result.get("errors") or []:
        print("warn: %s" % error, file=sys.stderr)


def command_parse_reports(args):
    since_date = None
    if args.since:
        try:
            since_date = datetime.datetime.strptime(args.since, "%Y-%m-%d").date()
        except ValueError:
            raise SystemExit("--since must be YYYY-MM-DD")
    if args.all:
        since_date = None
    if not args.watch:
        try:
            result = scan_once(since_date=since_date, all_files=args.all, force_full=args.full,
                               respect_reported=not args.overwrite_reported)
        except FleetdError as error:
            print("parse-reports: error: %s" % error, file=sys.stderr)
            return 1
        _print_scan_result(result, args.verbose)
        return 0
    print(
        "parse-reports: watching %s every %.1fs (Ctrl+C to stop)"
        % (SESSIONS, args.interval),
        flush=True,
    )
    started_epoch = fleet_identity.process_start_epoch(os.getpid()) if fleet_identity else None
    # Lifetime per-home lock: one watcher per FLEET_HOME. Two homes may each run
    # one watcher; a second watcher on the same home exits instead of racing on
    # parse-offsets.json. The lock dies with the process (no stale-lock cleanup).
    try:
        with file_lock(watch_lock_path(), timeout=1.0):
            return _watch_loop(args, started_epoch, since_date)
    except FleetdError as error:
        print("parse-reports: another watcher already owns %s: %s"
              % (watch_lock_path(), error), file=sys.stderr, flush=True)
        return 2


def _watch_loop(args, started_epoch, since_date):
    cycle = 0
    last_patrol = 0.0
    last_gc = 0.0
    write_watch_heartbeat(0, args.interval, state="starting", started_epoch=started_epoch)
    try:
        while True:
            if os.path.exists(watch_stop_path()):
                print("parse-reports: stop request seen", flush=True)
                break
            cycle += 1
            stamp = datetime.datetime.now().strftime("%H:%M:%S")
            cycle_since = since_date if (args.since or args.all) else datetime.date.today()
            try:
                result = scan_once(since_date=cycle_since, all_files=args.all,
                                   respect_reported=not args.overwrite_reported)
                print(
                    "[%s] #%d sessions=%d read=%d events=%d reports=%d state_written=%s "
                    "skipped_report_source=%d skipped_stale_round=%d"
                    % (
                        stamp,
                        cycle,
                        result["session_files"],
                        result["files_read"],
                        result["events"],
                        result["reports"],
                        "yes" if result["state_written"] else "no",
                        result["skipped_report_source"],
                        int(result.get("skipped_stale_round") or 0),
                    ),
                    flush=True,
                )
                if result["state_written"]:
                    _print_scan_result(result, args.verbose)
                for error in result["errors"]:
                    print("[%s] warn: %s" % (stamp, error), file=sys.stderr, flush=True)
                write_watch_heartbeat(cycle, args.interval, result=result,
                                      started_epoch=started_epoch)
            except FleetdError as error:
                print("[%s] error: %s (retrying)" % (stamp, error), file=sys.stderr, flush=True)
                write_watch_heartbeat(cycle, args.interval, state="error", error=error,
                                      started_epoch=started_epoch)
            except OSError as error:
                print("[%s] error: %s (retrying)" % (stamp, error), file=sys.stderr, flush=True)
                write_watch_heartbeat(cycle, args.interval, state="error", error=error,
                                      started_epoch=started_epoch)
            # R2/R5 proactive pass: block detection and stale-unreported
            # reminders are relatively expensive (one session-log read per
            # active card), so run them on their own slower cadence. Both are
            # idempotent through their ledgers.
            if not getattr(args, "no_patrol", False):
                patrol_interval = max(5.0, float(getattr(args, "patrol_interval", 30.0)))
                if time.monotonic() - last_patrol >= patrol_interval:
                    try:
                        patrol = patrol_once(
                            minutes=getattr(args, "unreported_minutes", None),
                            notify=True,
                        )
                        last_patrol = time.monotonic()
                        if patrol["blocked"] or patrol["unreported"]:
                            print("[%s] patrol: blocked=%d unreported=%d pending=%d"
                                  % (stamp, len(patrol["blocked"]),
                                     len(patrol["unreported"]),
                                     len(patrol["pendingSummary"])), flush=True)
                    except (FleetdError, OSError) as error:
                        last_patrol = time.monotonic()
                        print("[%s] patrol error: %s (retrying)" % (stamp, error),
                              file=sys.stderr, flush=True)
            # Lifecycle pass: the same rules as `fleetd gc`, applied on a slow
            # cadence so the board cleans itself without an operator. Archiving
            # and the `stale` mark are view flags on the card (never a delete).
            if not getattr(args, "no_gc", False):
                gc_interval = max(30.0, float(getattr(args, "gc_interval", 300.0)))
                if time.monotonic() - last_gc >= gc_interval:
                    try:
                        gc_result = lifecycle().gc_cycle(sys.modules[__name__], apply=True)
                        last_gc = time.monotonic()
                        # Converged T180 rule set: gc only archives passed cards; the
                        # payload is {"plan", "window", "result": {"archived", ...}}.
                        archived = gc_result["result"]["archived"]
                        if archived:
                            print("[%s] gc: archived=%d plan=%d"
                                  % (stamp, len(archived), len(gc_result["plan"])), flush=True)
                    except (FleetdError, OSError) as error:
                        last_gc = time.monotonic()
                        print("[%s] gc error: %s (retrying)" % (stamp, error),
                              file=sys.stderr, flush=True)
            time.sleep(max(args.interval, 0.2))
    except KeyboardInterrupt:
        print("parse-reports: stopped", flush=True)
        return 0
    finally:
        mark_watch_stopped(cycle, args.interval, started_epoch)


# ---------------------------------------------------------------------------
# 用户要求台账 + 自动审计（T217）
#
# 用户提的每条 Fleet 要求都必须在文件里有一行，而不是对话里的一句承诺：
#   fleetd req add --quote "用户原话" --requirement "可验收的一句话" --card Txxx
#   fleetd req list [--pending] / fleetd req confirm --id R01
#   fleetd req landed --id R01 --evidence <path> / fleetd req audit
#
# 落盘：state\requirements.json（与 state.json 同目录，独立文件，不动卡片表）。
# 写入：requirements.lock 串行化 + tmp/fsync/os.replace 原子替换 + guard 重试；
# 与 state.json 的 state.lock 互不嵌套，所以 report 与 req 可以同时跑。
# 兼容：文件里出现未知字段/字符串型 evidence 也能读（归一化后再写回）。
#
# 审计三类，供 brief/overview/watch 共用同一份判定：
#   * pending          —— 未落地（含 blocked，另行计数）
#   * landedUnconfirmed—— 已落地但用户没确认（confirmedByUser 为假）
#   * noEvidence       —— 标了已落地却没有任何 evidence 路径
# brief 末尾「待你确认」段、overview 末尾一行、watch 常驻只在签名变化时推一次。
# ---------------------------------------------------------------------------

REQUIREMENTS_FILE = "requirements.json"
REQUIREMENTS_VERSION = 1
REQ_STATUSES = ("pending", "landed", "blocked")
REQ_STATUS_LABELS = {"pending": "待落地", "landed": "已落地", "blocked": "受阻"}
# 中英文都收：台账是人手敲的，不因为写法不同就丢条目。
REQ_STATUS_ALIASES = {
    "pending": "pending", "待落地": "pending", "未落地": "pending", "待办": "pending",
    "todo": "pending", "open": "pending",
    "landed": "landed", "已落地": "landed", "落地": "landed", "完成": "landed",
    "done": "landed", "shipped": "landed",
    "blocked": "blocked", "受阻": "blocked", "阻塞": "blocked", "卡住": "blocked",
}
REQ_QUOTE_LIMIT = 500
REQ_TEXT_LIMIT = 800
REQ_EVIDENCE_LIMIT = 20
REQ_WRITE_ATTEMPTS = 5
REQ_LOCK_TIMEOUT = 10.0
REQUIREMENTS_AUDIT_LEDGER_FILE = "requirements-audit.json"


class RequirementError(Exception):
    """Invalid requirement input, or a ledger that cannot be read/written."""


def requirements_path():
    """`state\\requirements.json`（FLEET_REQUIREMENTS_FILE 可覆盖，测试用）。"""
    override = os.environ.get("FLEET_REQUIREMENTS_FILE")
    if isinstance(override, str) and override.strip() != "":
        return os.path.abspath(override.strip())
    return os.path.join(HOME, REQUIREMENTS_FILE)


def requirements_lock_path():
    return requirements_path() + ".lock"


def empty_requirements():
    return {"version": REQUIREMENTS_VERSION, "updatedAt": iso_now(), "requirements": []}


def _read_requirements_bytes():
    try:
        with open(requirements_path(), "rb") as handle:
            return handle.read()
    except FileNotFoundError:
        return None


def _requirement_text(value, limit, field):
    text = " ".join(str(value or "").split())
    if text == "":
        raise RequirementError("%s 不能为空" % field)
    if len(text) > limit:
        raise RequirementError("%s 超过 %d 字上限（当前 %d）" % (field, limit, len(text)))
    return text


def normalize_requirement_id(value):
    """`R1` / `r01` / `1` 一律归一成 `R01`；不合法直接报错，不猜。"""
    text = str(value or "").strip().upper()
    match = re.match(r"^R?0*(\d+)$", text)
    if not match:
        raise RequirementError("要求 id 形如 R01，收到 %r" % (value,))
    return "R%02d" % int(match.group(1))


def normalize_requirement_status(value):
    key = " ".join(str(value or "").split()).lower()
    if key in ("", "none"):
        return "pending"
    status = REQ_STATUS_ALIASES.get(key)
    if status is None:
        raise RequirementError("未知要求状态 %r（只收 %s）" % (value, "/".join(REQ_STATUSES)))
    return status


def _requirement_evidence(value):
    """evidence 允许 [{path,recordedAt}] 或 ["path"]，统一成对象列表。"""
    items = []
    if isinstance(value, list):
        for entry in value:
            if isinstance(entry, dict):
                path = str(entry.get("path") or "").strip()
                if path:
                    items.append({"path": path,
                                  "recordedAt": str(entry.get("recordedAt") or "")})
            elif isinstance(entry, str) and entry.strip() != "":
                items.append({"path": entry.strip(), "recordedAt": ""})
    return items[:REQ_EVIDENCE_LIMIT]


def _requirement_sort_key(entry):
    match = re.match(r"^R(\d+)$", str(entry.get("id") or ""))
    return (0, int(match.group(1))) if match else (1, str(entry.get("id") or ""))


def decode_requirements(raw):
    """Tolerant read: unknown fields survive, malformed rows are dropped."""
    if raw is None or raw.strip() == b"":
        return empty_requirements()
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as error:
        raise RequirementError("requirements.json 不是合法 JSON：%s" % error)
    if not isinstance(doc, dict):
        raise RequirementError("requirements.json 顶层必须是对象")
    items = doc.get("requirements")
    if items is None:
        items = []
    if not isinstance(items, list):
        raise RequirementError("requirements.json 的 requirements 必须是列表")
    cleaned = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            req_id = normalize_requirement_id(item.get("id"))
        except RequirementError:
            req_id = str(item.get("id") or "").strip().upper()
        if req_id == "" or req_id in seen:
            continue
        seen.add(req_id)
        entry = dict(item)
        entry["id"] = req_id
        entry["sourceQuote"] = str(entry.get("sourceQuote") or "")
        entry["requirement"] = str(entry.get("requirement") or "")
        status = " ".join(str(entry.get("status") or "").split()).lower()
        # 手写文件里的「已落地/阻塞」也认；未知状态退回 pending（不丢条目）。
        entry["status"] = REQ_STATUS_ALIASES.get(status, "pending")
        entry["cardId"] = str(entry.get("cardId") or "")
        entry["confirmedByUser"] = bool(entry.get("confirmedByUser"))
        entry["evidence"] = _requirement_evidence(entry.get("evidence"))
        entry["createdAt"] = str(entry.get("createdAt") or "")
        entry["updatedAt"] = str(entry.get("updatedAt") or entry["createdAt"])
        cleaned.append(entry)
    cleaned.sort(key=_requirement_sort_key)
    doc["version"] = REQUIREMENTS_VERSION
    doc["requirements"] = cleaned
    doc.setdefault("updatedAt", iso_now())
    return doc


def _write_requirements_atomic(doc, guard_raw=None):
    """tmp + fsync + replace; when guard_raw moved, abandon the write (retry)."""
    path = requirements_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp-fleetd-%d" % os.getpid()
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(doc, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        if guard_raw is not None and _read_requirements_bytes() != guard_raw:
            os.unlink(tmp)
            return False
        os.replace(tmp, path)
        return True
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _mutate_requirements(mutator, lock_timeout=None):
    """Read-modify-write under `requirements.lock`; returns whatever mutator returns."""
    timeout = REQ_LOCK_TIMEOUT if lock_timeout is None else max(0.05, float(lock_timeout))
    with file_lock(requirements_lock_path(), timeout=timeout):
        for _attempt in range(1, REQ_WRITE_ATTEMPTS + 1):
            raw = _read_requirements_bytes()
            doc = decode_requirements(raw)
            result = mutator(doc)
            doc["updatedAt"] = iso_now()
            doc["requirements"].sort(key=_requirement_sort_key)
            try:
                written = _write_requirements_atomic(doc, guard_raw=raw)
            except OSError as error:
                raise RequirementError("无法写入 %s：%s" % (requirements_path(), error))
            if written:
                return result
        raise RequirementError("requirements.json 一直在变，放弃重试（%d 次）" % REQ_WRITE_ATTEMPTS)


def _find_requirement(doc, req_id):
    for entry in doc.get("requirements") or []:
        if str(entry.get("id")) == req_id:
            return entry
    raise RequirementError("没有这条要求：%s（先跑 fleetd req list）" % req_id)


def next_requirement_id(taken):
    highest = 0
    for value in taken:
        match = re.match(r"^R(\d+)$", str(value or ""))
        if match:
            highest = max(highest, int(match.group(1)))
    return "R%02d" % (highest + 1)


def add_requirement(quote, requirement, card=None, status="pending", evidence=None,
                    now_iso=None):
    """Append one requirement row; identical requirement text is refused (not duplicated)."""
    quote_text = _requirement_text(quote, REQ_QUOTE_LIMIT, "--quote")
    requirement_text = _requirement_text(requirement, REQ_TEXT_LIMIT, "--requirement")
    status_value = normalize_requirement_status(status)
    card_id = ""
    if card is not None and str(card).strip() != "":
        try:
            card_id = normalize_task_id(str(card).strip())
        except ReportError as error:
            raise RequirementError("--card 必须是 Txxx：%s" % error)
    paths = [str(item).strip() for item in (evidence or []) if str(item).strip() != ""]
    if status_value == "landed" and not paths:
        raise RequirementError("req add --status landed 必须带 --evidence <path>：没有证据就不算落地")
    stamp = now_iso or iso_now()

    def mutate(doc):
        for entry in doc.get("requirements") or []:
            if " ".join(str(entry.get("requirement") or "").split()) == requirement_text:
                raise RequirementError("这条要求已登记为 %s（不重复建条目）" % entry.get("id"))
        entry = {
            "id": next_requirement_id({item.get("id") for item in doc.get("requirements") or []}),
            "sourceQuote": quote_text,
            "requirement": requirement_text,
            "status": status_value,
            "cardId": card_id,
            "evidence": [],
            "confirmedByUser": False,
            "createdAt": stamp,
            "updatedAt": stamp,
        }
        if status_value == "landed":
            entry["landedAt"] = stamp
        for path in paths:
            entry["evidence"].append({"path": path, "recordedAt": stamp})
        doc.setdefault("requirements", []).append(entry)
        return entry

    return _mutate_requirements(mutate)


def confirm_requirement(req_id, now_iso=None):
    """用户确认制：只有用户点头（或被明确转述的确认）才能把 confirmedByUser 置真。"""
    target = normalize_requirement_id(req_id)

    def mutate(doc):
        entry = _find_requirement(doc, target)
        stamp = now_iso or iso_now()
        if not entry.get("confirmedByUser"):
            entry["confirmedByUser"] = True
            entry["confirmedAt"] = stamp
            entry["updatedAt"] = stamp
        return entry

    return _mutate_requirements(mutate)


def land_requirement(req_id, evidence, now_iso=None):
    """Mark landed; at least one evidence path is mandatory (无证据不算落地)."""
    target = normalize_requirement_id(req_id)
    paths = [str(item).strip() for item in (evidence or []) if str(item).strip() != ""]
    if not paths:
        raise RequirementError("landed 必须带 --evidence <path>：没有证据就不算落地")
    if len(paths) > REQ_EVIDENCE_LIMIT:
        raise RequirementError("--evidence 最多 %d 条" % REQ_EVIDENCE_LIMIT)

    def mutate(doc):
        entry = _find_requirement(doc, target)
        stamp = now_iso or iso_now()
        existing = {str(item.get("path")) for item in entry.get("evidence") or []}
        for path in paths:
            if path in existing:
                continue
            entry.setdefault("evidence", []).append({"path": path, "recordedAt": stamp})
            existing.add(path)
        entry["evidence"] = (entry.get("evidence") or [])[:REQ_EVIDENCE_LIMIT]
        entry["status"] = "landed"
        entry["landedAt"] = entry.get("landedAt") or stamp
        entry["updatedAt"] = stamp
        return entry

    return _mutate_requirements(mutate)


def set_requirement_status(req_id, status, now_iso=None):
    target = normalize_requirement_id(req_id)
    status_value = normalize_requirement_status(status)

    def mutate(doc):
        entry = _find_requirement(doc, target)
        stamp = now_iso or iso_now()
        if status_value == "landed" and not (entry.get("evidence") or []):
            raise RequirementError("req status --status landed 需要已有 --evidence：没有证据就不算落地")
        entry["status"] = status_value
        if status_value == "landed":
            entry["landedAt"] = entry.get("landedAt") or stamp
        entry["updatedAt"] = stamp
        return entry

    return _mutate_requirements(mutate)


def requirements_audit(doc):
    """三张清单 + 计数；brief/overview/watch 都只读这一份判定。"""
    items = [item for item in (doc.get("requirements") or []) if isinstance(item, dict)]
    pending = [item for item in items if item.get("status") == "pending"]
    blocked = [item for item in items if item.get("status") == "blocked"]
    landed = [item for item in items if item.get("status") == "landed"]
    unconfirmed = [item for item in landed if not item.get("confirmedByUser")]
    confirmed = [item for item in landed if item.get("confirmedByUser")]
    no_evidence = [item for item in landed if not item.get("evidence")]
    return {
        "total": len(items),
        "pending": pending,
        "blocked": blocked,
        "landed": landed,
        "landedUnconfirmed": unconfirmed,
        "confirmed": confirmed,
        "noEvidence": no_evidence,
        "counts": {
            "total": len(items),
            "pending": len(pending),
            "blocked": len(blocked),
            "landed": len(landed),
            "landedUnconfirmed": len(unconfirmed),
            "confirmed": len(confirmed),
            "noEvidence": len(no_evidence),
        },
        "updatedAt": doc.get("updatedAt"),
        "file": requirements_path(),
    }


def load_requirements_audit():
    """Best-effort: a broken/missing ledger never breaks brief/overview/watch."""
    try:
        return requirements_audit(decode_requirements(_read_requirements_bytes()))
    except (RequirementError, OSError) as error:
        audit = requirements_audit(empty_requirements())
        audit["error"] = str(error)
        return audit


def requirement_label(entry, limit=14):
    return "%s %s" % (entry.get("id"), _short(entry.get("requirement"), limit))


def requirements_audit_line(audit, limit=3):
    """一行「待你确认」摘要；全都确认且无未落地项时返回空串（不刷屏）。"""
    asks = audit.get("landedUnconfirmed") or []
    pending = audit.get("pending") or []
    blocked = audit.get("blocked") or []
    no_evidence = audit.get("noEvidence") or []
    if not (asks or pending or blocked or no_evidence):
        return ""
    parts = []
    if asks:
        parts.append("已落地待确认 %d（%s）" % (
            len(asks), "、".join(requirement_label(item, 12) for item in asks[:limit])))
    if pending:
        parts.append("未落地 %d（%s）" % (
            len(pending), "、".join(requirement_label(item, 12) for item in pending[:limit])))
    if blocked:
        parts.append("受阻 %d" % len(blocked))
    if no_evidence:
        parts.append("无证据 %d" % len(no_evidence))
    return "；".join(parts)


def requirements_audit_signature(audit):
    """变化才提示：只比 id 集合，不比文本（改措辞不该刷屏）。"""
    return json.dumps({
        "landedUnconfirmed": [str(item.get("id")) for item in audit.get("landedUnconfirmed") or []],
        "pending": [str(item.get("id")) for item in audit.get("pending") or []],
        "blocked": [str(item.get("id")) for item in audit.get("blocked") or []],
        "noEvidence": [str(item.get("id")) for item in audit.get("noEvidence") or []],
    }, sort_keys=True)


def requirements_audit_notice(audit):
    """watch 推送正文：一眼能看懂 + 给下一条命令。"""
    line = requirements_audit_line(audit, limit=4)
    if not line:
        return ""
    return ("【要求台账】待你确认：%s。回一句确认，或 `fleetd req confirm --id Rxx`；"
            "明细 `fleetd req audit`。" % line)


# ---------------------------------------------------------------------------
# 工作区总览 / 接班简报 / 现在该做的三件事（T181 收敛版）
#
# 真实痛点不是「卡片状态机」，而是：同时开多个工作区长期干活，却要来回切会话、
# 切大脑。所以这里只做两件事——「工作区总览」和「接班」：
#   * overview  每工作区一行：正在做什么 / 是否需要你 / 下一步；末尾「跨工作区
#               待办」≤5 条。全文 ≤800 字；--json 机读；--write 覆盖 state\overview.md。
#   * brief     ≤2000 字接班简报，新会话 30 秒接上（T217 起含「待你确认」段）
#               （当前目标 / 各工作区状态 / 待决策 / 硬规矩）。
#   * next      极简：只列 3 条「现在就该问用户 / 就该派」，不排队、不做依赖图。
#
# 数据（全部只读、不联网）：state.json（卡片）+ worker 会话日志尾部（事件+时间）
# + state\fleet_watch\state.json（MR 评审/pipeline 事实）+ heartbeat.json
# + state\fleet_watch\targets.json（工作区登记表，只用来取名字，T179 维护）。
# 卡片字段只加两个：workspace（工作区路径/简称）、waiting_on（user/dev/prod/无）。
# ---------------------------------------------------------------------------

OVERVIEW_TEXT_BUDGET = 800
BRIEF_TEXT_BUDGET = 2000
NEXT_LIMIT = 3
OVERVIEW_TODO_LIMIT = 5
OVERVIEW_FILE = "overview.md"
# 工作区根目录：库里其他命令（watch/inbox/threads）也读它，别删。
# Default must stay the REPOSITORY ROOT: `sidecar-watchdog.py` launches
# `fleetd watch` with `FLEET_WORKSPACE=<repo root>` and resolves its own
# watch state under it. Falling back to HOME made the watchdog-started watch
# and a manual `fleetd inbox/beat` read different registries.
FLEET_WORKSPACE = os.path.expanduser(
    str(os.environ.get("FLEET_WORKSPACE") or _config_path("core", "workspace")
        or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
# Legacy name for the workspace registry the watch reads; the shared
# tests patch it directly, and it mirrors _watch_targets_path().
FLEET_TARGETS_FILE = os.path.join(FLEET_WORKSPACE, "state", "fleet_watch", "targets.json")

# waiting_on 的合法值："" = 无（不等人）。中英文写法都收。
WAITING_ON_VALUES = {"user": "用户", "dev": "dev 环境", "prod": "生产环境", "": "无"}
WAITING_ON_ALIASES = {
    "user": "user", "用户": "user", "你": "user", "等用户": "user",
    "dev": "dev", "开发": "dev", "dev环境": "dev", "dev 环境": "dev", "测试": "dev", "beta": "dev",
    "prod": "prod", "生产": "prod", "生产环境": "prod", "线上": "prod",
    "": "", "none": "", "no": "", "无": "", "-": "", "none（无）": "",
}
_SESSION_TAIL_CACHE = {}
# 会话日志事件类型 -> 人话（简报是给人看的，认不出的类型原样显示）。
EVENT_LABELS = {
    "turn/start": "回合开始",
    "turn/end": "回合结束",
    "step/start": "步骤开始",
    "step/end": "步骤结束",
    "user/message": "收到指令",
    "assistant/message": "输出中",
    "job/registered": "任务已登记",
    "agent/inbox/splice": "收件箱更新",
    "session/start": "会话开始",
    "session/end": "会话结束",
}
# 硬规矩（与仓库级规则一致；改这里要同步 docs/orchestrator-protocol.md §11）。
BRIEF_HARD_RULES = (
    "评审命令按仓库：在对应 MR 的评论下用 /code-review-by-mr 发起评审；"
    "项目/仓库路径写错就是白等。",
    "推送前必须本地 review：python <review-dir>/review.py --repo <仓库根> --base auto "
    "--prelint --gates --gates-enforce --json（fleetd review 默认已带 --gates/--gates-enforce，"
    "与 CI 同门禁；仅预览可用 --no-gates，结果不能代表 CI 放行）；只有 exit 0 才能推，"
    "exit 2 改完重跑，exit 1/3 = 未验证（不得声称已评审）。",
    "部署只由总监工点：流水线 manual job（deploy-test-k8s / deploy-beta / 生产发布）只有总监工点，"
    "worker 一律不点。",
    "收尾写卡：每轮结束 fleetd report 写状态/证据，交班靠文件不靠上下文。",
    "任何任务/产出归档前必须先汇报（内容+证据），只有用户明确确认后才能 `fleetd archive`"
    "（先 `fleetd confirm --task Txx`）；未经确认只能保持 passed/verifying 状态"
    "（例外 `--force --reason` 审计）。",
    "提交规范：按逻辑分批（架构/测试/seed/文档分开），一个修复一个 commit；一轮修复只追加，"
    "不改写历史/不 amend/不强推（首次改写历史需用户/总监工确认）；commit 信息带 (#issue)。",
    "推送/合并：推送前跑定向单测 + 函数覆盖率/分支覆盖率 ≥80%（能跑就跑 es9/doris 集成）；"
    "合并按仓库要求（不 squash、不删源分支，若有）。",
    "用户新要求先落台账再干活：凡是用户提的 Fleet 要求，先 `fleetd req add --quote \"原话\" "
    "--requirement \"可验收的一句话\" --card Txxx` 建条目，再开卡派活；只口头答应不建条目 "
    "= 这条要求会丢（`fleetd req audit` 每周至少看一次）。",
    "新任务一律新开子任务（`fleetd spawn`），不抽走正在跑的 worker；只有同一任务纠偏才用 "
    "`fleetd interject`（同卡同 turn 改方向），别把新活塞进在跑的回合里。",
    "每轮汇报末尾固定「待你确认」段：列要求台账里已落地但未经用户确认、以及未落地的条目"
    "（`fleetd req audit` 或 brief ⑦），没有就写「无」；用户确认后立刻 `fleetd req confirm --id Rxx`。",
    "seed 口径：证书类测试复用现有 fixture——`local-dev/seed/assets/assets.jsonl` 只改现有行的列，"
    "不新增行；`manifest.json` 不改；需要新场景用运行期注入 + teardown（除用户明确批准）。",
    "推送后立即在 MR 评论 /code-review-by-mr 触发 AICR，不等流水线；AICR 期间继续盯流水线，"
    "两边结果都报（别等流水线到 success/manual 才触发，太慢）。触发后分支冻结，"
    "只有 AICR 返回阻塞才改，改完只推一次并立刻重评；本地 review exit 0 不等于 AICR 通过。",
)


def overview_path():
    """`--write` 的落点：state\\overview.md（可用 FLEET_OVERVIEW_OUT 覆盖）。"""
    override = os.environ.get("FLEET_OVERVIEW_OUT")
    if isinstance(override, str) and override.strip() != "":
        return override.strip()
    if os.environ.get("FLEET_HOME"):
        # 测试/并排验证用独立 FLEET_HOME 时，不往真实工作区写快照。
        return os.path.join(HOME, OVERVIEW_FILE)
    return os.path.join(FLEET_WORKSPACE, "state", OVERVIEW_FILE)


def _now_local():
    return datetime.datetime.now().astimezone()


def _local_iso(now=None):
    return (now or _now_local()).astimezone().isoformat(timespec="seconds")


def _short(text, limit):
    text = " ".join(str(text or "").split())
    if limit <= 0:
        return ""
    return text if len(text) <= limit else text[:max(1, limit - 1)] + "…"


def _fmt_age(minutes):
    if minutes is None:
        return "?"
    minutes = int(round(minutes))
    if minutes < 1:
        return "刚刚"
    if minutes < 60:
        return "%dm" % minutes
    hours, rest = divmod(minutes, 60)
    if hours < 24:
        return "%dh%02dm" % (hours, rest)
    return "%dd%02dh" % (hours // 24, hours % 24)


def _fmt_ago(minutes):
    if minutes is None:
        return "时间未知"
    if int(round(minutes)) < 1:
        return "刚刚"
    return "%s前" % _fmt_age(minutes)


def _fmt_clock(value):
    try:
        stamp = parse_iso_timestamp(value)
    except (OSError, OverflowError, ValueError):
        return "-"
    if stamp is None:
        return "-"
    return stamp.astimezone().strftime("%H:%M")


def _ms_of(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    try:
        stamp = parse_iso_timestamp(value)
    except (OSError, OverflowError, ValueError):
        return None
    return int(stamp.timestamp() * 1000) if stamp is not None else None


def _minutes_since_ms(milliseconds, now=None):
    if milliseconds is None:
        return None
    now = now or _now_local()
    return max(0.0, (now.timestamp() * 1000 - milliseconds) / 60000.0)


def _task_id(task):
    return str((task or {}).get("id", "")).upper()


# -- 卡片字段：workspace / waiting_on ---------------------------------------

def normalize_workspace(value):
    """`--workspace` 输入 -> 存进卡片的字符串（路径或简称，≤160 字）。"""
    if value is None:
        return None
    text = " ".join(str(value).split())
    if len(text) > 160:
        raise ReportError("--workspace is too long (%d chars; max 160)" % len(text))
    return text


def normalize_waiting_on(value):
    """`--waiting-on` -> user|dev|prod|""（空串=无）。未知值直接报错，不猜。"""
    if value is None:
        return None
    key = str(value).strip().lower()
    if key in WAITING_ON_ALIASES:
        return WAITING_ON_ALIASES[key]
    raise ReportError("--waiting-on must be one of user/dev/prod/none (or 用户/开发/生产/无), got %r"
                      % (value,))


def card_workspace(task):
    value = task.get("workspace") if isinstance(task, dict) else None
    return " ".join(str(value).split()) if isinstance(value, str) else ""


def card_waiting_on(task):
    value = task.get("waiting_on") if isinstance(task, dict) else None
    if not isinstance(value, str):
        return ""
    return WAITING_ON_ALIASES.get(value.strip().lower(), "")


# -- 工作区：登记表 + 会话目录名还原 ---------------------------------------

def workspace_registry_path():
    override = os.environ.get("FLEET_WORKSPACES_FILE")
    if isinstance(override, str) and override.strip() != "":
        return os.path.expanduser(override.strip())
    return os.path.join(FLEET_WORKSPACE, "state", "fleet_watch", "targets.json")


def load_workspace_registry():
    """T179 维护的工作区登记表：{path 归一化 -> {name, path, mrs, ...}} + 列表。"""
    path = workspace_registry_path()
    by_path, rows = {}, []
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return by_path, rows, {"path": path, "exists": os.path.exists(path)}
    for item in (data.get("workspaces") or []) if isinstance(data, dict) else []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("path") or "").strip()
        ws_path = str(item.get("path") or "").strip()
        if not name and not ws_path:
            continue
        row = dict(item, name=name, path=ws_path)
        rows.append(row)
        for key in {name, ws_path}:
            if key:
                by_path[_workspace_key(key)] = row
    return by_path, rows, {"path": path, "exists": True}


def _workspace_key(text):
    return str(text or "").replace("/", "\\").rstrip("\\").strip().lower()


WORKSPACE_DIR_PREFIX = "--"


def _split_workspace_dir(name):
    """`--D-fleetcord--` -> ("D:", ["dsh", "fleet"])；不是工作区目录名就返回 None。"""
    text = str(name or "")
    if not (text.startswith(WORKSPACE_DIR_PREFIX) and text.endswith(WORKSPACE_DIR_PREFIX)
            and len(text) > 4):
        return None
    body = text[len(WORKSPACE_DIR_PREFIX):-len(WORKSPACE_DIR_PREFIX)]
    if len(body) < 2 or not body[0].isalpha() or body[1] != "-":
        return None
    return body[0].upper() + ":", [part for part in body[2:].split("-") if part]


def decode_workspace_dir(name):
    """会话目录名 -> 工作区路径（尽力还原：用 isdir 验证哪种切分真实存在）。

    还原不出来就退回目录名本身（`--t139-drill--` -> `t139-drill`），只当分组标签用。
    """
    parsed = _split_workspace_dir(name)
    if parsed is None:
        return str(name or "").strip("-")
    drive, tokens = parsed

    def walk(index, built):
        if index == len(tokens):
            return built if os.path.isdir(built) else None
        for end in range(index + 1, len(tokens) + 1):
            candidate = os.path.join(built, "-".join(tokens[index:end]))
            if not os.path.isdir(candidate):
                continue
            found = walk(end, candidate)
            if found:
                return found
        return None

    found = walk(0, drive + "\\")
    return found or "-".join(tokens)


def workspace_label(path, registry_by_path):
    """工作区显示名：登记表优先（前端 !554），否则路径末段，再否则原样。"""
    row = registry_by_path.get(_workspace_key(path))
    if row and row.get("name"):
        return row["name"]
    text = str(path or "").rstrip("\\")
    if text == "":
        return "未标注工作区"
    tail = re.split(r"[\\/]", text)[-1] or text
    return tail if len(tail) <= 24 else tail[:23] + "…"


# -- `fleetd ls`：按工作区分组的只读视图 ------------------------------------
#
# Default grouping is the workspace path stored on the card (T181 field), with
# the registry (`state\fleet_watch\targets.json`) only supplying a display name.
# A card with no workspace falls into 「未标注工作区」. Only passed/paused cards
# and explicit `archivedAt` folds are hidden by default; `--all` brings them back.
# The row contract is exactly: card id, status, one-line title, owner,
# waiting_on, last activity time.

LS_HIDDEN_BY_DEFAULT = ("passed", "paused")


def _ls_last_activity_at(task):
    for field in ("lastActivityAt", "updatedAt", "reportedAt", "noteAt", "ownerAt"):
        value = task.get(field) if isinstance(task, dict) else None
        if isinstance(value, str) and value.strip() != "":
            return value
    return ""


def _ls_workspace(task, registry_rows, aliases):
    """Card workspace, falling back to the registry row for its owner/worker.

    Cheap and offline: cards written before T181 have no `workspace`, but the
    workspace registry already ties backend/frontend to their worker aliases.
    """
    workspace = card_workspace(task)
    if workspace:
        return workspace
    candidates = []
    owner = str(task.get("owner") or "").strip().lower()
    if owner:
        candidates.append(owner)
    worker_session = task.get("workerSessionId")
    if isinstance(worker_session, str) and worker_session.strip():
        key = session_key(worker_session)
        candidates.extend(alias for alias, sid in aliases.items()
                          if isinstance(sid, str) and session_key(sid) == key)
    for row in registry_rows:
        if not isinstance(row, dict):
            continue
        needles = {str(row.get("worker") or "").strip().lower(),
                   str(row.get("session") or "").strip().lower()}
        needles.discard("")
        if needles.intersection(candidates):
            return str(row.get("path") or "")
    return ""


def build_ls_row(task, now=None):
    now = now or _now_local()
    stamp = _ms_of(_ls_last_activity_at(task))
    age = _minutes_since_ms(stamp, now)
    stalled_at = task.get("stalledAt") if isinstance(task, dict) else None
    return {
        "taskId": _task_id(task),
        "status": str(task.get("status") or ""),
        "title": _short(task.get("title") or task.get("id") or "-", 60),
        "owner": str(task.get("owner") or "-"),
        "waitingOn": card_waiting_on(task) or "-",
        "lastActivityAt": _ls_last_activity_at(task),
        "lastActivity": _fmt_ago(age),
        "ageMinutes": round(age, 1) if age is not None else None,
        "workspace": card_workspace(task),
        "archived": bool(task.get("archivedAt")),
        # T369: an observability mark, never a status: the view shows it next to
        # the real status so the board stays readable.
        "stalled": bool(stalled_at),
        "stalledAt": str(stalled_at or ""),
        "stalledLabel": _stalled_age_label(stalled_at, now) if stalled_at else "",
        "stalledReason": str(task.get("stalledReason") or ""),
    }


def _ls_group_label(path, registry_by_path):
    label = workspace_label(path, registry_by_path)
    if label.endswith("fleetcord") or label == "fleetcord":
        return "Fleet 自身"
    return label


def build_ls_groups(state, include_all=False, now=None):
    """Group visible cards by their workspace path; registry only names groups."""
    now = now or _now_local()
    registry_by_path, registry_rows, _meta = load_workspace_registry()
    aliases = _alias_table()
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    groups = {}
    for task in tasks:
        if not isinstance(task, dict):
            continue
        status = str(task.get("status") or "")
        archived = bool(task.get("archivedAt"))
        if not include_all and (status in LS_HIDDEN_BY_DEFAULT or archived):
            continue
        path = _ls_workspace(task, registry_rows, aliases)
        key = _workspace_key(path)
        group = groups.setdefault(key, {"path": path, "cards": []})
        row = build_ls_row(task, now)
        row["workspace"] = path
        group["cards"].append(row)
    registry_order = {_workspace_key(row.get("path")): index
                      for index, row in enumerate(registry_rows) if row.get("path")}
    registry_order.pop("", None)

    def sort_key(item):
        key = item[0]
        if key == "":
            return (2, 0, "")
        if key in registry_order:
            return (0, registry_order[key], "")
        return (1, key, "")

    ordered = []
    for key, group in sorted(groups.items(), key=sort_key):
        # Most recent activity first inside a workspace; unknown timestamps last.
        cards = sorted(group["cards"],
                       key=lambda row: row["ageMinutes"] if row["ageMinutes"] is not None else float("inf"))
        ordered.append({
            "key": key or "unassigned",
            "label": _ls_group_label(group["path"], registry_by_path) if key else "未标注工作区",
            "path": group["path"],
            "cards": cards,
        })
    return ordered


def _ls_status_text(row):
    """Status column plus the T369 stall mark, never replacing the real status."""
    label = row.get("stalledLabel") or ""
    return (str(row.get("status") or "") + (" " + label if label else "")).strip()


def print_ls(groups, flat=False):
    row_format = "  %-6s  %-12s  %-50s  %-10s  %-9s  %s"
    flat_format = "  %-14s  %-6s  %-12s  %-42s  %-10s  %-9s  %s"
    empty = "（没有进行中的卡；--all 看 passed/paused/归档）"
    total = 0
    if flat:
        print(flat_format % ("工作区", "卡 id", "状态", "一句话标题",
                             "owner", "waiting_on", "最后活动"))
        for group in groups:
            for row in group["cards"]:
                total += 1
                print(flat_format % (group["label"], row["taskId"], _ls_status_text(row),
                                     row["title"], row["owner"], row["waitingOn"],
                                     row["lastActivity"]))
        if not groups:
            print(empty)
    else:
        for group in groups:
            print("%s（%d）" % (group["label"], len(group["cards"])))
            print(row_format % ("卡 id", "状态", "一句话标题", "owner", "waiting_on", "最后活动"))
            for row in group["cards"]:
                total += 1
                print(row_format % (row["taskId"], _ls_status_text(row), row["title"],
                                    row["owner"], row["waitingOn"], row["lastActivity"]))
            print()
        if not groups:
            print(empty)
    print("共 %d 张 · %d 个工作区" % (total, len(groups)))


def command_ls(args):
    """Default `--by-workspace` grouped view; `--flat` one line per card; `--all`. """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    try:
        state = _decode_state(_read_state_bytes())
    except FleetdError as error:
        print("ls: %s" % error, file=sys.stderr)
        return 3
    except OSError as error:
        print("ls: state error: %s" % error, file=sys.stderr)
        return 3
    include_all = bool(getattr(args, "all", False))
    groups = build_ls_groups(state, include_all=include_all)
    counts = {group["key"]: len(group["cards"]) for group in groups}
    if getattr(args, "json", False):
        print(json.dumps({
            "ok": True,
            "generatedAt": _local_iso(),
            "byWorkspace": not bool(getattr(args, "flat", False)),
            "includeAll": include_all,
            "groups": groups,
            "counts": counts,
        }, ensure_ascii=True, indent=2))
        return 0
    print_ls(groups, flat=bool(getattr(args, "flat", False)))
    return 0


# -- 外部对象：worker 会话日志 / MR 事实 ------------------------------------

def tail_session_events(path, tail_bytes=262144, max_events=80):
    """只读会话日志尾部：不整文件解压，够拿「最后一个事件」就行。"""
    try:
        stat = os.stat(path)
        size = stat.st_size
        start = max(0, size - int(tail_bytes))
        with open(path, "rb") as handle:
            handle.seek(start)
            data = handle.read()
    except OSError:
        return None
    position = 0
    if start > 0:
        index = data.find(ZSTD_MAGIC)
        if index < 0:
            return None
        position = index
    frames, _consumed, _error = _decompress_frames(data[position:])
    if not frames:
        return None
    payload = b"".join(frame[2] for frame in frames)
    events = []
    for raw_line in payload.split(b"\n"):
        line = raw_line.strip()
        if not line:
            continue
        try:
            event = json.loads(line.decode("utf-8", "replace"))
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events[-max_events:]


def session_summary(path):
    """一次会话日志的「最后外部事实」：{lastType,lastTimeMs,turn,mtimeMs,events}。"""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    key = (path, stat.st_size, int(stat.st_mtime * 1000))
    cached = _SESSION_TAIL_CACHE.get(key)
    if cached is not None:
        return cached
    summary = {"path": path, "mtimeMs": int(stat.st_mtime * 1000), "lastType": None,
               "lastTimeMs": None, "turn": "unknown", "events": 0}
    events = tail_session_events(path)
    if events:
        summary["events"] = len(events)
        last_turn = None
        for event in events:
            kind = event.get("type")
            if isinstance(kind, str) and kind != "":
                summary["lastType"] = kind
                if kind in ("turn/end", "turn/start"):
                    last_turn = kind
            stamp = event.get("time")
            if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
                summary["lastTimeMs"] = int(stamp)
        if last_turn == "turn/end":
            summary["turn"] = "ended"
        elif last_turn == "turn/start":
            summary["turn"] = "running"
    _SESSION_TAIL_CACHE[key] = summary
    return summary


def session_summary_for(session_id, path_index):
    if not isinstance(session_id, str) or session_id.strip() == "":
        return None, None
    path = (path_index or {}).get(session_key(session_id.strip()))
    if path is None:
        return None, None
    return path, session_summary(path)


def session_workspace_dir_name(path):
    """`.../sessions/<workspace dir>/<session dir>/session.v4.jsonl.zstd` -> 工作区目录名。"""
    try:
        return os.path.basename(os.path.dirname(os.path.dirname(path)))
    except (TypeError, ValueError):
        return ""


def fleet_watch_state_path():
    override = os.environ.get("FLEET_WATCH_STATE")
    if isinstance(override, str) and override.strip() != "":
        return override.strip()
    return os.path.join(FLEET_WORKSPACE, "state", "fleet_watch", "state.json")


MR_URL_RE = re.compile(r"^(?P<base>.*?)/(?P<project>[^/]+(?:/[^/]+)*?)/-/merge_requests/(?P<iid>\d+)")
MR_TITLE_REF_RE = re.compile(r"#(\d{3,6})")
CARD_MR_REF_RE = re.compile(r"!(\d{2,6})")


def load_mr_facts():
    """读 fleet_watch 采集的 MR 外部事实（只读；缺失/损坏返回空）。"""
    path = fleet_watch_state_path()
    facts = []
    meta = {"path": path, "exists": os.path.exists(path), "mtimeMs": None,
            "count": 0, "lastAtMs": None, "error": None}
    try:
        meta["mtimeMs"] = int(os.stat(path).st_mtime * 1000)
    except OSError:
        return facts, meta
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as error:
        meta["error"] = str(error)
        return facts, meta
    mrs = data.get("mrs") if isinstance(data, dict) else None
    if not isinstance(mrs, dict):
        return facts, meta
    for name, entry in mrs.items():
        if not isinstance(entry, dict):
            continue
        review = entry.get("latest_review") if isinstance(entry.get("latest_review"), dict) else {}
        url = str(review.get("url") or entry.get("url") or "")
        project, iid = "", None
        match = MR_URL_RE.match(url)
        if match is not None:
            project = match.group("project")
            iid = int(match.group("iid"))
        title = str(entry.get("title") or "")
        review_at = review.get("created_at")
        fact = {
            "name": name,
            "iid": iid,
            "project": project,
            "title": title,
            "verdict": str(review.get("verdict") or ""),
            "blocking": int(review.get("blocking") or 0) if str(review.get("blocking") or "0").lstrip("-").isdigit() else 0,
            "suggestions": int(review.get("suggestions") or 0) if str(review.get("suggestions") or "0").isdigit() else 0,
            "pipeline": str(entry.get("pipeline") or ""),
            "reviewAt": review_at if isinstance(review_at, str) else None,
            "reviewAtMs": _ms_of(review_at),
            "refs": set(MR_TITLE_REF_RE.findall(title)),
        }
        facts.append(fact)
        if fact["reviewAtMs"] and (meta["lastAtMs"] is None or fact["reviewAtMs"] > meta["lastAtMs"]):
            meta["lastAtMs"] = fact["reviewAtMs"]
    facts.sort(key=lambda item: item["reviewAtMs"] or 0, reverse=True)
    meta["count"] = len(facts)
    return facts, meta


def match_mr_fact(task, facts):
    """卡 -> 外部 MR 事实：备注里出现 `!1222`，或标题/备注里的 `#3975` 命中 MR 标题。"""
    if not facts:
        return None
    text = "%s\n%s" % (task.get("title") or "", task.get("note") or "")
    mentioned = {int(value) for value in CARD_MR_REF_RE.findall(text)}
    issues = set(MR_TITLE_REF_RE.findall(text))
    best = None
    for fact in facts:
        hit = (fact["iid"] is not None and fact["iid"] in mentioned) or bool(fact["refs"] & issues)
        if not hit:
            continue
        if best is None or (fact["reviewAtMs"] or 0) > (best["reviewAtMs"] or 0):
            best = fact
    return best


def mr_fact_text(fact, with_pipeline=False):
    """`!554 打回 阻塞1`（pipeline 默认不显示，避免占版面；--json 里有）。"""
    if not fact:
        return ""
    iid = fact.get("iid")
    head = "!%s" % iid if iid is not None else (fact.get("name") or "MR")
    bits = [head]
    verdict = fact.get("verdict") or ""
    if verdict:
        bits.append(verdict)
        if fact.get("blocking"):
            bits.append("阻塞%d" % fact["blocking"])
    else:
        bits.append("无评审")
    if with_pipeline and fact.get("pipeline"):
        bits.append("pipe=%s" % fact["pipeline"])
    return " ".join(bits)


def alias_by_session(targets):
    mapping = {}
    for alias in sorted(targets or {}):
        mapping.setdefault(session_key(targets[alias]), alias)
    return mapping


# -- 视图：卡片 -> 工作区 -> 「正在做什么 / 是否需要你 / 下一步」--------------

ACTION_ASK_USER = "ask_user"
ACTION_DISPATCH = "dispatch"
ACTION_WAIT_ENV = "wait_env"
ACTION_INFLIGHT = "inflight"
ACTION_ZOMBIE = "zombie"
ACTION_DONE = "done"
ACTION_ORDER = (ACTION_ASK_USER, ACTION_DISPATCH, ACTION_WAIT_ENV, ACTION_INFLIGHT)


def pending_card_confirmations(tasks, limit=8):
    """Cards delivered (passed/verifying) without the user's explicit OK."""
    rows = []
    for task in tasks or []:
        if not isinstance(task, dict):
            continue
        if isinstance(task.get("archivedAt"), str) and task["archivedAt"] != "":
            continue
        if str(task.get("status") or "") not in ("passed", "verifying"):
            continue
        if isinstance(task.get("userConfirmedAt"), str) and task["userConfirmedAt"].strip() != "":
            continue
        rows.append({"taskId": str(task.get("id") or ""),
                     "title": " ".join(str(task.get("title") or "").split())})
    return rows[:max(0, int(limit))]


def collect_workspace_view(state, now=None, session_index=None):
    """把卡片按工作区分组，并给每张卡一个「现在算什么」的简单分类（无状态机）。"""
    now = now or _now_local()
    targets = load_targets()
    session_alias = alias_by_session(targets)
    paths = session_file_index() if session_index is None else session_index
    facts, mr_meta = load_mr_facts()
    registry_by_path, registry_rows, registry_meta = load_workspace_registry()
    tasks = [task for task in (state.get("tasks") or []) if isinstance(task, dict)]

    cards = []
    for task in tasks:
        task_id = _task_id(task)
        status = str(task.get("status") or "")
        worker = task.get("workerSessionId") if isinstance(task.get("workerSessionId"), str) else ""
        archived = isinstance(task.get("archivedAt"), str) and task.get("archivedAt") != ""
        terminal = status in REPORT_TERMINAL_STATUSES
        path, session = session_summary_for(worker, paths) if worker else (None, None)
        workspace_path = card_workspace(task)
        if workspace_path == "" and path:
            workspace_path = decode_workspace_dir(session_workspace_dir_name(path))
        fact = match_mr_fact(task, facts)
        last_ms = None
        last_text = ""
        if session:
            stamp = session.get("lastTimeMs") or session.get("mtimeMs")
            last_ms = stamp
            last_text = "%s@%s" % (EVENT_LABELS.get(session.get("lastType") or "",
                                                    session.get("lastType") or "日志"),
                                   _fmt_clock(stamp))
        if fact and (fact.get("reviewAtMs") or 0) > (last_ms or 0):
            last_ms = fact["reviewAtMs"]
            last_text = mr_fact_text(fact)
        updated_ms = _ms_of(task.get("updatedAt") or task.get("reportedAt"))
        stalled_at = task.get("stalledAt")
        stalled_ms = _ms_of(stalled_at)
        waiting_on = card_waiting_on(task)
        blocking = (fact or {}).get("blocking") or 0
        verdict = (fact or {}).get("verdict") or ""
        turn = (session or {}).get("turn")
        # 分类：只回答「现在这事卡在谁那儿」，不做队列/不做依赖图。
        # archived 先分流（归档=已收走）；paused 在 terminal 之前分流（挂起等外部条件）。
        if archived:
            action = ACTION_DONE if terminal else ACTION_ZOMBIE
        elif status == "paused":
            action = ACTION_WAIT_ENV
        elif terminal:
            action = ACTION_DONE
        elif waiting_on == "user" or status == "needs_decision":
            action = ACTION_ASK_USER
        elif status == "blocked":
            # Explicitly blocked cards need a human to unblock; do not classify
            # them as "worker is running" (T212/T203 review).
            action = ACTION_ASK_USER
        elif status in ("queued", "dispatched", "rework"):
            action = ACTION_DISPATCH
        elif not worker or session is None:
            action = ACTION_DISPATCH
        elif status == "verifying" and verdict == "打回" and blocking > 0 and turn == "ended":
            action = ACTION_DISPATCH
        elif waiting_on in ("dev", "prod"):
            action = ACTION_WAIT_ENV
        else:
            action = ACTION_INFLIGHT
        # 「等多久」：打回按评审落地时间算，其余按卡片最后一次改动算。
        if action == ACTION_DISPATCH and verdict == "打回" and fact and fact.get("reviewAtMs"):
            wait_anchor = fact["reviewAtMs"]
        else:
            wait_anchor = updated_ms
        cards.append({
            "taskId": task_id,
            "title": " ".join(str(task.get("title") or task_id).split()),
            "status": status,
            "round": task.get("round") or 0,
            "workspacePath": workspace_path,
            "owner": session_alias.get(session_key(worker)) if worker else "",
            "workerSessionId": worker,
            "workerTurn": turn,
            "archived": archived,
            "terminal": terminal,
            "waitingOn": waiting_on,
            "action": action,
            "mrFact": fact,
            "lastFact": last_text or ("卡片更新 %s" % _fmt_clock(updated_ms)),
            "lastFactAtMs": last_ms or updated_ms,
            "silenceMinutes": _minutes_since_ms(last_ms or updated_ms, now),
            "waitAnchorMs": wait_anchor,
            "waitingMinutes": _minutes_since_ms(wait_anchor or updated_ms, now),
            "updatedAt": task.get("updatedAt"),
            "updatedMs": updated_ms,
            "acceptance": task.get("acceptance") if isinstance(task.get("acceptance"), dict) else {},
            "note": str(task.get("note") or ""),
            "stalled": stalled_ms is not None,
            "stalledAt": str(stalled_at or ""),
            "stalledLabel": _stalled_age_label(stalled_at, now) if stalled_at else "",
            "stalledReason": str(task.get("stalledReason") or ""),
            "task": task,
        })

    groups = {}
    for card in cards:
        if card["action"] == ACTION_DONE:
            continue
        key = _workspace_key(card["workspacePath"]) or "未标注工作区"
        group = groups.setdefault(key, {"path": card["workspacePath"], "cards": []})
        group["cards"].append(card)
    workspaces = []
    for key, group in groups.items():
        name = workspace_label(group["path"], registry_by_path)
        active = [card for card in group["cards"]
                  if card["action"] in (ACTION_ASK_USER, ACTION_DISPATCH,
                                        ACTION_WAIT_ENV, ACTION_INFLIGHT)]
        zombies = [card for card in group["cards"] if card["action"] == ACTION_ZOMBIE]
        if not active:
            continue
        workspaces.append(build_workspace_row(name, group["path"], active, zombies, now))
    workspaces.sort(key=lambda row: (row["needsYou"] is not True, -row["updatedMs"]))
    todos = collect_todos(cards, registry_by_path)
    counts = {
        "cards": len(cards),
        "workspaces": len(workspaces),
        "askUser": sum(1 for card in cards if card["action"] == ACTION_ASK_USER),
        "dispatch": sum(1 for card in cards if card["action"] == ACTION_DISPATCH),
        "waitEnv": sum(1 for card in cards if card["action"] == ACTION_WAIT_ENV),
        "inflight": sum(1 for card in cards if card["action"] == ACTION_INFLIGHT),
        "zombies": sum(1 for card in cards if card["action"] == ACTION_ZOMBIE),
    }
    return {
        "generatedAt": _local_iso(now),
        "generatedAtMs": int(now.timestamp() * 1000),
        "workspaces": workspaces,
        "todos": todos,
        "cards": cards,
        "confirmations": pending_card_confirmations(tasks),
        "counts": counts,
        "mrFacts": facts,
        "mrMeta": mr_meta,
        "registry": {"rows": registry_rows, "meta": registry_meta,
                     "byPath": {k: v.get("name") for k, v in registry_by_path.items()}},
        "sessionPaths": paths,
        "now": now,
    }


def build_workspace_row(name, path, active, zombies, now):
    """一个工作区一句话 + 是否要你 + 下一步。"""
    by_action = {action: [card for card in active if card["action"] == action]
                 for action in ACTION_ORDER}
    # 「正在做什么」优先说最该被看到的那张：等你回话 > 等你派 > 等环境 > 在跑。
    ordered = [card for action in ACTION_ORDER for card in by_action[action]]
    top = ordered[0] if ordered else max(active, key=lambda card: card.get("updatedMs") or 0)
    # 不在这里贴 MR 结论：卡片可能属于别的工作区（如 fleetcord 卡备注里提到 !1222），
    # 贴上去会误导；打回/流水线事实只用于分类与「为什么能派」。
    doing = _short(top["title"], 30)
    if len(active) > 1:
        doing += "（+%d 张）" % (len(active) - 1)
    needs_you = bool(by_action[ACTION_ASK_USER] or by_action[ACTION_DISPATCH])
    if by_action[ACTION_ASK_USER]:
        asked = by_action[ACTION_ASK_USER]
        reason = "等你回话：%s" % "；".join(_short(card["title"], 18) for card in asked[:2])
        next_step = "你回一句 → %s" % (
            "派 " + by_action[ACTION_DISPATCH][0]["taskId"] if by_action[ACTION_DISPATCH] else "我继续派")
    elif by_action[ACTION_DISPATCH]:
        card = by_action[ACTION_DISPATCH][0]
        reason = "等你派：%s（%s）" % (card["taskId"], _dispatch_reason(card))
        next_step = "派 %s → %s" % (card["taskId"], _assignee_hint(card))
    elif by_action[ACTION_WAIT_ENV]:
        card = by_action[ACTION_WAIT_ENV][0]
        if card["waitingOn"]:
            env = WAITING_ON_VALUES.get(card["waitingOn"], card["waitingOn"])
            reason = "不用你——等 %s（%s 已挂 %s）" % (env, card["taskId"],
                                                    _fmt_age(card.get("silenceMinutes")))
            next_step = "%s条件满足后 → 点部署/解冻 %s" % (env, card["taskId"])
        else:
            reason = "不用你——等外部条件（%s 已挂 %s）" % (card["taskId"],
                                                    _fmt_age(card.get("silenceMinutes")))
            next_step = "外部条件满足后 → 解冻 %s" % card["taskId"]
    else:
        card = by_action[ACTION_INFLIGHT][0]
        reason = "不用你——worker 在跑（%s）" % _short(card.get("owner") or "外部会话", 12)
        next_step = "等 %s 回合结束 → 验收" % card["taskId"]
    return {
        "name": name,
        "path": path,
        "cards": [card["taskId"] for card in active],
        "zombies": [card["taskId"] for card in zombies],
        "doing": doing,
        "needsYou": needs_you,
        "needsYouWhy": reason,
        "next": next_step,
        "updatedMs": top.get("updatedMs") or 0,
    }


def _dispatch_reason(card):
    fact = card.get("mrFact") or {}
    waited = _fmt_age(card.get("waitingMinutes"))
    if not card.get("workerSessionId"):
        return "worker 丢了 %s" % waited
    if fact.get("verdict") == "打回" and fact.get("blocking"):
        return "打回 %s 未派" % waited
    return "等派 %s" % waited


def _assignee_hint(card):
    owner = card.get("owner") or ""
    if owner and card.get("workerTurn") != "running":
        return "复用 %s（原 worker）" % owner
    return "新会话（spawn）"


def collect_todos(cards, registry_by_path):
    """跨工作区待办：先「等你回话」，再「等你派」，最多 5 条（不做排序算法）。"""
    groups = {ACTION_ASK_USER: [], ACTION_DISPATCH: []}
    for card in cards:
        if card["action"] in groups:
            groups[card["action"]].append(card)
    groups[ACTION_ASK_USER].sort(key=lambda card: -(card.get("silenceMinutes") or 0))
    groups[ACTION_DISPATCH].sort(key=lambda card: -(card.get("waitingMinutes") or 0))
    todos = []
    for card in groups[ACTION_ASK_USER][:3]:
        todos.append({
            "taskId": card["taskId"],
            "workspace": workspace_label(card["workspacePath"], registry_by_path),
            "kind": "ask_user",
            "text": "等你定：%s（已挂 %s）" % (_short(card["title"], 22),
                                             _fmt_age(card.get("silenceMinutes"))),
            "next": "你回一句 → 派 %s" % card["taskId"],
        })
    for card in groups[ACTION_DISPATCH]:
        if len(todos) >= OVERVIEW_TODO_LIMIT:
            break
        todos.append({
            "taskId": card["taskId"],
            "workspace": workspace_label(card["workspacePath"], registry_by_path),
            "kind": "dispatch",
            "text": "%s：%s（%s）" % (card["taskId"], _short(card["title"], 20),
                                     _dispatch_reason(card)),
            "next": "派给 %s" % _assignee_hint(card),
        })
    return todos[:OVERVIEW_TODO_LIMIT]


def _heartbeat_age_minutes(heartbeat, now):
    """heartbeat.json 的 lastBeatAtEpoch 是「秒」，其余字段可能是毫秒或 ISO。"""
    value = heartbeat.get("lastBeatAtEpoch")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        stamp_ms = int(value * 1000) if value < 1e11 else int(value)
        return _minutes_since_ms(stamp_ms, now)
    return _minutes_since_ms(_ms_of(heartbeat.get("lastBeatAt")), now)


def freshness_warning(view):
    """只挑一条值得提醒的：MR 采集停了 / watcher 心跳断了。没有就返回 None。"""
    now = view["now"]
    meta = view.get("mrMeta") or {}
    age = _minutes_since_ms(meta.get("mtimeMs"), now)
    if meta.get("exists") and age is not None and age > 15:
        return "MR 采集已停 %s（state\\fleet_watch\\state.json 没更新）" % _fmt_age(age)
    try:
        with open(heartbeat_path(), "r", encoding="utf-8") as handle:
            heartbeat = json.load(handle) or {}
    except (OSError, ValueError):
        return None
    beat = _heartbeat_age_minutes(heartbeat, now)
    if beat is not None and beat > 10:
        return "watcher 心跳断了 %s（parse-reports 可能已停）" % _fmt_age(beat)
    return None


# -- 渲染：overview / brief / next -----------------------------------------

def _overview_lines(view, doing_limit=34, why_limit=32, next_limit=30, todo_limit=OVERVIEW_TODO_LIMIT):
    counts = view["counts"]
    head = "工作区总览 · %s · %d 个工作区｜在跑 %d｜等你 %d（问 %d/派 %d）｜等环境 %d｜僵尸 %d" % (
        view["generatedAt"][:16].replace("T", " "), counts["workspaces"], counts["inflight"],
        counts["askUser"] + counts["dispatch"], counts["askUser"], counts["dispatch"],
        counts["waitEnv"], counts["zombies"])
    lines = [head, "| 工作区 | 正在做什么 | 是否需要你 | 下一步 |", "|---|---|---|---|"]
    for row in view["workspaces"]:
        lines.append("| %s | %s | %s——%s | %s |" % (
            _short(row["name"], 14), _short(row["doing"], doing_limit),
            "是" if row["needsYou"] else "否", _short(row["needsYouWhy"], why_limit),
            _short(row["next"], next_limit)))
    warn = freshness_warning(view)
    if warn:
        lines.append("! %s" % warn)
    todos = view["todos"][:max(0, int(todo_limit))]
    lines.append("跨工作区待办（%d）" % len(todos))
    if not todos:
        lines.append("  无——各工作区都在自己跑，等回合结束再验收")
    for index, todo in enumerate(todos, start=1):
        lines.append("  %d. %s [%s] %s" % (index, todo["taskId"], _short(todo["workspace"], 10),
                                           _short(todo["text"], 46)))
    # T217：要求台账的「待你确认」只占一行，没东西可确认就完全不出现（不刷屏）。
    audit_line = requirements_audit_line(load_requirements_audit(), limit=2)
    if audit_line:
        lines.append("待你确认（要求台账）：%s" % audit_line)
    return lines


def render_overview(view):
    """≤800 字：工作区一行一句 + 跨工作区待办。"""
    tries = [
        {},
        {"doing_limit": 26, "why_limit": 26, "next_limit": 24, "todo_limit": 4},
        {"doing_limit": 20, "why_limit": 22, "next_limit": 20, "todo_limit": 3},
        {"doing_limit": 16, "why_limit": 18, "next_limit": 16, "todo_limit": 2},
    ]
    text = ""
    for options in tries:
        lines = _overview_lines(view, **options)
        text = "\n".join(lines)
        if len(text) <= OVERVIEW_TEXT_BUDGET:
            return text
    suffix = "\n…（超预算，--json 看全量）"
    return text[:max(0, OVERVIEW_TEXT_BUDGET - len(suffix))].rstrip() + suffix


def _requirements_payload():
    """机读：只给审计需要的字段，别把整段原话塞进 overview JSON。"""
    audit = load_requirements_audit()
    payload = {
        "file": audit.get("file"),
        "counts": audit.get("counts"),
        "pending": [{"id": item.get("id"), "cardId": item.get("cardId"),
                     "requirement": item.get("requirement")} for item in audit.get("pending") or []],
        "landedUnconfirmed": [{"id": item.get("id"), "cardId": item.get("cardId"),
                               "requirement": item.get("requirement"),
                               "evidence": [e.get("path") for e in item.get("evidence") or []]}
                              for item in audit.get("landedUnconfirmed") or []],
        "noEvidence": [item.get("id") for item in audit.get("noEvidence") or []],
        "line": requirements_audit_line(audit),
    }
    if audit.get("error"):
        payload["error"] = audit["error"]
    return payload


def overview_payload(view):
    return {
        "ok": True,
        "generatedAt": view["generatedAt"],
        "counts": view["counts"],
        "workspaces": [{
            "name": row["name"],
            "path": row["path"],
            "cards": row["cards"],
            "doing": row["doing"],
            "needsYou": row["needsYou"],
            "needsYouWhy": row["needsYouWhy"],
            "next": row["next"],
        } for row in view["workspaces"]],
        "todos": view["todos"],
        "requirements": _requirements_payload(),
        "freshnessWarning": freshness_warning(view),
        "mrFacts": [{"iid": fact.get("iid"), "project": fact.get("project"),
                     "verdict": fact.get("verdict"), "blocking": fact.get("blocking"),
                     "suggestions": fact.get("suggestions"), "pipeline": fact.get("pipeline"),
                     "reviewAt": fact.get("reviewAt")} for fact in view.get("mrFacts") or []],
        "cards": [{
            "taskId": card["taskId"], "title": card["title"], "status": card["status"],
            "workspace": card["workspacePath"], "waitingOn": card["waitingOn"],
            "action": card["action"], "owner": card["owner"],
            "lastFact": card["lastFact"],
            "silenceMinutes": round(card["silenceMinutes"], 1) if card.get("silenceMinutes") is not None else None,
        } for card in view["cards"]],
        "overviewFile": overview_path(),
        "stateFile": state_path(),
    }


def _confirm_section_line(view, req_limit=3, card_limit=3):
    """「待你确认」段（T215 卡片 + T217 要求台账），没有就返回 "无"。"""
    cards = [item for item in view.get("confirmations") or [] if isinstance(item, dict)]
    parts = []
    if cards:
        parts.append("卡片 %d（%s）" % (
            len(cards), "、".join("%s %s" % (item.get("taskId"), _short(item.get("title"), 10))
                                 for item in cards[:card_limit])))
    audit_line = requirements_audit_line(load_requirements_audit(), limit=req_limit)
    if audit_line:
        parts.append("要求台账：" + audit_line)
    return "；".join(parts) or "无"


def render_brief(view):
    """≤2000 字接班简报：新会话 30 秒接上。"""
    counts = view["counts"]
    lines = ["【接班简报 · %s】你接手总监工。下面是文件快照，别靠上下文回忆。" %
             view["generatedAt"][:16].replace("T", " ")]
    goals = []
    for row in view["workspaces"]:
        if len(goals) >= 3:
            break
        goals.append("%s：%s" % (row["name"], _short(row["doing"], 20)))
    lines.append("① 当前在忙：" + ("；".join(goals) or "无活跃工作区"))
    lines.append("② 各工作区（%d）：" % counts["workspaces"])
    for row in view["workspaces"]:
        lines.append("  %s｜%s｜%s" % (
            row["name"], _short(row["doing"], 22),
            _short(("%s——%s" if row["needsYou"] else "否——%s") % (
                "要你" if row["needsYou"] else "", row["needsYouWhy"])
                if row["needsYou"] else row["needsYouWhy"], 30)))
        lines.append("    下一步：%s" % _short(row["next"], 34))
    asks = [card for card in view["cards"] if card["action"] == ACTION_ASK_USER]
    if asks:
        lines.append("③ 待决策（%d）：" % len(asks))
        for card in asks[:4]:
            lines.append("  %s %s —— %s" % (card["taskId"], _short(card["title"], 20),
                                            _short(card["note"], 60) or "（见卡片 note）"))
    else:
        lines.append("③ 待决策：无")
    lines.append("④ 硬规矩：")
    for index, rule in enumerate(BRIEF_HARD_RULES, start=1):
        lines.append("  %d) %s" % (index, rule))
    nxt = [row for row in view["todos"]][:NEXT_LIMIT]
    lines.append("⑤ 现在做：%s" % ("；".join("%s %s" % (row["kind"] == "ask_user" and "问" or "派",
                                                       row["taskId"]) for row in nxt) or "无"))
    lines.append("⑥ 之后每轮：overview 看局面 → next 取 3 件事 → 做完 report 写卡。")
    lines.append("⑦ 待你确认：%s" % _confirm_section_line(view))
    text = "\n".join(lines)
    if len(text) > BRIEF_TEXT_BUDGET:
        # 降级：各工作区只留名字+是否要你，note 截短。
        lines = ["【接班简报 · %s】你接手总监工。下面是文件快照，别靠上下文回忆。" %
                 view["generatedAt"][:16].replace("T", " ")]
        lines.append("① 当前在忙：" + ("；".join(goals) or "无活跃工作区"))
        lines.append("② 各工作区（%d）：" % counts["workspaces"])
        for row in view["workspaces"]:
            lines.append("  %s｜%s｜%s" % (row["name"], _short(row["doing"], 16),
                                          ("要你" if row["needsYou"] else "不用你")))
        asks = [card for card in view["cards"] if card["action"] == ACTION_ASK_USER]
        lines.append("③ 待决策（%d）：%s" % (len(asks), "、".join(
            "%s %s" % (card["taskId"], _short(card["title"], 14)) for card in asks[:4]) or "无"))
        lines.append("④ 硬规矩：")
        for index, rule in enumerate(BRIEF_HARD_RULES, start=1):
            lines.append("  %d) %s" % (index, rule))
        lines.append("⑤ 现在做：%s" % ("；".join(
            "%s %s" % ("问" if row["kind"] == "ask_user" else "派", row["taskId"])
            for row in view["todos"][:NEXT_LIMIT]) or "无"))
        lines.append("⑥ 之后每轮：overview → next 3 件 → 做完 report 写卡。")
        lines.append("⑦ 待你确认：%s" % _confirm_section_line(view, req_limit=2, card_limit=2))
        text = "\n".join(lines)
    if len(text) > BRIEF_TEXT_BUDGET:
        suffix = "\n…（超预算，见 overview --json）"
        text = text[:max(0, BRIEF_TEXT_BUDGET - len(suffix))].rstrip() + suffix
    return text


def collect_next(view, limit=NEXT_LIMIT):
    """极简：把待办里最该动手的 3 条翻成「问用户 / 派」两个动作。

    T369: a stalled worker is put first — "the worker went quiet mid-turn" is the
    one item that must be seen before asking the user or dispatching anew.
    """
    limit = max(0, int(limit))
    rows = []
    stalled_cards = [card for card in view["cards"]
                     if card.get("stalled") and card.get("action") != ACTION_DONE]
    stalled_cards.sort(key=lambda card: -(card.get("silenceMinutes") or 0))
    for card in stalled_cards[:limit]:
        rows.append({
            "taskId": card["taskId"], "action": "unstick",
            "workspace": card.get("workspacePath") or "未标注工作区",
            "line": "%s 换人/催：%s %s" % (card.get("stalledLabel") or "⚠stalled",
                                          card["taskId"], _short(card["title"], 20)),
            "why": card.get("stalledReason") or "worker 会话无新事件",
            "assignee": card.get("owner") or "",
        })
    for todo in view["todos"][:max(0, limit - len(rows))]:
        card = next((item for item in view["cards"] if item["taskId"] == todo["taskId"]), None)
        if card is None:
            continue
        if todo["kind"] == "ask_user":
            rows.append({
                "taskId": card["taskId"], "action": "ask_user", "workspace": todo["workspace"],
                "line": "问用户：%s —— %s" % (_short(card["title"], 24),
                                            _short(card["note"], 46) or "见卡片 note"),
                "why": "已挂 %s" % _fmt_age(card.get("silenceMinutes")),
                "assignee": None,
            })
        else:
            rows.append({
                "taskId": card["taskId"], "action": "dispatch", "workspace": todo["workspace"],
                "line": "派：%s %s → %s" % (card["taskId"], _short(card["title"], 20),
                                           _assignee_hint(card)),
                "why": _dispatch_reason(card),
                "assignee": card.get("owner") or "",
            })
    return rows


def _command_situation_alias(args):
    """旧命令名兼容：situation 已收敛为 overview（不写 situation.md）。"""
    print("situation 已收敛为 overview（T181 收敛版），本次按 overview 输出；"
          "请改用 `fleetd overview`。", file=sys.stderr)
    if getattr(args, "write", False):
        print("注：--write 现在落 state\\overview.md。", file=sys.stderr)
    return command_overview(args)


def command_overview(args):
    try:
        state = _decode_state(_read_state_bytes())
    except FleetdError as error:
        print("overview: %s" % error, file=sys.stderr)
        return 3
    view = collect_workspace_view(state)
    text = render_overview(view)
    payload = overview_payload(view)
    payload["text"] = text
    if getattr(args, "write", False):
        path = overview_path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp-%d" % os.getpid()
            header = ("# 工作区总览 · %s\n\n> `fleetd overview --write` 生成于 %s；机读 `fleetd overview --json`；"
                      "接班 `fleetd brief`。\n\n" % (
                          view["generatedAt"][:19].replace("T", " "), view["generatedAt"]))
            with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(header + text + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        except OSError as error:
            print("overview: cannot write %s: %s" % (path, error), file=sys.stderr)
            return 3
        payload["writtenTo"] = path
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=True, indent=2))
        return 0
    print(text)
    if payload.get("writtenTo"):
        print("\n（已写入 %s，%d 字）" % (payload["writtenTo"], len(text)))
    return 0


def command_next(args):
    try:
        state = _decode_state(_read_state_bytes())
    except FleetdError as error:
        print("next: %s" % error, file=sys.stderr)
        return 3
    limit = NEXT_LIMIT if getattr(args, "limit", None) is None else int(args.limit)
    if limit < 0:
        print("next: --limit must be >= 0", file=sys.stderr)
        return 1
    view = collect_workspace_view(state)
    rows = collect_next(view, limit)
    if getattr(args, "json", False):
        print(json.dumps({"ok": True, "generatedAt": view["generatedAt"], "limit": limit,
                          "queue": rows, "counts": view["counts"]},
                         ensure_ascii=True, indent=2))
        return 0
    print("现在该做的 %d 件事（就问用户 / 就派，不做排序）" % len(rows))
    for index, row in enumerate(rows, start=1):
        print("%d. [%s] %s（%s）" % (index, row["workspace"], row["line"], row["why"]))
    if not rows:
        print("  （没有：各工作区都在跑或都在等环境，先等回合结束）")
    return 0


def command_brief(args):
    try:
        state = _decode_state(_read_state_bytes())
    except FleetdError as error:
        print("brief: %s" % error, file=sys.stderr)
        return 3
    view = collect_workspace_view(state)
    text = render_brief(view)
    if getattr(args, "json", False):
        print(json.dumps({"ok": True, "generatedAt": view["generatedAt"],
                          "charCount": len(text), "budget": BRIEF_TEXT_BUDGET,
                          "counts": view["counts"], "text": text},
                         ensure_ascii=True, indent=2))
        return 0
    print(text)
    return 0


INBOX_STATE_FILE = os.path.join(FLEET_WORKSPACE, "state", "fleet_watch", "inbox_state.json")
DEPLOY_JOB_RE = re.compile(r"deploy|release|publish", re.I)


# -- 用户要求台账 CLI（T217）-----------------------------------------------

def _req_streams():
    """GBK 控制台也不能让中文行把写盘成功变成失败（同 command_report）。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass


def requirement_line(entry):
    flags = [REQ_STATUS_LABELS.get(entry.get("status"), str(entry.get("status") or "?"))]
    if entry.get("status") == "landed":
        flags.append("已确认" if entry.get("confirmedByUser") else "待用户确认")
    tail = [str(entry.get("cardId"))] if entry.get("cardId") else []
    evidence = entry.get("evidence") or []
    tail.append("证据 %d" % len(evidence) if evidence else "无证据")
    return "%s · %s · %s · %s" % (entry.get("id") or "-", "/".join(flags),
                                  _short(entry.get("requirement"), 46), " · ".join(tail))


def _requirement_payload(entry, **extra):
    payload = {"ok": True, "requirement": entry, "file": requirements_path()}
    payload.update(extra)
    return payload


def command_req_add(args):
    """Exit: 0 written, 1 invalid input, 3 ledger/lock failure."""
    _req_streams()
    try:
        entry = add_requirement(quote=getattr(args, "quote", ""),
                                requirement=getattr(args, "requirement", ""),
                                card=getattr(args, "card", None),
                                status=getattr(args, "status", None) or "pending",
                                evidence=getattr(args, "evidence", None) or [])
    except RequirementError as error:
        message = str(error)
        code = 1 if not message.startswith(("无法写入", "requirements.json 一直在变")) else 3
        print("req add: %s" % message, file=sys.stderr)
        return code
    except (FleetdError, OSError) as error:
        print("req add: %s" % error, file=sys.stderr)
        return 3
    if getattr(args, "json", False):
        print(json.dumps(_requirement_payload(entry), ensure_ascii=True, indent=2))
        return 0
    print("已登记 %s（%s）：%s" % (entry["id"], REQ_STATUS_LABELS[entry["status"]],
                                  _short(entry["requirement"], 60)))
    print("  还差：%s" % (
        "用户确认（确认后 fleetd req confirm --id %s）" % entry["id"]
        if entry["status"] == "landed" else
        "落地证据（fleetd req landed --id %s --evidence <path>）" % entry["id"]))
    return 0


def command_req_list(args):
    _req_streams()
    try:
        doc = decode_requirements(_read_requirements_bytes())
    except (RequirementError, OSError) as error:
        print("req list: %s" % error, file=sys.stderr)
        return 1
    items = doc.get("requirements") or []
    if getattr(args, "pending", False):
        items = [item for item in items if item.get("status") != "landed"]
    elif getattr(args, "status", None):
        try:
            wanted = normalize_requirement_status(args.status)
        except RequirementError as error:
            print("req list: %s" % error, file=sys.stderr)
            return 1
        items = [item for item in items if item.get("status") == wanted]
    if getattr(args, "json", False):
        print(json.dumps({"ok": True, "count": len(items), "file": requirements_path(),
                          "requirements": items}, ensure_ascii=True, indent=2))
        return 0
    if not items:
        print("要求台账：0 条（%s）" % requirements_path())
        return 0
    print("要求台账（%d 条）· %s" % (len(items), requirements_path()))
    for entry in items:
        print("  " + requirement_line(entry))
    return 0


def command_req_confirm(args):
    _req_streams()
    try:
        entry = confirm_requirement(getattr(args, "id", ""))
    except RequirementError as error:
        print("req confirm: %s" % error, file=sys.stderr)
        return 1
    except (FleetdError, OSError) as error:
        print("req confirm: %s" % error, file=sys.stderr)
        return 3
    if getattr(args, "json", False):
        print(json.dumps(_requirement_payload(entry), ensure_ascii=True, indent=2))
        return 0
    print("%s 已标记用户确认（%s）" % (entry["id"], _short(entry["requirement"], 50)))
    return 0


def command_req_landed(args):
    _req_streams()
    try:
        entry = land_requirement(getattr(args, "id", ""),
                                 getattr(args, "evidence", None) or [])
    except RequirementError as error:
        print("req landed: %s" % error, file=sys.stderr)
        return 1
    except (FleetdError, OSError) as error:
        print("req landed: %s" % error, file=sys.stderr)
        return 3
    missing = [item["path"] for item in entry.get("evidence") or []
               if not _requirement_evidence_exists(item["path"])]
    if missing:
        print("req landed: warn: 证据路径不存在（仍记为 %s）：%s"
              % (entry["id"], "、".join(missing[:3])), file=sys.stderr)
    if getattr(args, "json", False):
        print(json.dumps(_requirement_payload(entry, missingEvidence=missing),
                         ensure_ascii=True, indent=2))
        return 0
    print("%s 已落地（证据 %d 条）；用户还没确认，记得写进本轮「待你确认」段"
          % (entry["id"], len(entry.get("evidence") or [])))
    return 0


def command_req_status(args):
    _req_streams()
    try:
        entry = set_requirement_status(getattr(args, "id", ""), getattr(args, "status", ""))
    except RequirementError as error:
        print("req status: %s" % error, file=sys.stderr)
        return 1
    except (FleetdError, OSError) as error:
        print("req status: %s" % error, file=sys.stderr)
        return 3
    if getattr(args, "json", False):
        print(json.dumps(_requirement_payload(entry), ensure_ascii=True, indent=2))
        return 0
    print("%s → %s" % (entry["id"], REQ_STATUS_LABELS[entry["status"]]))
    return 0


def _requirement_evidence_exists(path):
    text = str(path or "").strip()
    if text == "" or "://" in text:
        return True
    candidates = [text]
    if not os.path.isabs(text):
        candidates.append(os.path.join(FLEET_WORKSPACE, text))
    return any(os.path.exists(item) for item in candidates)


def command_req_audit(args):
    _req_streams()
    audit = load_requirements_audit()
    if getattr(args, "json", False):
        print(json.dumps({"ok": True, "file": audit["file"], "counts": audit["counts"],
                          "pending": audit["pending"], "blocked": audit["blocked"],
                          "landedUnconfirmed": audit["landedUnconfirmed"],
                          "noEvidence": audit["noEvidence"],
                          "line": requirements_audit_line(audit),
                          "error": audit.get("error")}, ensure_ascii=True, indent=2))
        return 0
    counts = audit["counts"]
    if audit.get("error"):
        print("req audit: warn: %s" % audit["error"], file=sys.stderr)
    print("要求台账审计 · %d 条（已落地 %d / 待落地 %d / 受阻 %d / 已确认 %d）"
          % (counts["total"], counts["landed"], counts["pending"], counts["blocked"],
             counts["confirmed"]))
    sections = (
        ("未落地", audit["pending"] + audit["blocked"],
         "fleetd req landed --id Rxx --evidence <path>"),
        ("已落地但未经用户确认", audit["landedUnconfirmed"],
         "fleetd req confirm --id Rxx"),
        ("已落地但没有 evidence", audit["noEvidence"],
         "fleetd req landed --id Rxx --evidence <path>"),
    )
    for title, items, hint in sections:
        if not items:
            print("  %s：无" % title)
            continue
        print("  %s（%d）：" % (title, len(items)))
        for entry in items:
            print("    " + requirement_line(entry))
        print("    → %s" % hint)
    line = requirements_audit_line(audit)
    print("待你确认：%s" % (line or "无"))
    return 0


def command_req(args):
    print("req: 子命令 add / list / confirm / landed / status / audit（fleetd req --help）",
          file=sys.stderr)
    return 2


def _workspaces_config():
    # One resolver for every consumer: FLEET_WORKSPACES_FILE must also apply to
    # the watch loop, not only to the overview/ls display path.
    try:
        with open(workspace_registry_path(), encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = {}
    data.setdefault("workspaces", [])
    data.setdefault("stale_minutes", 20)
    return data


def _adapter():
    tools_dir = os.path.dirname(os.path.abspath(__file__))
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    from fleet_adapters import gitlab
    return gitlab


def _thread_tail(session):
    """绑定会话的最后一段 assistant 汇报（turn/end 之后的最新摘要）。

    Never raises: an unbound alias, a missing log or an unreadable zstd frame
    all degrade to "no summary" so `threads` can keep printing the other rows.
    """
    if not isinstance(session, str) or session.strip() == "":
        return {"text": "", "at": None, "session": None}
    try:
        sid = resolve_target(session, load_targets())
    except (SystemExit, Exception):  # noqa: BLE001 - 别名解析失败就按原样当 session id
        sid = session.strip()
    if not isinstance(sid, str) or sid.strip() == "":
        return {"text": "", "at": None, "session": None}
    try:
        path = find_session_file(sid)
    except Exception:  # noqa: BLE001 - 目录不可读时按「日志不可达」处理
        path = None
    if not path:
        return {"text": "", "at": None, "session": sid}
    try:
        events = tail_events(path)
    except Exception:  # noqa: BLE001 - 日志读不了就当没有摘要
        events = []
    for event in reversed(events) if isinstance(events, list) else []:
        if not isinstance(event, dict) or event.get("type") != "assistant/message":
            continue
        try:
            text = text_of((((event.get("data") or {}).get("message") or {}).get("content")), 400)
            stamp = event.get("at") or event.get("timestamp") or event.get("time") or ""
            return {"text": (text or "").strip(), "at": str(stamp), "session": sid}
        except Exception:  # noqa: BLE001 - 坏事件跳过，继续找上一条
            continue
    return {"text": "", "at": None, "session": sid}


def _one_line(text, limit=120):
    line = re.sub(r"\s+", " ", str(text or "")).strip()
    line = line.lstrip("#>-* ").strip()
    return line[:limit]


def _ws_facts(ws):
    gitlab = _adapter()
    out = []
    for mr in ws.get("mrs") or []:
        if not isinstance(mr, dict) or not mr.get("project") or not mr.get("iid"):
            continue
        spec = "mr=%s!%s" % (mr["project"], mr["iid"])
        try:
            facts = gitlab.facts(spec, repo=ws.get("path"), with_trace=False)
        except Exception as exc:  # noqa: BLE001
            out.append({"object": spec, "error": str(exc)})
            continue
        if not isinstance(facts, dict):
            out.append({"object": spec, "error": "adapter returned %s" % type(facts).__name__})
            continue
        out.append(facts)
    return out


def _deploy_facts(ws):
    """该工作区 deploy_branch 上最近一条 pipeline 里的部署 job（成功 = 待验收）。"""
    from urllib.parse import quote as _quote
    branch = ws.get("deploy_branch")
    if not branch:
        return None
    gitlab = _adapter()
    project = str((ws.get("mrs") or [{}])[0].get("project") or "")
    if not project:
        return None
    try:
        token, base, _src = gitlab.resolve_token()
        enc = _quote(project, safe="")
        pipes, _ = gitlab.api_get(token, base, f"/projects/{enc}/pipelines?ref={_quote(branch, safe='/')}&per_page=5")
        if not isinstance(pipes, list) or not pipes:
            return None
        for pipe in pipes:
            jobs, _ = gitlab.api_get(token, base, f"/projects/{enc}/pipelines/{pipe['id']}/jobs?per_page=100")
            deploys = [j for j in jobs or [] if DEPLOY_JOB_RE.search(str(j.get("name") or ""))]
            ok = [j for j in deploys if j.get("status") == "success"]
            if not ok:
                continue
            return {"object": "deploy:%s#%s" % (project, branch), "project": project, "branch": branch,
                    "pipeline": pipe.get("id"), "status": pipe.get("status"),
                    "jobs": [{"name": j.get("name"), "status": j.get("status")} for j in deploys],
                    "at": pipe.get("updated_at") or pipe.get("created_at"),
                    "url": "%s/%s/-/pipelines/%s" % (base.rstrip("/"), project, pipe.get("id"))}
        return None
    except Exception as exc:  # noqa: BLE001
        return {"object": "deploy:%s#%s" % (project, branch), "error": str(exc)}


def _inbox_state():
    try:
        with open(INBOX_STATE_FILE, encoding="utf-8-sig") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {"seen": []}
    except (OSError, ValueError):
        return {"seen": []}


def _save_inbox_state(state):
    try:
        os.makedirs(os.path.dirname(INBOX_STATE_FILE), exist_ok=True)
        tmp = INBOX_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump({"seen": state.get("seen", [])[-200:]}, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, INBOX_STATE_FILE)
    except OSError:
        pass


def _workspace_cards(ws, tasks, aliases):
    """Cards that belong to one workspace (path/name, worker session, owner alias)."""
    path_key = _workspace_key(ws.get("path") or "")
    name = str(ws.get("name") or "").strip()
    alias = str(ws.get("worker") or "").strip().lower()
    session_id = aliases.get(alias)
    out = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        workspace = card_workspace(task)
        hit = bool(workspace and ((path_key and _workspace_key(workspace) == path_key)
                                  or (name and workspace == name)))
        if (not hit and session_id
                and isinstance(task.get("workerSessionId"), str)
                and session_key(task["workerSessionId"]) == session_key(session_id)):
            hit = True
        if not hit and alias and str(task.get("owner") or "").strip().lower() == alias:
            hit = True
        if hit:
            out.append(task)
    return out


def _cards_all_terminal(cards):
    """True when every associated card is passed or archived (silence is moot)."""
    if not cards:
        return False
    for task in cards:
        if isinstance(task.get("archivedAt"), str) and task["archivedAt"] != "":
            continue
        if str(task.get("status") or "") != "passed":
            return False
    return True


def _collect_inbox(cfg):
    """只汇总「需要用户/总监工动手」的事项（不做状态机、不改卡）。"""
    items = []
    stale = float(cfg.get("stale_minutes") or 20)
    status_map = _worker_status_map()
    aliases = _alias_table()
    try:
        state = _decode_state(_read_state_bytes())
    except (FleetdError, OSError):
        state = {}
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    for ws in cfg.get("workspaces") or []:
        if not isinstance(ws, dict):
            continue
        name = str(ws.get("name") or ws.get("path") or "workspace")
        facts_list = _ws_facts(ws)
        for facts in facts_list:
            if facts.get("error"):
                continue
            verdict = facts.get("verdict") or {}
            value = str(verdict.get("value") or "")
            sha = str(facts.get("remote_head") or "")[:8]
            reviewed = str(verdict.get("head_sha") or "")
            review_stale = bool(reviewed) and bool(sha) and not str(facts.get("remote_head") or "").startswith(reviewed[:8])
            if value in ("打回", "需验证") and not review_stale:
                items.append({
                    "kind": "review", "workspace": name,
                    "text": "AICR %s（阻塞%s 建议%s，note %s）" % (value, verdict.get("blocking"),
                                                              verdict.get("suggestions"), verdict.get("note_id")),
                    "action": "按评审修完再重评 / 回复评审",
                    "link": facts.get("web_url") or "", "head": sha, "at": verdict.get("at") or "",
                    "key": "review:%s:%s" % (facts.get("object"), verdict.get("note_id")),
                })
            pipe = facts.get("pipeline") or {}
            failed = pipe.get("failed") or []
            if pipe.get("status") in ("failed", "canceled") and failed:
                names = "、".join(str(j.get("name")) for j in failed)
                items.append({
                    "kind": "pipeline", "workspace": name,
                    "text": "流水线 %s（失败 job：%s）" % (pipe.get("status"), names),
                    "action": "看失败 job 的 trace 并返工",
                    "link": facts.get("web_url") or "", "head": sha, "at": facts.get("at") or "",
                    "key": "pipeline:%s:%s:%s" % (facts.get("object"), pipe.get("id"), pipe.get("status")),
                })
            # 本地 review 覆盖：仅当工作区显式开启 review_gate 时才检查（默认关闭；
            # 用户取消本地 review 要求后，这条检查只会产生噪音）。
            review_head = str(facts.get("remote_head") or facts.get("local_head") or "").strip()
            repo_path = ws.get("path")
            if review_head and repo_path and ws.get("review_gate", True) is not False:
                covered, _artifact = local_review_coverage(repo_path, review_head)
                if not covered:
                    items.append({
                        "kind": "review-missing", "workspace": name,
                        "text": "该提交未经本地 review（head %s，无 approve 产物）" % review_head[:8],
                        "action": "先跑 fleetd review --repo %s（首轮 --base auto，之后 --since <上一轮 head>）"
                                  % repo_path,
                        "link": facts.get("web_url") or "", "head": review_head[:8],
                        "at": facts.get("at") or "",
                        "key": "review-missing:%s:%s" % (facts.get("object"), review_head[:8]),
                    })
        deploy = _deploy_facts(ws)
        if deploy and not deploy.get("error"):
            done = [j for j in deploy.get("jobs") or [] if j.get("status") == "success"]
            if done:
                items.append({
                    "kind": "deploy", "workspace": name,
                    "text": "部署完成（%s：%s）" % (deploy.get("branch"),
                                                "、".join("%s=%s" % (j["name"], j["status"]) for j in done)),
                    "action": "人工验收部署结果", "link": deploy.get("url") or "",
                    "head": "", "at": deploy.get("at") or "",
                    "key": "deploy:%s:%s" % (deploy.get("object"), deploy.get("pipeline")),
                })
        worker = str(ws.get("worker") or "").strip()
        if worker:
            # Guard: a workspace worker that is no longer in tools/targets.json
            # (or whose cards are all passed/archived) must not be reported as
            # silent. `threads` surfaces the unbound binding instead.
            bound, _issue = _worker_binding(worker, aliases)
            if not bound:
                continue
            if _cards_all_terminal(_workspace_cards(ws, tasks, aliases)):
                continue
            snap = status_map.get(worker)
            if snap:
                age = _minutes_since(snap[0])
                if age is not None and age >= stale:
                    items.append({
                        "kind": "silent", "workspace": name,
                        "text": "worker %s 已 %d 分钟无事件（last=%s %s）" % (worker, int(age), snap[1], snap[0]),
                        "action": "问一下进度，或接管", "link": "", "head": "", "at": snap[0],
                        "key": "silent:%s:%s" % (worker, snap[0]), "worker": worker,
                    })
    items.sort(key=lambda item: str(item.get("at") or ""), reverse=True)
    deduped, seen = [], set()
    for item in items:
        if item["key"] in seen:
            continue
        seen.add(item["key"])
        deduped.append(item)
    return deduped[:20]


def _alias_table():
    """targets.json 别名表（小写 -> session id）；读不到就空表，绝不抛。"""
    try:
        data = load_targets()
    except Exception:  # noqa: BLE001 - 别名表坏了也不能让 threads/inbox 退出
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(key).lower(): value for key, value in data.items() if isinstance(key, str)}


def _worker_binding(worker, aliases):
    """(bound, issue)：工作区 worker 能否在 fleetd 别名表里解析。"""
    key = str(worker or "").strip()
    if key == "":
        return False, "未配置"
    if key.lower() not in aliases:
        return False, "不在 tools/targets.json"
    return True, None


def command_threads(args):
    """fleetd threads：一个工作区一条线程（最后一段汇报 + 外部事实提示）。

    Contract: never exit non-zero for a missing summary, an unreachable log or a
    workspace whose worker alias is gone. Those degrade to a printed line, so a
    single broken workspace cannot take the whole board down.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    cfg = _workspaces_config()
    aliases = _alias_table()
    beats = read_beats()
    rows = []
    for ws in cfg.get("workspaces") or []:
        if not isinstance(ws, dict):
            continue
        name = str(ws.get("name") or ws.get("path") or "workspace")
        worker = str(ws.get("worker") or "").strip()
        bound, issue = _worker_binding(worker, aliases)
        try:
            facts_list = _ws_facts(ws)
        except Exception as exc:  # noqa: BLE001 - adapter/import 失败也要降级
            facts_list = [{"error": "外部事实采集不可用：%s" % exc}]
        try:
            tail = _thread_tail(ws.get("session"))
        except Exception as exc:  # noqa: BLE001 - 兜底：tail 自身再坏也不崩
            tail = {"text": "", "at": None, "session": None}
        ext = []
        for facts in facts_list:
            if not isinstance(facts, dict):
                ext.append("采集失败：adapter 返回 %s" % type(facts).__name__)
                continue
            if facts.get("error"):
                ext.append("采集失败：%s" % _one_line(facts.get("error"), 60))
                continue
            try:
                verdict = facts.get("verdict") or {}
                pipe = facts.get("pipeline") or {}
                ext.append("AICR %s/%s · 流水线 %s · head %s（%s）" % (
                    verdict.get("value"), verdict.get("blocking"), pipe.get("status"),
                    str(facts.get("remote_head") or "")[:8], facts.get("head_rel")))
            except Exception:  # noqa: BLE001 - facts 结构异常只影响这一行
                ext.append("采集失败：facts 结构异常")
        worker_session = aliases.get(worker.lower()) if worker else None
        beat = beat_for_session(worker_session or tail.get("session"), beats)
        rows.append({"workspace": name, "path": ws.get("path"),
                     "session": tail.get("session"), "summary": _one_line(tail.get("text")),
                     "at": tail.get("at"), "facts": ext,
                     "worker": worker or None, "workerBound": bound, "workerIssue": issue,
                     "beat": _activity_phrase(beat) if beat else None,
                     "beatState": (beat or {}).get("state") if beat else None})
    if getattr(args, "json", False):
        payload = {"generated_at": iso_now(), "threads": rows}
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 0
    for row in rows:
        try:
            print("· %s%s" % (row["workspace"],
                              ("（" + str(row["session"])[-8:] + "）") if row.get("session") else ""))
            if not row.get("workerBound"):
                print("  · worker 未绑定（%s：%s）" % (row.get("worker") or "未配置",
                                                    row.get("workerIssue") or "unknown"))
            print("  %s" % (row["summary"] or "（该会话还没有可读的汇报摘要）"))
            if row.get("beat"):
                print("  · 心跳：%s%s" % (row["beat"],
                                          (" · " + row["beatState"]) if row.get("beatState") else ""))
            for line in row["facts"]:
                print("  · %s" % line)
        except Exception as exc:  # noqa: BLE001 - 渲染失败也继续下一行
            print("· %s（渲染失败：%s）" % (row.get("workspace"), exc))
    return 0


def command_inbox(args):
    """fleetd inbox：只列需要人动手的事项（新项标 [NEW]，去重、最多 20 条）+ 心跳。"""
    cfg = _workspaces_config()
    items = _collect_inbox(cfg)
    aliases = _alias_table()
    beats = read_beats()
    for item in items:
        worker = str(item.get("worker") or "").strip()
        session_id = aliases.get(worker.lower()) if worker else None
        record = beat_for_session(session_id, beats) if session_id else None
        if record:
            item["beat"] = _activity_phrase(record)
            item["beatState"] = record.get("state")
            if record.get("note"):
                item["beatNote"] = record.get("note")
    saved = _inbox_state()
    seen = set(saved.get("seen", []))
    new_items = []
    for item in items:
        item["new"] = item["key"] not in seen
        if item["new"]:
            new_items.append(item)
    if getattr(args, "notify", None) and new_items:
        target = args.notify
        text = "\n".join("· %s · %s · 需要：%s%s" % (i["workspace"], i["text"], i["action"],
                                                     (" · " + i["link"]) if i.get("link") else "")
                         for i in new_items[:8])[:1500]
        subprocess.run([sys.executable, os.path.abspath(__file__), "send", target, text],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if not getattr(args, "dry_run", False):
        saved["seen"] = list(dict.fromkeys(list(seen) + [i["key"] for i in items]))[-200:]
        _save_inbox_state(saved)
    beat_rows = [record for record in beats.values() if isinstance(record, dict)]
    beat_rows.sort(key=lambda record: str(record.get("idleSeconds") or 0), reverse=True)
    if getattr(args, "json", False):
        print(json.dumps({"generated_at": iso_now(), "items": items,
                          "new": [i["key"] for i in new_items],
                          "beats": beat_rows}, ensure_ascii=False, indent=2, default=str))
        return 0
    if not items:
        print("收件箱：没有需要你动手的事")
    else:
        for item in items:
            flag = "[NEW] " if item["new"] else "      "
            print("%s%s · %s · 需要：%s%s" % (flag, item["workspace"], item["text"], item["action"],
                                             (" · " + item["link"]) if item.get("link") else ""))
            if item.get("beat"):
                print("        · 心跳：%s%s" % (
                    item["beat"], (" · 进度：" + str(item.get("beatNote"))[:80]) if item.get("beatNote") else ""))
        print("\n共 %d 条（新 %d 条），按时间倒序" % (len(items), len(new_items)))
    if beat_rows:
        print("\n心跳（%d 个 worker）：" % len(beat_rows))
        for record in beat_rows:
            print("  · %s · %s · %s%s" % (
                _beat_label(record), _activity_phrase(record), record.get("state") or "?",
                (" · 进度：" + str(record.get("note"))[:80]) if record.get("note") else ""))
    return 0


# ---------------------------------------------------------------------------
# 心跳（passive + active）与 interject（运行中插话）
# ---------------------------------------------------------------------------
#
# 两层心跳：
#   passive  `fleetd beat --once`  —— 不依赖 worker 配合，直接读会话日志最后事件；
#   active   `fleetd beat --task T07 --note "..."` —— worker 自己报一句进度。
# 快照落在 <workspace>/state/fleet_watch/beats.jsonl（一个 worker 一行，覆盖式），
# 事件推 lead，并追加到 beat-events.jsonl 供复盘。
#
# interject 走 DSH 的原生 `session/prompt` (mode="steer")：agent.steer ->
# inbox.splice("next-step")，在**同一个 turn 的下一个 step 边界**生效，不会新开
# turn。依据见 dsh-agent-loop/lib/index.js:582 (`steer`) 与
# dsh-api-session-controller/lib/types/commands.js:351 (`agent.steer(message)`).
# 侧车通过本机 DSH 的 `/api/session/prompt` HTTP RPC 调用；鉴权使用
# `$DSH_HOME/.credentials.yaml` 里的 browser-session 签名密钥，按 DSH
# client-connection 的 cookie 格式现签一个一小时有效的本地浏览器 cookie
# (dsh-client-connection/lib/index.js:335-356)。不写 DSH 配置、不重启 DSH。
# 不能用 steer 时：先 `session/cancel` 再 `session/prompt` mode="queue"（降级为
# 新 turn）；连 RPC 都不可用时退回 relay 队列（下一 turn 生效），都明确标记
# degraded 并以退出码 3 告知调用方。
BEAT_STALE_SECONDS_DEFAULT = 300.0   # 5 分钟
BEAT_DEAD_SECONDS_DEFAULT = 900.0    # 15 分钟
BEAT_SCHEMA = 1
INTERJECT_SCHEMA = 1
INTERJECT_TEXT_LIMIT = 8000
DSH_API_TIMEOUT_DEFAULT = 15.0
DSH_PROMPT_REQUEST_PREFIX = "fleetd-interject-"


def beats_path():
    return os.path.join(watch_dir(), "beats.jsonl")


def beat_events_path():
    return os.path.join(watch_dir(), "beat-events.jsonl")


def beat_alert_state_path():
    return os.path.join(watch_dir(), "beat-alerts.json")


def interject_log_path():
    return os.path.join(watch_dir(), "interject.jsonl")


def _atomic_write_lines(path, lines):
    """tmp + rename so a reader never sees a half-written beats snapshot."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp-%d" % os.getpid()
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            for line in lines:
                handle.write(str(line).rstrip("\n") + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


def _append_jsonl(path, record):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        handle.flush()


def read_beats(path=None):
    """Latest snapshot per worker: {sessionId|taskId: record} (last line wins)."""
    path = path or beats_path()
    latest = {}
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            for line in handle:
                line = line.strip()
                if line == "":
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(record, dict):
                    continue
                key = record.get("sessionId") or record.get("taskId") or ""
                if key:
                    latest[str(key)] = record
    except OSError:
        pass
    return latest


def beat_for_session(session_id, beats=None):
    """Latest beat snapshot for a session id, tolerant of `session-` spelling."""
    if not isinstance(session_id, str) or session_id.strip() == "":
        return None
    beats = read_beats() if beats is None else beats
    key = session_key(session_id.strip())
    for candidate, record in beats.items():
        if session_key(str(candidate)) == key:
            return record
    return None


def _beat_seconds(value, default):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if number >= 0 else default


def beat_thresholds(args=None):
    stale = _beat_seconds(os.environ.get("FLEET_BEAT_STALE_SECONDS"), BEAT_STALE_SECONDS_DEFAULT)
    dead = _beat_seconds(os.environ.get("FLEET_BEAT_DEAD_SECONDS"), BEAT_DEAD_SECONDS_DEFAULT)
    if args is not None:
        if getattr(args, "stale_seconds", None) is not None:
            stale = _beat_seconds(args.stale_seconds, stale)
        if getattr(args, "dead_seconds", None) is not None:
            dead = _beat_seconds(args.dead_seconds, dead)
    if dead < stale:
        dead = stale
    return stale, dead


def beat_level(idle_seconds, stale, dead):
    if idle_seconds is None:
        return "unknown"
    if idle_seconds > dead:
        return "dead"
    if idle_seconds > stale:
        return "stale"
    return "active"


def _event_text(event, limit=400):
    try:
        data = event.get("data") or {}
        message = data.get("message") or {}
        if message:
            return text_of(message.get("content"), limit)
        for message in data.get("inserted") or []:
            body = text_of((message or {}).get("content"), limit)
            if body:
                return body
    except (TypeError, AttributeError):
        pass
    return ""


def session_activity(session_id, now_ms=None, tail_bytes=524288, max_events=400):
    """One worker's last-activity snapshot, purely from its session log.

    `lastEventKind` is the last event type; `openTools` names the tool calls that
    have no matching `tool/result` yet, which is what "正在 tool/call" means.
    """
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    snapshot = {
        "sessionId": session_id, "logPath": None, "lastEventAt": None,
        "lastEventMs": None, "lastEventKind": None, "lastRawEventKind": None,
        "lastTool": None,
        "openTools": [], "lastAssistantAt": None, "idleSeconds": None,
        "turnRunning": False, "turn": None, "step": None, "turnStartedAt": None,
        "events": 0, "error": None,
    }
    try:
        path = find_session_file(session_id) if session_id else None
    except Exception as exc:  # noqa: BLE001 - a bad sessions tree must not kill the beat
        path = None
        snapshot["error"] = str(exc)
    if not path:
        snapshot["error"] = snapshot["error"] or "会话日志不存在"
        return snapshot
    snapshot["logPath"] = path
    try:
        events = tail_session_events(path, tail_bytes=tail_bytes, max_events=max_events) or []
    except Exception as exc:  # noqa: BLE001 - unreadable/partial frames degrade, never raise
        events = []
        snapshot["error"] = str(exc)
    snapshot["events"] = len(events)
    last_ms = None
    last_kind = None
    last_raw_kind = None
    last_tool = None
    last_assistant_ms = None
    open_tools = {}
    turn_running = False
    turn_number = None
    turn_step = None
    turn_started_ms = None
    for event in events:
        if not isinstance(event, dict):
            continue
        stamp = event.get("time")
        if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
            last_ms = int(stamp)
            last_raw_kind = str(event.get("type") or "-")
        kind = event.get("type")
        data = event.get("data") or {}
        if kind == "turn/start":
            turn_running = True
            if isinstance(data.get("turn"), (int, float)) and not isinstance(data.get("turn"), bool):
                turn_number = int(data["turn"])
            if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
                turn_started_ms = int(stamp)
        elif kind == "turn/end":
            turn_running = False
            if isinstance(data.get("turn"), (int, float)) and not isinstance(data.get("turn"), bool):
                turn_number = int(data["turn"])
        elif kind == "step/start":
            if isinstance(data.get("step"), (int, float)) and not isinstance(data.get("step"), bool):
                turn_step = int(data["step"])
        if kind == "assistant/message":
            last_kind = "assistant/message"
            stamp = event.get("time")
            if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
                last_assistant_ms = int(stamp)
        elif kind == "tool/call":
            last_kind = "tool/call"
            call_id = str(data.get("callId") or "")
            name = str(data.get("name") or "-")
            if call_id:
                open_tools[call_id] = name
            last_tool = name
        elif kind == "tool/result":
            last_kind = "tool/result"
            message = data.get("message") or {}
            call_id = str(data.get("toolCallId") or message.get("toolCallId") or "")
            if call_id:
                open_tools.pop(call_id, None)
    if last_ms is None:
        try:
            last_ms = int(os.path.getmtime(path) * 1000)
            last_raw_kind = last_raw_kind or "mtime"
        except OSError:
            return snapshot
    snapshot["lastEventMs"] = last_ms
    snapshot["lastEventAt"] = iso_from_ms(last_ms)
    snapshot["lastEventKind"] = last_kind or last_raw_kind
    snapshot["lastRawEventKind"] = last_raw_kind
    snapshot["lastTool"] = last_tool
    snapshot["openTools"] = [name for name in open_tools.values() if name]
    snapshot["lastAssistantAt"] = iso_from_ms(last_assistant_ms) if last_assistant_ms else None
    snapshot["idleSeconds"] = max(0, int((now_ms - last_ms) / 1000))
    snapshot["turnRunning"] = turn_running
    snapshot["turn"] = turn_number
    snapshot["step"] = turn_step
    snapshot["turnStartedAt"] = iso_from_ms(turn_started_ms) if turn_started_ms else None
    return snapshot


def _activity_phrase(record):
    """「最后活动 12s 前 · 正在 tool/call (pwsh)」for inbox/threads/beat output."""
    if not isinstance(record, dict):
        return ""
    idle = record.get("idleSeconds")
    if idle is None:
        return "最后活动未知"
    try:
        idle = int(idle)
    except (TypeError, ValueError):
        return "最后活动未知"
    if idle < 60:
        ago = "%ds 前" % idle
    elif idle < 3600:
        ago = "%dm%02ds 前" % (idle // 60, idle % 60)
    else:
        ago = "%dh%02dm 前" % (idle // 3600, (idle % 3600) // 60)
    tools = record.get("openTools") or []
    if tools:
        doing = "正在 tool/call (%s)" % tools[0]
    elif record.get("lastEventKind"):
        doing = "最后事件 %s" % record["lastEventKind"]
    else:
        doing = "无事件"
    return "最后活动 %s · %s" % (ago, doing)


def _active_beat_cards(state):
    cards = []
    for task in (state.get("tasks") if isinstance(state.get("tasks"), list) else []):
        if not isinstance(task, dict):
            continue
        if isinstance(task.get("archivedAt"), str) and task["archivedAt"] != "":
            continue
        if str(task.get("status") or "") in ("passed", "failed", "paused"):
            continue
        cards.append(task)
    return cards


def collect_beat_targets(state, aliases):
    """sessionId -> {taskIds, aliases, titles, card, alertable} for every bound worker."""
    by_session = {}
    alias_by_id = {session_key(value): key for key, value in (aliases or {}).items()
                   if isinstance(value, str) and value}
    for task in _active_beat_cards(state):
        worker = task.get("workerSessionId")
        if not isinstance(worker, str) or worker.strip() == "":
            continue
        key = session_key(worker.strip())
        entry = by_session.setdefault(key, {
            "sessionId": worker.strip(), "taskIds": [], "aliases": [],
            "titles": [], "card": None, "alertable": False,
        })
        entry["taskIds"].append(str(task.get("id") or ""))
        entry["titles"].append(str(task.get("title") or ""))
        # Keep the most recently active card: the passive scan clamps the session
        # idle against it so a card bound to a reused session is not "dead".
        stamp = _heartbeat_card_activity(task)
        current = _heartbeat_card_activity(entry.get("card"))
        if entry.get("card") is None or (stamp is not None
                                         and (current is None or stamp > current)):
            entry["card"] = task
        alias = alias_by_id.get(key)
        if alias and alias not in entry["aliases"]:
            entry["aliases"].append(alias)
        if str(task.get("status") or "") in ("queued", "dispatched", "running", "rework"):
            entry["alertable"] = True
    return by_session


def _beat_record(entry, activity, stale, dead, source="passive", note=None,
                 last_beat_at=None):
    level = beat_level(activity.get("idleSeconds"), stale, dead)
    record = {
        "schema": BEAT_SCHEMA,
        "at": iso_now(),
        "source": source,
        "sessionId": entry.get("sessionId"),
        "taskIds": entry.get("taskIds") or [],
        "aliases": entry.get("aliases") or [],
        "title": (entry.get("titles") or [""])[0],
        "lastEventAt": activity.get("lastEventAt"),
        "lastEventMs": activity.get("lastEventMs"),
        "lastEventKind": activity.get("lastEventKind"),
        "lastRawEventKind": activity.get("lastRawEventKind"),
        "lastTool": activity.get("lastTool"),
        "openTools": activity.get("openTools") or [],
        "lastAssistantAt": activity.get("lastAssistantAt"),
        "idleSeconds": activity.get("idleSeconds"),
        "state": level,
        "alertable": bool(entry.get("alertable")),
        "logPath": activity.get("logPath"),
        "note": note,
        "lastBeatAt": last_beat_at,
    }
    if activity.get("error"):
        record["error"] = activity["error"]
    return record


def _beat_label(record):
    alias = (record.get("aliases") or [""])[0]
    tasks = ",".join(record.get("taskIds") or [])
    return "%s%s" % (alias or "worker", ("/" + tasks) if tasks else "")


def _load_beat_alerts():
    try:
        with open(beat_alert_state_path(), "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        if isinstance(data, dict) and isinstance(data.get("workers"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"version": 1, "workers": {}}


def _save_beat_alerts(state):
    path = beat_alert_state_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp-%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except OSError:
        pass


def _commander_session(state):
    value = state.get("commanderSessionId") if isinstance(state, dict) else None
    if isinstance(value, str) and value.strip() != "":
        return value.strip()
    try:
        return resolve_target("lead", load_targets())
    except SystemExit:
        return None


def _beat_alert_text(record, level):
    label = _beat_label(record)
    idle = int(record.get("idleSeconds") or 0)
    if idle < 120:
        age = "%d 秒" % idle
    elif idle < 3600:
        age = "%d 分 %d 秒" % (idle // 60, idle % 60)
    else:
        age = "%d 小时 %d 分" % (idle // 3600, (idle % 3600) // 60)
    doing = _activity_phrase(record)
    if level == "dead":
        return ("💀 beat-dead: %s 已 %s 无事件（%s）。建议换人：`fleetd spawn` 新 worker，"
                "或先 `fleetd interject` 问一句再决定。" % (label, age, doing))
    return ("⚠️ beat-stale: %s 已 %s 无事件（%s）。让它 `fleetd beat --note` 报一句；"
            "若在跑长命令可忽略，跑飞了就准备换人。" % (label, age, doing))


def _queue_lead_notice(session_id, text, key):
    message_id = "fleet-beat-%s-%d" % (re.sub(r"[^A-Za-z0-9_.-]", "-", str(key))[:60],
                                       int(time.time() * 1000))
    try:
        enqueue_relay_notice(session_id, text, message_id,
                             {"source": "fleetd-beat", "kind": "beat"})
        return {"queued": True, "messageId": message_id, "sessionId": session_id}
    except OSError as exc:
        return {"queued": False, "error": str(exc), "messageId": message_id}


def command_beat(args):
    """`beat --once` (passive) / `beat --task --note` (active) / `--config MODE`."""
    if getattr(args, "config", None):
        try:
            path = set_beat_notify_config(args.config)
        except (FleetdError, OSError) as exc:
            print("beat: %s" % exc, file=sys.stderr)
            return 1
        # When the caller also asked for a scan/update, stdout must stay a single
        # machine-readable document: the confirmation goes to stderr instead.
        combined = bool(getattr(args, "once", False) or getattr(args, "task", None))
        stream = sys.stderr if combined else sys.stdout
        if getattr(args, "json", False):
            print(json.dumps({"ok": True, "beatNotify": args.config, "config": path},
                             ensure_ascii=False), file=stream)
        else:
            print("心跳通知已设为 %s（%s）" % (args.config, path), file=stream)
            print("  只报 dead（默认）：fleetd beat --config dead-only", file=stream)
            print("  恢复全部变化/定期摘要：fleetd beat --config all", file=stream)
            print("  全部关闭：fleetd beat --config off", file=stream)
        if not combined:
            return 0
    if getattr(args, "task", None):
        return _active_beat(args)
    return _passive_beat(args)


def _passive_beat(args):
    stale, dead = beat_thresholds(args)
    mode = beat_notify_mode(_workspaces_config(), args)
    notify_levels = BEAT_NOTIFY_LEVELS.get(mode, ())
    now_ms = int(time.time() * 1000)
    now_iso = iso_from_ms(now_ms)
    now_dt = datetime.datetime.fromtimestamp(now_ms / 1000.0).astimezone()
    try:
        state = _decode_state(_read_state_bytes())
    except (FleetdError, OSError) as exc:
        print("beat: state.json 不可读：%s" % exc, file=sys.stderr)
        return 1
    aliases = _alias_table()
    targets = collect_beat_targets(state, aliases)
    previous = read_beats()
    records = []
    for entry in targets.values():
        activity = session_activity(entry["sessionId"], now_ms=now_ms)
        prior = beat_for_session(entry["sessionId"], previous) or {}
        record = _beat_record(entry, activity, stale, dead, source="passive",
                              note=prior.get("note"), last_beat_at=prior.get("lastBeatAt"))
        # Same clamp as the resident watch: a card created after the session went
        # quiet must not be reported as dead with the session's raw age.
        record["idleSeconds"] = _heartbeat_idle_seconds(activity, entry.get("card"), now_dt)
        record["state"] = beat_level(record["idleSeconds"], stale, dead)
        records.append(record)
    # Keep task-only active notes that have no bound session (still visible in inbox).
    target_keys = {session_key(str(key)) for key in targets}
    for key, prior in previous.items():
        if session_key(str(key)) in target_keys or prior.get("source") != "worker":
            continue
        if prior.get("taskId") and not prior.get("sessionId"):
            records.append(prior)
    records.sort(key=lambda item: (str(item.get("sessionId") or ""), str(item.get("taskId") or "")))
    dry_run = bool(getattr(args, "dry_run", False))
    if not dry_run:
        _atomic_write_lines(beats_path(), [json.dumps(r, ensure_ascii=False) for r in records])
    # Alert transitions (per worker), deduped by the last observed event time.
    alert_state = _load_beat_alerts()
    workers = alert_state.setdefault("workers", {})
    events = []
    commander = _commander_session(state)
    notify = not bool(getattr(args, "no_notify", False)) and not dry_run
    for record in records:
        sid = record.get("sessionId")
        if not sid:
            continue
        level = record.get("state")
        prior = workers.get(sid) if isinstance(workers.get(sid), dict) else {}
        previous_level = str(prior.get("level") or "")
        alertable = bool(record.get("alertable"))
        if not alertable or level not in ("stale", "dead"):
            if previous_level in ("stale", "dead"):
                workers[sid] = {"level": "active", "lastEventMs": record.get("lastEventMs"),
                                "at": now_iso}
            elif level == "active":
                workers[sid] = {"level": "active", "lastEventMs": record.get("lastEventMs"),
                                "at": now_iso}
            continue
        if previous_level == level and prior.get("lastEventMs") == record.get("lastEventMs"):
            if prior.get("suppressed") == mode:
                continue  # already recorded under this policy: no duplicate log line
            if not (notify and prior.get("silent")):
                continue  # same idle epoch, already reported (or a quiet scan)
        suppressed = None if level in notify_levels else "mode=%s" % mode
        text = _beat_alert_text(record, level)
        delivery = None
        queued = False
        if suppressed is None and notify and commander:
            delivery = _queue_lead_notice(commander, text, "%s-%s" % (sid, level))
            queued = bool(delivery and delivery.get("queued"))
        event = {
            "schema": BEAT_SCHEMA, "at": now_iso,
            "kind": "beat-%s" % level, "level": level,
            "sessionId": sid, "taskIds": record.get("taskIds") or [],
            "aliases": record.get("aliases") or [],
            "idleSeconds": record.get("idleSeconds"),
            "lastEventAt": record.get("lastEventAt"),
            "lastEventKind": record.get("lastEventKind"),
            "text": text, "notify": delivery, "mode": mode,
        }
        if suppressed:
            # T339: beat-stale is log-only by default; keep the diagnostic trail.
            event["suppressed"] = suppressed
        events.append(event)
        if queued:
            workers[sid] = {"level": level, "lastEventMs": record.get("lastEventMs"),
                            "at": now_iso, "notifiedAt": now_iso}
        elif suppressed:
            workers[sid] = {"level": level, "lastEventMs": record.get("lastEventMs"),
                            "at": now_iso, "silent": True, "suppressed": mode}
        elif notify and commander:
            # A failed relay write must not consume the alert: clear the epoch
            # marker so the next --once retries the same stale/dead episode.
            workers[sid] = {"level": level, "lastEventMs": None,
                            "at": now_iso, "failedAt": now_iso}
        else:
            # --no-notify (or no commander) is an intentional quiet scan. Do not
            # let it block a later real notify for the same idle epoch.
            workers[sid] = {"level": level, "lastEventMs": record.get("lastEventMs"),
                            "at": now_iso, "silent": True}
        if not dry_run:
            _append_jsonl(beat_events_path(), event)
    if not dry_run:
        _save_beat_alerts(alert_state)
    payload = {
        "generatedAt": now_iso, "staleSeconds": stale, "deadSeconds": dead,
        "beats": records, "alerts": events,
        "commander": commander, "dryRun": dry_run, "notifyMode": mode,
        "notifyLevels": list(notify_levels),
    }
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 0
    if not records:
        print("心跳：没有已绑定 worker 的活跃卡")
        return 0
    print("%-10s %-14s %-8s %-28s %s" % ("worker", "task", "idle", "最后活动", "状态"))
    for record in records:
        label = _beat_label(record)
        idle = record.get("idleSeconds")
        idle_text = "-" if idle is None else ("%ds" % int(idle) if int(idle) < 60
                                              else "%dm%02ds" % (int(idle) // 60, int(idle) % 60))
        print("%-10s %-14s %-8s %-28s %s%s" % (
            label, ",".join(record.get("taskIds") or [])[:14], idle_text,
            _activity_phrase(record),
            record.get("state"),
            (" · note: " + str(record.get("note"))[:40]) if record.get("note") else ""))
    print("\n通知策略：%s（只推 %s；--config off|dead-only|all 或 FLEET_BEAT_NOTIFY 可改）"
          % (mode, ",".join(notify_levels) or "无"))
    for event in events:
        print("\n[%s] %s" % (event["kind"], event["text"]))
        delivery = event.get("notify") or {}
        if delivery.get("queued"):
            print("  -> lead relay queue (%s)" % delivery.get("messageId"))
        elif event.get("suppressed"):
            print("  -> 只写日志（%s），不通知" % event["suppressed"])
        elif delivery:
            print("  -> lead 未入队：%s" % delivery.get("error"))
    return 0


def _write_state_card(task_id, mutate):
    """Read-modify-write one card under state.lock with optimistic retry."""
    last_error = None
    for _attempt in range(5):
        try:
            with file_lock(state_lock_path(), timeout=report_lock_timeout()):
                raw = _read_state_bytes()
                state = _decode_state(raw)
                target = None
                for task in state.get("tasks") or []:
                    if isinstance(task, dict) and str(task.get("id") or "").upper() == task_id.upper():
                        target = task
                        break
                if target is None:
                    raise FleetdError("没有这张卡：%s" % task_id)
                result = mutate(target, state)
                state["updatedAt"] = iso_now()
                if _write_state_atomic(state, guard_raw=raw):
                    return state, result
        except FleetdError:
            raise
        except Exception as exc:  # noqa: BLE001 - retry a transient lock/read failure
            last_error = exc
        time.sleep(0.05)
    raise FleetdError("写 state.json 失败（5 次重试后）：%s" % last_error)


def _active_beat(args):
    try:
        task_id = normalize_task_id(args.task)
        note = normalize_report_note(args.note)
    except ReportError as exc:
        print("beat: %s" % exc, file=sys.stderr)
        return 1
    if note is None or str(note).strip() == "":
        print("beat: --note 不能为空", file=sys.stderr)
        return 1
    now_iso = iso_now()
    now_ms = int(time.time() * 1000)

    def mutate(task, state):
        task["lastBeatAt"] = now_iso
        task["lastBeatNote"] = note
        return dict(task)

    try:
        state, card = _write_state_card(task_id, mutate)
    except FleetdError as exc:
        print("beat: %s" % exc, file=sys.stderr)
        return 1
    sid = card.get("workerSessionId") or ""
    aliases = _alias_table()
    alias = next((key for key, value in aliases.items()
                  if sid and session_key(value) == session_key(sid)), "")
    entry = {"sessionId": sid, "taskIds": [task_id], "aliases": [alias] if alias else [],
             "titles": [card.get("title") or ""], "alertable": True}
    activity = session_activity(sid, now_ms=now_ms) if sid else {
        "lastEventAt": None, "lastEventMs": None, "lastEventKind": None,
        "lastTool": None, "openTools": [], "lastAssistantAt": None,
        "idleSeconds": None, "logPath": None,
    }
    stale, dead = beat_thresholds(args)
    record = _beat_record(entry, activity, stale, dead, source="worker", note=note,
                          last_beat_at=now_iso)
    record["taskId"] = task_id
    latest = read_beats()
    if sid:
        latest[sid] = record
    else:
        latest[task_id] = record
    lines = [json.dumps(value, ensure_ascii=False) for value in latest.values()]
    _atomic_write_lines(beats_path(), lines)
    # A fresh worker beat clears any stale/dead alert episode for that session.
    alerts = _load_beat_alerts()
    if sid and isinstance(alerts.get("workers"), dict) and sid in alerts["workers"]:
        alerts["workers"][sid] = {"level": "active", "lastEventMs": activity.get("lastEventMs"),
                                  "at": now_iso}
        _save_beat_alerts(alerts)
    payload = {"ok": True, "taskId": task_id, "note": note, "beat": record}
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    else:
        print("%s <- %s：%s · note: %s" % (
            task_id, _beat_label(record), _activity_phrase(record), note))
    return 0


# -- DSH HTTP RPC: the native `session/prompt` (mode=steer) channel ------------

class DshApiError(Exception):
    """DSH /api RPC unavailable or refused; callers decide the fallback."""


def dsh_base_url(explicit=None):
    for value in (explicit, os.environ.get("FLEET_DSH_URL"), os.environ.get("DSH_WEB_URL")):
        if isinstance(value, str) and value.strip() != "":
            url = value.strip().rstrip("/")
            if "://" not in url:
                url = "http://" + url
            return url
    return "http://127.0.0.1:55350"


def dsh_credentials_path():
    override = os.environ.get("FLEET_CREDENTIALS")
    if isinstance(override, str) and override.strip() != "":
        return override.strip()
    return os.path.join(DSH_HOME, ".credentials.yaml")


def _b64url(raw):
    return base64.urlsafe_b64encode(raw).decode("ascii").replace("=", "")


def _b64url_decode(value):
    text = str(value or "").strip()
    if text == "":
        raise ValueError("empty base64url value")
    padding = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode(text.replace("-", "+").replace("_", "/") + padding)


def dsh_browser_secret():
    """Read DSH's durable browser-session signing key (0600 credentials file)."""
    path = dsh_credentials_path()
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            text = handle.read()
    except OSError as exc:
        raise DshApiError("读不到 DSH 凭据文件 %s：%s" % (path, exc))
    match = re.search(
        r"client-connection/browser-session:\s*\n(?:[ \t]+[^\n]*\n)*?[ \t]+secret:\s*([A-Za-z0-9_-]+)",
        text,
    )
    if not match:
        raise DshApiError("凭据文件里没有 client-connection/browser-session 密钥：%s" % path)
    secret = _b64url_decode(match.group(1))
    if len(secret) != 32:
        raise DshApiError("browser-session 密钥长度异常（%d != 32）" % len(secret))
    return secret


def dsh_cookie_header(base_url=None, lifetime_seconds=3600):
    """Mint the exact cookie DSH's connection fence accepts (version 1 browser).

    Uses the same authority-bound name and HMAC as
    `dsh-client-connection/lib/index.js` (cookieName/encodeCookie/signature).
    One hour, localhost only; the secret never leaves this process.
    """
    base = dsh_base_url(base_url)
    authority = urllib.parse.urlsplit(base).netloc
    if authority == "":
        raise DshApiError("DSH URL 没有 authority：%s" % base)
    now_ms = int(time.time() * 1000)
    payload = {
        "version": 1, "authority": authority, "issuedAt": now_ms,
        "expiresAt": now_ms + int(max(60, lifetime_seconds) * 1000),
    }
    body = _b64url(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    signature = _b64url(hmac.new(dsh_browser_secret(), body.encode("ascii"), hashlib.sha256).digest())
    name = "dsh-auth-" + _b64url(hashlib.sha256(authority.encode("utf-8")).digest())
    return "%s=v1.%s.%s" % (name, body, signature)


def dsh_rpc(method, args, base_url=None, timeout=DSH_API_TIMEOUT_DEFAULT):
    """One HTTP RPC on DSH's `/api/<method>` client-request envelope."""
    base = dsh_base_url(base_url)
    authority = urllib.parse.urlsplit(base).netloc
    envelope = {
        "type": "client-request",
        "rpcId": "fleetd-" + uuid.uuid4().hex,
        "method": method,
        "payload": {"args": args},
    }
    request = urllib.request.Request(
        base + "/api/" + method,
        data=json.dumps(envelope, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Cookie": dsh_cookie_header(base),
            "Host": authority,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:300]
        except OSError:
            pass
        raise DshApiError("DSH API %s HTTP %s：%s" % (method, exc.code, detail))
    except (urllib.error.URLError, OSError) as exc:
        raise DshApiError("DSH API %s 不可达（%s）：%s" % (method, base, exc))
    try:
        decoded = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        raise DshApiError("DSH API %s 返回非 JSON：%r" % (method, raw[:200]))
    result = decoded.get("result") if isinstance(decoded, dict) else None
    if not isinstance(result, dict):
        raise DshApiError("DSH API %s 返回缺少 result：%r" % (method, decoded))
    if not result.get("ok"):
        error = result.get("error") or {}
        raise DshApiError("DSH API %s 拒绝：%s %s" % (
            method, error.get("code") or "gateway/error", error.get("message") or ""))
    return result.get("value")


def dsh_session_row(session_id, base_url=None, timeout=DSH_API_TIMEOUT_DEFAULT):
    """Read one session from `session/list`; None when the host does not list it."""
    value = dsh_rpc("session/list", {"_request": {}}, base_url=base_url, timeout=timeout)
    items = value.get("items") if isinstance(value, dict) else None
    for item in items or []:
        if isinstance(item, dict) and session_key(str(item.get("sessionId") or "")) == session_key(session_id):
            return item
    return None


def _session_row_active_questions(row):
    values = ((row or {}).get("projections") or {}).get("values") or {}
    questions = values.get("userQuestions") or {}
    active = questions.get("active") if isinstance(questions, dict) else None
    return list(active) if isinstance(active, list) else []


def _pending_question_events(session_id):
    """Offline blocked check: ask_user_question tool/call without a tool/result.

    A question is only "pending" when nothing moved after the call. If the agent
    already received a steered answer (`user/message`) or moved on, the earlier
    unanswered call is history, not a block.
    """
    path = find_session_file(session_id) if session_id else None
    if not path:
        return []
    events = tail_session_events(path, tail_bytes=1048576, max_events=800) or []
    pending = {}
    moved = set()
    for event in events:
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        data = event.get("data") or {}
        if kind == "tool/call" and str(data.get("name") or "") == "ask_user_question":
            call_id = str(data.get("callId") or "")
            if call_id:
                pending[call_id] = event
                moved.discard(call_id)
        elif kind == "tool/result":
            message = data.get("message") or {}
            call_id = str(data.get("toolCallId") or message.get("toolCallId") or "")
            pending.pop(call_id, None)
        elif kind in ("user/message", "assistant/message", "step/end", "turn/end", "tool/call"):
            # Any of these after the question means the turn moved on; it is not
            # an unanswered question blocking the session anymore.
            for call_id in list(pending):
                moved.add(call_id)
    return [event for call_id, event in pending.items() if call_id not in moved]


def _session_tail_snapshot(session_id, tail_bytes=1048576, max_events=800):
    path = find_session_file(session_id) if session_id else None
    events = tail_session_events(path, tail_bytes=tail_bytes, max_events=max_events) if path else None
    events = [event for event in (events or []) if isinstance(event, dict)]
    seqs = [event.get("seq") for event in events
            if isinstance(event.get("seq"), int) and not isinstance(event.get("seq"), bool)]
    return {
        "sessionId": session_id, "path": path, "events": events,
        "lastSeq": max(seqs) if seqs else 0,
        "turnStarts": sum(1 for event in events if event.get("type") == "turn/start"),
        "turnEnds": sum(1 for event in events if event.get("type") == "turn/end"),
        "lastTurn": None,
    }


def _inserted_text(message):
    try:
        return text_of((message or {}).get("content"), INTERJECT_TEXT_LIMIT)
    except (TypeError, AttributeError):
        return ""


def _wait_interject_evidence(session_id, token, before, wait_seconds,
                             expected_target=None):
    """Poll the session log for the splice and the same-turn response."""
    started = time.monotonic()
    deadline = started + max(0.0, float(wait_seconds or 0))
    evidence = {
        "spliceSeen": False, "splicedTarget": None, "splicedSeq": None,
        "newTurn": False, "turnStartsAfter": 0, "responded": False,
        "responseText": "", "waitedSeconds": 0.0, "timedOut": False,
        "assistantAfterSplice": None,
    }
    while True:
        current = _session_tail_snapshot(session_id)
        new_events = [event for event in current["events"]
                      if isinstance(event.get("seq"), int) and event["seq"] > int(before.get("lastSeq") or 0)]
        spliced = None
        for event in new_events:
            if event.get("type") != "agent/inbox/spliced":
                continue
            inserted = (event.get("data") or {}).get("inserted") or []
            if any(token in _inserted_text(message) for message in inserted):
                spliced = event
        if spliced is not None and not evidence["spliceSeen"]:
            data = spliced.get("data") or {}
            evidence["spliceSeen"] = True
            evidence["splicedTarget"] = data.get("target")
            evidence["splicedSeq"] = spliced.get("seq")
        starts = [event for event in new_events if event.get("type") == "turn/start"]
        evidence["turnStartsAfter"] = len(starts)
        evidence["newTurn"] = len(starts) > 0
        if spliced is not None:
            splice_seq = spliced.get("seq") or 0
            replies = [event for event in new_events
                       if event.get("type") == "assistant/message" and (event.get("seq") or 0) > splice_seq]
            if replies:
                snippet = _event_text(replies[-1], 400).strip()
                if snippet:
                    evidence["responded"] = True
                    evidence["responseText"] = snippet
                    evidence["assistantAfterSplice"] = iso_from_ms(replies[-1].get("time") or 0)
        evidence["waitedSeconds"] = round(time.monotonic() - started, 1)
        if spliced is not None:
            # `--wait-seconds` is a budget for the response, not for the splice.
            if evidence["responded"] or time.monotonic() >= deadline:
                break
        elif time.monotonic() >= deadline:
            evidence["timedOut"] = True
            break
        time.sleep(0.25)
    if expected_target and evidence["splicedTarget"] and evidence["splicedTarget"] != expected_target:
        evidence["targetMismatch"] = True
    return evidence


def _queue_interject_message(session_id, text, token):
    record = {
        "id": "fleetd-interject-" + token,
        "sessionId": session_id,
        "text": text,
        "source": "fleetd-interject",
        "interjectId": token,
        # Forward-looking: a relay host that understands `mode` can steer; today's
        # installed host ignores unknown fields and queues this for the next turn.
        "mode": "steer",
    }
    os.makedirs(HOME, exist_ok=True)
    with open(QUEUE, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record["id"]


def command_interject(args):
    text = " ".join(args.text).strip()
    if text == "":
        print("interject: 指令不能为空", file=sys.stderr)
        return 1
    if len(text) > INTERJECT_TEXT_LIMIT:
        print("interject: 指令超过 %d 字" % INTERJECT_TEXT_LIMIT, file=sys.stderr)
        return 1
    targets = load_targets()
    try:
        session_id = resolve_target(args.target, targets)
    except SystemExit as exc:
        print("interject: %s" % exc, file=sys.stderr)
        return 1
    token = uuid.uuid4().hex[:12]
    requested_at = iso_now()
    message_text = "%s\n[fleetd-interject %s]" % (text, token)
    wait_seconds = 8.0 if args.wait_seconds is None else max(0.0, float(args.wait_seconds))
    before = _session_tail_snapshot(session_id)
    base_url = dsh_base_url(getattr(args, "url", None))
    api_error = None
    row = None
    api_timeout = max(1.0, min(DSH_API_TIMEOUT_DEFAULT,
                               wait_seconds if wait_seconds > 0 else 1.0))
    try:
        row = dsh_session_row(session_id, base_url=base_url, timeout=api_timeout)
    except DshApiError as exc:
        api_error = str(exc)
    active_questions = _session_row_active_questions(row) if row else []
    pending_offline = _pending_question_events(session_id)
    if active_questions or pending_offline:
        detail = ""
        if active_questions:
            detail = "active=%d" % len(active_questions)
        elif pending_offline:
            detail = "ask_user_question 未返回（seq %s）" % (pending_offline[-1].get("seq"))
        blocked_message = "该会话被交互式提问阻塞，建议换人（%s；%s）" % (session_id, detail)
        record = {
            "schema": INTERJECT_SCHEMA, "at": requested_at, "completedAt": iso_now(), "target": args.target,
            "sessionId": session_id, "text": text, "token": token,
            "midTurn": bool(row.get("running")) if row else None,
            "degraded": False, "path": "blocked-question",
            "api": {"available": row is not None, "error": api_error},
            "result": {"ok": False, "reason": "blocked-question", "detail": detail,
                       "message": blocked_message},
        }
        _append_jsonl(interject_log_path(), record)
        if getattr(args, "json", False):
            print(json.dumps(record, ensure_ascii=False, indent=2, default=str))
        else:
            print("interject: %s" % blocked_message)
            print("  未投递：不会把指令塞进队列空等。先用 `fleetd send` 回答/取消问题，或换一个 worker。")
        return 2
    mid_turn = bool(row.get("running")) if row else bool(
        before.get("turnStarts", 0) > before.get("turnEnds", 0))
    path = None
    degraded = False
    degraded_reason = None
    request_id = DSH_PROMPT_REQUEST_PREFIX + token
    prompt_request = {
        "requestId": request_id, "sessionId": session_id, "mode": "steer",
        "content": [{"type": "text", "text": message_text}],
    }
    if row is not None:
        try:
            dsh_rpc("session/prompt", {"request": prompt_request}, base_url=base_url)
            path = "steer"
        except DshApiError as exc:
            api_error = str(exc)
            if mid_turn:
                # Spec fallback: cancel the current turn, then resend as a takeover
                # message (a new turn is the honest cost of not being able to steer).
                try:
                    dsh_rpc("session/cancel", {"request": {"sessionId": session_id}}, base_url=base_url)
                    dsh_rpc("session/prompt", {"request": dict(prompt_request, mode="queue")},
                            base_url=base_url)
                    path = "cancel+resend"
                    degraded = True
                    degraded_reason = "steer 失败后 cancel+resend：%s" % exc
                except DshApiError as exc2:
                    api_error = "%s; cancel+resend: %s" % (exc, exc2)
                    path = None
            else:
                path = None
    if path is None:
        # Last resort: the existing file bridge. It lands on next-turn, not this turn.
        if not degraded:
            _queue_interject_message(session_id, message_text, token)
            path = "relay-queue"
            degraded = True
            degraded_reason = "DSH API 不可用，退回 relay 队列（下一 turn 生效）：%s" % (api_error or "unknown")
    if path is None:
        record = {
            "schema": INTERJECT_SCHEMA, "at": requested_at, "completedAt": iso_now(), "target": args.target,
            "sessionId": session_id, "text": text, "token": token, "midTurn": mid_turn,
            "degraded": True, "path": "failed",
            "api": {"available": row is not None, "error": api_error},
            "result": {"ok": False, "reason": "delivery-failed"},
        }
        _append_jsonl(interject_log_path(), record)
        print("interject: 投递失败（%s）" % (api_error or "unknown"), file=sys.stderr)
        return 1
    expected = "next-step" if path == "steer" else "next-turn"
    evidence = _wait_interject_evidence(session_id, token, before, wait_seconds,
                                        expected_target=expected)
    record = {
        "schema": INTERJECT_SCHEMA, "at": requested_at, "completedAt": iso_now(), "target": args.target,
        "sessionId": session_id, "text": text, "token": token, "midTurn": mid_turn,
        "degraded": degraded, "degradedReason": degraded_reason, "path": path,
        "api": {"available": row is not None, "running": row.get("running") if row else None,
                "error": api_error},
        "before": {"lastSeq": before.get("lastSeq"), "turnStarts": before.get("turnStarts")},
        "result": {
            "ok": True, "accepted": True, "expectedSpliceTarget": expected,
            "spliceSeen": evidence.get("spliceSeen"),
            "splicedTarget": evidence.get("splicedTarget"),
            "splicedSeq": evidence.get("splicedSeq"),
            "newTurn": evidence.get("newTurn"),
            "turnStartsAfter": evidence.get("turnStartsAfter"),
            "responded": evidence.get("responded"),
            "responseText": evidence.get("responseText"),
            "waitedSeconds": evidence.get("waitedSeconds"),
            "timedOut": evidence.get("timedOut"),
        },
    }
    _append_jsonl(interject_log_path(), record)
    if getattr(args, "json", False):
        print(json.dumps(record, ensure_ascii=False, indent=2, default=str))
    else:
        if degraded:
            print("DEGRADED: %s" % degraded_reason)
        print("interject -> %s（%s）· path=%s%s" % (
            args.target, session_id, path, " · mid-turn" if mid_turn else " · idle"))
        if evidence.get("spliceSeen"):
            print("  inbox splice: target=%s seq=%s" % (
                evidence.get("splicedTarget"), evidence.get("splicedSeq")))
        else:
            print("  未观测到 agent/inbox/spliced（等待 %.1fs）" % evidence.get("waitedSeconds", 0))
        if evidence.get("newTurn"):
            if mid_turn:
                print("  ⚠ 出现新的 turn/start（%d 次）" % evidence.get("turnStartsAfter"))
            else:
                print("  目标原本 idle：steer 起了一轮（不是运行中插话）")
        else:
            print("  turn：未新开（同一 turn 内）")
        if evidence.get("responded"):
            print("  响应：%s" % str(evidence.get("responseText"))[:160].replace("\n", " "))
        else:
            print("  响应：%s" % ("等待超时（%.1fs）" % wait_seconds if evidence.get("timedOut")
                                 else "未在等待窗口内出现"))
    return 0 if not degraded else 3


def _worker_status_map():
    """alias -> ("MM-DD HH:MM", last_event)，来自 `fleetd status`。"""
    try:
        proc = subprocess.run([sys.executable, os.path.abspath(__file__), "status"],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    out = {}
    for line in (proc.stdout or "").splitlines():
        parts = line.split()
        # T220：status 时间列改成 MM-DD HH:MM（带日期）。这里同步解析，并保留旧的
        # HH:MM:SS 分支，避免读到旧进程/旧日志时把 worker 静默判断整段丢掉。
        if (len(parts) >= 4 and re.match(r"^\d{2}-\d{2}$", parts[1])
                and re.match(r"^\d{2}:\d{2}$", parts[2]) and parts[3].startswith("last=")):
            out[parts[0]] = ("%s %s" % (parts[1], parts[2]), parts[3][5:])
        elif len(parts) >= 3 and re.match(r"^\d{2}:\d{2}:\d{2}$", parts[1]) and parts[2].startswith("last="):
            out[parts[0]] = (parts[1], parts[2][5:])
    return out


def _minutes_since(stamp):
    """把 status 的 MM-DD HH:MM（兼容旧 HH:MM:SS）换算成「距今分钟数」。"""
    try:
        now = datetime.datetime.now()
        text = str(stamp).strip()
        if re.match(r"^\d{2}-\d{2} \d{2}:\d{2}$", text):
            then = datetime.datetime(now.year, int(text[0:2]), int(text[3:5]),
                                    int(text[6:8]), int(text[9:11]))
            if then > now:
                then = then.replace(year=now.year - 1)
        elif re.match(r"^\d{2}:\d{2}:\d{2}$", text):
            then = now.replace(hour=int(text[0:2]), minute=int(text[3:5]),
                               second=int(text[6:8]), microsecond=0)
            if then > now:
                then = then - datetime.timedelta(days=1)
        else:
            return None
        return (now - then).total_seconds() / 60.0
    except (ValueError, IndexError, OverflowError):
        return None


# ---------------------------------------------------------------------------
# `fleetd review`：本地 review 门禁（包装 <review-dir>/review.py）
#
# 机制：review.py 按 `config.json` 的 `match` 前缀找仓库条目并跑该条目的 prelint；
# 未命中就 fail-closed 退 3（不调模型）。配置里的 `catch-all` 条目用根前缀兜住
# 所有仓库，靠「最长前缀优先」不会抢走已登记仓库，保证「未登记」最差也有
# `git diff --check`，不再等于「没有覆盖」。
#
# 退出码语义原样透传：0=approve / 2=request_changes / 1,3=未验证（不得声称已评审）。
# 只有 exit 0 才把 head 写进 `<git-common-dir>/local-review/last-reviewed-head`，
# 下一次不带参数运行时据此自动改 `--since <上一轮 head>` 做增量。
# ---------------------------------------------------------------------------

LOCAL_REVIEW_DIR_DEFAULT = os.path.join(os.path.expanduser("~"), "local-review")
# No machine-specific fallback: this repository promises that no default points
# at one machine (README). An operator with a gate elsewhere sets
# FLEET_REVIEW_DIR (preferred) or FLEET_REVIEW_LEGACY_DIR.
REVIEW_CATCH_ALL = "catch-all"
REVIEW_EXIT_LABELS = {
    0: "approve",
    2: "request_changes",
    1: "needs_verification",
    3: "unverified",
}
REVIEW_LAST_HEAD_FILE = "last-reviewed-head"
REVIEW_ARTIFACT_SCAN_LIMIT = 200
REVIEW_TIMEOUT_MIN_DEFAULT = 60.0
_REVIEW_MODULE_CACHE = {}


def local_review_candidates():
    """Directories that may hold the gate, in precedence order."""
    candidates = []
    for name in ("FLEET_REVIEW_DIR", "LOCAL_REVIEW_DIR"):
        value = os.environ.get(name)
        if isinstance(value, str) and value.strip():
            candidates.append(os.path.expanduser(value.strip()))
    configured = _config_path("review", "dir", "")
    if configured:
        candidates.append(configured)
    candidates.append(LOCAL_REVIEW_DIR_DEFAULT)
    legacy = os.environ.get("FLEET_REVIEW_LEGACY_DIR")
    if isinstance(legacy, str) and legacy.strip():
        candidates.append(os.path.expanduser(legacy.strip()))
    seen, unique = set(), []
    for candidate in candidates:
        key = os.path.normcase(os.path.abspath(candidate))
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    return unique


def local_review_dir():
    """Local review gate dir: the first candidate that actually has review.py.

    Existence of the DIRECTORY is not enough: an empty `~/local-review` (or an
    unrelated checkout) used to shadow a usable gate, and `review --task` would
    then point at a review.py that does not exist (review R4-3). With no usable
    candidate the preferred one is returned so the caller reports the missing
    script instead of silently picking nothing.
    """
    candidates = local_review_candidates()
    for candidate in candidates:
        if os.path.isfile(os.path.join(candidate, "review.py")):
            return candidate
    return candidates[0]


def local_review_script():
    return os.path.join(local_review_dir(), "review.py")


def local_review_config_path():
    value = os.environ.get("LOCAL_REVIEW_CONFIG")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return os.path.join(local_review_dir(), "config.json")


def _review_module():
    """Import review.py for its config matcher only (never runs a review).

    Matching must stay 1:1 with `review.py`（路径前缀 + 最长前缀优先）, otherwise
    `fleetd review` could warn/not warn about catch-all wrongly. Import failures
    fall back to the local equivalent below, so an offline/test checkout still
    classifies catch-all correctly.
    """
    directory = local_review_dir()
    if directory in _REVIEW_MODULE_CACHE:
        return _REVIEW_MODULE_CACHE[directory] or None
    module = None
    try:
        import importlib.util
        if directory not in sys.path:
            sys.path.insert(0, directory)
        spec = importlib.util.spec_from_file_location("local_review_engine", local_review_script())
        candidate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(candidate)
        module = candidate
    except Exception:  # noqa: BLE001 - fallback matcher keeps the command usable
        module = None
    _REVIEW_MODULE_CACHE[directory] = module or False
    return module


def _review_path_key(value):
    try:
        resolved = pathlib.Path(value).expanduser().resolve()
    except OSError:
        resolved = pathlib.Path(value)
    return str(resolved).replace("\\", "/").rstrip("/").casefold()


def _match_review_config_fallback(config, repo):
    key = _review_path_key(repo)
    best, best_len = None, -1
    for entry in (config or {}).get("repos") or []:
        if not isinstance(entry, dict):
            continue
        for pattern in entry.get("match") or []:
            if not isinstance(pattern, str) or not pattern.strip():
                continue
            prefix = _review_path_key(pattern)
            if key == prefix or key.startswith(prefix + "/"):
                if len(prefix) > best_len:
                    best, best_len = entry, len(prefix)
    return best


def match_review_config(config, repo):
    """Same answer as `review.py:match_repo_config`: prefix match, longest wins."""
    module = _review_module()
    if module is not None:
        try:
            return module.match_repo_config(config, pathlib.Path(repo))
        except Exception:  # noqa: BLE001 - fall back instead of failing the command
            pass
    return _match_review_config_fallback(config, repo)


def load_review_config(path=None):
    target = path or local_review_config_path()
    try:
        with open(target, encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {"version": 1, "repos": []}
    return data if isinstance(data, dict) else {"version": 1, "repos": []}


def _review_git(repo, *args, timeout=60):
    try:
        proc = subprocess.run(
            ["git", *args], cwd=repo, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return 3, "", str(error)
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def review_repo_root(repo):
    """(toplevel, error): accept a worktree/subdirectory and resolve the real root."""
    directory = os.path.abspath(os.path.expanduser(str(repo)))
    if not os.path.isdir(directory):
        return None, "目录不存在：%s" % directory
    code, out, err = _review_git(directory, "rev-parse", "--show-toplevel")
    if code != 0 or not out:
        return None, err or "找不到 .git"
    return out, None


def review_git_common_dir(repo):
    code, out, _err = _review_git(repo, "rev-parse", "--git-common-dir")
    if code != 0 or not out:
        return os.path.join(repo, ".git")
    path = out if os.path.isabs(out) else os.path.join(repo, out)
    return os.path.realpath(path)


def review_git_head(repo):
    code, out, _err = _review_git(repo, "rev-parse", "HEAD")
    return (out if code == 0 and out else None)


def _review_is_ancestor(repo, ancestor, head):
    code, _out, _err = _review_git(repo, "merge-base", "--is-ancestor", ancestor, head)
    return code == 0


def review_last_head_path(repo):
    return os.path.join(review_git_common_dir(repo), "local-review", REVIEW_LAST_HEAD_FILE)


def read_review_cursor(repo):
    try:
        with open(review_last_head_path(repo), encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def write_review_cursor(repo, head):
    """Persist the approved head (atomic); returns (path, error)."""
    path = review_last_head_path(repo)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp-fleetd"
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(str(head).strip() + "\n")
        os.replace(tmp, path)
        return path, None
    except OSError as error:
        return None, str(error)


def review_api_key():
    """(key, source): User-level env first (PowerShell `GetEnvironmentVariable(...,'User')`), then process env."""
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as handle:
                raw, _kind = winreg.QueryValueEx(handle, "YCC_API_KEY")
            user_value = str(raw or "").strip()
        except (ImportError, OSError, ValueError):
            user_value = ""
        if user_value:
            return user_value, "User 环境变量"
    value = (os.environ.get("YCC_API_KEY") or "").strip()
    if value:
        return value, "进程环境变量"
    return "", None


def local_review_artifacts(repo, limit=REVIEW_ARTIFACT_SCAN_LIMIT):
    """Newest-first `[(dir, review.json payload)]` under `<git-common-dir>/local-review/`."""
    root = os.path.join(review_git_common_dir(repo), "local-review")
    try:
        entries = list(os.scandir(root))
    except OSError:
        return []
    directories = []
    for entry in entries:
        try:
            if not entry.is_dir(follow_symlinks=False):
                continue
            directories.append((entry.stat().st_mtime, entry.path))
        except OSError:
            continue
    directories.sort(reverse=True)
    artifacts = []
    for _mtime, directory in directories[:limit]:
        payload = _load_json(os.path.join(directory, "review.json"))
        if isinstance(payload, dict):
            artifacts.append((directory, payload))
    return artifacts


def local_review_coverage(repo, head):
    """(covered, artifact): the LATEST review artifact for this head is approve.

    Artifacts are scanned newest-first. An older approve must not keep the gate
    open after a newer request_changes for the same commit, so we only inspect
    the newest matching head.
    """
    wanted = str(head or "").strip().lower()
    if not wanted:
        return False, None
    for directory, payload in local_review_artifacts(repo):
        target = payload.get("target") if isinstance(payload.get("target"), dict) else {}
        sha = str(target.get("head_sha") or "").strip().lower()
        if sha != wanted:
            continue
        verdict = str(payload.get("recommendation") or "").strip()
        artifact = {
            "dir": directory,
            "reviewJson": os.path.join(directory, "review.json"),
            "base": target.get("base_sha"),
            "verdict": verdict,
        }
        return verdict == "approve", artifact
    return False, None


def _load_json(path):
    try:
        with open(path, encoding="utf-8-sig") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _review_unique_out_dir(root):
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = os.path.join(root, stamp)
    suffix = 1
    while os.path.exists(candidate):
        suffix += 1
        candidate = os.path.join(root, "%s-%d" % (stamp, suffix))
    return candidate


def _run_review_process(cmd, cwd, env, timeout_sec):
    """Single seam for tests: one review.py invocation."""
    return subprocess.run(
        cmd, cwd=cwd, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout_sec,
    )


def _review_printerr(message):
    print(message, file=sys.stderr, flush=True)


def run_local_review(repo, since=None, base=None, timeout_min=None, gates=True):
    """Invoke review.py with an explicit report dir; never raises.

    `gates=True` (default) adds `--gates --gates-enforce` so the local review
    runs the same CI gates as the pipeline (notably the 65% new-function
    coverage gate). `gates=False` is the explicit `--no-gates` opt-out.
    Returns {exitCode, runDir, payload, stdoutJson, stdout, stderr, logPath, head}.
    `exitCode` is review.py's own code (0/1/2/3), preserved on purpose.
    """
    timeout_min = float(timeout_min or REVIEW_TIMEOUT_MIN_DEFAULT)
    script = local_review_script()
    if not os.path.isfile(script):
        return {"exitCode": 3, "error": "找不到 %s" % script, "runDir": None, "payload": None}
    run_dir = _review_unique_out_dir(os.path.join(review_git_common_dir(repo), "local-review"))
    command = [sys.executable, script, "--repo", repo, "--prelint", "--json"]
    if gates:
        command += ["--gates", "--gates-enforce"]
    command += ["--out", run_dir, "--timeout", str(int(timeout_min))]
    if since:
        command += ["--since", since]
    elif base:
        command += ["--base", base]
    env = os.environ.copy()
    key, _source = review_api_key()
    if key:
        env["YCC_API_KEY"] = key
    try:
        os.makedirs(run_dir, exist_ok=True)
    except OSError as error:
        return {"exitCode": 3, "error": "无法创建报告目录 %s: %s" % (run_dir, error),
                "runDir": run_dir, "payload": None}
    try:
        proc = _run_review_process(command, repo, env, (timeout_min + 5) * 60)
        exit_code = int(proc.returncode)
        stdout, stderr = proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        return {"exitCode": 3, "runDir": run_dir,
                "error": "review.py 超时（%.0f 分钟）" % timeout_min,
                "payload": None, "command": command}
    except OSError as error:
        return {"exitCode": 3, "runDir": run_dir,
                "error": "启动 review.py 失败：%s" % error, "payload": None,
                "command": command}
    log_path = os.path.join(run_dir, "fleetd-review.log")
    try:
        with open(log_path, "w", encoding="utf-8", errors="replace", newline="\n") as handle:
            handle.write("$ %s\n\n" % " ".join(command))
            handle.write("--- stdout ---\n%s\n\n--- stderr ---\n%s\n" % (stdout, stderr))
    except OSError:
        log_path = None
    payload = _load_json(os.path.join(run_dir, "review.json"))
    return {
        "exitCode": exit_code,
        "runDir": run_dir,
        "payload": payload,
        "stdoutJson": _load_json_text(stdout),
        "stdout": stdout,
        "stderr": stderr,
        "logPath": log_path,
        "head": review_git_head(repo),
        "command": command,
    }


def _load_json_text(text):
    """review.py --json prints one JSON object on stdout; tolerate log noise around it."""
    text = (text or "").strip()
    if not text:
        return None
    candidates = [text]
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start:end + 1])
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return None


def review_result_summary(result):
    """Flatten a review run into the fields `fleetd review` prints / writes."""
    payload = result.get("payload") if isinstance(result.get("payload"), dict) else {}
    stdout_json = result.get("stdoutJson") if isinstance(result.get("stdoutJson"), dict) else {}
    target = payload.get("target") if isinstance(payload.get("target"), dict) else {}
    findings = [item for item in payload.get("findings") or [] if isinstance(item, dict)]
    exit_code = int(result.get("exitCode") or 0)
    verdict = str(payload.get("recommendation") or "").strip()
    if not verdict:
        verdict = str(stdout_json.get("verdict") or "").strip()
    if not verdict:
        verdict = REVIEW_EXIT_LABELS.get(exit_code, "unknown")
    return {
        "exitCode": exit_code,
        "verdict": verdict,
        "blocking": sum(1 for item in findings if item.get("kind") == "defect"),
        "suggestions": sum(1 for item in findings if item.get("kind") == "suggestion"),
        "openQuestions": len(payload.get("open_questions") or []),
        "reviewed": str(stdout_json.get("reviewed") or ""),
        "head": str(target.get("head_sha") or result.get("head") or ""),
        "base": str(target.get("base_sha") or ""),
        "baseMode": str(payload.get("base_mode") or ""),
    }


def attach_task_evidence(task_id, paths):
    """Append evidence to an EXISTING card without changing its status.

    `fleetd review --task` must not invent a card for a typo and must not move a
    card's status; it only records the report dir. Returns (ok, message).
    """
    task_key = normalize_task_id(task_id)
    timeout = report_lock_timeout()
    with file_lock(state_lock_path(), timeout=timeout):
        raw = _read_state_bytes()
        state = _decode_state(raw)
        tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
        existing = None
        for item in tasks:
            if isinstance(item, dict) and str(item.get("id", "")).upper() == task_key:
                existing = item
                break
        if existing is None:
            return False, "%s 不在 state.json 中：不新建卡（review evidence 只附加到已有卡）" % task_key
        now_iso = iso_now()
        warnings = []
        task = dict(existing)
        # The host's state POST rebuilds cards from a whitelist; report-owned
        # fields may be missing OR turned into "" by the client's normalizeTasks.
        # For a report-owned card the authority ledger is the source of truth, so
        # restore note/noteAt/evidence/workspace/waiting_on BEFORE merging the new
        # evidence — otherwise this append would erase them from the ledger too
        # (T202 review P2 r3).
        authority_entry = load_report_authority().get(task_key) or {}
        owned = report_owned_task(task, {"%s" % task_key: authority_entry})
        if owned:
            for field in ("note", "workspace", "waiting_on"):
                value = authority_entry.get(field)
                current = task.get(field)
                if isinstance(value, str) and value and not (
                        isinstance(current, str) and current):
                    task[field] = value
            if isinstance(authority_entry.get("noteAt"), str):
                task.setdefault("noteAt", authority_entry["noteAt"])
            if isinstance(authority_entry.get("evidence"), list):
                merged = [dict(item) for item in authority_entry["evidence"]
                          if isinstance(item, dict)]
                seen = {item.get("path") for item in merged}
                for item in task.get("evidence") or []:
                    if isinstance(item, dict) and item.get("path") not in seen:
                        merged.append(item)
                        seen.add(item.get("path"))
                task["evidence"] = merged
        try:
            task["evidence"] = merge_report_evidence(
                task.get("evidence") if isinstance(task.get("evidence"), list) else None,
                list(paths), now_iso, False, warnings)
        except ReportError as error:
            return False, str(error)
        # Evidence-only append must not turn a legacy/chat card into a
        # `report`-owned card (T202 review P2): bumping updatedAt + writing the
        # authority ledger would make report_owned_task() skip future chat
        # reports for this card. Only keep an already report-owned card owned.
        if owned:
            task["updatedAt"] = now_iso
        new_tasks = [task if item is existing else item for item in tasks]
        state["tasks"] = new_tasks
        state["updatedAt"] = now_iso
        try:
            written = _write_state_atomic(state, guard_raw=raw)
        except OSError as error:
            return False, "写 state.json 失败：%s" % error
        if not written:
            return False, "state.json 在写入过程中被改写，evidence 未附上"
        if owned:
            remember_report_authority(task_key, now_iso, new_tasks, warnings, task)
        return True, "evidence 已附到 %s（%d 条%s）" % (
            task_key, len(task["evidence"]),
            "；" + "；".join(warnings) if warnings else "")


def command_review(args):
    """`fleetd review --repo <path> [--since SHA | --base auto] [--task T07] [--json]`.

    Exit code is review.py's own: 0 approve / 2 request_changes / 1,3 unverified.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    requested = os.path.abspath(os.path.expanduser(str(getattr(args, "repo", None) or ".")))
    repo, error = review_repo_root(requested)
    if repo is None:
        _review_printerr("review: %s 不是 git 仓库（%s）：未验证" % (requested, error))
        return 3
    key, key_source = review_api_key()
    if not key:
        _review_printerr(
            "review: YCC_API_KEY 为空（进程环境变量与 User 环境变量都没有）："
            "未调用模型，按未验证处理（exit 3）")
        return 3
    if args.since and args.base:
        _review_printerr("review: --since 与 --base 互斥，二选一")
        return 3

    head = review_git_head(repo)
    config = load_review_config()
    entry = match_review_config(config, repo)
    entry_name = str((entry or {}).get("name") or "") or None
    catch_all = entry_name == REVIEW_CATCH_ALL

    since, base, mode = None, None, ""
    if args.since:
        since, mode = str(args.since).strip(), "since"
    elif args.base:
        base = str(args.base).strip()
        mode = "base-auto" if base.lower() == "auto" else "base-explicit"
    else:
        cursor = read_review_cursor(repo)
        covered, artifact = local_review_coverage(repo, head) if head else (False, None)
        if head and cursor == head and covered:
            report_dir = (artifact or {}).get("dir")
            if args.task and report_dir:
                _ok, message = attach_task_evidence(args.task, [report_dir])
                print("review: %s" % message, file=sys.stderr, flush=True)
            payload = {
                "ok": True, "exitCode": 0, "verdict": "approve", "repo": repo,
                "head": head, "configEntry": entry_name, "catchAll": catch_all,
                "blocking": 0, "suggestions": 0, "reviewed": "",
                "reportDir": report_dir, "reviewJson": (artifact or {}).get("reviewJson"),
                "skipped": True,
                "message": "HEAD 已有 approve 产物（last-reviewed-head），本轮无新提交",
            }
            if getattr(args, "json", False):
                print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
            else:
                print("review: HEAD %s 已有 approve 产物（last-reviewed-head），本轮无新提交；"
                      "需要复检请显式加 --base auto" % head[:8])
            return 0
        if cursor and head and cursor != head and _review_is_ancestor(repo, cursor, head):
            since, mode = cursor, "since-cursor"
        else:
            base, mode = "auto", "base-auto"

    print("review: repo=%s entry=%s mode=%s key=%s"
          % (repo, entry_name or "未登记", mode, key_source), flush=True)
    if catch_all:
        print("review: 警告：该仓库仅有兜底检查（git diff --check），建议在 %s 登记专属 prelint"
              % local_review_config_path(), flush=True)
    if mode == "since-cursor":
        print("review: 自动增量（上一轮 exit 0 的 head %s）；首轮请用 --base auto 全量" % since[:8],
              flush=True)

    result = run_local_review(repo, since=since, base=base,
                              timeout_min=getattr(args, "timeout_min", None),
                              gates=not getattr(args, "no_gates", False))
    summary = review_result_summary(result)
    exit_code = summary["exitCode"]
    run_dir = result.get("runDir")
    verdict = summary["verdict"]
    cursor_written = None
    if exit_code == 0 and summary.get("head"):
        path, write_error = write_review_cursor(repo, summary["head"])
        cursor_written = path if path else ("写入失败：%s" % write_error)
    evidence_message = None
    if args.task and run_dir and os.path.isdir(run_dir):
        ok, message = attach_task_evidence(args.task, [run_dir])
        evidence_message = message
        print("review: %s" % message, file=sys.stderr, flush=True)

    report_dir = run_dir
    review_json = os.path.join(run_dir, "review.json") if run_dir else None
    report_md = os.path.join(run_dir, "review.md") if run_dir else None
    payload = {
        "ok": exit_code == 0,
        "exitCode": exit_code,
        "verdict": verdict,
        "repo": repo,
        "head": summary.get("head"),
        "base": summary.get("base"),
        "baseMode": summary.get("baseMode") or mode,
        "configEntry": entry_name,
        "catchAll": catch_all,
        "blocking": summary.get("blocking"),
        "suggestions": summary.get("suggestions"),
        "openQuestions": summary.get("openQuestions"),
        "reviewed": summary.get("reviewed"),
        "reportDir": report_dir,
        "reviewJson": review_json if review_json and os.path.isfile(review_json) else None,
        "report": report_md if report_md and os.path.isfile(report_md) else None,
        "reviewLog": result.get("logPath"),
        "lastReviewedHead": cursor_written,
        "task": normalize_task_id(args.task) if args.task else None,
        "evidence": evidence_message,
        "error": result.get("error"),
    }
    if exit_code != 0 and not payload["reviewJson"]:
        tail = "\n".join((result.get("stderr") or "").strip().splitlines()[-15:])
        if tail:
            payload["error"] = (payload.get("error") or "") + ("\n" if payload.get("error") else "") + tail
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    else:
        print("review: exit=%d verdict=%s blocking=%s suggestions=%s reviewed=%s"
              % (exit_code, verdict, payload["blocking"], payload["suggestions"],
                 payload["reviewed"] or "?"))
        print("报告目录：%s" % (report_dir or "-"))
        if payload["reviewJson"]:
            print("review.json：%s" % payload["reviewJson"])
        elif payload.get("error"):
            print("未产出 review.json：%s" % payload["error"])
        if cursor_written:
            print("last-reviewed-head：%s" % cursor_written)
    return exit_code


# ---------------------------------------------------------------------------
# `fleetd preflight`：推送前硬前置检查（T243）
#
# 背景：`fleetd push` 原来只有 review 门禁。用户批准本轮跳过 review 后，CI 的
# golangci-lint（revive unused-parameter）才在流水线上把构建打挂——失败得太晚，
# 代价是一整轮 CI。这里补一道与 review 无关的静态检查门，`push` 必须先过它：
#   go build ./...
#   go vet ./...（超时才退回 ./internal/...，并在报告里注明）
#   golangci-lint run --config .golangci.yml --new-from-rev=<base> --tests=false
#
# 语义：
#   * 没有 go.mod -> `skipped: not a Go repository`，exit 0（前端暂不接入）；
#   * 基线：显式 --base 优先；否则 origin/dev > origin/main > origin/master 的
#     merge-base；都取不到 -> exit 3（先 git fetch，或显式给 --base）；
#   * 全部通过 -> 0；任一命令非 0 -> 2；命令不存在/超时/基线取不到 -> 3；
#   * 2 和 3 都算「未通过」，push 一律拒绝；`--no-review-gate` 绕不过，只有
#     push 上的 `--no-preflight` 能显式豁免（stderr 醒目警告 + 写入推送日志）。
#
# 每条命令都记录 argv、耗时、退出码和输出尾部（默认末 20 行）；push 被拒时
# 原样打印失败命令与尾部，省得再去 CI 日志里翻。
# ---------------------------------------------------------------------------

PREFLIGHT_TIMEOUT_MIN_DEFAULT = 15.0
PREFLIGHT_TAIL_LINES = 20
PREFLIGHT_BASE_REFS = ("origin/dev", "origin/main", "origin/master")
PREFLIGHT_CONFIG_FILE = ".golangci.yml"
PREFLIGHT_PUSH_LOG_FILE = "push.log"
PREFLIGHT_ENV_TIMEOUT = "FLEETD_PREFLIGHT_TIMEOUT_MIN"
PREFLIGHT_EXIT_OK = 0
PREFLIGHT_EXIT_VIOLATION = 2
PREFLIGHT_EXIT_INFRA = 3


def preflight_timeout_min(value=None):
    """单条命令超时（分钟）：显式参数 > 环境变量 > 默认 15。"""
    for candidate in (value, os.environ.get(PREFLIGHT_ENV_TIMEOUT)):
        if candidate is None or (isinstance(candidate, str) and not candidate.strip()):
            continue
        try:
            minutes = float(candidate)
        except (TypeError, ValueError):
            continue
        if minutes > 0:
            return minutes
    return PREFLIGHT_TIMEOUT_MIN_DEFAULT


def _preflight_tail(text, lines=PREFLIGHT_TAIL_LINES):
    rows = [row.rstrip() for row in str(text or "").splitlines() if row.strip()]
    return "\n".join(rows[-lines:])


def _preflight_timeout_output(error):
    parts = []
    for stream in (getattr(error, "stdout", None), getattr(error, "stderr", None)):
        if isinstance(stream, bytes):
            stream = stream.decode("utf-8", "replace")
        if stream and str(stream).strip():
            parts.append(str(stream))
    return "\n".join(parts)


def preflight_which(name, env=None):
    """(resolved path, error)：shutil.which 认 PATHEXT，Windows 的 .cmd 包装也能跑。"""
    search_path = (env if env is not None else os.environ).get("PATH")
    try:
        found = shutil.which(name, path=search_path)
    except (OSError, ValueError):
        found = None
    if not found:
        return None, "找不到可执行文件 %s（不在 PATH 中）" % name
    return found, None


def preflight_base(repo, explicit=None):
    """(base_sha, ref_label, error)：显式 --base 优先，否则按固定顺序 merge-base。"""
    explicit = str(explicit or "").strip()
    if explicit:
        code, out, err = _review_git(repo, "merge-base", "HEAD", explicit)
        if code != 0 or not out:
            return None, None, (
                "显式基线 %r 取不到 merge-base（git merge-base HEAD %s 失败：%s）"
                % (explicit, explicit, err or "exit %d" % code))
        return out, explicit, None
    for ref in PREFLIGHT_BASE_REFS:
        code, out, _err = _review_git(repo, "merge-base", "HEAD", ref)
        if code == 0 and out:
            return out, ref, None
    return None, None, (
        "取不到基线：%s 都不存在或无法 merge-base（先 git fetch origin，或用 --base 指定）"
        % " / ".join(PREFLIGHT_BASE_REFS))


def preflight_display(name, argv):
    return " ".join([name] + [str(part) for part in argv])


def preflight_config_args(repo, notes):
    """和 CI 用同一条命令：始终显式 --config .golangci.yml。

    缺文件时仍按原样传参（golangci-lint 自己会报错），只额外记一条 note，
    免得有人以为 preflight 偷偷换了配置。
    """
    if not os.path.isfile(os.path.join(repo, PREFLIGHT_CONFIG_FILE)):
        notes.append("未找到 %s：仍按 CI 命令显式传 --config（缺失时 golangci-lint 会报错）"
                     % PREFLIGHT_CONFIG_FILE)
    return ["--config", PREFLIGHT_CONFIG_FILE]


def preflight_run_command(tool, name, argv, repo, env, timeout_sec, label=None):
    """执行一条检查命令；任何异常都折成记录，绝不抛出。"""
    started = time.time()
    prefix = label or name
    record = {
        "name": name,
        "command": [prefix] + [str(part) for part in argv],
        "display": preflight_display(prefix, argv),
        "exitCode": None,
        "ok": False,
        "durationMs": 0,
        "tail": "",
        "error": None,
        "timedOut": False,
        "skipped": False,
    }
    try:
        proc = subprocess.run(
            [tool] + [str(part) for part in argv], cwd=repo, env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired as error:
        record["timedOut"] = True
        timeout_label = ("%.0f 秒" % timeout_sec if timeout_sec < 60
                         else "%.1f 分钟" % (timeout_sec / 60.0))
        record["error"] = (
            "命令超时（%s；可用 --timeout-min 或 %s 调整）"
            % (timeout_label, PREFLIGHT_ENV_TIMEOUT))
        record["durationMs"] = int((time.time() - started) * 1000)
        record["tail"] = _preflight_tail(_preflight_timeout_output(error))
        return record
    except OSError as error:
        record["error"] = "无法执行 %s：%s" % (record["display"], error)
        record["durationMs"] = int((time.time() - started) * 1000)
        return record
    record["exitCode"] = proc.returncode
    record["ok"] = proc.returncode == 0
    record["durationMs"] = int((time.time() - started) * 1000)
    record["tail"] = _preflight_tail("\n".join(
        part for part in (proc.stdout, proc.stderr) if part and part.strip()))
    return record


def preflight_vet_records(tool, repo, env, timeout_sec, notes):
    """go vet ./...；只有超时才退回 ./internal/...，并保留两条记录说明原因。"""
    first = preflight_run_command(
        tool, "vet", ["vet", "./..."], repo, env, timeout_sec, label="go")
    internal = os.path.join(repo, "internal")
    if not first.get("timedOut") or not os.path.isdir(internal):
        return [first], first
    notes.append("go vet ./... 超时，已退回 go vet ./internal/...（报告中注明，覆盖率下降）")
    first["superseded"] = True
    second = preflight_run_command(
        tool, "vet", ["vet", "./internal/..."], repo, env, timeout_sec, label="go")
    second["note"] = "go vet ./... 超时，退回 ./internal/..."
    second["fallback"] = True
    return [first, second], second


def _preflight_failure(record):
    return {
        "name": record.get("name"),
        "display": record.get("display"),
        "exitCode": record.get("exitCode"),
        "error": record.get("error"),
        "timedOut": bool(record.get("timedOut")),
        "durationMs": record.get("durationMs"),
        "tail": record.get("tail") or "",
    }


def run_preflight(repo, base=None, timeout_min=None, env=None):
    """跑推前检查；不抛异常。返回报告 dict（含 exitCode）。

    退出码语义见本节注释：0 全过/非 Go 跳过，2 有违规或命令失败，3 环境问题
    （命令不存在、超时、git 基线取不到）。3 优先于 2：环境不可信时不能当作「只
    有代码问题」放行。
    """
    directory = os.path.abspath(os.path.expanduser(str(repo or ".")))
    report = {
        "ok": False,
        "skipped": False,
        "reason": None,
        "repo": directory,
        "head": None,
        "go": False,
        "workDir": None,
        "base": None,
        "baseRef": None,
        "timeoutMin": preflight_timeout_min(timeout_min),
        "commands": [],
        "failures": [],
        "notes": [],
        "error": None,
        "exitCode": PREFLIGHT_EXIT_INFRA,
    }
    if not os.path.isdir(directory):
        report["error"] = "目录不存在：%s" % directory
        return report
    git_root, git_error = review_repo_root(directory)
    candidates = [directory]
    if git_root and os.path.realpath(git_root) != os.path.realpath(directory):
        candidates.append(git_root)
    if not any(os.path.isfile(os.path.join(path, "go.mod")) for path in candidates):
        report.update({
            "ok": True, "skipped": True, "exitCode": PREFLIGHT_EXIT_OK,
            "reason": "not a Go repository",
        })
        return report
    report["go"] = True
    if git_root is None:
        report["error"] = "是 Go 仓库但不是 git 仓库（%s）：无法取基线" % (
            git_error or "找不到 .git")
        return report
    report["repo"] = git_root
    go_dir = next(
        (path for path in candidates
         if os.path.isfile(os.path.join(path, "go.mod"))), git_root)
    report["workDir"] = go_dir
    if os.path.realpath(go_dir) != os.path.realpath(git_root):
        report["notes"].append(
            "go.mod 在子目录 %s：检查在该目录执行" % go_dir)
    head = review_git_head(git_root)
    if not head:
        report["error"] = "无法解析 HEAD（空仓库或 unborn branch）"
        return report
    report["head"] = head
    base_sha, base_ref, base_error = preflight_base(git_root, base)
    if base_error:
        report["error"] = base_error
        return report
    report["base"], report["baseRef"] = base_sha, base_ref

    run_env = dict(os.environ if env is None else env)
    timeout_sec = max(1.0, float(report["timeoutMin"]) * 60.0)
    go_bin, go_error = preflight_which("go", run_env)
    lint_bin, lint_error = preflight_which("golangci-lint", run_env)
    config_args = preflight_config_args(go_dir, report["notes"])
    specs = (
        ("build", "go", go_bin, ["build", "./..."], go_error),
        ("vet", "go", go_bin, ["vet", "./..."], go_error),
        ("lint", "golangci-lint", lint_bin, ["run"] + config_args
         + ["--new-from-rev=%s" % base_sha, "--tests=false"], lint_error),
    )
    failures = []
    aborted_reason = None
    for name, tool_name, tool, argv, tool_error in specs:
        display = preflight_display(tool_name, argv)
        if aborted_reason:
            report["commands"].append({
                "name": name, "command": [tool_name] + list(argv),
                "display": display,
                "exitCode": None, "ok": False, "durationMs": 0, "tail": "",
                "error": None, "timedOut": False, "skipped": True,
                "reason": aborted_reason,
            })
            continue
        if tool is None:
            record = {
                "name": name, "command": [tool_name] + list(argv),
                "display": display,
                "exitCode": None, "ok": False, "durationMs": 0, "tail": "",
                "error": tool_error, "timedOut": False, "skipped": False,
            }
            report["commands"].append(record)
            failures.append(record)
            aborted_reason = "上一条命令无法执行，后续检查未运行"
            continue
        if name == "vet":
            records, chosen = preflight_vet_records(
                tool, go_dir, run_env, timeout_sec, report["notes"])
            report["commands"].extend(records)
        else:
            chosen = preflight_run_command(
                tool, name, argv, go_dir, run_env, timeout_sec, label=tool_name)
            report["commands"].append(chosen)
        if chosen.get("timedOut"):
            failures.append(chosen)
            aborted_reason = "上一条命令超时，后续检查未运行"
        elif not chosen.get("ok"):
            failures.append(chosen)
    report["failures"] = [_preflight_failure(record) for record in failures]
    if any(record.get("error") or record.get("timedOut") for record in failures):
        report["exitCode"] = PREFLIGHT_EXIT_INFRA
        if report["error"] is None:
            report["error"] = failures[0].get("error") or failures[0].get("display")
    elif failures:
        report["exitCode"] = PREFLIGHT_EXIT_VIOLATION
    else:
        report["exitCode"] = PREFLIGHT_EXIT_OK
        report["ok"] = True
    return report


def preflight_push_summary(report):
    """push 输出/日志里的 preflight 摘要（保留失败命令与输出尾部）。"""
    return {
        "ok": bool(report.get("ok")),
        "skipped": bool(report.get("skipped")),
        "exempt": bool(report.get("exempt")),
        "exitCode": report.get("exitCode"),
        "repo": report.get("repo"),
        "head": report.get("head"),
        "base": report.get("base"),
        "baseRef": report.get("baseRef"),
        "error": report.get("error"),
        "failures": report.get("failures") or [],
        "commands": [
            {
                "display": item.get("display"),
                "exitCode": item.get("exitCode"),
                "ok": item.get("ok"),
                "durationMs": item.get("durationMs"),
                "skipped": item.get("skipped"),
                "error": item.get("error"),
                "tail": item.get("tail"),
            }
            for item in report.get("commands") or []
        ],
    }


def push_log_path(repo):
    """Append-only 推送审计日志：<git-common-dir>/fleetd/push.log。"""
    return os.path.join(review_git_common_dir(repo), "fleetd", PREFLIGHT_PUSH_LOG_FILE)


def append_push_log(repo, entry):
    """尽力追加一行；日志坏了不能反过来阻塞或伪造推送结果。"""
    path = push_log_path(repo)
    payload = dict(entry)
    payload.setdefault("at", iso_now())
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
    except OSError as error:
        _review_printerr("push: 写推送日志失败（%s）：%s" % (path, error))
        return None
    return path


def _push_log_event(repo, payload, event, **extra):
    entry = {
        "event": event,
        "repo": payload.get("repo"),
        "head": payload.get("head"),
        "branch": payload.get("branch"),
        "remote": payload.get("remote"),
        "dryRun": payload.get("dryRun"),
        "preflight": payload.get("preflight"),
        "review": {
            "allowed": payload.get("allowed"),
            "dir": payload.get("reviewDir"),
            "json": payload.get("reviewJson"),
        },
    }
    entry.update(extra)
    return append_push_log(repo, entry)


def print_preflight_report(report):
    if report.get("skipped"):
        print("skipped: not a Go repository")
        return
    print("preflight: repo=%s head=%s base=%s (%s) timeout=%gmin" % (
        report.get("repo"), report.get("head") or "?",
        report.get("base") or "?", report.get("baseRef") or "?",
        float(report.get("timeoutMin") or 0)))
    for record in report.get("commands") or []:
        if record.get("skipped"):
            print("  [skip] %s（%s）" % (record.get("display"), record.get("reason")))
            continue
        if record.get("superseded"):
            state = "superseded"
        elif record.get("error"):
            state = "error"
        elif record.get("ok"):
            state = "ok"
        else:
            state = "fail"
        print("  [%s] %s  exit=%s  %sms" % (
            state, record.get("display"), record.get("exitCode"),
            record.get("durationMs")))
        if record.get("note"):
            print("         note: %s" % record["note"])
        if state not in ("ok", "superseded"):
            if record.get("error"):
                print("         %s" % record["error"])
            for line in str(record.get("tail") or "").splitlines():
                print("         | %s" % line)
    for note in report.get("notes") or []:
        print("  note: %s" % note)
    if report.get("error") and not report.get("commands"):
        print("  error: %s" % report["error"])
    if report.get("exitCode") == PREFLIGHT_EXIT_OK:
        print("preflight: PASS（%d 条检查全部通过）" % len(report.get("commands") or []))
    else:
        names = ", ".join(
            item.get("display") or item.get("name") or "?"
            for item in report.get("failures") or [])
        print("preflight: FAIL exit=%s（%s）" % (
            report.get("exitCode"), names or report.get("error") or "?"))


def command_preflight(args):
    """`fleetd preflight --repo <path> [--base <ref>] [--json] [--timeout-min N]`.

    退出码：0 全过（或非 Go 仓库 skipped）/ 2 有违规或命令失败 / 3 环境问题。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    report = run_preflight(
        getattr(args, "repo", None) or ".",
        base=getattr(args, "base", None),
        timeout_min=getattr(args, "timeout_min", None))
    if getattr(args, "json", False):
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    else:
        print_preflight_report(report)
    return int(report.get("exitCode") or 0)


def command_push(args):
    """`fleetd push --repo <path> [--remote origin] [--branch <name>] [--force-with-lease]`.

    Gate 1 (T243, runs FIRST): `fleetd preflight` — Go repos must pass
    `go build ./...`, `go vet ./...` and `golangci-lint ... --new-from-rev=<base>`.
    Any failure refuses the push (preflight exit 2 violation / 3 infra) before the
    review gate is even consulted and before git push. `--no-review-gate` cannot
    bypass it; only the explicit `--no-preflight` exempts (loud stderr warning +
    an entry in `<git-common-dir>/fleetd/push.log`).

    Gate 2 (T202 addendum): the commit being pushed must have a
    `local-review/*/review.json` with `target.head_sha == <head>` and
    `recommendation == approve` (= review.py exit 0). Missing artifact ->
    refuse with exit 2 and never call git push.

    Exit codes: 0 pushed (or --dry-run passed both gates) / 2 refused (preflight
    violation or no approve artifact) / 3 not a git repo, unreadable HEAD,
    preflight infra error / git push's own code passthrough.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    requested = os.path.abspath(os.path.expanduser(str(getattr(args, "repo", None) or ".")))
    repo, error = review_repo_root(requested)
    if repo is None:
        _review_printerr("push: %s 不是 git 仓库（%s）" % (requested, error))
        return 3
    head = review_git_head(repo)
    if not head:
        _review_printerr("push: 无法解析 HEAD（空仓库或 unborn branch）")
        return 3
    branch = str(getattr(args, "branch", None) or "").strip()
    if not branch:
        # Default to the current branch so `fleetd push` behaves like
        # `git push origin <current>` even when no upstream is configured
        # (`git push origin` alone would fail for a new branch).
        code, current, _err = _review_git(repo, "rev-parse", "--abbrev-ref", "HEAD")
        if code == 0 and current and current != "HEAD":
            branch = current
    target = head
    if branch:
        # Only a plain local branch name is accepted. A refspec like
        # `feature:main`, `+refs/...`, `:branch` or a glob would let the
        # checked commit differ from the pushed one (T202 review P2), so
        # validate the name and resolve its tip before allowing the push.
        fmt_code, _fmt_out, _fmt_err = _review_git(repo, "check-ref-format", "--branch", branch)
        if fmt_code != 0:
            _review_printerr(
                "push: --branch %r 不是合法的本地分支名（不支持 refspec/通配）；"
                "只接受单一分支名" % branch)
            return 3
        # Only refs/heads/<branch> is a local branch. `origin/main`, tags and
        # `refs/...` spellings resolve through rev-parse too, but pushing them
        # would create a non-branch ref on the remote.
        code, resolved, _err = _review_git(
            repo, "rev-parse", "--verify", "refs/heads/%s^{commit}" % branch)
        if code != 0 or not resolved:
            _review_printerr(
                "push: --branch %r 不是本地分支（只接受 refs/heads 下已存在的分支）；"
                "先 checkout 或改传本地分支名" % branch)
            return 3
        target = resolved
    remote = str(getattr(args, "remote", None) or "origin").strip() or "origin"
    command = ["git", "push"]
    if getattr(args, "force_with_lease", False):
        command.append("--force-with-lease")
    command.append(remote)
    if branch:
        # Explicit refspec: never let git infer a non-branch destination.
        command.append("refs/heads/%s:refs/heads/%s" % (branch, branch))
    payload = {
        "ok": False,
        "allowed": False,
        "repo": repo,
        "head": target,
        "branch": branch or None,
        "remote": remote,
        "reviewDir": None,
        "reviewJson": None,
        "command": command,
        "dryRun": bool(getattr(args, "dry_run", False)),
        "pushed": False,
        "preflight": None,
    }
    # T243: 推前硬检查必须先于 review 门禁。preflight 非 0 时直接拒绝：不进
    # review 判定、不调用 git push。`--no-review-gate` 语义不变，两者互不替代；
    # 只有显式 `--no-preflight` 能豁免（stderr 醒目警告 + 写进推送日志）。
    if getattr(args, "no_preflight", False):
        payload["preflight"] = {
            "ok": True,
            "skipped": True,
            "exempt": True,
            "exitCode": PREFLIGHT_EXIT_OK,
            "reason": "exempted by --no-preflight",
            "failures": [],
            "commands": [],
        }
        log_path = _push_log_event(repo, payload, "preflight-exempt")
        _review_printerr("=" * 78)
        _review_printerr("WARNING: --no-preflight 已显式跳过推前硬检查"
                         "（go build / go vet / golangci-lint）。")
        _review_printerr("         本次推送不保证通过 CI；review 门禁仍然生效，"
                         "本参数不改变 --no-review-gate 的语义。")
        if log_path:
            _review_printerr("         豁免已写入推送日志：%s" % log_path)
        else:
            _review_printerr("         推送日志写入失败，豁免无法留痕（见上方错误）")
        _review_printerr("=" * 78)
    else:
        preflight_report = run_preflight(
            repo, base=getattr(args, "preflight_base", None))
        payload["preflight"] = preflight_push_summary(preflight_report)
        preflight_ok = preflight_report.get("exitCode") == PREFLIGHT_EXIT_OK
        _push_log_event(
            repo, payload, "preflight-ok" if preflight_ok else "preflight-blocked")
        if not preflight_ok:
            exit_code = int(preflight_report.get("exitCode") or PREFLIGHT_EXIT_INFRA)
            _review_printerr(
                "push: preflight 未通过（exit %d），拒绝推送（先修好再推）" % exit_code)
            if preflight_report.get("error") and not preflight_report.get("commands"):
                _review_printerr("  %s" % preflight_report["error"])
            for failure in preflight_report.get("failures") or []:
                _review_printerr("  $ %s  exit=%s%s" % (
                    failure.get("display"), failure.get("exitCode"),
                    ("  " + failure["error"]) if failure.get("error") else ""))
                for line in str(failure.get("tail") or "").splitlines():
                    _review_printerr("      | " + line)
            for record in preflight_report.get("commands") or []:
                if record.get("skipped"):
                    _review_printerr("  [skip] %s（%s）"
                                     % (record.get("display"), record.get("reason")))
            _review_printerr("  修好后重跑；确需豁免用 --no-preflight"
                             "（会打警告并写推送日志）")
            payload["error"] = "preflight 未通过（exit %d）：%s" % (
                exit_code,
                ", ".join(item.get("display") or "?"
                          for item in preflight_report.get("failures") or [])
                or preflight_report.get("error") or "?")
            if getattr(args, "json", False):
                print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
            return exit_code
    covered, artifact = local_review_coverage(repo, target)
    payload.update({
        "allowed": bool(covered),
        "reviewDir": (artifact or {}).get("dir"),
        "reviewJson": (artifact or {}).get("reviewJson"),
    })
    if not covered and not getattr(args, "no_review_gate", False):
        message = ("HEAD %s 没有 exit 0 的本地 review 产物，先跑 fleetd review"
                   "（python tools\\fleetd.py review --repo %s）" % (target, repo))
        _review_printerr("push: " + message)
        payload["error"] = message
        _push_log_event(repo, payload, "refused", reason="review-gate", error=message)
        if getattr(args, "json", False):
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 2
    if getattr(args, "dry_run", False):
        payload.update({"ok": True, "pushed": False})
        _push_log_event(repo, payload, "dry-run")
        if getattr(args, "json", False):
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        else:
            preflight_state = payload.get("preflight") or {}
            if preflight_state.get("exempt"):
                print("push: preflight 已豁免（--no-preflight，已记录到推送日志）")
            elif preflight_state.get("skipped"):
                print("push: preflight skipped（not a Go repository）")
            else:
                print("push: preflight ok（base=%s）"
                      % (preflight_state.get("base") or "?"))
            print("push: HEAD %s 已有 approve 产物：%s" % (target, payload["reviewDir"]))
            print("push: 将执行 %s（--dry-run：未执行）" % " ".join(command))
        return 0
    try:
        proc = subprocess.run(
            command, cwd=repo, capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
    except OSError as error:
        _review_printerr("push: 启动 git push 失败：%s" % error)
        payload["error"] = str(error)
        _push_log_event(repo, payload, "push-error", error=str(error))
        if getattr(args, "json", False):
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 3
    output = "\n".join(part for part in (proc.stdout, proc.stderr) if part and part.strip())
    if output:
        print(output.rstrip())
    payload.update({
        "ok": proc.returncode == 0,
        "pushed": proc.returncode == 0,
        "exitCode": proc.returncode,
    })
    _push_log_event(repo, payload,
                    "pushed" if proc.returncode == 0 else "push-failed",
                    exitCode=proc.returncode)
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    else:
        print("push: head=%s review=%s pushExit=%d"
              % (target, payload["reviewJson"] or payload["reviewDir"], proc.returncode))
    return proc.returncode


# ---------------------------------------------------------------------------
# `fleetd watch`：看板常驻循环
#
# T179 removed the old `watch` entry point while the thin wrappers
# (`fleet_watch.py`, `mr_watch.py`) already forwarded to it. This command
# restores the contract by reusing the same pieces `inbox`/`threads` use:
#   * `fleet_adapters.gitlab.facts`  — read-only MR/branch facts
#   * `fleet_events.diff_facts`      — change-only events + persisted cursors
#   * the workspace registry         — which MRs/workers to watch
#   * `threads`/`inbox` helpers      — worker binding + terminal-card guards
# One process per FLEET_HOME (watch.lock), UTF-8 log in state\fleet_watch\watch.log.
# ---------------------------------------------------------------------------

WATCH_EVENTS_FILE = "events_state.json"
WATCH_PID_FILE = "watch.pid"
WATCH_LOG_FILE = "watch.log"
WATCH_STDERR_FILE = "watch.stderr.log"
# T200: this used to be `WATCH_LOCK_FILE = "watch.lock"` here, which clobbered
# the parse-reports constant at the top of the file (also named WATCH_LOCK_FILE)
# because both are module-level assignments. Keep a distinct name so the two
# resident processes never share a lock file again.
FLEET_WATCH_LOCK_FILE = "watch.lock"
WATCH_INTERVAL_DEFAULT = 30.0
HEARTBEAT_LEDGER_FILE = "heartbeat-ledger.json"
HEARTBEAT_MINUTES_DEFAULT = 10.0
# T216: a pure tool switch is noisy while an agent runs many short commands.
# turn/start, turn/end and card field changes always push; a tool-only change
# is merged (recorded, not pushed) when the last push is younger than this.
HEARTBEAT_TOOL_MERGE_SECONDS = 300.0
# Only these card states mean "still running"; verifying/needs_decision await a
# human and must not generate periodic heartbeats.
HEARTBEAT_ACTIVE_STATUSES = frozenset({"running", "dispatched", "rework"})


def watch_dir():
    return os.path.join(FLEET_WORKSPACE, "state", "fleet_watch")


def watch_events_path():
    override = os.environ.get("FLEET_EVENTS_STATE")
    if isinstance(override, str) and override.strip() != "":
        return override.strip()
    return os.path.join(watch_dir(), WATCH_EVENTS_FILE)


def fleet_watch_lock_path():
    """`watch` 的持有者元数据文件：{"pid","startedAt","cmdline",...}。

    T200: 这里曾经叫 `watch_lock_path()`，与 parse-reports 那个同名函数互相覆盖，
    结果两个常驻进程共用 `state/fleet_watch/watch.lock` 这一个锁文件。parse-reports
    的 OS 字节锁一直压在 byte 0 上，`watch` 就永远拿到「another instance」。
    现在 parse-reports 用 `watch_lock_path()`（<FLEET_HOME>/watcher.lock），本函数
    只服务 `watch`，两者不再互踩。
    """
    return os.path.join(watch_dir(), FLEET_WATCH_LOCK_FILE)


def fleet_watch_guard_path():
    """`watch` 的真正单实例锁：OS 字节锁，进程退出/被杀即释放。

    陈旧锁的根因是「把普通文件当锁」：文件会留下来，OS 锁不会。这里把
    `watch.instance.lock` 作为唯一裁决者，`watch.lock` 只负责给人看（pid /
    startedAt / cmdline）。因此即使 `watch.lock` 里躺着死 pid，也不会挡启动。
    """
    return os.path.join(watch_dir(), "watch.instance.lock")


def fleet_watch_stop_path():
    """`watch` 自己的停机请求文件（parse-reports 仍用 <FLEET_HOME>/watcher.stop）。"""
    return os.path.join(watch_dir(), "watch.stop")


def watch_log_path():
    return os.path.join(watch_dir(), WATCH_LOG_FILE)


def watch_pid_path():
    return os.path.join(watch_dir(), WATCH_PID_FILE)


def watch_stderr_path():
    return os.path.join(watch_dir(), WATCH_STDERR_FILE)


def _ensure_utf8_streams():
    """Make console prints UTF-8 even when Windows starts us on cp936.

    The resident watch may be started by a hidden console whose default code
    page is GBK. `print()` would then raise UnicodeEncodeError on characters
    outside cp936 (e.g. emoji/rare CJK) and the exception would escape the
    loop. Reconfiguring is best-effort: a replaced stream may not support it.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        except (AttributeError, ValueError, OSError):
            pass


def _watch_stderr_log(text):
    """Append a crash traceback to watch.stderr.log (UTF-8); never raise."""
    try:
        os.makedirs(watch_dir(), exist_ok=True)
        with open(watch_stderr_path(), "a", encoding="utf-8", newline="\n") as handle:
            handle.write(str(text).rstrip("\n") + "\n")
            handle.flush()
    except Exception:  # noqa: BLE001 - crash logging must never mask the crash
        pass


def _watch_log(line):
    """Append one UTF-8 line (BOM on a fresh file) to the watch log; never raise."""
    path = watch_log_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fresh = not os.path.exists(path) or os.path.getsize(path) == 0
        with open(path, "a", encoding="utf-8-sig" if fresh else "utf-8",
                  newline="\n") as handle:
            handle.write(str(line).rstrip("\n") + "\n")
            handle.flush()
    except Exception:  # noqa: BLE001 - logging must never kill the watch loop
        pass


def _watch_cmdline():
    """This process's real command line (written into watch.lock for humans)."""
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.WinDLL("kernel32")
            kernel32.GetCommandLineW.restype = ctypes.c_wchar_p
            value = kernel32.GetCommandLineW()
            if value:
                return value
        except (OSError, AttributeError, ValueError):
            pass
    return " ".join([sys.executable] + list(sys.argv))


def _watch_pid_alive(pid):
    """True only when `pid` is a live process whose image is a Python interpreter.

    A recycled pid belonging to some other program must count as stale, otherwise
    a leftover lock could block the dashboard forever. Windows uses
    OpenProcess(QUERY_LIMITED_INFORMATION) + QueryFullProcessImageNameW through
    ctypes (os.kill(pid, 0) would TERMINATE the target on Windows).
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        return _watch_pid_alive_windows(pid)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        image = os.path.realpath("/proc/%d/exe" % pid)
    except OSError:
        return True  # no /proc: the signal check above is all we have
    return os.path.basename(image).lower().startswith("python")


def _watch_pid_alive_windows(pid):
    """Live + python image check for Windows (no global process-table scan)."""
    try:
        import ctypes
        from ctypes import wintypes
    except ImportError:  # pragma: no cover - Windows always has ctypes
        return False
    process_query_limited_information = 0x1000
    still_active = 259
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE,
                                                ctypes.POINTER(wintypes.DWORD)]
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD)]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            if code.value != still_active:
                return False  # process is gone (handle still open)
            size = wintypes.DWORD(1024)
            buffer = ctypes.create_unicode_buffer(1024)
            if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer,
                                                       ctypes.byref(size)):
                return False
            image = os.path.basename(buffer.value).lower()
            return image.startswith("python") or image in ("py.exe", "pyw.exe")
        finally:
            kernel32.CloseHandle(handle)
    except OSError:  # pragma: no cover - ctypes call failure
        return False


def _watch_lock_payload(interval):
    """The three human fields (pid/startedAt/cmdline) plus context."""
    return {
        "pid": os.getpid(),
        "startedAt": _local_iso(),
        "cmdline": _watch_cmdline(),
        "interval": interval,
        "mode": "resident",
        "tool": "fleetd watch",
        "version": 1,
    }


def _read_watch_lock(path=None):
    """Read `watch.lock`; never raise. {} means "no lock file".

    Tolerates the transitional file whose byte 0 is still pinned by the pre-T200
    `parse-reports` instance (it used this path as its OS lock): a full read
    fails, so retry from offset 1 and drop the foreign first byte.
    """
    path = path or fleet_watch_lock_path()
    raw = b""
    try:
        with open(path, "rb") as handle:
            try:
                raw = handle.read()
            except OSError:
                handle.seek(1)
                raw = b"\x00" + handle.read()
    except FileNotFoundError:
        return {}
    except OSError as error:
        return {"pid": None, "startedAt": None, "cmdline": None, "raw": "",
                "error": str(error)}
    text = raw.decode("utf-8", "replace").strip("\x00 \t\r\n")
    if text == "":
        return {}
    data = None
    try:
        data = json.loads(text)
    except ValueError:
        brace = text.find("{")
        if brace >= 0:
            try:
                data = json.loads(text[brace:])
            except ValueError:
                data = None
    if isinstance(data, dict):
        try:
            pid = int(data.get("pid")) if data.get("pid") is not None else None
        except (TypeError, ValueError):
            pid = None
        return {"pid": pid, "startedAt": data.get("startedAt"),
                "cmdline": data.get("cmdline"), "raw": text}
    # Pre-T200 format written by file_lock: "<pid> <iso timestamp>".
    match = re.match(r"^(\d+)\s+(\S+)", text)
    if match:
        return {"pid": int(match.group(1)), "startedAt": match.group(2),
                "cmdline": None, "raw": text, "legacy": True}
    return {"pid": None, "startedAt": None, "cmdline": None, "raw": text}


def _write_watch_lock(path, payload):
    """Write the holder metadata; best-effort and never raise.

    When a legacy holder still pins byte 0 (see ``_read_watch_lock``) a plain
    write fails, so truncate and write from offset 1; the reader skips that byte.
    """
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n"
    data = text.encode("utf-8")
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        return True
    except OSError:
        pass
    try:
        with open(path, "r+b") as handle:
            handle.truncate(0)
            handle.seek(1)  # byte 0 still belongs to the legacy holder
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        return True
    except OSError:
        return False


def _remove_watch_lock(path, pid):
    """Drop our own metadata on exit; leave a foreign holder's file alone."""
    holder = _read_watch_lock(path)
    if holder and holder.get("pid") not in (None, pid):
        return
    try:
        os.unlink(path)
        return
    except FileNotFoundError:
        return
    except OSError:
        pass
    try:  # transitional pinned file: emptying it is enough to look unlocked
        with open(path, "r+b") as handle:
            handle.truncate(0)
    except OSError:
        pass


def _watch_cmdline_is_dashboard(cmdline):
    """Is this command line a `fleetd watch` instance (not parse-reports --watch)?"""
    text = str(cmdline or "")
    try:
        tokens = shlex.split(text, posix=False)
    except ValueError:
        tokens = text.split()
    tokens = [token.strip("\"'").replace("\\", "/") for token in tokens]
    if not any(token.endswith("fleetd.py") for token in tokens):
        return False
    if "parse-reports" in tokens:
        return False
    return "watch" in tokens


def _watch_lock_stale_reason(holder):
    """None when there is nothing stale; else a short reason for the log line."""
    if not holder:
        return None
    pid = holder.get("pid")
    if pid is None:
        return "pid=? unreadable lock metadata"
    if not _watch_pid_alive(pid):
        return "pid=%d not alive" % pid
    if _watch_cmdline_is_dashboard(holder.get("cmdline")):
        return None  # a genuine live watch: caller must refuse, not steal
    if not holder.get("cmdline"):
        # Pre-T200 legacy metadata is a bare pid. A live pid cannot be proven
        # stale, and the old process does not hold watch.instance.lock, so
        # default to refusing instead of silently starting a second watcher.
        return None
    return "pid=%d alive but not a fleetd watch" % pid


def _watch_events_module():
    tools_dir = os.path.dirname(os.path.abspath(__file__))
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    import fleet_events
    return fleet_events


def load_watch_events():
    path = watch_events_path()
    try:
        state = _watch_events_module().load_state(path)
    except Exception:  # noqa: BLE001 - a broken cursor file means "start a baseline"
        state = {"version": 1, "objects": {}}
    if not isinstance(state, dict):
        state = {"version": 1, "objects": {}}
    state.setdefault("objects", {})
    state.setdefault("workers", {})
    state.setdefault("deploys", {})
    return state, path


def save_watch_events(state, path):
    try:
        _watch_events_module().save_state(state, path)
    except Exception as exc:  # noqa: BLE001
        return str(exc)
    return None


def _watch_specs(cfg, extra_objects):
    """(spec, workspace) pairs: explicit --object first, else every registry MR."""
    specs = []
    for spec in extra_objects or []:
        if isinstance(spec, str) and spec.strip() != "":
            specs.append((spec.strip(), None))
    if specs:
        return specs
    for ws in cfg.get("workspaces") or []:
        if not isinstance(ws, dict):
            continue
        for mr in ws.get("mrs") or []:
            if isinstance(mr, dict) and mr.get("project") and mr.get("iid"):
                specs.append(("mr=%s!%s" % (mr["project"], mr["iid"]), ws))
    return specs


def _watch_fact_events(events_state, specs):
    """Diff GitLab facts into change events; adapter errors are data, not crashes.

    Returns (events, errors, facts_items) — `facts_items` is [(spec, workspace, facts)]
    so the review-missing pass can reuse the same GitLab read instead of asking twice.
    """
    events, errors, facts_items = [], [], []
    try:
        gitlab = _adapter()
        diff_facts = _watch_events_module().diff_facts
    except Exception as exc:  # noqa: BLE001
        return [], ["adapter unavailable: %s" % exc], []
    for spec, ws in specs:
        try:
            facts = gitlab.facts(spec, repo=(ws or {}).get("path"), with_trace=False)
        except Exception as exc:  # noqa: BLE001 - offline/auth failure is reported per object
            errors.append("%s: %s" % (spec, exc))
            continue
        if not isinstance(facts, dict):
            errors.append("%s: adapter returned %s" % (spec, type(facts).__name__))
            continue
        facts_items.append((spec, ws, facts))
        try:
            events.extend(diff_facts(events_state, facts))
        except Exception as exc:  # noqa: BLE001
            errors.append("%s: diff failed: %s" % (spec, exc))
    return events, errors, facts_items


def _watch_last_activity(session_id):
    """Last event of a bound session: (ms, event_type); file mtime as a fallback."""
    try:
        path = find_session_file(session_id) if session_id else None
    except Exception:  # noqa: BLE001
        path = None
    if not path:
        return None
    events = tail_session_events(path) or []
    last_ms, last_type = None, "-"
    for event in events:
        if not isinstance(event, dict):
            continue
        stamp = event.get("time") or event.get("timestamp")
        if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
            if last_ms is None or int(stamp) >= last_ms:
                last_ms = int(stamp)
                last_type = str(event.get("type") or "-")
    if last_ms is None:
        try:
            last_ms = int(os.path.getmtime(path) * 1000)
        except OSError:
            return None
    return last_ms, last_type


def _watch_card_status(ws, cards, aliases):
    related = _workspace_cards(ws, cards, aliases)
    if not related:
        return "未绑定卡"
    return str(related[0].get("status") or "unknown")


def heartbeat_ledger_path():
    return os.path.join(watch_dir(), HEARTBEAT_LEDGER_FILE)


def load_heartbeat_ledger():
    """Persist per-worker lastPushedAt/lastState so a restart never re-pushes."""
    try:
        with open(heartbeat_ledger_path(), "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        if isinstance(data, dict) and isinstance(data.get("workers"), dict):
            data.setdefault("version", 1)
            return data
    except (OSError, ValueError):
        pass
    return {"version": 1, "workers": {}}


def save_heartbeat_ledger(ledger):
    path = heartbeat_ledger_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp-%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(ledger, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        return None
    except OSError as error:
        return str(error)


def requirements_audit_ledger_path():
    return os.path.join(watch_dir(), REQUIREMENTS_AUDIT_LEDGER_FILE)


def load_requirements_audit_ledger():
    """签名台账：watch 只在要求台账的待确认集合变化时提示一次。"""
    try:
        with open(requirements_audit_ledger_path(), "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        if isinstance(data, dict):
            data.setdefault("version", 1)
            return data
    except (OSError, ValueError):
        pass
    return {"version": 1}


def save_requirements_audit_ledger(ledger):
    path = requirements_audit_ledger_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp-%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(ledger, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        return None
    except OSError as error:
        return str(error)


def _watch_requirements_audit(args, state, errors, now):
    """Push the requirement audit at most once per distinct待确认集合（T217）。

    Reuses the heartbeat relay path (low priority queue, no interject). The
    ledger stores only the signature: unchanged → silent (this is the "每轮不
    刷屏" requirement); empty audit → clear the signature without pushing.
    """
    audit = load_requirements_audit()
    line = requirements_audit_line(audit, limit=4)
    ledger = load_requirements_audit_ledger()
    signature = requirements_audit_signature(audit)
    result = {"file": requirements_audit_ledger_path(), "signature": signature,
              "counts": audit.get("counts"), "text": "", "state": "unchanged",
              "messageId": None}
    if audit.get("error"):
        errors.append("requirements audit: %s" % audit["error"])
    if not line:
        if ledger.get("signature"):
            ledger.pop("signature", None)
            ledger.pop("lastText", None)
            ledger.pop("lastMessageId", None)
            ledger.pop("pushedAt", None)
            if not getattr(args, "dry_run", False):
                save_error = save_requirements_audit_ledger(ledger)
                if save_error:
                    errors.append("requirements audit ledger: %s" % save_error)
        result["state"] = "clear"
        return result
    if signature == ledger.get("signature"):
        return result
    text = requirements_audit_notice(audit)
    result["text"] = text
    if getattr(args, "dry_run", False):
        result["state"] = "would-push"
        return result
    target = str(getattr(args, "notify", None) or "").strip()
    if not target and isinstance(state, dict):
        commander = state.get("commanderSessionId")
        target = commander.strip() if isinstance(commander, str) else ""
    if not target:
        result["state"] = "no-target"
        return result
    # Never enqueue an alias: the relay host addresses Sessions by id, so a
    # literal "lead" would retry 180 times and dead-letter (T216 route fix).
    try:
        target = resolve_target(target, load_targets())
    except SystemExit as error:
        errors.append("requirements audit target %r: %s" % (target, error))
        result["state"] = "no-target"
        return result
    delivery = _heartbeat_notify(target, text, "requirements", errors)
    if not delivery:
        result["state"] = "enqueue-failed"
        return result
    ledger.update({"signature": signature, "pushedAt": _local_iso(now),
                   "lastText": text, "lastMessageId": delivery.get("messageId"),
                   "target": target})
    save_error = save_requirements_audit_ledger(ledger)
    if save_error:
        errors.append("requirements audit ledger: %s" % save_error)
    result.update({"state": "pushed", "messageId": delivery.get("messageId"),
                   "target": target})
    return result


# T339: heartbeat pushes are silent by default. Before this the resident watch
# sent a "变化" line on every card/turn change and a "N分钟" summary every
# `heartbeat_minutes`, so users received a message every 10 minutes even when the
# task was healthy. The policy is now explicit and configurable:
#   off        - never notify (diagnostics still go to the ledger/log)
#   dead-only  - notify only when a worker is past the dead threshold (default)
#   all        - legacy T212 behavior: state change + periodic summaries
BEAT_NOTIFY_ENV = "FLEET_BEAT_NOTIFY"
BEAT_NOTIFY_DEFAULT = "dead-only"
BEAT_NOTIFY_MODES = ("off", "dead-only", "all")
BEAT_NOTIFY_LEVELS = {
    "off": (),
    "dead-only": ("dead",),
    "all": ("stale", "dead"),
}
BEAT_NOTIFY_ALIASES = {
    "off": "off", "none": "off", "no": "off", "0": "off", "false": "off",
    "disable": "off", "disabled": "off", "mute": "off", "dnd": "off",
    "dead-only": "dead-only", "dead_only": "dead-only", "only-dead": "dead-only",
    "only_dead": "dead-only", "dead": "dead-only",
    "all": "all", "on": "all", "1": "all", "true": "all", "verbose": "all",
}


def normalize_beat_notify(value):
    """Canonical `off|dead-only|all`, or None for an absent/unknown value."""
    if isinstance(value, bool):
        return "all" if value else "off"
    if not isinstance(value, str):
        return None
    key = value.strip().lower()
    if key == "":
        return None
    return BEAT_NOTIFY_ALIASES.get(key)


def beat_notify_mode(cfg=None, args=None):
    """Resolve the heartbeat policy: CLI > FLEET_BEAT_NOTIFY > config > default.

    `cfg` is the workspace registry (`state/fleet_watch/targets.json`), whose
    top-level `beat_notify` key is the user-facing switch.
    """
    override = getattr(args, "beat_notify", None) if args is not None else None
    configured = cfg.get("beat_notify") if isinstance(cfg, dict) else None
    for candidate in (override, os.environ.get(BEAT_NOTIFY_ENV), configured):
        mode = normalize_beat_notify(candidate)
        if mode is not None:
            return mode
    return BEAT_NOTIFY_DEFAULT


def _beat_notify_arg(value):
    """argparse type for `--beat-notify` and `beat --config`."""
    mode = normalize_beat_notify(value)
    if mode is None:
        raise argparse.ArgumentTypeError("expected off|dead-only|all, got %r" % (value,))
    return mode


def set_beat_notify_config(mode):
    """Persist the policy in the workspace registry (survives watch restarts)."""
    path = workspace_registry_path()
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        raise FleetdError(
            "还没有工作区登记表 %s；先运行 `python tools/fleet_targets.py init` 生成"
            "（FLEET_WORKSPACES_FILE / FLEET_WORKSPACE 决定写到哪），再重试" % path)
    except OSError as exc:
        raise FleetdError("读不到 %s：%s" % (path, exc))
    except ValueError as exc:
        raise FleetdError("%s 不是合法 JSON：%s" % (path, exc))
    if not isinstance(data, dict):
        raise FleetdError("%s 顶层必须是对象" % path)
    data["beat_notify"] = mode
    tmp = "%s.tmp-%d" % (path, os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
    return path


def _heartbeat_minutes(ws):
    raw = ws.get("heartbeat_minutes", HEARTBEAT_MINUTES_DEFAULT)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = HEARTBEAT_MINUTES_DEFAULT
    return max(0.0, value)


def _workspace_session_id(ws, aliases):
    """Resolve the workspace's bound session id (worker alias first, then session)."""
    worker = str(ws.get("worker") or "").strip()
    if worker:
        session_id = aliases.get(worker.lower())
        if session_id:
            return str(session_id), worker
    session = str(ws.get("session") or "").strip()
    if session:
        try:
            return str(resolve_target(session, load_targets())), worker or session
        except SystemExit:
            return None, worker or session
    return None, worker


def _card_worker_session_id(card, aliases):
    """The card's bound worker session id (an alias is resolved when possible)."""
    value = str((card or {}).get("workerSessionId") or "").strip()
    if not value:
        return ""
    return str((aliases or {}).get(value.lower()) or value)


def _active_workspace_card(ws, cards, aliases, session_id=None):
    """The newest non-terminal, non-archived card bound to this workspace.

    When `session_id` is given, cards bound to a *different* worker are dropped
    first: two workspaces can share one path, and the newest card may belong to
    the other worker. Cards with no binding stay eligible.
    """
    related = _workspace_cards(ws, cards, aliases)
    if session_id:
        wanted = session_key(session_id)
        owned = [task for task in related
                 if not _card_worker_session_id(task, aliases)
                 or session_key(_card_worker_session_id(task, aliases)) == wanted]
        if owned:
            related = owned
    related = sorted(related, key=lambda task: str(
        (task or {}).get("updatedAt") or (task or {}).get("reportedAt") or ""), reverse=True)
    for task in related:
        if not isinstance(task, dict):
            continue
        if isinstance(task.get("archivedAt"), str) and task["archivedAt"] != "":
            continue
        if str(task.get("status") or "") in ("passed", "failed", "paused", "cancelled"):
            continue
        return task
    return None


def _heartbeat_card_key(card):
    return json.dumps({
        key: card.get(key) for key in
        ("id", "status", "round", "updatedAt", "note", "next_action", "acceptance", "archivedAt")
    }, ensure_ascii=False, sort_keys=True)


def _heartbeat_state_key(snapshot, card):
    """Meaningful state only: turn start/end, tool switch, card field changes.

    Deliberately excludes `lastEventMs`/`step`: including them would push on
    every assistant token/step and turn the heartbeat into a spam channel.
    """
    return json.dumps({
        "running": bool(snapshot.get("turnRunning")),
        "turn": snapshot.get("turn"),
        "tool": (snapshot.get("openTools") or [None])[0],
        "card": _heartbeat_card_key(card),
    }, ensure_ascii=False, sort_keys=True)


def _heartbeat_state_fields(state_key):
    """Parse a stored `lastState`; a legacy/corrupt value is "unknown"."""
    if not isinstance(state_key, str) or state_key == "":
        return None
    try:
        data = json.loads(state_key)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _heartbeat_change_class(prior_state, state_key):
    """Classify a heartbeat state difference (T216 throttle).

    - ``"hard"``: turn start/end or any card field changed -> push immediately;
    - ``"tool"``: only the current tool changed -> eligible for 5-minute merge;
    - ``None``: same meaningful state.
    """
    prior = _heartbeat_state_fields(prior_state)
    current = _heartbeat_state_fields(state_key)
    if prior is None or current is None:
        return "hard"  # no trustworthy baseline: one push is safer than silence
    for key in ("running", "turn", "card"):
        if prior.get(key) != current.get(key):
            return "hard"
    if prior.get("tool") != current.get("tool"):
        return "tool"
    return None



def _heartbeat_session_idle(snapshot):
    """Raw seconds since the session log's last event (None when unknown)."""
    idle = snapshot.get("idleSeconds")
    if idle is None:
        return None
    try:
        return max(0, int(idle))
    except (TypeError, ValueError):
        return None


def _heartbeat_card_activity(card):
    """The card's own newest activity timestamp (datetime), else None."""
    for field in ("updatedAt", "reportedAt"):
        stamp = parse_iso_timestamp((card or {}).get(field))
        if stamp is not None:
            return stamp
    return None


def _heartbeat_idle_seconds(snapshot, card, now):
    """Seconds since the *card's* last activity, never the session's age.

    A card can be created long after its session's last event (the alias/session
    is reused), which made a task that had just started report "空闲 7213m".
    `updatedAt`/`reportedAt` are the card's own activity markers; clamping the
    session idle to them keeps the number meaningful. None when the session log
    carried no event at all.
    """
    seconds = _heartbeat_session_idle(snapshot)
    if seconds is None:
        return None
    card_at = _heartbeat_card_activity(card)
    if card_at is None:
        return seconds
    try:
        since = int((now - card_at).total_seconds())
    except (TypeError, ValueError):
        return seconds
    return min(seconds, max(0, since))


def _heartbeat_clock(value):
    """`最后事件` 的钟点按本地时区显示（会话日志里是 UTC ISO）。"""
    stamp = parse_iso_timestamp(value)
    if stamp is None:
        text = str(value or "-")
        return text[11:19] if len(text) >= 19 else text
    return stamp.astimezone().strftime("%H:%M:%S")


def _heartbeat_duration(snapshot, card, now):
    started = parse_iso_timestamp(snapshot.get("turnStartedAt"))
    if snapshot.get("turnRunning") and started is not None:
        card_at = _heartbeat_card_activity(card)
        if card_at is not None and started < card_at:
            # The running turn predates this card: report task age, not session age.
            started = card_at
        seconds = max(0, int((now - started).total_seconds()))
        return "已跑 %dm%02ds" % (seconds // 60, seconds % 60)
    idle = _heartbeat_idle_seconds(snapshot, card, now)
    if idle is None or idle < 60:
        return "本 turn 已结束"
    raw = _heartbeat_session_idle(snapshot)
    if raw is not None and raw > idle:
        # The session's last event predates this card: say "task", not "turn".
        return "本任务 %dm 无新事件" % (idle // 60)
    return "本 turn 已结束（空闲 %dm）" % (idle // 60)


def _heartbeat_text(workspace, card, snapshot, kind, now):
    status = str(card.get("status") or "?")
    task_ids = str(card.get("id") or "?")
    tool = (snapshot.get("openTools") or [None])[0] or snapshot.get("lastTool") or "-"
    last_kind = str(snapshot.get("lastEventKind") or "-")
    clock = _heartbeat_clock(snapshot.get("lastEventAt"))
    return ("【心跳·%s】%s · %s · 状态 %s · %s · 最后事件 %s %s · 当前工具 %s"
            % (kind, workspace, task_ids, status, _heartbeat_duration(snapshot, card, now),
               last_kind, clock, tool))


def _heartbeat_dead_text(workspace, card, snapshot, idle, dead_seconds, now):
    """One actionable line for a worker past the dead threshold."""
    status = str(card.get("status") or "?")
    task_ids = str(card.get("id") or "?")
    last_kind = str(snapshot.get("lastEventKind") or "-")
    clock = _heartbeat_clock(snapshot.get("lastEventAt"))
    threshold = max(1, int(dead_seconds) // 60)
    return ("【心跳·dead】%s · %s · 状态 %s · 已 %dm 无事件（阈值 %dm，最后事件 %s %s）"
            " · 建议 `fleetd interject` 问一句或换人"
            % (workspace, task_ids, status, int(idle) // 60, threshold, last_kind, clock))


def _session_active_within(session_id, now=None, minutes=10.0):
    """Cheap liveness hint for a notify target (best-effort, never raises)."""
    if not session_id:
        return False
    now = now or _now_local()
    try:
        snapshot = session_activity(session_id, now_ms=int(now.timestamp() * 1000))
    except Exception:  # noqa: BLE001 - a missing/broken session log means "unknown"
        return False
    if not isinstance(snapshot, dict):
        return False
    if snapshot.get("turnRunning"):
        return True
    last = parse_iso_timestamp(snapshot.get("lastEventAt"))
    if last is None:
        return False
    return (now - last).total_seconds() <= max(1.0, minutes) * 60


def _relay_recent_outcomes(message_ids):
    """Latest relay-log outcome per heartbeat message id (tail read, best-effort)."""
    wanted = {str(item) for item in message_ids if item}
    outcomes = {}
    if not wanted:
        return outcomes
    try:
        size = os.path.getsize(RELAY_LOG)
        with open(RELAY_LOG, "rb") as handle:
            handle.seek(max(0, size - 300000))
            text = handle.read().decode("utf-8", "replace")
    except OSError:
        return outcomes
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        message_id = str(record.get("messageId") or "")
        if message_id in wanted:
            outcomes[message_id] = str(record.get("outcome") or "")
    return outcomes


def _audit_heartbeat_delivery(workers, now):
    """Record delivered/retry/dead for queued heartbeats.

    The ledger used to stop at "enqueued", so a line could be reported as
    "pushed" while the host never delivered it ("no live agent", stale alias,
    expired after 180 retries). Reading the host's relay-log tail turns that
    into an explicit, logged outcome on the next cycle.
    """
    pending = {
        key: worker.get("lastMessageId")
        for key, worker in workers.items()
        if isinstance(worker, dict) and worker.get("lastMessageId")
    }
    if not pending:
        return False
    outcomes = _relay_recent_outcomes(pending.values())
    changed = False
    for key, message_id in pending.items():
        outcome = outcomes.get(str(message_id))
        if not outcome:
            continue
        worker = workers.get(key)
        if not isinstance(worker, dict):
            continue
        # "retry 12/180: ..." changes on every host attempt; log the transition
        # (queued -> retry -> delivered/dead) instead of one line per retry.
        kind = "retry" if outcome.startswith("retry") else outcome
        changed = changed or worker.get("lastOutcome") != outcome
        worker["lastOutcome"] = outcome
        worker["lastOutcomeAt"] = _local_iso(now)
        if worker.get("lastOutcomeKind") == kind:
            continue
        worker["lastOutcomeKind"] = kind
        if kind.startswith("delivered"):
            _watch_log("heartbeat delivered workspace=%s id=%s outcome=%s"
                       % (worker.get("workspace"), message_id, outcome))
        elif "dead" in kind or "expired" in kind:
            _watch_log("warn: heartbeat dead-letter workspace=%s id=%s outcome=%s"
                       % (worker.get("workspace"), message_id, outcome))
        else:
            _watch_log("warn: heartbeat not delivered yet workspace=%s id=%s outcome=%s"
                       " (host keeps retrying)" % (worker.get("workspace"), message_id, outcome))
    return changed


def _heartbeat_target(ws, args, state, now=None):
    """Per-workspace notify, else --notify, else the pinned commander.

    A configured alias can go stale (the old lead session). If it resolves to a
    session that has not been active for a while and the commander session is
    different, fall back to the commander and log why; otherwise every retry
    would keep talking to a dead session.
    """
    candidate = str(ws.get("notify") or "").strip()
    if candidate == "":
        candidate = str(getattr(args, "notify", None) or "").strip()
    target = None
    if candidate:
        try:
            target = resolve_target(candidate, load_targets())
        except SystemExit:
            target = None
    commander = state.get("commanderSessionId") if isinstance(state, dict) else None
    commander = commander.strip() if isinstance(commander, str) else None
    if target and commander and target != commander and not _session_active_within(target, now):
        _watch_log("heartbeat target %s inactive; falling back to commander %s"
                   % (target, commander))
        target = commander
    if target:
        return target
    if commander:
        return commander
    try:
        return resolve_target("lead", load_targets())
    except SystemExit:
        return None


def _heartbeat_notify(session_id, text, workspace, errors):
    message_id = "fleet-heartbeat-%s-%s" % (
        re.sub(r"[^A-Za-z0-9_.-]", "-", str(workspace))[:24], uuid.uuid4().hex[:8])
    try:
        enqueue_relay_notice(session_id, text, message_id, {
            "source": "fleet-heartbeat", "kind": "heartbeat", "workspace": str(workspace),
        })
        _watch_log("heartbeat queued workspace=%s target=%s id=%s chars=%d"
                   % (workspace, session_id, message_id, len(text)))
        return {"sessionId": session_id, "messageId": message_id, "chars": len(text)}
    except Exception as error:  # noqa: BLE001 - a failed push is retried, never fatal
        errors.append("heartbeat %s not queued: %s" % (workspace, error))
        _watch_log("warn: heartbeat not queued workspace=%s target=%s error=%s: %s"
                   " (retry next cycle)"
                   % (workspace, session_id, type(error).__name__, error))
        return None


def _watch_heartbeats(cfg, cards, aliases, state, args, now, errors):
    """Per-workspace heartbeat pushes, gated by `beat_notify` (T212/T339).

    ``dead-only`` (default): no change/periodic pushes at all; one line per idle
    epoch when a worker is past the dead threshold.
    ``off``: never push; diagnostics stay in the heartbeat ledger and logs.
    ``all``: legacy behavior (state change + one summary per `heartbeat_minutes`).
    """
    ledger = load_heartbeat_ledger()
    workers = ledger.setdefault("workers", {})
    pushed, skipped = [], []
    changed_ledger = False
    mode = beat_notify_mode(cfg, args)
    _stale, dead = beat_thresholds(args)
    if _audit_heartbeat_delivery(workers, now):
        changed_ledger = True
    for ws in cfg.get("workspaces") or []:
        if not isinstance(ws, dict):
            continue
        name = str(ws.get("name") or ws.get("path") or "workspace")
        minutes = _heartbeat_minutes(ws)
        if minutes <= 0:
            skipped.append({"workspace": name, "reason": "heartbeat disabled"})
            continue
        session_id, worker = _workspace_session_id(ws, aliases)
        if not session_id:
            skipped.append({"workspace": name, "reason": "no bound session"})
            continue
        card = _active_workspace_card(ws, cards, aliases, session_id)
        if card is None:
            skipped.append({"workspace": name, "reason": "no non-terminal card"})
            continue
        status = str(card.get("status") or "")
        bound = str(card.get("workerSessionId") or "").strip()
        bound_id = aliases.get(bound.lower()) or bound
        if bound and session_key(bound_id) != session_key(session_id):
            # Paths can be shared by two workspaces; a card bound to another
            # worker used to be attributed here ("内容审查单 t208 · T339").
            skipped.append({"workspace": name,
                            "reason": "card %s is bound to another worker"
                                      % str(card.get("id") or "?")})
            continue
        snapshot = session_activity(session_id, now_ms=int(now.timestamp() * 1000))
        if not (snapshot.get("turnRunning") or status in HEARTBEAT_ACTIVE_STATUSES):
            skipped.append({"workspace": name, "reason": "not running"})
            continue
        key = "%s|%s" % (name, session_id)
        prior = workers.get(key) if isinstance(workers.get(key), dict) else {}
        idle = _heartbeat_idle_seconds(snapshot, card, now)
        if mode == "off":
            skipped.append({"workspace": name, "reason": "beat_notify=off"})
            continue
        if mode == "dead-only":
            if idle is None or int(idle) <= dead:
                skipped.append({"workspace": name,
                                "reason": "not dead (idle %s)"
                                          % ("?" if idle is None else "%ds" % int(idle))})
                continue
            # Dedupe on both signals: the session's last event and the card's own
            # normalized activity time (updatedAt or reportedAt). Either one moving
            # re-arms the notification for the next dead episode.
            card_at = _heartbeat_card_activity(card)
            epoch = "%s|%s" % (snapshot.get("lastEventMs"),
                               card_at.isoformat() if card_at is not None else "")
            if prior.get("lastDeadEpoch") == epoch and prior.get("lastDeadAt"):
                skipped.append({"workspace": name, "reason": "dead already notified"})
                continue
            kind = "dead"
            text = _heartbeat_dead_text(name, card, snapshot, idle, dead, now)
            dead_epoch = epoch
        else:
            state_key = _heartbeat_state_key(snapshot, card)
            change = _heartbeat_change_class(prior.get("lastState"), state_key)
            kind = None
            if change == "hard":
                # turn/start, turn/end or a card field change: always push.
                kind = "变化"
            elif change == "tool":
                last = parse_iso_timestamp(prior.get("lastPushedAt"))
                if last is not None and (now - last).total_seconds() < HEARTBEAT_TOOL_MERGE_SECONDS:
                    # Merge: remember the new tool so the next cycle is quiet and
                    # the next periodic summary carries it, but do not push now.
                    merged = dict(prior)
                    merged["lastState"] = state_key
                    merged["lastMergedAt"] = _local_iso(now)
                    merged["lastMergedTool"] = (_heartbeat_state_fields(state_key) or {}).get("tool")
                    workers[key] = merged
                    changed_ledger = True
                    skipped.append({"workspace": name,
                                    "reason": "tool switch merged (<%dmin)"
                                              % int(HEARTBEAT_TOOL_MERGE_SECONDS // 60)})
                    continue
                kind = "变化"
            elif prior.get("lastPushedAt"):
                last = parse_iso_timestamp(prior.get("lastPushedAt"))
                if last is not None and (now - last).total_seconds() >= minutes * 60:
                    kind = "%g分钟" % minutes
            if kind is None:
                skipped.append({"workspace": name, "reason": "unchanged, not due"})
                continue
            text = _heartbeat_text(name, card, snapshot, kind, now)
        if getattr(args, "dry_run", False):
            pushed.append({"workspace": name, "kind": kind, "text": text,
                           "dryRun": True, "messageId": None})
            continue
        target = _heartbeat_target(ws, args, state, now)
        if not target:
            errors.append("heartbeat %s: no notify target" % name)
            skipped.append({"workspace": name, "reason": "no notify target"})
            continue
        delivery = _heartbeat_notify(target, text, name, errors)
        if not delivery:
            skipped.append({"workspace": name, "reason": "relay enqueue failed"})
            continue
        entry = {
            "workspace": name, "worker": worker, "sessionId": session_id,
            "lastState": _heartbeat_state_key(snapshot, card),
            "lastPushedAt": _local_iso(now),
            "lastEventAt": snapshot.get("lastEventAt"),
            "lastEventKind": snapshot.get("lastEventKind"),
            "cardStatus": status, "cardId": card.get("id"),
            "turnStartedAt": snapshot.get("turnStartedAt"),
            "lastKind": kind, "lastMessageId": delivery.get("messageId"),
            "lastTarget": target, "lastOutcome": "queued",
        }
        if mode == "dead-only":
            entry["lastDeadEpoch"] = dead_epoch
            entry["lastDeadAt"] = _local_iso(now)
        workers[key] = entry
        changed_ledger = True
        pushed.append({"workspace": name, "kind": kind, "text": text,
                       "messageId": delivery.get("messageId"),
                       "target": target})
    save_error = None
    if changed_ledger and not getattr(args, "dry_run", False):
        save_error = save_heartbeat_ledger(ledger)
        if save_error:
            errors.append("heartbeat ledger: %s" % save_error)
    return {"pushed": pushed, "skipped": skipped, "ledger": heartbeat_ledger_path(),
            "mode": mode, "saveError": save_error}


def _watch_worker_events(events_state, cfg, cards, aliases, now, stale_minutes):
    """Silent-worker events with the T180 guards (unbound alias / terminal cards)."""
    events, unbound = [], []
    workers = events_state.setdefault("workers", {})
    for ws in cfg.get("workspaces") or []:
        if not isinstance(ws, dict):
            continue
        worker = str(ws.get("worker") or "").strip()
        name = str(ws.get("name") or ws.get("path") or "workspace")
        bound, issue = _worker_binding(worker, aliases)
        if not bound:
            unbound.append({"workspace": name, "worker": worker or None, "issue": issue})
            continue
        if _cards_all_terminal(_workspace_cards(ws, cards, aliases)):
            continue
        activity = _watch_last_activity(aliases.get(worker.lower()))
        if activity is None:
            continue
        last_ms, last_type = activity
        age = (now.timestamp() * 1000 - last_ms) / 60000.0
        if age < stale_minutes:
            workers[worker] = {"lastMs": last_ms, "seenAt": _local_iso(now)}
            continue
        previous = workers.get(worker) or {}
        if previous.get("lastMs") == last_ms:
            continue  # already reported for this idle epoch
        workers[worker] = {"lastMs": last_ms, "reportedAt": _local_iso(now),
                           "ageMinutes": round(age, 1)}
        try:
            event = _watch_events_module().worker_event(
                "worker:%s" % worker, worker, True, age, last_type,
                datetime.datetime.fromtimestamp(last_ms / 1000.0).strftime("%H:%M:%S"),
                _watch_card_status(ws, cards, aliases))
        except Exception:  # noqa: BLE001 - fall back to a plain event shape
            event = {"object": "worker:%s" % worker, "kind": "worker", "from": None,
                     "to": "stalled", "head": "-", "at": _local_iso(now),
                     "evidence": "%s %.0f 分钟无事件" % (worker, age)}
        if event:
            events.append(event)
    return events, unbound


def _watch_deploy_events(events_state, cfg, first_run):
    """A successful deploy job is one event, deduped by pipeline id."""
    events = []
    deploys = events_state.setdefault("deploys", {})
    baseline = first_run or not deploys  # first sighting builds the baseline
    for ws in cfg.get("workspaces") or []:
        if not isinstance(ws, dict):
            continue
        try:
            deploy = _deploy_facts(ws)
        except Exception:  # noqa: BLE001 - deploy probing is best-effort
            continue
        if not deploy or deploy.get("error"):
            continue
        key = "%s#%s" % (deploy.get("object"), deploy.get("pipeline"))
        if key in deploys:
            continue
        deploys[key] = {"at": _local_iso(), "url": deploy.get("url")}
        if baseline:
            continue  # baseline, not news
        events.append({
            "object": deploy.get("object") or "deploy:?",
            "kind": "deploy", "from": None, "to": "success", "head": "",
            "at": _local_iso(),
            "evidence": "部署流水线 %s 成功（%s）" % (
                deploy.get("pipeline"),
                "、".join("%s=%s" % (job.get("name"), job.get("status"))
                         for job in deploy.get("jobs") or [])),
        })
    return events


def _watch_review_missing_events(events_state, facts_items):
    """One `review-missing` event per MR head that has no local approve artifact.

    Coverage rule: `<git-common-dir>/local-review/*/review.json` with
    `target.head_sha == <MR head>` and `recommendation == approve`. A rejection
    (request_changes) does NOT count — an unapproved head stays unreviewed.
    Deduped by object+head so a resident watch does not re-nag every cycle.
    """
    events = []
    seen = events_state.setdefault("reviewMissing", {})
    for spec, ws, facts in facts_items:
        if not isinstance(facts, dict) or facts.get("error"):
            continue
        # 本地 review 默认开启；仅当工作区显式设置 review_gate=false 时才跳过。
        if (ws or {}).get("review_gate", True) is False:
            continue
        repo = (ws or {}).get("path")
        head = str(facts.get("remote_head") or facts.get("local_head") or "").strip()
        key = str(facts.get("object") or spec)
        if not repo or not head:
            continue
        covered, artifact = local_review_coverage(repo, head)
        previous = seen.get(key) if isinstance(seen.get(key), dict) else {}
        if covered:
            seen[key] = {"head": head, "covered": True, "artifact": artifact.get("dir"),
                         "at": _local_iso()}
            continue
        if previous.get("head") == head and previous.get("covered") is False:
            continue
        seen[key] = {"head": head, "covered": False, "at": _local_iso()}
        events.append({
            "object": key, "kind": "review-missing", "from": None, "to": "unreviewed",
            "head": head[:8], "at": _local_iso(),
            "evidence": "该提交未经本地 review（%s 下没有 head %s 的 approve 产物）"
                        % (os.path.join(review_git_common_dir(repo), "local-review"), head[:8]),
        })
    return events


def _watch_notify(events, target, errors=None):
    errors = errors if errors is not None else []
    try:
        module = _watch_events_module()
        lines = [module.event_line(event) for event in events[:10]]
    except Exception:  # noqa: BLE001
        lines = [str(event) for event in events[:10]]
    if len(events) > 10:
        lines.append("… 还有 %d 条事件" % (len(events) - 10))
    text = "\n".join(lines)
    try:
        session_id = resolve_target(target, load_targets())
    except SystemExit as error:
        errors.append("notify target %r: %s" % (target, error))
        return None
    message_id = "fleet-watch-%d" % int(time.time() * 1000)
    try:
        enqueue_relay_notice(session_id, text, message_id,
                             {"source": "fleetd-watch", "kind": "watch-events"})
    except OSError as error:
        errors.append("notify %s not queued: %s" % (target, error))
        return None
    return {"sessionId": session_id, "messageId": message_id, "chars": len(text)}


def watch_cycle(args, cycle=1, now=None):
    """One read-only pass: facts -> events, worker silence, deploy news, heartbeats."""
    now = now or _now_local()
    cfg = _workspaces_config()
    errors = []
    try:
        state = _decode_state(_read_state_bytes())
    except (FleetdError, OSError) as exc:
        state = {}
        errors.append("state: %s" % exc)
    cards = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    aliases = _alias_table()
    stale_minutes = float(getattr(args, "stale_minutes", None) or cfg.get("stale_minutes") or 20)
    events_state, events_path = load_watch_events()
    first_run = not events_state.get("objects") and not events_state.get("workers")
    fact_events, fact_errors, facts_items = _watch_fact_events(
        events_state, _watch_specs(cfg, getattr(args, "object", None)))
    review_events = _watch_review_missing_events(events_state, facts_items)
    worker_events, unbound = _watch_worker_events(
        events_state, cfg, cards, aliases, now, stale_minutes)
    deploy_events = _watch_deploy_events(events_state, cfg, first_run)
    events = fact_events + review_events + worker_events + deploy_events
    errors.extend(fact_errors)
    heartbeats = _watch_heartbeats(cfg, cards, aliases, state, args, now, errors)
    requirements = _watch_requirements_audit(args, state, errors, now)
    notified = None
    notify_requested = bool(events and getattr(args, "notify", None)
                            and not getattr(args, "dry_run", False))
    if notify_requested:
        notified = _watch_notify(events, args.notify, errors)
    # Only advance the event cursors when the notification actually landed.
    # A failed relay write must leave the events pending so the next cycle
    # re-emits them instead of silently losing the wake-up.
    if notify_requested and notified is None:
        errors.append("watch notify failed; event cursors not advanced (retry next cycle)")
    else:
        save_error = save_watch_events(events_state, events_path)
        if save_error:
            errors.append("events state: %s" % save_error)
    return {
        "ok": True,
        "cycle": cycle,
        "at": _local_iso(now),
        "workspaces": len(cfg.get("workspaces") or []),
        "facts": len(fact_events),
        "reviews": len(review_events),
        "workers": len(worker_events),
        "deploys": len(deploy_events),
        "events": events,
        "unboundWorkers": unbound,
        "errors": errors,
        "notified": notified,
        "heartbeats": heartbeats,
        "requirements": requirements,
        "routeIssues": commander_route_issues(state, load_targets()),
        "eventsState": events_path,
    }


def _print_watch(payload, args):
    stamp = str(payload["at"])[11:19]
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=True, indent=2, default=str))
        return
    notified = payload.get("notified") or {}
    print("[%s] watch #%d workspaces=%d events=%d reviews=%d%s"
          % (stamp, payload["cycle"], payload["workspaces"], len(payload["events"]),
             payload.get("reviews", 0),
             (" notified=%s" % notified.get("messageId")) if notified else ""), flush=True)
    try:
        module = _watch_events_module()
        for event in payload["events"]:
            print("  " + module.event_line(event), flush=True)
    except Exception:  # noqa: BLE001
        for event in payload["events"]:
            print("  %s" % event, flush=True)
    for item in payload.get("unboundWorkers") or []:
        print("  · worker 未绑定：%s（%s）" % (item.get("workspace"), item.get("issue")))
    for hb in (payload.get("heartbeats") or {}).get("pushed") or []:
        print("  ⏱ %s" % hb.get("text"), flush=True)
    req = payload.get("requirements") or {}
    if req.get("state") in ("pushed", "would-push"):
        print("  · %s" % req.get("text"), flush=True)
    for error in payload.get("errors") or []:
        print("  warn: %s" % error, file=sys.stderr, flush=True)


def _watch_busy_holder():
    """Holder metadata from `watch.lock` (brief retry: the winner writes it late)."""
    holder = {}
    for _ in range(10):
        holder = _read_watch_lock()
        if holder.get("pid"):
            return holder
        time.sleep(0.15)
    return holder


def _watch_busy_message(holder):
    pid = holder.get("pid")
    started = holder.get("startedAt") or "?"
    cmdline = holder.get("cmdline") or holder.get("raw") or "?"
    return ("watch: 已有实例 pid=%s 正在运行（startedAt=%s, cmdline=%s），"
            "本次拒绝启动；如需重启先停掉它。"
            % (pid if pid else "?", started, cmdline))


def command_watch(args):
    """`fleetd watch [--once] [--interval N] [--json] [--notify lead]`."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    once = bool(getattr(args, "once", False))
    interval = max(5.0, float(getattr(args, "interval", WATCH_INTERVAL_DEFAULT)))
    if once:
        payload = watch_cycle(args, 1)
        _print_watch(payload, args)
        return 0
    # Single instance is enforced by an OS byte lock that dies with the process.
    # The file lock cannot go stale, so a leftover `watch.lock` (metadata only)
    # never blocks a start; the metadata is checked below and broken when dead.
    guard = file_lock(fleet_watch_guard_path(), timeout=1.0)
    try:
        guard.__enter__()
    except FleetdError:
        holder = _watch_busy_holder()
        message = _watch_busy_message(holder)
        print(message, file=sys.stderr, flush=True)
        _watch_log(message)
        return 3
    try:
        return _resident_watch(args, interval)
    finally:
        try:
            guard.__exit__(None, None, None)
        except OSError:
            pass


def _watch_console(text, stream=None):
    """Best-effort console print; a closed/hidden console must never kill the loop."""
    try:
        print(text, file=stream or sys.stdout, flush=True)
    except Exception:  # noqa: BLE001 - print is diagnostics, not control flow
        pass


def _record_watch_crash(cycle, error):
    """Persist one crash (traceback -> watch.stderr.log, line -> watch.log).

    Never raises: this runs inside an ``except`` handler and a failing logger
    must not turn a recoverable cycle error into a silent daemon exit.
    """
    stamp = _local_iso()
    try:
        detail = traceback.format_exc()
    except Exception:  # noqa: BLE001 - format_exc itself never raises in practice
        detail = "%s: %s" % (type(error).__name__, error)
    _watch_stderr_log("[%s] watch cycle #%d crashed\n%s" % (stamp, cycle, detail))
    _watch_log("[%s] cycle #%d error: %s: %s (retrying)"
               % (stamp[11:19], cycle, type(error).__name__, error))
    _watch_console("[%s] watch cycle #%d error: %s: %s (retrying)"
                   % (stamp[11:19], cycle, type(error).__name__, error),
                   stream=sys.stderr)


def _watch_cycle_guarded(args, cycle):
    """Run one cycle; never let a cycle kill the resident loop.

    The previous loop caught only ``FleetdError``/``OSError`` around
    ``watch_cycle`` and printed *outside* that try. A UnicodeEncodeError from a
    hidden cp936 console, a TypeError from a malformed state file, or a broken
    stdout pipe could therefore escape the loop and terminate the daemon with
    no Python cleanup (no "watch stop" line). ``SystemExit`` is included on
    purpose: an argparse/``sys.exit`` inside a helper must end that one cycle,
    not the resident daemon. Every exception now goes to ``watch.stderr.log``
    with a traceback plus one watch.log line, and the loop continues.
    """
    try:
        payload = watch_cycle(args, cycle)
        _print_watch(payload, args)
        return payload
    except KeyboardInterrupt:
        raise
    except (SystemExit, Exception) as error:  # noqa: BLE001 - resident loop survives any cycle
        _record_watch_crash(cycle, error)
        return None


def _resident_watch(args, interval):
    _ensure_utf8_streams()
    os.makedirs(watch_dir(), exist_ok=True)
    # One-shot stop file: consume a leftover request before starting, otherwise a
    # new instance would exit on its first loop check and look successfully up
    # while running zero cycles (T200 review P3).
    if os.path.exists(fleet_watch_stop_path()):
        try:
            os.unlink(fleet_watch_stop_path())
            _watch_log("removed stale watch.stop before start")
        except OSError:
            pass
    lock_path = fleet_watch_lock_path()
    # `watch.instance.lock` (OS guard) is the ONLY admission decision: reaching
    # here means no live watch holds it. `watch.lock`'s pid/cmdline is diagnosis
    # only and must never block a start (a recycled pid used to cause exit 3, and
    # legacy metadata has no cmdline so it cannot identify a pre-T200 instance).
    holder = _read_watch_lock(lock_path)
    pid = holder.get("pid")
    if pid:
        stale_reason = _watch_lock_stale_reason(holder)
        if stale_reason:
            line = "break stale lock (%s)" % stale_reason
            _watch_console("watch: " + line)
            _watch_log(line)
            if holder.get("legacy"):
                hint = ("legacy watch.lock has no cmdline；若 pid 是 pre-T200 的旧 watch，"
                        "请先停掉它（新实例只认 %s）"
                        % os.path.basename(fleet_watch_guard_path()))
                _watch_console("watch: hint: " + hint)
                _watch_log("hint: " + hint)
        else:
            legacy_holder = bool(holder.get("legacy")) or not holder.get("cmdline")
            if legacy_holder and not getattr(args, "force", False):
                message = ("watch: 检测到活着的 legacy watch.lock pid=%s（无 cmdline，可能是 pre-T200 实例）；"
                           "无法证明它已停，默认拒绝启动。先手动停掉旧进程，或用 --force 确认接管"
                           % pid)
                _watch_console(message)
                _watch_log(message)
                return 3
            warn = ("live-looking metadata pid=%s does not hold %s；按 guard 裁决接管。"
                    "若这是 pre-T200 的旧 watch，请先手动停掉它"
                    % (pid, os.path.basename(fleet_watch_guard_path())))
            _watch_console("watch: warning: " + warn)
            _watch_log("warn: " + warn)
    if not _write_watch_lock(lock_path, _watch_lock_payload(interval)):
        _watch_log("warn: could not write watch.lock metadata at %s" % lock_path)
    pid_path = watch_pid_path()
    try:
        with open(pid_path, "w", encoding="utf-8") as handle:
            handle.write(str(os.getpid()))
    except OSError:
        pass
    started = _local_iso()
    _watch_console("watch: pid=%d interval=%.1fs lock=%s log=%s stop=%s"
                   % (os.getpid(), interval, lock_path, watch_log_path(),
                      fleet_watch_stop_path()))
    _watch_log("watch start pid=%d interval=%.1fs notify=%s beatNotify=%s at %s"
               % (os.getpid(), interval, getattr(args, "notify", None),
                  beat_notify_mode(_workspaces_config(), args), started))
    # T216: a drifted lead/commander alias makes heartbeats target a dead
    # session. Surface it once at startup instead of rediscovering it silently.
    try:
        route_issues = commander_route_issues(_decode_state(_read_state_bytes()),
                                              load_targets())
    except (FleetdError, OSError) as error:
        route_issues = ["state.json unreadable: %s" % error]
    for issue in route_issues:
        _watch_log("warn: commander route drift: %s" % issue)
    cycle = 0
    try:
        while True:
            try:
                if os.path.exists(fleet_watch_stop_path()):
                    _watch_console("watch: stop request seen")
                    try:
                        os.unlink(fleet_watch_stop_path())
                    except OSError:
                        pass
                    _watch_log("watch stop request consumed at %s" % _local_iso())
                    break
                cycle += 1
                payload = _watch_cycle_guarded(args, cycle)
                if payload is None:
                    time.sleep(max(5.0, interval))
                    continue
                _watch_log("[%s] cycle #%d events=%d workspaces=%d errors=%d"
                           % (str(payload["at"])[11:19], cycle, len(payload["events"]),
                              payload["workspaces"], len(payload["errors"])))
                time.sleep(max(5.0, interval))
            except KeyboardInterrupt:
                raise
            except (SystemExit, Exception) as error:  # noqa: BLE001 - loop bookkeeping is not fatal
                _record_watch_crash(cycle, error)
                time.sleep(max(5.0, interval))
    except KeyboardInterrupt:
        _watch_console("watch: stopped")
    finally:
        try:
            _remove_watch_lock(lock_path, os.getpid())
        except Exception:  # noqa: BLE001 - cleanup must not hide the stop log
            pass
        try:
            os.unlink(pid_path)
        except OSError:
            pass
        _watch_log("watch stop pid=%d cycles=%d at %s" % (os.getpid(), cycle, _local_iso()))
    return 0


def main():
    parser = argparse.ArgumentParser(description="Fleet sidecar CLI")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("status", help="one line per tracked conversation").set_defaults(func=command_status)
    send = sub.add_parser(
        "send",
        help="deliver a message: native DSH steer into the running turn, relay queue as fallback",
    )
    send.add_argument("target")
    # `--queue` must be parsed even when it follows the text (the old
    # argparse.REMAINDER swallowed it into the message). Text starting with `-`
    # still works after a bare `--`.
    send.add_argument("text", nargs="*")
    send.add_argument(
        "--queue",
        action="store_true",
        help="skip steer and always use the legacy relay queue (delivered on the next turn)",
    )
    send.add_argument(
        "-f",
        "--file",
        help="read the message body from a UTF-8 file; use this for long text or text "
             "containing tokens that argparse would treat as options (for example a "
             "line starting with '-')",
    )
    send.set_defaults(func=command_send)
    log = sub.add_parser("log", help="tail the relay log")
    log.add_argument("-n", "--lines", type=int, default=20)
    log.set_defaults(func=command_log)
    targets = sub.add_parser("targets", help="print the alias table, or --check the commander route")
    targets.add_argument("--check", action="store_true",
                         help="verify lead/commander aliases match state.commanderSessionId (exit 2 on drift)")
    targets.add_argument("--json", action="store_true", help="machine-readable output with --check")
    targets.add_argument("--titles", action="store_true",
                         help="add a human-readable title column (card title > DSH GUI title); "
                              "the alias stays as the internal id")
    targets.set_defaults(func=command_targets)
    reg = sub.add_parser("register", help="register an existing session id under an alias")
    reg.add_argument("alias")
    reg.add_argument("session_id")
    reg.add_argument("--force", action="store_true", help="move the alias / rename an already registered session")
    reg.set_defaults(func=command_register)
    spawn = sub.add_parser(
        "spawn",
        help="create a new DSH session, register it under an alias, and deliver the first prompt",
    )
    spawn.add_argument("alias")
    spawn.add_argument("--cwd", required=True, help="working directory of the new session")
    spawn.add_argument(
        "--title",
        default=None,
        help="session title shown in the GUI. Required, and must be human-readable Chinese: "
             "the alias is only an internal id (omitting it is a usage error with a "
             "suggested title)",
    )
    spawn.add_argument("--prompt", help="first task prompt (use --prompt-file for long task books)")
    spawn.add_argument("--prompt-file", dest="prompt_file", help="read the first task prompt from this UTF-8 file")
    spawn.add_argument(
        "--cwd-guard",
        dest="cwd_guard",
        action="store_true",
        default=True,
        help="require --cwd to equal the first path on the task book's 【工作区】 line "
             "(default: on; T368)",
    )
    spawn.add_argument(
        "--no-cwd-guard",
        dest="cwd_guard",
        action="store_false",
        help="disable the task-book 【工作区】 match (troubleshooting only; "
             "--cwd must still exist and be a directory)",
    )
    spawn.add_argument(
        "--allow-rules-repo",
        dest="allow_rules_repo",
        action="store_true",
        help="explicitly allow the rules repo as --cwd; only for tasks that modify "
             "the issue-to-merge repo itself (hard gate rejects it by default)",
    )
    spawn.add_argument(
        "--reuse-session-id",
        dest="reuse_session_id",
        help="retry with the same reserved session id (create/prompt are idempotent for it)",
    )
    spawn.add_argument("--request-id", dest="request_id", help=argparse.SUPPRESS)
    spawn.add_argument(
        "--task",
        help="task id for the injected report clause AND the card: a successful spawn creates/updates "
             "that card with workerSessionId + status=running. Only --task or an alias that is itself "
             "a task id (spawn t169) binds a card; a title mention only feeds the clause",
    )
    spawn.add_argument(
        "--no-report-clause",
        dest="no_report_clause",
        action="store_true",
        help="do not prepend the mandatory `python tools/fleetd.py report ...` clause",
    )
    spawn.add_argument("--timeout", type=float, default=180.0, help="seconds to wait for the host result (default 180)")
    spawn.add_argument(
        "--address-timeout",
        dest="address_timeout",
        type=float,
        default=60.0,
        help="seconds to wait until the session log becomes addressable (default 60)",
    )
    spawn.add_argument("--poll", type=float, default=0.3, help=argparse.SUPPRESS)
    spawn.add_argument("--force", action="store_true", help="move an existing alias / rename an already registered session")
    spawn.add_argument("--dry-run", dest="dry_run", action="store_true", help="print the request without writing the queue")
    spawn.add_argument("--json", action="store_true", help="machine-readable output")
    spawn.set_defaults(func=command_spawn)
    report = sub.add_parser(
        "report",
        help="upsert one task card from explicit fields (replaces the markdown report block)",
    )
    report.add_argument("--task", help="task id, e.g. T07 (normalized to upper case)")
    report.add_argument("--status", help="running/verifying/passed/failed/paused/rework/needs_decision (Chinese accepted)")
    report.add_argument("--acceptance", metavar="N/M", help="N passed of M total -> {passed:N, failed:M-N}")
    report.add_argument("--note", help="free-form note (<=2000 chars) stored on the card")
    report.add_argument("--evidence", action="append", metavar="PATH",
                        help="evidence path (repeatable, de-duplicated, max 20)")
    report.add_argument("--title", help="card title (a new card defaults to its id)")
    report.add_argument("--worker",
                        help="worker alias (targets.json) or session id; pass \"\" to unbind")
    report.add_argument("--round", dest="round_number", metavar="N", help="positive round number")
    report.add_argument("--reporter",
                        help="reporting session id (default: $DSH_SESSION_ID, else "
                             "state.commanderSessionId)")
    report.add_argument("--force", action="store_true",
                        help="allow reviving a terminal card (passed/failed/paused) into running/verifying")
    report.add_argument("--strict-evidence", dest="strict_evidence", action="store_true",
                        help="reject a missing --evidence path instead of warning")
    report.add_argument("--dry-run", dest="dry_run", action="store_true",
                        help="print the would-be task and diff without writing state.json")
    report.add_argument("--workspace", help="工作区路径或简称（卡片按工作区分组用）")
    report.add_argument("--waiting-on", dest="waiting_on", metavar="user|dev|prod|none",
                        help="在等谁：user 用户 / dev dev(beta) 环境 / prod 生产 / none 无（默认）")
    report.add_argument("--json", action="store_true", help="machine-readable output")
    report.add_argument("--object", action="append", metavar="KIND=VALUE",
                        help="bind an external object to the card: mr=<project>!<iid> | branch=<name> "
                             "| head=<sha> | worker=<alias> (repeatable)")
    report.add_argument("--owner", metavar="ALIAS",
                        help="alias that owns the next step (targets.json); the card contract requires it")
    report.add_argument("--next-action", dest="next_action", metavar="TEXT",
                        help="one line: what happens next / who moves (the card contract requires it)")
    report.add_argument("--strict", action="store_true",
                        help="refuse the write when the resulting card lacks owner or next_action")
    report.set_defaults(func=command_report)
    backfill = sub.add_parser(
        "backfill-worker",
        help="fill empty workerSessionId on cards by matching their title to targets.json aliases "
             "(dry-run by default; never overwrites an existing binding)",
    )
    backfill.add_argument("--apply", action="store_true",
                          help="write state.json; without it only the plan is printed")
    backfill.add_argument("--json", action="store_true", help="machine-readable output")
    backfill.set_defaults(func=command_backfill_worker)
    archive = sub.add_parser(
        "archive",
        help="archive one task card (or --restore it) without deleting it",
    )
    archive.add_argument("--task", required=True, help="task id, e.g. T07")
    archive.add_argument("--restore", action="store_true",
                         help="clear archivedAt and bring the card back to the default list")
    archive.add_argument("--user-confirmed", dest="user_confirmed", action="store_true",
                         help="the user explicitly OK'd archiving: stamp userConfirmedAt in the same write")
    archive.add_argument("--force", action="store_true",
                         help="archive without confirmation as an explicit exception (requires --reason)")
    archive.add_argument("--reason",
                         help="why --force is justified (appended to archive-overrides.jsonl)")
    archive.add_argument("--json", action="store_true", help="machine-readable output")
    archive.set_defaults(func=command_archive)
    confirm = sub.add_parser(
        "confirm",
        help="stamp the user's explicit OK (userConfirmedAt) on one card; required before archive",
    )
    confirm.add_argument("--task", required=True, help="task id, e.g. T07")
    confirm.add_argument("--note", help="what the user confirmed (stored on the card)")
    confirm.add_argument("--json", action="store_true", help="machine-readable output")
    confirm.set_defaults(func=command_confirm)
    gc = sub.add_parser(
        "gc",
        help="lifecycle cleanup: archive passed cards older than the window (dry-run by default)",
    )
    gc_mode = gc.add_mutually_exclusive_group()
    gc_mode.add_argument("--dry-run", dest="dry_run", action="store_true",
                         help="list what would change without writing (default)")
    gc_mode.add_argument("--apply", action="store_true",
                         help="write the planned archivedAt/stale marks under state.lock")
    gc.add_argument("--archive-hours", dest="archive_hours", type=float, metavar="H",
                    help="archive passed cards older than H hours (default 24 / FLEET_ARCHIVE_HOURS)")
    gc.add_argument("--task", action="append", metavar="T07",
                    help="only this task id (repeatable)")
    gc.add_argument("--now", metavar="ISO", help=argparse.SUPPRESS)
    gc.add_argument("--json", action="store_true", help="machine-readable output")
    gc.set_defaults(func=command_gc)
    sweep = sub.add_parser(
        "sweep",
        help="find cards whose bound worker ended a turn but is not accepted yet",
    )
    sweep.add_argument("--json", action="store_true", help="machine-readable output")
    sweep.add_argument("--apply", action="store_true",
                       help="mark the listed running cards verifying + note (never passed/failed)")
    sweep.add_argument("--task", action="append", metavar="T07",
                       help="only this task id (repeatable)")
    sweep.add_argument("--session", metavar="SESSION",
                       help="only cards bound to this worker session id")
    sweep.add_argument("--minutes", type=float, metavar="M",
                       help="silent-worker threshold in minutes (default 3 / FLEET_SWEEP_MINUTES)")
    sweep.add_argument("--strikes", type=int, metavar="N",
                       help="consecutive sightings before the auto nudge (default 2)")
    sweep.add_argument("--no-nudge", dest="nudge", action="store_false",
                       help="count strikes but do not nudge the worker/commander")
    sweep.add_argument("--stalled-minutes", dest="stalled_minutes", type=float, metavar="M",
                       help="stalled-worker threshold in minutes (default 10 / FLEET_STALLED_MINUTES)")
    sweep.set_defaults(func=command_sweep, nudge=True)
    patrol = sub.add_parser(
        "patrol",
        help="detect blocked/stalled workers and remind about unreported cards",
    )
    patrol.add_argument("--minutes", type=float,
                        help="unreported threshold in minutes (default FLEET_UNREPORTED_MINUTES or 10)")
    patrol.add_argument("--stalled-minutes", dest="stalled_minutes", type=float, metavar="M",
                        help="stalled-worker threshold in minutes (default 10 / FLEET_STALLED_MINUTES)")
    patrol.add_argument("--json", action="store_true", help="machine-readable output")
    patrol.add_argument("--task", action="append", metavar="T07",
                        help="only this task id (repeatable)")
    patrol.add_argument("--no-notify", dest="no_notify", action="store_true",
                        help="report only; do not queue block/reminder messages")
    patrol.add_argument("--dry-run", dest="dry_run", action="store_true",
                        help="detect only: no relay message, no ledger write (safe on production)")
    patrol.set_defaults(func=command_patrol)
    digest = sub.add_parser(
        "digest",
        help="list changes since the last digest (or --since) for the commander",
    )
    digest.add_argument("--since", metavar="ISO",
                        help="ISO-8601 timestamp (default: last digest run, else 24h ago)")
    digest.add_argument("--json", action="store_true", help="machine-readable output")
    digest.add_argument("--minutes", type=float,
                        help="stall threshold for the blocked section (default 10)")
    digest.add_argument("--task", action="append", metavar="T07",
                        help="only this task id (repeatable)")
    digest.set_defaults(func=command_digest)
    overview = sub.add_parser(
        "overview",
        help="工作区总览：每工作区一行（正在做什么/是否需要你/下一步）+ 跨工作区待办（≤800 字）",
    )
    overview.add_argument("--json", action="store_true", help="machine-readable output")
    overview.add_argument("--write", action="store_true",
                          help="overwrite state\\overview.md with the overview")
    overview.set_defaults(func=command_overview)
    # 兼容旧脚本：situation 已收敛为 overview（一行提示打到 stderr，不写盘）。
    situation = sub.add_parser("situation", help="deprecated alias of overview")
    situation.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    situation.add_argument("--write", action="store_true", help=argparse.SUPPRESS)
    situation.set_defaults(func=_command_situation_alias)
    next_command = sub.add_parser(
        "next",
        help="现在该做的 3 件事：就问用户 / 就派（不排队、不做依赖图）",
    )
    next_command.add_argument("--limit", type=int, default=NEXT_LIMIT,
                              metavar="N", help="how many rows (default %d)" % NEXT_LIMIT)
    next_command.add_argument("--json", action="store_true", help="machine-readable output")
    next_command.set_defaults(func=command_next)
    brief = sub.add_parser(
        "brief",
        help="接班简报（≤2000 字，可直接作为新总监工会话首条消息）",
    )
    brief.add_argument("--json", action="store_true", help="machine-readable output")
    brief.set_defaults(func=command_brief)
    req = sub.add_parser(
        "req",
        help="用户要求台账：add / list / confirm / landed / audit（T217，防规则只停留在对话里）",
    )
    req.set_defaults(func=command_req)
    req_sub = req.add_subparsers(dest="req_action")
    req_add = req_sub.add_parser("add", help="登记一条用户要求（先建条目，再开卡派活）")
    req_add.add_argument("--quote", required=True, metavar="TEXT",
                         help="用户原话摘录（≤%d 字）" % REQ_QUOTE_LIMIT)
    req_add.add_argument("--requirement", required=True, metavar="TEXT",
                         help="一句可验收的要求（≤%d 字）" % REQ_TEXT_LIMIT)
    req_add.add_argument("--card", metavar="Txxx", help="关联卡片 id")
    req_add.add_argument("--status", metavar="pending|landed|blocked",
                         help="初始状态（默认 pending；中文写法也认）")
    req_add.add_argument("--evidence", action="append", metavar="PATH",
                         help="evidence 路径（可重复）")
    req_add.add_argument("--json", action="store_true", help="machine-readable output")
    req_add.set_defaults(func=command_req_add)
    req_list = req_sub.add_parser("list", help="列出台账（--pending 只列未落地）")
    req_list.add_argument("--pending", action="store_true", help="只列未落地（pending/blocked）")
    req_list.add_argument("--status", metavar="pending|landed|blocked", help="只看某个状态")
    req_list.add_argument("--json", action="store_true", help="machine-readable output")
    req_list.set_defaults(func=command_req_list)
    req_confirm = req_sub.add_parser("confirm", help="标记该要求已被用户确认")
    req_confirm.add_argument("--id", required=True, metavar="R01")
    req_confirm.add_argument("--json", action="store_true", help="machine-readable output")
    req_confirm.set_defaults(func=command_req_confirm)
    req_landed = req_sub.add_parser("landed", help="标记已落地（必须带 evidence）")
    req_landed.add_argument("--id", required=True, metavar="R01")
    req_landed.add_argument("--evidence", action="append", metavar="PATH",
                            help="落地证据路径（必填，可重复）")
    req_landed.add_argument("--json", action="store_true", help="machine-readable output")
    req_landed.set_defaults(func=command_req_landed)
    req_status = req_sub.add_parser("status", help="改状态（pending/landed/blocked；landed 只给证据用 landed）")
    req_status.add_argument("--id", required=True, metavar="R01")
    req_status.add_argument("--status", required=True, metavar="pending|landed|blocked")
    req_status.add_argument("--json", action="store_true", help="machine-readable output")
    req_status.set_defaults(func=command_req_status)
    req_audit = req_sub.add_parser(
        "audit",
        help="审计：未落地 / 已落地但未经用户确认 / 已落地无 evidence",
    )
    req_audit.add_argument("--json", action="store_true", help="machine-readable output")
    req_audit.set_defaults(func=command_req_audit)
    parse = sub.add_parser(
        "parse-reports",
        help="scan session logs and upsert report blocks into state.json",
    )
    parse.add_argument("--watch", action="store_true", help="keep scanning every --interval seconds")
    parse.add_argument("--interval", type=float, default=3.0, help="watch interval in seconds (default 3)")
    parse.add_argument("--since", metavar="YYYY-MM-DD", help="scan logs modified since this local date (default today)")
    parse.add_argument("--all", action="store_true", help="scan every session log (ignores --since)")
    parse.add_argument("--full", action="store_true", help="re-read every session from byte 0 (ignore offsets)")
    parse.add_argument("--verbose", action="store_true", help="print per-file decompression warnings")
    parse.add_argument("--overwrite-reported", dest="overwrite_reported", action="store_true",
                       help="rollback switch: let legacy chat reports overwrite fleetd-report cards again")
    parse.add_argument("--no-patrol", dest="no_patrol", action="store_true",
                       help="watch mode: disable the block/unreported patrol pass")
    parse.add_argument("--patrol-interval", dest="patrol_interval", type=float, default=30.0,
                       help="watch mode: seconds between patrol passes (default 30)")
    parse.add_argument("--unreported-minutes", dest="unreported_minutes", type=float,
                       help="watch mode: unreported reminder threshold (default 10)")
    parse.add_argument("--no-gc", dest="no_gc", action="store_true",
                       help="watch mode: disable the periodic lifecycle pass (`fleetd gc --apply`)")
    parse.add_argument("--gc-interval", dest="gc_interval", type=float, default=300.0,
                       help="watch mode: seconds between lifecycle (gc) passes (default 300)")
    parse.set_defaults(func=command_parse_reports)

    inbox = sub.add_parser(
        "inbox",
        help="list items that need a human: AICR rework/verify, failed pipeline, silent worker, deploy awaiting acceptance",
    )
    inbox.add_argument("--json", action="store_true", help="machine-readable output")
    inbox.add_argument("--notify", nargs="?", const="lead", default=None,
                       help="send NEW items to this alias/session via fleetd send")
    inbox.add_argument("--dry-run", dest="dry_run", action="store_true", help="do not persist the seen list")
    inbox.set_defaults(func=command_inbox)
    threads = sub.add_parser(
        "threads",
        help="one line per workspace thread: the bound session's latest report + external facts (hint only)",
    )
    threads.add_argument("--json", action="store_true", help="machine-readable output")
    threads.set_defaults(func=command_threads)
    beat = sub.add_parser(
        "beat",
        help="worker heartbeat: passive scan (--once) or an active one-line progress note (--task/--note)",
    )
    beat.add_argument("--once", action="store_true",
                      help="scan every bound worker's session log into state/fleet_watch/beats.jsonl")
    beat.add_argument("--task", metavar="T07",
                      help="record an active beat for this card (writes lastBeatAt + the note)")
    beat.add_argument("--note", metavar="TEXT", help="one-line progress note (with --task)")
    beat.add_argument("--stale-seconds", dest="stale_seconds", type=float, metavar="N",
                      help="beat-stale threshold in seconds (default 300 / FLEET_BEAT_STALE_SECONDS)")
    beat.add_argument("--dead-seconds", dest="dead_seconds", type=float, metavar="N",
                      help="beat-dead threshold in seconds (default 900 / FLEET_BEAT_DEAD_SECONDS)")
    beat.add_argument("--no-notify", dest="no_notify", action="store_true",
                      help="scan/mark only: do not queue beat-stale/beat-dead messages for lead")
    beat.add_argument("--config", metavar="MODE", type=_beat_notify_arg,
                      help="persist the heartbeat policy to the workspace config "
                           "(state/fleet_watch/targets.json): off|dead-only|all; "
                           "default dead-only")
    beat.add_argument("--dry-run", dest="dry_run", action="store_true",
                      help="do not write beats.jsonl / beat-events.jsonl / alert state")
    beat.add_argument("--json", action="store_true", help="machine-readable output")
    beat.set_defaults(func=command_beat)
    interject = sub.add_parser(
        "interject",
        help="deliver one instruction into a running turn (DSH session/prompt mode=steer; degrades explicitly)",
    )
    interject.add_argument("target", help="alias or session id (T02 / worker-a / session-...)")
    interject.add_argument("text", nargs="+", help="one-line instruction to inject")
    interject.add_argument("--wait-seconds", dest="wait_seconds", type=float, default=8.0,
                           metavar="N", help="wait this long for the splice/response evidence (default 8)")
    interject.add_argument("--url", help=argparse.SUPPRESS)  # test/alternate DSH port
    interject.add_argument("--json", action="store_true", help="machine-readable output")
    interject.set_defaults(func=command_interject)
    ls = sub.add_parser(
        "ls",
        help="read-only card view grouped by workspace (default) or --flat; --all includes passed/paused",
    )
    ls_mode = ls.add_mutually_exclusive_group()
    ls_mode.add_argument("--by-workspace", dest="by_workspace", action="store_true",
                         default=True, help="group by workspace (default)")
    ls_mode.add_argument("--flat", dest="flat", action="store_true",
                         help="one line per card, no group headers")
    ls.add_argument("--all", action="store_true",
                    help="also show passed/paused/archived cards")
    ls.add_argument("--json", action="store_true", help="machine-readable output")
    ls.set_defaults(func=command_ls)
    review_cmd = sub.add_parser(
        "review",
        help="本地 review 门禁包装：默认 --prelint --gates --gates-enforce（与 CI 对齐，会显著变慢）；退出码 0/2/1/3 原样透传",
    )
    review_cmd.add_argument("--repo", default=".", help="仓库路径（默认当前目录）")
    review_cmd.add_argument("--since", metavar="SHA", help="只审该 commit 之后的增量（与 --base 互斥）")
    review_cmd.add_argument("--base", metavar="SHA|auto",
                            help="基线：auto=整 MR merge-base（首轮全量）；与 --since 互斥")
    review_cmd.add_argument("--no-gates", dest="no_gates", action="store_true",
                            help="显式跳过 CI 同款门禁（--gates/--gates-enforce）；仅用于本地预览/排障，"
                                 "结果不能代表 CI 放行")
    review_cmd.add_argument("--task", metavar="T07",
                            help="把报告目录作为 evidence 附到这张已有卡（不改卡状态）")
    review_cmd.add_argument("--timeout-min", dest="timeout_min", type=float,
                            default=REVIEW_TIMEOUT_MIN_DEFAULT, metavar="N",
                            help="单次 review 超时分钟（默认 %d）" % int(REVIEW_TIMEOUT_MIN_DEFAULT))
    review_cmd.add_argument("--json", action="store_true", help="machine-readable output")
    review_cmd.set_defaults(func=command_review)
    preflight_cmd = sub.add_parser(
        "preflight",
        help="推送前硬前置检查：非 Go 仓库 skipped（exit 0）；Go 仓库依次跑 go build ./...、"
             "go vet ./...、golangci-lint --new-from-rev=<base>，全过 0 / 有违规 2 / 环境问题 3",
    )
    preflight_cmd.add_argument("--repo", default=".", help="仓库路径（默认当前目录）")
    preflight_cmd.add_argument("--base", metavar="REF",
                               help="基线（默认依次尝试 origin/dev、origin/main、origin/master "
                                    "的 merge-base）")
    preflight_cmd.add_argument("--timeout-min", dest="timeout_min", type=float,
                               default=None, metavar="N",
                               help="单条命令超时分钟（默认 %.0f；可用 %s 覆盖）"
                                    % (PREFLIGHT_TIMEOUT_MIN_DEFAULT, PREFLIGHT_ENV_TIMEOUT))
    preflight_cmd.add_argument("--json", action="store_true", help="machine-readable output")
    preflight_cmd.set_defaults(func=command_preflight)
    push_cmd = sub.add_parser(
        "push",
        help="硬门禁推送：先跑 preflight（Go 仓库的 build/vet/golangci-lint），再要求当前 head "
             "有 local-review 的 approve 产物；任一不过拒绝（exit 2/3）",
    )
    push_cmd.add_argument("--repo", default=".", help="仓库路径（默认当前目录）")
    push_cmd.add_argument("--remote", default="origin", help="远端名（默认 origin）")
    push_cmd.add_argument("--branch", help="要推的分支（默认按 git push 的当前分支行为）")
    push_cmd.add_argument("--force-with-lease", dest="force_with_lease", action="store_true",
                          help="透传 git push --force-with-lease")
    push_cmd.add_argument("--no-review-gate", dest="no_review_gate", action="store_true",
                        help="跳过本地 review 产物门禁（本地 review 非必需时使用）；"
                             "不跳过 preflight")
    push_cmd.add_argument("--no-preflight", dest="no_preflight", action="store_true",
                          help="显式跳过推前 build/vet/golangci-lint 检查：stderr 醒目标注并把"
                               "豁免写进推送日志；不跳过 review 门禁")
    push_cmd.add_argument("--dry-run", dest="dry_run", action="store_true",
                          help="只过门禁并打印将执行的 git push，不实际推送")
    push_cmd.add_argument("--json", action="store_true", help="machine-readable output")
    push_cmd.set_defaults(func=command_push)
    watch = sub.add_parser(
        "watch",
        help="board watcher: state-change/N-minute heartbeats, GitLab facts, worker silence, deploy news",
    )
    watch.add_argument("--once", action="store_true", help="run one cycle and exit")
    watch.add_argument("--force", action="store_true",
                       help="接管活着的 legacy watch.lock（确认旧实例已停）")
    watch.add_argument("--interval", type=float, default=WATCH_INTERVAL_DEFAULT, metavar="N",
                       help="seconds between cycles in resident mode (default %d)"
                            % int(WATCH_INTERVAL_DEFAULT))
    watch.add_argument("--object", action="append", metavar="KIND=VALUE",
                       help="explicit object to watch, e.g. mr=<project>!<iid> (repeatable; "
                            "default: every MR in state\\fleet_watch\\targets.json)")
    watch.add_argument("--notify", nargs="?", const="lead", default=None, metavar="ALIAS",
                       help="wake this alias for watch events and as heartbeat fallback "
                            "(bare --notify means lead); per-workspace notify wins")
    watch.add_argument("--beat-notify", dest="beat_notify", type=_beat_notify_arg,
                       metavar="MODE", default=None,
                       help="heartbeat notification policy for this run: off|dead-only|all "
                            "(default dead-only / FLEET_BEAT_NOTIFY / config beat_notify)")
    watch.add_argument("--dead-seconds", dest="dead_seconds", type=float, metavar="N",
                       help="heartbeat dead threshold in seconds (default 900 / "
                            "FLEET_BEAT_DEAD_SECONDS)")
    watch.add_argument("--dry-run", dest="dry_run", action="store_true",
                       help="do not queue notifications or advance the heartbeat ledger "
                            "(event cursors are still updated)")
    watch.add_argument("--stale-minutes", dest="stale_minutes", type=float, metavar="M",
                       help="worker silence threshold (default: targets.json stale_minutes)")
    watch.add_argument("--json", action="store_true", help="machine-readable output")
    watch.set_defaults(func=command_watch)
    # `send` accepts free-form words plus options. Standard argparse leaves a
    # word after an option unrecognized when the positional uses `nargs="*"`;
    # intermixed parsing supports both `send lead --queue hello` and
    # `send lead hello --queue`. Subparser objects do support this mode even
    # though the top-level parser (which has a subparser action) does not.
    if len(sys.argv) > 1 and sys.argv[1] == "send":
        args = send.parse_intermixed_args(sys.argv[2:])
        args.command = "send"
    else:
        args = parser.parse_args()
    if args.command is None:
        parser.print_help()
        return 2
    reconcile_spawn_pending()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
