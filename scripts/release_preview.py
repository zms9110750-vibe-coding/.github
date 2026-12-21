#!/usr/bin/env python3
"""Create preview releases from prepared artifacts."""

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
    write_outputs,
)
from release_common import create_release, plan_operations


def main() -> int:
    stage = os.environ.get("STAGE", "").strip()
    try:
        projects = json.loads(os.environ.get("PROJECTS", "") or "[]")
    except json.JSONDecodeError as exc:
        die(f"projects 不是合法 JSON: {exc}")
    if not isinstance(projects, list) or not projects:
        die("没有项目版本信息，无法发布")
    target_sha = os.environ.get("TARGET_SHA", "").strip()
    if not target_sha:
        die("缺少 target-sha")
    files = files_in(os.environ.get("FILES_DIRECTORY", "").strip())
    owner, repo = repo_owner_name()

    operations = plan_operations(projects, files, "stageVersion", marker=False)
    created = []
    skipped = []
    errors = []
    for operation in operations:
        label = operation["name"] or operation["tag"]
        if not operation["files"]:
            skipped.append(label)
            log(f"没有可用产物，跳过预览发布: {label}")
            continue
        try:
            log(f"创建 {stage} 预览发布: {operation['tag']}")
            release = create_release(
                owner, repo,
                target_sha=target_sha,
                tag=operation["tag"],
                title=operation["title"],
                body_text=operation["body"],
                files=operation["files"],
                draft=False,
            )
            log(f"已创建预览发布: {release.get('html_url') or operation['tag']}")
            created.append((operation, release))
        except Exception as exc:  # noqa: BLE001 - continue other product lines
            errors.append(exc)
            error(f"创建预览发布失败: {label}: {exc}")

    published = []
    for operation, _release in created:
        if operation["name"]:
            published.append(operation["name"])
        else:
            published.extend(
                str(project.get("name") or "").strip()
                for project in operation["projects"]
                if str(project.get("name") or "").strip()
            )
    write_outputs({
        "publishedProjects": json.dumps(published, ensure_ascii=False, separators=(",", ":")),
    })
    lines = [f"### {stage} 预览发布"]
    if created:
        for operation, release in created:
            label = operation["name"] or operation["tag"]
            lines.append(f"- `{label}`: `{operation['tag']}` (#{release.get('id')})")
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
        append_summary(f"### 预览发布失败\n- 错误: {exc}\n")
        sys.exit(1)
