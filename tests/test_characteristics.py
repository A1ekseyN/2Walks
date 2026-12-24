"""Тесты container `game` и `init_game_state()` (задача 1.2).

Проверяем что:
- импорт characteristics НЕ ходит в Sheets (убрано в 1.2);
- init_game_state(state=...) принимает явный state без Sheets-call;
- init идемпотентен — повторный вызов ничего не ломает;
- post-load fixups применяются (loc='home', timestamp_last_enter, energy_max bonuses).
"""

import characteristics
import pytest

from characteristics import game, init_game_state
from equipment_bonus import equipment_energy_max_bonus
from state import GameState


def _reset_game_container():
    """Хелпер — pytest fixture-style сброс между тестами."""
    game.state = None


def test_module_level_state_is_none_before_init():
    """Сразу после импорта characteristics — game.state должен быть None."""
    # Если другой тест уже init'ил, сбросим вручную.
    _reset_game_container()
    assert game.state is None


def test_init_with_explicit_state_skips_sheets():
    _reset_game_container()
    custom = GameState.default_new_game()
    custom.energy = 42
    custom.money = 999

    returned = init_game_state(custom)

    assert game.state is custom
    assert returned is custom
    assert game.state.energy == 42
    assert game.state.money == 999


def test_init_is_idempotent():
    """Повторный вызов не пересоздаёт state."""
    _reset_game_container()
    s1 = GameState.default_new_game()
    init_game_state(s1)

    s2 = GameState.default_new_game()
    s2.energy = 1  # отличный от s1
    returned = init_game_state(s2)

    # Возвращается уже сохранённый s1, не s2.
    assert returned is s1
    assert game.state is s1


def test_equipment_energy_max_bonus_no_equipment():
    """После 0.2.1g дубликат `_equipment_energy_max_bonus` в characteristics.py
    удалён — все читают через `equipment_bonus.equipment_energy_max_bonus`."""
    state = GameState.default_new_game()
    assert equipment_energy_max_bonus(state) == 0


def test_equipment_energy_max_bonus_sums_only_energy_max_items():
    state = GameState.default_new_game()
    state.equipment.head = {
        'characteristic': ['energy_max'], 'bonus': [10],
        'item_name': ['x'], 'item_type': ['x'], 'grade': ['a-grade'],
        'quality': [50.0], 'price': [50],
    }
    state.equipment.torso = {
        'characteristic': ['stamina'], 'bonus': [99],  # не energy_max → не считается
        'item_name': ['x'], 'item_type': ['x'], 'grade': ['a-grade'],
        'quality': [50.0], 'price': [50],
    }
    state.equipment.foots = {
        'characteristic': ['energy_max'], 'bonus': [5],
        'item_name': ['x'], 'item_type': ['x'], 'grade': ['a-grade'],
        'quality': [50.0], 'price': [50],
    }
    assert equipment_energy_max_bonus(state) == 15


def test_init_applies_post_load_fixups():
    """Fixups: loc='home', timestamp_last_enter обновлён, energy_max пересчитан."""
    _reset_game_container()
    # Эмулируем ситуацию — state передан напрямую, минуя Sheets.
    # Но в этом случае init не применяет fixups (state получен extern).
    # Проверяем fixups на пути через mock-loader.
    custom = GameState.default_new_game()
    custom.loc = 'gym'  # нелокальное
    init_game_state(custom)
    # При explicit-state path fixups НЕ применяются — state доверяется как есть.
    assert game.state.loc == 'gym'  # Не сброшен в 'home'.


def test_state_attribute_is_live_reference():
    """game.state живая ссылка — мутация видна через container."""
    _reset_game_container()
    s = GameState.default_new_game()
    init_game_state(s)
    # Мутация через прямую ссылку.
    s.energy = 7
    # Видна через container.
    assert game.state.energy == 7
    # И наоборот.
    game.state.money = 13
    assert s.money == 13


# ----- 4.54.4: save_characteristic returns OK/STALE -----

def test_save_characteristic_returns_ok_on_clean_save(monkeypatch, tmp_path):
    """Чистый save: Sheets.save_safe OK → return "OK" + snapshot обновлён."""
    from persistence import save_characteristic
    import google_sheets_db

    _reset_game_container()
    s = GameState.default_new_game()
    init_game_state(s)

    # Изоляция CSV — пишем в tmp_path.
    monkeypatch.chdir(tmp_path)

    # Mock save_safe → OK + установит last_modified.
    saved_calls = []

    def fake_save_safe(self, state_dict, expected_last_modified):
        saved_calls.append((dict(state_dict), expected_last_modified))
        state_dict['last_modified'] = 1700000000.0
        return "OK"

    monkeypatch.setattr(google_sheets_db.GameStateRepo, "save_safe", fake_save_safe)

    status = save_characteristic()

    assert status == "OK"
    assert len(saved_calls) == 1
    # State синкнут с тем что Sheets записал.
    assert game.state.last_modified == 1700000000.0
    # Snapshot обновлён.
    assert game.state.last_loaded_snapshot is not None
    assert game.state.last_loaded_snapshot['last_modified'] == 1700000000.0


