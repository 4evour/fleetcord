"""Tests for tools/mr-lint.py (T402).

The tool has a hyphen in its name, so load it by path instead of importing it.
Network access is never used here: all checks take a description string.
"""

import importlib.util
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).resolve().parents[1] / "mr-lint.py"
spec = importlib.util.spec_from_file_location("mr_lint", MODULE_PATH)
mr_lint = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mr_lint)


def by_id(checks, check_id):
    return next(c for c in checks if c["id"] == check_id)


def verdict(description, title="feat(scope): 一句话说清改动 (#1)"):
    checks = mr_lint.lint_description(description, title)
    return checks, mr_lint.summarize(checks)


GOOD = """## 关联 Issue

Relates to Projects_MGMT/featuredesign#4072

## 改了什么

- `a.vue`：证书区显示受限提示

## 验证

- `npx vitest run tests/unit` → 54 文件 / 677 用例通过

## 已知限制

- 无
"""


def test_good_description_passes_with_exit_0():
    checks, summary = verdict(GOOD)
    assert summary["verdict"] == "pass"
    assert summary["exit_code"] == 0
    assert all(c["status"] == "pass" for c in checks)
    assert by_id(checks, "issue-link")["evidence"].startswith("Relates to")


def test_empty_description_fails_all_must_checks_with_exit_2():
    checks, summary = verdict("", title="fix")
    assert summary["exit_code"] == 2
    assert by_id(checks, "issue-link")["status"] == "fail"
    assert by_id(checks, "changes-section")["status"] == "fail"
    assert by_id(checks, "verify-section")["status"] == "fail"
    # warnings never change the exit code
    assert by_id(checks, "known-limits")["status"] == "warn"
    assert by_id(checks, "title")["status"] == "warn"


@pytest.mark.parametrize("line", [
    "Closes #4072",
    "Fixes #4072",
    "fixes #4072 and #4073",
    "Relates to #4072",
    "Relates to Projects_MGMT/featuredesign#4072",
    "Projects_MGMT/featuredesign #4072",
    "参见 Projects_MGMT/featuredesign#4072",
])
def test_issue_link_accepted_forms(line):
    checks, _ = verdict("## 关联\n\n%s\n" % line + GOOD.split("## 改了什么")[1])
    assert by_id(checks, "issue-link")["status"] == "pass", line


@pytest.mark.parametrize("line", [
    "见 #4072",
    "https://git.gobies.org/Projects_MGMT/featuredesign/-/issues/4072",
    "关联需求单：https://git.gobies.org/Projects_MGMT/featuredesign/-/issues/4072",
    "Closes the bug",  # keyword but no issue number
])
def test_issue_link_rejected_forms(line):
    checks, summary = verdict("## 改了什么\n\n改了点东西\n\n## 验证\n\n`pytest` 全过\n" + line)
    assert by_id(checks, "issue-link")["status"] == "fail", line
    assert summary["exit_code"] == 2


@pytest.mark.parametrize("heading", ["## 改动", "## 变更", "## 改了什么", "### 变更说明"])
def test_changes_section_accepted_forms(heading):
    description = GOOD.replace("## 改了什么", heading)
    checks, _ = verdict(description)
    assert by_id(checks, "changes-section")["status"] == "pass", heading


def test_changes_section_rejects_unlisted_heading():
    # Documented strictness: the gate recognizes exactly 改动 / 变更 / 改了什么.
    description = GOOD.replace("## 改了什么", "## 修改内容")
    checks, summary = verdict(description)
    assert by_id(checks, "changes-section")["status"] == "fail"
    assert summary["exit_code"] == 2


@pytest.mark.parametrize("command", [
    "`pytest -q` 全部通过",
    "`go test ./...` → ok",
    "`npx eslint` 0 告警",
    "`pnpm test:unit` 677 用例通过",
])
def test_verify_section_accepts_command_or_result(command):
    description = GOOD.replace("- `npx vitest run tests/unit` → 54 文件 / 677 用例通过", "- " + command)
    checks, _ = verdict(description)
    assert by_id(checks, "verify-section")["status"] == "pass", command


