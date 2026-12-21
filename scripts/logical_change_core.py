#!/usr/bin/env python3
"""Shared logical-release API comparison loop for language-specific entrypoints."""

from __future__ import annotations

import json
import os

from common import (
    append_summary,
    die,
    find_baseline_tag,
    get_tags,
    is_strict_semver,
    list_releases,
    log,
    logical_bump,
    split_version,
    write_outputs,
)


def load_projects():
    try:
        projects = json.loads(os.environ.get("PROJECTS", "") or "[]")
    except json.JSONDecodeError as exc:
        die(f"projects 不是合法 JSON: {exc}")
    if not isinstance(projects, list) or not projects:
        die("没有项目版本信息，无法进行逻辑发版比较")
    return projects


def execute(projects, language, compare_project) -> int:
    releases = list_releases()
    tags = get_tags()
    results = {}
    lines = [f"### 逻辑发版比较 ({language})"]
    for project in projects:
        raw = str(project.get("version") or "").strip()
        if not raw:
            die(f"项目缺少版本元数据: {project['projectPath']}")
        if not is_strict_semver(raw):
            die(f"逻辑发版需要项目元数据版本是标准语义化版本: {project['projectPath']} -> {raw}")
        core, _metadata = split_version(raw)
        tag = find_baseline_tag(project, raw, releases, tags)
        if not tag:
            die(
                f"找不到描述项目版本 {raw} 的 tag/Release，无法进行逻辑发版: "
                f"{project['projectPath']}"
            )
        change = compare_project(project, tag, releases, tags)
        new_core = logical_bump(core, change)
        results[project["projectPath"]] = {
            "change": change,
            "baselineTag": tag,
            "newCore": new_core,
        }
        log(f"逻辑发版: {project['projectPath']} 基线 {raw} ({tag}) 变化={change}")
        lines.append(f"- `{project.get('name', project['projectPath'])}`: {change} -> `{new_core}`")
    write_outputs({
        "logicalChanges": json.dumps(results, ensure_ascii=False, separators=(",", ":")),
    })
    append_summary("\n".join(lines) + "\n")
    return 0
