#!/usr/bin/env python3
"""Create the pre compile-failure milestone issue."""

from __future__ import annotations

import os
import sys

from common import (
    api_request,
    append_summary,
    error,
    log,
    now_date,
    repo_owner_name,
    repo_path,
    warn,
)


def main() -> int:
    owner, repo = repo_owner_name()
    run_url = os.environ.get("RUN_URL", "").strip()
    milestone_number = os.environ.get("MILESTONE_NUMBER", "").strip()
    milestone_title = os.environ.get("MILESTONE_TITLE", "").strip()
    lines = [
        "pre 阶段有项目编译失败，已跳过失败项目并继续发布其余成功产物。",
        "",
        f"- 工作流运行: {run_url}",
    ]
    if milestone_title:
        lines.append(f"- 触发本次 pre 的里程碑: {milestone_title}")
    if milestone_number:
        lines.append(f"- 里程碑编号: {milestone_number}")
    lines.append("")
    lines.append("请修复编译问题后重新触发 pre 发布。")
    payload = {
        "title": f"pre 发布编译失败 ({now_date()})",
        "body": "\n".join(lines) + "\n",
    }
    if milestone_number:
        try:
            payload["milestone"] = int(milestone_number)
        except (TypeError, ValueError):
            warn(f"里程碑编号不是数字，无法设置到 issue: {milestone_number}")
    else:
        warn("缺少触发本次 pre 的里程碑编号，issue 未设置里程碑")
    issue = api_request("POST", repo_path(owner, repo, "issues"), data=payload)
    if isinstance(issue, dict) and issue.get("html_url"):
        log(f"已创建编译失败 issue: {issue['html_url']}")
    append_summary(
        "### pre 编译失败 issue\n"
        f"- 已创建: {issue.get('html_url') if isinstance(issue, dict) else '是'}\n"
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        error(str(exc))
        append_summary(f"### pre 编译失败 issue 创建失败\n- 错误: {exc}\n")
        sys.exit(1)
