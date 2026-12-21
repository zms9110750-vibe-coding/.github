#!/usr/bin/env python3
"""Build the release/ci build-package matrix."""

from __future__ import annotations

import json
import os
import sys

from common import asset_file_name, append_summary, die, error, log, write_outputs
from plan_common import (
    check_release_modes,
    env_context,
    load_projects,
    release_variants,
    resolve_targets,
)


def main() -> int:
    stage, language, mode, platforms = env_context()
    projects = load_projects(os.environ.get("PROJECT_NAMES", ""))
    check_release_modes(projects, stage)

    matrix = []
    skipped = []
    seen_names = set()
    seen_assets = set()
    index = 0

    for project in projects:
        name_key = str(project.get("name", "")).strip()
        if not name_key:
            die(f"项目缺少名字: {project.get('projectPath')}")
        if name_key in seen_names:
            die(f"发现重复的项目名，无法生成唯一产物附件名: {name_key}")
        seen_names.add(name_key)

        targets = resolve_targets(project, language, mode, platforms, skipped)
        for variant_name, version in release_variants(stage, project):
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
        "projects": json.dumps(projects, ensure_ascii=False, separators=(",", ":")),
        "artifactCount": str(len(matrix)),
    })
    lines = [
        f"### 构建打包计划 ({stage})",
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
    log(f"生成 {len(matrix)} 个构建打包矩阵项；跳过 {len(skipped)} 个平台")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        error(str(exc))
        append_summary(f"### 构建打包计划失败\n- 错误: {exc}\n")
        sys.exit(1)
