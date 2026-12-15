#!/usr/bin/env python3
"""Run the local review gate with an incremental default.

The first review of a branch is a full-MR baseline (`--base auto`). Every later
review only looks at what changed since the previously reviewed head
(`--since <sha>`), which is what "review the fix, not the whole MR again" means.

Usage:
    python tools/gate.py --repo D://backend//.wt-m1
    python tools/gate.py --repo D://backend//.wt-m1 --full     # force a full baseline
    python tools/gate.py --repo ... --show                    # print the recorded head
    python tools/gate.py --install-hooks D://backend//.wt-m1-v6   # pre-commit/pre-push hooks
    python tools/gate.py install-hooks D://backend//.wt-m1-v6     # same thing
    python tools/gate.py --uninstall-hooks D://backend//.wt-m1-v6

`--install-hooks` writes thin forwarders into the hooks directory git resolves
via `git rev-parse --path-format=absolute --git-path hooks`, i.e. the worktree's
common-dir `hooks/` or the existing `core.hooksPath` (husky's `.husky/_`, a
shared `~/.dsh/git-hooks`, ...). Existing hooks are backed up, never silently
dropped.

Exit code is review.py's exit code (0 approve, 2 request_changes/prelint fail,
3 not reviewed), so callers keep the existing behaviour. The one gate-owned
success case is a base..head range with identical git trees: it is recorded as
``no-diff-skip`` (head/base/time/reason) and exits 0 without calling review.py.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STATE = os.path.join(ROOT, "state", "gate-diagnose", "reviewed.json")
REVIEW = r"D:/local-review/review.py"

# --- commit/push hooks -------------------------------------------------------
# Installed with:  python tools/gate.py --install-hooks <repo>
# The dir the hooks go to is whatever git itself resolves (core.hooksPath or
# the common dir's hooks/), so worktrees and husky-style setups land correctly.
HOOK_MARKER = "fleetcord-gate-hook"
PRECOMMIT_PS = os.path.join(HERE, "precommit-gate.ps1")
PREPUSH_PS = os.path.join(HERE, "prepush-gate.ps1")
REGISTRY = os.path.join(ROOT, "state", "gate-hooks", "repos.json")
STAMP_FMT = "%Y%m%d-%H%M%S"


def _git(repo: str, *args: str) -> str:
    proc = subprocess.run(["git", "-C", repo] + list(args), capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError("git %s 失败: %s" % (" ".join(args), (proc.stderr or proc.stdout).strip()))
    return proc.stdout.strip()


def repo_info(repo: str) -> dict:
    """Resolve the repo toplevel and the hooks dir git will actually execute."""
    repo = os.path.abspath(repo)
    if not os.path.isdir(repo):
        raise SystemExit("仓库路径不存在: %s" % repo)
    toplevel = _git(repo, "rev-parse", "--show-toplevel").replace("/", os.sep)
    try:
        hooks_path = _git(repo, "config", "--get", "core.hooksPath")
    except RuntimeError:
        hooks_path = ""
    try:
        # --path-format=absolute also resolves a *relative* core.hooksPath
        # (e.g. husky's ".husky/_") against the worktree that owns the hook.
        hooks_dir = _git(repo, "rev-parse", "--path-format=absolute", "--git-path", "hooks")
    except RuntimeError:
        # git < 2.31: resolve it ourselves, hooks run from the toplevel.
        raw = hooks_path or _git(repo, "rev-parse", "--git-path", "hooks")
        hooks_dir = raw if os.path.isabs(raw) else os.path.join(toplevel, raw)
    hooks_dir = os.path.normpath(hooks_dir.replace("/", os.sep))
    return {"repo": toplevel, "hooksPath": hooks_path, "hooksDir": hooks_dir}


def repo_kind(repo: str) -> str:
    if os.path.isfile(os.path.join(repo, "go.mod")):
        return "backend"
    has_pkg = os.path.isfile(os.path.join(repo, "package.json"))
    has_lock = os.path.isfile(os.path.join(repo, "pnpm-lock.yaml"))
    if os.path.isfile(os.path.join(repo, "nuxt.config.ts")):
        return "frontend"
    if (has_pkg or has_lock) and os.path.isdir(os.path.join(repo, "app")):
        return "frontend"
    return "unknown"


def powershell_host() -> str:
    """pwsh first (what the hooks are documented to call); Windows PowerShell as fallback."""
    found = shutil.which("pwsh")
    if found:
        return found
    for cand in (r"C:/Program Files\PowerShell\7\pwsh.exe",
                 r"C:/Program Files (x86)\PowerShell\7\pwsh.exe"):
        if os.path.isfile(cand):
            return cand
    found = shutil.which("powershell")
    if found:
        return found
    cand = os.path.join(os.environ.get("SystemRoot", r"C:/Windows"),
                        "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    if os.path.isfile(cand):
        return cand
    return ""


_HEADER = """#!/bin/sh
# {marker}: {name} hook  (installed {stamp})
# repo:  {repo}
# gate:  {gate}
# skip:  {skip_env}=1  |  git config fleetcord.gateHooks false
# undo:  python {gate_py} --uninstall-hooks "{repo}"
#
# 最小转发钩子，先跑 fleetcord 门禁，再跑安装前的既有钩子（{prev_note}）。
# 既有钩子在被替换前已备份，因此 husky / 别人的钩子不会因为装了门禁而失效。
HOOK_DIR=$(cd "$(dirname "$0")" 2>/dev/null && pwd)
HOOK_NAME=$(basename "$0")
GATE_PS="{gate}"
PREV_HOOK="{prev}"

