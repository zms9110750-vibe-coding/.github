#!/usr/bin/env python3
"""Package a JS/TS project as .tgz."""

from __future__ import annotations

import sys

from package_common import package_js, run_main


if __name__ == "__main__":
    sys.exit(run_main(package_js))