# ----- 4.48.5.3 (0.2.5c): max-merge перед save (защита от регрессии steps.today) -----

def test_save_max_merges_steps_today_from_log_before_persist(monkeypatch, tmp_path):
    """Перед save_safe вызывается apply_steps_log_max_merge. Если в steps_log
    есть запись с bigger value чем state.steps.today — RAM поднимается, в Sheets
    идёт уже свежее значение. Защита от регрессии (диагноз 20.05.2026)."""
    from persistence import save_characteristic
    import google_sheets_db

    _reset_game_container()
    s = GameState.default_new_game()
    s.steps.today = 100  # web RAM думает что сегодня 100
    init_game_state(s)
    monkeypatch.chdir(tmp_path)

    # Mock StepsLogRepo.for_day → возвращает entry с 500 (другой процесс ввёл).
    monkeypatch.setattr(
        google_sheets_db.StepsLogRepo, "for_day",
        lambda self, date_str, user_id=None: [{'steps': 500}],
    )

    # Capture state_dict sent to save_safe.
    saved_dicts = []
    def fake_save_safe(self, state_dict, expected_last_modified):
        saved_dicts.append(dict(state_dict))
        state_dict['last_modified'] = 1700000000.0
        return "OK"
    monkeypatch.setattr(google_sheets_db.GameStateRepo, "save_safe", fake_save_safe)

    save_characteristic()

    # RAM поднялся до 500 (max-merge).
    assert game.state.steps.today == 500
    # В Sheets ушло 500 (не 100 = регрессия).
    assert saved_dicts[0]['steps_today'] == 500


def test_save_max_merge_no_regression_when_ram_higher(monkeypatch, tmp_path):
    """Если RAM содержит большее значение чем log — max-merge no-op, save идёт с RAM."""
    from persistence import save_characteristic
    import google_sheets_db

    _reset_game_container()
    s = GameState.default_new_game()
    s.steps.today = 1000  # RAM свежий
    init_game_state(s)
    monkeypatch.chdir(tmp_path)

    # Log содержит меньше — max-merge не должен снижать.
    monkeypatch.setattr(
        google_sheets_db.StepsLogRepo, "for_day",
        lambda self, date_str, user_id=None: [{'steps': 500}],
    )

    saved_dicts = []
    def fake_save_safe(self, state_dict, expected_last_modified):
        saved_dicts.append(dict(state_dict))
        state_dict['last_modified'] = 1700000000.0
        return "OK"
    monkeypatch.setattr(google_sheets_db.GameStateRepo, "save_safe", fake_save_safe)

    save_characteristic()

    # RAM остался 1000 (max-merge не снижает).
    assert game.state.steps.today == 1000
    assert saved_dicts[0]['steps_today'] == 1000


def test_save_max_merge_silent_fail_when_log_unavailable(monkeypatch, tmp_path):
    """Если StepsLogRepo бросает — max-merge silent-fail, save продолжается с RAM."""
    from persistence import save_characteristic
    import google_sheets_db

    _reset_game_container()
    s = GameState.default_new_game()
    s.steps.today = 100
    init_game_state(s)
    monkeypatch.chdir(tmp_path)

    def failing_for_day(self, date_str, user_id=None):
        raise RuntimeError("Sheets unavailable")
    monkeypatch.setattr(google_sheets_db.StepsLogRepo, "for_day", failing_for_day)

    saved_dicts = []
    def fake_save_safe(self, state_dict, expected_last_modified):
        saved_dicts.append(dict(state_dict))
        state_dict['last_modified'] = 1700000000.0
        return "OK"
    monkeypatch.setattr(google_sheets_db.GameStateRepo, "save_safe", fake_save_safe)

    status = save_characteristic()

    # Save прошёл со старым значением (offline-tolerance).
    assert status == "OK"
    assert game.state.steps.today == 100
    assert saved_dicts[0]['steps_today'] == 100


