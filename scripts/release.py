#!/usr/bin/env python3
"""Create prereleases / formal draft releases and pre failure issues."""

from __future__ import annotations

import json
import mimetypes
import os
import sys

from common import (
    UPLOAD_URL,
    api_paginate,
    api_request,
    append_summary,
    die,
    error,
    list_releases,
    log,
    now_date,
    repo_owner_name,
    repo_path,
    tail,
    url_quote,
    warn,
)

DRAFT_MARKER = "<!-- org-dotgithub:release-draft -->"


def _files_in(directory: str):
    if not directory:
        return []
    if not os.path.isdir(directory):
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
        die(f"下载的产物中有重复附件名: {directory}")
    return files


def _identity(projects, version_field: str):
    versions = [project.get(version_field) or "" for project in projects]
    if not versions or any(not version for version in versions):
        die(f"项目缺少 {version_field}")
    if len(set(versions)) == 1:
        tag = f"v{versions[0]}"
        return tag, tag
    date = now_date()
    return date, date


def _body(projects, version_field: str, *, marker: bool):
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


def _upload_assets(owner: str, repo: str, release_id, files):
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


def _create_release(owner, repo, *, target_sha, tag, title, body, files, draft):
    payload = {
        "tag_name": tag,
        "target_commitish": target_sha,
        "name": title,
        "body": body,
        "draft": draft,
        "prerelease": not draft,
    }
    release = api_request("POST", repo_path(owner, repo, "releases"), data=payload)
    if not isinstance(release, dict) or not release.get("id"):
        die(f"创建 Release 失败: {tag}")
    _upload_assets(owner, repo, release["id"], files)
    return release


def _delete_release(owner, repo, release_id):
    api_request("DELETE", repo_path(owner, repo, f"releases/{release_id}"))


def _delete_all_assets(owner, repo, release_id):
    assets = api_paginate(repo_path(owner, repo, f"releases/{release_id}/assets"))
    if not isinstance(assets, list):
        return
    for asset in assets:
        if isinstance(asset, dict) and asset.get("id"):
            api_request("DELETE", repo_path(owner, repo, f"releases/assets/{asset['id']}"))


