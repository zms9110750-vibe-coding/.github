#!/usr/bin/env python3
"""Shared release primitives: plan release operations and create releases."""

from __future__ import annotations

import mimetypes
import os

from common import (
    UPLOAD_URL,
    api_paginate,
    api_request,
    die,
    list_releases,
    log,
    repo_path,
    sanitize_component,
    url_quote,
)

DRAFT_MARKER = "<!-- org-dotgithub:release-draft -->"


def release_mode(projects):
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
    if modes == {"independent"}:
        return "independent"
    if modes == {"direct"}:
        return "direct"
    die(f"不支持的发布方式组合: {sorted(modes)}")


def identity(projects, version_field: str):
    versions = [project.get(version_field) or "" for project in projects]
    if not versions or any(not version for version in versions):
        die(f"项目缺少 {version_field}")
    if len(set(versions)) != 1:
        die(f"直接版本发布要求所有项目的 {version_field} 相同")
    tag = f"v{versions[0]}"
    return tag, tag


def project_identity(project, version_field: str):
    version = project.get(version_field) or ""
    if not version:
        die(f"项目缺少 {version_field}: {project.get('projectPath', '')}")
    return f"{project.get('name')}/v{version}", f"{project.get('name')} v{version}"


def project_files(files, project, version):
    version = str(version or "").strip()
    if not version:
        return []
    prefix = f"{sanitize_component(project.get('name', ''))}v{version}"
    result = []
    for path in files:
        name = os.path.basename(path)
        if not name.startswith(prefix):
            continue
        rest = name[len(prefix):]
        if rest == "" or rest[0] in "+-.":
            result.append(path)
    return result


def body(projects, version_field: str, *, marker: bool):
    lines = []
    if marker:
        lines.append(DRAFT_MARKER)
    lines.append("以下项目版本包含在本次发布中：")
    lines.append("")
    lines.append("| 项目 | 版本 |")
    lines.append("| --- | --- |")
    for project in projects:
        lines.append(f"| `{project.get('name', '')}` | `{project.get(version_field, '')}` |")
    lines.append("")
    return "\n".join(lines)


def plan_operations(projects, files, version_field: str, *, marker: bool, draft_prefix: bool = False):
    mode = release_mode(projects)
    if mode == "direct":
        tag, title = identity(projects, version_field)
        operation = {
            "name": "",
            "tag": tag,
            "title": title,
            "body": body(projects, version_field, marker=marker),
            "files": list(files),
            "projects": list(projects),
        }
        if draft_prefix:
            operation["draft_prefix"] = None
        return [operation]

    operations = []
    for project in projects:
        name = str(project.get("name") or "")
        tag, title = project_identity(project, version_field)
        operation = {
            "name": name,
            "tag": tag,
            "title": title,
            "body": body([project], version_field, marker=marker),
            "files": project_files(files, project, project.get(version_field)),
        }
        if draft_prefix:
            operation["draft_prefix"] = f"{name}/v"
        operations.append(operation)
    return operations


def upload_assets(owner: str, repo: str, release_id, files):
    for path in files:
        name = os.path.basename(path)
        content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
        upload_url = UPLOAD_URL + repo_path(
            owner, repo, f"releases/{release_id}/assets?name={url_quote(name)}"
        )
        log(f"上传附件: {name}")
        api_request(
            "POST",
            upload_url,
            raw=path,
            headers={"Content-Type": content_type},
        )


def create_release(owner, repo, *, target_sha, tag, title, body_text, files, draft):
    # 始终先创建草稿再上传附件，最后才发布。启用了 immutable releases
    # 的组织不允许在 Release 发布后再上传附件。
    payload = {
        "tag_name": tag,
        "target_commitish": target_sha,
        "name": title,
        "body": body_text,
        "draft": True,
        "prerelease": not draft,
    }
    release = api_request("POST", repo_path(owner, repo, "releases"), data=payload)
    if not isinstance(release, dict) or not release.get("id"):
        die(f"创建 Release 失败: {tag}")
    upload_assets(owner, repo, release["id"], files)
    if not draft:
        published = api_request(
            "PATCH",
            repo_path(owner, repo, f"releases/{release['id']}"),
            data={"draft": False, "prerelease": True},
        )
        if isinstance(published, dict) and published.get("id"):
            release = published
    return release


def create_or_update_draft(owner, repo, *, target_sha, operation):
    releases = list_releases(force=True)
    prefix = operation.get("draft_prefix")
    drafts = [
        release
        for release in releases
        if release.get("draft")
        and (release.get("body") or "").startswith(DRAFT_MARKER)
        and (
            "/" not in str(release.get("tag_name") or "")
            if prefix is None
            else str(release.get("tag_name") or "").startswith(prefix)
        )
    ]
    if drafts:
        drafts.sort(key=lambda release: (release.get("created_at") or "", release.get("id") or 0))
        chosen = drafts[-1]
        for extra in drafts[:-1]:
            log(f"清理旧的正式版草稿: {extra.get('tag_name')} (#{extra.get('id')})")
            _delete_release(owner, repo, extra["id"])
        log(f"复用正式版草稿: {chosen.get('tag_name')} (#{chosen.get('id')})")
        payload = {
            "tag_name": operation["tag"],
            "target_commitish": target_sha,
            "name": operation["title"],
            "body": operation["body"],
            "draft": True,
            "prerelease": False,
        }
        release = api_request(
            "PATCH", repo_path(owner, repo, f"releases/{chosen['id']}"), data=payload
        )
        if not isinstance(release, dict):
            release = chosen
        release_id = release.get("id") or chosen["id"]
        _delete_all_assets(owner, repo, release_id)
    else:
        release = create_release(
            owner, repo,
            target_sha=target_sha,
            tag=operation["tag"],
            title=operation["title"],
            body_text=operation["body"],
            files=[],
            draft=True,
        )
        release_id = release["id"]
    upload_assets(owner, repo, release_id, operation["files"])
    return release_id


def _delete_release(owner, repo, release_id):
    api_request("DELETE", repo_path(owner, repo, f"releases/{release_id}"))


def _delete_all_assets(owner, repo, release_id):
    assets = api_paginate(repo_path(owner, repo, f"releases/{release_id}/assets"))
    if not isinstance(assets, list):
        return
    for asset in assets:
        if isinstance(asset, dict) and asset.get("id"):
            api_request("DELETE", repo_path(owner, repo, f"releases/assets/{asset['id']}"))
