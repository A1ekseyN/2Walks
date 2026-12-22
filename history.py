"""История значимых игровых событий — append-only лог (4.6).

Архитектура: dual-write (local + Sheets). Local — primary, sync, никогда не
fails (защищено try/except, в worst case warning в stdout). Sheets — best-effort
sync через `HistoryLogRepo`, fail-silent на сетевых / API проблемах. Local
файл всегда содержит полную историю; Sheets копия может временно отставать
при offline / API quota — re-sync механизм планируется в 4.6.3.

Формат события (JSONL line):
    {
      "v": 1,                   # версия схемы (для будущей миграции)
      "ts": 1746124425.5,       # Unix timestamp (float)
      "date": "2026-05-08",     # человеко-читаемое
      "time": "14:30:25",
      "user_id": "alex",        # для multi-user (4.53)
      "game_version": "0.2.4",
      "type": "work_done",      # discrete enum
      "payload": {...}          # type-specific dict
    }

Использование (explicit calls в mutation-сайтах):
    from history import log_event
    log_event('work_done', salary=40, hours=4, vacancy='watchman')

Pruning / rotation — отдельная подзадача 4.6.1.
CLI viewer (`h. История`) — 4.6.2.
Re-sync after Sheets recovery — 4.6.3.
"""

import json
import time
from collections import deque
from datetime import datetime
from typing import Any, Optional

from config import HISTORY_FILE
from players import current_player_id


# Версия схемы события. Если поменяем структуру (e.g. nested payload, разные
# типы для одного event_type) — bump'нуть и реализовать миграцию на чтении.
EVENT_SCHEMA_VERSION = 1


# Из какого интерфейса пишет этот процесс: 'cli' (по умолчанию) или 'web' (ставит
# web/main.py при старте). Попадает в payload события ключом `_client` (0.2.9b):
# отчёт «Пока тебя не было» показывает только то, что произошло в ДРУГОМ
# интерфейсе, — своё игрок видел сам (плашки «Смена завершена» и т.п.). Раньше
# веб после каждого перезапуска заново сообщал о смене, завершённой в вебе же:
# финализатор сначала сохраняет (отметка «последнее сохранение»), потом пишет
# событие — оно всегда оказывалось «после отметки».
CLIENT: str = 'cli'
CLIENT_KEY = '_client'


