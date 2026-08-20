# Для запуска скрипта на Windows
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent


def project_python() -> Path:
    for candidate in (
        ROOT / ".venv" / "Scripts" / "python.exe",
        ROOT / ".venv" / "bin" / "python",
    ):
        if candidate.exists():
            return candidate
    return Path(sys.executable)
