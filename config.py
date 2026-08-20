import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _resolve_path(value: str | None, default: Path) -> Path:
    if not value:
        return default
    path = Path(os.path.expandvars(value)).expanduser()
    if not path.is_absolute():
        path = (BASE_DIR / path).resolve()
    return path


def _find_chrome() -> str:
    configured = os.getenv("CHROME_PATH", "").strip()
    if configured:
        path = _resolve_path(configured, Path(configured))
        if path.exists():
            return str(path)
    home = Path.home()
    candidates = [
        home / r"AppData\Local\Chromium\Application\chrome.exe",
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        home / r"AppData\Local\Google\Chrome\Application\chrome.exe",
        Path("/usr/bin/google-chrome"),
        Path("/usr/bin/google-chrome-stable"),
        Path("/usr/bin/chromium"),
        Path("/usr/bin/chromium-browser"),
        Path("/snap/bin/chromium"),
        Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
    ]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    raise FileNotFoundError(
        "Не найден Chrome/Chromium. Укажите CHROME_PATH в .env относительно папки проекта или абсолютным путём."
    )


def _usable_driver(path: Path) -> bool:
    if not path.exists():
        return False
    if os.name != "nt" and path.suffix.lower() == ".exe":
        return False
    return True


def _find_driver() -> str:
    configured = os.getenv("DRIVER_PATH", "").strip()
    if configured:
        path = _resolve_path(configured, Path(configured))
        if _usable_driver(path):
            return str(path)
    names = [
        BASE_DIR / "chromedriver-win64" / "chromedriver.exe",
        BASE_DIR / "chromedriver.exe",
        BASE_DIR / "chromedriver-linux64" / "chromedriver",
        BASE_DIR / "chromedriver-mac64" / "chromedriver",
        BASE_DIR / "chromedriver",
    ]
    for candidate in names:
        if _usable_driver(candidate):
            return str(candidate)
    raise FileNotFoundError(
        "Не найден chromedriver. Положите его в папку проекта (chromedriver-win64/chromedriver.exe "
        "или chromedriver) либо укажите DRIVER_PATH в .env."
    )


DRIVER_PATH = _find_driver()
CHROME_PATH = _find_chrome()
DRIVER_LOG_PATH = "NUL" if os.name == "nt" else "/dev/null"
EMAIL = os.getenv("EMAIL", "")
PASSWORD = os.getenv("PASSWORD", "")
REPORT_EMAIL = os.getenv("REPORT_EMAIL", EMAIL)
DOWNLOAD_DIR = _resolve_path(os.getenv("DOWNLOAD_DIR"), BASE_DIR / "downloads")
LOG_DIR = _resolve_path(os.getenv("LOG_DIR"), BASE_DIR / "logs")
RECEIVED_LOG = _resolve_path(os.getenv("RECEIVED_LOG"), BASE_DIR / "received_reports.json")
REPORT_MONTHS = int(os.getenv("REPORT_MONTHS", "6"))
MONTHS_PER_REPORT = int(os.getenv("MONTHS_PER_REPORT", "2"))
PROGRESS_TIMEOUT = int(os.getenv("PROGRESS_TIMEOUT", "180"))
PROGRESS_STUCK_SECONDS = int(os.getenv("PROGRESS_STUCK_SECONDS", "60"))
MAX_PERIOD_ATTEMPTS = int(os.getenv("MAX_PERIOD_ATTEMPTS", "20"))
