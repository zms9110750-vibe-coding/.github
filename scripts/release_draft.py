#!/usr/bin/env python3
"""Create or update formal release drafts from prepared artifacts."""

from __future__ import annotations

import json
import os
import sys

from common import (
    append_summary,
    die,
    error,
    files_in,
    log,
    repo_owner_name,
)
from release_common import create_or_update_draft, plan_operations


def main() -> int:
    try:
        projects = json.loads(os.environ.get("PROJECTS", "") or "[]")
    except json.JSONDecodeError as exc:
        die(f"projects 不是合法 JSON: {exc}")
    if not isinstance(projects, list) or not projects:
        die("没有项目版本信息，无法创建正式版草稿")
    raw_names = os.environ.get("PROJECT_NAMES", "")
    if raw_names.strip():
        try:
            project_names = json.loads(raw_names)
        except json.JSONDecodeError as exc:
            die(f"project-names 不是合法 JSON: {exc}")
        if not isinstance(project_names, list) or any(not isinstance(name, str) for name in project_names):
            die("project-names 必须是字符串数组")
        wanted = {name.strip() for name in project_names if name.strip()}
        projects = [project for project in projects if str(project.get("name") or "").strip() in wanted]
        if not projects:
            append_summary("### rc 正式版草稿\n- 没有已发布预览的项目，不创建草稿\n")
            return 0
    target_sha = os.environ.get("TARGET_SHA", "").strip()
    if not target_sha:
        die("缺少 target-sha")
    files = files_in(os.environ.get("FILES_DIRECTORY", "").strip())
    owner, repo = repo_owner_name()

    operations = plan_operations(
        projects, files, "formalVersion", marker=True, draft_prefix=True
    )
    created = []
    skipped = []
    errors = []
    for operation in operations:
        label = operation["name"] or operation["tag"]
        if not operation["files"]:
            skipped.append(label)
            log(f"没有可用产物，跳过正式版草稿: {label}")
            continue
        try:
            log(f"创建或更新正式版草稿: {operation['tag']}")
            draft_id = create_or_update_draft(
                owner, repo, target_sha=target_sha, operation=operation
            )
            created.append((operation, draft_id))
        except Exception as exc:  # noqa: BLE001 - continue other product lines
            errors.append(exc)
            error(f"创建正式版草稿失败: {label}: {exc}")

    lines = ["### rc 正式版草稿"]
    if created:
        for operation, draft_id in created:
            label = operation["name"] or operation["tag"]
            lines.append(
                f"- `{label}`: `{operation['tag']}` (#{draft_id})"
            )
    else:
        lines.append("- 未创建")
    if skipped:
        lines.append("- 缺少产物跳过: " + ", ".join(f"`{item}`" for item in skipped))
    append_summary("\n".join(lines) + "\n")
    if errors:
        raise errors[0]
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        error(str(exc))
        append_summary(f"### 正式版草稿失败\n- 错误: {exc}\n")
        sys.exit(1)
