#!/usr/bin/env python3
"""Discover projects for the org-dotgithub pipeline.

Usage (environment):
  LANGUAGE=csharp|js|ts
  PATHS=<JSON array | newline separated list>   (empty means scan the repo)

Outputs:
  products  JSON array of non-test projects
  tests     JSON array of test projects (removed from products)
"""

from __future__ import annotations

import json
import os
import sys

from common import (
    CSHARP_SKIP_DIRS,
    append_summary,
    die,
    error,
    inside_repo,
    log,
    package_workspace_patterns,
    parse_list_env_safe,
    parse_pnpm_workspace,
    read_csharp_project,
    read_json_file,
    read_slnx_projects,
    rel_posix,
    repo_root,
    warn,
    workspace_projects,
    write_outputs,
)

# Re-exported locally so this module keeps working if common grows helpers.
# (They are imported above; the names below are the public surface used here.)


def _walk_files(root: str, filename: str, skip_dirs):
    for current, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        if filename in names:
            yield os.path.join(current, filename)


def _walk_suffix(root: str, suffix: str, skip_dirs):
    for current, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        for name in names:
            if name.endswith(suffix):
                yield os.path.join(current, name)


# ---------------------------------------------------------------------------
# C#
# ---------------------------------------------------------------------------

_csharp_cache = {}


def _read_csharp(real_path: str):
    if real_path in _csharp_cache:
        return _csharp_cache[real_path]
    meta = read_csharp_project(real_path)
    _csharp_cache[real_path] = meta
    return meta


def _csharp_set_projects(slnx_path: str, seen_sets):
    real = os.path.realpath(slnx_path)
    if real in seen_sets:
        return []
    seen_sets.add(real)
    entries = read_slnx_projects(real)
    if entries is None:
        warn(f"忽略无法解析的 .slnx: {rel_posix(real) if inside_repo(real) else real}")
        return []
    result = []
    for entry in entries:
        if not entry.endswith(".csproj"):
            continue
        if not inside_repo(entry):
            warn(f".slnx 引用的项目不在仓库内，忽略: {rel_posix(real)} -> {entry}")
            continue
        if not os.path.isfile(entry):
            warn(f".slnx 引用的项目不存在，忽略: {rel_posix(real)} -> {entry}")
            continue
        result.append(entry)
    return result


def _scan_csharp_sets(root: str):
    return sorted(_walk_suffix(root, ".slnx", CSHARP_SKIP_DIRS))


def _scan_csharp_projects(root: str):
    return sorted(_walk_suffix(root, ".csproj", CSHARP_SKIP_DIRS))


def discover_csharp(paths):
    root = repo_root()
    candidates = []
    sets = []
    if paths:
        for raw in paths:
            absolute = raw if os.path.isabs(raw) else os.path.join(root, raw)
            absolute = os.path.realpath(absolute)
            if not inside_repo(absolute):
                die(f"C# 项目路径不在仓库内: {raw}")
            if not os.path.exists(absolute):
                warn(f"C# 路径不存在，忽略: {raw}")
                continue
            if os.path.isfile(absolute):
                if absolute.endswith(".csproj"):
                    candidates.append(absolute)
                elif absolute.endswith(".slnx"):
                    sets.append(absolute)
                else:
                    warn(f"C# 路径既不是 .csproj 也不是 .slnx，忽略: {raw}")
            elif os.path.isdir(absolute):
                direct_slnx = sorted(
                    os.path.join(absolute, name)
                    for name in os.listdir(absolute)
                    if name.endswith(".slnx") and os.path.isfile(os.path.join(absolute, name))
                )
                if direct_slnx:
                    sets.extend(direct_slnx)
                else:
                    direct_csproj = sorted(
                        os.path.join(absolute, name)
                        for name in os.listdir(absolute)
                        if name.endswith(".csproj") and os.path.isfile(os.path.join(absolute, name))
                    )
                    if direct_csproj:
                        candidates.extend(direct_csproj)
                    else:
                        warn(f"C# 目录中没有直接的项目或项目集，忽略: {raw}")
    else:
        slnx_files = _scan_csharp_sets(root)
        valid_sets = []
        for slnx in slnx_files:
            if read_slnx_projects(os.path.realpath(slnx)) is not None:
                valid_sets.append(slnx)
        if valid_sets:
            sets.extend(valid_sets)
        else:
            candidates.extend(_scan_csharp_projects(root))

    seen_sets = set()
    for slnx in sets:
        candidates.extend(_csharp_set_projects(slnx, seen_sets))

    # Deduplicate by real path while preserving a deterministic order.
    unique = []
    seen = set()
    for candidate in candidates:
        real = os.path.realpath(candidate)
        if real in seen:
            continue
        seen.add(real)
        unique.append(real)

    products = []
    tests = []
    for real in sorted(unique, key=lambda p: rel_posix(p)):
        meta = _read_csharp(real)
        if meta is None:
            continue
        if meta.get("isTest"):
            tests.append(meta)
        else:
            products.append(meta)
    return products, tests


