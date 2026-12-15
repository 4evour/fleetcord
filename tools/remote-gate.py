#!/usr/bin/env python3
"""Install / remove the remote-side pre-receive push gate (T412).

The client pre-push hook is skippable: `git push --no-verify` never runs it.
The pre-receive hook runs inside `git receive-pack` on the receiving side, so
no client flag can skip it.  It verifies the HMAC push receipts minted by the
client gate (see tools/gate_receipt.py) and rejects every branch update that
has no valid receipt.

Usage:
    python tools/remote-gate.py install  <bare-repo>
    python tools/remote-gate.py install  <bare-repo> --require-receipts all
    python tools/remote-gate.py install  <bare-repo> --protected-branches main,dev,next/*
    python tools/remote-gate.py status   <bare-repo>
    python tools/remote-gate.py uninstall <bare-repo>

Notes:
  * `--require-receipts all`       every branch update needs a receipt (default)
  * `--require-receipts protected` only main / dev / next/* need one
  * `--require-receipts off`       receipts are not enforced (bypass switches
                                   are still rejected for local transports)
  * The installer sets the bare repo's local `core.hooksPath` to its own
    `hooks/` dir when a global hooksPath would otherwise hide our hook.  The
    previous value is stored in fleetcord-gate.json and restored on uninstall.

This is a local/same-machine trust boundary.  For a real GitLab remote the
equivalent control is server-side branch protection + required pipeline/AICR;
see docs/hard-gates.md.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
GATE_RECEIPT = os.path.join(HERE, "gate_receipt.py")
MARKER = "fleetcord-gate-hook"
POLICY_NAME = "fleetcord-gate.json"
DEFAULT_PROTECTED = ["main", "dev", "next/*"]


def _git(repo: str, *args: str) -> str:
    proc = subprocess.run(["git", "-C", repo] + list(args), capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (" ".join(args), (proc.stderr or proc.stdout).strip()))
    return proc.stdout.strip()


def _git_quiet(repo: str, *args: str) -> str:
    proc = subprocess.run(["git", "-C", repo] + list(args), capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _norm(path: str, base: str) -> str:
    if not path:
        return ""
    if not os.path.isabs(path):
        path = os.path.join(base, path)
    return os.path.normcase(os.path.normpath(path))


def _fwd(path: str) -> str:
    return path.replace("\\", "/")


def bare_root(path: str) -> str:
    root = os.path.abspath(path)
    if not os.path.isdir(root):
        raise SystemExit("not a directory: %s" % root)
    try:
        if _git(root, "rev-parse", "--is-bare-repository") != "true":
            raise SystemExit("not a bare repository: %s\n"
                             "(a pre-receive gate belongs on the receiving side; "
                             "worktrees clone from it)" % root)
    except RuntimeError as exc:
        raise SystemExit("not a git repository: %s (%s)" % (root, exc))
    return root


def hooks_dir(root: str) -> str:
    return os.path.join(root, "hooks")


def policy_path(root: str) -> str:
    return os.path.join(root, POLICY_NAME)


def load_policy(root: str) -> dict:
    path = policy_path(root)
    if os.path.isfile(path):
        try:
            data = json.load(open(path, encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
    return {}


def save_policy(root: str, data: dict) -> None:
    path = policy_path(root)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def render_hook(root: str) -> bytes:
    python = _fwd(sys.executable)
    gate = _fwd(GATE_RECEIPT)
    installer = _fwd(os.path.join(HERE, "remote-gate.py"))
    lines = [
        "#!/bin/sh",
        "# %s: pre-receive (remote side, T412)  installed %s"
        % (MARKER, datetime.now().astimezone().isoformat(timespec="seconds")),
        "# remote: %s" % _fwd(root),
        "# gate:   %s" % gate,
        "# undo:   python \"%s\" uninstall \"%s\"" % (installer, _fwd(root)),
        "#",
        "# 这个钩子在远端执行：客户端的 --no-verify / SKIP_PUSH_GATE 无法跳过它。",
        "# 分支更新必须带上门禁通过后签发的回执，否则拒收（见 docs/hard-gates.md）。",
        "export PYTHONUTF8=1",
        "exec \"%s\" \"%s\" verify --remote \"%s\"" % (python, gate, _fwd(root)),
        "",
    ]
    return "\n".join(lines).encode("utf-8")


def _write_bytes(path: str, data: bytes) -> None:
    with open(path, "wb") as fh:
        fh.write(data)
    try:
        os.chmod(path, 0o755)
    except OSError:
        pass


def install(root: str, require: str, protected: list, force_policy: bool) -> int:
    root = bare_root(root)
    hooks = hooks_dir(root)
    os.makedirs(hooks, exist_ok=True)
    target = os.path.join(hooks, "pre-receive")

    policy = load_policy(root)
    previous = policy.get("_previousHooksPath", "")
    current = _git_quiet(root, "config", "--get", "core.hooksPath")
    if _norm(current, root) != _norm(hooks, root):
        if not previous:
            policy["_previousHooksPath"] = current
        _git(root, "config", "core.hooksPath", _fwd(hooks))
        print("core.hooksPath: %s -> %s" % (current or "(unset)", _fwd(hooks)))
    else:
        print("core.hooksPath: 已指向 %s" % _fwd(hooks))

    backup = ""
    if os.path.isfile(target):
        old = open(target, "rb").read().decode("utf-8", "replace")
        if MARKER in old:
            print("pre-receive: 已是 fleetcord 远端门禁，原地刷新")
        else:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup = "pre-receive.bak-%s" % stamp
            suffix = 1
            while os.path.exists(os.path.join(hooks, backup)):
                backup = "pre-receive.bak-%s-%d" % (stamp, suffix)
                suffix += 1
            shutil.copy2(target, os.path.join(hooks, backup))
            print("pre-receive: 备份既有钩子 -> %s" % backup)
    _write_bytes(target, render_hook(root))

    if force_policy or not os.path.isfile(policy_path(root)):
        policy.update({
            "version": 1,
            "requireReceipts": require,
            "protectedBranches": protected,
            "installedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
            "installedBy": "tools/remote-gate.py",
        })
    else:
        print("policy: 保留既有 %s（加 --force-policy 覆盖）" % POLICY_NAME)
    save_policy(root, policy)

    print("远端门禁已安装:")
    print("  bare:        %s" % _fwd(root))
    print("  pre-receive: %s" % _fwd(target))
    print("  policy:      %s (requireReceipts=%s, protected=%s)"
          % (_fwd(policy_path(root)), policy.get("requireReceipts"),
             ",".join(policy.get("protectedBranches") or [])))
    print("  receipts:    <FLEETCORD_HOME>/state/gate-hooks/receipts  key: receipt.key")
    print("验证: git push 一次会看到 \"[fleet-gate] accepted\"；"
          "加 --no-verify 或设置 SKIP_PUSH_GATE 会被 \"[fleet-gate] REJECT\" 拒收。")
    return 0


def uninstall(root: str) -> int:
    root = bare_root(root)
    hooks = hooks_dir(root)
    target = os.path.join(hooks, "pre-receive")
    policy = load_policy(root)
    if os.path.isfile(target):
        text = open(target, "rb").read().decode("utf-8", "replace")
        if MARKER in text:
            restored = ""
            for name in sorted(os.listdir(hooks), reverse=True):
                if name.startswith("pre-receive.bak-"):
                    restored = name
                    break
            if restored:
                os.replace(os.path.join(hooks, restored), target)
                print("pre-receive: 已恢复备份 %s" % restored)
            else:
                os.remove(target)
                print("pre-receive: 已删除（没有备份）")
        else:
            print("pre-receive: 不是 fleetcord 钩子，保持原样")
    else:
        print("pre-receive: 未安装")
    previous = policy.get("_previousHooksPath", None)
    current = _git_quiet(root, "config", "--get", "core.hooksPath")
    if _norm(current, root) == _norm(hooks, root):
        if previous:
            _git(root, "config", "core.hooksPath", previous)
            print("core.hooksPath: 恢复为 %s" % previous)
        else:
            _git_quiet(root, "config", "--unset", "core.hooksPath")
            print("core.hooksPath: 已移除（回到继承值）")
    if policy:
        policy.pop("_previousHooksPath", None)
        policy["uninstalledAt"] = datetime.now().astimezone().isoformat(timespec="seconds")
        save_policy(root, policy)
    print("卸载完成。策略文件 %s 保留（如需彻底清理请手动删除）。" % POLICY_NAME)
    return 0


def status(root: str) -> int:
    root = bare_root(root)
    hooks = hooks_dir(root)
    target = os.path.join(hooks, "pre-receive")
    policy = load_policy(root)
    installed = os.path.isfile(target) and MARKER in open(target, "rb").read().decode("utf-8", "replace")
    raw = _git_quiet(root, "config", "--get", "core.hooksPath")
    print("bare:            %s" % _fwd(root))
    print("hooks dir:       %s" % _fwd(hooks))
    print("pre-receive:     %s" % ("installed" if installed else "not installed"))
    print("core.hooksPath:  %s" % (raw or "(unset)"))
    print("requireReceipts: %s" % policy.get("requireReceipts", "(no policy)"))
    print("protected:       %s" % ",".join(policy.get("protectedBranches") or DEFAULT_PROTECTED))
    home = os.environ.get("FLEETCORD_HOME") or os.path.dirname(HERE)
    key = os.path.join(home, "state", "gate-hooks", "receipt.key")
    rdir = os.path.join(home, "state", "gate-hooks", "receipts")
    count = len([n for n in os.listdir(rdir) if n.endswith(".json")]) if os.path.isdir(rdir) else 0
    print("receipt key:     %s" % ("present" if os.path.isfile(key) else "missing"))
    print("receipts:        %d file(s) in %s" % (count, _fwd(rdir)))
    return 0 if installed else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="fleetcord remote pre-receive push gate (T412)")
    sub = ap.add_subparsers(dest="cmd")

    p_install = sub.add_parser("install")
    p_install.add_argument("repo", help="bare repository path")
    p_install.add_argument("--require-receipts", choices=("all", "protected", "off"), default="all")
    p_install.add_argument("--protected-branches", default=",".join(DEFAULT_PROTECTED))
    p_install.add_argument("--force-policy", action="store_true")
    p_install.set_defaults(func=lambda a: install(
        a.repo, a.require_receipts,
        [x.strip() for x in a.protected_branches.split(",") if x.strip()],
        a.force_policy))

    p_uninstall = sub.add_parser("uninstall")
    p_uninstall.add_argument("repo")
    p_uninstall.set_defaults(func=lambda a: uninstall(a.repo))

    p_status = sub.add_parser("status")
    p_status.add_argument("repo")
    p_status.set_defaults(func=lambda a: status(a.repo))

    args = ap.parse_args(argv)
    if not getattr(args, "func", None):
        ap.print_help()
        return 2
    return args.func(args)


if __name__ == "__main__":
    # Git and CI capture the CLI as UTF-8, even on Windows with a legacy code page.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    sys.exit(main())
