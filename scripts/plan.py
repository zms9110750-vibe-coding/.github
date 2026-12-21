#!/usr/bin/env python3
"""Build the packaging matrix from discovered, versioned projects."""

from __future__ import annotations

import json
import os
import re
import sys

from common import (
    append_summary,
    asset_file_name,
    die,
    error,
    log,
    node_platform_label,
    parse_string_list,
    self_contained_platform_support,
    write_outputs,
)


def _tfm_sort_key(tfm: str):
    match = re.match(r"^net(\d+)(?:\.(\d+))?", tfm)
    if not match:
        return (-1, -1, 0, tfm)
    generic = 0 if "-" not in tfm else -1
    return (int(match.group(1)), int(match.group(2) or 0), generic, tfm)


def _variants(stage: str, project: dict):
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


def main() -> int:
    stage = os.environ.get("STAGE", "").strip()
    language = os.environ.get("LANGUAGE", "").strip()
    mode = os.environ.get("MODE", "runtime-dependent").strip()
    purpose = os.environ.get("PURPOSE", "release").strip()
    if purpose not in ("compare", "release"):
        die(f"不支持的 purpose: {purpose!r}（允许 compare / release）")
    if mode not in ("runtime-dependent", "self-contained"):
        die(f"不支持的 mode: {mode!r}（允许 runtime-dependent / self-contained）")
    if language not in ("csharp", "js", "ts"):
        die(f"不支持的 language: {language!r}")
    if language in ("js", "ts") and mode == "self-contained":
        die("JS/TS 不内置 Node.js 运行时，不支持 self-contained 模式")
    raw_projects = os.environ.get("PROJECTS", "").strip()
    try:
        projects = json.loads(raw_projects)
    except json.JSONDecodeError as exc:
        die(f"projects 不是合法 JSON: {exc}")
    if not isinstance(projects, list) or not projects:
        die("没有发现可打包项目")
    raw_names = os.environ.get("PROJECT_NAMES", "").strip()
    if raw_names:
        try:
            project_names = json.loads(raw_names)
        except json.JSONDecodeError as exc:
            die(f"project-names 不是合法 JSON: {exc}")
        if not isinstance(project_names, list) or any(not isinstance(name, str) for name in project_names):
            die("project-names 必须是字符串数组")
        wanted = {name.strip() for name in project_names if name.strip()}
        if wanted:
            projects = [p for p in projects if str(p.get("name", "")).strip() in wanted]
            if not projects:
                die("project-names 没有匹配到任何项目")
    platforms = list(dict.fromkeys(parse_string_list(os.environ.get("PLATFORMS", "[]"), allow_comma=True)))

    release_modes = set()
    for project in projects:
        release_mode = project.get("releaseMode")
        if release_mode not in ("direct", "independent"):
            source = project.get("versionSource")
            if source in ("semver", "release"):
                release_mode = "independent"
            elif source == "value":
                release_mode = "direct"
            else:
                release_mode = ""
        release_modes.add(release_mode)
    if stage != "ci" and release_modes not in ({"direct"}, {"independent"}):
        die(f"不支持的发布方式组合: {sorted(release_modes)}")
    independent = stage != "ci" and release_modes == {"independent"}
    if purpose == "compare" and not independent:
        die("compare 计划只用于逻辑/元数据独立发布")

    matrix = []
    skipped = []
    seen_names = set()
    seen_assets = set()
    seen_compare_assets = set()
    compare_assets = {}
    index = 0

    for project in projects:
        name_key = str(project.get("name", "")).strip()
        if not name_key:
            die(f"项目缺少名字: {project.get('projectPath')}")
        if name_key in seen_names:
            die(f"发现重复的项目名，无法生成唯一产物附件名: {name_key}")
        seen_names.add(name_key)

        if language == "csharp":
            tfms = list(dict.fromkeys(project.get("targetFrameworks") or []))
            if not tfms:
                die(f"C# 项目缺少 TargetFramework/TargetFrameworks: {project['projectPath']}")
            if project.get("kind") == "library":
                # A single-target NuGet package has an unambiguous runtime
                # platform (its target framework).  A multi-target package
                # supports several runtime platforms and therefore omits the
                # platform segment (language degradation).
                library_platform = tfms[0] if len(tfms) == 1 else ""
                targets = [{
                    "kind": "csharp-library",
                    "extension": ".nupkg",
                    "platform": "",
                    "platformLabel": library_platform,
                    "targetFramework": "",
                }]
            elif mode == "runtime-dependent":
                targets = []
                for tfm in tfms:
                    targets.append({
                        "kind": "csharp-program-framework-dependent",
                        "extension": ".zip",
                        "platform": "",
                        "platformLabel": tfm,
                        "targetFramework": tfm,
                    })
            else:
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
                # A project whose requested platforms are all unsupported simply
                # contributes no artifacts; the reasons are reported below.  The
                # whole run fails only when no matrix entry can be produced.
                if not targets:
                    log(f"项目 {project['projectPath']} 在 platforms 中没有任何可产出的平台")
        else:
            targets = [{
                "kind": "js-package",
                "extension": ".tgz",
                "platform": "",
                "platformLabel": node_platform_label(project.get("enginesNode", "")),
                "targetFramework": "",
            }]

        if purpose == "compare":
            compare_version = str(
                project.get("compareVersion") or project.get("metadataVersion") or ""
            ).strip()
            if not compare_version:
                die(f"独立发布缺少比较版本: {project['projectPath']}")
            project_compare_assets = []
            for target in targets:
                compare_asset = asset_file_name(
                    project["name"], compare_version, target["platformLabel"], target["extension"]
                )
                if compare_asset in seen_compare_assets:
                    die(f"比较产物附件名冲突: {compare_asset}")
                seen_compare_assets.add(compare_asset)
                project_compare_assets.append(compare_asset)
                artifact_name = f"rel-cmp-{index:04d}"
                matrix.append({
                    "index": index,
                    "language": language,
                    "kind": target["kind"],
                    "mode": mode,
                    "variant": "cmp",
                    "version": compare_version,
                    "platform": target["platform"],
                    "platformLabel": target["platformLabel"],
                    "targetFramework": target["targetFramework"],
                    "assetName": compare_asset,
                    "artifactName": artifact_name,
                    "outputDirectory": "dist",
                    "retentionDays": 1,
                    "project": json.dumps(project, ensure_ascii=False, separators=(",", ":")),
                })
                index += 1
            compare_assets[name_key] = project_compare_assets

        variants = _variants(stage, project) if purpose == "release" else []
        for variant_name, version in variants:
            for target in targets:
                asset_name = asset_file_name(
                    project["name"], version, target["platformLabel"], target["extension"]
                )
                if asset_name in seen_assets:
                    die(f"产物附件名冲突: {asset_name}")
                seen_assets.add(asset_name)
                prefix = "ci" if stage == "ci" else "rel"
                artifact_name = f"{prefix}-{variant_name}-{index:04d}"
                matrix.append({
                    "index": index,
                    "language": language,
                    "kind": target["kind"],
                    "mode": mode,
                    "variant": variant_name,
                    "version": version,
                    "platform": target["platform"],
                    "platformLabel": target["platformLabel"],
                    "targetFramework": target["targetFramework"],
                    "assetName": asset_name,
                    "artifactName": artifact_name,
                    "outputDirectory": "dist",
                    "retentionDays": 90 if stage == "ci" else 1,
                    "project": json.dumps(project, ensure_ascii=False, separators=(",", ":")),
                })
                index += 1

    if not matrix:
        reasons = "; ".join(
            f"{item['projectPath']}/{item['platform']}: {item['reason']}" for item in skipped
        )
        die("没有任何平台能够产出打包产物" + (f": {reasons}" if reasons else ""))

    write_outputs({
        "matrix": json.dumps(matrix, ensure_ascii=False, separators=(",", ":")),
        "skipped": json.dumps(skipped, ensure_ascii=False, separators=(",", ":")),
        "compareAssets": json.dumps(compare_assets, ensure_ascii=False, separators=(",", ":")),
        "projects": json.dumps(projects, ensure_ascii=False, separators=(",", ":")),
        "artifactCount": str(len(matrix)),
    })
    lines = [
        f"### 打包计划 ({stage} / {purpose})",
        f"- 矩阵项: {len(matrix)}",
        f"- 项目: {len(projects)}",
    ]
    if purpose == "compare":
        compare_count = sum(1 for item in matrix if item.get("variant") == "cmp")
        lines.append(f"- 变更比较矩阵项: {compare_count}")
    if skipped:
        lines.append("- 跳过的平台:")
        for item in skipped:
            lines.append(
                f"  - {item['projectPath']} / {item['platform']}: {item['reason']}"
            )
    append_summary("\n".join(lines) + "\n")
    log(f"生成 {len(matrix)} 个打包矩阵项；跳过 {len(skipped)} 个平台")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        error(str(exc))
        append_summary(f"### 打包计划失败\n- 错误: {exc}\n")
        sys.exit(1)
