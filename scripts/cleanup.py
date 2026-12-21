#!/usr/bin/env python3
"""Delete internal Actions artifacts of the current workflow run by prefix."""

from __future__ import annotations

import os
import sys

from common import api_request, die, error, log, repo_owner_name, repo_path, warn


def _run_artifacts(owner: str, repo: str, run_id: str):
    results = []
    page = 1
    while True:
        path = repo_path(owner, repo, f"actions/runs/{run_id}/artifacts")
        data = api_request("GET", f"{path}?per_page=100&page={page}")
        if not isinstance(data, dict) or not isinstance(data.get("artifacts"), list):
            die(f"GitHub API 返回的不是 artifact 列表: {path}")
        items = data["artifacts"]
        results.extend(items)
        if len(items) < 100:
            return results
        page += 1


def main() -> int:
    prefix = os.environ.get("PREFIX", "").strip()
    run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
    if not run_id:
        die("缺少 GITHUB_RUN_ID")
    owner, repo = repo_owner_name()
    artifacts = _run_artifacts(owner, repo, run_id)
    removed = 0
    for artifact in artifacts:
        if not isinstance(artifact, dict):
            continue
        name = artifact.get("name") or ""
        if prefix and not name.startswith(prefix):
            continue
        artifact_id = artifact.get("id")
        if not artifact_id:
            continue
        try:
            api_request("DELETE", repo_path(owner, repo, f"actions/artifacts/{artifact_id}"))
            removed += 1
            log(f"已删除内部 artifact: {name}")
        except Exception as exc:  # noqa: BLE001 - cleanup is best effort
            warn(f"清理内部 artifact 失败（忽略）: {name}: {exc}")
    log(f"清理完成，共删除 {removed} 个内部 artifact")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        error(str(exc))
        sys.exit(1)
