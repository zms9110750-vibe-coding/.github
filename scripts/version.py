#!/usr/bin/env python3
"""Resolve versions for every discovered project and the current stage.

The version object rules come from docs/版本.md and docs/触发与发布.md:

* ci always uses project metadata: <version>-ci.<run_number>.
* dev/pre/rc use a version object (milestone name or version label):
  SemVer -> logical release, release -> project metadata, valid version ->
  that version.  Differing or invalid version objects do not trigger.
* dev/pre/rc stage versions are <version>-<stage>.<sequence>+<metadata>.
* + labels carry version metadata.
"""

from __future__ import annotations

import json
import os
import re
import sys

from common import (
    api_request,
    append_summary,
    csharp_api_change,
    die,
    ensure_tag,
    error,
    event_name,
    find_baseline_tag,
    get_tags,
    graphql,
    is_strict_semver,
    is_valid_metadata,
    is_version_like,
    join_version,
    js_api_change,
    list_releases,
    load_event,
    log,
    logical_bump,
    parse_bool,
    parse_semver,
    repo_owner_name,
    repo_path,
    split_version,
    stage_sequence,
    validate_base_version,
    write_outputs,
)
from common import cleanup_temp_dirs


class Skip(Exception):
    """A normal 'do not trigger' condition (workflow succeeds, publishes nothing)."""


def _labels(primary):
    result = []
    for label in (primary or {}).get("labels") or []:
        if isinstance(label, dict):
            name = label.get("name")
        else:
            name = label
        if isinstance(name, str):
            result.append(name)
    return result


def _classify_version_object(name: str):
    if not isinstance(name, str):
        return None
    if name.lower() == "semver":
        return "semver", "semver"
    if name.lower() == "release":
        return "release", "release"
    if is_version_like(name):
        return "value", f"value:{name}"
    return None


def _metadata_from_labels(labels):
    metadata = []
    for name in labels:
        if not name.startswith("+"):
            continue
        candidate = name[1:]
        if is_valid_metadata(candidate):
            metadata.append(candidate)
    return metadata


def _primary_from_event(stage: str, event: dict):
    name = event_name()
    action = event.get("action")
    if stage == "ci":
        if name != "pull_request" or action != "closed":
            raise Skip("ci 阶段只在 PR 合并时触发")
        pr = event.get("pull_request") or {}
        if not isinstance(pr, dict) or pr.get("merged") is not True:
            raise Skip("ci 阶段只在 PR 合并时触发")
        return "pr", pr, event.get("pull_request")
    if stage == "dev":
        if name != "pull_request" or action != "closed":
            raise Skip("dev 阶段只在 PR 合并时触发")
        pr = event.get("pull_request") or {}
        if not isinstance(pr, dict) or pr.get("merged") is not True:
            raise Skip("dev 阶段只在 PR 合并时触发")
        return "pr", pr, None
    if stage == "pre":
        if name == "pull_request" and action == "closed":
            pr = event.get("pull_request") or {}
            if isinstance(pr, dict) and pr.get("merged") is True:
                return "pr", pr, None
            raise Skip("pre 阶段只在 PR 合并或 issue 关闭时触发")
        if name == "issues" and action == "closed":
            issue = event.get("issue") or {}
            if not isinstance(issue, dict):
                raise Skip("无法读取 issue 事件")
            owner, repo = repo_owner_name()
            number = issue.get("number")
            if number and _issue_closed_by_merged_pr(owner, repo, int(number)):
                raise Skip("issue 由已合并 PR 关闭，由 PR 合并事件负责触发")
            return "issue", issue, None
        raise Skip("pre 阶段只在 PR 合并或 issue 关闭时触发")
    if stage == "rc":
        if name != "milestone" or action != "closed":
            raise Skip("rc 阶段只在里程碑关闭时触发")
        milestone = event.get("milestone") or {}
        if not isinstance(milestone, dict):
            raise Skip("无法读取 milestone 事件")
        return "milestone", milestone, milestone
    raise Skip(f"未支持的 stage: {stage}")


