"""State container + initialization orchestration.

После 1.3.3 (0.2.4y, 20.05.2026) persistence I/O (save/load/STALE prompt) вынесены
в `persistence.py`. Этот файл оставлен как «state lifecycle» helper:

- `_GameContainer` / `game` — singleton, к которому обращаются все модули через
  `from characteristics import game`. Заполняется через `init_game_state()`.
- `init_game_state(state=None)` — entry point: подгружает state из Sheets/CSV
  (через `persistence.load_data_from_google_sheet_or_csv`) либо принимает явный
  state (для тестов). Применяет post-load fixups.
- `apply_steps_log_max_merge(state)` — max-merge `state.steps.today` с записями
  `steps_log` за сегодня. Вызывается из init и `web.sync.try_reload_state`.

Persistence (save_characteristic / load_characteristic / handle_stale_prompt) —
**в `persistence.py`**. Импортёры используют `from persistence import ...`.
"""

from datetime import datetime
from typing import Any, Optional

from players import OWNER_ID, current_player_id
from state import GameState


# ----------------------------------------------------------------------------
# State container (задача 1.2 — убрать побочные эффекты импорта).
#
# Вместо module-level `game_state = ...` (который грузил Sheets при импорте)
# держим контейнер `game` с атрибутом `state`. Атрибут заполняется через
# `init_game_state()`, которую CLI вызывает в начале `__main__`, а FastAPI
# — в startup hook.
#
# Все callers получают живую ссылку через `from characteristics import game`
# и обращаются как `game.state.<field>` — без проблемы "from import None".
# ----------------------------------------------------------------------------


class _GameContainer:
    """Wrapper-объект чтобы импортёры держали стабильную ссылку, а
    атрибут `state` мог быть переприсвоен после init.

    4.53.1 (0.2.9l): состояние хранится ПО ИГРОКУ. `game.state` — состояние
    текущего игрока (`players.current_player_id()`): весь код, который читает и
    присваивает `game.state`, продолжает работать без правок, а два игрока не
    видят состояние друг друга. Пока вход не сделан, текущий игрок всегда
    владелец — поведение прежнее.
    """

    def __init__(self) -> None:
        self._states: dict[str, GameState] = {}

    @property
    def state(self) -> Optional[GameState]:
        return self._states.get(current_player_id())

    @state.setter
    def state(self, value: Optional[GameState]) -> None:
        if value is None:
            self._states.pop(current_player_id(), None)
        else:
            self._states[current_player_id()] = value

    # Удаления (`del game.state`) нет намеренно. В тестах подменять состояние
    # через присваивание или `monkeypatch.setattr(game, 'state', ...)`;
    # `unittest.mock.patch.object(game, 'state', ...)` со свойством не дружит
    # (на выходе удаляет атрибут и прежнее значение не возвращает) — пусть
    # падает громко, а не теряет состояние молча.

    def loaded_player_ids(self) -> list[str]:
        """Игроки, чьё состояние сейчас загружено в память процесса."""
        return sorted(list(self._states))


game = _GameContainer()


def ensure_player_loaded() -> GameState:
    """Состояние текущего игрока; если оно ещё не в памяти — загрузить (4.53.4).

    Владелец загружается на старте процесса, остальные — при первом обращении.
    У игрока без сейва (листа в таблице ещё нет) получается игра с нуля, и он
    вносится в список игроков; его лист появится с первым сохранением.

    Сбой чтения таблицы у не-владельца — исключение, а не «игра с нуля»: иначе
    при обрыве сети игрок с сейвом увидел бы пустого персонажа.
    """
    if game.state is not None:
        return game.state
    if current_player_id() == OWNER_ID:
        return init_game_state()
    import storage
    repo = storage.state_repo()
    loaded = repo.load()
    if not loaded:
        # Пустой ответ — ещё не «сейва нет»: если у листа есть метка времени,
        # сейв существует, а чтение не удалось. Начинать поверх него с нуля нельзя.
        if repo.load_meta() > 0:
            raise RuntimeError("таблица вернула пустой сейв при существующем листе")
        # Листа нет — сейва нет, игра с нуля. Локальная копия (`players/<игрок>/`)
        # здесь НЕ читается: иначе сейв, который владелец сбросил удалением
        # листа, возвращался бы из неё.
        loaded = {}
    try:
        state = init_game_state(loaded=loaded)
    except Exception:
        # init кладёт состояние в контейнер рано; недозагруженное состояние
        # следующий запрос принял бы за готовое.
        game.state = None
        raise
    try:
        storage.register_current_player()
    except Exception as error:  # noqa: BLE001 — список игроков справочный, игре не мешает
        print(f"Не удалось внести игрока в список игроков: {error}")
    return state