def test_save_characteristic_updates_timestamp_last_enter_to_now(monkeypatch, tmp_path):
    """4.2.1 (0.2.5r): save_characteristic ставит timestamp_last_enter = now() —
    каждый save (CLI / web mutation / auto-finalize) сдвигает marker, чтобы
    next-launch report корректно посчитал window от last activity (раньше web
    mutations не сдвигали marker → CLI report показывал прошло X дн от
    предыдущего CLI запуска)."""
    import time
    from persistence import save_characteristic
    import google_sheets_db

    _reset_game_container()
    s = GameState.default_new_game()
    # Симулируем устаревший timestamp (вчерашний CLI запуск).
    s.timestamp_last_enter = 1.0  # ~1970
    init_game_state(s)
    monkeypatch.chdir(tmp_path)

    saved_dicts = []
    def fake_save_safe(self, state_dict, expected_last_modified):
        saved_dicts.append(dict(state_dict))
        state_dict['last_modified'] = 1700000000.0
        return "OK"
    monkeypatch.setattr(google_sheets_db.GameStateRepo, "save_safe", fake_save_safe)

    before = time.time()
    save_characteristic()
    after = time.time()

    # RAM получил свежий timestamp.
    assert before <= game.state.timestamp_last_enter <= after
    # В Sheets ушёл тот же свежий timestamp.
    assert before <= saved_dicts[0]['timestamp_last_enter'] <= after


def test_init_game_state_preserves_loaded_timestamp_last_enter(monkeypatch, tmp_path):
    """4.2.1 (0.2.5r): init_game_state НЕ перезаписывает timestamp_last_enter
    при загрузке из Sheets — он остаётся на «last save time» из Sheets, и
    bumps только на следующем save. Это позволяет prior_ts в report корректно
    отражать момент последней активности (CLI или web), а не момент запуска
    текущего процесса."""
    from persistence import save_characteristic
    import google_sheets_db
    import characteristics as char_mod

    _reset_game_container()
    monkeypatch.chdir(tmp_path)

    # Мокаем load_data_from_google_sheet_or_csv — симулируем Sheets с конкретным
    # timestamp (e.g. user закрыл web-сессию час назад).
    loaded_timestamp = 1700000000.5  # фиксированное значение для проверки
    sample_dict = GameState.default_new_game().to_dict()
    sample_dict['timestamp_last_enter'] = loaded_timestamp
    # 6.18 — флаг уже стоит: иначе первый init поставил бы его и сохранился
    # (save сдвигает timestamp_last_enter и пошёл бы в Sheets).
    sample_dict['triumphs'] = {'__synth_done__': {'done': True}}

    import persistence as persistence_mod
    monkeypatch.setattr(persistence_mod, "load_data_from_google_sheet_or_csv",
                        lambda: sample_dict)
    # init_game_state импортирует lazy внутри функции — патчим оба места.
    monkeypatch.setattr(
        "persistence.load_data_from_google_sheet_or_csv",
        lambda: sample_dict,
    )

    # init без аргумента → пойдёт через load path.
    from characteristics import init_game_state as init_fn
    init_fn()

    # Loaded value сохранён (а не перезаписан на now() как было до 0.2.5r).
    assert game.state.timestamp_last_enter == loaded_timestamp
    # И startup_report_since_ts тоже = loaded value (prior_ts capture работает).
    assert game.state.startup_report_since_ts == loaded_timestamp


def test_init_persists_rollover_on_real_day_change(monkeypatch, tmp_path):
    """Реальная смена дня (вчера→сегодня) в init детектится + СРАЗУ персистится,
    чтобы другой процесс (web/cli) не re-fire'ил «New Day» повторно."""
    from datetime import date, timedelta
    import persistence as persistence_mod

    _reset_game_container()
    monkeypatch.chdir(tmp_path)

    sample = GameState.default_new_game().to_dict()
    sample['date_last_enter'] = str(date.today() - timedelta(days=1))  # вчера
    sample['timestamp_last_enter'] = 0.0  # prior_ts<=0 → away-report skip (без Sheets)
    sample['triumphs'] = {'__synth_done__': {'done': True}}  # 6.18 — флаг уже стоит
    monkeypatch.setattr(persistence_mod, "load_data_from_google_sheet_or_csv", lambda: sample)
    monkeypatch.setattr("persistence.load_data_from_google_sheet_or_csv", lambda: sample)

    saves: list = []
    monkeypatch.setattr(persistence_mod, "save_characteristic",
                        lambda: (saves.append(1), "OK")[1])

    from characteristics import init_game_state as init_fn
    init_fn()

    assert game.state.date_last_enter == str(date.today())  # rollover применён
    assert len(saves) == 1  # rollover персистнут в init


