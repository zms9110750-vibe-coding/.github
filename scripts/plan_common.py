#!/usr/bin/env python3
"""Shared target resolution for compare and build plans."""

from __future__ import annotations

import json
import os
import re

from common import (
    die,
    log,
    node_platform_label,
    parse_string_list,
    self_contained_platform_support,
)


def env_context():
    stage = os.environ.get("STAGE", "").strip()
    language = os.environ.get("LANGUAGE", "").strip()
    mode = os.environ.get("MODE", "runtime-dependent").strip()
    if stage not in ("ci", "dev", "pre", "rc"):
        die(f"不支持的 stage: {stage!r}")
    if language not in ("csharp", "js", "ts"):
        die(f"不支持的 language: {language!r}")
    if mode not in ("runtime-dependent", "self-contained"):
        die(f"不支持的 mode: {mode!r}（允许 runtime-dependent / self-contained）")
    if language in ("js", "ts") and mode == "self-contained":
        die("JS/TS 不内置 Node.js 运行时，不支持 self-contained 模式")
    platforms = list(dict.fromkeys(parse_string_list(os.environ.get("PLATFORMS", "[]"), allow_comma=True)))
    return stage, language, mode, platforms


def load_projects(raw_names: str = ""):
    raw_projects = os.environ.get("PROJECTS", "").strip()
    try:
        projects = json.loads(raw_projects)
    except json.JSONDecodeError as exc:
        die(f"projects 不是合法 JSON: {exc}")
    if not isinstance(projects, list) or not projects:
        die("没有发现可打包项目")
    if raw_names.strip():
        try:
            names = json.loads(raw_names)
        except json.JSONDecodeError as exc:
            die(f"project-names 不是合法 JSON: {exc}")
        if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
            die("project-names 必须是字符串数组")
        wanted = {name.strip() for name in names if name.strip()}
        if not wanted:
            die("project-names 不能为空数组；不过滤项目请留空")
        projects = [project for project in projects if str(project.get("name", "")).strip() in wanted]
        if not projects:
            die("project-names 没有匹配到任何项目")
    return projects


def check_release_modes(projects, stage: str) -> bool:
    modes = set()
    for project in projects:
        mode = project.get("releaseMode")
        if mode not in ("direct", "independent"):
            source = project.get("versionSource")
            if source in ("semver", "release"):
                mode = "independent"
            elif source == "value":
                mode = "direct"
            else:
                mode = ""
        modes.add(mode)
    if stage != "ci" and modes not in ({"direct"}, {"independent"}):
        die(f"不支持的发布方式组合: {sorted(modes)}")
    return stage != "ci" and modes == {"independent"}


def _tfm_sort_key(tfm: str):
    match = re.match(r"^net(\d+)(?:\.(\d+))?", tfm)
    if not match:
        return (-1, -1, 0, tfm)
    generic = 0 if "-" not in tfm else -1
    return (int(match.group(1)), int(match.group(2) or 0), generic, tfm)


def resolve_targets(project, language, mode, platforms, skipped):
    if language == "csharp":
        tfms = list(dict.fromkeys(project.get("targetFrameworks") or []))
        if not tfms:
            die(f"C# 项目缺少 TargetFramework/TargetFrameworks: {project['projectPath']}")
        if project.get("kind") == "library":
            library_platform = tfms[0] if len(tfms) == 1 else ""
            return [{
                "kind": "csharp-library",
                "extension": ".nupkg",
                "platform": "",
                "platformLabel": library_platform,
                "targetFramework": "",
            }]
        if mode == "runtime-dependent":
            return [
                {
                    "kind": "csharp-program-framework-dependent",
                    "extension": ".zip",
                    "platform": "",
                    "platformLabel": tfm,
                    "targetFramework": tfm,
                }
                for tfm in tfms
            ]
        if not platforms:
            die(f"self-contained 模式需要 platforms 参数: {project['projectPath']}")
        ordered_tfms = sorted(tfms, key=_tfm_sort_key, reverse=True)
        targets = []
        for rid in platforms:
            chosen_tfm = ""
            skip_reason = ""
            for tfm in ordered_tfms:
                supported, reason = self_contained_platform_support(project, tfm, rid)
                if supported:
                    chosen_tfm = tfm
                    break
                if not skip_reason:
                    skip_reason = reason
            if not chosen_tfm:
                skipped.append({
                    "project": project["name"],
                    "projectPath": project["projectPath"],
                    "platform": rid,
                    "reason": skip_reason or "没有与平台兼容的目标框架",
                })
                continue
            runtime_label = chosen_tfm.split("-", 1)[0]
            targets.append({
                "kind": "csharp-program-self-contained",
                "extension": ".zip",
                "platform": rid,
                "platformLabel": f"{runtime_label}-{rid}",
                "targetFramework": chosen_tfm,
            })
        if not targets:
            log(f"项目 {project['projectPath']} 在 platforms 中没有任何可产出的平台")
        return targets
    return [{
        "kind": "js-package",
        "extension": ".tgz",
        "platform": "",
        "platformLabel": node_platform_label(project.get("enginesNode", "")),
        "targetFramework": "",
    }]


def release_variants(stage: str, project: dict):
    if stage == "ci":
        return [("main", project["stageVersion"])]
    if stage in ("dev", "pre"):
        return [("main", project["stageVersion"])]
    if stage == "rc":
        return [
            ("rc", project["stageVersion"]),
            ("draft", project["formalVersion"]),
        ]
    die(f"不支持的 stage: {stage}")