# 优先 pwsh；这台机器没有 pwsh 时回退 Windows PowerShell，避免钩子直接崩掉。
if command -v pwsh >/dev/null 2>&1; then
  PS=pwsh
elif [ -x "{ps_fallback}" ]; then
  PS="{ps_fallback}"
else
  PS=powershell
fi
"""

_PRECOMMIT_BODY = """
# 1) fleetcord 提交门禁（快速：eslint / gofmt / go build / 相关单测）
"$PS" -NoProfile -ExecutionPolicy Bypass -File "$GATE_PS" "$@"
RC=$?
if [ "$RC" -ne 0 ]; then
  exit "$RC"
fi

# 2) 门禁通过后再跑安装前既有的钩子（例如 husky 的 lint-staged），
#    保持它原来的 $0 语义，这样 .husky/_/h 仍然能找到仓库根的 .husky/pre-commit。
if [ -n "$PREV_HOOK" ] && [ -f "$HOOK_DIR/$PREV_HOOK" ] && [ -z "$FLEETCORD_HOOK_NO_CHAIN" ]; then
  if head -n 1 "$HOOK_DIR/$PREV_HOOK" 2>/dev/null | grep -q sh; then
    ( cd "$HOOK_DIR" && sh -c '. "$1"' "$HOOK_DIR/$HOOK_NAME" "$HOOK_DIR/$PREV_HOOK" ) || exit $?
  fi
fi
exit 0
"""

_PREPUSH_BODY = """
# git 通过 stdin 传 "<local ref> <local sha> <remote ref> <remote sha>"。
# 缓存一份：门禁要读，链式钩子也要读。
STDIN_CACHE=$(mktemp 2>/dev/null) || STDIN_CACHE=""
if [ -n "$STDIN_CACHE" ]; then
  cat > "$STDIN_CACHE"
fi

if [ -n "$STDIN_CACHE" ]; then
  "$PS" -NoProfile -ExecutionPolicy Bypass -File "$GATE_PS" "$@" < "$STDIN_CACHE"
else
  "$PS" -NoProfile -ExecutionPolicy Bypass -File "$GATE_PS" "$@"
fi
RC=$?
if [ "$RC" -ne 0 ]; then
  [ -n "$STDIN_CACHE" ] && rm -f "$STDIN_CACHE"
  exit "$RC"
fi

if [ -n "$PREV_HOOK" ] && [ -f "$HOOK_DIR/$PREV_HOOK" ] && [ -z "$FLEETCORD_HOOK_NO_CHAIN" ]; then
  if head -n 1 "$HOOK_DIR/$PREV_HOOK" 2>/dev/null | grep -q sh; then
    if [ -n "$STDIN_CACHE" ]; then
      ( cd "$HOOK_DIR" && sh -c '. "$1"' "$HOOK_DIR/$HOOK_NAME" "$HOOK_DIR/$PREV_HOOK" < "$STDIN_CACHE" ) || RC=$?
    else
      ( cd "$HOOK_DIR" && sh -c '. "$1"' "$HOOK_DIR/$HOOK_NAME" "$HOOK_DIR/$PREV_HOOK" ) || RC=$?
    fi
  fi