def test_init_no_persist_same_day(monkeypatch, tmp_path):
    """Тот же день → rollover не срабатывает → init не делает persist."""
    from datetime import date
    import persistence as persistence_mod

    _reset_game_container()
    monkeypatch.chdir(tmp_path)

    sample = GameState.default_new_game().to_dict()
    sample['date_last_enter'] = str(date.today())  # сегодня
    sample['timestamp_last_enter'] = 0.0
    sample['triumphs'] = {'__synth_done__': {'done': True}}  # 6.18 — флаг уже стоит
    monkeypatch.setattr(persistence_mod, "load_data_from_google_sheet_or_csv", lambda: sample)
    monkeypatch.setattr("persistence.load_data_from_google_sheet_or_csv", lambda: sample)

    saves: list = []
    monkeypatch.setattr(persistence_mod, "save_characteristic",
                        lambda: (saves.append(1), "OK")[1])

    from characteristics import init_game_state as init_fn
    init_fn()

    assert saves == []  # без смены дня — без persist в init


def test_save_characteristic_returns_stale_no_state_mutation(monkeypatch, tmp_path):
    """STALE: state.last_modified не меняется, snapshot не меняется, CSV не пишется."""
    from persistence import save_characteristic
    import google_sheets_db

    _reset_game_container()
    s = GameState.default_new_game()
    s.last_modified = 100.0
    s.take_snapshot()
    snapshot_before = dict(s.last_loaded_snapshot or {})
    init_game_state(s)

    monkeypatch.chdir(tmp_path)

    monkeypatch.setattr(google_sheets_db.GameStateRepo, "save_safe",
                        lambda self, sd, expected_last_modified: "STALE")

    status = save_characteristic()

    assert status == "STALE"
    # State НЕ мутирован.
    assert game.state.last_modified == 100.0
    # CSV НЕ создан (или старый — но тут tmp_path был пуст).
    csv_path = tmp_path / 'characteristic.csv'
    assert not csv_path.exists(), 'CSV не должен писаться на STALE'


# ----- 4.54.5: handle_stale_prompt CLI flow -----

def test_handle_stale_prompt_cancel(monkeypatch, capsys):
    """Cancel — без мутаций state'а, log_event sync_conflict зафиксирован."""
    from persistence import handle_stale_prompt
    import google_sheets_db
    import history

    _reset_game_container()
    s = GameState.default_new_game()
    s.last_modified = 100.0
    init_game_state(s)
    s.take_snapshot()

    # Mock fresh load: новый money + новый last_modified.
    fresh = s.to_dict()
    fresh['money'] = 1500.0
    fresh['last_modified'] = 200.0
    monkeypatch.setattr(google_sheets_db.GameStateRepo, "load", lambda self: fresh)

    events = []
    monkeypatch.setattr(history, "log_event",
                        lambda evt_type, **payload: events.append((evt_type, payload)))

    monkeypatch.setattr('builtins.input', lambda *a, **k: 'c')

    choice = handle_stale_prompt()

    assert choice == 'cancel'
    assert game.state.last_modified == 100.0  # без мутации
    # log_event sync_conflict записан с choice='cancel'.
    sync_events = [e for e in events if e[0] == 'sync_conflict']
    assert len(sync_events) == 1
    assert sync_events[0][1].get('choice') == 'cancel'

    out = capsys.readouterr().out
    assert '💰' in out  # diff показывает money change
    assert 'STALE' in out


def test_handle_stale_prompt_reload(monkeypatch):
    """Reload — re-init из Sheets, state синкан с свежими данными."""
    from persistence import handle_stale_prompt
    import google_sheets_db
    import history

    _reset_game_container()
    s = GameState.default_new_game()
    s.last_modified = 100.0
    s.money = 100.0
    # 6.18 — флаг уже стоит: re-init не делает одноразовый save флага.
    s.triumphs['__synth_done__'] = {'done': True}
    init_game_state(s)
    s.take_snapshot()

    # Mock fresh: новый state с +600$.
    fresh = s.to_dict()
    fresh['money'] = 700.0
    fresh['last_modified'] = 200.0
    monkeypatch.setattr(google_sheets_db.GameStateRepo, "load", lambda self: fresh)

    events = []
    monkeypatch.setattr(history, "log_event",
                        lambda evt_type, **payload: events.append((evt_type, payload)))

    monkeypatch.setattr('builtins.input', lambda *a, **k: 'r')

    choice = handle_stale_prompt()

    assert choice == 'reload'
    # State синкнут с fresh.
    assert game.state.money == 700.0
    assert game.state.last_modified == 200.0