def _issue_closed_by_merged_pr(owner: str, repo: str, issue_number: int) -> bool:
    query = """
    query($owner: String!, $repo: String!, $number: Int!) {
      repository(owner: $owner, name: $repo) {
        issue(number: $number) {
          timelineItems(last: 1, itemTypes: [CLOSED_EVENT]) {
            nodes {
              ... on ClosedEvent {
                closer {
                  __typename
                  ... on PullRequest {
                    merged
                    repository { nameWithOwner }
                  }
                  ... on Commit {
                    associatedPullRequests(first: 10) {
                      nodes { merged repository { nameWithOwner } }
                    }
                  }
                }
              }
            }
          }
        }
      }
    }
    """
    try:
        data = graphql(query, {"owner": owner, "repo": repo, "number": issue_number})
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"查询 issue 关闭者失败: {exc}") from exc
    nodes = (
        data.get("repository", {})
        .get("issue", {})
        .get("timelineItems", {})
        .get("nodes", [])
    )
    current_repo = f"{owner}/{repo}".lower()

    def same_repo(item):
        repository = item.get("repository") if isinstance(item, dict) else None
        name = repository.get("nameWithOwner") if isinstance(repository, dict) else ""
        return not name or str(name).lower() == current_repo

    for node in nodes or []:
        closer = (node or {}).get("closer")
        if not isinstance(closer, dict):
            continue
        if closer.get("__typename") == "PullRequest" and closer.get("merged") is True and same_repo(closer):
            return True
        if closer.get("__typename") == "Commit":
            prs = (closer.get("associatedPullRequests") or {}).get("nodes") or []
            if any(
                isinstance(pr, dict) and pr.get("merged") is True and same_repo(pr)
                for pr in prs
            ):
                return True
    return False


def _milestone_is_full(owner: str, repo: str, number) -> bool:
    milestone = api_request("GET", repo_path(owner, repo, f"milestones/{number}"))
    if not isinstance(milestone, dict):
        return False
    return milestone.get("open_issues", 1) == 0 and milestone.get("closed_issues", 0) > 0


def _closing_issue_refs_from_pr(pr: dict):
    owner, repo = repo_owner_name()
    number = pr.get("number")
    query = """
    query($owner: String!, $repo: String!, $number: Int!) {
      repository(owner: $owner, name: $repo) {
        pullRequest(number: $number) {
          closingIssuesReferences(first: 100) {
            nodes { number milestone { number } }
          }
        }
      }
    }
    """
    try:
        data = graphql(query, {"owner": owner, "repo": repo, "number": int(number)})
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"查询 PR 内联关闭 issue 失败: {exc}") from exc
    nodes = (
        data.get("repository", {})
        .get("pullRequest", {})
        .get("closingIssuesReferences", {})
        .get("nodes", [])
    )
    refs = {}
    for node in nodes or []:
        if not isinstance(node, dict) or not node.get("number"):
            continue
        milestone = node.get("milestone")
        milestone_number = milestone.get("number") if isinstance(milestone, dict) else None
        refs[int(node["number"])] = milestone_number
    return refs


_CLOSING_RE = re.compile(
    r"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b\s*:?\s*"
    r"((?:[\w.-]+/[\w.-]+)?#\d+(?:\s*(?:,|and|&)\s*(?:[\w.-]+/[\w.-]+)?#\d+)*)"
)


