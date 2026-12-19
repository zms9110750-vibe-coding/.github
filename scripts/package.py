#!/usr/bin/env python3
"""Package one project into one release asset file."""

from __future__ import annotations

import json
import os
import shutil
import sys
import zipfile

from common import (
    die,
    error,
    find_workspace_root,
    install_node_dependencies,
    log,
    make_temp_dir,
    read_json_file,
    repo_root,
    run,
    run_package_script,
    tail,
)


def _dotnet_env():
    return {
        "DOTNET_NOLOGO": "1",
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
    }


def _out_dir():
    raw = os.environ.get("OUTPUT_DIRECTORY", "dist").strip() or "dist"
    if raw in (".", "..", "/", "\\"):
        die(f"非法输出目录: {raw}")
    path = raw if os.path.isabs(raw) else os.path.join(repo_root(), raw)
    path = os.path.realpath(path)
    root = os.path.realpath(repo_root())
    if not (path == root or path.startswith(root + os.sep)):
        die(f"输出目录不在仓库内: {raw}")
    if path == root:
        die("输出目录不能是仓库根")
    shutil.rmtree(path, ignore_errors=True)
    os.makedirs(path, exist_ok=True)
    return path


def _asset_name():
    name = os.environ.get("ASSET_NAME", "").strip()
    if not name or name != os.path.basename(name) or "/" in name or "\\" in name:
        die(f"非法产物附件名: {name!r}")
    return name


def _find_single(directory: str, suffix: str):
    matches = []
    for current, _dirs, names in os.walk(directory):
        for name in names:
            if name.endswith(suffix):
                matches.append(os.path.join(current, name))
    if len(matches) != 1:
        die(f"期望在 {directory} 中得到一个 {suffix} 文件，实际得到 {len(matches)} 个: {matches}")
    return matches[0]


def _zip_directory(source_dir: str, target_zip: str) -> None:
    files = []
    for current, dirs, names in os.walk(source_dir):
        dirs.sort()
        for name in sorted(names):
            path = os.path.join(current, name)
            if os.path.isfile(path):
                files.append(path)
    with zipfile.ZipFile(target_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            arcname = os.path.relpath(path, source_dir).replace(os.sep, "/")
            archive.write(path, arcname)


def _dotnet_run(args, cwd=None):
    proc = run(args, cwd=cwd, env=_dotnet_env(), check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"命令失败: {' '.join(args)}\n{tail((proc.stdout or '') + (proc.stderr or ''))}"
        )


def package_csharp(project: dict, kind: str, version: str, asset_name: str, out_dir: str) -> None:
    project_path = os.path.join(repo_root(), project["projectPath"])
    if kind == "csharp-library":
        log(f"dotnet pack: {project['projectPath']} @ {version}")
        _dotnet_run(
            [
                "dotnet", "pack", project_path,
                "-c", "Release",
                "--nologo",
                "-p:Version=" + version,
                "-p:PackageVersion=" + version,
                "-p:ContinuousIntegrationBuild=true",
                "-p:EnableWindowsTargeting=true",
                "-o", out_dir,
            ],
            cwd=repo_root(),
        )
        produced = _find_single(out_dir, ".nupkg")
        target = os.path.join(out_dir, asset_name)
        os.replace(produced, target)
        return

    if kind == "csharp-program-framework-dependent":
        tfm = os.environ.get("TARGET_FRAMEWORK", "").strip()
        if not tfm:
            die("framework-dependent 打包缺少 target-framework")
    elif kind == "csharp-program-self-contained":
        tfm = os.environ.get("TARGET_FRAMEWORK", "").strip()
        rid = os.environ.get("PLATFORM", "").strip()
        if not tfm or not rid:
            die("self-contained 打包缺少 target-framework/platform")
    else:
        die(f"不支持的 C# 打包类型: {kind}")

    publish_dir = make_temp_dir("org-dotgithub-publish-")
    log(f"dotnet publish: {project['projectPath']} @ {version} ({tfm})")
    args = [
        "dotnet", "publish", project_path,
        "-c", "Release",
        "-f", tfm,
        "--nologo",
        "-p:Version=" + version,
        "-p:ContinuousIntegrationBuild=true",
        "-p:EnableWindowsTargeting=true",
        "-o", publish_dir,
    ]
    if kind == "csharp-program-self-contained":
        args.extend(["-r", rid, "--self-contained", "true"])
    else:
        args.extend(["--no-self-contained"])
    _dotnet_run(args, cwd=repo_root())
    target = os.path.join(out_dir, asset_name)
    _zip_directory(publish_dir, target)


def package_js(project: dict, version: str, asset_name: str, out_dir: str) -> None:
    root = repo_root()
    project_dir = os.path.join(root, project["directory"])
    package_json_path = os.path.join(project_dir, "package.json")
    workspace = find_workspace_root(project_dir, root)
    install_node_dependencies(workspace)

    data = read_json_file(package_json_path)
    if not isinstance(data, dict):
        die(f"无法读取 package.json: {project['projectPath']}")
    data["version"] = version
    with open(package_json_path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")

    scripts = data.get("scripts") if isinstance(data.get("scripts"), dict) else {}
    if isinstance(scripts.get("build"), str) and scripts["build"].strip():
        run_package_script(project_dir, workspace, "build")

    pack_dir = make_temp_dir("org-dotgithub-npm-pack-")
    log(f"npm pack: {project['projectPath']} @ {version}")
    proc = run(
        ["npm", "pack", "--pack-destination", pack_dir],
        cwd=project_dir,
        env={"CI": "1", "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0"},
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"npm pack 失败: {project['projectPath']}\n{tail((proc.stdout or '') + (proc.stderr or ''))}"
        )
    produced = _find_single(pack_dir, ".tgz")
    target = os.path.join(out_dir, asset_name)
    shutil.move(produced, target)


def main() -> int:
    language = os.environ.get("LANGUAGE", "").strip()
    kind = os.environ.get("KIND", "").strip()
    version = os.environ.get("VERSION", "").strip()
    asset_name = _asset_name()
    out_dir = _out_dir()
    raw_project = os.environ.get("PROJECT", "").strip()
    try:
        project = json.loads(raw_project)
    except json.JSONDecodeError as exc:
        die(f"project 不是合法 JSON: {exc}")
    if not isinstance(project, dict) or not project.get("projectPath"):
        die("project 参数缺少 projectPath")
    if not version:
        die("缺少 version")

    if language == "csharp":
        package_csharp(project, kind, version, asset_name, out_dir)
    elif language in ("js", "ts"):
        if kind != "js-package":
            die(f"JS/TS 打包类型不匹配: {kind}")
        package_js(project, version, asset_name, out_dir)
    else:
        die(f"不支持的 language: {language!r}")

    target = os.path.join(out_dir, asset_name)
    if not os.path.isfile(target):
        die(f"打包后找不到产物: {target}")
    log(f"已生成产物: {target}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        error(str(exc))
        sys.exit(1)