fi
[ -n "$STDIN_CACHE" ] && rm -f "$STDIN_CACHE"
exit "$RC"
"""


def _hook_plan():
    return [
        ("pre-commit", "SKIP_COMMIT_GATE", _PRECOMMIT_BODY),
        ("pre-push", "SKIP_PUSH_GATE", _PREPUSH_BODY),
    ]


def _render_hook(name: str, skip_env: str, body: str, repo: str, prev: str, ps: str) -> bytes:
    gate = PRECOMMIT_PS if name == "pre-commit" else PREPUSH_PS
    prev_note = ("安装时备份为 " + prev) if prev else "安装时该目录没有同名钩子"
    header = _HEADER.format(
        marker=HOOK_MARKER, name=name, stamp=datetime.now().isoformat(timespec="seconds"),
        repo=repo.replace("\\", "/"), gate=gate.replace("\\", "/"),
        gate_py=os.path.join(HERE, "gate.py").replace("\\", "/"),
        skip_env=skip_env, prev=prev, prev_note=prev_note, ps_fallback=ps.replace("\\", "/"),
    )
    text = (header + body).replace("\r\n", "\n")
    return text.encode("utf-8")


def _read_text(path: str) -> str:
    try:
        return open(path, "r", encoding="utf-8", errors="replace").read()
    except Exception:
        return ""


def _write_bytes(path: str, data: bytes) -> None:
    with open(path, "wb") as fh:
        fh.write(data)
    try:
        os.chmod(path, 0o755)
    except Exception:
        pass


def _ensure_utf8_bom(path: str) -> bool:
    """Re-add the UTF-8 BOM to a PowerShell script if it went missing.

    Windows PowerShell 5.1 has no pwsh here, so it runs the hooks and decodes a
    BOM-less .ps1 with the ANSI code page (936 on this host). Chinese text then
    leaves a dangling lead byte: in '...（启用：...）"' the '）' eats the closing
    quote, the string never terminates, and every push/commit dies with
        Unexpected token '$TAG' in expression or statement.
    A BOM pins the file to UTF-8 for both Windows PowerShell and pwsh.

    Returns True when the BOM had to be added, False when it was already there.
    """
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return False
    if data.startswith(b"\xef\xbb\xbf"):
        return False
    with open(path, "wb") as fh:
        fh.write(b"\xef\xbb\xbf" + data)
    return True


def _load_registry() -> dict:
    if os.path.isfile(REGISTRY):
        try:
            data = json.load(open(REGISTRY, encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("repos"), list):
                return data
        except Exception:
            pass
    return {"version": 1, "repos": []}


def _save_registry(data: dict) -> None:
    os.makedirs(os.path.dirname(REGISTRY), exist_ok=True)
    data["updatedAt"] = datetime.now().isoformat(timespec="seconds")
    tmp = REGISTRY + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, REGISTRY)


def _registry_key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path)).replace("/", os.sep)


def _register(info: dict, kind: str) -> None:
    data = _load_registry()
    key = _registry_key(info["repo"])
    entry = {
        "path": info["repo"].replace("\\", "/"),
        "type": kind,
        "hooksDir": info["hooksDir"].replace("\\", "/"),
        "hooksPath": info["hooksPath"],
        "installedAt": datetime.now().isoformat(timespec="seconds"),
    }
    repos = [r for r in data.get("repos", []) if _registry_key(str(r.get("path", ""))) != key]
    repos.append(entry)
    data["repos"] = repos
    _save_registry(data)


def _unregister(path: str) -> bool:
    data = _load_registry()
    key = _registry_key(path)
    before = len(data.get("repos", []))
    data["repos"] = [r for r in data.get("repos", [])
                     if _registry_key(str(r.get("path", ""))) != key]
    if len(data["repos"]) == before:
        return False
    _save_registry(data)
    return True


def install_hooks(repo: str) -> int:
    """Write pre-commit / pre-push forwarders into the dir git actually uses."""
    try:
        info = repo_info(repo)
    except (RuntimeError, SystemExit) as exc:
        print("安装失败：%s" % exc)
        return 1
    kind = repo_kind(info["repo"])
    ps = powershell_host()
    if not ps:
        print("安装失败：找不到 pwsh / powershell，钩子无法转发")
        return 1
    if kind == "unknown":
        print("警告：%s 既不像前端（package.json + app/ 或 nuxt.config.ts）也不像后端（go.mod）；"
              "钩子会安装，但运行时会自行放行。" % info["repo"])

    print("仓库: %s (%s)" % (info["repo"], kind))
    print("core.hooksPath: %s" % (info["hooksPath"] or "(未设置，走 .git/hooks)"))
    print("hooks 目录: %s" % info["hooksDir"])
    print("PowerShell: %s%s" % (ps, "" if os.path.basename(ps).lower().startswith("pwsh") else "（未找到 pwsh，回退 Windows PowerShell）"))

    # The forwarding hooks are only as good as the scripts they forward to; a
    # BOM-less .ps1 does not even parse under 5.1 (see _ensure_utf8_bom).
    for ps1 in (PRECOMMIT_PS, PREPUSH_PS):
        if _ensure_utf8_bom(ps1):
            print("  编码修复：%s 缺 UTF-8 BOM，已补齐（否则 5.1 按 ANSI 解码会解析失败）"
                  % os.path.basename(ps1))

    try:
        os.makedirs(info["hooksDir"], exist_ok=True)
    except Exception as exc:
        print("安装失败：无法创建 hooks 目录 %s（%s）" % (info["hooksDir"], exc))
        return 1

    stamp = datetime.now().strftime(STAMP_FMT)
    for name, skip_env, body in _hook_plan():
        target = os.path.join(info["hooksDir"], name)
        prev = ""
        if os.path.isfile(target):
            old = _read_text(target)
            if HOOK_MARKER in old:
                match = re.search(r'PREV_HOOK="([^"]*)"', old)
                prev = match.group(1) if match else ""
                print("  %-10s 已是 fleetcord 钩子，原地刷新（保留链式钩子 %s）" % (name, prev or "无"))
            else:
                prev = "%s.bak-%s" % (name, stamp)
                suffix = 1
                while os.path.exists(os.path.join(info["hooksDir"], prev)):
                    prev = "%s.bak-%s-%d" % (name, stamp, suffix)
                    suffix += 1
                backup = os.path.join(info["hooksDir"], prev)
                shutil.copy2(target, backup)
                print("  %-10s 备份既有钩子 -> %s，再写入转发钩子" % (name, prev))
        else:
            print("  %-10s 新建转发钩子" % name)
        try:
            _write_bytes(target, _render_hook(name, skip_env, body, info["repo"], prev, ps))
        except Exception as exc:
            print("  %-10s 写入失败：%s" % (name, exc))
            return 1

    _register(info, kind)
    print("注册表: %s" % REGISTRY)
    print("完成。拦截前会打印修复建议；临时跳过：SKIP_COMMIT_GATE=1 / SKIP_PUSH_GATE=1；"
          "卸载：python %s --uninstall-hooks \"%s\"" % (os.path.join(HERE, "gate.py"), info["repo"]))
    return 0


def uninstall_hooks(repo: str) -> int:
    """Remove the fleetcord hooks and restore the backups they replaced."""
    try:
        info = repo_info(repo)
    except (RuntimeError, SystemExit) as exc:
        print("卸载失败：%s" % exc)
        return 1
    print("仓库: %s" % info["repo"])
    print("hooks 目录: %s" % info["hooksDir"])
    for name, _skip_env, _body in _hook_plan():
        target = os.path.join(info["hooksDir"], name)
        if not os.path.isfile(target):
            print("  %-10s 未安装，跳过" % name)
            continue
        text = _read_text(target)
        if HOOK_MARKER not in text:
            print("  %-10s 不是 fleetcord 钩子，保持原样" % name)
            continue
        match = re.search(r'PREV_HOOK="([^"]*)"', text)
        prev = match.group(1) if match else ""
        backup = os.path.join(info["hooksDir"], prev) if prev else ""
        if backup and os.path.isfile(backup):
            os.replace(backup, target)
            print("  %-10s 已移走并恢复备份 %s" % (name, prev))
        else:
            os.remove(target)
            print("  %-10s 已删除（没有可恢复的备份）" % name)
    if _unregister(info["repo"]):
        print("注册表: 已移除 %s" % info["repo"])
    else:
        print("注册表: 没有该仓库的条目")
    print("如需彻底恢复 git 默认：git -C \"%s\" config --unset core.hooksPath" % info["repo"])
    return 0



def load() -> dict:
    if os.path.isfile(STATE):
        try:
            return json.load(open(STATE, encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save(data: dict) -> None:
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump(data, open(STATE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)


def branch_of(repo: str) -> str:
    return subprocess.run(
        ["git", "-C", repo, "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip() or "HEAD"


def head_of(repo: str) -> str:
    return subprocess.run(
        ["git", "-C", repo, "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()


def is_ancestor(repo: str, old: str, new: str) -> bool:
    return subprocess.run(
        ["git", "-C", repo, "merge-base", "--is-ancestor", old, new], capture_output=True
    ).returncode == 0


def _git_capture(repo: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", repo] + list(args), capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )


def _git_line(repo: str, *args: str) -> str:
    proc = _git_capture(repo, *args)
    if proc.returncode != 0:
        return ""
    out = (proc.stdout or "").strip()
    return out.splitlines()[0].strip() if out else ""


def same_git_tree(repo: str, base: str, head: str) -> bool:
    """True only when both revs resolve to the exact same git tree.

    Tree equality is the strict local definition of "base..head has no file
    changes": content, mode and submodule pointer changes all show up in the
    tree. Any resolution failure means "not proven no-diff", so callers keep
    the normal review path.
    """
    if not base or not head:
        return False
    base_tree = _git_line(repo, "rev-parse", "--verify", "--quiet", base + "^{tree}")
    head_tree = _git_line(repo, "rev-parse", "--verify", "--quiet", head + "^{tree}")
    return bool(base_tree and head_tree and base_tree == head_tree)


def _ref_exists(repo: str, name: str) -> bool:
    return bool(_git_line(repo, "rev-parse", "--verify", "--quiet", name + "^{commit}"))


def _merge_base(repo: str, ref: str, head: str) -> str:
    return _git_line(repo, "merge-base", ref, head)


def auto_base_fallback(repo: str, head: str) -> str:
    """Mirror review.py's --base auto fallback when no MR metadata is used."""
    for name in ("origin/HEAD", "origin/dev", "origin/main", "origin/master"):
        if not _ref_exists(repo, name):
            continue
        merged = _merge_base(repo, name, head)
        if merged:
            return merged
    current = _git_line(repo, "rev-parse", "--abbrev-ref", "HEAD")
    for name in ("master", "main", "dev"):
        if name == current or not _ref_exists(repo, name):
            continue
        merged = _merge_base(repo, name, head)
        if merged:
            return merged
    return ""