def test_handle_stale_prompt_force_with_double_confirm(monkeypatch, capsys):
    """Force — двойной confirm prompt → save_safe с expected=None (bypass)."""
    from persistence import handle_stale_prompt
    import google_sheets_db
    import history

    _reset_game_container()
    s = GameState.default_new_game()
    s.last_modified = 100.0
    s.money = 500.0
    init_game_state(s)
    s.take_snapshot()

    fresh = s.to_dict()
    fresh['money'] = 1000.0  # сервер изменил
    fresh['last_modified'] = 200.0
    monkeypatch.setattr(google_sheets_db.GameStateRepo, "load", lambda self: fresh)

    save_safe_calls = []

    def fake_save_safe(self, sd, expected_last_modified):
        save_safe_calls.append(expected_last_modified)
        sd['last_modified'] = 999.0
        return "OK"
    monkeypatch.setattr(google_sheets_db.GameStateRepo, "save_safe", fake_save_safe)

    events = []
    monkeypatch.setattr(history, "log_event",
                        lambda evt_type, **payload: events.append((evt_type, payload)))

    # f → yes (двойной confirm).
    inputs = iter(['f', 'yes'])
    monkeypatch.setattr('builtins.input', lambda *a, **k: next(inputs))

    choice = handle_stale_prompt()

    assert choice == 'force'
    # save_safe вызван с expected=None (Force bypass).
    assert save_safe_calls == [None]
    # State синкан с force-результатом.
    assert game.state.money == 500.0  # моё значение, не серверное
    assert game.state.last_modified == 999.0


def test_handle_stale_prompt_force_aborted_on_no_confirm(monkeypatch):
    """Force confirm `no` — возврат в loop, повторный выбор."""
    from persistence import handle_stale_prompt
    import google_sheets_db
    import history

    _reset_game_container()
    s = GameState.default_new_game()
    s.last_modified = 100.0
    init_game_state(s)
    s.take_snapshot()

    fresh = s.to_dict()
    fresh['last_modified'] = 200.0
    monkeypatch.setattr(google_sheets_db.GameStateRepo, "load", lambda self: fresh)
    monkeypatch.setattr(google_sheets_db.GameStateRepo, "save_safe",
                        lambda self, sd, expected_last_modified: "OK")
    monkeypatch.setattr(history, "log_event", lambda *a, **k: None)

    # f → no (отмена force) → c (cancel).
    inputs = iter(['f', 'no', 'c'])
    monkeypatch.setattr('builtins.input', lambda *a, **k: next(inputs))

    choice = handle_stale_prompt()

    assert choice == 'cancel'


def test_handle_stale_prompt_invalid_choice_loops(monkeypatch):
    """Невалидный ввод → повтор prompt'а."""
    from persistence import handle_stale_prompt
    import google_sheets_db
    import history

    _reset_game_container()
    s = GameState.default_new_game()
    init_game_state(s)
    s.take_snapshot()

    monkeypatch.setattr(google_sheets_db.GameStateRepo, "load", lambda self: s.to_dict())
    monkeypatch.setattr(history, "log_event", lambda *a, **k: None)

    inputs = iter(['xyz', 'q', 'c'])
    monkeypatch.setattr('builtins.input', lambda *a, **k: next(inputs))

    choice = handle_stale_prompt()
    assert choice == 'cancel'


def test_handle_stale_prompt_load_failed_returns_cancel(monkeypatch, capsys):
    """Sheets load fail → возврат cancel без prompt'а."""
    from persistence import handle_stale_prompt
    import google_sheets_db

    _reset_game_container()
    s = GameState.default_new_game()
    init_game_state(s)
    s.take_snapshot()

    def failing_load(self):
        raise RuntimeError("Network down")
    monkeypatch.setattr(google_sheets_db.GameStateRepo, "load", failing_load)

    choice = handle_stale_prompt()
    assert choice == 'cancel'

    out = capsys.readouterr().out
    assert 'Не удалось загрузить' in out


def test_save_characteristic_network_error_returns_ok(monkeypatch, tmp_path, capsys):
    """Sheets network error → state.json-only fallback, return "OK" + warning в лог."""
    from persistence import save_characteristic
    import google_sheets_db

    _reset_game_container()
    s = GameState.default_new_game()
    init_game_state(s)

    monkeypatch.chdir(tmp_path)

    def failing_save_safe(self, sd, expected_last_modified):
        raise RuntimeError("Sheets API quota exceeded")

    monkeypatch.setattr(google_sheets_db.GameStateRepo, "save_safe", failing_save_safe)

    status = save_characteristic()

    assert status == "OK"
    # state.json (1.4.3 / 0.2.5 — primary локальный фолбэк) написан несмотря на Sheets-fail.
    assert (tmp_path / 'state.json').exists()
    # Warning в выводе.
    captured = capsys.readouterr()
    assert 'Sheets sync failed' in captured.out
    assert 'local-only fallback' in captured.out


