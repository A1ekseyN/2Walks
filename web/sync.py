"""Минимальная синхронизация web ↔ Sheets (задача 4.54.0).

Задача: web-dashboard держит `game.state` в памяти uvicorn, и без явного
действия не подтягивает свежие данные из Sheets. Если параллельно играешь в
CLI и сохраняешься, web не видит изменений до рестарта.

Решение (variant D):
- `GET /` (заход на главную / F5 / pull-to-refresh) — `try_reload_state()`
  обновляет `game.state` через `GameStateRepo().load()`. Свежие данные на
  каждом заходе.
- `GET /status` (HTMX-полинг каждые 60 сек) — НЕ зовёт reload, рендерит из
  памяти. Не нагружает Sheets API.
- При ошибке Sheets во время reload: оставляем кэшированный state + сохраняем
  `ReloadStatus(ok=False, ...)`, чтобы UI мог показать badge "Cloud sync failed".

Полноценная двусторонняя sync с conflict detection — задача 4.54.
"""

import time
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Optional

from characteristics import apply_steps_log_max_merge, game
from persistence import save_characteristic
from functions import save_game_date_last_enter
import storage


@dataclass
class ReloadStatus:
    """Результат последнего вызова `try_reload_state()`. Используется UI для
    показа badge при сбое."""
    ok: bool
    at: datetime
    error: Optional[str] = None


# Кэш последнего попытки reload — UI читает через get_last_reload().
_last_reload: Optional[ReloadStatus] = None


def get_last_reload() -> Optional[ReloadStatus]:
    """Последний `ReloadStatus` или None, если reload ещё не вызывался."""
    return _last_reload


# Пауза перед повторным чтением пустого ответа (тесты ставят 0).
_EMPTY_LOAD_RETRY_SEC = 0.4


def _load_non_empty() -> dict:
    """6.3 — загрузка из Sheets с защитой от пустого чтения.

    До 0.2.9m сохранение шло в два запроса (`clear()` + `update()`), и чтение
    между ними получало `{}` БЕЗ исключения. Запись теперь одним запросом, но
    пустой ответ остаётся возможным (сбой чтения), и применять его нельзя. Применять
    такой результат нельзя — `update_from_dict({})` сбросил бы state в памяти
    до дефолтов («пустой персонаж», фантомная смена дня). Поднимаем ошибку:
    `try_reload_state` оставит текущий state и вернёт ok=False, следующий
    запрос загрузит заново. Зеркало guard'а `if loaded:` в
    `persistence.load_data_from_google_sheet_or_csv`.
    """
    loaded = storage.state_repo().load()
    if not loaded:
        # Окно длится доли секунды — одна повторная попытка делает гонку
        # незаметной для игрока (иначе — плашка «Cloud sync failed»).
        time.sleep(_EMPTY_LOAD_RETRY_SEC)
        loaded = storage.state_repo().load()
    if not loaded:
        raise RuntimeError("таблица вернула пустое состояние — показано прежнее")
    return loaded