def _origin_may_have_mr(repo: str) -> bool:
    """Conservative check: a real remote could give review.py MR metadata."""
    url = _git_line(repo, "remote", "get-url", "origin")
    if not url or url.lower().startswith("file://"):
        return False
    return bool(re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url)
                or re.match(r"^[^/\\]+@[^:]+:", url))


def _load_review_module():
    """Import review.py read-only so the precheck uses its exact base resolver.

    review.py is the authority for ``--base auto`` (open MR base_sha / target
    branch / origin fallback). Reusing it avoids inventing a second, subtly
    different baseline and skipping a diff the real review would have seen.
    An import failure is non-fatal: the caller falls back to the local mirror
    above, and the normal review run still decides.
    """
    try:
        spec = importlib.util.spec_from_file_location("_fleetcord_review_for_gate", REVIEW)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            spec.loader.exec_module(module)
        return module
    except (Exception, SystemExit):
        return None


def resolve_auto_base(repo: str, head: str) -> str:
    """Resolve the same baseline review.py would use for --base auto."""
    module = _load_review_module()
    if module is not None:
        try:
            common, _receipt = module.load_upstream()
            args = argparse.Namespace(
                no_context=False, mr=None, base="auto", since=None, full_mr=False,
            )
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                context = module.resolve_mr_context(args, Path(repo), common)
                resolver = getattr(module, "resolve_auto_base", None)
                if resolver is not None:
                    base, _origin = resolver(Path(repo), common, head, context)
                else:
                    base, _origin, _mode = module.resolve_base(
                        args, Path(repo), common, head, context,
                    )
            if base:
                return base
        except (Exception, SystemExit):
            pass
    # If review.py could not be consulted and this origin looks like a real
    # MR host, do not guess a baseline: let the normal review run decide (its
    # exit-3 no-diff message is still verified by review_log_no_diff_base).
    if _origin_may_have_mr(repo):
        return ""
    return auto_base_fallback(repo, head)


