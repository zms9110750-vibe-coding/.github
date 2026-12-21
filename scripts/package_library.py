#!/usr/bin/env python3
"""Package a C# library as .nupkg."""

from __future__ import annotations

import sys

from package_common import package_library, run_main


if __name__ == "__main__":
    sys.exit(run_main(package_library))
