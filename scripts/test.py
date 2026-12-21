#!/usr/bin/env python3
"""Run test projects independently of the required compile check."""

from __future__ import annotations

import os
import sys
import xml.etree.ElementTree as ET

from common import (
    append_summary,
    die,
    dotnet_env,
    error,
    find_workspace_root,
    install_node_dependencies,
    log,
    make_temp_dir,
    parse_list_env_safe,
    read_json_file,
    repo_root,
    run,
    run_package_script,
    tail,
    warn,
    write_outputs,
)
from discover import discover_csharp, discover_js


def _count_trx_passed(results_dir: str) -> int:
    passed = 0
    if not os.path.isdir(results_dir):
        return 0
    for current, _dirs, names in os.walk(results_dir):
        for name in names:
            if not name.endswith(".trx"):
                continue
            path = os.path.join(current, name)
            try:
                tree = ET.parse(path)
            except (OSError, ET.ParseError):
                warn(f"无法解析测试结果: {path}")
                continue
            for element in tree.iter():
                if element.tag.split("}", 1)[-1] == "UnitTestResult":
                    if element.attrib.get("outcome") == "Passed":
                        passed += 1
    return passed


def test_csharp(paths) -> int:
    _products, tests = discover_csharp(paths)
    passed_total = 0
    failures = []
    for project in tests:
        results_dir = make_temp_dir("org-dotgithub-test-results-")
        log(f"运行测试: {project['projectPath']}")
        proc = run(
            [
                "dotnet", "test", os.path.join(repo_root(), project["projectPath"]),
                "-c", "Release",
                "--nologo",
                "--logger", "trx",
                "--results-directory", results_dir,
            ],
            cwd=repo_root(),
            env=dotnet_env(),
            check=False,
        )
        passed = _count_trx_passed(results_dir)
        passed_total += passed
        if proc.returncode != 0:
            failures.append(f"{project['projectPath']}（通过 {passed} 个）")
            warn(f"测试未全部通过: {project['projectPath']}；通过 {passed} 个")
            output = (proc.stdout or "") + (proc.stderr or "")
            log(tail(output, 30))

    lines = ["### 测试 (C#)", f"- 测试通过数: {passed_total}"]
    if not tests:
        lines.append("- 没有测试项目就没有测试")
    elif failures:
        lines.append("- 未全部通过: " + "; ".join(failures))
    else:
        lines.append("- 全部测试通过")
    append_summary("\n".join(lines) + "\n")
    write_outputs({"tests-passed": str(passed_total)})
    return 1 if failures else 0


def _project_scripts(project_dir: str):
    data = read_json_file(os.path.join(project_dir, "package.json"))
    scripts = data.get("scripts") if isinstance(data, dict) else None
    if not isinstance(scripts, dict):
        return {}
    return {
        name: value
        for name, value in scripts.items()
        if isinstance(value, str) and value.strip()
    }


def test_js(language: str, paths) -> int:
    products, _tests = discover_js(paths)
    if not products:
        append_summary(f"### 测试 ({language.upper()})\n- 未发现 JS/TS 项目\n")
        write_outputs({"tests-passed": "0"})
        return 0

    root = repo_root()
    targets = []
    for project in products:
        project_dir = os.path.join(root, project["directory"])
        scripts = _project_scripts(project_dir)
        if not any(name in scripts for name in ("test", "smoke")):
            log(f"没有 test/smoke 脚本，跳过: {project['projectPath']}")
            continue
        workspace = find_workspace_root(project_dir, root)
        targets.append((project, project_dir, workspace, scripts))

    if not targets:
        append_summary(
            f"### 测试 ({language.upper()})\n"
            "- 没有定义 test/smoke 脚本，按没有测试处理\n"
        )
        write_outputs({"tests-passed": "0"})
        return 0

    failures = []
    failure_heads = []
    workspace_errors = {}
    for workspace in sorted({item[2] for item in targets}):
        try:
            install_node_dependencies(workspace)
        except RuntimeError as exc:
            workspace_errors[workspace] = str(exc)
            failure_heads.append("依赖安装失败")
            failures.append(
                f"依赖安装失败 ({workspace})\n```\n{tail(str(exc), 40)}\n```"
            )

    ran_scripts = 0
    for project, project_dir, workspace, scripts in targets:
        if workspace in workspace_errors:
            continue
        build_failed = False
        if "build" in scripts:
            log(f"运行 build 脚本: {project['projectPath']}")
            try:
                run_package_script(project_dir, workspace, "build")
            except RuntimeError as exc:
                build_failed = True
                warn(f"build 脚本失败: {project['projectPath']}: {exc}")
                failure_heads.append(f"{project['projectPath']} 的 build 失败")
                failures.append(
                    f"{project['projectPath']} 的 build 失败\n```\n{tail(str(exc), 40)}\n```"
                )
        if build_failed:
            continue
        for script_name in ("test", "smoke"):
            if script_name not in scripts:
                continue
            ran_scripts += 1
            log(f"运行 {script_name} 脚本: {project['projectPath']}")
            try:
                run_package_script(project_dir, workspace, script_name)
            except RuntimeError as exc:
                warn(f"{script_name} 脚本失败: {project['projectPath']}: {exc}")
                failure_heads.append(f"{project['projectPath']} 的 {script_name} 失败")
                failures.append(
                    f"{project['projectPath']} 的 {script_name} 失败\n```\n{tail(str(exc), 40)}\n```"
                )

    lines = [
        f"### 测试 ({language.upper()})",
        f"- 测试项目数: {len(targets)}",
        f"- 测试脚本数: {ran_scripts}",
    ]
    if failures:
        lines.append("- 失败: " + "; ".join(failure_heads))
        for item in failures:
            lines.extend(["", item])
    else:
        lines.append("- 全部测试脚本通过")
    append_summary("\n".join(lines) + "\n")
    write_outputs({"tests-passed": "0"})
    return 1 if failures else 0


def main() -> int:
    language = os.environ.get("LANGUAGE", "").strip()
    paths = parse_list_env_safe("PATHS")
    if language == "csharp":
        return test_csharp(paths)
    if language in ("js", "ts"):
        return test_js(language, paths)
    die(f"不支持的 language: {language!r}")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        error(str(exc))
        append_summary(f"### 测试\n- 错误: {exc}\n")
        sys.exit(1)