_NO_DIFF_IN_LOG = re.compile(
    r"base\.\.head\s*没有差异[（(]([0-9a-fA-F]{7,40})\.\.([0-9a-fA-F]{7,40})[)）]"
)


def review_log_no_diff_base(log_path: str, repo: str, head: str) -> str:
    """Rescue exit 3 only when review.py itself proved the range is empty.

    This is a safety net for the precheck (for example, review.py resolved a
    different MR baseline between the precheck and the real run). The message
    is trusted only after the reported base resolves locally and its tree
    equals the current head; a timeout/crash has no such message, and a stale
    or different-head message is rejected.
    """
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return ""
    matches = _NO_DIFF_IN_LOG.findall(text)
    if not matches:
        return ""
    base_short, head_short = matches[-1]
    if not head.lower().startswith(head_short.lower()):
        return ""
    base = _git_line(repo, "rev-parse", "--verify", "--quiet", base_short + "^{commit}")
    if not base or not same_git_tree(repo, base, head):
        return ""
    return base


def record_no_diff(repo: str, key: str, base: str, head: str, branch: str,
                   mode: str, log_path: str, source: str) -> None:
    """Persist an explicit no-diff skip as a state record plus an audit line."""
    at = datetime.now().isoformat(timespec="seconds")
    data = load()
    previous = (data.get(key) or {}).get("head")
    entry = {
        "head": head,
        "base": base,
        "at": at,
        "branch": branch,
        "exit": 0,
        "mode": mode,
        "result": "no-diff-skip",
        "skipped": True,
        "reason": "base..head 无文件差异（git tree 相同），无内容可评审",
        "source": source,
    }
    if previous and previous != head:
        entry["previousHead"] = previous
    data[key] = entry
    save(data)
    try:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(
                "%s repo=%s branch=%s base=%s head=%s mode=%s "
                "result=no-diff-skip source=%s reason=base..head无文件差异\n"
                % (at, repo, branch, base, head, mode, source)
            )
    except OSError:
        pass
    print("gate_result=no-diff base=%s head=%s reason=base..head 无文件差异" % (base, head))


