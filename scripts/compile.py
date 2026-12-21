#!/usr/bin/env python3
"""PR compile check.

Builds/type-checks every discovered project (including test projects).  Test
execution is a separate flow; this flow only decides the required compile gate.
"""

from __future__ import annotations

import os
import sys

from common import (
    append_summary,
    die,
    dotnet_env,
    error,
    find_local_tsc,
    find_workspace_root,
    install_node_dependencies,
    js_source_files,
    log,
    parse_list_env_safe,
    read_json_file,
    repo_root,
    run,
    run_package_script,
    tail,
)
from discover import discover_csharp, discover_js


def _build_csharp(project_path: str) -> tuple[bool, str]:
    proc = run(
        [
            "dotnet", "build", project_path,
            "-c", "Release",
            "--nologo",
            "-v:minimal",
            "-p:EnableWindowsTargeting=true",
        ],
        cwd=repo_root(),
        env=dotnet_env(),
        check=False,
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        return False, tail(output)
    return True, ""


def compile_csharp(paths) -> int:
    products, tests = discover_csharp(paths)
    if not products and not tests:
        die("未发现任何 C# 项目")
    all_projects = list(products) + list(tests)
    failures = []
    for project in all_projects:
        label = "测试项目" if project.get("isTest") else "可打包项目"
        log(f"编译{label}: {project['projectPath']}")
        ok, output = _build_csharp(os.path.join(repo_root(), project["projectPath"]))
        if not ok:
            failures.append(f"编译失败: {project['projectPath']}\n```\n{output}\n```")

    result_ok = not failures
    lines = ["### 编译检查 (C#)", f"- 结果: {'通过' if result_ok else '失败'}"]
    lines.append(f"- 可打包项目: {len(products)}")
    lines.append(f"- 测试项目: {len(tests)}")
    lines.append("- 测试由独立 test 流程运行，不改变编译检查状态")
    if failures:
        lines.append("")
        lines.append("#### 编译失败")
        lines.extend(f"- {item}" for item in failures)
    append_summary("\n".join(lines) + "\n")
    for item in failures:
        error(item.splitlines()[0])
    return 0 if result_ok else 1


def _js_scripts(project_path: str):
    package_json = os.path.join(repo_root(), project_path)
    data = read_json_file(package_json)
    scripts = data.get("scripts") if isinstance(data, dict) else None
    if not isinstance(scripts, dict):
        return {}
    return {key: value for key, value in scripts.items() if isinstance(value, str) and value.strip()}


def _syntax_check_js(project_dir: str):
    failures = []
    files = js_source_files(project_dir)
    if not files:
        return failures
    for path in files:
        proc = run(["node", "--check", path], cwd=project_dir, check=False)
        if proc.returncode != 0:
            output = (proc.stdout or "") + (proc.stderr or "")
            failures.append(f"语法检查失败: {os.path.relpath(path, repo_root())}\n```\n{tail(output, 20)}\n```")
    return failures


def compile_js(language: str, paths) -> int:
    products, _tests = discover_js(paths)
    if not products:
        die("未发现任何 JS/TS 项目")
    root = repo_root()

    workspace_roots = {}
    for project in products:
        project_dir = os.path.join(root, project["directory"])
        workspace_roots[project["directory"]] = find_workspace_root(project_dir, root)

    installed = set()
    install_failure = ""
    for workspace in sorted(set(workspace_roots.values())):
        if workspace in installed:
            continue
        installed.add(workspace)
        try:
            install_node_dependencies(workspace)
        except RuntimeError as exc:
            install_failure = str(exc)
            break

    failures = []
    if install_failure:
        failures.append(f"依赖安装失败\n```\n{tail(install_failure, 40)}\n```")
    else:
        for project in products:
            project_dir = os.path.join(root, project["directory"])
            workspace = workspace_roots[project["directory"]]
            scripts = _js_scripts(project["projectPath"])
            typecheck = "typecheck" if scripts.get("typecheck") else ""
            build = "build" if scripts.get("build") else ""
            log(f"检查项目 ({language}): {project['projectPath']}")
            try:
                if typecheck:
                    run_package_script(project_dir, workspace, typecheck)
                if build:
                    run_package_script(project_dir, workspace, build)
                if language == "ts" and not typecheck and not build:
                    tsconfig = os.path.join(project_dir, "tsconfig.json")
                    tsc = find_local_tsc(project_dir, workspace)
                    if tsc and os.path.isfile(tsconfig):
                        proc = run(
                            ["node", tsc, "--noEmit", "-p", "tsconfig.json"],
                            cwd=project_dir,
                            env={"CI": "1"},
                            check=False,
                        )
                        if proc.returncode != 0:
                            raise RuntimeError(
                                "tsc --noEmit 失败\n" + tail((proc.stdout or "") + (proc.stderr or ""))
                            )
                    else:
                        raise RuntimeError(
                            "TypeScript 项目没有 build/typecheck 脚本，也找不到本地 tsc 与 tsconfig.json"
                        )
                if language == "js" and not typecheck and not build:
                    failures.extend(_syntax_check_js(project_dir))
            except RuntimeError as exc:
                failures.append(f"项目失败: {project['projectPath']}\n```\n{tail(str(exc), 40)}\n```")

    result_ok = not failures
    lines = ["### 编译检查 (JS/TS)", f"- 结果: {'通过' if result_ok else '失败'}"]
    lines.append(f"- 可打包项目: {len(products)}")
    lines.append("- 测试由独立 test 流程处理")
    if failures:
        lines.append("")
        lines.append("#### 编译失败")
        lines.extend(f"- {item}" for item in failures)
    append_summary("\n".join(lines) + "\n")
    for item in failures:
        error(item.splitlines()[0])
    return 0 if result_ok else 1


def main() -> int:
    language = os.environ.get("LANGUAGE", "").strip()
    paths = parse_list_env_safe("PATHS")
    if language == "csharp":
        return compile_csharp(paths)
    if language in ("js", "ts"):
        return compile_js(language, paths)
    die(f"不支持的 language: {language!r}")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        error(str(exc))
        append_summary(f"### 编译检查\n- 结果: 失败\n- 错误: {exc}\n")
        sys.exit(1)
