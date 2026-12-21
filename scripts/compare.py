#!/usr/bin/env python3
"""Decide which projects changed by comparing packages with published releases."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tarfile
import zipfile

from common import (
    api_download,
    append_summary,
    die,
    error,
    list_releases,
    log,
    repo_owner_name,
    repo_path,
    warn,
    write_outputs,
)


def _files_in(directory: str):
    if not directory or not os.path.isdir(directory):
        return []
    files = []
    for current, dirs, names in os.walk(directory):
        dirs.sort()
        for name in sorted(names):
            path = os.path.join(current, name)
            if os.path.isfile(path):
                files.append(path)
    names = [os.path.basename(path) for path in files]
    if len(set(names)) != len(names):
        die(f"下载的比较产物中有重复附件名: {directory}")
    return files


def _fingerprint_archive(name: str, data: bytes) -> str:
    lower = name.lower()
    entries = []
    if lower.endswith((".zip", ".nupkg")):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                entries.append((info.filename, hashlib.sha256(archive.read(info)).hexdigest()))
    elif lower.endswith((".tgz", ".tar.gz")):
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
            for member in archive.getmembers():
                if member.isdir():
                    continue
                if member.issym() or member.islnk():
                    entries.append((member.name, "link:" + member.linkname))
                elif member.isfile():
                    extracted = archive.extractfile(member)
                    content = extracted.read() if extracted else b""
                    entries.append((member.name, hashlib.sha256(content).hexdigest()))
                else:
                    entries.append((member.name, "other"))
    else:
        return hashlib.sha256(data).hexdigest()
    entries.sort()
    digest = hashlib.sha256()
    for entry_name, entry_digest in entries:
        digest.update(entry_name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(entry_digest.encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def _fingerprint_file(path: str) -> str:
    with open(path, "rb") as handle:
        return _fingerprint_archive(os.path.basename(path), handle.read())


def _history_assets(owner: str, repo: str):
    candidates = []
    for release in list_releases(force=True):
        if release.get("draft"):
            continue
        release_id = release.get("id") or 0
        stamp = release.get("created_at") or ""
        for asset in release.get("assets") or []:
            if not isinstance(asset, dict):
                continue
            name = asset.get("name")
            asset_id = asset.get("id")
            if isinstance(name, str) and name and asset_id:
                candidates.append((stamp, release_id, asset))
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    result = {}
    for _stamp, _release_id, asset in candidates:
        result.setdefault(asset["name"], asset)
    return result


def _asset_fingerprint(owner: str, repo: str, asset, cache):
    asset_id = asset.get("id")
    if asset_id in cache:
        return cache[asset_id]
    data = api_download(repo_path(owner, repo, f"releases/assets/{asset_id}"))
    value = _fingerprint_archive(str(asset.get("name") or ""), data)
    cache[asset_id] = value
    return value


def _project_unchanged(owner, repo, compare_files, history, cache, expected_assets) -> bool:
    if not expected_assets:
        return False
    by_name = {os.path.basename(path): path for path in compare_files}
    for name in expected_assets:
        path = by_name.get(name)
        if not path:
            return False
        asset = history.get(name)
        if not asset:
            return False
        if _asset_fingerprint(owner, repo, asset, cache) != _fingerprint_file(path):
            return False
    return True


def main() -> int:
    try:
        projects = json.loads(os.environ.get("PROJECTS", "") or "[]")
    except json.JSONDecodeError as exc:
        die(f"projects 不是合法 JSON: {exc}")
    if not isinstance(projects, list) or not projects:
        die("没有项目版本信息，无法比较变更")
    try:
        compare_assets = json.loads(os.environ.get("COMPARE_ASSETS", "") or "{}")
    except json.JSONDecodeError as exc:
        die(f"compare-assets 不是合法 JSON: {exc}")
    if not isinstance(compare_assets, dict):
        die("compare-assets 必须是 JSON 对象")
    compare_dir = os.environ.get("COMPARE_FILES_DIRECTORY", "").strip()
    files = _files_in(compare_dir)
    owner, repo = repo_owner_name()

    try:
        history = _history_assets(owner, repo)
    except Exception as exc:  # noqa: BLE001 - comparison failures publish conservatively
        warn(f"读取历史 Release 失败，按全部已变化处理: {exc}")
        history = {}

    changed = []
    unchanged = []
    cache = {}
    for project in projects:
        name = str(project.get("name") or "").strip()
        expected_assets = compare_assets.get(name) or []
        is_unchanged = False
        if expected_assets:
            try:
                is_unchanged = _project_unchanged(
                    owner, repo, files, history, cache, expected_assets
                )
            except Exception as exc:  # noqa: BLE001 - one project must not block others
                warn(f"项目 {name} 产物比较失败，按已变化处理: {exc}")
        if is_unchanged:
            unchanged.append(name)
        else:
            changed.append(name)

    write_outputs({
        "changedProjects": json.dumps(changed, ensure_ascii=False, separators=(",", ":")),
        "hasChanges": "true" if changed else "false",
    })
    lines = [
        "### 变更比较",
        f"- 已变化: {len(changed)}",
        f"- 未变化: {len(unchanged)}",
    ]
    if changed:
        lines.append("- 进入发布流程: " + ", ".join(f"`{name}`" for name in changed))
    if unchanged:
        lines.append("- 跳过发布流程: " + ", ".join(f"`{name}`" for name in unchanged))
    append_summary("\n".join(lines) + "\n")
    log(f"变更比较完成：变化 {len(changed)} 个，未变化 {len(unchanged)} 个")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        error(str(exc))
        append_summary(f"### 变更比较失败\n- 错误: {exc}\n")
        sys.exit(1)
