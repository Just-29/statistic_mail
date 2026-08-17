#!/usr/bin/env python3
"""Единая точка запуска на Windows, Linux и macOS."""

from __future__ import annotations

import os
import runpy
import sys
from pathlib import Path

from bootstrap import ROOT, project_python


def main() -> None:
    os.chdir(ROOT)
    python = project_python()
    script = ROOT / "main.py"
    if Path(sys.executable).resolve() != python.resolve():
        os.execv(str(python), [str(python), str(script), *sys.argv[1:]])
    sys.argv[0] = str(script)
    runpy.run_path(str(script), run_name="__main__")


if __name__ == "__main__":
    main()