def _build_event(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Собирает event-dict с метаданными. Pure function (unit-testable)."""
    now = time.time()
    # Копия: исходный payload уходит ещё и в triumphs.register_event — метка
    # интерфейса ему не нужна.
    payload = dict(payload)
    payload.setdefault(CLIENT_KEY, CLIENT)
    dt = datetime.fromtimestamp(now)
    # Lazy import чтобы избежать циклических зависимостей (version.py
    # импортируется отдельно, не тянет state / sheets).
    from version import VERSION
    return {
        'v': EVENT_SCHEMA_VERSION,
        'ts': now,
        'date': dt.strftime('%Y-%m-%d'),
        'time': dt.strftime('%H:%M:%S'),
        'user_id': current_player_id(),       # 4.53.1 — событие принадлежит текущему игроку
        'game_version': VERSION,
        'type': event_type,
        'payload': payload,
    }


# События, записанные ЭТИМ процессом, по игроку (0.3.0o) – только в памяти.
# Экран «Журнал» читает лист истории не чаще раза в минуту; эти записи
# доклеиваются к прочитанному, чтобы только что завершённая смена была в
# журнале сразу, без нового похода в таблицу.
_RECENT_LIMIT = 300
_recent: dict[str, deque] = {}


def _remember(event: dict[str, Any]) -> None:
    _recent.setdefault(str(event.get('user_id') or ''), deque(maxlen=_RECENT_LIMIT)).append(event)


def recent_events(player_id: Optional[str] = None) -> list[dict[str, Any]]:
    """События текущего (или названного) игрока, записанные этим процессом."""
    pid = current_player_id() if player_id is None else player_id
    return list(_recent.get(str(pid), ()))


def _write_local(event: dict[str, Any]) -> None:
    """Append event в локальный JSONL. Sync, защита от падения игры при I/O ошибке."""
    try:
        import storage
        path = storage.local_path(HISTORY_FILE, create_dir=True)    # 4.53.2 — файл текущего игрока
        with open(path, 'a', encoding='utf-8') as f:
            f.write(json.dumps(event, ensure_ascii=False) + '\n')
    except OSError as e:
        # Не валим игру — печатаем warning. Sheets-часть всё ещё может
        # отработать (или нет, но это лучше чем crash).
        print(f'⚠️ history.jsonl write failed: {e}')


def _write_sheets(event: dict[str, Any]) -> None:
    """Append event в Sheets `history` лист. Best-effort, fail-silent.

    Local файл уже содержит событие — Sheets failure не теряет данные.
    Re-sync missed events на восстановление Sheets — 4.6.3.
    """
    try:
        import storage
        storage.append_history(event)
    except Exception:
        # Silent — игра продолжает, лог есть локально.
        pass


def emit_or_defer(deferred_events: Optional[list], event_type: str, **payload: Any) -> None:
    """4.48.5.1.1 — либо логирует событие сразу, либо складывает в буфер для
    отложенного лога ПОСЛЕ save commit (save-first pattern, 4.48.5.1).

    Зачем: финализатор приключения (`Adventure.adventure_check_done`) при STALE
    save-rollback'е НЕ должен оставлять phantom-записи в history (они искажают
    triumph-backfill — задача 4.6.1 / 4.62). При `deferred_events is not None`
    событие копится как `(event_type, payload)`; caller сам зовёт `log_event`
    только после OK commit. `None` (CLI) → лог сразу, поведение не меняется.
    """
    if deferred_events is None:
        log_event(event_type, **payload)
    else:
        deferred_events.append((event_type, payload))


def log_event(event_type: str, **payload: Any) -> None:
    """Единая точка записи события. Local + Sheets dual-write.

    Args:
        event_type: discrete тип события ('work_done', 'skill_upgraded', ...).
        **payload: type-specific поля (kwargs становятся payload dict'ом).

    Example:
        log_event('work_done', salary=40, hours=4, vacancy='watchman')

    4.62.0.2 — после write в local/Sheets вызывает `triumphs.register_event`
    для event-based counter increment + metric recheck. Hook автоматический —
    все ~20 existing log_event call-sites НЕ меняются (event flows через
    log_event как и раньше, triumphs engine получает payload и решает что
    делать). Pytest fixture в conftest.py мокает register_event no-op чтобы
    тесты не загрязняли state.triumphs. Empty catalog (4.62.0.x foundation)
    — register_event no-op в любом случае.
    """
    # 4.54.0.3 — dry-run: smoke-песочница, не пишем ни local jsonl, ни Sheets,
    # ни register_event (RAM-мутация triumphs в throwaway-сессии не нужна).
    import settings
    if settings.dry_run:
        return
    event = _build_event(event_type, payload)
    _remember(event)
    _write_local(event)
    _write_sheets(event)
    # 4.62.0.2 — Triumphs auto-hook. Lazy import чтобы избежать circular
    # (triumphs → triumphs_data → ... → potentially history). game state
    # читается lazy — если init_game_state ещё не отработал, no-op.
    # 4.62.4 — Кроме register_event, добавляем unlocks в `unclaimed_unlocks`
    # для Destiny-2 claim mechanic. Новые tier'ы ждут acknowledge через [c]
    # в Triumphs detail view.
    # 4.62.3 — После tier unlocks recheck'аем seal unlocks (последний capstone
    # в категории мог только что закрыться). Seal entries тоже в claim queue.
    try:
        from triumphs import register_event, append_unclaimed, check_seal_unlocks
        from characteristics import game
        if game.state is not None:
            unlocks = register_event(game.state, event_type, **payload)
            if unlocks:
                append_unclaimed(game.state, unlocks)
            seal_unlocks = check_seal_unlocks(game.state)
            if seal_unlocks:
                append_unclaimed(game.state, seal_unlocks)
    except Exception:  # noqa: BLE001 — triumph hook не должен ломать log_event
        pass
