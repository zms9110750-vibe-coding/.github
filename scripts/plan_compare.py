#!/usr/bin/env python3
"""Build the compare-package matrix (independent releases only)."""

from __future__ import annotations

import json
import sys

from common import asset_file_name, append_summary, die, error, log, write_outputs
from plan_common import check_release_modes, env_context, load_projects, resolve_targets


def main() -> int:
    stage, language, mode, platforms = env_context()
    projects = load_projects("")
    independent = check_release_modes(projects, stage)
    if not independent:
        die("compare 计划只用于逻辑/元数据独立发布")

    matrix = []
    skipped = []
    seen_names = set()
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

        targets = resolve_targets(project, language, mode, platforms, skipped)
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

    if not matrix:
        reasons = "; ".join(
            f"{item['projectPath']}/{item['platform']}: {item['reason']}" for item in skipped
        )
        die("没有任何平台能够产出比较产物" + (f": {reasons}" if reasons else ""))

    write_outputs({
        "matrix": json.dumps(matrix, ensure_ascii=False, separators=(",", ":")),
        "skipped": json.dumps(skipped, ensure_ascii=False, separators=(",", ":")),
        "compareAssets": json.dumps(compare_assets, ensure_ascii=False, separators=(",", ":")),
        "projects": json.dumps(projects, ensure_ascii=False, separators=(",", ":")),
        "artifactCount": str(len(matrix)),
    })
    lines = [
        f"### 比较打包计划 ({stage})",
        f"- 矩阵项: {len(matrix)}",
        f"- 项目: {len(projects)}",
    ]
    if skipped:
        lines.append("- 跳过的平台:")
        for item in skipped:
            lines.append(
                f"  - {item['projectPath']} / {item['platform']}: {item['reason']}"
            )
    append_summary("\n".join(lines) + "\n")
    log(f"生成 {len(matrix)} 个比较打包矩阵项；跳过 {len(skipped)} 个平台")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        error(str(exc))
        append_summary(f"### 比较打包计划失败\n- 错误: {exc}\n")
        sys.exit(1)
