"""Shared helpers for the org-dotgithub workflows and composite actions.

This module intentionally depends only on the Python standard library.  The
GitHub-hosted ubuntu runner provides python3, git, dotnet, node, npm, corepack,
npx and gh, but no third-party Python packages are assumed.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import uuid
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path


# ---------------------------------------------------------------------------
# Basic process / output helpers
# ---------------------------------------------------------------------------

def repo_root() -> str:
    return os.path.realpath(os.environ.get("GITHUB_WORKSPACE") or os.getcwd())


def log(message: str = "") -> None:
    print(message, flush=True)


def warn(message: str) -> None:
    print(f"::warning::{message}", flush=True)


def error(message: str) -> None:
    print(f"::error::{message}", flush=True)


def die(message: str) -> None:
    raise RuntimeError(message)


def run(args, cwd=None, env=None, check=True, capture=True, text=True):
    full_env = os.environ.copy()
    if env:
        full_env.update({k: str(v) for k, v in env.items()})
    args = list(args)
    # Windows CreateProcess does not resolve .cmd shims for npm/npx/corepack;
    # the hosted workflows run on Linux, but this keeps local runs possible too.
    if os.name == "nt" and args and args[0] in ("npm", "npx", "pnpm", "yarn", "corepack"):
        resolved = shutil.which(args[0] + ".cmd")
        if resolved:
            args[0] = resolved
    proc = subprocess.run(
        args,
        cwd=cwd,
        env=full_env,
        text=text,
        capture_output=capture,
        encoding="utf-8" if text else None,
        errors="replace" if text else None,
    )
    if check and proc.returncode != 0:
        out = ""
        if capture:
            out = (proc.stdout or "") + (proc.stderr or "")
        raise RuntimeError(
            f"命令失败（退出码 {proc.returncode}）: {' '.join(str(a) for a in args)}\n{tail(out)}"
        )
    return proc


def tail(text: str, lines: int = 80) -> str:
    if not text:
        return ""
    parts = text.rstrip().splitlines()
    return "\n".join(parts[-lines:])


def files_in(directory: str):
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
        die(f"下载的产物中有重复附件名: {directory}")
    return files


def write_outputs(values: dict) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        for key, value in values.items():
            log(f"[output] {key}={value}")
        return
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            value = "" if value is None else str(value)
            delimiter = f"ORG_DOTGITHUB_{uuid.uuid4().hex}"
            handle.write(f"{key}<<{delimiter}\n{value}\n{delimiter}\n")


def append_summary(markdown: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(markdown)
            if not markdown.endswith("\n"):
                handle.write("\n")
    else:
        log(markdown)


def read_json_env(name: str, default=None):
    raw = os.environ.get(name, "")
    if raw is None or not str(raw).strip():
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        die(f"环境变量 {name} 不是合法 JSON: {exc}")


def parse_string_list(raw: str, *, allow_comma: bool = False):
    """Parse a JSON array, a JSON string, or newline (optionally comma) list."""
    if raw is None:
        return []
    text = str(raw).strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        parsed = None
    if parsed is not None:
        if isinstance(parsed, str):
            return [parsed.strip()] if parsed.strip() else []
        if isinstance(parsed, list):
            result = []
            for item in parsed:
                if not isinstance(item, (str, int, float)):
                    die(f"列表中的元素必须是字符串: {item!r}")
                item = str(item).strip()
                if item:
                    result.append(item)
            return result
        die(f"列表必须是 JSON 数组或字符串: {text!r}")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if allow_comma and len(lines) == 1 and "," in lines[0]:
        lines = [part.strip() for part in lines[0].split(",") if part.strip()]
    return lines


def parse_list_env_safe(name: str):
    return parse_string_list(os.environ.get(name, ""))


def parse_bool(value, default: bool = False) -> bool:
    if value is None or str(value).strip() == "":
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def load_event() -> dict:
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}


def event_name() -> str:
    return os.environ.get("GITHUB_EVENT_NAME", "")


def repo_owner_name():
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" not in repo:
        die("缺少 GITHUB_REPOSITORY")
    owner, name = repo.split("/", 1)
    return owner, name


# ---------------------------------------------------------------------------
# GitHub REST / GraphQL helpers
# ---------------------------------------------------------------------------

API_URL = (os.environ.get("GITHUB_API_URL") or "https://api.github.com").rstrip("/")
UPLOAD_URL = (os.environ.get("GITHUB_UPLOAD_URL") or "https://uploads.github.com").rstrip("/")


def _token() -> str:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        die("缺少 GITHUB_TOKEN（workflow 需要向 Action 传入 github.token）")
    return token


def api_request(method: str, path: str, data=None, raw=None, headers=None):
    if path.startswith("http://") or path.startswith("https://"):
        url = path
    else:
        url = API_URL + "/" + path.lstrip("/")
    hdrs = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "org-dotgithub",
        "Authorization": f"Bearer {_token()}",
    }
    if headers:
        for key, value in headers.items():
            if key.lower() == "authorization":
                continue
            hdrs[key] = value
    body = None
    if raw is not None:
        if isinstance(raw, (bytes, bytearray)):
            body = bytes(raw)
        else:
            with open(raw, "rb") as handle:
                body = handle.read()
        hdrs.setdefault("Content-Type", "application/octet-stream")
    elif data is not None:
        body = json.dumps(data).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            status = response.status
            payload = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise RuntimeError(
            f"GitHub API {method} {url} 失败: HTTP {exc.code}\n{tail(detail, 40)}"
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"GitHub API {method} {url} 连接失败: {exc}") from exc
    if not payload:
        return None if status != 204 else None
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return payload.decode("utf-8", "replace")


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Do not forward credentials when GitHub redirects an asset to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is None:
            return None
        old_host = urllib.parse.urlsplit(req.full_url).netloc
        new_host = urllib.parse.urlsplit(newurl).netloc
        if old_host != new_host:
            for mapping in (redirected.headers, redirected.unredirected_hdrs):
                for key in list(mapping):
                    if key.lower() == "authorization":
                        mapping.pop(key, None)
        return redirected


def api_download(path: str) -> bytes:
    if path.startswith("http://") or path.startswith("https://"):
        url = path
    else:
        url = API_URL + "/" + path.lstrip("/")
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/octet-stream",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "org-dotgithub",
            "Authorization": f"Bearer {_token()}",
        },
    )
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    try:
        with opener.open(request, timeout=300) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise RuntimeError(
            f"GitHub API 下载失败: GET {url} 失败: HTTP {exc.code}\n{tail(detail, 40)}"
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"GitHub API 下载连接失败: {exc}") from exc


def api_paginate(path: str):
    results = []
    separator = "&" if "?" in path else "?"
    page = 1
    while True:
        page_path = f"{path}{separator}per_page=100&page={page}"
        data = api_request("GET", page_path)
        if not isinstance(data, list):
            die(f"GitHub API 返回的不是列表: {path}")
        results.extend(data)
        if len(data) < 100:
            return results
        page += 1


def graphql(query: str, variables: dict):
    url = os.environ.get("GITHUB_GRAPHQL_URL") or f"{API_URL}/graphql"
    data = api_request("POST", url, data={"query": query, "variables": variables})
    if isinstance(data, dict) and data.get("errors"):
        raise RuntimeError(f"GitHub GraphQL 失败: {json.dumps(data['errors'], ensure_ascii=False)}")
    return data.get("data", {}) if isinstance(data, dict) else {}


_releases_cache = None


def list_releases(force: bool = False):
    global _releases_cache
    if _releases_cache is None or force:
        owner, repo = repo_owner_name()
        _releases_cache = api_paginate(f"/repos/{owner}/{repo}/releases")
    return _releases_cache


def repo_path(owner: str, repo: str, suffix: str) -> str:
    return f"/repos/{owner}/{repo}/{suffix.lstrip('/')}"


# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------

def git(args, cwd=None, check=True):
    return run(["git", *args], cwd=cwd or repo_root(), check=check)


def git_stdout(args, cwd=None, check=True) -> str:
    return git(args, cwd=cwd, check=check).stdout.strip()


def get_tags():
    proc = git(["tag", "--list"], check=False)
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def tag_exists(tag: str) -> bool:
    proc = git(["rev-parse", "--verify", "--quiet", f"refs/tags/{tag}"], check=False)
    return proc.returncode == 0


def ensure_tag(tag: str) -> bool:
    if tag_exists(tag):
        return True
    # fetch-depth: 0/fetch-tags: true normally makes every release tag available.
    git(["fetch", "--tags", "--force", "origin"], check=False)
    return tag_exists(tag)


def extract_git_ref(tag: str, dest: str) -> None:
    if not ensure_tag(tag):
        die(f"找不到基线 tag: {tag}")
    os.makedirs(dest, exist_ok=True)
    archive_dir = tempfile.mkdtemp(prefix="org-dotgithub-archive-")
    archive = os.path.join(archive_dir, "ref.tar")
    try:
        git(["archive", "--format=tar", tag, "-o", archive])
        with tarfile.open(archive, "r:") as tar:
            try:
                tar.extractall(dest, filter="data")
            except TypeError:
                tar.extractall(dest)
    finally:
        shutil.rmtree(archive_dir, ignore_errors=True)


_baseline_checkouts = {}


def baseline_checkout(tag: str) -> str:
    """Extract (once per process) the source tree of a baseline tag."""
    if tag in _baseline_checkouts:
        return _baseline_checkouts[tag]
    root = os.path.join(make_temp_dir("org-dotgithub-baseline-"), "src")
    extract_git_ref(tag, root)
    _baseline_checkouts[tag] = root
    return root


_temp_roots = []


def make_temp_dir(prefix: str = "org-dotgithub-") -> str:
    path = tempfile.mkdtemp(prefix=prefix)
    _temp_roots.append(path)
    return path


def cleanup_temp_dirs() -> None:
    for path in _temp_roots:
        shutil.rmtree(path, ignore_errors=True)


# ---------------------------------------------------------------------------
# Path and filename helpers
# ---------------------------------------------------------------------------

def rel_posix(path: str, base: str = "") -> str:
    base_path = Path(base).resolve() if base else Path(repo_root()).resolve()
    return Path(path).resolve().relative_to(base_path).as_posix()


def to_abs(path: str) -> str:
    return path if os.path.isabs(path) else os.path.join(repo_root(), path)


def inside_repo(path: str) -> bool:
    try:
        Path(os.path.realpath(path)).relative_to(Path(repo_root()).resolve())
        return True
    except ValueError:
        return False


def sanitize_component(value: str) -> str:
    text = str(value).strip()
    text = re.sub(r'[\\/:*?"<>|\r\n\t]', "-", text)
    text = re.sub(r"\s+", "-", text)
    text = text.strip(" .")
    return text or "project"


def asset_file_name(project_name: str, version: str, platform_label: str, extension: str) -> str:
    platform = f"-{platform_label}" if platform_label else ""
    return f"{sanitize_component(project_name)}v{version}{platform}{extension}"


# ---------------------------------------------------------------------------
# Version helpers
# ---------------------------------------------------------------------------

METADATA_RE = re.compile(r"^[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*$")
VERSION_LIKE_RE = re.compile(
    r"^\d+(?:\.\d+)+"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)


def is_valid_metadata(value: str) -> bool:
    return bool(value) and bool(METADATA_RE.fullmatch(value))


def is_version_like(value: str) -> bool:
    return bool(value) and bool(VERSION_LIKE_RE.fullmatch(value))


def is_strict_semver(value: str) -> bool:
    return bool(value) and bool(SEMVER_RE.fullmatch(value))


def split_version(value: str):
    """Split a trailing SemVer build metadata section from a version string."""
    value = "" if value is None else str(value)
    if "+" in value:
        core, metadata = value.split("+", 1)
        if is_valid_metadata(metadata):
            return core, metadata
    return value, ""


def join_version(core: str, metadata: str) -> str:
    return f"{core}+{metadata}" if metadata else core


def parse_semver(value: str):
    match = SEMVER_RE.fullmatch(value or "")
    if not match:
        return None
    return match.group(1), match.group(2), match.group(3), match.group(4) or "", match.group(5) or ""


def validate_base_version(value: str, require_semver: bool, what: str) -> None:
    if require_semver and not is_strict_semver(value):
        die(f"{what} 不是合法的标准语义化版本: {value}")


def logical_bump(core: str, change: str) -> str:
    parsed = parse_semver(core)
    if not parsed:
        die(f"逻辑发版需要标准语义化版本作为基线: {core}")
    major, minor, patch = (int(parsed[0]), int(parsed[1]), int(parsed[2]))
    if major > 0:
        if change == "breaking":
            return f"{major + 1}.0.0"
        if change == "feature":
            return f"{major}.{minor + 1}.0"
        return f"{major}.{minor}.{patch + 1}"
    # 0.x: breaking bumps minor, additions and no changes bump patch.
    if change == "breaking":
        return f"0.{minor + 1}.0"
    return f"0.{minor}.{patch + 1}"


def stage_sequence(core: str, stage: str, tags, releases, project_name: str = "") -> int:
    """Return the next sequence for <core>-<stage>.<n> (starts at 0)."""
    if project_name:
        tag_prefix = f"{project_name}/v"
        tag_re = re.compile(
            r"^" + re.escape(tag_prefix + core) + r"-" + re.escape(stage)
            + r"\.(\d+)(?:\+.*)?$"
        )
        asset_prefix = f"{sanitize_component(project_name)}v{core}-{stage}."
        asset_re = re.compile(
            r"^" + re.escape(asset_prefix) + r"(\d+)(?=[+.\-]|$)"
        )
    else:
        tag_re = re.compile(
            r"^v" + re.escape(core) + r"-" + re.escape(stage) + r"\.(\d+)(?:\+.*)?$"
        )
        asset_re = re.compile(
            r"v" + re.escape(core) + r"-" + re.escape(stage) + r"\.(\d+)(?=[+.\-]|$)"
        )
    maximum = -1
    for tag in tags:
        match = tag_re.match(tag)
        if match:
            maximum = max(maximum, int(match.group(1)))
    for release in releases:
        for asset in release.get("assets") or []:
            name = asset.get("name") or ""
            match = asset_re.search(name)
            if match:
                maximum = max(maximum, int(match.group(1)))
    return maximum + 1


def node_platform_label(engines_node) -> str:
    """Derive nodejs<major> from engines.node, or return '' when ambiguous."""
    if not isinstance(engines_node, str):
        return ""
    text = engines_node.strip()
    if not text:
        return ""
    majors = set()
    for match in re.finditer(r"(?<![\d.])(?:v)?(\d+)(?:\.(?:\d+|[xX*])){0,2}(?![\d.])", text):
        majors.add(int(match.group(1)))
    if len(majors) == 1:
        return f"nodejs{next(iter(majors))}"
    return ""


def find_baseline_tag(project: dict, raw_version: str, releases, tags) -> str:
    """Find the tag/release that describes raw_version for this project."""
    name = sanitize_component(project.get("name", ""))
    prefix = f"{name}v{raw_version}"
    for release in releases:
        if release.get("draft"):
            continue
        for asset in release.get("assets") or []:
            asset_name = asset.get("name") or ""
            if asset_name.startswith(prefix):
                next_char = asset_name[len(prefix):len(prefix) + 1]
                if next_char in ("", "+", "-", "."):
                    tag = release.get("tag_name")
                    if tag and ensure_tag(tag):
                        return tag
    for candidate in (f"v{raw_version}", raw_version):
        if ensure_tag(candidate):
            return candidate
    return ""


# ---------------------------------------------------------------------------
# Node.js / package.json helpers
# ---------------------------------------------------------------------------

NODE_SKIP_DIRS = {".git", "node_modules"}


def read_json_file(path: str):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return None


def package_workspace_patterns(data) -> list:
    if not isinstance(data, dict):
        return []
    workspaces = data.get("workspaces")
    if isinstance(workspaces, list):
        return [str(item) for item in workspaces if isinstance(item, str)]
    if isinstance(workspaces, dict) and isinstance(workspaces.get("packages"), list):
        return [str(item) for item in workspaces["packages"] if isinstance(item, str)]
    return []


def parse_pnpm_workspace(path: str):
    """Return (valid_file, patterns). Only the packages list is needed."""
    if not os.path.isfile(path):
        return False, []
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.readlines()
    except OSError:
        return False, []
    patterns = []
    in_packages = False
    saw_packages_key = False
    for raw in lines:
        line = raw.rstrip("\r\n")
        # Remove comments outside quotes by a small scanner.
        cleaned = []
        quote = None
        for char in line:
            if quote:
                cleaned.append(char)
                if char == quote:
                    quote = None
            elif char in ("'", '"'):
                quote = char
                cleaned.append(char)
            elif char == "#":
                break
            else:
                cleaned.append(char)
        line = "".join(cleaned).rstrip()
        if not line.strip():
            continue
        if not in_packages:
            match = re.match(r"^packages\s*:\s*(.*)$", line)
            if match:
                in_packages = True
                saw_packages_key = True
                rest = match.group(1).strip()
                if rest:
                    if rest.startswith("["):
                        try:
                            parsed = json.loads(rest)
                            if isinstance(parsed, list):
                                patterns.extend(str(item) for item in parsed if isinstance(item, str))
                        except json.JSONDecodeError:
                            pass
                    else:
                        patterns.append(_unquote_yaml_scalar(rest))
            continue
        if not raw[:1].isspace() and not raw.lstrip().startswith("-"):
            break
        match = re.match(r"^\s*-\s*(.+?)\s*$", raw)
        if match:
            patterns.append(_unquote_yaml_scalar(match.group(1).strip()))
    if not saw_packages_key:
        # pnpm-workspace.yaml without a packages key is still a readable file;
        # it simply lists no projects.
        return True, []
    return True, patterns


def _unquote_yaml_scalar(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def _workspace_matches(root: str, patterns):
    positive = [p for p in patterns if p and not p.startswith("!")]
    negative = [p[1:] for p in patterns if p and p.startswith("!")]
    found = set()
    for pattern in positive:
        pattern = pattern.strip()
        if not pattern:
            continue
        full_pattern = os.path.join(root, pattern)
        root_real = os.path.realpath(root)
        for match in __import__("glob").glob(full_pattern, recursive=True):
            if not os.path.isdir(match):
                continue
            match_real = os.path.realpath(match)
            try:
                Path(match_real).relative_to(Path(root_real))
            except ValueError:
                continue
            rel = os.path.relpath(match, root).replace(os.sep, "/")
            if "node_modules" in rel.split("/"):
                continue
            if any(fnmatch.fnmatchcase(rel, neg) for neg in negative):
                continue
            package_json = os.path.join(match, "package.json")
            if os.path.isfile(package_json):
                found.add(os.path.realpath(package_json))
    return found


def workspace_projects(set_root: str, patterns) -> list:
    return sorted(_workspace_matches(set_root, patterns))


def find_workspace_root(start_dir: str, boundary: str) -> str:
    start_dir = os.path.realpath(start_dir)
    boundary = os.path.realpath(boundary)
    lock_root = None
    current = start_dir
    while True:
        if os.path.isfile(os.path.join(current, "pnpm-workspace.yaml")):
            return current
        package_json = os.path.join(current, "package.json")
        data = read_json_file(package_json)
        if isinstance(data, dict) and package_workspace_patterns(data):
            return current
        if lock_root is None and any(
            os.path.isfile(os.path.join(current, name))
            for name in ("package-lock.json", "pnpm-lock.yaml", "yarn.lock")
        ):
            lock_root = current
        if current == boundary or os.path.dirname(current) == current:
            break
        parent = os.path.dirname(current)
        try:
            Path(parent).relative_to(Path(boundary))
        except ValueError:
            break
        current = parent
    return lock_root or start_dir


def _project_package_manager(workspace_root: str) -> str:
    data = read_json_file(os.path.join(workspace_root, "package.json"))
    package_manager = ""
    if isinstance(data, dict) and isinstance(data.get("packageManager"), str):
        package_manager = data["packageManager"].lower()
    if package_manager.startswith("pnpm"):
        return "pnpm"
    if package_manager.startswith("yarn"):
        return "yarn"
    if package_manager.startswith("npm"):
        return "npm"
    if os.path.isfile(os.path.join(workspace_root, "pnpm-lock.yaml")):
        return "pnpm"
    if os.path.isfile(os.path.join(workspace_root, "yarn.lock")):
        return "yarn"
    return "npm"


def _pm_prefix(pm: str):
    if pm == "pnpm":
        if shutil.which("pnpm"):
            return ["pnpm"]
        if shutil.which("corepack"):
            return ["corepack", "pnpm"]
        return ["npx", "--yes", "pnpm@10"]
    if pm == "yarn":
        if shutil.which("yarn"):
            return ["yarn"]
        if shutil.which("corepack"):
            return ["corepack", "yarn"]
        return ["npx", "--yes", "yarn@1"]
    return ["npm"]


def package_manager_prefix(workspace_root: str):
    return _pm_prefix(_project_package_manager(workspace_root))


def install_node_dependencies(workspace_root: str) -> None:
    pm = _project_package_manager(workspace_root)
    prefix = _pm_prefix(pm)
    env = {"COREPACK_ENABLE_DOWNLOAD_PROMPT": "0", "CI": "1"}
    if pm == "npm":
        args = prefix + (["ci"] if os.path.isfile(os.path.join(workspace_root, "package-lock.json")) else ["install"])
    elif pm == "pnpm":
        args = prefix + ["install"]
        if os.path.isfile(os.path.join(workspace_root, "pnpm-lock.yaml")):
            args.append("--frozen-lockfile")
    else:
        args = prefix + ["install"]
        lockfile = os.path.join(workspace_root, "yarn.lock")
        berry = False
        if os.path.isfile(lockfile):
            try:
                with open(lockfile, encoding="utf-8", errors="replace") as handle:
                    berry = "__metadata" in handle.read(4096)
            except OSError:
                pass
        args.append("--immutable" if berry else "--frozen-lockfile")
    log(f"安装 Node 依赖: {' '.join(args)} (cwd={workspace_root})")
    proc = run(args, cwd=workspace_root, env=env, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"安装 Node 依赖失败: {' '.join(args)}\n{tail((proc.stdout or '') + (proc.stderr or ''))}"
        )


def run_package_script(project_dir: str, workspace_root: str, script: str) -> None:
    prefix = package_manager_prefix(workspace_root)
    args = prefix + ["run", script]
    log(f"运行脚本: {' '.join(args)} (cwd={project_dir})")
    proc = run(args, cwd=project_dir, env={"CI": "1", "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0"}, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"脚本 {script} 失败: {' '.join(args)}\n{tail((proc.stdout or '') + (proc.stderr or ''))}"
        )


def find_local_tsc(project_dir: str, workspace_root: str):
    candidates = []
    current = project_dir
    while True:
        candidates.append(os.path.join(current, "node_modules", "typescript", "bin", "tsc"))
        if os.path.realpath(current) == os.path.realpath(workspace_root) or os.path.dirname(current) == current:
            break
        parent = os.path.dirname(current)
        try:
            Path(parent).relative_to(Path(workspace_root))
        except ValueError:
            break
        current = parent
    candidates.append(os.path.join(workspace_root, "node_modules", "typescript", "bin", "tsc"))
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    return ""


def js_source_files(project_dir: str):
    files = []
    for root, dirs, names in os.walk(project_dir):
        dirs[:] = [d for d in dirs if d not in NODE_SKIP_DIRS]
        rel_root = os.path.relpath(root, project_dir).replace(os.sep, "/")
        if rel_root.startswith("node_modules"):
            continue
        for name in names:
            if name.endswith((".js", ".mjs", ".cjs")):
                files.append(os.path.join(root, name))
    return sorted(files)


def parse_json_from_output(text: str):
    text = (text or "").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                pass
    raise ValueError(f"无法解析 JSON 输出: {tail(text, 20)}")


# ---------------------------------------------------------------------------
# C# / MSBuild helpers
# ---------------------------------------------------------------------------

CSHARP_SKIP_DIRS = {".git", "node_modules", "bin", "obj", ".vs"}

MSBUILD_PROPERTIES = [
    "Version",
    "PackageVersion",
    "TargetFramework",
    "TargetFrameworks",
    "OutputType",
    "IsTestProject",
    "AssemblyName",
    "PackageId",
    "UseWPF",
    "UseWindowsForms",
    "RuntimeIdentifiers",
    "RuntimeIdentifier",
    "TargetPath",
]


def msbuild_properties(project_path: str, *, tfm: str = "", config: str = "Release") -> dict:
    if not shutil.which("dotnet"):
        die("找不到 dotnet，C# 操作需要先执行 actions/setup-dotnet")
    args = [
        "dotnet", "msbuild", project_path,
        "-nologo",
        "-p:Configuration=" + config,
        "-p:EnableWindowsTargeting=true",
    ]
    if tfm:
        args.append("-p:TargetFramework=" + tfm)
    args.append("-getProperty:" + ",".join(MSBUILD_PROPERTIES))
    env = {
        "DOTNET_NOLOGO": "1",
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
    }
    proc = run(args, env=env, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"dotnet msbuild 失败: {project_path}\n{tail(proc.stdout + proc.stderr)}")
    text = proc.stdout.strip()
    try:
        start = text.find("{")
        data = json.loads(text[start:]) if start >= 0 else json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"无法解析 dotnet msbuild 输出: {project_path}\n{tail(text)}") from exc
    props = data.get("Properties") or data
    return {key: ("" if value is None else str(value)) for key, value in props.items()}


def read_csproj_xml(project_path: str):
    try:
        tree = ET.parse(project_path)
    except (OSError, ET.ParseError):
        return None
    root = tree.getroot()
    tag = root.tag.split("}", 1)[-1]
    if tag != "Project":
        return None
    return root


def read_slnx_projects(slnx_path: str):
    try:
        tree = ET.parse(slnx_path)
    except (OSError, ET.ParseError):
        return None
    root = tree.getroot()
    tag = root.tag.split("}", 1)[-1]
    if tag != "Solution":
        return None
    projects = []
    solution_dir = os.path.dirname(os.path.realpath(slnx_path))
    for element in root.iter():
        if element.tag.split("}", 1)[-1] != "Project":
            continue
        raw_path = element.attrib.get("Path")
        if not raw_path:
            continue
        # .slnx files authored on Windows may contain backslashes.
        raw_path = raw_path.replace("\\", "/")
        candidate = os.path.realpath(os.path.join(solution_dir, raw_path))
        projects.append(candidate)
    return projects


def read_csharp_project(project_path: str, base_dir: str = ""):
    """Return the metadata dict for one .csproj, or None when invalid.

    base_dir is used when reading a baseline checkout outside the workspace.
    """
    if not project_path.endswith(".csproj") or not os.path.isfile(project_path):
        return None
    xml_root = read_csproj_xml(project_path)
    if xml_root is None:
        return None
    try:
        props = msbuild_properties(project_path)
    except RuntimeError as exc:
        warn(f"无法读取 C# 项目元数据，忽略: {project_path} ({exc})")
        return None
    is_test = props.get("IsTestProject", "").strip().lower() == "true"
    if not is_test:
        explicit_values = [
            (element.text or "").strip().lower()
            for element in xml_root.iter()
            if element.tag.split("}", 1)[-1] == "IsTestProject"
        ]
        if "true" in explicit_values:
            is_test = True
        elif not explicit_values:
            # Microsoft.NET.Test.Sdk sets IsTestProject through imported
            # package props.  Those imports are unavailable before restore,
            # so recognise the package reference as the same metadata without
            # an extra restore pass.
            for element in xml_root.iter():
                if element.tag.split("}", 1)[-1] != "PackageReference":
                    continue
                include = (element.attrib.get("Include") or "").strip().lower()
                if include == "microsoft.net.test.sdk":
                    is_test = True
                    break
    output_type = props.get("OutputType", "").strip().lower()
    kind = "program" if output_type in ("exe", "winexe") else "library"
    tfms = []
    raw_tfms = props.get("TargetFrameworks", "") or ""
    if raw_tfms.strip():
        tfms = [item.strip() for item in raw_tfms.split(";") if item.strip()]
    else:
        tfm = props.get("TargetFramework", "").strip()
        if tfm:
            tfms = [tfm]
    version = props.get("Version", "").strip()
    package_version = props.get("PackageVersion", "").strip()
    if kind == "library" and package_version:
        version = package_version
    name = (props.get("PackageId", "") or props.get("AssemblyName", "") or "").strip()
    if not name:
        name = os.path.splitext(os.path.basename(project_path))[0]
    runtime_ids = []
    if props.get("RuntimeIdentifiers", "").strip():
        runtime_ids = [item.strip() for item in props["RuntimeIdentifiers"].split(";") if item.strip()]
    elif props.get("RuntimeIdentifier", "").strip():
        runtime_ids = [props["RuntimeIdentifier"].strip()]
    return {
        "language": "csharp",
        "name": name,
        "projectPath": rel_posix(project_path, base_dir),
        "directory": rel_posix(os.path.dirname(project_path), base_dir) or ".",
        "kind": kind,
        "version": version,
        "targetFrameworks": tfms,
        "isTest": is_test,
        "useWpf": props.get("UseWPF", "").strip().lower() == "true",
        "useWindowsForms": props.get("UseWindowsForms", "").strip().lower() == "true",
        "runtimeIdentifiers": runtime_ids,
        "assemblyName": (props.get("AssemblyName", "") or "").strip(),
        "packageId": (props.get("PackageId", "") or "").strip(),
    }


def latest_target_framework(tfms):
    def key(tfm: str):
        match = re.match(r"^net(\d+)(?:\.(\d+))?", tfm)
        if not match:
            return (-1, -1, 0, tfm)
        # For equal .NET versions prefer the generic target framework over an
        # OS-specific one, so self-contained publishing is not unnecessarily
        # restricted to one operating system.
        generic = 0 if "-" not in tfm else -1
        return (int(match.group(1)), int(match.group(2) or 0), generic, tfm)
    if not tfms:
        return ""
    return max(tfms, key=key)


def target_framework_os(tfm: str) -> str:
    base = tfm.split("-", 1)[1] if "-" in tfm else ""
    base = base.lower()
    if not base:
        return ""
    for prefix in ("windows", "linux", "macos", "osx", "ios", "tvos", "android", "maccatalyst", "browser", "tizen", "freebsd"):
        if base.startswith(prefix):
            return "macos" if prefix == "osx" else prefix
    return base


def rid_os(rid: str) -> str:
    rid = rid.lower()
    if rid.startswith("win"):
        return "windows"
    if rid.startswith("linux") or rid.startswith("alpine"):
        return "linux"
    if rid.startswith("osx") or rid.startswith("macos"):
        return "macos"
    if rid.startswith("ios"):
        return "ios"
    if rid.startswith("tvos"):
        return "tvos"
    if rid.startswith("android"):
        return "android"
    if rid.startswith("maccatalyst"):
        return "maccatalyst"
    if rid.startswith("browser") or rid.startswith("wasi"):
        return "browser"
    return rid.split("-", 1)[0]


def self_contained_platform_support(project: dict, tfm: str, rid: str):
    required_os = target_framework_os(tfm)
    if project.get("useWpf") or project.get("useWindowsForms"):
        if required_os and required_os != "windows":
            required_os = "windows"
        else:
            required_os = required_os or "windows"
    if required_os and rid_os(rid) != required_os:
        reason = f"目标框架/依赖限定为 {required_os}，不支持 {rid}"
        return False, reason
    allowed = project.get("runtimeIdentifiers") or []
    if allowed and rid not in allowed:
        reason = f"项目元数据 RuntimeIdentifiers 只包含 {', '.join(allowed)}，不支持 {rid}"
        return False, reason
    return True, ""


# ---------------------------------------------------------------------------
# C# / TypeScript API compatibility helpers used by logical releases
# ---------------------------------------------------------------------------

_apicompat_cache = None


def _apicompat_tool():
    global _apicompat_cache
    if _apicompat_cache and os.path.isfile(_apicompat_cache):
        return _apicompat_cache
    tool_dir = os.path.join(make_temp_dir("org-dotgithub-apicompat-"), "tool")
    os.makedirs(tool_dir, exist_ok=True)
    log("安装 Microsoft.DotNet.ApiCompat.Tool")
    proc = run(
        ["dotnet", "tool", "install", "Microsoft.DotNet.ApiCompat.Tool", "--tool-path", tool_dir, "--allow-roll-forward"],
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            "安装 Microsoft.DotNet.ApiCompat.Tool 失败\n" + tail(proc.stdout + proc.stderr)
        )
    executable = os.path.join(tool_dir, "apicompat")
    if not os.path.isfile(executable):
        candidate = swift_which_apicompat(tool_dir)
        if candidate:
            executable = candidate
    if not os.path.isfile(executable):
        raise RuntimeError(f"找不到 apicompat 可执行文件: {tool_dir}")
    _apicompat_cache = executable
    return executable


def swift_which_apicompat(tool_dir: str) -> str:
    for name in ("apicompat", "apicompat.exe"):
        candidate = os.path.join(tool_dir, name)
        if os.path.isfile(candidate):
            return candidate
    return ""


def dotnet_build(project_path: str, cwd: str) -> None:
    log(f"构建 C# 项目: {project_path}")
    proc = run(
        [
            "dotnet", "build", project_path,
            "-c", "Release",
            "--nologo",
            "-v:minimal",
            "-p:EnableWindowsTargeting=true",
        ],
        cwd=cwd,
        env={
            "DOTNET_NOLOGO": "1",
            "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
            "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
        },
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"构建失败: {project_path}\n{tail((proc.stdout or '') + (proc.stderr or ''))}"
        )


def _apicompat_result(left: str, right: str):
    """Return (has_compat_issues, output). Raises on tool crashes.

    ApiCompat returns 0 when the right side is compatible with the left side
    and 1 when compatibility issues are found.  Its human-readable messages
    are localized, so do not key behavior off message text.
    """
    tool = _apicompat_tool()
    proc = run(
        [tool, "-l", left, "-r", right],
        env={"DOTNET_CLI_UI_LANGUAGE": "en", "DOTNET_NOLOGO": "1"},
        check=False,
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode == 0:
        return False, output
    if proc.returncode == 1:
        return True, output
    raise RuntimeError(
        f"ApiCompat 运行失败（退出码 {proc.returncode}）: {left} vs {right}\n{tail(output)}"
    )


def _find_baseline_csharp_project(baseline_root: str, project: dict) -> str:
    direct = os.path.join(baseline_root, project["projectPath"].replace("/", os.sep))
    if os.path.isfile(direct):
        return direct
    target_basename = os.path.basename(project["projectPath"])
    candidates = []
    for current, dirs, names in os.walk(baseline_root):
        dirs[:] = [d for d in dirs if d not in CSHARP_SKIP_DIRS]
        for name in names:
            if name.endswith(".csproj"):
                candidates.append(os.path.join(current, name))
    for candidate in sorted(candidates):
        if os.path.basename(candidate) == target_basename:
            return candidate
    for candidate in sorted(candidates):
        meta = read_csharp_project(candidate, baseline_root)
        if meta and meta.get("name") == project.get("name"):
            return candidate
    return ""


def _find_baseline_js_dir(baseline_root: str, project: dict) -> str:
    direct = os.path.join(baseline_root, project["directory"].replace("/", os.sep))
    if os.path.isdir(direct):
        data = read_json_file(os.path.join(direct, "package.json"))
        if isinstance(data, dict) and data.get("name") == project.get("name"):
            return direct
    target_name = project.get("name")
    for current, dirs, names in os.walk(baseline_root):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules")]
        if "package.json" not in names:
            continue
        data = read_json_file(os.path.join(current, "package.json"))
        if isinstance(data, dict) and data.get("name") == target_name:
            return current
    return ""


def csharp_api_change(project: dict, baseline_tag: str) -> str:
    """Compare the current and baseline C# library API.

    Returns one of breaking / feature / none.
    """
    current_project = to_abs(project["projectPath"])
    baseline_root = baseline_checkout(baseline_tag)
    baseline_project = _find_baseline_csharp_project(baseline_root, project)
    if not baseline_project:
        die(f"基线 tag {baseline_tag} 中找不到同名 C# 项目: {project.get('name')}")
    tfms = project.get("targetFrameworks") or []
    if not tfms:
        die(f"C# 项目缺少 TargetFramework: {project['projectPath']}")
    baseline_meta = read_csharp_project(baseline_project, baseline_root)
    if baseline_meta is None:
        die(f"无法读取基线项目元数据: {baseline_tag}:{project['projectPath']}")
    baseline_tfms = baseline_meta.get("targetFrameworks") or []
    common_tfms = [tfm for tfm in tfms if tfm in baseline_tfms]
    if not common_tfms:
        log(f"基线与当前没有共同目标框架，按破坏 API 处理: {project['projectPath']}")
        return "breaking"

    dotnet_build(current_project, repo_root())
    dotnet_build(baseline_project, baseline_root)

    breaking = False
    additions = False
    for tfm in common_tfms:
        try:
            current_props = msbuild_properties(current_project, tfm=tfm)
            baseline_props = msbuild_properties(baseline_project, tfm=tfm)
        except RuntimeError as exc:
            die(f"无法确定 {project['projectPath']} 的构建产物路径: {exc}")
        current_dll = current_props.get("TargetPath", "").strip()
        baseline_dll = baseline_props.get("TargetPath", "").strip()
        if not current_dll or not baseline_dll or not os.path.isfile(current_dll) or not os.path.isfile(baseline_dll):
            die(f"找不到 API 比较用的程序集: {project['projectPath']} ({tfm})")
        has_breaking, output = _apicompat_result(baseline_dll, current_dll)
        if has_breaking:
            log(f"ApiCompat 检测到破坏性 API 变化 ({tfm}):\n{tail(output, 20)}")
            breaking = True
            break
        has_additions, output_reverse = _apicompat_result(current_dll, baseline_dll)
        if has_additions:
            log(f"ApiCompat 反向比较检测到新增 API ({tfm})")
            additions = True
    if breaking:
        return "breaking"
    if additions:
        return "feature"
    return "none"


def _ensure_tsconfig(project_dir: str):
    """Create a temporary tsconfig.json if the project has none.

    Returns the path when a file was created, otherwise an empty string.
    """
    path = os.path.join(project_dir, "tsconfig.json")
    if os.path.isfile(path):
        return ""
    tsconfig = {
        "compilerOptions": {
            "target": "ES2022",
            "module": "NodeNext",
            "moduleResolution": "NodeNext",
            "strict": False,
            "skipLibCheck": True,
            "allowJs": True,
            "checkJs": False,
            "declaration": True,
            "noEmit": True,
        },
        "include": ["**/*.ts", "**/*.tsx", "**/*.d.ts", "**/*.js", "**/*.mjs", "**/*.cjs"],
        "exclude": ["node_modules", "dist", "lib", "build", "coverage", "out"],
    }
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(tsconfig, handle, indent=2)
    return path


def _build_js_api_dir(project_dir: str, workspace_root: str) -> None:
    data = read_json_file(os.path.join(project_dir, "package.json"))
    scripts = data.get("scripts") if isinstance(data, dict) else None
    if not isinstance(scripts, dict):
        return
    build = scripts.get("build")
    if isinstance(build, str) and build.strip():
        log(f"构建 API 比较项目: {project_dir}")
        run_package_script(project_dir, workspace_root, "build")


def _js_type_paths(project_dir: str):
    data = read_json_file(os.path.join(project_dir, "package.json"))
    if not isinstance(data, dict):
        return []
    found = []

    def add(value):
        if isinstance(value, str):
            if value.endswith((".d.ts", ".d.mts", ".d.cts")):
                found.append(value)
        elif isinstance(value, list):
            for item in value:
                add(item)
        elif isinstance(value, dict):
            for item in value.values():
                add(item)

    for field in ("types", "typings"):
        value = data.get(field)
        if isinstance(value, str):
            add(value)
    exports = data.get("exports")
    if isinstance(exports, dict) and "." in exports:
        add(exports["."])
    elif exports is not None:
        add(exports)
    return found


def _js_api_entry(current_dir: str, baseline_dir: str) -> str:
    candidates = []

    def to_source(path: str) -> str:
        return re.sub(r"\.d\.(ts|mts|cts)$", lambda match: "." + match.group(1), path)

    for base in (current_dir, baseline_dir):
        for raw in _js_type_paths(base):
            path = raw.replace("\\", "/")
            while path.startswith("./"):
                path = path[2:]
            candidates.append(to_source(path))
            for prefix in ("lib/", "dist/", "build/", "out/"):
                if path.startswith(prefix):
                    candidates.append(to_source("src/" + path[len(prefix):]))
            candidates.append(to_source("src/" + os.path.basename(path)))
    candidates.extend(["src/index.ts", "src/index.tsx", "index.ts", "index.tsx"])
    seen = set()
    for relative in candidates:
        while relative.startswith("./"):
            relative = relative[2:]
        if not relative or relative in seen:
            continue
        seen.add(relative)
        if all(os.path.isfile(os.path.join(base, relative)) for base in (current_dir, baseline_dir)):
            return relative
    return ""


def js_api_change(project: dict, language: str, baseline_tag: str, releases, tags) -> str:
    """Compare the current and baseline TypeScript/JavaScript type API."""
    if language == "js" and not project.get("hasTypes"):
        die(f"JavaScript 项目没有类型声明，无法进行类型 API 比较: {project['projectPath']}")
    current_dir = os.path.join(repo_root(), project["directory"])
    baseline_root = baseline_checkout(baseline_tag)
    baseline_dir = _find_baseline_js_dir(baseline_root, project)
    if not baseline_dir:
        die(f"基线 tag {baseline_tag} 中找不到同名 JS/TS 项目: {project.get('name')}")

    current_workspace = find_workspace_root(current_dir, repo_root())
    baseline_workspace = find_workspace_root(baseline_dir, baseline_root)
    install_node_dependencies(current_workspace)
    install_node_dependencies(baseline_workspace)
    _build_js_api_dir(current_dir, current_workspace)
    _build_js_api_dir(baseline_dir, baseline_workspace)

    created_current = _ensure_tsconfig(current_dir)
    _ensure_tsconfig(baseline_dir)
    try:
        log(f"运行 semver-checks: {baseline_tag}:{project['directory']} -> 当前工作区")
        args = [
            "npx", "--yes", "semver-checks@0.17.0",
            "compare", baseline_dir, current_dir,
            "--format", "json",
        ]
        proc = run(
            args,
            cwd=current_dir,
            env={"CI": "1", "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0"},
            check=False,
        )
        output = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode != 0 and (
            "Could not find an entry file" in output or "Entry file not found" in output
        ):
            entry = _js_api_entry(current_dir, baseline_dir)
            if entry:
                log(f"semver-checks 自动推断入口失败，改用 --entry {entry}")
                proc = run(
                    args + ["--entry", entry],
                    cwd=current_dir,
                    env={"CI": "1", "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0"},
                    check=False,
                )
                output = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode != 0:
            raise RuntimeError(f"semver-checks 失败:\n{tail(output)}")
        report = parse_json_from_output(proc.stdout or "")
        recommended = str(report.get("recommended", "")).lower()
        log(f"semver-checks recommended={recommended} summary={report.get('summary')}")
        if recommended == "major":
            return "breaking"
        if recommended == "minor":
            return "feature"
        if recommended in ("patch", "none", ""):
            return "none"
        die(f"semver-checks 返回了无法识别的 recommended: {recommended}")
    finally:
        if created_current:
            try:
                os.remove(created_current)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Misc parsing helpers
# ---------------------------------------------------------------------------

def parse_tfm_list(raw: str):
    return [item.strip() for item in (raw or "").split(";") if item.strip()]


def dotnet_env():
    return {
        "DOTNET_NOLOGO": "1",
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
        "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
    }


def now_date() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def url_quote(value: str) -> str:
    return urllib.parse.quote(value, safe="")
