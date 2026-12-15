#!/usr/bin/env python3
"""fleetcord push receipts - the remote half of the push gate (T412).

Why receipts exist
------------------
`git push --no-verify` makes git skip the client pre-push hook completely, so a
hook has no way to see the flag and no way to stop the push.  The old
`SKIP_PUSH_GATE=1` switch was an honour-system skip: it printed one line and
returned 0.

The fix is structural instead of cosmetic:

  1. the client pre-push hook (`tools/prepush-gate.ps1`) refuses the bypass
     switches and the protected branches, and - only when `gate.py` really
     exited 0 - mints a short-lived, HMAC-signed *push receipt* for every ref
     it approved;
  2. the remote `pre-receive` hook (installed by `tools/remote-gate.py`) runs
     no matter what the client passes and refuses every branch update that has
     no valid receipt.

`--no-verify` therefore cannot help: it skips the hook that mints receipts, and
the receipt-less push is rejected on the receiving side.  `SKIP_PUSH_GATE` is
also rejected on the receiving side for local (file://) remotes because
`receive-pack` inherits the pusher's environment.

Receipts live next to the gate state:
    <FLEETCORD_HOME>/state/gate-hooks/receipts/<sha>-<branch>.json
The HMAC key:
    <FLEETCORD_HOME>/state/gate-hooks/receipt.key

Scope / honesty: this is a same-machine trust boundary.  A local administrator
who can read the key can forge a receipt, and an SSH/HTTPS GitLab remote cannot
read the local state directory at all.  On such a remote the server-side
protection (protected branches + required pipeline/AICR) is still the final
line; see docs/hard-gates.md, "残留缺口".

Exit codes: 0 = accepted, 1 = rejected, 2 = usage error (argparse).
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import hmac
import json
import os
import re
import sys
import time
from datetime import datetime

VERSION = 1
DEFAULT_TTL_SEC = 1800
CANONICAL_KEYS = (
    "v", "repo", "branch", "old", "new", "result", "allowPush", "iat", "exp",
)
DEFAULT_POLICY = {
    "version": 1,
    "requireReceipts": "all",
    "protectedBranches": ["main", "dev", "next/*"],
}
ZERO_SHA = re.compile(r"^0+$")
SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


# --------------------------------------------------------------------------
# paths / key
# --------------------------------------------------------------------------
def fleet_home(explicit: str = "") -> str:
    if explicit:
        return os.path.abspath(explicit)
    env = os.environ.get("FLEETCORD_HOME")
    if env and os.path.isdir(env):
        return os.path.abspath(env)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def state_dir(home: str) -> str:
    path = os.path.join(home, "state", "gate-hooks")
    os.makedirs(path, exist_ok=True)
    return path


def receipts_dir(home: str) -> str:
    path = os.path.join(state_dir(home), "receipts")
    os.makedirs(path, exist_ok=True)
    return path


def key_path(home: str) -> str:
    return os.path.join(state_dir(home), "receipt.key")


def load_key(home: str, create: bool = False) -> bytes:
    path = key_path(home)
    if os.path.isfile(path):
        try:
            raw = open(path, "r", encoding="ascii").read().strip()
            if len(raw) >= 32:
                return bytes.fromhex(raw)
        except (OSError, ValueError):
            pass
        if not create:
            return b""
        raise SystemExit("receipt key is unreadable: %s" % path)
    if not create:
        return b""
    key = os.urandom(32)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="ascii") as fh:
        fh.write(key.hex())
    os.replace(tmp, path)
    return key


def receipt_path(home: str, new_sha: str, branch: str) -> str:
    name = "%s-%s.json" % (SAFE_NAME.sub("_", new_sha)[:64],
                           SAFE_NAME.sub("_", branch)[:80])
    return os.path.join(receipts_dir(home), name)


# --------------------------------------------------------------------------
# signing
# --------------------------------------------------------------------------
def canonical(fields: dict) -> str:
    return "|".join(str(fields.get(k, "")) for k in CANONICAL_KEYS)


def sign(key: bytes, fields: dict) -> str:
    return hmac.new(key, canonical(fields).encode("utf-8"), hashlib.sha256).hexdigest()


def verify_mac(key: bytes, receipt: dict) -> bool:
    mac = receipt.get("mac")
    if not isinstance(mac, str) or not mac:
        return False
    return hmac.compare_digest(mac, sign(key, receipt))


# --------------------------------------------------------------------------
# policy
# --------------------------------------------------------------------------
def policy_path(remote: str) -> str:
    return os.path.join(os.path.abspath(remote), "fleetcord-gate.json")


def load_policy(remote: str) -> dict:
    policy = dict(DEFAULT_POLICY)
    path = policy_path(remote)
    if os.path.isfile(path):
        try:
            data = json.load(open(path, encoding="utf-8"))
            if isinstance(data, dict):
                policy.update(data)
        except (OSError, ValueError):
            pass
    return policy


def is_protected(branch: str, policy: dict) -> bool:
    patterns = policy.get("protectedBranches") or DEFAULT_POLICY["protectedBranches"]
    for pattern in patterns:
        pattern = str(pattern)
        if pattern == branch or fnmatch.fnmatchcase(branch, pattern):
            return True
    return False


# --------------------------------------------------------------------------
# logging
# --------------------------------------------------------------------------
def log_line(home: str, text: str) -> None:
    try:
        path = os.path.join(state_dir(home), "pre-receive.log")
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("%s %s\n" % (stamp, text))
        if os.path.getsize(path) > 262144:
            os.replace(path, path + ".1")
    except OSError:
        pass


# --------------------------------------------------------------------------
# mint
# --------------------------------------------------------------------------
def cmd_mint(args) -> int:
    home = fleet_home(args.home)
    key = load_key(home, create=True)
    iat = int(time.time())
    exp = iat + max(60, int(args.ttl))
    fields = {
        "v": VERSION,
        "repo": os.path.normcase(os.path.abspath(args.repo)).replace("/", "\\"),
        "branch": args.branch,
        "old": args.old.lower(),
        "new": args.new.lower(),
        "result": args.result,
        "allowPush": bool(args.allow_push),
        "iat": iat,
        "exp": exp,
    }
    receipt = dict(fields)
    receipt["mac"] = sign(key, fields)
    path = receipt_path(home, args.new, args.branch)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(receipt, fh, ensure_ascii=True, indent=2)
    os.replace(tmp, path)
    # opportunistic cleanup: receipts are useless after a day
    cutoff = time.time() - 86400
    try:
        for name in os.listdir(receipts_dir(home)):
            full = os.path.join(receipts_dir(home), name)
            try:
                if os.path.isfile(full) and os.path.getmtime(full) < cutoff:
                    os.remove(full)
            except OSError:
                pass
    except OSError:
        pass
    print(path)
    return 0


# --------------------------------------------------------------------------
# verify (called by the remote pre-receive hook)
# --------------------------------------------------------------------------
def _reject(reasons: list, line: str) -> int:
    for reason in reasons:
        sys.stderr.write("[fleet-gate] REJECT %s\n" % reason)
    sys.stderr.write("[fleet-gate] push rejected: %d ref update(s), %d problem(s)\n"
                     % (line, len(reasons)))
    sys.stderr.write("[fleet-gate] rule: a branch update needs a receipt minted by a gate that exited 0; "
                     "--no-verify / SKIP_PUSH_GATE cannot mint one. See docs/hard-gates.md\n")
    return 1


def cmd_verify(args) -> int:
    home = fleet_home(args.home)
    remote = os.path.abspath(args.remote)
    policy = load_policy(remote)
    require = str(policy.get("requireReceipts", "all")).lower()
    stdin_text = sys.stdin.read() if args.stdin is None else args.stdin
    updates = []
    for raw in stdin_text.splitlines():
        parts = raw.split()
        if len(parts) < 3:
            continue
        updates.append((parts[0].lower(), parts[1].lower(), parts[2]))

    bypass_env = [name for name in ("SKIP_PUSH_GATE", "SKIP_COMMIT_GATE")
                  if (os.environ.get(name) or "").strip()]
    allow_env = (os.environ.get("FLEET_ALLOW_PUSH") or "").strip() == "1"
    key = load_key(home, create=False)
    reasons = []
    accepted = []

    for old, new, ref in updates:
        if not ref.startswith("refs/heads/"):
            accepted.append("%s (not a branch)" % ref)
            continue
        branch = ref[len("refs/heads/"):]
        if ZERO_SHA.match(new):
            accepted.append("%s (delete)" % ref)
            continue
        if bypass_env:
            reasons.append("%s: bypass switch set (%s); a gate-skipping push is not accepted"
                           % (branch, ",".join(bypass_env)))
            continue
        if require == "off":
            accepted.append("%s (policy=off)" % branch)
            continue
        needs_receipt = (require == "all") or is_protected(branch, policy)
        if not needs_receipt:
            accepted.append("%s (policy=protected, not protected)" % branch)
            continue
        receipt = None
        path = receipt_path(home, new, branch)
        if os.path.isfile(path):
            try:
                receipt = json.load(open(path, encoding="utf-8"))
            except (OSError, ValueError):
                receipt = None
        if not isinstance(receipt, dict):
            reasons.append("%s %s: no gate receipt (client pre-push did not run or did not pass)"
                           % (branch, new[:12]))
            continue
        problem = None
        if not key:
            problem = "receipt key missing on the receiving side"
        elif receipt.get("v") != VERSION:
            problem = "unknown receipt version %r" % receipt.get("v")
        elif str(receipt.get("new", "")).lower() != new:
            problem = "receipt is for a different commit (%s)" % str(receipt.get("new"))[:12]
        elif str(receipt.get("old", "")).lower() != old:
            problem = "receipt is for a different remote base"
        elif receipt.get("branch") != branch:
            problem = "receipt is for branch %r" % receipt.get("branch")
        elif receipt.get("result") != "pass":
            problem = "gate result was %r, not pass" % receipt.get("result")
        elif int(receipt.get("exp", 0)) < int(time.time()):
            problem = "receipt expired (re-run the gate, then push again)"
        elif not verify_mac(key, receipt):
            problem = "receipt signature mismatch"
        if problem:
            reasons.append("%s %s: %s" % (branch, new[:12], problem))
            continue
        if is_protected(branch, policy) and not receipt.get("allowPush") and not allow_env:
            reasons.append("%s: protected branch requires FLEET_ALLOW_PUSH=1 when the gate runs"
                           % branch)
            continue
        accepted.append("%s %s" % (branch, new[:12]))

    log_line(home, "remote=%s updates=%d accepted=%d rejected=%d require=%s bypass=%s"
             % (remote.replace("\\", "/"), len(updates), len(accepted), len(reasons),
                require, ",".join(bypass_env) or "-"))
    if reasons:
        return _reject(reasons, len(updates))
    if updates:
        sys.stderr.write("[fleet-gate] accepted: %s\n" % ", ".join(accepted))
    return 0


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="fleetcord push receipts (T412)")
    sub = ap.add_subparsers(dest="cmd")

    mint = sub.add_parser("mint", help="mint a receipt after gate.py exited 0")
    mint.add_argument("--home", default="")
    mint.add_argument("--repo", required=True)
    mint.add_argument("--branch", required=True)
    mint.add_argument("--old", required=True, help="remote sha fed to pre-push (all-zero for new branch)")
    mint.add_argument("--new", required=True, help="local sha fed to pre-push")
    mint.add_argument("--result", default="pass")
    mint.add_argument("--allow-push", action="store_true",
                      help="FLEET_ALLOW_PUSH=1 released a protected branch")
    mint.add_argument("--ttl", type=int, default=DEFAULT_TTL_SEC)
    mint.set_defaults(func=cmd_mint)

    verify = sub.add_parser("verify", help="verify pre-receive stdin (remote side)")
    verify.add_argument("--home", default="")
    verify.add_argument("--remote", required=True, help="bare repo path")
    verify.add_argument("--stdin", default=None,
                        help="test seam: stdin text instead of reading stdin")
    verify.set_defaults(func=cmd_verify)
    return ap


def main(argv=None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    if not getattr(args, "func", None):
        ap.print_help()
        return 2
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