@pytest.mark.parametrize("body", [
    "都测过了，没问题",
    "见截图",
    "",
])
def test_verify_section_rejects_vague_body(body):
    description = GOOD.replace("- `npx vitest run tests/unit` → 54 文件 / 677 用例通过", body)
    checks, summary = verdict(description)
    assert by_id(checks, "verify-section")["status"] == "fail", body
    assert summary["exit_code"] == 2


def test_verify_section_does_not_reach_into_the_next_section():
    description = GOOD.replace(
        "- `npx vitest run tests/unit` → 54 文件 / 677 用例通过",
        "还没跑",
    ).replace("## 已知限制", "## 其他\n\n`pytest -q` 通过\n\n## 已知限制")
    checks, _ = verdict(description)
    assert by_id(checks, "verify-section")["status"] == "fail"


def test_negated_verification_heading_is_not_a_verification_section():
    description = GOOD.replace("## 验证", "## 未验证")
    checks, _ = verdict(description)
    assert by_id(checks, "verify-section")["status"] == "fail"


def test_subheading_does_not_shadow_the_real_verification_section():
    description = GOOD.replace(
        "## 验证", "### 验证截图\n\n![shot](x.png)\n\n## 验证"
    )
    checks, _ = verdict(description)
    assert by_id(checks, "verify-section")["status"] == "pass"


def test_heading_that_merely_starts_with_wu_is_still_verification():
    # "无头浏览器验证结果" is a real verification heading, not a negation.
    description = GOOD.replace("## 验证", "## 无头浏览器验证结果（Playwright Chromium）")
    checks, _ = verdict(description)
    assert by_id(checks, "verify-section")["status"] == "pass"


def test_missing_known_limits_only_warns():
    description = GOOD.replace("## 已知限制\n\n- 无\n", "")
    checks, summary = verdict(description)
    assert by_id(checks, "known-limits")["status"] == "warn"
    assert summary["exit_code"] == 0


@pytest.mark.parametrize("title", ["fix", "Fix.", "update", "修改", "修复", "bugfix", "fix bug"])
def test_bare_titles_warn(title):
    checks, summary = verdict(GOOD, title=title)
    assert by_id(checks, "title")["status"] == "warn"
    assert summary["exit_code"] == 0


@pytest.mark.parametrize("title", [
    "fix(result): 证书区区分受策略限与读取失败 (#4072)",
    "feat: 增加导出",
    "fix: 修复导出按钮",
])
def test_descriptive_titles_pass(title):
    checks, _ = verdict(GOOD, title=title)
    assert by_id(checks, "title")["status"] == "pass"


@pytest.mark.parametrize("url, project, iid", [
    ("https://git.gobies.org/fofa/core/frontend/fofa-frontend-v5/-/merge_requests/571",
     "fofa/core/frontend/fofa-frontend-v5", "571"),
    ("https://git.gobies.org/fofa/core/backend/backend/-/merge_requests/1275#note_1",
     "fofa/core/backend/backend", "1275"),
    ("https://git.gobies.org/group/proj/merge_requests/7", "group/proj", "7"),
])
def test_parse_mr_url(url, project, iid):
    _, parsed_project, parsed_iid = mr_lint.parse_mr_url(url)
    assert parsed_project == project
    assert parsed_iid == iid


def test_parse_mr_url_rejects_non_mr_url():
    with pytest.raises(RuntimeError):
        mr_lint.parse_mr_url("https://git.gobies.org/group/proj/-/issues/7")


def test_clean_url_never_echoes_credentials():
    assert mr_lint.clean_url("https://oauth2:secret-token@git.example/x/y") == "https://***@git.example/x/y"
