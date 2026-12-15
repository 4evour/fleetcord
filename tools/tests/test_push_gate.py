#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""T412 - the local push gate cannot be bypassed with --no-verify / SKIP_*.

What is covered
---------------
1. a normal ``git push`` whose gate exits 0 is allowed (a receipt is minted);
2. ``SKIP_PUSH_GATE=1 git push --no-verify`` is rejected (remote pre-receive);
3. ``git push --no-verify`` alone is rejected: the skipped client hook cannot
   mint a receipt, so the remote refuses the branch update;
4. ``SKIP_COMMIT_GATE=1`` is rejected by the client hook before the gate runs;
5. ``main`` / ``dev`` / ``next/*`` need ``FLEET_ALLOW_PUSH=1``; the release
   still has to pass the gate, and the protected push is then allowed;
6. a gate that exits 2 blocks the push.

The tests build a throw-away bare "remote" plus a temporary FLEETCORD_HOME with
a stub ``tools/gate.py`` that just exits with ``$FAKE_GATE_EXIT`` (default 0).
That keeps the tests about the hook wiring, not about review.py, and never
touches a real remote or the real fleetcord registry.

Windows only: the hooks are PowerShell scripts invoked through Git for Windows'
sh, exactly like the installed hooks in production.
"""
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

TOOLS = Path(__file__).resolve().parents[1]
PREPUSH = TOOLS / "prepush-gate.ps1"
RECEIPT = TOOLS / "gate_receipt.py"
REMOTE_GATE = TOOLS / "remote-gate.py"


def _powershell():
    for name in ("pwsh", "powershell"):
        found = shutil.which(name)
        if found:
            return found
    candidate = Path(os.environ.get("SystemRoot", "C:/Windows")) / (
        "System32/WindowsPowerShell/v1.0/powershell.exe")
    return str(candidate) if candidate.is_file() else ""


PS = _powershell()
pytestmark = [
    pytest.mark.skipif(os.name != "nt", reason="fleetcord gate hooks are Windows-only"),
    pytest.mark.skipif(not PS, reason="no PowerShell available"),
    pytest.mark.skipif(not PREPUSH.is_file() or not RECEIPT.is_file(), reason="gate tools missing"),
]

FAKE_GATE = textwrap.dedent(
    """\
    import os
    import sys
    marker = os.environ.get("FAKE_GATE_MARKER")
    if marker:
        print(marker)
    sys.exit(int(os.environ.get("FAKE_GATE_EXIT", "0")))
    """
)

HOOK_TEMPLATE = textwrap.dedent(
    """\
    #!/bin/sh
    # fleetcord-gate-hook: pre-push (T412 test fixture)
    STDIN_CACHE=$(mktemp 2>/dev/null) || STDIN_CACHE=""
    if [ -n "$STDIN_CACHE" ]; then
      cat > "$STDIN_CACHE"
    fi
    if [ -n "$STDIN_CACHE" ]; then
      "{ps}" -NoProfile -ExecutionPolicy Bypass -File "{gate}" "$@" < "$STDIN_CACHE"
    else
      "{ps}" -NoProfile -ExecutionPolicy Bypass -File "{gate}" "$@"
    fi
    RC=$?
    [ -n "$STDIN_CACHE" ] && rm -f "$STDIN_CACHE"
    exit "$RC"
    """
)


def _run(cmd, cwd, env, timeout=180, check=False):
    proc = subprocess.run(
        cmd, cwd=str(cwd), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )
    if check and proc.returncode != 0:
        raise AssertionError(
            "command failed (%d): %s\nstdout: %s\nstderr: %s"
            % (proc.returncode, " ".join(map(str, cmd)), proc.stdout, proc.stderr))
    return proc


def _git(repo, *args, env, check=True):
    return _run(["git", "-C", str(repo)] + list(args), repo, env, check=check)


def _base_env(tmp_path, fake_home):
    env = dict(os.environ)
    drop = {
        "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX",
        "SKIP_PUSH_GATE", "SKIP_COMMIT_GATE", "FLEET_ALLOW_PUSH",
        "FLEET_NO_VERIFY", "FLEETCORD_GATE_PRINT_CMD", "FLEET_GIT_PUSH_ARGS",
        "GIT_PUSH_ARGS", "FLEET_GIT_ARGS", "FAKE_GATE_EXIT", "FAKE_GATE_MARKER",
    }
    for key in list(env):
        if key in drop or key.startswith("SKIP_"):
            env.pop(key, None)
    env["FLEETCORD_HOME"] = str(fake_home)
    env["GIT_CONFIG_GLOBAL"] = str(tmp_path / "gitconfig-global")
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_AUTHOR_NAME"] = env["GIT_COMMITTER_NAME"] = "T412 Test"
    env["GIT_AUTHOR_EMAIL"] = env["GIT_COMMITTER_EMAIL"] = "t412@example.test"
    return env


def _install_client_hook(work):
    hook = work / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(
        HOOK_TEMPLATE.format(ps=PS.replace("\\", "/"), gate=str(PREPUSH).replace("\\", "/")),
        encoding="utf-8", newline="\n",
    )
    os.chmod(hook, 0o755)


def _head(repo, env):
    return _git(repo, "rev-parse", "HEAD", env=env).stdout.strip()


def _remote_sha(origin, ref, env):
    proc = _git(origin, "rev-parse", "--verify", "--quiet", ref, env=env, check=False)
    return proc.stdout.strip() if proc.returncode == 0 else ""


@pytest.fixture()
def sandbox(tmp_path):
    fake_home = tmp_path / "fake-fleet"
    (fake_home / "tools").mkdir(parents=True)
    (fake_home / "tools" / "gate.py").write_text(FAKE_GATE, encoding="utf-8")

    env = _base_env(tmp_path, fake_home)
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"

    _run(["git", "init", "-q", "--bare", str(origin)], tmp_path, env, check=True)
    _run(["git", "init", "-q", "--initial-branch=main", str(work)], tmp_path, env, check=True)
    _git(work, "config", "user.email", "t412@example.test", env=env)
    _git(work, "config", "user.name", "T412 Test", env=env)
    # The host may have a global core.hooksPath; pin this repo to its own dir.
    _git(work, "config", "core.hooksPath", ".git/hooks", env=env)

    (work / "package.json").write_text("{}\n", encoding="utf-8")
    (work / "app").mkdir()
    (work / "app" / "index.ts").write_text("export const ok = true\n", encoding="utf-8")
    _git(work, "add", "-A", env=env)
    _git(work, "commit", "-q", "-m", "init", env=env)
    _git(work, "checkout", "-q", "-b", "feature/gate-test", env=env)
    _git(work, "remote", "add", "origin", str(origin), env=env)

    _install_client_hook(work)
    installed = _run([sys.executable, str(REMOTE_GATE), "install", str(origin)], tmp_path, env)
    assert installed.returncode == 0, installed.stderr + installed.stdout

    return SimpleNamespace(tmp=tmp_path, fake=fake_home, env=env, origin=origin, work=work)


def push(sandbox, *args, extra_env=None):
    env = dict(sandbox.env)
    if extra_env:
        env.update(extra_env)
    return _run(["git", "-C", str(sandbox.work), "push"] + list(args), sandbox.work, env)


def _output(proc):
    return (proc.stdout or "") + "\n" + (proc.stderr or "")


def test_remote_gate_install_writes_utf8_to_legacy_windows_pipe(tmp_path):
    env = _base_env(tmp_path, tmp_path)
    env["PYTHONIOENCODING"] = "cp1252"
    origin = tmp_path / "origin.git"
    _run(["git", "init", "-q", "--bare", str(origin)], tmp_path, env, check=True)
    installed = _run([sys.executable, str(REMOTE_GATE), "install", str(origin)], tmp_path, env)
    assert installed.returncode == 0, _output(installed)
    assert "远端门禁已安装" in installed.stdout


# ---------------------------------------------------------------------------
# allow path
# ---------------------------------------------------------------------------
def test_normal_push_with_passing_gate_is_allowed(sandbox):
    proc = push(sandbox, "origin", "feature/gate-test")
    assert proc.returncode == 0, _output(proc)
    assert _remote_sha(sandbox.origin, "refs/heads/feature/gate-test", sandbox.env) == _head(sandbox.work, sandbox.env)
    receipts = list((sandbox.fake / "state" / "gate-hooks" / "receipts").glob("*.json"))
    assert receipts, "a passing gate must mint a push receipt"
    assert "accepted" in _output(proc).lower()


# ---------------------------------------------------------------------------
# reject paths
# ---------------------------------------------------------------------------
def test_skip_push_gate_with_no_verify_is_rejected(sandbox):
    before = _remote_sha(sandbox.origin, "refs/heads/feature/gate-test", sandbox.env)
    proc = push(sandbox, "--no-verify", "origin", "feature/gate-test",
                extra_env={"SKIP_PUSH_GATE": "1"})
    out = _output(proc)
    assert proc.returncode != 0, out
    assert "[fleet-gate]" in out and "REJECT" in out, out
    assert _remote_sha(sandbox.origin, "refs/heads/feature/gate-test", sandbox.env) == before


def test_no_verify_alone_is_rejected_because_no_receipt_is_minted(sandbox):
    before = _remote_sha(sandbox.origin, "refs/heads/feature/gate-test", sandbox.env)
    proc = push(sandbox, "--no-verify", "origin", "feature/gate-test")
    out = _output(proc)
    assert proc.returncode != 0, out
    assert "no gate receipt" in out, out
    assert _remote_sha(sandbox.origin, "refs/heads/feature/gate-test", sandbox.env) == before


def test_skip_commit_gate_is_rejected_by_client_hook(sandbox):
    proc = push(sandbox, "origin", "feature/gate-test",
                extra_env={"SKIP_COMMIT_GATE": "1"})
    out = _output(proc)
    assert proc.returncode != 0, out
    assert "DENY rule=skip-env" in out, out
    assert "SKIP_COMMIT_GATE" in out, out


def test_protected_branch_needs_fleet_allow_push(sandbox):
    denied = push(sandbox, "origin", "HEAD:refs/heads/dev")
    out = _output(denied)
    assert denied.returncode != 0, out
    assert "DENY rule=protected-branch" in out, out
    assert _remote_sha(sandbox.origin, "refs/heads/dev", sandbox.env) == ""

    allowed = push(sandbox, "origin", "HEAD:refs/heads/dev",
                   extra_env={"FLEET_ALLOW_PUSH": "1"})
    assert allowed.returncode == 0, _output(allowed)
    assert _remote_sha(sandbox.origin, "refs/heads/dev", sandbox.env) == _head(sandbox.work, sandbox.env)


def test_gate_failure_blocks_push(sandbox):
    proc = push(sandbox, "origin", "feature/gate-test",
                extra_env={"FAKE_GATE_EXIT": "2"})
    out = _output(proc)
    assert proc.returncode != 0, out
    assert "review_exit=2" in out, out
    assert _remote_sha(sandbox.origin, "refs/heads/feature/gate-test", sandbox.env) == ""


def test_gate_unreviewed_exit3_blocks_push(sandbox):
    proc = push(sandbox, "origin", "feature/gate-test",
                extra_env={"FAKE_GATE_EXIT": "3"})
    out = _output(proc)
    assert proc.returncode != 0, out
    assert "review_exit=3" in out, out
    assert _remote_sha(sandbox.origin, "refs/heads/feature/gate-test", sandbox.env) == ""


def test_no_diff_pass_is_marked_in_prepush_log(sandbox):
    proc = push(sandbox, "origin", "feature/gate-test",
                extra_env={
                    "FAKE_GATE_MARKER": "gate_result=no-diff base=%s head=%s reason=base..head 无文件差异"
                    % ("a" * 40, _head(sandbox.work, sandbox.env)),
                })
    out = _output(proc)
    assert proc.returncode == 0, out
    assert "no-diff" in out, out
    log = sandbox.fake / "state" / "gate-hooks" / "prepush.log"
    text = log.read_text(encoding="utf-8")
    assert "result=pass" in text and "reason=no-diff" in text, text


# ---------------------------------------------------------------------------
# receipt crypto, without git
# ---------------------------------------------------------------------------
def test_receipt_signature_is_checked(tmp_path):
    home = tmp_path / "home"
    env = dict(os.environ)
    env["FLEETCORD_HOME"] = str(home)
    sha = "a" * 40
    minted = _run([
        sys.executable, str(RECEIPT), "mint", "--home", str(home),
        "--repo", str(tmp_path), "--branch", "feature/x",
        "--old", "0" * 40, "--new", sha,
    ], tmp_path, env)
    assert minted.returncode == 0, minted.stderr + minted.stdout
    receipt = Path(minted.stdout.strip())
    assert receipt.is_file()

    line = "%s %s %s\n" % ("0" * 40, sha, "refs/heads/feature/x")
    ok = _run([sys.executable, str(RECEIPT), "verify", "--home", str(home),
               "--remote", str(tmp_path / "remote.git"), "--stdin", line], tmp_path, env)
    assert ok.returncode == 0, ok.stderr

    data = receipt.read_text(encoding="utf-8")
    receipt.write_text(data.replace('"mac": "', '"mac": "00'), encoding="utf-8")
    bad = _run([sys.executable, str(RECEIPT), "verify", "--home", str(home),
                "--remote", str(tmp_path / "remote.git"), "--stdin", line], tmp_path, env)
    assert bad.returncode != 0
    assert "signature mismatch" in bad.stderr
