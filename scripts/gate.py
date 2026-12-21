#!/usr/bin/env python3
"""GitHub event gate and version-object/context resolution.

This flow only decides whether a stage applies and which version source/context
it should use.  It does not install toolchains, inspect project metadata or
compute project versions.
"""

from __future__ import annotations

import os
import sys

from common import (
    api_request,
    append_summary,
    die,
    error,
    event_name,
    is_valid_metadata,
    is_version_like,
    load_event,
    log,
    repo_owner_name,
    repo_path,
    write_outputs,
)


class Skip(Exception):
    """A normal 'do not trigger' condition."""


def _labels(primary):
    result = []
    for label in (primary or {}).get("labels") or []:
        if isinstance(label, dict):
            name = label.get("name")
        else:
            name = label
        if isinstance(name, str):
            result.append(name)
    return result


def _classify_version_object(name: str):
    if not isinstance(name, str):
        return None
    if name.lower() == "semver":
        return "semver", "semver"
    if name.lower() == "release":
        return "release", "release"
    if is_version_like(name):
        return "value", name
    return None


def _metadata_from_labels(labels):
    metadata = []
    for name in labels:
        if not name.startswith("+"):
            continue
        candidate = name[1:]
        if is_valid_metadata(candidate):
            metadata.append(candidate)
    return metadata


def _primary_from_event(stage: str, event: dict):
    name = event_name()
    if name == "workflow_dispatch":
        if stage not in ("ci", "dev", "pre", "rc"):
            raise Skip(f"未支持的 stage: {stage}")
        return "manual", {}
    action = event.get("action")
    if stage == "ci":
        if name != "pull_request" or action != "closed":
            raise Skip("ci 阶段只在 PR 合并时触发")
        pr = event.get("pull_request") or {}
        if not isinstance(pr, dict) or pr.get("merged") is not True:
            raise Skip("ci 阶段只在 PR 合并时触发")
        return "pr", pr
    if stage == "dev":
        if name != "pull_request" or action != "closed":
            raise Skip("dev 阶段只在 PR 合并时触发")
        pr = event.get("pull_request") or {}
        if not isinstance(pr, dict) or pr.get("merged") is not True:
            raise Skip("dev 阶段只在 PR 合并时触发")
        return "pr", pr
    if stage == "pre":
        if name != "issues" or action != "closed":
            raise Skip("pre 阶段只在 issue 关闭时触发")
        issue = event.get("issue") or {}
        if not isinstance(issue, dict):
            raise Skip("无法读取 issue 事件")
        return "issue", issue
    if stage == "rc":
        if name != "milestone" or action != "closed":
            raise Skip("rc 阶段只在里程碑关闭时触发")
        milestone = event.get("milestone") or {}
        if not isinstance(milestone, dict):
            raise Skip("无法读取 milestone 事件")
        return "milestone", milestone
    raise Skip(f"未支持的 stage: {stage}")


def _milestone_is_full(owner: str, repo: str, number) -> bool:
    milestone = api_request("GET", repo_path(owner, repo, f"milestones/{number}"))
    if not isinstance(milestone, dict):
        return False
    return milestone.get("open_issues", 1) == 0 and milestone.get("closed_issues", 0) > 0


def _resolve_metadata_override():
    raw = os.environ.get("VERSION_METADATA", "").strip()
    if not raw:
        return None
    candidate = raw[1:] if raw.startswith("+") else raw
    if not is_valid_metadata(candidate):
        die(f"version-metadata 不是合法的版本元数据: {raw}")
    return candidate


def _event_metadata_labels(primary) -> list:
    return _metadata_from_labels(_labels(primary))


def _single_label_metadata(labels):
    unique = []
    for item in labels:
        if item not in unique:
            unique.append(item)
    if len(unique) > 1:
        raise Skip(f"多个 + 元数据 label 冲突: {', '.join('+' + x for x in unique)}")
    return unique[0] if unique else None


