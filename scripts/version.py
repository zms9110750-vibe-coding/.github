#!/usr/bin/env python3
"""Compute project versions from pre-resolved gate context and logical changes."""

from __future__ import annotations

import json
import os
import sys

from common import (
    append_summary,
    die,
    error,
    get_tags,
    is_strict_semver,
    join_version,
    list_releases,
    log,
    parse_bool,
    split_version,
    stage_sequence,
    validate_base_version,
    write_outputs,
)


def main() -> int:
    stage = os.environ.get("STAGE", "").strip()
    if stage not in ("ci", "dev", "pre", "rc"):
        die(f"不支持的 stage: {stage!r}")
    try:
        projects = json.loads(os.environ.get("PROJECTS", "") or "[]")
    except json.JSONDecodeError as exc:
        die(f"projects 不是合法 JSON: {exc}")
    if not isinstance(projects, list) or not projects:
        die("没有发现可打包项目")

    source = os.environ.get("SOURCE", "").strip()
    version_object = os.environ.get("VERSION_OBJECT", "").strip()
    effective_metadata = os.environ.get("EFFECTIVE_METADATA", "").strip()
    release_mode = os.environ.get("RELEASE_MODE", "").strip()
    semver_required = parse_bool(os.environ.get("SEMVER", "false"))
    run_number = os.environ.get("RUN_NUMBER", "").strip()
    if stage == "ci" and not run_number:
        die("ci 需要 run-number")
    if source not in ("project", "value", "release", "semver") or (
        stage != "ci" and source == "project"
    ):
        die(f"不支持的版本来源: {source}")

    try:
        logical_changes = json.loads(os.environ.get("LOGICAL_CHANGES", "") or "{}")
    except json.JSONDecodeError as exc:
        die(f"logical-changes 不是合法 JSON: {exc}")
    if not isinstance(logical_changes, dict):
        die("logical-changes 必须是 JSON 对象")

    releases = list_releases() if stage != "ci" else []
    tags = get_tags() if stage != "ci" else []

    resolved = []
    for project in projects:
        raw = str(project.get("version") or "").strip()
        embedded_meta = ""

        if stage == "ci":
            if not raw:
                die(f"ci 阶段需要项目元数据版本: {project['projectPath']}")
            core, embedded_meta = split_version(raw)
            validate_base_version(core, semver_required, f"项目 {project['projectPath']} 的版本")
            metadata = embedded_meta
            formal_version = join_version(core, metadata)
            stage_version = join_version(f"{core}-ci.{run_number}", metadata)
        else:
            if source == "value":
                core, embedded_meta = split_version(version_object)
                validate_base_version(core, semver_required, f"version {version_object}")
            elif source == "release":
                if not raw:
                    die(f"项目缺少版本元数据: {project['projectPath']}")
                core, embedded_meta = split_version(raw)
                validate_base_version(core, semver_required, f"项目 {project['projectPath']} 的版本")
            elif source == "semver":
                change = logical_changes.get(project["projectPath"])
                if not isinstance(change, dict) or not change.get("newCore"):
                    die(f"缺少逻辑发版比较结果: {project['projectPath']}")
                core = str(change["newCore"])
                embedded_meta = split_version(raw)[1] if raw else ""
                validate_base_version(core, True, f"逻辑发版结果 {project['projectPath']}")
            else:
                die(f"未支持的版本来源: {source}")

            metadata = effective_metadata or embedded_meta
            formal_version = join_version(core, metadata)
            if semver_required and not is_strict_semver(formal_version):
                die(f"生成的标准语义化版本不合法: {formal_version}")
            n = stage_sequence(
                core, stage, tags, releases,
                project.get("name", "") if release_mode == "independent" else "",
            )
            stage_version = join_version(f"{core}-{stage}.{n}", metadata)
            if semver_required and not is_strict_semver(stage_version):
                die(f"生成的标准语义化阶段版本不合法: {stage_version}")

        compare_version = formal_version if stage != "ci" and source == "release" else raw
        enriched = dict(project)
        enriched.update({
            "versionSource": source,
            "releaseMode": release_mode,
            "metadataVersion": raw,
            "compareVersion": compare_version,
            "versionObject": version_object if stage != "ci" else "",
            "versionCore": core,
            "metadata": metadata,
            "formalVersion": formal_version,
            "stageVersion": stage_version,
            "version": stage_version,
        })
        resolved.append(enriched)

    write_outputs({
        "projects": json.dumps(resolved, ensure_ascii=False, separators=(",", ":")),
        "versionSource": source,
        "releaseMode": release_mode,
        "versionObject": version_object if stage != "ci" else "",
    })
    log(f"版本解析完成（stage={stage}, source={source}）")
    for project in resolved:
        log(
            f"  - {project['projectPath']}: formal={project['formalVersion']} "
            f"stage={project['stageVersion']}"
        )
    append_summary(
        f"### 版本解析 ({stage})\n"
        f"- 版本来源: {source}\n"
        + "".join(
            f"- `{project['name']}`: `{project['stageVersion']}`"
            + (f" -> 正式版 `{project['formalVersion']}`" if stage == "rc" else "")
            + "\n"
            for project in resolved
        )
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        error(str(exc))
        append_summary(f"### 版本解析失败\n- 错误: {exc}\n")
        sys.exit(1)