def _closing_issue_refs_from_commit(pr: dict):
    owner, repo = repo_owner_name()
    sha = pr.get("merge_commit_sha")
    if not sha:
        return {}
    commit = api_request("GET", repo_path(owner, repo, f"commits/{sha}"))
    message = ""
    if isinstance(commit, dict):
        message = ((commit.get("commit") or {}).get("message") or "")
    refs = {}
    for match in _CLOSING_RE.finditer(message):
        for token in re.findall(r"([\w.-]+/[\w.-]+)?#(\d+)", match.group(1)):
            prefix, number = token
            if prefix and prefix.lower() != f"{owner}/{repo}".lower():
                continue
            issue_number = int(number)
            if issue_number in refs:
                continue
            issue = api_request("GET", repo_path(owner, repo, f"issues/{issue_number}"))
            milestone = issue.get("milestone") if isinstance(issue, dict) else None
            refs[issue_number] = milestone.get("number") if isinstance(milestone, dict) else None
    return refs


def _check_inline_closing_milestones(pr: dict):
    refs = _closing_issue_refs_from_pr(pr)
    for number, milestone in _closing_issue_refs_from_commit(pr).items():
        refs.setdefault(number, milestone)
    if len(refs) > 1:
        milestones = set(refs.values())
        if len(milestones) > 1:
            raise Skip("同一 PR 内联关闭的多个 issue 里程碑不同，不触发 pre")


def _resolve_metadata_override():
    raw = os.environ.get("VERSION_METADATA", "").strip()
    if not raw:
        return None
    candidate = raw[1:] if raw.startswith("+") else raw
    if not is_valid_metadata(candidate):
        die(f"version-metadata 不是合法的版本元数据: {raw}")
    return candidate


def _event_metadata_labels(primary) -> list:
    return _metadata_from_labels(_labels(primary))


def _single_label_metadata(labels):
    unique = []
    for item in labels:
        if item not in unique:
            unique.append(item)
    if len(unique) > 1:
        raise Skip(f"多个 + 元数据 label 冲突: {', '.join('+' + x for x in unique)}")
    return unique[0] if unique else None


def _determine_version_source(stage, primary_kind, primary, explicit_source, version_input, label_meta):
    labels = _labels(primary) if primary_kind in ("pr", "issue") else []
    if explicit_source != "auto":
        if explicit_source == "value":
            if not version_input:
                die("version-source=value 需要 version 参数")
            if not is_version_like(version_input):
                raise Skip(f"version 不是有效版本字符串: {version_input}")
            return "value", version_input, _single_label_metadata(label_meta)
        if explicit_source in ("semver", "release"):
            metadata = _single_label_metadata(label_meta) if label_meta else None
            return explicit_source, explicit_source, metadata
        die(f"不支持的 version-source: {explicit_source}")

    if version_input:
        classified = _classify_version_object(version_input)
        if classified is None:
            raise Skip(f"version 不是合法版本作用对象: {version_input}")
        source, name = classified
        return source, name, _single_label_metadata(label_meta)

    if stage == "rc":
        title = primary.get("title") or ""
        classified = _classify_version_object(title)
        if classified is None:
            raise Skip(f"里程碑名字不是版本作用对象: {title}")
        source, name = classified
        return source, name, _single_label_metadata(label_meta)

    candidates = []
    for label in labels:
        if label.startswith("+"):
            continue
        classified = _classify_version_object(label)
        if classified:
            candidates.append((classified[0], label, classified[1]))

    milestone = primary.get("milestone")
    primary_milestone_number = None
    if isinstance(milestone, dict):
        primary_milestone_number = milestone.get("number")
        title = milestone.get("title") or ""
        classified = _classify_version_object(title)
        if classified is None:
            raise Skip(f"里程碑名字不是版本作用对象: {title}")
        candidates.append((classified[0], title, classified[1]))

    canonical = {item[2] for item in candidates}
    if not candidates:
        raise Skip("没有版本作用对象（里程碑或版本 label）")
    if len(canonical) > 1:
        raise Skip("版本作用对象名字不相同（里程碑与版本 label 冲突）")
    source, name, _canonical = candidates[0]
    return source, name, _single_label_metadata(label_meta)


def _project_version(project, language):
    raw = project.get("version")
    if raw is None:
        raw = ""
    return str(raw).strip()