def _create_or_update_draft(owner, repo, *, target_sha, tag, title, body, files):
    releases = list_releases(force=True)
    drafts = [
        release
        for release in releases
        if release.get("draft") and (release.get("body") or "").startswith(DRAFT_MARKER)
    ]
    if drafts:
        drafts.sort(key=lambda release: (release.get("created_at") or "", release.get("id") or 0))
        chosen = drafts[-1]
        for extra in drafts[:-1]:
            log(f"清理旧的正式版草稿: {extra.get('tag_name')} (#{extra.get('id')})")
            _delete_release(owner, repo, extra["id"])
        log(f"复用正式版草稿: {chosen.get('tag_name')} (#{chosen.get('id')})")
        payload = {
            "tag_name": tag,
            "target_commitish": target_sha,
            "name": title,
            "body": body,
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
        release = _create_release(
            owner, repo,
            target_sha=target_sha,
            tag=tag,
            title=title,
            body=body,
            files=[],
            draft=True,
        )
        release_id = release["id"]
    _upload_assets(owner, repo, release_id, files)
    return release_id


def _create_pre_issue(owner, repo, milestone_number, milestone_title, run_url):
    lines = [
        "pre 阶段有项目编译失败，已跳过失败项目并继续发布其余成功产物。",
        "",
        f"- 工作流运行: {run_url}",
    ]
    if milestone_title:
        lines.append(f"- 触发本次 pre 的里程碑: {milestone_title}")
    if milestone_number:
        lines.append(f"- 里程碑编号: {milestone_number}")
    lines.append("")
    lines.append("请修复编译问题后重新触发 pre 发布。")
    payload = {
        "title": f"pre 发布编译失败 ({now_date()})",
        "body": "\n".join(lines) + "\n",
    }
    if milestone_number:
        try:
            payload["milestone"] = int(milestone_number)
        except (TypeError, ValueError):
            warn(f"里程碑编号不是数字，无法设置到 issue: {milestone_number}")
    else:
        warn("缺少触发本次 pre 的里程碑编号，issue 未设置里程碑")
    issue = api_request("POST", repo_path(owner, repo, "issues"), data=payload)
    if isinstance(issue, dict) and issue.get("html_url"):
        log(f"已创建编译失败 issue: {issue['html_url']}")
    return issue


def main() -> int:
    mode = os.environ.get("RELEASE_MODE", "").strip()
    stage = os.environ.get("STAGE", "").strip()
    compile_failed = os.environ.get("COMPILE_FAILED", "false").strip().lower() == "true"
    if mode not in ("prerelease", "rc"):
        die(f"不支持的 RELEASE_MODE: {mode!r}")
    if mode == "prerelease" and stage not in ("dev", "pre"):
        die(f"RELEASE_MODE=prerelease 不支持 stage={stage}")
    if mode == "rc" and stage != "rc":
        die(f"RELEASE_MODE=rc 需要 stage=rc，而不是 {stage}")
    try:
        projects = json.loads(os.environ.get("PROJECTS", "") or "[]")
    except json.JSONDecodeError as exc:
        die(f"projects 不是合法 JSON: {exc}")
    if not isinstance(projects, list) or not projects:
        die("没有项目版本信息，无法发布")
    target_sha = os.environ.get("TARGET_SHA", "").strip()
    if not target_sha:
        die("缺少 target-sha")
    owner, repo = repo_owner_name()
    run_url = os.environ.get("RUN_URL", "").strip()
    milestone_number = os.environ.get("MILESTONE_NUMBER", "").strip()
    milestone_title = os.environ.get("MILESTONE_TITLE", "").strip()
    files_dir = os.environ.get("FILES_DIRECTORY", "").strip()
    draft_dir = os.environ.get("DRAFT_FILES_DIRECTORY", "").strip()

    if mode == "rc":
        rc_files = _files_in(files_dir)
        draft_files = _files_in(draft_dir)
        if compile_failed:
            log("rc 编译失败：不创建 rc 预览发布和正式版草稿")
            append_summary("### rc 发布\n- 编译失败，未创建 Release 和正式版草稿\n")
            return 0
        if not rc_files:
            die("rc 发布没有可用的 rc 产物")
        if not draft_files:
            die("rc 正式版草稿没有可用的产物")
        tag, title = _identity(projects, "stageVersion")
        body = _body(projects, "stageVersion", marker=False)
        log(f"创建 rc 预览发布: {tag}")
        rc_release = _create_release(
            owner, repo,
            target_sha=target_sha,
            tag=tag,
            title=title,
            body=body,
            files=rc_files,
            draft=False,
        )
        formal_tag, formal_title = _identity(projects, "formalVersion")
        formal_body = _body(projects, "formalVersion", marker=True)
        log(f"创建或更新正式版草稿: {formal_tag}")
        draft_id = _create_or_update_draft(
            owner, repo,
            target_sha=target_sha,
            tag=formal_tag,
            title=formal_title,
            body=formal_body,
            files=draft_files,
        )
        append_summary(
            f"### rc 发布\n- rc 预览发布: `{tag}` (#{rc_release.get('id')})\n"
            f"- 正式版草稿: `{formal_tag}` (#{draft_id})\n"
        )
        return 0

    files = _files_in(files_dir)
    release_error = None
    tag = ""
    if files:
        tag, title = _identity(projects, "stageVersion")
        body = _body(projects, "stageVersion", marker=False)
        log(f"创建 {stage} 预览发布: {tag}")
        try:
            release = _create_release(
                owner, repo,
                target_sha=target_sha,
                tag=tag,
                title=title,
                body=body,
                files=files,
                draft=False,
            )
            log(f"已创建预览发布: {release.get('html_url') or tag}")
        except Exception as exc:  # noqa: BLE001 - keep going to create the pre issue
            release_error = exc
            error(f"创建预览发布失败: {exc}")
    else:
        if compile_failed:
            log("编译失败且没有成功产物，跳过预览发布")
        else:
            die("没有可发布的产物")

    if stage == "pre" and compile_failed:
        _create_pre_issue(owner, repo, milestone_number, milestone_title, run_url)

    append_summary(
        f"### {stage} 发布\n"
        + (f"- 预览发布: `{tag}`\n" if files and not release_error else "- 预览发布: 未创建\n")
        + (f"- 编译失败: 是\n" if compile_failed else "- 编译失败: 否\n")
    )
    if release_error is not None:
        raise release_error
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        error(str(exc))
        append_summary(f"### 发布失败\n- 错误: {exc}\n")
        sys.exit(1)
