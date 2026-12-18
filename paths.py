# -*- coding: utf-8 -*-
"""
Единое место для путей проекта zavuch 2.

Все сессии и настройки хранятся в <папка проекта>/sessions/.
"""
from pathlib import Path

import os
import sys


def _data_root() -> Path:
    """
    Где лежат sessions/. Из исходников — папка проекта. В собранном exe
    (PyInstaller) __file__ указывает во временную папку, поэтому берём папку
    с exe: так сессии и настройки переживают обновление программы. Если туда
    нельзя писать (Program Files), используем %APPDATA%\\zavuch2.
    """
    if not getattr(sys, "frozen", False):
        return Path(__file__).resolve().parent
    base = Path(sys.executable).resolve().parent
    try:
        probe = base / ".write_test"
        probe.write_text("1", encoding="utf-8")
        probe.unlink()
        return base
    except OSError:
        return Path(os.environ.get("APPDATA", str(Path.home()))) / "zavuch2"


PROJECT_ROOT = _data_root()
SESSIONS_DIR = PROJECT_ROOT / "sessions"
SESSIONS_DIR.mkdir(parents=True, exist_ok=True)

# ==== ЭЖД ====
SESSION_FILE      = SESSIONS_DIR / "session.pkl"
AUTH_DATA_FILE    = SESSIONS_DIR / "auth_data.json"
CREDENTIALS_FILE  = SESSIONS_DIR / "credentials.json"

# ==== ПДОУ ====
PDOU_TOKEN_FILE   = SESSIONS_DIR / "pdou_token.json"
PDOU_COOKIES_FILE = SESSIONS_DIR / "pdou_cookies.json"

# ==== Общее ====
SETTINGS_FILE     = SESSIONS_DIR / "settings.json"
# бланк школы, подписывающие и тексты справок и приказов
DOCUMENTS_FILE    = SESSIONS_DIR / "documents.json"

# ==== Списки файлов для экспорта / импорта ====
EJD_FILES  = ["session.pkl", "auth_data.json", "credentials.json"]
PDOU_FILES = ["pdou_token.json", "pdou_cookies.json"]


# ============================================================
# Утилита: безопасное имя листа Excel
# ============================================================
def safe_sheet_name(name: str, max_len: int = 31) -> str:
    """
    Обрезает имя листа Excel до допустимого (31 символ)
    и убирает запрещённые символы: : \\ / ? * [ ]
    """
    if not name:
        return "Лист"
    for ch in (':', '\\', '/', '?', '*', '[', ']'):
        name = name.replace(ch, '_')
    name = name.strip()
    if not name:
        return "Лист"
    return name[:max_len]