#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""T430 - a base..head range with no file changes is not an unreviewed failure.

Covered here without ever invoking the real review model:

1. an empty-diff commit (tree == baseline tree) exits 0, records an explicit
   ``no-diff-skip`` entry with head/base/time/reason, and does not call
   review.py at all;
2. a real diff whose review exits 3 (timeout/crash) still returns 3 and does
   not record the head;
3. approve (0) and request_changes (2) still return their exit code and record
   the reviewed head exactly as before;
4. the exit-3 rescue only accepts review.py's own no-diff message after
   independently proving tree equality for the current head.

The fake review.py only writes a marker and a review.json; it never runs a
model. The real reference to review.py is absolute (``tools/gate.py``'s
``REVIEW``); tests monkeypatch it to the local fake script.
"""
import importlib.util
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1]
GATE = TOOLS / "gate.py"

pytestmark = pytest.mark.skipif(os.name != "nt", reason="fleetcord gate hooks are Windows-only")


FAKE_REVIEW = textwrap.dedent(
    """\
    import argparse
    import json
    import os
    import sys
    from pathlib import Path

    def main():
        ap = argparse.ArgumentParser()
        ap.add_argument("--out")
        args, _ = ap.parse_known_args()
        marker = os.environ.get("T430_REVIEW_CALLED")
        if marker:
            Path(marker).write_text("called", encoding="utf-8")
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        rc = int(os.environ.get("T430_REVIEW_EXIT", "0"))
        if rc in (0, 2):
            (out / "review.json").write_text(
                json.dumps({"recommendation": "approve" if rc == 0 else "request_changes"}),
                encoding="utf-8",
            )
        else:
            print("review: injected timeout/failure (no report)", file=sys.stderr)
        return rc

    if __name__ == "__main__":
        sys.exit(main())
    """
)


def _load_gate():
    spec = importlib.util.spec_from_file_location("t430_gate_under_test", GATE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(cmd, cwd, check=True):
    proc = subprocess.run(
        cmd, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=120,
    )
    if check and proc.returncode != 0:
        raise AssertionError(
            "command failed (%d): %s | stdout: %s | stderr: %s"
            % (proc.returncode, " ".join(map(str, cmd)), proc.stdout, proc.stderr)
        )
    return proc


def _git(repo, *args, check=True):
    return _run(["git", "-C", str(repo)] + list(args), repo, check=check)


@pytest.fixture()
def repo(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    _run(["git", "init", "-q", "--initial-branch=main", str(work)], tmp_path)
    _git(work, "config", "user.email", "t430@example.test")
    _git(work, "config", "user.name", "T430 Test")
    _git(work, "config", "core.hooksPath", ".git/hooks")
    _git(work, "config", "commit.gpgsign", "false")
    (work / "base.txt").write_text("base\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "init")
    _git(work, "checkout", "-q", "-b", "feature/nodiff")
    return work


@pytest.fixture()
def gate():
    return _load_gate()


@pytest.fixture()
def fake_review(tmp_path):
    path = tmp_path / "fake_review.py"
    path.write_text(FAKE_REVIEW, encoding="utf-8")
    return path


def _run_gate(monkeypatch, gate, repo, tmp_path, fake_review, exit_code, marker):
    state_dir = tmp_path / "state" / "gate-diagnose"
    state_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(gate, "ROOT", str(tmp_path))
    monkeypatch.setattr(gate, "STATE", str(state_dir / "reviewed.json"))
    monkeypatch.setattr(gate, "REVIEW", str(fake_review))
    monkeypatch.setenv("T430_REVIEW_EXIT", str(exit_code))
    monkeypatch.setenv("T430_REVIEW_CALLED", str(marker))
    monkeypatch.setattr(sys, "argv", ["gate.py", "--repo", str(repo), "--no-prelint"])
    return gate.main(), state_dir


def _state_entries(state_dir):
    path = state_dir / "reviewed.json"
    if not path.is_file():
        return []
    return list(json.loads(path.read_text(encoding="utf-8")).values())


def _commit_file(repo, name, text):
    (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "change " + name)
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def test_no_diff_commit_passes_and_records_without_calling_review(
    repo, gate, fake_review, monkeypatch, tmp_path
):
    _git(repo, "commit", "--allow-empty", "-q", "-m", "equivalent deploy")
    base = _git(repo, "merge-base", "main", "HEAD").stdout.strip()
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert _git(repo, "diff", "--stat", base, head).stdout.strip() == ""

    marker = tmp_path / "review-called"
    rc, state_dir = _run_gate(
        monkeypatch, gate, repo, tmp_path, fake_review, exit_code=3, marker=marker,
    )

    assert rc == 0
    assert not marker.exists(), "no-diff must be decided before invoking review.py"
    entries = _state_entries(state_dir)
    assert len(entries) == 1
    entry = entries[0]
    assert entry["head"] == head
    assert entry["base"] == base
    assert entry["at"]
    assert entry["result"] == "no-diff-skip"
    assert entry["skipped"] is True
    assert "无文件差异" in entry["reason"]
    logs = sorted(state_dir.glob("gate-*.log"))
    assert logs, "the gate log must carry the no-diff audit line"
    log_text = logs[-1].read_text(encoding="utf-8")
    assert "result=no-diff-skip" in log_text
    assert head in log_text and base in log_text


def test_real_diff_exit3_still_blocks_and_does_not_record_head(
    repo, gate, fake_review, monkeypatch, tmp_path
):
    head = _commit_file(repo, "changed.txt", "real change\n")
    marker = tmp_path / "review-called"
    rc, state_dir = _run_gate(
        monkeypatch, gate, repo, tmp_path, fake_review, exit_code=3, marker=marker,
    )

    assert rc == 3
    assert marker.exists(), "a real diff must go through review.py"
    assert all(entry.get("head") != head for entry in _state_entries(state_dir))
    logs = sorted(state_dir.glob("gate-*.log"))
    assert logs and "injected timeout/failure" in logs[-1].read_text(encoding="utf-8")


@pytest.mark.parametrize("verdict_exit", [0, 2])
def test_approve_and_request_changes_record_head_as_before(
    repo, gate, fake_review, monkeypatch, tmp_path, verdict_exit
):
    head = _commit_file(repo, "changed.txt", "real change\n")
    marker = tmp_path / "review-called"
    rc, state_dir = _run_gate(
        monkeypatch, gate, repo, tmp_path, fake_review,
        exit_code=verdict_exit, marker=marker,
    )

    assert rc == verdict_exit
    assert marker.exists()
    entries = _state_entries(state_dir)
    assert len(entries) == 1
    entry = entries[0]
    assert entry["head"] == head
    assert entry["exit"] == verdict_exit
    assert not entry.get("skipped")
    assert list((repo / ".git" / "local-review").glob("*/review.json"))


def test_review_log_rescue_requires_matching_head_and_tree(repo, gate, tmp_path):
    _git(repo, "commit", "--allow-empty", "-q", "-m", "equivalent deploy")
    base = _git(repo, "merge-base", "main", "HEAD").stdout.strip()
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    log = tmp_path / "review.log"

    log.write_text(
        "review: base..head 没有差异（%s..%s），没有可审查的提交。\n" % (base[:8], head[:8]),
        encoding="utf-8",
    )
    assert gate.review_log_no_diff_base(str(log), str(repo), head) == base

    log.write_text("review: timed out, no report\n", encoding="utf-8")
    assert gate.review_log_no_diff_base(str(log), str(repo), head) == ""

    stale_head = _git(repo, "rev-parse", "main").stdout.strip()
    log.write_text(
        "review: base..head 没有差异（%s..%s），没有可审查的提交。\n"
        % (base[:8], stale_head[:8]),
        encoding="utf-8",
    )
    assert gate.review_log_no_diff_base(str(log), str(repo), head) == ""


def test_same_git_tree_rejects_unresolvable_revs(repo, gate):
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert gate.same_git_tree(str(repo), "f" * 40, head) is False
    assert gate.same_git_tree(str(repo), head, head) is True


@pytest.mark.skipif(
    not Path(r"D:\local-review\review.py").is_file(),
    reason="local review.py is not present on this host",
)
def test_resolve_auto_base_reuses_review_py_without_model(repo, gate, monkeypatch):
    _git(repo, "commit", "--allow-empty", "-q", "-m", "equivalent deploy")
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    expected = _git(repo, "merge-base", "main", head).stdout.strip()

    def _no_fallback(*_args, **_kwargs):
        raise AssertionError("review.py resolver should be available; fallback was used")

    monkeypatch.setattr(gate, "auto_base_fallback", _no_fallback)
    assert gate.resolve_auto_base(str(repo), head) == expected