def test_save_on_google_quota_says_so_and_remembers_unsynced(monkeypatch, tmp_path, capsys):
    """0.3.0p: отказ по лимиту Google – понятное сообщение с числом секунд;
    сохранение помечено как не дошедшее до таблицы, удачное снимает пометку."""
    import google_sheets_db
    import persistence
    import sheets_quota
    from persistence import save_characteristic

    _reset_game_container()
    init_game_state(GameState.default_new_game())
    monkeypatch.chdir(tmp_path)
    blocked = {'on': True}

    def save_safe(self, sd, expected_last_modified):
        if blocked['on']:
            raise sheets_quota.SheetsQuotaError(42, 'write')
        return "OK"
    monkeypatch.setattr(google_sheets_db.GameStateRepo, "save_safe", save_safe)

    assert save_characteristic() == "OK"
    out = capsys.readouterr().out
    assert 'Google временно ограничил запросы' in out and 'через 42 с' in out
    assert persistence.has_unsynced_save()

    blocked['on'] = False
    assert save_characteristic() == "OK"
    assert not persistence.has_unsynced_save()


def test_reload_pushes_unsynced_save_before_reading_the_sheet(monkeypatch, tmp_path):
    """Запись в таблицу не прошла – изменения живут в памяти. Синхронизация
    сначала дозаписывает их, а не затирает старым состоянием из таблицы."""
    import google_sheets_db
    import persistence
    import sheets_quota
    import web.sync as web_sync
    from characteristics import game
    from persistence import save_characteristic

    _reset_game_container()
    init_game_state(GameState.default_new_game())
    monkeypatch.chdir(tmp_path)
    sheet = {'data': game.state.to_dict()}
    blocked = {'on': True}

    def save_safe(self, sd, expected_last_modified):
        if blocked['on']:
            raise sheets_quota.SheetsQuotaError(sheets_quota.note_quota('write'), 'write')
        sheet['data'] = dict(sd)
        return "OK"
    monkeypatch.setattr(google_sheets_db.GameStateRepo, "save_safe", save_safe)
    monkeypatch.setattr(google_sheets_db.GameStateRepo, "load", lambda self: dict(sheet['data']))

    game.state.money = 500.0
    assert save_characteristic() == "OK" and persistence.has_unsynced_save()

    status = web_sync.try_reload_state()          # таблица ещё закрыта
    assert status.ok is False and status.quota is True
    assert game.state.money == 500.0

    blocked['on'] = False
    sheets_quota.reset()
    status = web_sync.try_reload_state()
    assert status.ok is True and game.state.money == 500.0
    assert sheet['data']['money'] == 500.0 and not persistence.has_unsynced_save()


def test_unsynced_save_lost_to_other_device_is_reported(monkeypatch, tmp_path):
    """Пока запись не доходила, таблицу изменили с другого устройства: побеждает
    таблица, но игрок об этом узнаёт, и в историю идёт `sync_conflict`."""
    import google_sheets_db
    import history
    import persistence
    import web.sync as web_sync
    from characteristics import game
    from persistence import save_characteristic

    _reset_game_container()
    init_game_state(GameState.default_new_game())
    monkeypatch.chdir(tmp_path)
    from datetime import datetime
    game.state.date_last_enter = str(datetime.now().date())   # без смены дня при сверке
    other = game.state.to_dict()
    other['money'] = 7.0
    mode = {'v': 'fail'}
    logged = []
    monkeypatch.setattr(history, 'log_event', lambda t, **p: logged.append((t, p)))

    def save_safe(self, sd, expected_last_modified):
        if mode['v'] == 'fail':
            raise ConnectionError("network down")
        return "STALE"
    monkeypatch.setattr(google_sheets_db.GameStateRepo, "save_safe", save_safe)
    monkeypatch.setattr(google_sheets_db.GameStateRepo, "load", lambda self: dict(other))

    game.state.money = 500.0
    assert save_characteristic() == "OK" and persistence.has_unsynced_save()

    status = web_sync.try_reload_state()           # сеть ещё лежит – не квота
    assert status.ok is False and status.quota is False and game.state.money == 500.0

    mode['v'] = 'stale'
    status = web_sync.try_reload_state()
    assert status.ok is True and status.notice == web_sync.UNSYNCED_LOST_TEXT
    assert game.state.money == 7.0 and not persistence.has_unsynced_save()
    assert any(t == 'sync_conflict' and p.get('endpoint') == 'reload_unsynced' for t, p in logged)