# ---------------------------------------------------------------------------
# JS / TS
# ---------------------------------------------------------------------------

def _exports_has_types(node) -> bool:
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "types":
                return True
            if _exports_has_types(value):
                return True
    elif isinstance(node, list):
        return any(_exports_has_types(item) for item in node)
    return False


def _project_has_dts(project_dir: str) -> bool:
    for current, dirs, names in os.walk(project_dir):
        dirs[:] = [d for d in dirs if d not in {".git", "node_modules"}]
        for name in names:
            if name.endswith(".d.ts"):
                return True
    return False


def _read_js_project(package_json_path: str):
    real = os.path.realpath(package_json_path)
    data = read_json_file(real)
    if not isinstance(data, dict):
        warn(f"忽略不可解析的 package.json: {rel_posix(real)}")
        return None
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        warn(f"忽略没有合法 name 的 package.json: {rel_posix(real)}")
        return None
    directory = os.path.dirname(real)
    version = data.get("version")
    if not isinstance(version, str):
        version = ""
    engines = data.get("engines") if isinstance(data.get("engines"), dict) else {}
    engines_node = engines.get("node") if isinstance(engines, dict) else ""
    if not isinstance(engines_node, str):
        engines_node = ""
    exports = data.get("exports")
    has_types = bool(
        (isinstance(data.get("types"), str) and data.get("types").strip())
        or (isinstance(data.get("typings"), str) and data.get("typings").strip())
        or _exports_has_types(exports)
        or _project_has_dts(directory)
    )
    binary = data.get("bin")
    return {
        "language": None,  # filled by main; js and ts share metadata discovery
        "name": name.strip(),
        "projectPath": rel_posix(real),
        "directory": rel_posix(directory) or ".",
        "kind": "package",
        "version": version,
        "enginesNode": engines_node,
        "hasTypes": has_types,
        "executable": bool(binary),
        "os": data.get("os") if isinstance(data.get("os"), list) else [],
        "cpu": data.get("cpu") if isinstance(data.get("cpu"), list) else [],
        "isTest": False,
        "targetFrameworks": [],
    }


_js_cache = {}


def _read_js(real_path: str):
    if real_path in _js_cache:
        return _js_cache[real_path]
    meta = _read_js_project(real_path)
    _js_cache[real_path] = meta
    return meta


def _package_set_patterns(package_json_path: str):
    """Return (is_set, patterns) for a package.json workspace declaration."""
    data = read_json_file(package_json_path)
    if not isinstance(data, dict) or "workspaces" not in data:
        return False, []
    workspaces = data.get("workspaces")
    if isinstance(workspaces, list):
        return True, package_workspace_patterns(data)
    if isinstance(workspaces, dict) and isinstance(workspaces.get("packages"), list):
        return True, package_workspace_patterns(data)
    return False, []


def _js_set_projects(set_path: str, kind: str, seen_sets):
    real = os.path.realpath(set_path)
    key = (kind, real)
    if key in seen_sets:
        return []
    seen_sets.add(key)
    if kind == "pnpm":
        valid, patterns = parse_pnpm_workspace(real)
        if not valid:
            warn(f"忽略无法读取的 pnpm-workspace.yaml: {rel_posix(real)}")
            return []
    else:
        valid, patterns = _package_set_patterns(real)
        if not valid:
            return []
    set_root = os.path.dirname(real)
    return workspace_projects(set_root, patterns)


def _node_skip_dirs():
    return {".git", "node_modules"}