def _logical_change(project, language, source, releases, tags, baseline_cache):
    raw = _project_version(project, language)
    if not raw:
        die(f"项目缺少版本元数据: {project['projectPath']}")
    if not is_strict_semver(raw):
        die(f"逻辑发版需要项目元数据版本是标准语义化版本: {project['projectPath']} -> {raw}")
    core, metadata = split_version(raw)
    tag = find_baseline_tag(project, raw, releases, tags)
    if not tag:
        die(
            f"找不到描述项目版本 {raw} 的 tag/Release，无法进行逻辑发版: "
            f"{project['projectPath']}"
        )
    cache_key = (language, project["projectPath"], tag)
    if cache_key in baseline_cache:
        change = baseline_cache[cache_key]
    else:
        if language == "csharp":
            if project.get("kind") != "library":
                die(f"可执行程序不是标准库，不能使用 SemVer 逻辑发版: {project['projectPath']}")
            change = csharp_api_change(project, tag)
        else:
            change = js_api_change(project, language, tag, releases, tags)
        baseline_cache[cache_key] = change
    log(f"逻辑发版: {project['projectPath']} 基线 {raw} ({tag}) 变化={change}")
    new_core = logical_bump(core, change)
    return new_core, metadata, change, tag


def main() -> int:
    stage = os.environ.get("STAGE", "").strip()
    language = os.environ.get("LANGUAGE", "").strip()
    if stage not in ("ci", "dev", "pre", "rc"):
        die(f"不支持的 stage: {stage!r}")
    if language not in ("csharp", "js", "ts"):
        die(f"不支持的 language: {language!r}")
    raw_projects = os.environ.get("PROJECTS", "").strip()
    if not raw_projects:
        die("缺少发现结果 projects")
    try:
        projects = json.loads(raw_projects)
    except json.JSONDecodeError as exc:
        die(f"projects 不是合法 JSON: {exc}")
    if not isinstance(projects, list) or not projects:
        die("没有发现可打包项目")

    semver_required = parse_bool(os.environ.get("SEMVER", "false"))
    explicit_source = (os.environ.get("VERSION_SOURCE", "auto") or "auto").strip().lower()
    if explicit_source not in ("auto", "semver", "release", "value"):
        die(f"不支持的 version-source: {explicit_source}")
    version_input = os.environ.get("VERSION", "").strip()
    # ci always uses project metadata; version object rules (including + labels
    # and the explicit metadata override) do not apply to ci.
    metadata_override = _resolve_metadata_override() if stage != "ci" else None

    event = load_event()
    primary_kind, primary, special = _primary_from_event(stage, event)
    owner, repo = repo_owner_name()

    primary_milestone_number = None
    primary_milestone_title = ""
    if stage in ("dev", "pre"):
        milestone = primary.get("milestone") if isinstance(primary, dict) else None
        if isinstance(milestone, dict):
            primary_milestone_number = milestone.get("number")
            primary_milestone_title = milestone.get("title") or ""
        if stage == "pre":
            if not isinstance(milestone, dict) or primary_milestone_number is None:
                raise Skip("pre 阶段的 PR/issue 必须带有里程碑")
            if not _milestone_is_full(owner, repo, primary_milestone_number):
                raise Skip("里程碑进度未满")
            if primary_kind == "pr":
                _check_inline_closing_milestones(primary)
    if stage == "rc":
        primary_milestone_number = primary.get("number")
        primary_milestone_title = primary.get("title") or ""

    label_meta = _event_metadata_labels(primary) if primary_kind in ("pr", "issue") else []

    if stage == "ci":
        source = "project"
        object_name = ""
        effective_meta_override = None  # ci ignores version object rules and + labels
    else:
        source, object_name, label_metadata = _determine_version_source(
            stage, primary_kind, primary, explicit_source, version_input, label_meta
        )
        if metadata_override is not None:
            effective_meta_override = metadata_override
        elif label_metadata is not None:
            effective_meta_override = label_metadata
        else:
            effective_meta_override = None

    releases = list_releases() if stage != "ci" else []
    tags = get_tags() if stage != "ci" else []
    run_number = os.environ.get("RUN_NUMBER", "").strip()
    if stage == "ci" and not run_number:
        die("ci 需要 run-number")

    baseline_cache = {}
    resolved = []
    for project in projects:
        raw = _project_version(project, language)
        embedded_meta = ""
        item_source = source

        if stage == "ci":
            if not raw:
                die(f"ci 阶段需要项目元数据版本: {project['projectPath']}")
            core, embedded_meta = split_version(raw)
            validate_base_version(core, semver_required, f"项目 {project['projectPath']} 的版本")
            formal_core = core
            metadata = embedded_meta
            stage_version = join_version(f"{core}-ci.{run_number}", metadata)
            formal_version = join_version(formal_core, metadata)
        else:
            if source == "value":
                # object_name comes either from the explicit version input or
                # from the triggering label/milestone.
                core, embedded_meta = split_version(object_name)
                validate_base_version(core, semver_required, f"version {object_name}")
            elif source == "release":
                if not raw:
                    die(f"项目缺少版本元数据: {project['projectPath']}")
                core, embedded_meta = split_version(raw)
                validate_base_version(core, semver_required, f"项目 {project['projectPath']} 的版本")
            elif source == "semver":
                core, embedded_meta, _change, _tag = _logical_change(
                    project, language, source, releases, tags, baseline_cache
                )
                validate_base_version(core, True, f"逻辑发版结果 {project['projectPath']}")
            else:
                die(f"未支持的版本来源: {source}")

            metadata = (
                effective_meta_override
                if effective_meta_override is not None
                else embedded_meta
            )
            formal_version = join_version(core, metadata)
            if semver_required and not is_strict_semver(formal_version):
                die(f"生成的标准语义化版本不合法: {formal_version}")
            n = stage_sequence(core, stage, tags, releases)
            stage_version = join_version(f"{core}-{stage}.{n}", metadata)
            if semver_required and not is_strict_semver(stage_version):
                die(f"生成的标准语义化阶段版本不合法: {stage_version}")

        enriched = dict(project)
        enriched.update({
            "versionSource": item_source,
            "versionObject": object_name if stage != "ci" else "",
            "versionCore": core,
            "metadata": metadata,
            "formalVersion": formal_version,
            "stageVersion": stage_version,
            "version": stage_version,
        })
        resolved.append(enriched)

    write_outputs({
        "projects": json.dumps(resolved, ensure_ascii=False, separators=(",", ":")),
        "skip": "false",
        "reason": "",
        "milestoneNumber": "" if primary_milestone_number is None else str(primary_milestone_number),
        "milestoneTitle": primary_milestone_title,
        "versionObject": object_name if stage != "ci" else "",
        "versionSource": source,
    })
    log(f"版本解析完成（stage={stage}, source={source}）")
    for project in resolved:
        log(
            f"  - {project['projectPath']}: formal={project['formalVersion']} "
            f"stage={project['stageVersion']}"
        )
    append_summary(
        f"### 版本解析 ({stage})\n"
        f"- 版本来源: {source}\n"
        + "".join(
            f"- `{project['name']}`: `{project['stageVersion']}`"
            + (f" -> 正式版 `{project['formalVersion']}`" if stage == "rc" else "")
            + "\n"
            for project in resolved
        )
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Skip as exc:
        log(f"不触发: {exc}")
        write_outputs({
            "projects": "[]",
            "skip": "true",
            "reason": str(exc),
            "milestoneNumber": "",
            "milestoneTitle": "",
            "versionObject": "",
            "versionSource": "",
        })
        append_summary(f"### 不触发\n- 原因: {exc}\n")
        sys.exit(0)
    except Exception as exc:  # noqa: BLE001
        error(str(exc))
        append_summary(f"### 版本解析失败\n- 错误: {exc}\n")
        sys.exit(1)
    finally:
        cleanup_temp_dirs()
