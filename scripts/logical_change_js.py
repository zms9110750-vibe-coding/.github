#!/usr/bin/env python3
"""Logical-release comparison for JS/TS packages."""

from __future__ import annotations

import os
import sys

from common import die, error, js_api_change
from logical_change_core import execute, load_projects


def main() -> int:
    language = os.environ.get("LANGUAGE", "").strip()
    if language not in ("js", "ts"):
        die(f"不支持的 language: {language!r}")

    def compare(project, tag, releases, tags):
        return js_api_change(project, language, tag, releases, tags)

    return execute(load_projects(), language, compare)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        error(str(exc))
        sys.exit(1)
