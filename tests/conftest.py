"""Глобальные pytest-фикстуры (применяются ко всем тестам).

После 4.6 (history.log_event) — mutation helpers пишут в history.jsonl и Sheets
`history` лист на каждом вызове. Чтобы тесты не загрязняли эти ресурсы, тут
автоматически подменяем `history.log_event` на no-op для всех тестов кроме
`test_history.py` (он тестирует сам log_event и monkeypatch'ит pathто внутри).
"""

import pytest


@pytest.fixture(autouse=True)
def _disable_history_log_for_non_history_tests(monkeypatch, request):
    """Для всех тестов кроме test_history.py — `history.log_event` no-op.

    test_history.py имеет свои monkeypatch'и (HISTORY_FILE → tmp_path,
    HistoryLogRepo → MagicMock) — не ломаем их.
    """
    if request.node.fspath.basename == 'test_history.py':
        return  # test_history.py сам управляет log_event поведением
    import history
    monkeypatch.setattr(history, 'log_event', lambda *args, **kwargs: None)


@pytest.fixture(autouse=True)
def _stub_steps_log_for_day(monkeypatch, request):
    """Default-mock `StepsLogRepo.for_day` → `[]` и `.append` → no-op для всех
    тестов. Защищает Sheets от загрязнения тест-данными.

    Ловушка #1 (обнаружена 15.05.2026 при 4.54.7): `init_game_state()` зовёт
    `apply_steps_log_max_merge()` → `StepsLogRepo().for_day()` — это **реальный
    Sheets API call** даже в unit-тестах, если сам `for_day` не замокан.
    Тесты вроде `test_handle_stale_prompt_reload` (Reload re-init'ит state)
    тратили ~2 сек на сетевой round-trip + могли пройти в офлайне молча
    (silent-fail catches all).

    Ловушка #2 (обнаружена 19.05.2026 после 4.48.3 — реальный bug с потерей
    UX-консистентности): тесты POST'ящие в `/web/steps` или `/api/steps`
    ходят через `_apply_new_steps()` → `StepsLogRepo().append(...)` —
    **реальная запись в Sheets steps_log**. Pollution накапливается с каждым
    pytest-прогоном; max-merge на следующий load игры подтянет тестовые
    значения как actual today (например, тест с `steps=5100` → today=5100
    на следующее F5 в production web). Симптом: игрок видит
    `Steps: 5,100 / 8,007` утром при никаких действиях — на самом деле это
    leak из тестов. После фикса append тоже no-op в default-фикстуре.

    Этот autouse fixture даёт безопасный default — пустой лог, no-op merge,
    no-op append. Тесты, которым нужно специфическое поведение for_day или
    append (`test_steps_max_merge`, `test_sheets_repo`), переопределяют
    через свои `monkeypatch.setattr`.

    Skip:
    - `test_sheets_repo.py` — тестирует сам StepsLogRepo через MagicMock
      gspread (свои repo.for_day/append вызовы должны идти через настоящий
      код метода).
    - `test_history.py` — мокать ему ничего не надо.
    """
    skip = {'test_sheets_repo.py', 'test_history.py'}
    if request.node.fspath.basename in skip:
        return
    import google_sheets_db
    monkeypatch.setattr(google_sheets_db.StepsLogRepo, 'for_day',
                        lambda self, date_str, user_id=None: [])
    monkeypatch.setattr(google_sheets_db.StepsLogRepo, 'max_by_day',
                        lambda self, dates, user_id=None: {})
    monkeypatch.setattr(google_sheets_db.StepsLogRepo, 'append',
                        lambda self, ts, steps, source, user_id=None: None)


@pytest.fixture(autouse=True)
def _disable_triumphs_register_event_for_non_triumphs_tests(monkeypatch, request):
    """4.62.0.2 — `triumphs.register_event` no-op для тестов кроме triumphs-tests.

    Engine вызывается из `history.log_event` (hook) на каждом event'е. Без
    мока тесты которые делают log_event mock или обходят его — могут случайно
    мутировать state.triumphs (если catalog не пустой). Также защищает от
    side-effects если catalog (4.62.1.x) добавится.

    Skip:
    - `test_triumphs.py` — тестирует сам engine, register_event должен работать.
    - `test_triumphs_catalog.py` — тестирует catalog entries (4.62.1.x) через
      реальный register_event с metric/event hooks.
    """
    skip = {'test_triumphs.py', 'test_triumphs_catalog.py'}
    if request.node.fspath.basename in skip:
        return
    import triumphs
    monkeypatch.setattr(triumphs, 'register_event',
                        lambda state, event_type, **payload: [])


@pytest.fixture(autouse=True)
def _players_dir_in_tmp(monkeypatch, tmp_path_factory):
    """4.53.2 — локальные файлы не-владельца (`players/<игрок>/`) во время тестов
    пишутся во временную папку, а не в каталог проекта. Тест, которому нужна
    своя папка, подменяет `storage.PLAYERS_DIR` сам."""
    import storage
    monkeypatch.setattr(storage, 'PLAYERS_DIR', str(tmp_path_factory.mktemp('players')))


