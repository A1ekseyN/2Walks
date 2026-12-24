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
from players import current_player_id


@dataclass
class ReloadStatus:
    """Результат последнего вызова `try_reload_state()`. Используется UI для
    показа badge при сбое."""
    ok: bool
    at: datetime
    error: Optional[str] = None
    # 0.3.0p — сбой из-за лимита запросов Google (429): UI показывает отсчёт
    # (`sheets_quota.usage()`), а не «нет связи».
    quota: bool = False
    # 0.3.0p — синхронизация прошла, но игроку есть что сказать (сделанное за
    # время сбоя таблицы не сохранилось: её изменили с другого устройства).
    notice: Optional[str] = None


# Статус последней синхронизации — у каждого игрока свой (4.53.3, 0.2.9n): по
# нему решается, читать ли таблицу заново, и показывается «Cloud sync failed».
# С общим статусом свежая синхронизация одного игрока выдавалась бы за свежую
# у другого, а сбой у одного показывался бы всем. UI читает через get_last_reload().
# Блокировки нет: запросы обрабатываются по одному (см. `players`, решение
# владельца) — тест `test_all_routes_are_serialized` следит, чтобы так и было.
_last_reload_by_player: dict[str, ReloadStatus] = {}


def _set_last_reload(status: Optional[ReloadStatus]) -> None:
    if status is None:
        _last_reload_by_player.pop(current_player_id(), None)
    else:
        _last_reload_by_player[current_player_id()] = status


def get_last_reload() -> Optional[ReloadStatus]:
    """Последний `ReloadStatus` текущего игрока или None, если он ещё не
    синхронизировался."""
    return _last_reload_by_player.get(current_player_id())


# Пауза перед повторным чтением пустого ответа (тесты ставят 0).
_EMPTY_LOAD_RETRY_SEC = 0.4


def _load_non_empty() -> Optional[dict]:
    """Загрузка сейва текущего игрока из Sheets с защитой от пустого чтения.

    Возвращает сейв или `None` — «сейва ещё нет» (4.53.3). Так бывает только у
    не-владельца, который ещё ни разу не сохранялся и не загружался из таблицы
    (`last_modified` состояния в памяти равен нулю): листа у него нет или лист
    создан, но первая запись не прошла. Это не сбой: вызывающий оставляет
    состояние в памяти как есть и продолжает синхронизацию.

    Во всех остальных случаях пустой ответ применять нельзя (6.3):
    `update_from_dict({})` сбросил бы state в памяти до дефолтов («пустой
    персонаж», фантомная смена дня). Одна повторная попытка, затем ошибка:
    `try_reload_state` оставит текущий state и вернёт ok=False, следующий
    запрос загрузит заново. Сюда же попадает лист, который был и пропал
    (удалён, переименован): у игрока, который уже сохранялся, это сбой, а не
    повод молча завести новый лист. Та же защита при старте —
    `if loaded:` в `persistence.load_data_from_google_sheet_or_csv`.
    """
    repo = storage.state_repo()
    loaded = repo.load()
    if not loaded:
        never_saved = not (game.state is not None and game.state.last_modified)
        if repo.may_be_missing and never_saved:
            return None
        time.sleep(_EMPTY_LOAD_RETRY_SEC)
        loaded = repo.load()
    if not loaded:
        raise RuntimeError("таблица вернула пустое состояние – показано прежнее")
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

    if game.state is None:
        # init_game_state() ещё не отработал — это shouldn't happen в нормальном
        # потоке (lifespan вызывает его до первого запроса), но safety first.
        # У не-владельца состояние загружает `_PlayerMiddleware` до обработчика
        # (4.53.4), так что и для него сюда попадать не должны.
        status = ReloadStatus(ok=False, at=datetime.now(),
                              error=f"game.state not initialized (игрок {current_player_id()!r})")
    else:
        try:
            notice = _push_unsynced_save()
            loaded = _load_non_empty()
            if loaded is not None:           # None — сейва ещё нет (новый игрок)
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
                        if loaded is not None:
                            game.state.update_from_dict(loaded)
                        raise
                    if fresh is None:
                        # Конфликт сохранения, а сейва в таблице «нет» —
                        # противоречие; успехом это считать нельзя.
                        if loaded is not None:
                            game.state.update_from_dict(loaded)
                        raise RuntimeError("конфликт сохранения при смене дня")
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
            status = ReloadStatus(ok=True, at=datetime.now(), notice=notice)
        except Exception as e:
            import sheets_quota
            if sheets_quota.is_quota_error(e):
                status = ReloadStatus(ok=False, at=datetime.now(), quota=True,
                                      error="Google временно ограничил запросы к таблице.")
            else:
                status = ReloadStatus(ok=False, at=datetime.now(), error=str(e))
    _set_last_reload(status)
    return status


def invalidate_last_reload() -> None:
    """Память сервера заведомо разошлась с Sheets (STALE-конфликт): следующая
    загрузка страницы обязана сделать полный reload, а не довольствоваться
    «синхронизировались недавно». Без этого новый интерфейс (быстрый переход
    через `GET /status`, см. `web.main._v2_shell`) после STALE-тоста и
    перезагрузки страницы показывал бы откатившееся действие как выполненное и
    упирался в тот же конфликт до истечения окна свежести. Только для текущего
    игрока: конфликт одного не заставляет остальных читать таблицу заново."""
    _set_last_reload(None)


UNSYNCED_LOST_TEXT = ("Пока таблица была недоступна, игру изменили с другого устройства – "
                      "действия, сделанные здесь за это время, не сохранились.")


def _push_unsynced_save() -> Optional[str]:
    """Перед чтением таблицы дослать сохранение, которое до неё не дошло (0.3.0p).

    Пока таблица недоступна (сеть, лимит Google), сохранение остаётся только в
    памяти и в файле на сервере. Синхронизация без этого шага применила бы
    СТАРОЕ состояние из таблицы и затёрла сделанное за это время. Запись идёт
    обычным `save_safe`. Таблицу успел изменить другой процесс — конфликт, как
    всегда, решается в её пользу, но не молча: событие `sync_conflict` и текст
    для игрока (возвращается, попадает в `ReloadStatus.notice`). Запись всё ещё
    на паузе после 429 или таблица недоступна — исключение: состояние в памяти
    остаётся, синхронизация помечается неудачной; при паузе сохранение даже не
    пробуем (иначе каждый запрос переписывал бы файл и писал событие `save`)."""
    import persistence
    import sheets_quota
    if not persistence.has_unsynced_save():
        return None
    left = sheets_quota.cooldown_left('write')
    if left > 0:
        raise sheets_quota.SheetsQuotaError(left, 'write')
    if save_characteristic() == "STALE":
        persistence.forget_unsynced_save()
        from history import log_event
        log_event('sync_conflict', source='web', diff='сохранение, не дошедшее до таблицы',
                  endpoint='reload_unsynced', choice='reload')
        return UNSYNCED_LOST_TEXT
    if persistence.has_unsynced_save():
        left = sheets_quota.cooldown_left('write')
        if left > 0:
            raise sheets_quota.SheetsQuotaError(left, 'write')
        raise RuntimeError("таблица недоступна – изменения сохранены на сервере, запись повторится")
    return None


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
    """Сброс статусов синхронизации между тестами. Не использовать в production."""
    _last_reload_by_player.clear()
