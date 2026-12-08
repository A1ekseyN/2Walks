"""Настройки проекта 2Walks. Общие пути и идентификаторы.

Здесь нет секретов — сервисный аккаунт хранится отдельно в credentials/
(gitignored), а ID Google-таблицы по сути публичен (виден в URL документа).
"""

import os


# Google Sheets
SPREADSHEET_ID = "1l1SfzodtHAAIVsmsQjZPK2YEltilVzu5psv0_2p4MLM"
GAME_STATE_SHEET_NAME = "game_state"          # переименован из Sheet1 в задаче 4.14
STEPS_LOG_SHEET_NAME = "steps_log"             # новый лист, заголовки: ts | user_id | steps | source
HISTORY_SHEET_NAME = "history"                 # 4.6 — лог значимых игровых событий: ts | datetime | user_id | game_version | event_type | payload_json
HISTORY_FILE = "history.jsonl"                 # 4.6 — локальный append-only JSONL лог (рядом с characteristic.csv)
CREDENTIALS_PATH = "credentials/2walks_service_account.json"

# Владелец — первый игрок. Остальные игроки — задача 4.53 (см. docs/players.md).
DEFAULT_USER_ID = "alex"
# Имя владельца для входа и показа (4.53.5). Внутреннее обозначение выше не
# меняется: на нём держатся журнал шагов, история и имена листов. Войти под
# внутренним обозначением нельзя — только под этим именем.
OWNER_LOGIN_NAME = "Allehandro"
# Второй сейв владельца — «игра с нуля» (4.53.4). Между ним и основным сейвом
# переключает кнопка в шапке главного экрана. Это не отдельный вход: кода у
# него нет, им играет только вошедший владелец.
OWNER_SECOND_SAVE_ID = "alex2"
PLAYERS_SHEET_NAME = "players"                 # 4.53.4 — список игроков: id | created_ts | created | pin_hash
INVITES_SHEET_NAME = "invites"                 # 4.53.5 — приглашения и ссылки для нового кода
# Адрес сервера, который подставляется в ссылку-приглашение (scripts/invite.py).
# До открытого адреса (4.53.7) — адрес в Tailscale.
PUBLIC_BASE_URL = os.getenv("TWOWALKS_BASE_URL", "http://aleksey-h61m-ds2h:8008")

# Web interface (FastAPI, задача 4.48). Локально — 127.0.0.1, на VPS будет 0.0.0.0
# через переменную окружения WEB_HOST.
WEB_HOST = os.getenv("WEB_HOST", "127.0.0.1")
WEB_PORT = int(os.getenv("WEB_PORT", "8008"))
