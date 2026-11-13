# -*- coding: utf-8 -*-
"""
Единое место для путей проекта zavuch 2.

Все сессии и настройки хранятся в <папка проекта>/sessions/.
"""
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
SESSIONS_DIR = PROJECT_ROOT / "sessions"
SESSIONS_DIR.mkdir(exist_ok=True)

# ==== ЭЖД ====
SESSION_FILE      = SESSIONS_DIR / "session.pkl"
AUTH_DATA_FILE    = SESSIONS_DIR / "auth_data.json"
CREDENTIALS_FILE  = SESSIONS_DIR / "credentials.json"

# ==== ПДОУ ====
PDOU_TOKEN_FILE   = SESSIONS_DIR / "pdou_token.json"
PDOU_COOKIES_FILE = SESSIONS_DIR / "pdou_cookies.json"

# ==== Общее ====
SETTINGS_FILE     = SESSIONS_DIR / "settings.json"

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