def init_game_state(state: Optional[GameState] = None,
                    loaded: Optional[dict] = None) -> GameState:
    """Идемпотентная инициализация игрового состояния.

    Вызывается в начале `__main__` (CLI) или из FastAPI startup hook.
    Если state передан — используется как есть (для тестов/инжекта). Иначе
    подгружается из Google Sheets / CSV и применяются post-load fixups.

    Возвращает заполненный `game.state`.
    """
    if game.state is not None:
        return game.state
    # 4.54.0.3 — предупреждение на старте, чтобы случайно не оставить DRY_RUN в проде.
    import settings
    if settings.dry_run:
        print('\n⚠️  DRY_RUN: запись отключена (Sheets game_state / steps_log / '
              'history + state.json). Smoke-режим — изменения НЕ сохраняются.')

    if state is not None:
        game.state = state
        return game.state

    # Lazy import: persistence импортирует `game` из этого модуля → circular
    # на module level, lazy внутри функции безопасно.
    # `loaded` передаёт `ensure_player_loaded` — он уже прочитал сейв игрока.
    if loaded is None:
        from persistence import load_data_from_google_sheet_or_csv
        loaded = load_data_from_google_sheet_or_csv()
    s = GameState.from_dict(loaded)

    # 4.2 — Capture prior_timestamp_last_enter (= last save time). Используется
    # для report «пока тебя не было» (events from Sheets history с
    # `ts >= prior_ts`). С 4.2.1 / 0.2.5r (22.05.2026) overwrite на now() убран —
    # `timestamp_last_enter` теперь обновляется ТОЛЬКО в save_characteristic,
    # что correctly отражает web-активность (которая раньше не сдвигала marker).
    prior_ts = s.timestamp_last_enter

    # Legacy fixups, которые делались на module-level до 1.2:
    # - loc всегда сбрасывается в 'home' (загруженное значение игнорируется).
    # - energy_max — обновляем кэш-поле через compute_energy_max (4.48.4.1 / 0.2.1g);
    #   логика игры читает значение через `bonus.compute_energy_max(state)`, поле
    #   `state.energy_max` остаётся в dataclass для save-format совместимости.
    # Day rollover detection — единственная точка в functions.save_game_date_last_enter()
    # на первом тике main loop, через state.date_last_enter (legacy save.txt
    # удалён в задаче 2.1, версия 0.2.0k).
    s.loc = 'home'
    from bonus import compute_energy_max  # lazy — bonus импортирует equipment_bonus
    s.energy_max = compute_energy_max(s)

    # Day rollover на старте (один раз, с persist). Раньше rollover в CLI делался
    # на первом тике main loop (functions.status_bar → save_game_date_last_enter)
    # БЕЗ немедленного persist — Sheets оставался со вчерашней датой до user-save,
    # и другой процесс (web/cli) при загрузке снова детектил «New Day» (double
    # rollover). Теперь rollover + persist происходят в init для ОБЕИХ платформ
    # симметрично web `try_reload_state` → дата фиксируется в Sheets сразу, повтор
    # не возникает. status_bar / _dashboard_context продолжают звать
    # save_game_date_last_enter как defense-in-depth (same-day no-op).
    game.state = s  # set early — save_characteristic / log_event hooks читают контейнер
    from functions import save_game_date_last_enter
    _old_date = s.date_last_enter
    save_game_date_last_enter(s)
    # Persist только при РЕАЛЬНОЙ смене дня (был непустой прошлый день, отличный
    # от сегодня) — это сценарий «вчера→сегодня», где другой процесс не должен
    # повторно детектить rollover. Пустая дата (новая игра / fresh state) НЕ
    # триггерит persist: нет предыдущего дня для синхронизации между процессами.
    rolled_over = bool(_old_date) and s.date_last_enter != _old_date
    if rolled_over:
        # Persist немедленно — фиксируем date_last_enter=today в Sheets, иначе
        # следующий процесс перечитает yesterday и re-fire'ит rollover. Отдельный
        # блок (не в triumph try) — устойчив к ошибкам triumph-логики.
        try:
            from persistence import save_characteristic
            save_characteristic()
        except Exception:  # noqa: BLE001 — rollover не критичнее crash'а init
            pass

    # Max-merge с steps_log (задача 4.15) — поднимает state.steps.today до
    # максимума по записям лога за сегодня (web/iPhone/manual). Без этого CLI
    # не увидит ввод через web, если game_state лист ещё не обновлён.
    # 6.2 (0.2.8): ПОСЛЕ смены дня. Сверка читает СЕГОДНЯШНЮЮ корзину; до смены
    # дня (снапшот в облаке застрял на вчерашней дате) сегодняшние шаги влились
    # бы во вчерашний день, и смена дня унесла бы их во «вчера»: незаслуженная
    # серия, задвоенный total_walked, навсегда завышенный рекорд серии. Шаги
    # уходящего дня смена дня сверяет сама (по его корзине).
    apply_steps_log_max_merge(s)

    # 4.62.1.1 fix (22.05.2026) — auto-unlock metric-based triumphs на старте
    # (без необходимости ждать первого register_event через log_event).
    # Решает UX: открыл Triumphs menu → видишь unlock'и сразу, не «потыкай».
    # Silent-fail — triumphs не критичный feature.
    # 4.62.4 (25.05.2026) — Newly unlocked tier'ы попадают в `unclaimed_unlocks`
    # claim queue (нужно явно [c] прокликать в menu). + One-shot backfill
    # uncliaimed для существующих pre-4.62.4 unlocks (synthesize entries для
    # уже-unlocked tier'ов в state.triumphs, чтобы старые достижения тоже
    # требовали acknowledge).
    try:
        from triumphs import (
            init_metric_check, append_unclaimed,
            backfill_unclaimed_from_existing, check_seal_unlocks,
            mark_synth_done,
        )
        # 4.62.1.5.1 (25.05.2026) — One-shot backfill для Iron Worker triumph:
        # scan history.jsonl для max(hours) из work_done events. Запускается
        # только если longest_shift_hours == 0 (после первого scan field
        # станет > 0 для existing players → subsequent инициализации skip
        # scan). Cross-device limitation — local jsonl only (web events с
        # сервера не учитываются; будет решено в 4.62.6 через Sheets source).
        if s.work.longest_shift_hours == 0:
            _backfill_longest_shift_from_history(s)
        # 4.62.4 — synth-backfill для старых unlocked tier'ов: one-shot по
        # флагу `__synth_done__` (4.62.4.1). Запускается, только если флага нет
        # И очередь пуста.
        # 6.18 — флаг ставится на первом init ВСЕГДА. Раньше он появлялся
        # только внутри backfill, а у игрока с непустой очередью backfill не
        # вызывался → флага не было годами; первый же claim_all + рестарт
        # (очередь пуста, флага нет) синтезировал всю очередь заново. При
        # непустой очереди synth НЕ запускаем (он вернул бы уже собранные
        # ступени) — только помечаем; сама очередь остаётся как есть.
        synth_added = 0
        _synth_flag = s.triumphs.get('__synth_done__')
        if not (isinstance(_synth_flag, dict) and _synth_flag.get('done')):
            if not s.unclaimed_unlocks:
                synth_added = backfill_unclaimed_from_existing(s)
            # Флаг — в памяти; отдельного сохранения ради него НЕТ (ревью
            # 07.12.2026: лишняя запись на старте могла уйти STALE или записать
            # в Sheets локальный фолбэк). В Sheets он попадает с любым
            # следующим сохранением, а главное — его ставит и сохраняет каждый
            # сбор (`triumphs.mark_synth_done`), то есть раньше, чем очередь
            # может опустеть.
            mark_synth_done(s)
        # Теперь recheck metrics — может добавить новые unlocks которых ещё нет.
        new_unlocks = init_metric_check(s)
        if new_unlocks:
            append_unclaimed(s, new_unlocks)
        # 4.62.3 — Recheck seals (для existing players у кого уже все capstones
        # в категории закрыты до 4.62.3 deploy → silent unlock + push в queue).
        seal_unlocks = check_seal_unlocks(s)
        if seal_unlocks:
            append_unclaimed(s, seal_unlocks)

        # 4.62.4.1 (fix 25.05.2026 / 0.2.6) — CRITICAL: persist immediately
        # если synth_backfill добавил entries. Без этого первый GET / в web
        # вызывает `try_reload_state` → `update_from_dict(Sheets)` который
        # OVERRIDES RAM значением из Sheets (где queue ещё []) → backfilled
        # entries теряются silently. Real-world incident 25.05.2026: у Oleksii
        # 17 unlocked tier'ов silent'но не появились в banner. После фикса
        # backfill + flag persist'ятся ДО первого reload → banner показывается.
        # Cost: +1 Sheets save на startup для existing players (only-once,
        # последующие старты skip backfill через flag). Silent-fail если
        # Sheets unavailable — лучше потерять backfill чем crash init.
        if synth_added > 0:
            game.state = s  # save_characteristic reads from container
            try:
                from persistence import save_characteristic
                save_characteristic()
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass

    # 4.2 — Build «пока тебя не было» report. Silent-fail если Sheets history
    # недоступен. Caller (CLI play / web _dashboard_context) рендерит и
    # очищает list. Lazy import — report → google_sheets_db → может тянуть
    # gspread, не нужен в тестах.
    s.startup_report_since_ts = prior_ts
    try:
        from report import build_away_report
        s.startup_report = build_away_report(prior_ts)
    except Exception:  # noqa: BLE001 — report не критичен
        s.startup_report = []

    # 4.48.12 — буфер web-уведомлений о завершении активностей чистим на
    # старте сессии чтобы не копился (CLI печатает результаты через print и
    # буфер не читает; web — отдельный процесс со своим state).
    s.session_events = []
    s._session_event_seq = 0

    # 4.54.1 — Snapshot для optimistic concurrency. Берётся ПОСЛЕ всех
    # post-load fixups (timestamp_last_enter / loc / energy_max / max-merge)
    # чтобы snapshot отражал точно тот state, который мы считаем «synced с
    # Sheets». Diff на STALE сравнит fresh Sheets vs этот snapshot.
    s.take_snapshot()

    game.state = s
    return game.state