def _determine_version_source(stage, primary_kind, primary, explicit_source, version_input, label_meta):
    labels = _labels(primary) if primary_kind in ("pr", "issue") else []
    if primary_kind == "manual" and explicit_source == "auto" and not version_input:
        raise Skip("手动触发 dev/pre/rc 需要填写 version 或显式 version-source")
    if explicit_source != "auto":
        if explicit_source == "value":
            if not version_input:
                die("version-source=value 需要 version 参数")
            if not is_version_like(version_input):
                raise Skip(f"version 不是有效版本字符串: {version_input}")
            return "value", version_input, _single_label_metadata(label_meta)
        if explicit_source in ("semver", "release"):
            metadata = _single_label_metadata(label_meta) if label_meta else None
            return explicit_source, explicit_source, metadata
        die(f"不支持的 version-source: {explicit_source}")

    if version_input:
        classified = _classify_version_object(version_input)
        if classified is None:
            raise Skip(f"version 不是合法版本作用对象: {version_input}")
        source, name = classified
        return source, name, _single_label_metadata(label_meta)

    if stage == "rc":
        title = primary.get("title") or ""
        classified = _classify_version_object(title)
        if classified is None:
            raise Skip(f"里程碑名字不是版本作用对象: {title}")
        source, name = classified
        return source, name, _single_label_metadata(label_meta)

    candidates = []
    for label in labels:
        if label.startswith("+"):
            continue
        classified = _classify_version_object(label)
        if classified:
            candidates.append((classified[0], label, classified[1]))

    milestone = primary.get("milestone")
    primary_milestone_number = None
    if isinstance(milestone, dict):
        primary_milestone_number = milestone.get("number")
        title = milestone.get("title") or ""
        classified = _classify_version_object(title)
        if classified is None:
            raise Skip(f"里程碑名字不是版本作用对象: {title}")
        candidates.append((classified[0], title, classified[1]))

    canonical = {item[2] for item in candidates}
    if not candidates:
        raise Skip("没有版本作用对象（里程碑或版本 label）")
    if len(canonical) > 1:
        raise Skip("版本作用对象名字不相同（里程碑与版本 label 冲突）")
    source, name, _canonical = candidates[0]
    return source, name, _single_label_metadata(label_meta)


def main() -> int:
    stage = os.environ.get("STAGE", "").strip()
    if stage not in ("ci", "dev", "pre", "rc"):
        die(f"不支持的 stage: {stage!r}")
    explicit_source = (os.environ.get("VERSION_SOURCE", "auto") or "auto").strip().lower()
    if explicit_source not in ("auto", "semver", "release", "value"):
        die(f"不支持的 version-source: {explicit_source}")
    version_input = os.environ.get("VERSION", "").strip()
    metadata_override = _resolve_metadata_override() if stage != "ci" else None

    event = load_event()
    primary_kind, primary = _primary_from_event(stage, event)
    owner, repo = repo_owner_name()

    primary_milestone_number = None
    primary_milestone_title = ""
    if stage in ("dev", "pre") and primary_kind != "manual":
        milestone = primary.get("milestone") if isinstance(primary, dict) else None
        if isinstance(milestone, dict):
            primary_milestone_number = milestone.get("number")
            primary_milestone_title = milestone.get("title") or ""
        if stage == "pre":
            if not isinstance(milestone, dict) or primary_milestone_number is None:
                raise Skip("pre 阶段的 issue 必须带有里程碑")
            if not _milestone_is_full(owner, repo, primary_milestone_number):
                raise Skip("里程碑进度未满")
    if stage == "rc" and primary_kind != "manual":
        primary_milestone_number = primary.get("number")
        primary_milestone_title = primary.get("title") or ""

    label_meta = _event_metadata_labels(primary) if primary_kind in ("pr", "issue") else []

    if stage == "ci":
        source = "project"
        object_name = ""
        effective_meta_override = None
    else:
        source, object_name, label_metadata = _determine_version_source(
            stage, primary_kind, primary, explicit_source, version_input, label_meta
        )
        if metadata_override is not None:
            effective_meta_override = metadata_override
        elif label_metadata is not None:
            effective_meta_override = label_metadata
        else:
            effective_meta_override = None

    if stage == "ci":
        release_mode = ""
    elif source in ("semver", "release"):
        release_mode = "independent"
    else:
        release_mode = "direct"

    write_outputs({
        "skip": "false",
        "reason": "",
        "versionSource": source,
        "versionObject": object_name if stage != "ci" else "",
        "effectiveMetadata": effective_meta_override or "",
        "releaseMode": release_mode,
        "milestoneNumber": "" if primary_milestone_number is None else str(primary_milestone_number),
        "milestoneTitle": primary_milestone_title,
    })
    log(f"门禁通过（stage={stage}, source={source}, releaseMode={release_mode or '-'}）")
    append_summary(
        f"### 触发门禁 ({stage})\n"
        f"- 版本来源: {source}\n"
        + (f"- 版本作用对象: `{object_name}`\n" if object_name else "")
        + (f"- 发布方式: {release_mode}\n" if release_mode else "")
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Skip as exc:
        log(f"不触发: {exc}")
        write_outputs({
            "skip": "true",
            "reason": str(exc),
            "versionSource": "",
            "versionObject": "",
            "effectiveMetadata": "",
            "releaseMode": "",
            "milestoneNumber": "",
            "milestoneTitle": "",
        })
        append_summary(f"### 不触发\n- 原因: {exc}\n")
        sys.exit(0)
    except Exception as exc:  # noqa: BLE001
        error(str(exc))
        append_summary(f"### 触发门禁失败\n- 错误: {exc}\n")
        sys.exit(1)