def try_reload_state() -> ReloadStatus:
    """Обновляет `game.state` из Google Sheets in-place (через
    `state.update_from_dict`). Не падает при сетевой ошибке — сохраняет
    ReloadStatus с ok=False и оставляет кэшированный state без изменений.

    Возвращает ReloadStatus и сохраняет его как последний результат
    (доступен через get_last_reload()).

    Day rollover (4.54.0.2): после успешного reload вызываем
    `save_game_date_last_enter` — он сравнит `state.date_last_enter` с
    сегодняшней датой и при необходимости перенесёт `today → yesterday`,
    обнулит `today/used`, начислит daily_bonus за вчерашние 10k+. Если
    rollover фактически произошёл (`state.date_last_enter` изменился),
    persist'им свежий state в Sheets+CSV+JSON, чтобы CLI и web видели
    одинаковую картину. Активные сессии (work/training/adventure) при
    rollover не трогаем — таймер продолжает идти через midnight как в CLI.
    """
    from players import require_owner_storage
    require_owner_storage("перезагрузка сейва")    # состояние синхронизации пока общее — до 4.53.3

    global _last_reload
    if game.state is None:
        # init_game_state() ещё не отработал — это shouldn't happen в нормальном
        # потоке (lifespan вызывает его до первого запроса), но safety first.
        status = ReloadStatus(ok=False, at=datetime.now(), error="game.state not initialized")
    else:
        try:
            loaded = _load_non_empty()
            game.state.update_from_dict(loaded)
            # Day rollover (4.54.0.2). save_game_date_last_enter idempotent —
            # на тот же день no-op, кроме пересчёта can_use.
            # 6.2 (0.2.8): смена дня — ДО сверки со steps_log (см. ниже).
            old_date = game.state.date_last_enter
            save_game_date_last_enter(game.state)
            if game.state.date_last_enter != old_date:
                # Фактический rollover произошёл — синкаем свежий state.
                if persist_state_to_cloud() == "STALE":
                    # 6.2: другой процесс записал раньше (скорее всего, сам
                    # сменил день). Берём его версию и повторяем — смена дня
                    # тогда no-op. Второй раз не повторяем, чтобы не
                    # зациклиться: при повторном конфликте сообщаем «не
                    # синхронизировано» — следующий запрос загрузит заново.
                    from history import log_event
                    log_event('sync_conflict', source='web', diff='смена дня',
                              endpoint='reload_rollover', choice='reload')
                    try:
                        fresh = _load_non_empty()
                    except Exception:
                        # Повторное чтение не удалось (пусто / сеть), а день в
                        # памяти уже сменён и не сохранён. Возвращаем состояние
                        # первой загрузки — следующий запрос повторит всё заново.
                        game.state.update_from_dict(loaded)
                        raise
                    game.state.update_from_dict(fresh)
                    old_date = game.state.date_last_enter
                    save_game_date_last_enter(game.state)
                    if (game.state.date_last_enter != old_date
                            and persist_state_to_cloud() == "STALE"):
                        raise RuntimeError("конфликт сохранения при смене дня")
            # Max-merge со steps_log (4.15) — применяем свежий ввод из любого
            # канала (CLI / Web / iPhone), даже если game_state лист ещё не
            # обновлён. Silent-fail внутри если steps_log недоступен.
            # 6.2: ПОСЛЕ смены дня — сверка читает СЕГОДНЯШНЮЮ корзину; при
            # застрявшей вчерашней дате сегодняшние шаги ушли бы во «вчера».
            apply_steps_log_max_merge(game.state)
            # 4.54.1 — Snapshot для optimistic concurrency. Берётся ПОСЛЕ
            # update_from_dict + max-merge + rollover detect/persist, чтобы
            # отражать «вот state который мы считаем synced с Sheets». diff
            # на STALE сравнивает fresh Sheets vs этот snapshot.
            game.state.take_snapshot()
            status = ReloadStatus(ok=True, at=datetime.now())
        except Exception as e:
            status = ReloadStatus(ok=False, at=datetime.now(), error=str(e))
    _last_reload = status
    return status


def invalidate_last_reload() -> None:
    """Память сервера заведомо разошлась с Sheets (STALE-конфликт): следующая
    загрузка страницы обязана сделать полный reload, а не довольствоваться
    «синхронизировались недавно». Без этого новый интерфейс (быстрый переход
    через `GET /status`, см. `web.main._v2_shell`) после STALE-тоста и
    перезагрузки страницы показывал бы откатившееся действие как выполненное и
    упирался в тот же конфликт до истечения окна свежести."""
    global _last_reload
    _last_reload = None


def persist_state_to_cloud() -> Literal["OK", "STALE"]:
    """Save state (CSV + Sheets save_safe) с optimistic concurrency.

    4.54.4 — теперь возвращает status. На "STALE" caller (mutation endpoints
    в web/main.py, 4.54.6) показывает flash toast + auto-reload.

    Returns:
    - **"OK"** — save прошёл (или Sheets unavailable — CSV-only fallback).
    - **"STALE"** — Sheets имеет newer state, save aborted. Web endpoint
      возвращает 200 со специальным flash-fragment'ом + auto-reload через 2с.

    Pre-4.54: возвращал None и сейв в Sheets был отдельным `GameStateRepo().save()`
    после `save_characteristic()`. Теперь обе операции консолидированы в
    `save_characteristic()` через `save_safe()` — он сам делает CSV+Sheets.

    Применяется после каждой мутирующей web-операции (start/add_hours смены,
    day rollover, новые шаги). Жил исторически в web/main.py, перенесён сюда
    в 0.2.1b чтобы try_reload_state мог зайти после rollover-а без
    циркулярного импорта (web/sync ↔ web/main).
    """
    return save_characteristic()


def _reset_for_tests() -> None:
    """Сброс кэша last_reload между тестами. Не использовать в production."""
    global _last_reload
    _last_reload = None