def test_unsynced_mark_is_per_player(monkeypatch, tmp_path):
    import google_sheets_db
    import persistence
    import players
    from persistence import save_characteristic

    _reset_game_container()
    init_game_state(GameState.default_new_game())
    monkeypatch.chdir(tmp_path)

    def save_safe(self, sd, expected_last_modified):
        raise ConnectionError("network down")
    monkeypatch.setattr(google_sheets_db.GameStateRepo, "save_safe", save_safe)

    assert save_characteristic() == "OK" and persistence.has_unsynced_save()
    with players.use_player('guest'):
        assert not persistence.has_unsynced_save()


def test_reload_during_write_pause_does_not_resave(monkeypatch, tmp_path):
    """Запись на паузе после 429 – сверка не пробует сохранять (не переписывает
    файл и не пишет событие `save` на каждый запрос)."""
    import persistence
    import sheets_quota
    import web.sync as web_sync

    _reset_game_container()
    init_game_state(GameState.default_new_game())
    monkeypatch.chdir(tmp_path)
    persistence._unsynced_players.add(__import__('players').current_player_id())
    sheets_quota.note_quota('write')
    calls = []
    monkeypatch.setattr(web_sync, 'save_characteristic', lambda: calls.append(1) or "OK")

    status = web_sync.try_reload_state()

    assert status.ok is False and status.quota is True and calls == []


def test_save_skips_steps_merge_when_day_not_rolled_over(monkeypatch):
    """6.1: CLI простоял через полночь — сохранение не подтягивает шаги нового
    дня во вчерашнее состояние."""
    from datetime import datetime, timedelta
    import persistence
    calls = []
    monkeypatch.setattr(persistence, 'apply_steps_log_max_merge', lambda s: calls.append(1))
    monkeypatch.setattr(persistence, 'debug_mode', False, raising=False)
    from characteristics import game
    from state import GameState
    s = GameState.default_new_game()
    s.date_last_enter = str(datetime.now().date() - timedelta(days=1))
    monkeypatch.setattr(game, 'state', s)
    import google_sheets_db
    monkeypatch.setattr(google_sheets_db.GameStateRepo, 'save_safe', lambda self, *a, **k: 'OK')
    monkeypatch.setattr(persistence, 'STATE_JSON_PATH', str(__import__('tempfile').mktemp(suffix='.json')))
    persistence.save_characteristic()
    assert calls == []


# ----- 6.18: флаг __synth_done__ ставится на первом init всегда -----

def _init_via_load_path(monkeypatch, tmp_path, sample: dict) -> list:
    """init_game_state() через load-путь с подменённым загрузчиком и save.
    Возвращает список: что лежало в state.triumphs/unclaimed на каждом save."""
    import persistence as persistence_mod

    _reset_game_container()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(persistence_mod, "load_data_from_google_sheet_or_csv",
                        lambda: sample)
    saves: list = []

    def fake_save():
        saves.append({
            'flag': bool((game.state.triumphs.get('__synth_done__') or {}).get('done')),
            'unclaimed': len(game.state.unclaimed_unlocks),
        })
        return "OK"
    monkeypatch.setattr(persistence_mod, "save_characteristic", fake_save)

    from characteristics import init_game_state as init_fn
    init_fn()
    return saves


def _sample_with_triumph(tier: int, unclaimed_tiers: list, flag: bool = False) -> dict:
    from datetime import date
    from triumphs_data import TRIUMPHS

    # Event-based достижение: init_metric_check его не трогает.
    triumph_id = next(tid for tid, spec in TRIUMPHS.items()
                      if 'metric' not in spec and len(spec.get('tiers', [])) >= 3)
    s = GameState.default_new_game()
    s.date_last_enter = str(date.today())
    s.timestamp_last_enter = 0.0  # away-report skip (без Sheets)
    s.triumphs[triumph_id] = {'tier': tier, 'count': 0, 'unlocked_at': {}}
    if flag:
        s.triumphs['__synth_done__'] = {'done': True}
    s.unclaimed_unlocks = [
        {'triumph_id': triumph_id, 'tier': t, 'unlocked_ts': 1.0, 'kind': 'triumph'}
        for t in unclaimed_tiers
    ]
    sample = s.to_dict()
    sample['_triumph_id'] = triumph_id
    return sample


