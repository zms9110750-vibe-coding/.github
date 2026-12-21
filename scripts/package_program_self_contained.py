#!/usr/bin/env python3
"""Package a self-contained C# program as .zip."""

from __future__ import annotations

import sys

from package_common import package_program_self_contained, run_main


if __name__ == "__main__":
    sys.exit(run_main(package_program_self_contained))