def _scan_js_sets(root: str):
    sets = []
    for current, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _node_skip_dirs()]
        if "pnpm-workspace.yaml" in names:
            sets.append((os.path.join(current, "pnpm-workspace.yaml"), "pnpm"))
        if "package.json" in names:
            package_path = os.path.join(current, "package.json")
            is_set, _ = _package_set_patterns(package_path)
            if is_set:
                sets.append((package_path, "package"))
    return sorted(sets, key=lambda item: (item[0], item[1]))


def _scan_js_projects(root: str):
    return sorted(_walk_files(root, "package.json", _node_skip_dirs()))


def discover_js(paths):
    root = repo_root()
    candidates = []
    sets = []
    if paths:
        for raw in paths:
            absolute = raw if os.path.isabs(raw) else os.path.join(root, raw)
            absolute = os.path.realpath(absolute)
            if not inside_repo(absolute):
                die(f"JS/TS 项目路径不在仓库内: {raw}")
            if not os.path.exists(absolute):
                warn(f"JS/TS 路径不存在，忽略: {raw}")
                continue
            if os.path.isfile(absolute):
                basename = os.path.basename(absolute)
                if basename == "pnpm-workspace.yaml":
                    sets.append((absolute, "pnpm"))
                elif basename == "package.json":
                    is_set, _ = _package_set_patterns(absolute)
                    if is_set:
                        sets.append((absolute, "package"))
                    else:
                        candidates.append(absolute)
                else:
                    warn(f"JS/TS 路径既不是 package.json 也不是 pnpm-workspace.yaml，忽略: {raw}")
            elif os.path.isdir(absolute):
                pnpm_file = os.path.join(absolute, "pnpm-workspace.yaml")
                package_file = os.path.join(absolute, "package.json")
                if os.path.isfile(pnpm_file):
                    sets.append((pnpm_file, "pnpm"))
                package_is_set = False
                if os.path.isfile(package_file):
                    package_is_set, _ = _package_set_patterns(package_file)
                    if package_is_set:
                        sets.append((package_file, "package"))
                if not os.path.isfile(pnpm_file) and not package_is_set:
                    if os.path.isfile(package_file):
                        candidates.append(package_file)
                    else:
                        warn(f"JS/TS 目录中没有项目或项目集，忽略: {raw}")
    else:
        scanned_sets = _scan_js_sets(root)
        valid_sets = []
        for set_path, kind in scanned_sets:
            if kind == "pnpm":
                valid, _ = parse_pnpm_workspace(set_path)
            else:
                valid, _ = _package_set_patterns(set_path)
            if valid:
                valid_sets.append((set_path, kind))
        if valid_sets:
            sets.extend(valid_sets)
        else:
            candidates.extend(_scan_js_projects(root))

    seen_sets = set()
    for set_path, kind in sets:
        candidates.extend(_js_set_projects(set_path, kind, seen_sets))

    unique = []
    seen = set()
    for candidate in candidates:
        real = os.path.realpath(candidate)
        if real in seen:
            continue
        seen.add(real)
        unique.append(real)

    products = []
    tests = []
    for real in sorted(unique, key=lambda p: rel_posix(p)):
        meta = _read_js(real)
        if meta is None:
            continue
        # Node.js/npm have no standard test-project metadata field.
        products.append(meta)
    return products, tests


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> int:
    language = os.environ.get("LANGUAGE", "").strip()
    if language not in ("csharp", "js", "ts"):
        die(f"不支持的 language: {language!r}（允许 csharp / js / ts）")
    paths = parse_list_env_safe("PATHS")
    if language == "csharp":
        products, tests = discover_csharp(paths)
    else:
        products, tests = discover_js(paths)
        for project in products:
            project["language"] = language
    write_outputs({
        "products": json.dumps(products, ensure_ascii=False, separators=(",", ":")),
        "tests": json.dumps(tests, ensure_ascii=False, separators=(",", ":")),
    })
    log(f"发现 {len(products)} 个可打包项目，{len(tests)} 个测试项目")
    for project in products:
        log(f"  - {project['projectPath']} ({project.get('name')})")
    for project in tests:
        log(f"  - [test] {project['projectPath']} ({project.get('name')})")
    append_summary(
        f"### 项目发现 ({language})\n"
        f"- 可打包项目: {len(products)}\n"
        f"- 测试项目: {len(tests)}\n"
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 - CLI should show a useful error
        error(str(exc))
        sys.exit(1)