def _backfill_longest_shift_from_history(state: GameState) -> None:
    """4.62.1.5.1 (25.05.2026) — Scan local history.jsonl для max(payload.hours)
    из всех work_done events и устанавливает state.work.longest_shift_hours.

    Используется в init_game_state для existing players (longest_shift_hours
    == 0). После первого scan field будет > 0 → последующие init'ы skip.

    Silent-fail если файл не существует / corrupt — state не мутируется.

    Limitation: читает только local jsonl (CLI machine). Web events с
    сервера не учитываются — для cross-device unified backfill см. 4.62.6.
    """
    import json
    import os
    import storage
    from config import HISTORY_FILE
    history_file = storage.local_path(HISTORY_FILE)     # 4.53.2 — файл текущего игрока
    if not os.path.exists(history_file):
        return
    try:
        max_hours = 0
        with open(history_file, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if event.get('type') != 'work_done':
                    continue
                hours = int(event.get('payload', {}).get('hours', 0) or 0)
                if hours > max_hours:
                    max_hours = hours
        if max_hours > 0:
            state.work.longest_shift_hours = max_hours
    except OSError:
        pass


def apply_steps_log_max_merge(state: GameState) -> None:
    """Поднимает `state.steps.today` до максимума по `steps_log` записям за
    сегодня. Также пересчитывает `state.steps.can_use` если today изменился.

    Используется после load (в init_game_state и web.sync.try_reload_state)
    чтобы свежий ввод через любой канал (CLI / Web / iPhone) применялся
    немедленно, независимо от того, обновлён ли `game_state` лист в Sheets.

    Silent-fail при сетевой ошибке: если steps_log недоступен — оставляем
    state как есть. Лучше показать чуть-старое значение, чем падать.
    """
    # Lazy imports — google_sheets_db тянет gspread, не нужен в большинстве
    # тестов, плюс circular с persistence.
    import storage

    today_str = datetime.now().strftime('%Y-%m-%d')
    try:
        entries = storage.steps_for_day(today_str)
    except Exception:
        return  # silent fail

    if not entries:
        return

    max_in_log = max(e['steps'] for e in entries)
    if max_in_log > state.steps.today:
        state.steps.today = max_in_log
        # Recompute can_use — lazy import чтобы избежать circular.
        from functions import total_bonus_steps
        state.steps.can_use = state.steps.today - state.steps.used + total_bonus_steps(state)