@pytest.fixture(autouse=True)
def _players_list_stub_and_cleanup(monkeypatch, request):
    """4.53.4 — список игроков в тестах не ходит в настоящую таблицу (пустой
    список, добавление — no-op), а состояния не-владельцев, оставшиеся в памяти
    после теста, выбрасываются: иначе игрок, «созданный» одним тестом, достался
    бы следующему. `test_sheets_repo.py` проверяет сам репозиторий — там подмены
    нет."""
    from characteristics import game
    from players import OWNER_ID
    if 'test_sheets_repo' not in str(request.node.fspath):
        from google_sheets_db import PlayersRepo
        monkeypatch.setattr(PlayersRepo, 'all', lambda self: [])
        monkeypatch.setattr(PlayersRepo, 'add', lambda self, *a, **k: None)
    yield
    for pid in list(game._states):
        if pid != OWNER_ID:
            del game._states[pid]
    import sys
    web_sync = sys.modules.get('web.sync')       # и их статусы синхронизации
    if web_sync is not None:
        for pid in list(web_sync._last_reload_by_player):
            if pid != OWNER_ID:
                del web_sync._last_reload_by_player[pid]


@pytest.fixture(autouse=True)
def _auth_off_and_isolated(monkeypatch, request, tmp_path_factory):
    """4.53.5 — вход. По умолчанию в тестах он выключен (запросы идут за
    владельца, как до 4.53.5): сотни тестов веб-интерфейса проверяют игру, а не
    вход. `test_auth.py` включает его сам. В любом случае: файл запомненных
    устройств — во временной папке, лист приглашений в настоящую таблицу не
    пишется (кроме `test_sheets_repo.py`, который проверяет сам репозиторий)."""
    from web import auth
    monkeypatch.setattr(auth, 'REQUIRED', False)
    monkeypatch.setattr(auth, 'SCRYPT_N', 2 ** 4)      # настоящая цена проверки кода замедляет тесты втрое
    _auth_dir = tmp_path_factory.mktemp('auth')
    monkeypatch.setattr(auth, 'SESSIONS_FILE', str(_auth_dir / 'auth_sessions.json'))
    monkeypatch.setattr(auth, 'SEEN_FILE', str(_auth_dir / 'auth_players_seen.json'))
    auth._reset_for_tests()
    if 'test_sheets_repo' not in str(request.node.fspath):
        from google_sheets_db import InvitesRepo, PlayersRepo
        monkeypatch.setattr(InvitesRepo, 'all', lambda self: [])
        monkeypatch.setattr(InvitesRepo, 'add', lambda self, *a, **k: None)
        monkeypatch.setattr(InvitesRepo, 'mark_used', lambda self, *a, **k: None)
        monkeypatch.setattr(InvitesRepo, 'unmark_used', lambda self, *a, **k: None)
        monkeypatch.setattr(PlayersRepo, 'set_pin', lambda self, *a, **k: None)
        monkeypatch.setattr(PlayersRepo, 'set_disabled', lambda self, *a, **k: None)
    yield
    auth._reset_for_tests()


@pytest.fixture(autouse=True)
def _journal_reads_no_real_history(monkeypatch, request):
    """Журнал событий нового интерфейса (0.3.0o) при первом обращении читает
    файл истории игрока. В тестах это был бы настоящий `history.jsonl` из папки
    проекта: число «новых» на экранах зависело бы от того, во что играл
    разработчик. По умолчанию – пусто и без запомненного с прошлого теста;
    тест журнала подменяет источник сам."""
    import history
    import web.main as wm

    # Фрагмент экрана «Журнал» читает лист истории: без подмены любой тест,
    # который перебирает экраны, скачивал бы настоящую таблицу (сеть, квота).
    # Ноль прочитанных строк = «таблица недоступна».
    if request.node.name != "test_v2_journal_reads_the_sheet_through_storage":
        monkeypatch.setattr(wm, "_journal_sheet_events", lambda: ([], 0))
    # Тест самого чтения файла подменяет не функцию, а путь к файлу.
    if request.node.name != "test_v2_journal_reads_the_players_own_history_file":
        monkeypatch.setattr(wm, "_journal_local_events", lambda: [])
    wm._journal_cache.clear()
    history._recent.clear()
    yield
    wm._journal_cache.clear()
    history._recent.clear()


@pytest.fixture(autouse=True)
def _reset_sheets_quota_between_tests():
    """0.3.0p — счётчик запросов, пауза после 429 и пометки «сохранение не дошло
    до таблицы» живут в памяти процесса: без сброса один тест влиял бы на другой."""
    import persistence
    import sheets_quota
    sheets_quota.reset()
    persistence._unsynced_players.clear()
    yield
    sheets_quota.reset()
    persistence._unsynced_players.clear()