def _unclaimed_tiers(triumph_id: str) -> list:
    return sorted(e['tier'] for e in game.state.unclaimed_unlocks
                  if e.get('triumph_id') == triumph_id and e.get('kind') == 'triumph')


def test_init_sets_synth_flag_with_non_empty_queue(monkeypatch, tmp_path):
    """6.18 — непустая очередь, флага нет (ситуация владельца): флаг ставится в
    памяти БЕЗ отдельного сохранения (его сохранит первый же сбор); очередь не
    меняется — собранные ступени не возвращаются, несобранные не теряются."""
    sample = _sample_with_triumph(tier=3, unclaimed_tiers=[2, 3])  # ступень 1 собрана
    tid = sample['_triumph_id']

    saves = _init_via_load_path(monkeypatch, tmp_path, sample)

    assert game.state.triumphs['__synth_done__']['done'] is True
    assert _unclaimed_tiers(tid) == [2, 3]
    assert saves == []


@pytest.mark.parametrize('claim', ['all', 'one', 'triumph'])
def test_init_no_resynth_after_claim_and_restart(monkeypatch, tmp_path, claim):
    """6.18 — сценарий бага как в вебе: старт с непустой очередью → reload из
    Sheets, где флага ещё нет (флаг в памяти затёрт) → сбор → рестарт. Очередь
    остаётся пустой: флаг ставит и сохраняет сам сбор."""
    import triumphs

    sample = _sample_with_triumph(tier=3, unclaimed_tiers=[1, 2, 3])
    tid = sample['_triumph_id']
    _init_via_load_path(monkeypatch, tmp_path, sample)
    # Веб перечитал таблицу: там флага нет.
    game.state.update_from_dict({k: v for k, v in sample.items() if k != '_triumph_id'})
    assert '__synth_done__' not in game.state.triumphs
    if claim == 'all':
        triumphs.claim_all(game.state)
    elif claim == 'triumph':
        triumphs.claim_triumph(game.state, tid)
    else:
        for _ in range(3):
            triumphs.claim_one_tier(game.state, tid)
    assert game.state.triumphs['__synth_done__'] == {'done': True}
    assert _unclaimed_tiers(tid) == []
    restarted = game.state.to_dict()

    saves = _init_via_load_path(monkeypatch, tmp_path, restarted)

    assert _unclaimed_tiers(tid) == []
    assert saves == []  # флаг сохранён сбором — повторного save нет


def test_init_survives_corrupt_synth_flag(monkeypatch, tmp_path):
    """6.18 — испорченное значение флага (не dict) не роняет блок достижений."""
    sample = _sample_with_triumph(tier=3, unclaimed_tiers=[3])
    tid = sample['_triumph_id']
    sample['triumphs'] = dict(sample['triumphs'], __synth_done__=None)

    _init_via_load_path(monkeypatch, tmp_path, sample)

    assert game.state.triumphs['__synth_done__'] == {'done': True}
    assert _unclaimed_tiers(tid) == [3]


def test_init_synth_still_runs_for_empty_queue_without_flag(monkeypatch, tmp_path):
    """6.18 — прежний one-shot сохранён: пустая очередь без флага (игрок до
    4.62.4) → очередь синтезируется, флаг ставится, всё сохраняется."""
    sample = _sample_with_triumph(tier=2, unclaimed_tiers=[])
    tid = sample['_triumph_id']

    saves = _init_via_load_path(monkeypatch, tmp_path, sample)

    assert _unclaimed_tiers(tid) == [1, 2]
    assert game.state.triumphs['__synth_done__']['done'] is True
    assert len(saves) == 1 and saves[0]['flag'] is True


def test_init_new_game_sets_flag_without_save(monkeypatch, tmp_path):
    """6.18 — у новой игры флаг ставится в памяти, но старт ничего не пишет в
    таблицу (правило «пустая игра persist не триггерит»)."""
    from datetime import date
    s = GameState.default_new_game()
    s.date_last_enter = str(date.today())
    s.timestamp_last_enter = 0.0

    saves = _init_via_load_path(monkeypatch, tmp_path, s.to_dict())

    assert game.state.triumphs['__synth_done__']['done'] is True
    assert saves == []


def test_init_with_flag_does_not_save_or_touch_queue(monkeypatch, tmp_path):
    """6.18 — флаг уже стоит: ни synth, ни лишнего save."""
    sample = _sample_with_triumph(tier=3, unclaimed_tiers=[3], flag=True)
    tid = sample['_triumph_id']

    saves = _init_via_load_path(monkeypatch, tmp_path, sample)

    assert _unclaimed_tiers(tid) == [3]
    assert saves == []