def main() -> int:
    argv = list(sys.argv[1:])
    if argv and argv[0] in ("install-hooks", "uninstall-hooks"):
        argv[0] = "--" + argv[0]
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", help="仓库路径（review 必填；install/uninstall 可用它代替位置参数）")
    ap.add_argument("--install-hooks", nargs="?", const="", metavar="REPO",
                    help="给该仓库安装 pre-commit/pre-push 钩子（可配合 --repo）")
    ap.add_argument("--uninstall-hooks", nargs="?", const="", metavar="REPO",
                    help="卸载该仓库的 fleetcord 钩子并恢复备份（可配合 --repo）")
    ap.add_argument("--full", action="store_true", help="force a full MR baseline")
    ap.add_argument("--show", action="store_true", help="print the recorded reviewed head")
    ap.add_argument("--no-prelint", action="store_true")
    ap.add_argument("--timeout-min", type=int, default=60)
    ap.add_argument("--dry-run", action="store_true", help="pass --dry-run through to review.py")
    args = ap.parse_args(argv)

    if args.install_hooks is not None or args.uninstall_hooks is not None:
        install = args.install_hooks is not None
        target = (args.install_hooks if install else args.uninstall_hooks) or args.repo
        if not target:
            ap.error("--install-hooks/--uninstall-hooks 需要仓库路径（位置参数或 --repo）")
        return install_hooks(target) if install else uninstall_hooks(target)
    if not args.repo:
        ap.error("--repo is required")

    repo = os.path.abspath(args.repo)
    data = load()
    # 键 = 仓库路径|分支：同一分支换 worktree 也能复用“上次审到哪个 head”，保证第二次起是增量
    key = "%s|%s" % (repo, branch_of(repo))
    entry = data.get(key, {})
    if not entry and data.get(repo):
        # 兼容旧记录（只有路径键）：分支相同才沿用
        legacy = data[repo]
        if legacy.get("branch") in (None, branch_of(repo)):
            entry = legacy
    last = entry.get("head")
    head = head_of(repo)

    if args.show:
        print(json.dumps({"repo": repo, "reviewed_head": last, "current_head": head,
                          "reviewed_at": entry.get("at")}, ensure_ascii=False, indent=2))
        return 0

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    try:
        common = subprocess.run(["git", "-C", repo, "rev-parse", "--git-common-dir"],
                                capture_output=True, text=True, check=True).stdout.strip()
        if not os.path.isabs(common):
            common = os.path.abspath(os.path.join(repo, common))
    except Exception:
        common = os.path.join(repo, ".git")
    # review.py must write where the fleet sidecar looks for approve artifacts:
    # <git-common-dir>/local-review/<stamp>/review.json
    out = os.path.join(common, "local-review", stamp)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    log = os.path.join(ROOT, "state", "gate-diagnose", "gate-%s.log" % stamp)

    cmd = [sys.executable, REVIEW, "--repo", repo, "--json", "--out", out,
           "--timeout", str(args.timeout_min)]
    if last and last == head and not args.full:
        recorded_exit = entry.get("exit")
        print("nothing to review: the recorded head already equals the current head (%s)" % head[:8])
        print("use --full to re-review the whole MR anyway")
        # 复放已记录的 head 时必须沿用当时的结论：recorded request_changes(2) 不能变成成功(0)
        if recorded_exit == 2:
            print("recorded verdict: request_changes (exit 2)")
            return 2
        if recorded_exit == 0:
            print("recorded verdict: approve (exit 0)")
            return 0
        return 0
    incremental = bool(last) and not args.full and is_ancestor(repo, last, head)

    # A commit whose tree equals the review baseline has nothing to review.
    # review.py reports that as exit 3 ("base..head 没有差异"), which the
    # pre-push hook would otherwise treat as "not reviewed". Prove the empty
    # range locally first, record it explicitly, and let the gate pass. A real
    # timeout/crash/other exit 3 never satisfies this check and still blocks.
    if not args.dry_run:
        nodiff_base = last if incremental else resolve_auto_base(repo, head)
        if nodiff_base and same_git_tree(repo, nodiff_base, head):
            mode_label = "incremental" if incremental else "full"
            print("mode=%s %s" % (mode_label,
                                  ("since %s" % last[:8]) if incremental else "base auto"))
            print("out=%s" % out)
            record_no_diff(repo, key, nodiff_base, head, branch_of(repo),
                           mode_label, log, "precheck")
            print("review_exit=0 log=%s" % log)
            return 0

    if incremental:
        cmd += ["--since", last]
    else:
        cmd += ["--base", "auto"]
    if not args.no_prelint:
        cmd.append("--prelint")
    if args.dry_run:
        cmd.append("--dry-run")

    print("mode=%s %s" % ("incremental" if incremental else "full",
                          ("since %s" % last[:8]) if incremental else "base auto"))
    print("out=%s" % out)
    with open(log, "w", encoding="utf-8") as fh:
        rc = subprocess.call(cmd, stdout=fh, stderr=subprocess.STDOUT)

    if rc == 3 and not args.dry_run:
        rescued = review_log_no_diff_base(log, repo, head)
        if rescued:
            mode_label = "incremental" if incremental else "full"
            print("review_exit=3 但 review.py 已确认 base..head 无文件差异；按 no-diff 跳过")
            print("out=%s" % out)
            record_no_diff(repo, key, rescued, head, branch_of(repo),
                           mode_label, log, "review-log")
            print("review_exit=0 log=%s" % log)
            return 0

    # Record the head only when the review actually ran to a verdict (0 approve,
    # 2 request_changes). Exit 3 means it never reviewed, so the next run must
    # still cover this head.
    if rc in (0, 2) and os.path.isdir(out) and not args.dry_run:
        data[key] = {"head": head, "at": datetime.now().isoformat(timespec="seconds"),
                     "branch": branch_of(repo),
                     "exit": rc, "mode": "incremental" if incremental else "full"}
        save(data)
    print("review_exit=%d log=%s" % (rc, log))
    return rc


if __name__ == "__main__":
    sys.exit(main())
