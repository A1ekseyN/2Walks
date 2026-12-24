"""Хранилище игрока — единая точка «где лежат данные игрока» (4.53.2, 0.2.9m).

Остальной код не выбирает лист таблицы или файл сам: он просит хранилище
текущего игрока (`players.current_player_id()`). Сейчас за этими функциями
Google Sheets и локальные файлы; при переходе на базу данных меняется только
этот модуль и `google_sheets_db`.

Раскладка:
- сейв — лист на игрока (решение владельца 08.12.2026): у владельца прежний
  `game_state`, у остальных `game_state_<игрок>`;
- журнал шагов и история — общие листы `steps_log` и `history` с колонкой
  «кто игрок» (она там с самого начала): записи пишутся и читаются за
  текущего игрока. Это вариант «ничего не переносить»; владелец его отдельно
  не подтверждал. Цена: каждое чтение скачивает лист целиком, со всеми
  игроками, — при переходе на базу данных исчезнет;
- локальные файлы — у владельца на прежних местах (`state.json`,
  `history.jsonl`), у остальных в папке `players/<игрок>/`.
"""

import os
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from google_sheets_db import GameStateRepo

from config import GAME_STATE_SHEET_NAME
from players import OWNER_ID, current_player_id, normalize_player_id

# Папка локальных файлов игроков, кроме владельца.
PLAYERS_DIR = "players"


def state_sheet_name(player_id: Optional[str] = None) -> str:
    """Имя листа с сейвом игрока (по умолчанию — текущего)."""
    pid = normalize_player_id(player_id) if player_id is not None else current_player_id()
    return GAME_STATE_SHEET_NAME if pid == OWNER_ID else f"{GAME_STATE_SHEET_NAME}_{pid}"


def state_repo() -> "GameStateRepo":
    """Репозиторий сейва текущего игрока."""
    from google_sheets_db import GameStateRepo  # lazy: импорт не трогает сеть, но тянет gspread
    # Лист нового игрока может ещё не существовать; лист владельца — обязан быть.
    return GameStateRepo(sheet_name=state_sheet_name(),
                         may_be_missing=current_player_id() != OWNER_ID)


def append_steps(ts: float, steps: int, source: str) -> None:
    """Записать замер шагов текущего игрока в журнал."""
    from google_sheets_db import StepsLogRepo
    pid = current_player_id()
    if pid == OWNER_ID:
        StepsLogRepo().append(ts=ts, steps=steps, source=source)
    else:
        StepsLogRepo().append(ts=ts, steps=steps, source=source, user_id=pid)


def steps_for_day(date_str: str) -> list:
    """Замеры шагов текущего игрока за день."""
    from google_sheets_db import StepsLogRepo
    pid = current_player_id()
    if pid == OWNER_ID:
        return StepsLogRepo().for_day(date_str)
    return StepsLogRepo().for_day(date_str, user_id=pid)


def steps_max_by_day(dates: list) -> dict:
    """Наибольший замер шагов текущего игрока за каждый из дней — одно чтение."""
    from google_sheets_db import StepsLogRepo
    pid = current_player_id()
    if pid == OWNER_ID:
        return StepsLogRepo().max_by_day(dates)
    return StepsLogRepo().max_by_day(dates, user_id=pid)


def _is_mine(event: dict, pid: str) -> bool:
    """Событие принадлежит игроку. Событие без пометки игрока — только
    владельцу: до 0.2.9m игрок был один, чужим оно быть не может."""
    owner = event.get('user_id')
    return owner == pid or (owner in (None, '') and pid == OWNER_ID)


def history_since(since_ts: float) -> list[dict]:
    """События истории текущего игрока, начиная с `since_ts`.

    Лист истории общий; чужие события отбрасываются.
    """
    return history_since_with_total(since_ts)[0]


def history_since_with_total(since_ts: float) -> tuple[list[dict], int]:
    """То же и число прочитанных событий ВСЕХ игроков.

    По нему отличают «у игрока событий нет» (общее число больше нуля) от
    «историю прочитать не удалось» (ноль: чтение при сбое сети тихо отдаёт
    пустой список).
    """
    from google_sheets_db import HistoryLogRepo
    pid = current_player_id()
    events = HistoryLogRepo().since(since_ts)
    return [e for e in events if _is_mine(e, pid)], len(events)


def append_history(event: dict) -> None:
    """Записать событие в общий лист истории (игрок — в самом событии)."""
    from google_sheets_db import HistoryLogRepo
    HistoryLogRepo().append(event)


def known_players() -> list[dict]:
    """Записи списка игроков (без владельца — он существует всегда).

    Сбой сети — исключение: «список пуст» и «список не прочитан» — разное.
    """
    from google_sheets_db import PlayersRepo
    return PlayersRepo().all()


def register_current_player() -> bool:
    """Внести текущего игрока в список игроков, если его там ещё нет (4.53.4).

    Возвращает True, если запись добавлена. Владельца не вносит.
    """
    import time

    from google_sheets_db import PlayersRepo
    pid = current_player_id()
    if pid == OWNER_ID:
        return False
    repo = PlayersRepo()
    if any(p['id'] == pid for p in repo.all()):
        return False
    repo.add(pid, time.time())
    return True


def local_path(default_path: str, create_dir: bool = False) -> str:
    """Путь локального файла текущего игрока.

    У владельца — `default_path` как есть (прежние места, тесты подменяют их
    в своих модулях). У остальных — `players/<игрок>/<имя файла>`; с
    `create_dir=True` папка создаётся (перед записью).
    """
    pid = current_player_id()
    if pid == OWNER_ID:
        return default_path
    folder = os.path.join(PLAYERS_DIR, pid)
    if create_dir:
        os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, os.path.basename(default_path))
