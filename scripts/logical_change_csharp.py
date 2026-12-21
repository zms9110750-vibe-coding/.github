#!/usr/bin/env python3
"""Logical-release comparison for C# libraries."""

from __future__ import annotations

import sys

from common import csharp_api_change, die, error
from logical_change_core import execute, load_projects


def _compare(project, tag, _releases, _tags):
    if project.get("kind") != "library":
        die(f"可执行程序不是标准库，不能使用 SemVer 逻辑发版: {project['projectPath']}")
    return csharp_api_change(project, tag)


def main() -> int:
    return execute(load_projects(), "csharp", _compare)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        error(str(exc))
        sys.exit(1)
