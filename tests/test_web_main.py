"""Тесты FastAPI скелета и dashboard (задачи 4.48.0 + 4.48.1 + 4.54.0).

Используется ``fastapi.testclient.TestClient`` — он автоматически вызывает
lifespan на входе/выходе из контекста. Перед TestClient мы инициализируем
``game.state`` через ``init_game_state(GameState.default_new_game())``;
повторный вызов в lifespan — no-op (idempotent), Sheets не дёргается.

Auto-fixture ``patch_sheets_load`` мокает ``GameStateRepo.load`` для всех
тестов в этом файле — чтобы `GET /` (который через 4.54.0 делает reload)
не ходил в реальный Sheets.
"""

import re
import time
from pathlib import Path
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from characteristics import game, init_game_state
from state import GameState
from web import sync as web_sync
from web.main import VERSION, app


@pytest.fixture(autouse=True)
def patch_sheets_load(monkeypatch):
    """Мокает GameStateRepo.load/save, StepsLogRepo.for_day и save_characteristic
    — чтобы тесты не ходили в реальный Sheets и не писали JSON/CSV на диск во
    время reload + max-merge (4.15) и mutating endpoint'ов (4.48.5+). Тесты,
    которые хотят assert call count или симулировать ошибку, переопределяют
    patch внутри тела теста."""
    from google_sheets_db import GameStateRepo, StepsLogRepo

    def fake_load(self):
        return game.state.to_dict() if game.state is not None else {}

    def fake_save(self, data, user_id=None):
        return None

    def fake_for_day(self, date_str, user_id=None):
        return []  # пустой лог = max-merge no-op

    monkeypatch.setattr(GameStateRepo, "load", fake_load)
    monkeypatch.setattr(GameStateRepo, "save", fake_save)
    # 4.54.2 — load_meta для save_safe (optimistic concurrency). Возвращаем
    # 0.0 чтобы pre-check всегда проходил (state.last_modified default 0.0).
    monkeypatch.setattr(GameStateRepo, "load_meta", lambda self: 0.0)
    monkeypatch.setattr(StepsLogRepo, "for_day", fake_for_day)
    # 4.54.4 — save_characteristic теперь возвращает "OK"/"STALE" и сам делает
    # Sheets через save_safe. Мокаем её через GameStateRepo.save_safe (а не
    # save напрямую) — это позволяет тестам 4.54.6 переопределять save_safe
    # для симуляции STALE и видеть полный flow STALE-обработки.
    # save_safe сам внутри вызывает self.save() на OK — поэтому tracking через
    # saved_to_sheets (которые мокают `save`) продолжает работать.
    def fake_save_characteristic():
        if game.state is None:
            return "OK"
        try:
            status = GameStateRepo().save_safe(
                game.state.to_dict(),
                expected_last_modified=game.state.last_modified,
            )
        except Exception as e:  # noqa: BLE001
            print(f"[save] Sheets sync failed (CSV-only fallback): {e}")
            return "OK"
        if status == "OK":
            game.state.take_snapshot()
        return status
    # 1.3.3 (0.2.4y): save_characteristic жив в persistence.py + locally
    # импортируется во многих модулях. Патчим все local refs т.к. они
    # импортированы через `from persistence import save_characteristic`.
    import persistence as _pers
    import work as _wm
    monkeypatch.setattr(_pers, "save_characteristic", fake_save_characteristic)
    monkeypatch.setattr(_wm, "save_characteristic", fake_save_characteristic)
    # И в web.sync (persist_state_to_cloud зовёт save_characteristic локально —
    # после переноса helper'а из web/main.py в web/sync.py в 0.2.1b).
    import web.sync as _wsync_mod
    monkeypatch.setattr(_wsync_mod, "save_characteristic", fake_save_characteristic)
    # И в gym (finalizer skill_training_check_done зовёт save_characteristic).
    import gym as _gym
    monkeypatch.setattr(_gym, "save_characteristic", fake_save_characteristic)
    # Сброс кэша last_reload между тестами — чтобы badge от предыдущих
    # тестов не протекал в текущий.
    web_sync._reset_for_tests()


@pytest.fixture(autouse=True)
def _empty_v2_img_dir(tmp_path_factory, monkeypatch):
    """Тесты не зависят от того, какие картинки нарисованы (0.2.9a): по умолчанию
    папка картинок нового интерфейса пуста → в разметке эмодзи-заглушки. Тест,
    которому нужны картинки, кладёт их в свою папку и подменяет `_V2_IMG_DIR`."""
    import web.main as _wm
    monkeypatch.setattr(_wm, "_V2_IMG_DIR", tmp_path_factory.mktemp("v2img"))


def _setup_state(state=None):
    """Сбросить container и заполнить дефолтным state — так lifespan не пойдёт в Sheets.

    По умолчанию выставляет `date_last_enter` на сегодня — чтобы тесты,
    которые не про rollover, не ловили его в _dashboard_context /
    _apply_new_steps / try_reload_state. Тесты rollover'а явно перезаписывают
    эту дату на прошлую."""
    if state is None:
        state = GameState.default_new_game()
    if state.date_last_enter == '':
        state.date_last_enter = str(datetime.now().date())
    game.state = None
    init_game_state(state)


# ----- /healthz -----

def test_healthz_returns_ok_status():
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["state_loaded"] is True
    assert body["version"] == VERSION


def test_lifespan_initializes_state_idempotent():
    """Если state уже стоит до TestClient — lifespan не пересоздаёт его."""
    _setup_state()
    pre_state = game.state
    with TestClient(app):
        assert game.state is pre_state


def test_unknown_route_returns_404():
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/this-does-not-exist")
    assert response.status_code == 404


# ----- GET / (dashboard) -----

# ----- 4.2 (0.2.5e): «Пока тебя не было» banner -----

def test_away_report_banner_renders_when_startup_report_set():
    """state.startup_report non-empty → banner появляется в HTML."""
    import time as time_mod
    state = GameState.default_new_game()
    state.startup_report = [
        {'type': 'work_done',
         'payload': {'vacancy': 'watchman', 'hours': 4, 'salary': 40.0}},
        {'type': 'level_up', 'payload': {'from_level': 9, 'to_level': 10}},
    ]
    state.startup_report_since_ts = time_mod.time() - 3600  # 1 час назад
    _setup_state(state)

    with TestClient(app) as client:
        response = client.get("/classic")
    body = response.text
    assert 'Пока тебя не было' in body
    assert 'away-report' in body
    assert 'Watchman' in body
    assert 'Level up' in body
    assert '1 ч' in body  # elapsed_label


def test_away_report_banner_absent_when_empty():
    """Без events → banner не рендерится."""
    state = GameState.default_new_game()
    state.startup_report = []
    _setup_state(state)

    with TestClient(app) as client:
        response = client.get("/classic")
    body = response.text
    assert 'away-report' not in body
    assert 'Пока тебя не было' not in body


def test_away_report_cleared_after_render():
    """После первого рендера state.startup_report очищается — следующий
    F5 не покажет banner повторно."""
    import time as time_mod
    state = GameState.default_new_game()
    state.startup_report = [
        {'type': 'work_done',
         'payload': {'vacancy': 'watchman', 'hours': 1, 'salary': 2.0}},
    ]
    state.startup_report_since_ts = time_mod.time() - 60
    _setup_state(state)

    with TestClient(app) as client:
        first = client.get("/classic")
        second = client.get("/classic")

    assert 'Пока тебя не было' in first.text
    assert 'Пока тебя не было' not in second.text
    assert game.state.startup_report == []


def test_dashboard_returns_html():
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/classic")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    body = response.text
    assert "2Walks" in body
    assert VERSION in body


def test_dashboard_contains_main_sections():
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/classic")
    body = response.text
    assert "Stats" in body
    assert "Steps" in body
    assert "Energy" in body
    assert "Money" in body
    assert "Инвентарь" in body
    assert "Экипировка" in body


# ----- 4.48.5.2 (0.2.5b): navigation overlay (F5 / pull-to-refresh feedback) -----

def test_dashboard_has_navigation_overlay_handler():
    """beforeunload handler устанавливает body.navigating + меняет overlay text
    в зависимости от дня (localStorage.lastSeenDate vs today)."""
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/classic")
    body = response.text
    # beforeunload handler в JS.
    assert 'beforeunload' in body
    # localStorage сравнение для day-specific message.
    assert 'lastSeenDate' in body
    # День-specific текст.
    assert '🌅 Новый день – обновляем счётчики' in body
    # Fallback text для обычного F5.
    assert 'Загрузка...' in body
    # DOMContentLoaded handler обновляет lastSeenDate.
    assert "localStorage.setItem(\"lastSeenDate\"" in body


def test_dashboard_has_double_submit_guard():
    """6.22 — ПРОВЕРКА НАЛИЧИЯ, не поведения: JS здесь не исполняется (в
    проекте нет JS-раннера). Поведение guard'а проверялось вручную в Chrome
    (см. changelog 0.2.7m). Тест ловит случайное удаление guard'а и возврат
    инертного `hx-disabled-elt="this"` на <form> в шаблоны."""
    from pathlib import Path
    _setup_state()
    with TestClient(app) as client:
        body = client.get("/classic").text
    assert 'let mutationInFlight = false;' in body
    assert 'function releaseMutationGuard()' in body
    assert 'function ownsMutationGuard(e)' in body
    assert 'body.mutation-in-flight #save-overlay' in body
    # Шаблоны целиком (а не один рендер — в нём видны не все условные ветки).
    templates = Path(__file__).resolve().parent.parent / 'web' / 'templates'
    for name in ('_status_fragment.html',):
        assert 'hx-disabled-elt="this"' not in (templates / name).read_text(encoding='utf-8')


def test_dashboard_has_navigating_overlay_css_rule():
    """body.navigating триггерит overlay (instant, без 150ms delay)."""
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/classic")
    body = response.text
    # CSS правило для navigation.
    assert 'body.navigating #save-overlay' in body
    # Overlay element с id text.
    assert 'id="save-overlay-text"' in body


# ----- 4.48.5.5: async-reload shell (мгновенный GET / + GET /reload) -----

def test_dashboard_shell_has_async_reload_trigger():
    """GET / рендерит body.reloading + невидимый hx-trigger='load' на /reload
    (страница сама подтягивает свежие данные после мгновенного рендера)."""
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/classic")
    body = response.text
    assert 'hx-get="/reload' in body
    assert 'hx-trigger="load"' in body
    assert 'class="reloading"' in body
    # CSS-правило overlay на загрузке.
    assert 'body.reloading #save-overlay' in body


def test_dashboard_overlay_text_new_day(monkeypatch):
    """pending_rollover (date_last_enter != сегодня) → серверный текст спиннера
    про новый день."""
    state = GameState.default_new_game()
    state.date_last_enter = '2020-01-01'  # заведомо не сегодня
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/classic")
    assert 'Начался новый день' in response.text


def test_dashboard_overlay_text_same_day():
    """Тот же день → нейтральный текст «Синхронизирую данные», без «новый день»
    в overlay-span (beforeunload-JS строка про новый день — отдельная, остаётся)."""
    from datetime import datetime as _dt
    state = GameState.default_new_game()
    state.date_last_enter = str(_dt.now().date())
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/classic")
    body = response.text
    assert 'Синхронизирую данные' in body
    # Серверный overlay-span НЕ содержит «Начался новый день» в этот день.
    assert 'Начался новый день' not in body


def test_dashboard_does_not_have_htmx_polling_on_status_bar():
    """HTMX polling намеренно отключён в 0.2.0j — цифры обновляются только при
    F5 / submit формы. Таймеры активных сессий двигаются JS на клиенте.
    Endpoint GET /status оставлен для будущего использования (4.54.0.1)."""
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/classic")
    body = response.text
    # Извлекаем wrapper #status-bar и проверяем что у него нет HTMX-атрибутов
    # для авто-полинга.
    import re
    match = re.search(r'<div id="status-bar"([^>]*)>', body)
    assert match, '#status-bar wrapper not found'
    attrs = match.group(1)
    assert 'hx-get' not in attrs
    assert 'hx-trigger' not in attrs


def test_dashboard_loads_pico_and_htmx_cdn():
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/classic")
    body = response.text
    assert "@picocss/pico" in body
    assert "htmx.org" in body


def test_dashboard_format_remaining_js_constants_match_python():
    """0.2.1i / задача 2.10: JS `formatRemaining` использует те же константы
    что Python `format_timedelta` (365 дней год, 30 дней месяц, 7 дней неделя)
    и те же суффиксы (г / мес / нед / д). Если конста разойдутся, CLI и web
    покажут разные значения для одного и того же state."""
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/classic")
    body = response.text
    # Константы должны быть в JS-коде.
    assert "_SEC_YEAR = 365 * 24 * 3600" in body
    assert "_SEC_MONTH = 30 * 24 * 3600" in body
    assert "_SEC_WEEK = 7 * 24 * 3600" in body
    assert "_SEC_DAY = 24 * 3600" in body
    # Суффиксы (внутри template-литералов). С 0.2.6 — с пробелом «N ед».
    assert "${y} г" in body
    assert "${mo} мес" in body
    assert "${w} нед" in body
    assert "${d} д" in body


def test_dashboard_shows_location_icon_and_name():
    state = GameState.default_new_game()
    state.loc = "gym"
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/classic")
    body = response.text
    # Icon + capitalized location name.
    assert "🏋" in body  # gym icon (без variation selector U+FE0F — Pico может не отрендерить совсем точно)
    assert "Gym" in body


def _stats_section(body: str) -> str:
    return body.split('<section id="stats">')[1].split('</section>')[0]


def _bonuses_section(body: str) -> str:
    return body.split('<section id="bonuses">')[1].split('</section>')[0]


def test_stats_level_progress_100_at_cap():
    """6.25 — web Stats на максимальном уровне (30 с 0.2.7k): «30 (100.00 %)»
    и полный <progress>, а не 0.00 %."""
    state = GameState.default_new_game()
    state.steps.total_used = 27_000_000
    state.char_level.level = 30
    _setup_state(state)
    with TestClient(app) as client:
        stats = _stats_section(client.get("/status").text)
    assert '30 <small>(100.00 %)</small>' in stats
    assert '<progress value="100.0" max="100">' in stats


def test_stats_level_12_shows_progress_to_13():
    """4.64 — после расширения уровней 12-й больше не кэп: Stats показывает
    реальный прогресс к 13-му."""
    state = GameState.default_new_game()
    state.steps.total_used = 2_900_000
    state.char_level.level = 12
    _setup_state(state)
    with TestClient(app) as client:
        stats = _stats_section(client.get("/status").text)
    assert '12 <small>(71.70 %)</small>' in stats


def test_stats_level_progress_never_above_100_in_shell_render():
    """6.27.3 — shell GET / (defer_sync, без update_level): уровень отстаёт
    от XP → прогресс зажат в 100 %, а не «400 %»."""
    state = GameState.default_new_game()
    state.steps.total_used = 50_000      # по XP — уровень 3
    state.char_level.level = 0
    _setup_state(state)
    with TestClient(app) as client:
        stats = _stats_section(client.get("/classic").text)
    assert '0 <small>(100.00 %)</small>' in stats


def test_stats_streak_row_compact_when_streak_active():
    """4.68.1 — Stats: компактная строка «🔥 Streak: N day(s)» после Level,
    без деталей; детали (до бонуса) — в «📈 Бонусы»."""
    state = GameState.default_new_game()
    state.steps.today = 8000
    state.steps.daily_bonus = 2
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    stats = _stats_section(body)
    assert '🔥 Streak' in stats
    assert '2 day(s)' in stats
    assert 'до бонуса' not in stats  # деталей в Stats нет
    bonuses = _bonuses_section(body)
    assert '🔥' in bonuses
    assert 'до бонуса 2,000 шагов' in bonuses


def test_stats_streak_row_hidden_when_no_streak():
    """4.68.1 — стрик 0: строки в Stats нет вообще, детали в Бонусах есть."""
    state = GameState.default_new_game()
    state.steps.today = 5000
    state.steps.daily_bonus = 0
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    stats = _stats_section(body)
    assert '🔥 Streak' not in stats
    bonuses = _bonuses_section(body)
    assert 'до бонуса 5,000 шагов' in bonuses


def test_stats_streak_active_after_threshold():
    """4.68.1 — 10k пройдено: Stats показывает effective (live +1) компактно,
    Бонусы — ✓ и размер бонуса."""
    state = GameState.default_new_game()
    state.steps.today = 10500
    state.steps.daily_bonus = 2
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    stats = _stats_section(body)
    assert '🔥 Streak' in stats
    assert '3 day(s)' in stats
    bonuses = _bonuses_section(body)
    assert '3 дн ✓' in bonuses
    assert '+3% 🏃' in bonuses


# ----- GET /status (HTMX fragment) -----

def test_status_fragment_returns_html_without_full_page_wrapper():
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/status")
    assert response.status_code == 200
    body = response.text
    # Это fragment — не должно быть <html>/<body> обёрток.
    assert "<html" not in body.lower()
    assert "<body" not in body.lower()
    # Но содержание секций есть.
    assert "Stats" in body
    assert "Инвентарь" in body


def test_status_fragment_contains_core_stats():
    state = GameState.default_new_game()
    state.steps.today = 5000
    state.steps.used = 500  # → can_use = 5000 - 500 + 0 (нет бонусов в default) = 4500
    state.energy = 30
    state.money = 250
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # save_game_date_last_enter в _dashboard_context всегда пересчитывает
    # can_use = today - used + bonuses; для default state бонусы = 0 → 4500.
    assert "4,500" in body
    assert "30" in body
    assert "250" in body


# ----- Active sessions -----

def test_active_training_renders_with_data_end_ts():
    state = GameState.default_new_game()
    state.training.active = True
    state.training.skill_name = "stamina"
    # End в будущем — skill_training_check_done не должен финализировать.
    state.training.time_end = datetime.now() + timedelta(minutes=10)
    state.training.timestamp = (datetime.now() - timedelta(minutes=2)).timestamp()
    state.gym.stamina = 4
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert "Тренировка" in body
    assert "Stamina" in body
    assert "data-end-ts=" in body
    # Целевой уровень: 4 + 1 = 5
    assert "уровень 5" in body


def test_active_work_renders_with_data_end_ts():
    state = GameState.default_new_game()
    state.work.active = True
    state.work.work_type = "factory"
    state.work.salary = 5
    state.work.hours = 4
    # end в будущем — work_check_done не должна закрывать смену.
    state.work.end = datetime.now() + timedelta(hours=1)
    state.work.start = datetime.now() - timedelta(hours=1)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert "Работа" in body
    assert "Factory" in body
    # После 0.2.4a (4.23) — earnings_boost обёртка + format_money: "20.00 $".
    # earnings_boost=0 (default) → effective_salary = base = 5, total = 5*4 = 20.00.
    assert "20.00 $" in body
    assert "data-end-ts=" in body


def test_active_adventure_in_progress_shows_timer():
    state = GameState.default_new_game()
    state.adventure.active = True
    state.adventure.name = "walk_easy"
    # end_ts в будущем — приключение ещё идёт
    state.adventure.end_ts = datetime.now().timestamp() + 600
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert "Walk_Easy" in body
    assert "data-end-ts=" in body
    assert "Adventure finished" not in body


def test_work_session_detail_modal_rendered():
    """4.x — у активной Work-сессии (start+end) рендерится session-модалка с
    деталями: прошло (live), ставка/час, итог, часы + кликабельный триггер."""
    state = GameState.default_new_game()
    state.work.active = True
    state.work.work_type = "watchman"
    state.work.salary = 8
    state.work.hours = 4
    state.work.start = datetime.now() - timedelta(hours=1)
    state.work.end = datetime.now() + timedelta(hours=3)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    # Триггер на блоке сессии.
    assert 'data-open-session-modal="modal-work-session"' in body
    # Модалка с деталями.
    assert 'id="modal-work-session"' in body
    assert 'data-elapsed-start-ts=' in body  # «Прошло» live
    assert 'data-abs-ts=' in body            # Начато / Завершится
    assert 'Прошло' in body
    assert 'Ставка/час' in body
    assert 'Время в смене' in body


def test_session_modal_js_present():
    """JS: open/close session-модалки + tick «прошло»/abs-ts в dashboard."""
    _setup_state()
    with TestClient(app) as client:
        body = client.get("/classic").text
    assert 'data-open-session-modal' in body
    assert 'data-elapsed-start-ts' in body
    assert 'data-abs-ts' in body


def test_finished_adventure_auto_finalizes_on_render():
    """4.48.3 — end_ts < now → render авто-финализирует приключение (active=False).
    Старого «Adventure finished / claim drop in CLI» сообщения больше нет —
    drop_notification banner (если был дроп) заменяет необходимость claim'а."""
    state = GameState.default_new_game()
    state.adventure.active = True
    state.adventure.name = "walk_15k"
    state.adventure.end_ts = datetime.now().timestamp() - 60  # 1 минуту назад
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # State финализирован — adventure inactive.
    assert state.adventure.active is False
    # Старое сообщение «claim drop in CLI» убрано.
    assert "claim drop" not in body
    # Active session timer не показывается (нечему).
    assert "data-end-ts=" not in body


def test_no_active_sessions_section_omitted():
    """Если все сессии неактивны — секция 'Активные сессии' не рендерится."""
    state = GameState.default_new_game()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert "Активные сессии" not in body


# ----- Inventory / Equipment -----

def test_empty_inventory_shows_placeholder():
    state = GameState.default_new_game()
    state.inventory = []
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert "пусто" in body


def test_inventory_renders_items():
    state = GameState.default_new_game()
    state.inventory = [
        {
            'item_name': ['ring'],
            'item_type': ['ring'],
            'grade': ['s-grade'],
            'characteristic': ['luck'],
            'bonus': [4],
            'quality': [85.5],
            'price': [171],
        }
    ]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert "Ring" in body
    # 22.05.2026 — Inventory тоже использует grade_short: 's-grade' → 'S'.
    assert "<em>S</em>" in body
    assert "+4" in body
    assert "Luck" in body
    # 4.48.6 — price теперь через format_money (с trader skill applied).
    # Trader skill=0 (default) → sell_price=171.0 → "171.00 $".
    assert "171.00 $" in body


def test_equipment_empty_slot_shows_placeholder():
    state = GameState.default_new_game()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Несколько слотов пустые — все выводятся
    assert "Голова" in body
    assert "Ступни" in body
    # И содержат маркер пустоты в равном кол-ве (7 слотов = 7 placeholder'ов).
    assert body.count("– пусто –") >= 7  # +1 если inventory тоже пуст


def test_equipment_filled_slot_shows_item_details():
    state = GameState.default_new_game()
    state.equipment.head = {
        'item_name': ['helmet'],
        'item_type': ['helmet'],
        'grade': ['a-grade'],
        'characteristic': ['stamina'],
        'bonus': [3],
        'quality': [88.0],
        'price': [132],
    }
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert "Helmet" in body
    # 22.05.2026 — grade shows as short form 'A' (через grade_short helper),
    # не как 'a-grade'. Mobile-friendly UI.
    assert "<em>A</em>" in body
    assert "+3" in body
    assert "Stamina" in body


def test_grade_short_helper_all_grades():
    """22.05.2026 — grade_short converts 'c-grade'/'b-grade'/.../'s+grade' → 'C'/'B'/.../'S+'."""
    from web.main import grade_short
    assert grade_short('c-grade') == 'C'
    assert grade_short('b-grade') == 'B'
    assert grade_short('a-grade') == 'A'
    assert grade_short('s-grade') == 'S'
    assert grade_short('s+grade') == 'S+'
    # Edge cases.
    assert grade_short(None) == '?'
    assert grade_short('') == '?'
    # Fallback на upper для unknown grade.
    assert grade_short('mythic') == 'MYTHIC'


def test_inventory_uses_column_layout_and_inv_buttons_wrapper():
    """22.05.2026 — Inventory rows используют .inv-buttons wrapper (stack-layout
    для mobile) + grade_short. CSS селектор `#inventory .item-row` применяет
    column flex + line separator."""
    state = GameState.default_new_game()
    state.inventory = [{
        'item_name': ['Helmet'], 'item_type': ['helmet'], 'grade': ['a-grade'],
        'characteristic': ['energy_max'], 'bonus': [3], 'quality': [97.8], 'price': [146],
    }]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/classic")
    body = response.text
    # Inventory section + кнопки в .inv-buttons wrapper.
    assert 'id="inventory"' in body
    assert 'class="inv-buttons"' in body
    # grade short в inventory.
    assert '<em>A</em>' in body
    # CSS правила в head.
    assert '#inventory .item-row' in body
    assert '#inventory .inv-buttons' in body


def test_equipment_s_plus_grade_shows_as_short_form():
    """22.05.2026 — s+grade в equipment отображается как 'S+', не 's+grade'."""
    state = GameState.default_new_game()
    state.equipment.head = {
        'item_name': ['Helmet'],
        'item_type': ['helmet'],
        'grade': ['s+grade'],
        'characteristic': ['stamina'],
        'bonus': [5],
        'quality': [75.6],
        'price': [378],
    }
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert "<em>S+</em>" in body
    assert "s+grade" not in body  # старый формат не должен остаться


# ----- Progress bars (active sessions) -----

def test_active_work_renders_progress_bar_without_percent():
    """Work — таймер до конца смены + прогресс-бар (вернулся в 0.2.1v по запросу
    пользователя). Без % текста — только сам бар."""
    state = GameState.default_new_game()
    state.work.active = True
    state.work.work_type = "factory"
    state.work.salary = 5
    state.work.hours = 4
    state.work.start = datetime.now() - timedelta(hours=1)
    state.work.end = datetime.now() + timedelta(hours=1)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Таймер на месте.
    assert "data-end-ts=" in body
    # Прогресс-бар Work присутствует (training/adventure не активны — это
    # единственный <progress> в active sessions).
    assert "data-progress-start-ts=" in body
    assert "<progress" in body
    # Подписи "% Завершено" нет — work без процентного текста, в отличие от
    # training/adventure.
    assert "Завершено" not in body


def test_active_training_renders_progress_bar():
    state = GameState.default_new_game()
    state.training.active = True
    state.training.skill_name = "stamina"
    state.training.timestamp = (datetime.now() - timedelta(minutes=5)).timestamp()
    state.training.time_end = datetime.now() + timedelta(minutes=5)
    state.gym.stamina = 4
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert "<progress" in body
    # ~50% прогресса.
    import re
    match = re.search(r'<progress[^>]*data-progress-start-ts[^>]*value="([0-9]+\.[0-9]+)"', body)
    assert match
    pct = float(match.group(1))
    assert 30 <= pct <= 70


def test_active_adventure_renders_progress_bar():
    state = GameState.default_new_game()
    state.adventure.active = True
    state.adventure.name = "walk_easy"
    state.adventure.start_ts = (datetime.now() - timedelta(minutes=5)).timestamp()
    state.adventure.end_ts = (datetime.now() + timedelta(minutes=5)).timestamp()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert "<progress" in body
    assert "data-progress-start-ts=" in body
    # Не помечено как finished, прогресс ~50%.
    assert "✓ Завершено" not in body
    import re
    match = re.search(r'<progress[^>]*data-progress-start-ts[^>]*value="([0-9]+\.[0-9]+)"', body)
    assert match
    pct = float(match.group(1))
    assert 30 <= pct <= 70


def test_finished_work_auto_finalized_in_dashboard_context():
    """Work с end в прошлом → auto-finalize в _dashboard_context: зарплата
    зачислена, work очищен, прогресс-бар работы НЕ рендерится. См. также
    test_dashboard_auto_finalizes_expired_work_session ниже."""
    state = GameState.default_new_game()
    state.work.active = True
    state.work.work_type = "factory"
    state.work.salary = 5
    state.work.hours = 4
    state.work.start = datetime.now() - timedelta(hours=2)
    state.work.end = datetime.now() - timedelta(seconds=1)
    pre_money = state.money
    _setup_state(state)

    with TestClient(app) as client:
        response = client.get("/status")

    body = response.text
    # Зарплата зачислена.
    assert state.money == pre_money + 20  # 5 * 4
    # Work очищен — нет завершённого progress bar.
    assert state.work.active is False
    assert "✓ Завершено" not in body


def test_finished_adventure_finalized_no_progress_bar_remains():
    """4.48.3 — Adventure с end в прошлом → авто-финализация → progress bar
    исчезает (active=False, ветка active-sessions не рендерится). Старого
    `value="100.00"` / «✓ Завершено» / «claim drop» сообщений больше нет."""
    state = GameState.default_new_game()
    state.adventure.active = True
    state.adventure.name = "walk_easy"
    state.adventure.start_ts = (datetime.now() - timedelta(hours=1)).timestamp()
    state.adventure.end_ts = (datetime.now() - timedelta(seconds=1)).timestamp()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # State финализирован.
    assert state.adventure.active is False
    # Старые маркеры финализации убраны (заменены drop_notification banner'ом
    # либо тихим финализом если не было дропа).
    assert "claim drop" not in body
    assert "Adventure finished" not in body


def test_no_active_session_renders_no_progress_bars():
    state = GameState.default_new_game()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Прогресс-бары секции "Активные сессии" не рендерятся (Level прогресс — только обычный прогресс-бар).
    assert "data-progress-start-ts=" not in body


# ----- Sync (task 4.54.0) -----

def test_get_reload_triggers_sheets_reload(monkeypatch):
    """GET /reload (async-reload, 4.48.5.5) дёргает GameStateRepo.load() — свежие
    данные из Sheets. GET / больше НЕ ходит в Sheets (мгновенный shell-рендер),
    тяжёлый sync делегирован /reload."""
    from google_sheets_db import GameStateRepo
    calls = []

    def counting_load(self):
        calls.append(1)
        return game.state.to_dict() if game.state else {}

    monkeypatch.setattr(GameStateRepo, "load", counting_load)
    _setup_state()

    with TestClient(app) as client:
        client.get("/reload")

    assert len(calls) == 1


def test_get_root_does_not_trigger_sheets_reload(monkeypatch):
    """GET / (shell) НЕ ходит в Sheets — defer_sync read-only рендер из памяти."""
    from google_sheets_db import GameStateRepo
    calls = []

    def counting_load(self):
        calls.append(1)
        return game.state.to_dict() if game.state else {}

    monkeypatch.setattr(GameStateRepo, "load", counting_load)
    _setup_state()

    with TestClient(app) as client:
        client.get("/classic")

    assert calls == []


def test_get_status_does_not_trigger_sheets_reload(monkeypatch):
    """GET /status (HTMX-полинг) — НЕ дёргает Sheets, рендерит из памяти."""
    from google_sheets_db import GameStateRepo
    calls = []

    def counting_load(self):
        calls.append(1)
        return game.state.to_dict() if game.state else {}

    monkeypatch.setattr(GameStateRepo, "load", counting_load)
    _setup_state()

    with TestClient(app) as client:
        client.get("/status")

    assert calls == []


def test_reload_with_sheets_error_returns_200_and_shows_badge(monkeypatch):
    """Сетевая ошибка во время GET /reload — 200 + кэшированный state + badge
    (badge живёт во фрагменте, приходит со swap'ом). 4.48.5.5."""
    from google_sheets_db import GameStateRepo

    def failing_load(self):
        raise RuntimeError("Network down")

    monkeypatch.setattr(GameStateRepo, "load", failing_load)
    _setup_state()

    with TestClient(app) as client:
        response = client.get("/reload")

    assert response.status_code == 200
    body = response.text
    assert "Cloud sync failed" in body
    assert "Network down" in body
    # state остался кэшированным — основной контент рендерится.
    assert "Stats" in body


def test_reload_no_badge_when_reload_succeeds():
    """Успешный reload — badge не показывается во фрагменте."""
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/reload")
    body = response.text
    assert "Cloud sync failed" not in body


def test_status_fragment_does_not_show_reload_badge():
    """Badge показывается только в полной странице (dashboard), не в HTMX-фрагменте."""
    _setup_state()
    with TestClient(app) as client:
        # Сначала вызвать reload, чтобы last_reload был заполнен (даже успешный).
        client.get("/classic")
        response = client.get("/status")
    # Fragment не содержит badge даже после reload.
    assert "Cloud sync failed" not in response.text


def test_dashboard_no_polling_intervals_present():
    """Полная защита от регрессии: ни 15s, ни 60s polling интервалов на
    странице (HTMX-полинг отключён в 0.2.0j)."""
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/classic")
    body = response.text
    assert 'hx-trigger="every 15s"' not in body
    assert 'hx-trigger="every 60s"' not in body
    # Любой "every Ns" pattern.
    import re
    assert not re.search(r'hx-trigger="every \d+s"', body)


# ----- Steps input (task 4.48.2) -----

def test_api_steps_valid_value_applies_and_logs(monkeypatch):
    from google_sheets_db import StepsLogRepo
    appended = []
    monkeypatch.setattr(StepsLogRepo, "append",
                        lambda self, ts, steps, source, user_id="alex":
                        appended.append((ts, steps, source)))

    state = GameState.default_new_game()
    state.steps.today = 1000
    state.steps.used = 200
    _setup_state(state)

    with TestClient(app) as client:
        response = client.post("/api/steps", json={"steps": 5000})

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["applied"] is True
    assert body["steps_today"] == 5000
    assert state.steps.today == 5000
    # can_use = today - used + bonuses; bonuses = 0 для default state.
    assert state.steps.can_use == 5000 - 200
    assert len(appended) == 1
    assert appended[0][1] == 5000
    assert appended[0][2] == "web"


def test_api_steps_below_today_is_rejected_no_log(monkeypatch):
    from google_sheets_db import StepsLogRepo
    appended = []
    monkeypatch.setattr(StepsLogRepo, "append",
                        lambda self, ts, steps, source, user_id="alex":
                        appended.append((ts, steps, source)))

    state = GameState.default_new_game()
    state.steps.today = 5000
    _setup_state(state)

    with TestClient(app) as client:
        response = client.post("/api/steps", json={"steps": 4000})

    assert response.status_code == 422
    body = response.json()
    assert body["applied"] is False
    assert "должно быть больше" in body["error"]
    assert state.steps.today == 5000  # state не изменён
    assert appended == []  # log не вызван


def test_api_steps_equal_to_today_is_rejected():
    state = GameState.default_new_game()
    state.steps.today = 5000
    _setup_state(state)

    with TestClient(app) as client:
        response = client.post("/api/steps", json={"steps": 5000})

    assert response.status_code == 422
    assert state.steps.today == 5000


def test_api_steps_negative_value_rejected_by_pydantic():
    _setup_state()
    with TestClient(app) as client:
        response = client.post("/api/steps", json={"steps": -1})
    assert response.status_code == 422


def test_api_steps_non_int_rejected():
    _setup_state()
    with TestClient(app) as client:
        response = client.post("/api/steps", json={"steps": "hello"})
    assert response.status_code == 422


def test_api_steps_sheets_error_returns_503_state_unchanged(monkeypatch):
    from google_sheets_db import StepsLogRepo
    def failing_append(self, ts, steps, source, user_id="alex"):
        raise RuntimeError("Network down")
    monkeypatch.setattr(StepsLogRepo, "append", failing_append)

    state = GameState.default_new_game()
    state.steps.today = 1000
    _setup_state(state)

    with TestClient(app) as client:
        response = client.post("/api/steps", json={"steps": 5000})

    assert response.status_code == 503
    body = response.json()
    assert body["ok"] is False
    assert "Sheets unavailable" in body["error"]
    assert state.steps.today == 1000  # state НЕ изменён при Sheets-ошибке


def test_api_steps_with_explicit_ts_and_source(monkeypatch):
    from google_sheets_db import StepsLogRepo
    appended = []
    monkeypatch.setattr(StepsLogRepo, "append",
                        lambda self, ts, steps, source, user_id="alex":
                        appended.append((ts, steps, source)))

    _setup_state()
    explicit_ts = time.time() - 1.5          # 6.9: ts должен быть сегодняшним
    with TestClient(app) as client:
        response = client.post("/api/steps", json={
            "steps": 7000,
            "ts": explicit_ts,
            "source": "auto",
        })

    assert response.status_code == 200
    assert appended[0] == (explicit_ts, 7000, "auto")


# ----- /web/steps (HTML form) -----

def test_web_steps_valid_returns_html_fragment_with_updated_value(monkeypatch):
    from google_sheets_db import StepsLogRepo
    monkeypatch.setattr(StepsLogRepo, "append",
                        lambda self, ts, steps, source, user_id="alex": None)

    state = GameState.default_new_game()
    state.steps.today = 1000
    state.steps.used = 0
    _setup_state(state)

    with TestClient(app) as client:
        response = client.post("/web/steps", data={"steps": "8500"})

    assert response.status_code == 200
    body = response.text
    # Fragment, не полная страница.
    assert "<html" not in body.lower()
    assert "Stats" in body
    # Новый steps.today применён → can_use = 8500 - 0 = 8500.
    assert "8,500" in body
    # Форма закрыта (не form-visible).
    assert 'class="form-visible"' not in body


def test_web_steps_invalid_value_keeps_form_open_with_error_message(monkeypatch):
    from google_sheets_db import StepsLogRepo
    appended = []
    monkeypatch.setattr(StepsLogRepo, "append",
                        lambda self, ts, steps, source, user_id="alex":
                        appended.append((ts, steps, source)))

    state = GameState.default_new_game()
    state.steps.today = 5000
    _setup_state(state)

    with TestClient(app) as client:
        response = client.post("/web/steps", data={"steps": "3000"})

    # Возвращаем 200 с ошибкой в теле — для HTMX swap.
    assert response.status_code == 200
    body = response.text
    assert "должно быть больше" in body
    # form-visible маркер есть.
    assert "form-visible" in body
    # Log не вызван.
    assert appended == []


def test_dashboard_includes_steps_form_with_min_attribute():
    state = GameState.default_new_game()
    state.steps.today = 1500
    _setup_state(state)

    with TestClient(app) as client:
        response = client.get("/classic")

    body = response.text
    # Форма + клиентская валидация min=today+1.
    assert 'name="steps"' in body
    assert 'min="1501"' in body
    assert 'hx-post="/web/steps"' in body
    # Кнопка Применить и Отмена.
    assert "Применить" in body
    assert "Отмена" in body


def test_dashboard_steps_form_hidden_by_default():
    """form-visible класс отсутствует на свежем dashboard'е."""
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/classic")
    body = response.text
    # Класс form-visible отсутствует — форма скрыта (CSS hide).
    assert 'class="form-visible"' not in body


def test_stats_block_whole_clickable_opens_steps_form():
    """4.48.2.2 — весь блок Stats кликабельный (data-toggle-steps + cursor на
    <article>), а не только строка Steps. Inner steps-clickable больше не несёт
    data-toggle-steps."""
    _setup_state()
    with TestClient(app) as client:
        body = client.get("/status").text
    assert 'data-toggle-steps' in body
    assert 'Кликни по блоку' in body  # title-подсказка на article Stats
    # Inner .steps-clickable без собственного toggle-атрибута.
    assert 'class="steps-clickable" data-toggle-steps' not in body


def test_dashboard_js_no_dangling_dismiss_reference():
    """Регрессия 27.05.2026: висячая ссылка на удалённую applyTriumphsBannerDismiss
    (4.62.7.6 убрал client-side dismiss) → ReferenceError обрывал весь <script>,
    ломая steps-toggle и navigation overlay. Guard: функция не упоминается, а
    steps-toggle JS присутствует."""
    _setup_state()
    with TestClient(app) as client:
        body = client.get("/classic").text
    assert 'applyTriumphsBannerDismiss' not in body  # ни ссылки, ни определения
    # Steps-toggle логика на месте (event delegation на #steps-section).
    assert 'getElementById("steps-section")' in body
    assert 'data-toggle-steps' in body


# ----- Section ordering -----

def test_equipment_section_appears_before_inventory():
    """Экипировка идёт раньше инвентаря на странице."""
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    eq_pos = body.find('id="equipment"')
    inv_pos = body.find('id="inventory"')
    assert eq_pos > 0 and inv_pos > 0
    assert eq_pos < inv_pos


# ----- Collapsible sections (0.2.0j follow-up) -----

def test_inventory_uses_details_element():
    """Инвентарь обёрнут в <details><summary>, по умолчанию свёрнут."""
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Внутри #inventory есть <details> и <summary>.
    inv_start = body.find('id="inventory"')
    inv_section = body[inv_start:inv_start + 2000]
    # После 0.2.4d (4.50.2) details может рендериться с пустым `open` атрибутом
    # ({% if pending_drop_view.active %}open{% endif %} → "<details >") когда
    # pending=None — поэтому regex на тег без open.
    import re
    assert re.search(r'<details\s*>', inv_section) is not None
    assert "<summary>" in inv_section
    # Свернут по умолчанию (нет open атрибута).
    assert "<details open" not in inv_section


def test_equipment_uses_details_element():
    """Экипировка обёрнута в <details><summary>, по умолчанию свёрнута."""
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    eq_start = body.find('id="equipment"')
    eq_section = body[eq_start:eq_start + 2000]
    assert "<details>" in eq_section
    assert "<summary>" in eq_section
    assert "<details open" not in eq_section


def test_inventory_summary_shows_count():
    """Summary инвентаря показывает счётчик (N/cap). cap = 10 (base) после 0.2.4b."""
    state = GameState.default_new_game()
    state.inventory = [
        {"item_name": ["x"], "item_type": ["ring"], "grade": ["a-grade"],
         "characteristic": ["luck"], "bonus": [3], "quality": [80.0], "price": [120]},
        {"item_name": ["y"], "item_type": ["helmet"], "grade": ["b-grade"],
         "characteristic": ["stamina"], "bonus": [2], "quality": [70.0], "price": [70]},
    ]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Summary содержит "(2/10)" сразу после "Инвентарь</strong>".
    assert "Инвентарь</strong> (2/10)" in body


def test_equipment_summary_shows_worn_count():
    """Summary экипировки показывает (N/8) — 8 слотов с 4.51 (+ Спина)."""
    state = GameState.default_new_game()
    state.equipment.head = {
        "item_name": ["helmet"], "item_type": ["helmet"], "grade": ["a-grade"],
        "characteristic": ["stamina"], "bonus": [3], "quality": [80.0], "price": [120],
    }
    state.equipment.neck = {
        "item_name": ["necklace"], "item_type": ["necklace"], "grade": ["b-grade"],
        "characteristic": ["luck"], "bonus": [2], "quality": [70.0], "price": [70],
    }
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # 2 надетых из 8 → "(2/8)" (8-й слот «Спина» добавлен в 4.51).
    assert "(2/8)" in body


def test_equipment_summary_shows_only_nonzero_bonuses():
    """Summary экипировки показывает только не-нулевые бонусы (stamina выше 0
    видно, energy_max/speed/luck с +0 — спрятаны)."""
    state = GameState.default_new_game()
    state.equipment.head = {
        "item_name": ["helmet"], "item_type": ["helmet"], "grade": ["a-grade"],
        "characteristic": ["stamina"], "bonus": [5], "quality": [80.0], "price": [120],
    }
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Найдём summary блока экипировки.
    eq_start = body.find('id="equipment"')
    summary_start = body.find("<summary>", eq_start)
    summary_end = body.find("</summary>", summary_start)
    summary = body[summary_start:summary_end]
    # stamina ненулевой → отображается с +5.
    assert "stamina +5" in summary
    # Остальные нулевые → скрыты.
    assert "energy_max" not in summary
    assert "speed" not in summary
    assert "luck" not in summary


def test_equipment_summary_no_bonuses_block_when_all_zero():
    """Если ни одного бонуса нет — <small> с "·" префиксом не рендерится в summary."""
    state = GameState.default_new_game()
    # Никакой экипировки → все 4 бонуса = 0.
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Найдём summary блока экипировки.
    eq_start = body.find('id="equipment"')
    summary_start = body.find("<summary>", eq_start)
    summary_end = body.find("</summary>", summary_start)
    summary = body[summary_start:summary_end]
    assert "stamina" not in summary
    assert "energy_max" not in summary
    assert "speed" not in summary
    assert "luck" not in summary
    assert "·" not in summary  # никаких разделителей не осталось


def test_equipment_summary_shows_multiple_nonzero_bonuses():
    """При нескольких ненулевых — все они показаны в summary."""
    state = GameState.default_new_game()
    state.equipment.head = {
        "item_name": ["helmet"], "item_type": ["helmet"], "grade": ["a-grade"],
        "characteristic": ["stamina"], "bonus": [3], "quality": [80.0], "price": [120],
    }
    state.equipment.neck = {
        "item_name": ["necklace"], "item_type": ["necklace"], "grade": ["a-grade"],
        "characteristic": ["luck"], "bonus": [4], "quality": [80.0], "price": [120],
    }
    state.equipment.foots = {
        "item_name": ["shoes"], "item_type": ["shoes"], "grade": ["b-grade"],
        "characteristic": ["speed_skill"], "bonus": [2], "quality": [70.0], "price": [70],
    }
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    eq_start = body.find('id="equipment"')
    summary_start = body.find("<summary>", eq_start)
    summary_end = body.find("</summary>", summary_start)
    summary = body[summary_start:summary_end]
    assert "stamina +3" in summary
    assert "luck +4" in summary
    assert "speed +2" in summary
    # energy_max нулевой → скрыт.
    assert "energy_max" not in summary


def test_bonuses_section_uses_details_collapsed_by_default():
    """Бонусы Steps + Energy перенесены в отдельный <details> блок, свёрнут."""
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    bon_start = body.find('id="bonuses"')
    assert bon_start > 0, "section id=bonuses missing"
    bon_section = body[bon_start:bon_start + 2000]
    assert "<details>" in bon_section
    assert "<summary>" in bon_section
    assert "<details open" not in bon_section


def test_bonuses_section_contains_steps_breakdown():
    state = GameState.default_new_game()
    state.steps.today = 10000
    state.gym.stamina = 5
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    bon_start = body.find('id="bonuses"')
    bon_section = body[bon_start:bon_start + 2000]
    # Внутри секции бонусов: stamina/equipment/daily/level + всего/percent.
    assert "stamina" in bon_section
    assert "equipment" in bon_section
    assert "daily" in bon_section
    assert "level" in bon_section
    assert "Всего:" in bon_section
    assert "%" in bon_section


def test_bonuses_section_contains_energy_breakdown():
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    bon_start = body.find('id="bonuses"')
    bon_section = body[bon_start:bon_start + 2000]
    # Energy block внутри секции бонусов.
    assert "🔋" in bon_section
    assert "Energy" in bon_section


def test_total_used_moved_into_bonuses_section():
    """`Total used: N шагов` перенесено из Stats в свёрнутый блок Бонусы."""
    state = GameState.default_new_game()
    state.steps.total_used = 123456
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Total used должен быть только внутри секции id="bonuses".
    bon_start = body.find('id="bonuses"')
    assert bon_start > 0
    bon_end = body.find('</section>', bon_start)
    bon_section = body[bon_start:bon_end]
    assert "Total used: 123,456" in bon_section
    # И НЕ должен быть ранее по странице (например, в Stats).
    pre_bonuses = body[:bon_start]
    assert "Total used:" not in pre_bonuses


def test_steps_section_no_longer_inline_bonus_line():
    """После переноса в <details> — старая строка 'Bonus 🏃: ...' удалена из стартового
    блока Steps в Stats."""
    state = GameState.default_new_game()
    state.steps.today = 5000
    state.gym.stamina = 5
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Inline-бонус "Bonus 🏃: stamina +X · equipment +Y..." больше не появляется
    # вне details. Внутри details строка ещё есть (там детали показаны).
    # Проверяем по уникальной фразе "Bonus 🏃" — она была в исходной inline-строке.
    assert "Bonus 🏃:" not in body


def test_energy_section_no_longer_inline_bonus_line():
    """После переноса в <details> — строка 'Equipment +X · daily +Y · level +Z'
    под Energy больше не отображается inline."""
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Извлекаем кусок между Energy stat-row и Money stat-row — там не должно
    # быть отдельной "Equipment +N · daily +M · level +K" строки.
    energy_pos = body.find("🔋")
    money_pos = body.find("💰")
    assert 0 < energy_pos < money_pos
    between = body[energy_pos:money_pos]
    # В этом куске нет полного шаблона строки бонусов (она перенесена в <details>).
    import re
    assert not re.search(r"Equipment\s*\+\d+\s*·\s*daily\s*\+\d+\s*·\s*level\s*\+\d+", between)


def test_inventory_items_still_in_dom_when_collapsed():
    """Содержимое <details> остаётся в DOM даже когда блок свёрнут — это
    важно для accessibility и поиска. Браузер только скрывает визуально."""
    state = GameState.default_new_game()
    state.inventory = [{
        "item_name": ["uniqitem"], "item_type": ["ring"], "grade": ["s-grade"],
        "characteristic": ["luck"], "bonus": [4], "quality": [85.0], "price": [170],
    }]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Item в DOM несмотря на свёрнутость.
    assert "Ring" in body
    # 22.05.2026 — Inventory grade_short: 's-grade' → 'S'.
    assert "<em>S</em>" in body
    assert "+4" in body


# ----- Work UI (task 4.48.5) -----

def _state_for_work(steps_can_use=8000, energy=80):
    """Подготовленный state с достаточными ресурсами для всех вакансий
    (factory @500/7 = 16 ч / 11 ч → 8 почасовых кнопок + Max 11 ч). Для forwarder (@5000/30)
    хватит на 1 ч (8000/5000=1, 80/30=2 → min 1)."""
    state = GameState.default_new_game()
    state.steps.today = steps_can_use
    state.steps.can_use = steps_can_use
    state.energy = energy
    return state


def test_web_work_section_renders_in_status_fragment():
    """В фрагменте присутствует секция id='work' с обёрткой <details>."""
    state = _state_for_work()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'id="work"' in body
    work_pos = body.find('id="work"')
    work_section = body[work_pos:work_pos + 4000]
    assert "<details" in work_section
    assert "<summary>" in work_section


def test_web_work_section_collapsed_when_not_active():
    """Не работаешь → блок Work свёрнут (нет open атрибута)."""
    _setup_state(_state_for_work())
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    work_pos = body.find('id="work"')
    work_section = body[work_pos:work_pos + 4000]
    # <details> без open (Jinja может оставить пробел после имени тега).
    assert "<details" in work_section
    assert "<details open" not in work_section


def test_web_work_section_collapsed_even_when_active():
    """Работаешь → блок Work всё равно свёрнут по умолчанию. Игрок сам
    разворачивает, чтобы увидеть форму '+часов' и не путать со step-формой."""
    state = _state_for_work()
    state.work.active = True
    state.work.work_type = "watchman"
    state.work.salary = 2
    state.work.hours = 3
    state.work.start = datetime.now() - timedelta(hours=1)
    state.work.end = datetime.now() + timedelta(hours=2)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    work_pos = body.find('id="work"')
    work_section = body[work_pos:work_pos + 4000]
    assert "<details open" not in work_section
    # Но контент формы add_hours всё равно в DOM (для accessibility).
    assert 'hx-post="/web/work/add_hours"' in work_section


def test_web_work_renders_all_4_vacancies_when_not_active():
    """Меню вакансий: 4 формы старта смены, по одной на каждую вакансию."""
    _setup_state(_state_for_work())
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Все 4 названия вакансий присутствуют.
    assert "Сторож" in body
    assert "Завод" in body
    assert "Курьер" in body
    assert "Экспедитор" in body
    # И 4 формы со старт-ендпоинтом.
    assert body.count('hx-post="/web/work/start"') == 4


def test_web_work_renders_add_hours_form_when_active():
    """Уже работаешь → нет меню вакансий, есть форма '+часов'."""
    state = _state_for_work()
    state.work.active = True
    state.work.work_type = "factory"
    state.work.salary = 5
    state.work.hours = 2
    state.work.start = datetime.now() - timedelta(hours=1)
    state.work.end = datetime.now() + timedelta(hours=1)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'hx-post="/web/work/add_hours"' in body
    # И нет старта смены — посреди смены нельзя сменить вакансию.
    assert 'hx-post="/web/work/start"' not in body


def test_web_work_max_hours_button_count_caps_at_8():
    """Почасовых кнопок не больше 8, даже если ресурсов хватает на большее;
    после них — одна кнопка «Max» на весь доступный максимум."""
    state = _state_for_work(steps_can_use=10_000_000, energy=10000)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # У watchman (@200 шагов/4 эн) почасовых кнопок 8, max = 12 (энергия зажата в energy_max).
    # Считаем кнопки в первой watchman-форме: hidden input + 8 почасовых + Max.
    work_pos = body.find('id="work"')
    work_section = body[work_pos:work_pos + 8000]
    # Найти watchman article (hidden input value="watchman")
    watchman_form_start = work_section.find('value="watchman"')
    assert watchman_form_start > 0
    # До </form>
    form_end = work_section.find('</form>', watchman_form_start)
    watchman_form = work_section[watchman_form_start:form_end]
    # Кнопки 1ч..8ч — ровно 8 штук, затем Max. Энергия зажата в energy_max
    # (50) → watchman @4 эн/ч = 12 ч.
    import re
    btns = re.findall(r'name="hours" value="(\d+)"', watchman_form)
    assert btns == ["1", "2", "3", "4", "5", "6", "7", "8", "12"]
    assert watchman_form.count('data-work-max') == 1
    assert "Max · 12h 🕑 12h · 🏃 -2400 · 🔋 -48 · 💰 +24.00" in watchman_form
    # Max стоит ПОСЛЕ кнопки 8h.
    assert watchman_form.find('value="8"') < watchman_form.find('data-work-max')


def test_web_work_no_button_when_not_enough_resources():
    """Forwarder требует 5000 шагов/30 эн в час. Если шагов/энергии впритык на 0
    часов — нет ни одной кнопки запуска для forwarder."""
    state = _state_for_work(steps_can_use=100, energy=10)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Forwarder в DOM, но без кнопок.
    work_pos = body.find('id="work"')
    work_section = body[work_pos:work_pos + 8000]
    forwarder_pos = work_section.find('Экспедитор')
    assert forwarder_pos > 0
    # До конца article (или следующего article).
    article_end = work_section.find('</article>', forwarder_pos)
    forwarder_block = work_section[forwarder_pos:article_end]
    # Нет hidden input forwarder → форма не сгенерирована (max_hours=0).
    assert 'value="forwarder"' not in forwarder_block
    # Вместо общего текста — конкретный дефицит на +1 ч (steps/energy).
    assert "Не хватает на +1 ч" in forwarder_block
    assert "🏃 нужно 5000 (есть 100)" in forwarder_block


def test_web_work_start_with_valid_params_starts_session():
    state = _state_for_work()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/work/start", data={"work_type": "watchman", "hours": "2"})
    assert response.status_code == 200
    # state.work.active теперь True.
    assert state.work.active is True
    assert state.work.work_type == "watchman"
    assert state.work.hours == 2
    # И фрагмент содержит форму add_hours (т.к. работаем).
    body = response.text
    assert 'hx-post="/web/work/add_hours"' in body


def test_web_work_start_with_insufficient_resources_returns_error():
    """Forwarder требует 5000 шагов/30 эн в час; на 2 часа = 10к шагов/60 эн.
    State.steps=8000 — не хватает."""
    state = _state_for_work(steps_can_use=8000, energy=80)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/work/start", data={"work_type": "forwarder", "hours": "2"})
    assert response.status_code == 200  # фрагмент с error
    assert state.work.active is False  # не запустилось
    body = response.text
    assert "❌" in body
    assert "Не хватает ресурсов" in body


def test_web_work_start_with_invalid_work_type_returns_error():
    state = _state_for_work()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/work/start", data={"work_type": "ceo", "hours": "1"})
    assert response.status_code == 200
    assert state.work.active is False
    body = response.text
    assert "Неизвестная вакансия" in body


def test_web_work_start_when_already_working_rejects():
    """Старт новой смены поверх активной — отвергается."""
    state = _state_for_work()
    state.work.active = True
    state.work.work_type = "watchman"
    state.work.salary = 2
    state.work.hours = 1
    state.work.start = datetime.now() - timedelta(minutes=30)
    state.work.end = datetime.now() + timedelta(hours=1)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/work/start", data={"work_type": "factory", "hours": "1"})
    assert response.status_code == 200
    # work_type не сменился.
    assert state.work.work_type == "watchman"
    body = response.text
    assert "Уже работаешь" in body


def test_web_work_add_hours_when_active_extends_session():
    state = _state_for_work()
    state.work.active = True
    state.work.work_type = "watchman"
    state.work.salary = 2
    state.work.hours = 1
    state.work.start = datetime.now() - timedelta(minutes=30)
    state.work.end = datetime.now() + timedelta(hours=1)
    _setup_state(state)
    pre_hours = state.work.hours
    with TestClient(app) as client:
        response = client.post("/web/work/add_hours", data={"hours": "2"})
    assert response.status_code == 200
    # Часы увеличились.
    assert state.work.hours == pre_hours + 2


def test_web_work_add_hours_when_not_active_returns_error():
    state = _state_for_work()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/work/add_hours", data={"hours": "1"})
    assert response.status_code == 200
    body = response.text
    assert "не работаешь" in body.lower()
    assert state.work.active is False


# ----- /api/work/* (JSON) -----

def test_api_work_start_with_valid_params():
    state = _state_for_work()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/work/start", json={"work_type": "watchman", "hours": 2})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["work"]["active"] is True
    assert body["work"]["work_type"] == "watchman"
    assert body["work"]["hours"] == 2
    assert body["work"]["salary"] == 2
    assert body["work"]["start_ts"] is not None
    assert body["work"]["end_ts"] is not None


def test_api_work_start_with_invalid_hours_pydantic_422():
    """Pydantic ловит hours=0/25 до того, как доходит до handler'а
    (потолок на один запуск — WORK_MAX_HOURS = 24)."""
    _setup_state(_state_for_work())
    with TestClient(app) as client:
        r1 = client.post("/api/work/start", json={"work_type": "watchman", "hours": 0})
        r2 = client.post("/api/work/start", json={"work_type": "watchman", "hours": 25})
    assert r1.status_code == 422
    assert r2.status_code == 422


def test_api_work_start_with_unknown_work_type_returns_422():
    _setup_state(_state_for_work())
    with TestClient(app) as client:
        response = client.post("/api/work/start", json={"work_type": "ceo", "hours": 1})
    assert response.status_code == 422
    body = response.json()
    assert body["ok"] is False
    assert "Неизвестная вакансия" in body["error"]


def test_api_work_start_with_insufficient_resources_returns_422():
    state = _state_for_work(steps_can_use=8000, energy=80)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/work/start", json={"work_type": "forwarder", "hours": 2})
    assert response.status_code == 422
    body = response.json()
    assert body["ok"] is False
    assert "Не хватает ресурсов" in body["error"]


def test_api_work_start_when_already_working_returns_409():
    state = _state_for_work()
    state.work.active = True
    state.work.work_type = "watchman"
    state.work.salary = 2
    state.work.hours = 1
    state.work.start = datetime.now() - timedelta(minutes=30)
    state.work.end = datetime.now() + timedelta(hours=1)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/work/start", json={"work_type": "factory", "hours": 1})
    assert response.status_code == 409
    body = response.json()
    assert body["ok"] is False
    assert body["work"]["work_type"] == "watchman"


def test_api_work_add_hours_when_active():
    state = _state_for_work()
    state.work.active = True
    state.work.work_type = "watchman"
    state.work.salary = 2
    state.work.hours = 1
    state.work.start = datetime.now() - timedelta(minutes=30)
    state.work.end = datetime.now() + timedelta(hours=1)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/work/add_hours", json={"hours": 2})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["work"]["hours"] == 3


def test_api_work_add_hours_when_not_active_returns_409():
    _setup_state(_state_for_work())
    with TestClient(app) as client:
        response = client.post("/api/work/add_hours", json={"hours": 2})
    assert response.status_code == 409
    body = response.json()
    assert body["ok"] is False


# ----- Auto-finalize (work_check_done в _dashboard_context) -----

def test_dashboard_auto_finalizes_expired_work_session():
    """Если state.work.end в прошлом, заход на /status (или GET /) должен
    автоматически закрыть смену через work_check_done() и зачислить зарплату."""
    state = _state_for_work()
    state.work.active = True
    state.work.work_type = "watchman"
    state.work.salary = 2
    state.work.hours = 4
    state.work.start = datetime.now() - timedelta(hours=2)
    state.work.end = datetime.now() - timedelta(seconds=1)
    pre_money = state.money
    _setup_state(state)

    with TestClient(app) as client:
        response = client.get("/status")

    assert response.status_code == 200
    # Зарплата зачислена: 2 $ × 4 ч = 8 $.
    assert state.money == pre_money + 8
    # Смена очищена.
    assert state.work.active is False
    assert state.work.work_type is None
    assert state.work.hours == 0


def test_dashboard_does_not_finalize_active_unfinished_work():
    """Если work.end в будущем — work_check_done не трогает state."""
    state = _state_for_work()
    state.work.active = True
    state.work.work_type = "watchman"
    state.work.salary = 2
    state.work.hours = 4
    state.work.start = datetime.now() - timedelta(minutes=10)
    state.work.end = datetime.now() + timedelta(hours=1)
    pre_money = state.money
    _setup_state(state)

    with TestClient(app) as client:
        response = client.get("/status")

    assert response.status_code == 200
    assert state.work.active is True
    assert state.money == pre_money  # ничего не зачислено


# ----- Section ordering for Work -----

def test_web_work_start_persists_state_to_cloud(monkeypatch):
    """REGRESSION: после успешного /web/work/start state должен попасть в
    Sheets+CSV+JSON. Иначе (как было до фикса) у игрока в браузере крутится
    таймер, но при рестарте uvicorn'а или CLI-чтении смены нет.

    После 4.54.4: autouse fixture's fake_save_characteristic вызывает
    GameStateRepo.save → tracking через saved_to_sheets достаточен.
    """
    from google_sheets_db import GameStateRepo
    saved_to_sheets = []

    monkeypatch.setattr(GameStateRepo, "save",
                        lambda self, data, user_id=None: saved_to_sheets.append(data))

    _setup_state(_state_for_work())
    with TestClient(app) as client:
        response = client.post("/web/work/start", data={"work_type": "watchman", "hours": "1"})

    assert response.status_code == 200
    assert len(saved_to_sheets) == 1, "GameStateRepo.save (Sheets) должен быть вызван"
    # И snapshot (плоский legacy-формат) содержит активную смену.
    snapshot = saved_to_sheets[0]
    assert snapshot["working"] is True
    assert snapshot["work"] == "watchman"


def test_web_work_add_hours_persists_state_to_cloud(monkeypatch):
    """REGRESSION: успешный add_hours тоже должен синкать state в облако."""
    from google_sheets_db import GameStateRepo
    saved_to_sheets = []
    monkeypatch.setattr(GameStateRepo, "save",
                        lambda self, data, user_id=None: saved_to_sheets.append(data))

    state = _state_for_work()
    state.work.active = True
    state.work.work_type = "watchman"
    state.work.salary = 2
    state.work.hours = 1
    state.work.start = datetime.now() - timedelta(minutes=30)
    state.work.end = datetime.now() + timedelta(hours=1)
    _setup_state(state)

    with TestClient(app) as client:
        response = client.post("/web/work/add_hours", data={"hours": "1"})

    assert response.status_code == 200
    assert len(saved_to_sheets) == 1
    assert saved_to_sheets[0]["working_hours"] == 2


def test_api_work_start_persists_state_to_cloud(monkeypatch):
    from google_sheets_db import GameStateRepo
    saved_to_sheets = []
    monkeypatch.setattr(GameStateRepo, "save",
                        lambda self, data, user_id=None: saved_to_sheets.append(data))

    _setup_state(_state_for_work())
    with TestClient(app) as client:
        response = client.post("/api/work/start", json={"work_type": "watchman", "hours": 1})

    assert response.status_code == 200
    assert len(saved_to_sheets) == 1
    assert saved_to_sheets[0]["working"] is True


def test_web_work_failed_validation_does_not_persist(monkeypatch):
    """Если ресурсов не хватает / unknown work_type → state не мутирован,
    persist НЕ вызван (нет смысла писать неизменённый state в Sheets).

    После 4.54.4: tracking через GameStateRepo.save (autouse fixture'а
    fake_save_characteristic зовёт его, если бы persist отработал)."""
    from google_sheets_db import GameStateRepo
    saved_to_sheets = []
    monkeypatch.setattr(GameStateRepo, "save",
                        lambda self, data, user_id=None: saved_to_sheets.append(data))

    _setup_state(_state_for_work())
    with TestClient(app) as client:
        # Unknown work_type → 422-валидация Python.
        client.post("/web/work/start", data={"work_type": "ceo", "hours": "1"})

    assert saved_to_sheets == []


def test_web_work_persists_even_if_sheets_save_fails(monkeypatch, capsys):
    """Sheets save fail → не блокирует endpoint, state остаётся мутирован
    локально (CSV/JSON синкнулся первым), uvicorn пишет в лог про fail."""
    from google_sheets_db import GameStateRepo
    def failing_save(self, data, user_id=None):
        raise RuntimeError("Sheets API quota exceeded")
    monkeypatch.setattr(GameStateRepo, "save", failing_save)

    _setup_state(_state_for_work())
    with TestClient(app) as client:
        response = client.post("/web/work/start", data={"work_type": "watchman", "hours": "1"})

    # Endpoint всё равно отвечает 200.
    assert response.status_code == 200
    # State в RAM мутирован — смена активна.
    assert game.state.work.active is True
    # В лог записано про Sheets-fail (4.54.4 — теперь "Sheets sync failed (CSV-only fallback)").
    captured = capsys.readouterr()
    assert "Sheets sync failed" in captured.out or "Sheets save failed" in captured.out


def test_work_section_appears_after_active_sessions():
    """Order: Stats → (Active sessions if active) → Work → Бонусы → ...

    Исторически Work был выше Active sessions, но в 0.2.1c follow-up
    переставлены — игроку важнее видеть текущий таймер прямо под Stats."""
    state = _state_for_work()
    # Чтобы Active sessions точно отрисовалась, добавим тренировку.
    state.training.active = True
    state.training.skill_name = "stamina"
    state.training.timestamp = (datetime.now() - timedelta(minutes=5)).timestamp()
    state.training.time_end = datetime.now() + timedelta(minutes=5)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    stats_pos = body.find('id="stats"')
    active_pos = body.find('id="active-sessions"')
    work_pos = body.find('id="work"')
    bonuses_pos = body.find('id="bonuses"')
    assert 0 < stats_pos < active_pos < work_pos < bonuses_pos


# ----- Day rollover в web (task 4.54.0.2) -----

def test_try_reload_state_triggers_rollover_when_date_is_stale(monkeypatch):
    """try_reload_state после успешного reload зовёт save_game_date_last_enter
    — это переносит state на сегодня, обнуляет today/used и persist'ит."""
    from web import sync as web_sync_mod
    from google_sheets_db import GameStateRepo

    # state с вчерашней датой (yesterday) — rollover должен сработать.
    state = GameState.default_new_game()
    state.date_last_enter = '2020-01-01'  # давно в прошлом
    state.steps.today = 8000
    state.steps.used = 200
    _setup_state(state)
    # Sheets возвращает то же самое (мокнуто в autouse-фикстуре).

    persist_calls = []
    monkeypatch.setattr(web_sync_mod, "persist_state_to_cloud",
                        lambda: persist_calls.append(1))

    status = web_sync_mod.try_reload_state()

    assert status.ok is True
    # Rollover применён.
    assert state.date_last_enter == str(datetime.now().date())
    assert state.steps.today == 0
    assert state.steps.used == 0
    # И persist вызван.
    assert len(persist_calls) == 1


def test_try_reload_state_no_rollover_no_persist_when_date_current(monkeypatch):
    """Если в state уже сегодняшняя дата — save_game_date_last_enter no-op,
    persist НЕ зовётся (нет смысла писать неизменённый state)."""
    from web import sync as web_sync_mod

    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.steps.today = 8000
    _setup_state(state)

    persist_calls = []
    monkeypatch.setattr(web_sync_mod, "persist_state_to_cloud",
                        lambda: persist_calls.append(1))

    status = web_sync_mod.try_reload_state()

    assert status.ok is True
    # Дата та же, today не сбросился.
    assert state.steps.today == 8000
    assert persist_calls == []


def test_try_reload_state_persists_yesterday_steps_correctly():
    """При rollover today→yesterday копируется и daily_bonus считается по
    10k+ за вчера. Если вчера было 12k — daily_bonus +1."""
    from datetime import datetime, timedelta
    state = GameState.default_new_game()
    # именно вчера: давняя дата – пропущенные дни, серия рвётся (0.3.0p)
    state.date_last_enter = str(datetime.now().date() - timedelta(days=1))
    state.steps.today = 12000
    state.steps.daily_bonus = 0
    _setup_state(state)

    web_sync.try_reload_state()

    assert state.steps.yesterday == 12000
    assert state.steps.daily_bonus == 1
    assert state.steps.today == 0


def test_apply_new_steps_works_after_midnight_rollover(monkeypatch):
    """Кейс игрока: вкладка живёт с вчера (state.steps.today=8000), наступила
    полночь, игрок утром вводит 800 шагов с свежего браслета. Без rollover
    в _apply_new_steps валидация (steps > today) отклонит ввод. С rollover'ом
    today обнулится и 800 будет принято."""
    from google_sheets_db import StepsLogRepo
    appended = []
    monkeypatch.setattr(StepsLogRepo, "append",
                        lambda self, ts, steps, source, user_id="alex":
                        appended.append((ts, steps, source)))

    state = GameState.default_new_game()
    state.date_last_enter = '2020-01-01'  # вчера / любая прошлая дата
    state.steps.today = 8000
    state.steps.used = 200
    _setup_state(state)

    with TestClient(app) as client:
        response = client.post("/api/steps", json={"steps": 800})

    assert response.status_code == 200
    body = response.json()
    assert body["applied"] is True
    assert body["steps_today"] == 800
    # Date обновлена на сегодня.
    assert state.date_last_enter == str(datetime.now().date())
    # Лог получил 800.
    assert appended[0][1] == 800


def test_apply_new_steps_persists_after_rollover(monkeypatch):
    """После rollover'а в _apply_new_steps state.work тоже должен попасть в
    Sheets — это страховка для случая, когда первое действие на новый день
    идёт через POST /api/steps без предварительного GET / (например iPhone
    Shortcut)."""
    from web import sync as web_sync_mod

    persist_calls = []
    monkeypatch.setattr(web_sync_mod, "persist_state_to_cloud",
                        lambda: persist_calls.append(1))
    # web.main.persist_state_to_cloud — это import-скопированная ссылка.
    import web.main as wm
    monkeypatch.setattr(wm, "persist_state_to_cloud",
                        lambda: persist_calls.append(1))

    state = GameState.default_new_game()
    state.date_last_enter = '2020-01-01'
    state.steps.today = 8000
    _setup_state(state)

    with TestClient(app) as client:
        client.post("/api/steps", json={"steps": 500})

    # Persist вызван хотя бы один раз — после rollover'а в _apply_new_steps.
    assert len(persist_calls) >= 1


def test_dashboard_context_triggers_rollover_too(monkeypatch):
    """Defense-in-depth: GET /status (не зовёт try_reload_state, но всё ещё
    рендерит dashboard) — _dashboard_context должен сам триггернуть
    rollover."""
    state = GameState.default_new_game()
    state.date_last_enter = '2020-01-01'
    state.steps.today = 8000
    _setup_state(state)

    with TestClient(app) as client:
        client.get("/status")

    assert state.date_last_enter == str(datetime.now().date())
    assert state.steps.today == 0


def test_dashboard_after_rollover_form_min_is_1():
    """После rollover state.steps.today=0, форма должна позволять ввести
    с min=1 (today+1). До фикса валидация требовала min=8001."""
    state = GameState.default_new_game()
    state.date_last_enter = '2020-01-01'
    state.steps.today = 8000
    _setup_state(state)

    with TestClient(app) as client:
        # Rollover делает /reload (GET / — defer_sync read-only, 4.48.5.5).
        response = client.get("/reload")

    body = response.text
    assert 'min="1"' in body
    # Старый stale "8001" не мелькает.
    assert 'min="8001"' not in body


def test_rollover_does_not_clear_active_work_session():
    """Активная смена через midnight остаётся как есть — таймер просто
    продолжает идти на новый день. CLI делает то же самое (rollover не
    трогает state.work)."""
    state = _state_for_work()
    state.date_last_enter = '2020-01-01'
    state.work.active = True
    state.work.work_type = "watchman"
    state.work.salary = 2
    state.work.hours = 4
    state.work.start = datetime.now() - timedelta(minutes=30)
    state.work.end = datetime.now() + timedelta(hours=2)  # таймер ещё идёт
    _setup_state(state)

    with TestClient(app) as client:
        # Rollover делает /reload (GET / — defer_sync read-only, 4.48.5.5).
        client.get("/reload")

    # Steps сбросились (rollover), но work не тронут.
    assert state.steps.today == 0
    assert state.work.active is True
    assert state.work.work_type == "watchman"
    assert state.work.hours == 4


# ----- Hour buttons content (0.2.1c) -----
# Кнопки выбора часов должны содержать pre-computed totals по формуле
# `Nh · 🏃 N*steps · 🔋 N*energy · 💰 N*salary`. Расчёт в Python через
# _build_hour_options.

def test_hour_buttons_show_pre_computed_totals_for_watchman():
    """Watchman: 200 шагов/ч, 4 эн/ч, 2 $/ч. Кнопка 1h → 200/4/2; кнопка 2h → 400/8/4."""
    state = _state_for_work(steps_can_use=8000, energy=80)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Найдём watchman-форму.
    work_pos = body.find('id="work"')
    work_section = body[work_pos:work_pos + 12000]
    watchman_pos = work_section.find('value="watchman"')
    assert watchman_pos > 0
    form_end = work_section.find('</form>', watchman_pos)
    form = work_section[watchman_pos:form_end]
    # Кнопка 1h: "1h · 🏃 200 · 🔋 4 · 💰 2"
    # Default state без speed-бонусов → real_time = h * 60 минут.
    assert "1h 🕑 1h · 🏃 -200 · 🔋 -4 · 💰 +2" in form
    # Кнопка 2h: умножается на 2.
    assert "2h 🕑 2h · 🏃 -400 · 🔋 -8 · 💰 +4" in form
    # Кнопка 3h.
    assert "3h 🕑 3h · 🏃 -600 · 🔋 -12 · 💰 +6" in form


def test_hour_buttons_show_pre_computed_totals_for_factory():
    """Factory: 500 шагов/ч, 7 эн/ч, 5 $/ч."""
    state = _state_for_work(steps_can_use=8000, energy=80)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    work_pos = body.find('id="work"')
    work_section = body[work_pos:work_pos + 12000]
    factory_pos = work_section.find('value="factory"')
    assert factory_pos > 0
    form_end = work_section.find('</form>', factory_pos)
    form = work_section[factory_pos:form_end]
    assert "1h 🕑 1h · 🏃 -500 · 🔋 -7 · 💰 +5" in form
    assert "2h 🕑 2h · 🏃 -1000 · 🔋 -14 · 💰 +10" in form


def test_add_hours_buttons_show_pre_computed_totals():
    """Когда уже работаешь — кнопки add_hours тоже показывают полную формулу
    относительно текущей вакансии."""
    state = _state_for_work(steps_can_use=8000, energy=80)
    state.work.active = True
    state.work.work_type = "watchman"
    state.work.salary = 2
    state.work.hours = 1
    state.work.start = datetime.now() - timedelta(minutes=30)
    state.work.end = datetime.now() + timedelta(hours=1)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Меню вакансий не показывается.
    assert 'hx-post="/web/work/start"' not in body
    # А add_hours форма содержит формулу.
    assert "+1h 🕑 1h · 🏃 -200 · 🔋 -4 · 💰 +2" in body
    assert "+2h 🕑 2h · 🏃 -400 · 🔋 -8 · 💰 +4" in body


def test_hour_options_python_helper_zero_max_hours_returns_empty():
    """_build_hour_options(state, req, 0) → пустой список (нет кнопок при
    нулевых ресурсах)."""
    from web.main import _build_hour_options
    req = {'steps': 200, 'energy': 4, 'salary': 2}
    state = GameState.default_new_game()
    assert _build_hour_options(state, req, 0) == []


def test_work_one_hour_shortfall_shows_deficit():
    """_work_one_hour_shortfall возвращает конкретный дефицит когда не хватает."""
    from web.main import _work_one_hour_shortfall
    req = {'steps': 200, 'energy': 4, 'salary': 2}
    state = GameState.default_new_game()
    state.steps.can_use = 100  # < 200
    state.energy = 2           # < 4
    out = _work_one_hour_shortfall(state, req)
    assert out == '🏃 нужно 200 (есть 100) · 🔋 нужно 4 (есть 2)'


def test_work_one_hour_shortfall_empty_when_affordable():
    """Когда ресурсов хватает на +1 ч → пустая строка."""
    from web.main import _work_one_hour_shortfall
    req = {'steps': 200, 'energy': 4, 'salary': 2}
    state = GameState.default_new_game()
    state.steps.can_use = 1000
    state.energy = 50
    assert _work_one_hour_shortfall(state, req) == ''


def test_hour_options_python_helper_max_8():
    """_build_hour_options(state, req, 8) → 8 записей с правильно умноженными
    значениями + real_time с учётом speed-бонусов."""
    from web.main import _build_hour_options
    req = {'steps': 1000, 'energy': 10, 'salary': 10}
    state = GameState.default_new_game()  # без бонусов → real_time = h*60 мин
    options = _build_hour_options(state, req, 8)
    assert len(options) == 8
    # Первая запись.
    assert options[0] == {"h": 1, "value": "1", "steps": 1000, "energy": 10, "salary": 10, "real_time": "1h"}
    # Восьмая.
    assert options[7] == {"h": 8, "value": "8", "steps": 8000, "energy": 80, "salary": 80, "real_time": "8h"}


def test_hour_options_real_time_with_speed_bonus():
    """Speed-бонус 25% (gym.speed_skill=25) → 1h работы = 45 минут реальных."""
    from web.main import _build_hour_options
    req = {'steps': 200, 'energy': 4, 'salary': 2}
    state = GameState.default_new_game()
    state.gym.speed_skill = 25  # 25% бонус
    options = _build_hour_options(state, req, 3)
    # 1h * 60 * (1 - 0.25) = 45 мин → "45m"
    assert options[0]["real_time"] == "45m"
    # 2h * 60 * 0.75 = 90 мин → "1h 30m"
    assert options[1]["real_time"] == "1h 30m"
    # 3h * 60 * 0.75 = 135 мин → "2h 15m"
    assert options[2]["real_time"] == "2h 15m"


def test_hour_options_real_time_with_full_speed_bonus():
    """100% speed-бонус → real_time = 0 минут (edge case, нереалистично, но
    логика должна обрабатывать корректно: 0m)."""
    from web.main import _build_hour_options
    req = {'steps': 200, 'energy': 4, 'salary': 2}
    state = GameState.default_new_game()
    state.gym.speed_skill = 100
    options = _build_hour_options(state, req, 1)
    assert options[0]["real_time"] == "0m"


def test_energy_regenerates_in_dashboard_context():
    """Energy с устаревшим stamp → после GET /status energy выросла на 1+
    и stamp обновлён. Без бонусов interval=60s."""
    state = GameState.default_new_game()
    state.energy = 30
    state.energy_max = 65
    # Stamp 3 минуты назад → +3 единицы при interval=60s.
    state.energy_time_stamp = datetime.now().timestamp() - 180
    _setup_state(state)

    with TestClient(app) as client:
        client.get("/status")

    # 30 + 3 = 33, не больше max=65.
    assert state.energy == 33
    # Stamp синкнут: остаток = 0 (180 % 60 == 0) → stamp = now.
    assert abs(state.energy_time_stamp - datetime.now().timestamp()) < 2


def test_energy_clamped_to_max_in_dashboard_context():
    """Energy уже на max → state не растёт, stamp синкается к now (защита
    от баг 2.2.2 — бесплатной энергии после максимума).

    После 0.2.1g (4.48.4.1) energy_max — computed value: задаём через
    state.gym.energy_max_skill (было `state.energy_max = 65` напрямую)."""
    state = GameState.default_new_game()
    state.gym.energy_max_skill = 15  # 50 + 15 = 65 max
    state.energy = 65
    state.energy_time_stamp = datetime.now().timestamp() - 1000  # давно
    _setup_state(state)

    with TestClient(app) as client:
        client.get("/status")

    assert state.energy == 65
    # Stamp подтянулся к now.
    assert abs(state.energy_time_stamp - datetime.now().timestamp()) < 2


def test_energy_data_attrs_in_dom():
    """В DOM-фрагменте есть все 4 data-атрибута для JS-таймера.

    После 0.2.1g — `data-energy-max` берётся из `compute_energy_max(state)`
    (context var `energy_max_now`), не из stale-поля `state.energy_max`."""
    state = GameState.default_new_game()
    state.gym.energy_max_skill = 15  # 50 + 15 = 65
    state.energy = 30
    state.energy_time_stamp = datetime.now().timestamp()
    _setup_state(state)

    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text

    assert 'data-energy="30"' in body
    assert 'data-energy-max="65"' in body
    assert 'data-energy-stamp=' in body
    assert 'data-energy-interval=' in body


def test_energy_regen_does_not_trigger_persist(monkeypatch):
    """Регенерация энергии не должна писать в Sheets/CSV — иначе каждый
    F5 будет триггерить persist (дорого, без необходимости). Persist'ится
    только при rollover/work-mutation."""
    from web import sync as web_sync_mod

    persist_calls = []
    monkeypatch.setattr(web_sync_mod, "persist_state_to_cloud",
                        lambda: persist_calls.append(1))

    state = GameState.default_new_game()
    state.energy = 30
    state.energy_max = 65
    state.energy_time_stamp = datetime.now().timestamp() - 180
    _setup_state(state)

    with TestClient(app) as client:
        client.get("/status")

    # Energy выросла, но persist не вызывался.
    assert state.energy == 33
    assert persist_calls == []


def test_energy_interval_with_regen_bonus():
    """0.2.4i (task 4.21) — energy_regen_skill 25% → interval = 60 * 0.75 = 45 сек.
    Speed-skill больше не влияет на regen (раньше до 0.2.4i — влиял через
    speed_skill_equipment_and_level_bonus)."""
    state = GameState.default_new_game()
    state.energy = 30
    state.energy_max = 65
    state.gym.energy_regen_skill = 25  # 25% бонус к regen
    # Stamp 90 сек назад → 90 // 45 = 2 → +2 энергии.
    state.energy_time_stamp = datetime.now().timestamp() - 90
    _setup_state(state)

    with TestClient(app) as client:
        response = client.get("/status")

    assert state.energy == 32
    # И data-energy-interval = 45 в DOM.
    body = response.text
    assert 'data-energy-interval="45.0"' in body


def test_energy_interval_speed_skill_does_not_affect_regen():
    """0.2.4i (task 4.21) — speed_skill больше НЕ влияет на regen.
    interval = 60 даже при speed_skill=50 (если energy_regen_skill=0)."""
    state = GameState.default_new_game()
    state.gym.speed_skill = 50  # speed=50, regen=0
    _setup_state(state)

    with TestClient(app) as client:
        response = client.get("/status")

    body = response.text
    assert 'data-energy-interval="60.0"' in body  # speed_skill игнорируется


def test_format_real_time_helper():
    """_format_real_time правильно выводит часы / минуты / комбинацию."""
    from web.main import _format_real_time
    assert _format_real_time(0) == "0m"
    assert _format_real_time(45) == "45m"
    assert _format_real_time(60) == "1h"
    assert _format_real_time(90) == "1h 30m"
    assert _format_real_time(120) == "2h"
    assert _format_real_time(135) == "2h 15m"
    assert _format_real_time(480) == "8h"


# ----- Skill allocation (task 4.48.8 / 0.2.1d) -----

def test_skills_section_hidden_when_no_points():
    """Если up_skills=0, секция id='skills' не рендерится в фрагменте."""
    state = GameState.default_new_game()
    state.char_level.up_skills = 0
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'id="skills"' not in body


def test_skills_section_visible_when_points_available():
    """up_skills > 0 → секция id='skills' с 4 кнопками навыков."""
    state = GameState.default_new_game()
    state.char_level.up_skills = 2
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'id="skills"' in body
    # 4 кнопки.
    assert 'value="stamina"' in body
    assert 'value="energy_max"' in body
    assert 'value="speed"' in body
    assert 'value="luck"' in body
    # Счётчик доступных очков.
    assert "доступно: 2" in body
    # hx-confirm на каждой кнопке (защита от misclick).
    assert 'hx-confirm=' in body
    # Свёрнут по умолчанию.
    skills_pos = body.find('id="skills"')
    skills_section = body[skills_pos:skills_pos + 4000]
    assert "<details>" in skills_section
    assert "<details open" not in skills_section


def test_skills_section_shows_current_skill_levels():
    """Каждая кнопка показывает текущий уровень навыка `(текущий: +N)`."""
    state = GameState.default_new_game()
    state.char_level.up_skills = 1
    state.char_level.skill_stamina = 5
    state.char_level.skill_speed = 3
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert "Stamina (текущий: +5)" in body
    assert "Speed (текущий: +3)" in body
    # Energy / Luck = 0.
    assert "Energy Max (текущий: +0)" in body
    assert "Luck (текущий: +0)" in body


def test_skills_section_appears_between_stats_and_active_sessions():
    """Order: Stats → Skills → Active sessions → Работа → Бонусы → ..."""
    state = GameState.default_new_game()
    state.char_level.up_skills = 1
    state.training.active = True
    state.training.skill_name = "stamina"
    state.training.timestamp = (datetime.now() - timedelta(minutes=5)).timestamp()
    state.training.time_end = datetime.now() + timedelta(minutes=5)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    stats_pos = body.find('id="stats"')
    skills_pos = body.find('id="skills"')
    active_pos = body.find('id="active-sessions"')
    work_pos = body.find('id="work"')
    assert 0 < stats_pos < skills_pos < active_pos < work_pos


# ----- /web/level/allocate (Form) -----

def test_web_level_allocate_with_valid_skill_decrements_points():
    state = GameState.default_new_game()
    state.char_level.up_skills = 3
    state.char_level.skill_stamina = 2
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/level/allocate", data={"skill": "stamina"})
    assert response.status_code == 200
    assert state.char_level.up_skills == 2
    assert state.char_level.skill_stamina == 3


def test_web_level_allocate_with_unknown_skill_returns_error():
    state = GameState.default_new_game()
    state.char_level.up_skills = 1
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/level/allocate", data={"skill": "ceo"})
    assert response.status_code == 200
    body = response.text
    assert "Неизвестный навык" in body
    assert state.char_level.up_skills == 1  # state не мутирован


def test_web_level_allocate_when_no_points_returns_error():
    state = GameState.default_new_game()
    state.char_level.up_skills = 0
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/level/allocate", data={"skill": "stamina"})
    assert response.status_code == 200
    body = response.text
    assert "Нет доступных очков" in body
    assert state.char_level.skill_stamina == 0


def test_web_level_allocate_persists_state(monkeypatch):
    """Каждое распределение очка → persist (CSV+JSON+Sheets), как для work."""
    from google_sheets_db import GameStateRepo
    saved_to_sheets = []
    monkeypatch.setattr(GameStateRepo, "save",
                        lambda self, data, user_id=None: saved_to_sheets.append(data))

    state = GameState.default_new_game()
    state.char_level.up_skills = 1
    _setup_state(state)
    with TestClient(app) as client:
        client.post("/web/level/allocate", data={"skill": "luck"})
    assert len(saved_to_sheets) == 1
    assert saved_to_sheets[0]["lvl_up_skill_luck"] == 1
    assert saved_to_sheets[0]["char_level_up_skills"] == 0


def test_web_level_allocate_invalid_skill_does_not_persist(monkeypatch):
    """Невалидный skill → state не мутирован, persist не вызван."""
    from google_sheets_db import GameStateRepo
    saved_to_sheets = []
    monkeypatch.setattr(GameStateRepo, "save",
                        lambda self, data, user_id=None: saved_to_sheets.append(data))

    state = GameState.default_new_game()
    state.char_level.up_skills = 1
    _setup_state(state)
    with TestClient(app) as client:
        client.post("/web/level/allocate", data={"skill": "ceo"})
    assert saved_to_sheets == []


# ----- /api/level/allocate (JSON) -----

def test_api_level_allocate_with_valid_skill():
    state = GameState.default_new_game()
    state.char_level.up_skills = 2
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/level/allocate", json={"skill": "speed"})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["char_level"]["up_skills"] == 1
    assert body["char_level"]["skill_speed"] == 1


def test_api_level_allocate_unknown_skill_returns_422():
    state = GameState.default_new_game()
    state.char_level.up_skills = 1
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/level/allocate", json={"skill": "ceo"})
    assert response.status_code == 422
    body = response.json()
    assert body["ok"] is False


def test_api_level_allocate_no_points_returns_422():
    state = GameState.default_new_game()
    state.char_level.up_skills = 0
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/level/allocate", json={"skill": "stamina"})
    assert response.status_code == 422
    body = response.json()
    assert body["ok"] is False
    assert "Нет доступных очков" in body["error"]


# ----- _validate_and_apply_skill_allocation helper -----

def test_validate_skill_allocation_success():
    from web.main import _validate_and_apply_skill_allocation
    state = GameState.default_new_game()
    state.char_level.up_skills = 1
    state.char_level.skill_stamina = 4
    err = _validate_and_apply_skill_allocation(state, "stamina")
    assert err is None
    assert state.char_level.skill_stamina == 5
    assert state.char_level.up_skills == 0


def test_validate_skill_allocation_no_points():
    from web.main import _validate_and_apply_skill_allocation
    state = GameState.default_new_game()
    state.char_level.up_skills = 0
    err = _validate_and_apply_skill_allocation(state, "stamina")
    assert err is not None
    assert "Нет доступных" in err


def test_validate_skill_allocation_unknown_skill():
    from web.main import _validate_and_apply_skill_allocation
    state = GameState.default_new_game()
    state.char_level.up_skills = 1
    err = _validate_and_apply_skill_allocation(state, "ceo")
    assert err is not None
    assert "Неизвестный навык" in err
    assert state.char_level.up_skills == 1  # не тронут


# ----- Level-up auto-detection in _dashboard_context (4.48.8 prerequisite) -----

def test_dashboard_context_triggers_level_up_when_threshold_crossed(monkeypatch):
    """Web должен сам апать уровень при прохождении порога total_used_steps —
    иначе web-only игрок никогда не получит up_skills."""
    from google_sheets_db import GameStateRepo
    saved_to_sheets = []
    monkeypatch.setattr(GameStateRepo, "save",
                        lambda self, data, user_id=None: saved_to_sheets.append(data))

    state = GameState.default_new_game()
    state.char_level.level = 0
    state.char_level.up_skills = 0
    state.steps.total_used = 15000  # выше первого порога 10000 → level=1
    _setup_state(state)

    with TestClient(app) as client:
        client.get("/status")

    # Level апнулся, +1 очко.
    assert state.char_level.level == 1
    assert state.char_level.up_skills == 1
    # Persist вызван (level изменился).
    assert len(saved_to_sheets) == 1


def test_dashboard_context_no_level_up_no_persist(monkeypatch):
    """Если total_used не пересекает порог — level не апается, persist не зовётся."""
    from google_sheets_db import GameStateRepo
    saved_to_sheets = []
    monkeypatch.setattr(GameStateRepo, "save",
                        lambda self, data, user_id=None: saved_to_sheets.append(data))

    state = GameState.default_new_game()
    state.char_level.level = 1
    state.char_level.up_skills = 0
    state.steps.total_used = 15000  # уже учтено в level=1
    _setup_state(state)

    with TestClient(app) as client:
        client.get("/status")

    assert state.char_level.level == 1
    assert state.char_level.up_skills == 0
    assert saved_to_sheets == []


# ----- Gym skill training (task 4.48.4 / 0.2.1e) -----

def _state_for_gym(steps=10000, energy=20, money=200):
    """State с ресурсами достаточными для прокачки большинства навыков 1-го уровня.

    energy_time_stamp выставлен в now, чтобы energy_time_charge в
    _dashboard_context не регенерировал энергию обратно в max между
    мутацией и рендером ответа."""
    state = GameState.default_new_game()
    state.steps.today = steps
    state.steps.can_use = steps
    state.energy = energy
    state.money = money
    state.energy_time_stamp = datetime.now().timestamp()
    return state


def test_gym_section_renders_in_status_fragment():
    """В фрагменте присутствует <section id='gym'> с <details>."""
    _setup_state(_state_for_gym())
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'id="gym"' in body
    gym_pos = body.find('id="gym"')
    gym_section = body[gym_pos:gym_pos + 8000]
    assert "<details" in gym_section
    assert "<summary>" in gym_section


def test_gym_section_collapsed_by_default():
    _setup_state(_state_for_gym())
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    gym_pos = body.find('id="gym"')
    gym_section = body[gym_pos:gym_pos + 8000]
    assert "<details>" in gym_section
    assert "<details open" not in gym_section


def test_gym_section_renders_8_skills():
    """Меню Gym показывает все 8 навыков (включая energy_max — но он
    помечен как недоступный для старта)."""
    _setup_state(_state_for_gym())
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # 7 working skills via hidden form input value.
    assert 'value="stamina"' in body
    assert 'value="speed_skill"' in body
    assert 'value="luck_skill"' in body
    assert 'value="move_optimization_adventure"' in body
    assert 'value="move_optimization_gym"' in body
    assert 'value="move_optimization_work"' in body
    assert 'value="neatness_in_using_things"' in body
    # energy_max — отображается, но помечен недоступным (нет form-button).
    assert "Energy Max" in body
    # Все 8 заголовков навыков.
    assert "Stamina" in body
    assert "Speed" in body
    assert "Luck" in body


def test_gym_section_shows_costs_and_time():
    """Кнопка stamina (level 0 → 1): cost из skill_training_table[1] = 1000 шагов / 5 эн / 10 $ / 5 мин."""
    _setup_state(_state_for_gym())
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Стоимость в формате `🏃 -1000 · 🔋 -5 · 💰 -10 · 🕑 5m`.
    assert "🏃 -1000" in body
    assert "🔋 -5" in body
    assert "💰 -10" in body
    assert "🕑 5m" in body


def test_gym_section_disabled_button_when_not_enough_resources():
    """Если на первый уровень не хватает (например, очень мало шагов) —
    кнопка отображается с disabled и текстом 'Не хватает: 🏃 N'."""
    _setup_state(_state_for_gym(steps=100, energy=5, money=10))  # шагов меньше 1000
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # disabled-кнопка для stamina.
    assert "disabled" in body
    assert "Не хватает" in body


def test_gym_skills_use_nested_details():
    """4.48.4 follow-up: каждый навык обёрнут в собственный nested
    <details>, свёрнут по умолчанию — игрок раскрывает только нужные."""
    _setup_state(_state_for_gym())
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    gym_pos = body.find('id="gym"')
    # Следующая секция после Gym = Bank (с 0.2.5z / 4.62.7.1 — Triumphs
    # перенесена в самый конец dashboard'а).
    next_section_pos = body.find('id="bank"', gym_pos)
    gym_section = body[gym_pos:next_section_pos]
    # Внутри Gym-блока — nested <details> по одному на каждый навык
    # (после 0.2.4j / 4.22 — 20 навыков: + 3 energy_optimization_* после move_opt;
    # после 4.60 — 23 навыка: + 3 forge_*; после 4.59.4 — 24: + forge_speed).
    import re
    details_tags = re.findall(r'<details(?:\s[^>]*)?>', gym_section)
    # 1 внешний + 24 nested = 25.
    assert len(details_tags) == 25
    # Ни один не должен быть `open`.
    for tag in details_tags:
        assert "open" not in tag, f"details unexpectedly open: {tag}"


def test_gym_skill_summary_shows_minimal_info():
    """Summary каждого навыка содержит только имя, level → next, описание."""
    _setup_state(_state_for_gym())
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Summary stamina — компактная строка.
    assert "🏃 <strong>Stamina</strong>" in body
    assert "(0 → 1)" in body  # default state.gym.stamina = 0
    assert "+1 % к общему кол-во шагов" in body


def test_gym_section_no_intro_text():
    """4.48.4 follow-up: введение 'Выбери навык для прокачки...' убрано —
    список навыков самодостаточный."""
    _setup_state(_state_for_gym())
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    gym_pos = body.find('id="gym"')
    gym_section = body[gym_pos:gym_pos + 16000]
    assert "Выбери навык для прокачки" not in gym_section


def test_gym_section_when_training_active_no_start_buttons():
    """Если идёт тренировка — нет form с /web/gym/start, есть подсказка."""
    state = _state_for_gym()
    state.training.active = True
    state.training.skill_name = "stamina"
    state.training.timestamp = (datetime.now() - timedelta(minutes=2)).timestamp()
    state.training.time_end = datetime.now() + timedelta(minutes=10)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Меню стартов скрыто.
    assert 'hx-post="/web/gym/start"' not in body
    # Внутри блока есть подсказка.
    gym_pos = body.find('id="gym"')
    gym_section = body[gym_pos:gym_pos + 8000]
    assert "Идёт прокачка" in gym_section


def test_gym_section_after_training_appears_in_active_sessions():
    """Активная тренировка отображается в Active sessions блоке (existing render)."""
    state = _state_for_gym()
    state.training.active = True
    state.training.skill_name = "speed_skill"
    state.gym.speed_skill = 2
    state.training.timestamp = (datetime.now() - timedelta(minutes=2)).timestamp()
    state.training.time_end = datetime.now() + timedelta(minutes=10)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Active sessions section
    active_pos = body.find('id="active-sessions"')
    assert active_pos > 0
    active_section = body[active_pos:active_pos + 4000]
    assert "Тренировка" in active_section
    assert "Speed_Skill" in active_section


# ----- /web/gym/start (Form) -----

def test_web_gym_start_with_valid_skill():
    state = _state_for_gym()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/gym/start", data={"skill_name": "stamina"})
    assert response.status_code == 200
    # state.training активна.
    assert state.training.active is True
    assert state.training.skill_name == "stamina"
    # Ресурсы списаны (1000 шагов / 5 эн / 10 $ для level 1).
    assert state.steps.used == 1000
    assert state.energy == 20 - 5
    assert state.money == 200 - 10


def test_gym_skill_at_table_max_is_unavailable_on_web():
    """6.28 — потолок Gym-навыка 30 на web: навык помечен недоступным, старт
    через Form и API отклоняется без списаний, износа и тренировки."""
    from web.main import _build_gym_skills
    state = _state_for_gym(steps=1_000_000, energy=500, money=100_000)
    state.gym.stamina = 30
    _setup_state(state)
    stamina = next(s for s in _build_gym_skills(state) if s["key"] == "stamina")
    assert stamina["available"] is False
    assert stamina["unavailable_reason"] == "Достигнут максимум по таблице."
    with TestClient(app) as client:
        r_form = client.post("/web/gym/start", data={"skill_name": "stamina"})
        r_api = client.post("/api/gym/start", json={"skill_name": "stamina"})
    assert "достиг максимума" in r_form.text
    assert r_api.json()["ok"] is False and "достиг максимума" in r_api.json()["error"]
    assert not state.training.active
    assert state.steps.used == 0 and state.money == 100_000


def test_web_gym_start_with_unknown_skill():
    _setup_state(_state_for_gym())
    with TestClient(app) as client:
        response = client.post("/web/gym/start", data={"skill_name": "ceo"})
    assert response.status_code == 200
    body = response.text
    assert "Неизвестный навык" in body


def test_web_gym_start_with_energy_max_skill_works():
    """После 0.2.1g (4.48.4.1) — energy_max_skill теперь обычный навык,
    прокачка работает как для других skills. Стартуем с level=0 → level 1
    стоит 1000/5/10, что покрывают дефолтные ресурсы _state_for_gym."""
    state = _state_for_gym()
    # state.gym.energy_max_skill = 0 (default) → next level 1 → cost 1000/5/10.
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/gym/start", data={"skill_name": "energy_max_skill"})
    assert response.status_code == 200
    # Тренировка стартанула — state.training активен.
    assert state.training.active is True
    assert state.training.skill_name == "energy_max_skill"


def test_web_gym_start_with_old_energy_max_key_returns_error():
    """Старый ключ 'energy_max' (без _skill) теперь не валидный — ошибка."""
    _setup_state(_state_for_gym())
    with TestClient(app) as client:
        response = client.post("/web/gym/start", data={"skill_name": "energy_max"})
    assert response.status_code == 200
    body = response.text
    assert "Неизвестный навык" in body


def test_web_gym_start_when_already_training_rejects():
    state = _state_for_gym()
    state.training.active = True
    state.training.skill_name = "luck_skill"
    state.training.timestamp = (datetime.now() - timedelta(minutes=1)).timestamp()
    state.training.time_end = datetime.now() + timedelta(minutes=10)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/gym/start", data={"skill_name": "stamina"})
    assert response.status_code == 200
    body = response.text
    assert "уже идёт" in body.lower()
    # state.training.skill_name не сменился.
    assert state.training.skill_name == "luck_skill"


def test_web_gym_start_when_not_enough_resources():
    _setup_state(_state_for_gym(steps=100))
    with TestClient(app) as client:
        response = client.post("/web/gym/start", data={"skill_name": "stamina"})
    assert response.status_code == 200
    body = response.text
    assert "Не хватает 🏃" in body


def test_web_gym_start_persists_state(monkeypatch):
    """Старт тренировки → persist (CSV+JSON+Sheets)."""
    from google_sheets_db import GameStateRepo
    saved_to_sheets = []
    monkeypatch.setattr(GameStateRepo, "save",
                        lambda self, data, user_id=None: saved_to_sheets.append(data))

    _setup_state(_state_for_gym())
    with TestClient(app) as client:
        client.post("/web/gym/start", data={"skill_name": "speed_skill"})
    assert len(saved_to_sheets) == 1
    assert saved_to_sheets[0]["skill_training"] is True
    assert saved_to_sheets[0]["skill_training_name"] == "speed_skill"


# ----- /api/gym/start (JSON) -----

def test_api_gym_start_with_valid_skill():
    _setup_state(_state_for_gym())
    with TestClient(app) as client:
        response = client.post("/api/gym/start", json={"skill_name": "stamina"})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["training"]["active"] is True
    assert body["training"]["skill_name"] == "stamina"


def test_api_gym_start_unknown_skill_returns_422():
    _setup_state(_state_for_gym())
    with TestClient(app) as client:
        response = client.post("/api/gym/start", json={"skill_name": "ceo"})
    assert response.status_code == 422


def test_api_gym_start_when_already_training_returns_409():
    state = _state_for_gym()
    state.training.active = True
    state.training.skill_name = "luck_skill"
    state.training.timestamp = (datetime.now() - timedelta(minutes=1)).timestamp()
    state.training.time_end = datetime.now() + timedelta(minutes=10)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/gym/start", json={"skill_name": "stamina"})
    assert response.status_code == 409


def test_api_gym_start_when_not_enough_resources_returns_422():
    _setup_state(_state_for_gym(steps=100))
    with TestClient(app) as client:
        response = client.post("/api/gym/start", json={"skill_name": "stamina"})
    assert response.status_code == 422


# ----- Auto-finalize training in _dashboard_context -----

def test_dashboard_auto_finalizes_expired_training():
    """state.training.time_end < now → skill_training_check_done в
    _dashboard_context апает skill уровень и обнуляет training."""
    state = _state_for_gym()
    state.training.active = True
    state.training.skill_name = "stamina"
    state.training.timestamp = (datetime.now() - timedelta(minutes=20)).timestamp()
    state.training.time_end = datetime.now() - timedelta(seconds=1)
    state.gym.stamina = 4  # → должен стать 5
    _setup_state(state)

    with TestClient(app) as client:
        client.get("/status")

    assert state.gym.stamina == 5
    assert state.training.active is False
    assert state.training.skill_name is None


def test_dashboard_does_not_finalize_active_unfinished_training():
    state = _state_for_gym()
    state.training.active = True
    state.training.skill_name = "speed_skill"
    state.gym.speed_skill = 1
    state.training.timestamp = (datetime.now() - timedelta(minutes=1)).timestamp()
    state.training.time_end = datetime.now() + timedelta(minutes=10)
    _setup_state(state)

    with TestClient(app) as client:
        client.get("/status")

    assert state.training.active is True
    assert state.gym.speed_skill == 1


# ----- _build_gym_skills helper -----

def test_build_gym_skills_returns_all_entries():
    from web.main import _build_gym_skills
    state = _state_for_gym()
    skills = _build_gym_skills(state)
    keys = [s["key"] for s in skills]
    # После 0.2.1g (4.48.4.1) — ключ 'energy_max' переименован в 'energy_max_skill'.
    # После 0.2.2 (4.49.1.0) — добавлен banking_interest_rate (9-й навык).
    # После 0.2.2 (4.49.2.0) — добавлены loan_capacity + loan_interest_reduction.
    # После 0.2.3 (4.27) — добавлен inspiration. После 0.2.3a (4.20) — добавлен
    # money_saving; reorder: money_saving поднят на позицию 9. После 0.2.4a (4.23)
    # — добавлен earnings_boost рядом с money_saving (позиция 10), остальные
    # money/loan/inspiration сдвинуты на одну вниз. После 0.2.4b (4.50.0) —
    # добавлен backpack_skill в самый низ. После 0.2.4h (4.28) — добавлен
    # trader в money trilogy (позиция 11), bank/inspiration/backpack
    # сдвинуты на одну вниз. После 0.2.4i (4.21) — добавлен
    # energy_regen_skill сразу после energy_max_skill (позиция 3),
    # все остальные сдвинуты на одну вниз. После 0.2.4j (4.22) —
    # добавлены 3 energy_optimization_* (adventure/gym/work) после
    # move_optimization_*, остальные сдвинуты ещё на 3 вниз.
    assert keys == [
        "stamina", "energy_max_skill", "energy_regen_skill",
        "speed_skill", "luck_skill",
        "move_optimization_adventure", "move_optimization_gym",
        "move_optimization_work",
        "energy_optimization_adventure", "energy_optimization_gym",
        "energy_optimization_work",
        "neatness_in_using_things",
        "money_saving", "earnings_boost", "trader",
        "banking_interest_rate", "loan_capacity", "loan_interest_reduction",
        "inspiration",
        "backpack_skill",
        # 4.60 — Forge resource-saving + quality skills (в самом низу)
        "forge_steps_saving", "forge_money_saving", "forge_repair_quality",
        # 4.59.4 — Forge speed skill
        "forge_speed",
    ]


def test_build_gym_skills_energy_max_skill_now_available():
    """После 0.2.1g — energy_max_skill больше не помечен available=False."""
    from web.main import _build_gym_skills
    state = _state_for_gym()
    skills = _build_gym_skills(state)
    energy_max = next(s for s in skills if s["key"] == "energy_max_skill")
    assert energy_max["available"] is True
    assert energy_max["unavailable_reason"] is None


def test_build_gym_skills_can_afford_flag():
    """С 10к шагов + 20 эн + 200 $ должно хватать на stamina (1000/5/10),
    но не на higher-cost навыки. На stamina can_afford=True, на forwarder-style
    высокие пороги нет (но в gym нет такого, все начальные стоимости одинаковы)."""
    from web.main import _build_gym_skills
    state = _state_for_gym()
    skills = _build_gym_skills(state)
    stamina = next(s for s in skills if s["key"] == "stamina")
    assert stamina["can_afford"] is True
    assert stamina["missing"] == {}


def test_build_gym_skills_missing_resources_listed():
    from web.main import _build_gym_skills
    state = _state_for_gym(steps=100, energy=2, money=5)
    skills = _build_gym_skills(state)
    stamina = next(s for s in skills if s["key"] == "stamina")
    assert stamina["can_afford"] is False
    assert stamina["missing"]["steps"] == 900   # 1000 - 100
    assert stamina["missing"]["energy"] == 3    # 5 - 2
    assert stamina["missing"]["money"] == 5     # 10 - 5


def test_validate_and_apply_training_unknown_skill():
    from web.main import _validate_and_apply_training
    state = _state_for_gym()
    err = _validate_and_apply_training(state, "ceo")
    assert err is not None
    assert "Неизвестный" in err


def test_validate_and_apply_training_already_active():
    from web.main import _validate_and_apply_training
    state = _state_for_gym()
    state.training.active = True
    state.training.skill_name = "luck_skill"
    state.training.time_end = datetime.now() + timedelta(minutes=10)
    err = _validate_and_apply_training(state, "stamina")
    assert err is not None
    assert "уже идёт" in err.lower()


def test_validate_and_apply_training_success():
    from web.main import _validate_and_apply_training
    state = _state_for_gym()
    err = _validate_and_apply_training(state, "luck_skill")
    assert err is None
    assert state.training.active is True
    assert state.training.skill_name == "luck_skill"


def test_dashboard_context_provides_work_add_hour_options_when_active():
    """В _dashboard_context'е при активной смене work_add_hour_options
    содержит pre-computed данные для текущей вакансии."""
    state = _state_for_work(steps_can_use=4000, energy=40)
    state.work.active = True
    state.work.work_type = "watchman"  # 200 ш/ч, 4 эн/ч, 2 $/ч
    state.work.salary = 2
    state.work.hours = 1
    state.work.start = datetime.now() - timedelta(minutes=30)
    state.work.end = datetime.now() + timedelta(hours=1)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Энергия на рендере регенится до energy_max (50): max = min(4000/200,
    # 50/4) = 12 → 8 почасовых кнопок + «Max» на 12 ч.
    import re
    btns = re.findall(r'name="hours" value="(\d+)"', body)
    assert btns == ["1", "2", "3", "4", "5", "6", "7", "8", "12"]
    # Последняя почасовая кнопка — 8h, формула *8.
    assert "+8h 🕑 8h · 🏃 -1600 · 🔋 -32 · 💰 +16" in body
    assert "Max · +12h 🕑 12h · 🏃 -2400 · 🔋 -48 · 💰 +24.00" in body


# ===== Work: кнопка «Max» (0.2.7l) =====

def _watchman_form(body: str) -> str:
    section = body[body.find('id="work"'):]
    start = section.find('value="watchman"')
    return section[start:section.find('</form>', start)]


@pytest.mark.parametrize('steps, expected', [
    (600, ["1", "2", "3"]),                                   # максимум 3 ч
    (1600, ["1", "2", "3", "4", "5", "6", "7", "8"]),         # максимум ровно 8 ч
])
def test_work_no_max_button_when_max_is_8_or_less(steps, expected):
    """Максимум <= 8 ч: только почасовые кнопки, «Max» не показывается."""
    state = _state_for_work(steps_can_use=steps, energy=50)   # watchman 200 ш/ч
    _setup_state(state)
    with TestClient(app) as client:
        form = _watchman_form(client.get("/status").text)
    import re
    assert re.findall(r'name="hours" value="(\d+)"', form) == expected
    assert 'data-work-max' not in form


def test_work_max_button_appears_from_9_hours():
    """Максимум 9 ч: 8 почасовых кнопок + «Max · 9h»."""
    state = _state_for_work(steps_can_use=1800, energy=50)
    _setup_state(state)
    with TestClient(app) as client:
        form = _watchman_form(client.get("/status").text)
    import re
    assert re.findall(r'name="hours" value="(\d+)"', form)[-2:] == ["8", "9"]
    assert "Max · 9h" in form


def test_work_add_hours_no_max_button_when_max_is_8_or_less():
    state = _state_for_work(steps_can_use=1000, energy=50)    # +5 ч
    state.work.active = True
    state.work.work_type = "watchman"
    state.work.salary = 2
    state.work.hours = 1
    state.work.start = datetime.now() - timedelta(minutes=30)
    state.work.end = datetime.now() + timedelta(hours=1)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    assert "+5h" in body
    assert 'data-work-max' not in body


def test_work_no_max_button_when_cannot_afford_one_hour():
    state = _state_for_work(steps_can_use=100, energy=50)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    assert 'data-work-max' not in body


def test_work_max_capped_at_24_hours():
    """Ресурсов на 30 ч — «Max» обрезан до WORK_MAX_HOURS (24)."""
    from web.main import _max_work_hours, _max_hour_option
    from work import WORK_MAX_HOURS, Work
    state = _state_for_work(steps_can_use=1_000_000, energy=120)
    req = Work(state).work_requirements['watchman']        # 4 эн/ч → 30 ч по энергии
    assert _max_work_hours(state, req) == WORK_MAX_HOURS == 24
    opt = _max_hour_option(state, req, 24)
    assert (opt["h"], opt["steps"], opt["energy"]) == (24, 4800, 96)
    assert _max_hour_option(state, req, 9)["h"] == 9
    assert _max_hour_option(state, req, 8) is None
    assert _max_hour_option(state, req, 0) is None


def test_web_work_start_with_max_hours_above_8():
    """Клик по «Max» (12 ч) стартует смену на 12 ч одним запросом."""
    state = _state_for_work(steps_can_use=10_000, energy=50)
    _setup_state(state)
    with TestClient(app) as client:
        r = client.post("/web/work/start", data={"work_type": "watchman", "hours": "12"})
    assert r.status_code == 200
    assert state.work.active and state.work.hours == 12
    assert state.steps.used == 12 * 200


def test_api_work_start_rejects_hours_above_resources():
    """24 ч проходит Pydantic, но режется проверкой ресурсов — без мутаций."""
    state = _state_for_work(steps_can_use=10_000, energy=50)
    _setup_state(state)
    with TestClient(app) as client:
        r = client.post("/api/work/start", json={"work_type": "watchman", "hours": 24})
    assert r.json()["ok"] is False
    assert "максимум 12 ч" in r.json()["error"]
    assert not state.work.active
    assert state.steps.used == 0
    assert state.energy == 50


def test_work_shortage_error_reports_optimized_energy():
    """Текст ошибки показывает энергию с учётом навыка экономии (как кнопки),
    а не сырую hours × per_hour."""
    from web.main import _validate_and_apply_work
    state = _state_for_work(steps_can_use=10_000, energy=50)
    state.gym.energy_optimization_work = 25
    err = _validate_and_apply_work(state, "watchman", 24)   # 96 сырых → 72
    assert "72 🔋" in err and "96 🔋" not in err


def test_web_work_click_rendered_max_button_starts_that_shift():
    """Сквозной сценарий: значение из отрисованной кнопки «Max» → POST →
    смена ровно на столько часов."""
    import re
    state = _state_for_work(steps_can_use=10_000, energy=50)
    _setup_state(state)
    with TestClient(app) as client:
        form = _watchman_form(client.get("/status").text)
        max_btn = re.search(r'name="hours" value="(\d+)" data-work-max', form)
        assert max_btn is not None
        hours = int(max_btn.group(1))
        assert hours > 8
        # «Max» — единственная выделенная (не outline) кнопка формы.
        tag = form[form.rfind('<button', 0, max_btn.start()):max_btn.end() + 80]
        assert 'class="outline"' not in tag
        r = client.post("/web/work/start", data={"work_type": "watchman", "hours": str(hours)})
    assert r.status_code == 200
    assert state.work.active and state.work.hours == hours


def test_web_work_form_rejects_hours_out_of_range():
    """Form-путь (без Pydantic): 25 и 0 дают текст ошибки, смена не стартует."""
    state = _state_for_work(steps_can_use=1_000_000, energy=50)
    _setup_state(state)
    with TestClient(app) as client:
        r25 = client.post("/web/work/start", data={"work_type": "watchman", "hours": "25"})
        r0 = client.post("/web/work/start", data={"work_type": "watchman", "hours": "0"})
    assert "Часы должны быть в диапазоне 1-24" in r25.text
    assert "Часы должны быть в диапазоне 1-24" in r0.text
    assert not state.work.active


def test_api_work_add_hours_above_8_and_bound():
    state = _state_for_work(steps_can_use=10_000, energy=50)
    state.work.active = True
    state.work.work_type = "watchman"
    state.work.salary = 2
    state.work.hours = 2
    state.work.start = datetime.now() - timedelta(minutes=30)
    state.work.end = datetime.now() + timedelta(hours=1)
    _setup_state(state)
    with TestClient(app) as client:
        r25 = client.post("/api/work/add_hours", json={"hours": 25})
        r12 = client.post("/api/work/add_hours", json={"hours": 12})
    assert r25.status_code == 422
    assert r12.status_code == 200 and r12.json()["ok"] is True
    assert state.work.hours == 14


def test_web_work_add_hours_with_max_above_8():
    state = _state_for_work(steps_can_use=10_000, energy=50)
    state.work.active = True
    state.work.work_type = "watchman"
    state.work.salary = 2
    state.work.hours = 2
    state.work.start = datetime.now() - timedelta(minutes=30)
    state.work.end = datetime.now() + timedelta(hours=1)
    _setup_state(state)
    with TestClient(app) as client:
        end_before = state.work.end
        r = client.post("/web/work/add_hours", data={"hours": "12"})
    assert r.status_code == 200
    assert state.work.hours == 14
    # Окончание смены сдвинулось на 12 ч (без speed-бонусов).
    assert abs((state.work.end - end_before).total_seconds() - 12 * 3600) < 5


# ===== 4.50.2 — Pending drop UI + endpoints =====

def _make_pending_item(item_type='ring', grade='a-grade', characteristic='luck',
                       bonus=3, quality=80.0, price=120):
    return {
        'item_name': [item_type], 'item_type': [item_type], 'grade': [grade],
        'characteristic': [characteristic], 'bonus': [bonus],
        'quality': [quality], 'price': [price],
    }


def _state_with_pending_and_full_inventory():
    """State с full inventory (10 предметов) + pending=ring."""
    state = GameState.default_new_game()
    state.money = 100.0
    state.inventory = [_make_pending_item(grade='c-grade', bonus=1, price=25)
                       for _ in range(10)]
    state.pending_drop = _make_pending_item(price=120)
    return state


def test_pending_drop_view_inactive_when_no_pending():
    """_build_pending_drop_view: pending=None → active=False, banner=False."""
    from web.main import _build_pending_drop_view
    state = GameState.default_new_game()
    view = _build_pending_drop_view(state)
    assert view == {"active": False, "banner": False, "item": None}


def test_pending_drop_view_banner_always_shown_while_pending():
    """Баннер находки не закрывается вручную: пока pending активен, banner=True."""
    from web.main import _build_pending_drop_view
    state = GameState.default_new_game()
    state.pending_drop = _make_pending_item()
    view = _build_pending_drop_view(state)
    assert view["active"] is True
    assert view["banner"] is True


def test_pending_drop_view_parses_item_fields():
    """_build_pending_drop_view: pending=item → flat parsed dict."""
    from web.main import _build_pending_drop_view
    state = GameState.default_new_game()
    state.pending_drop = _make_pending_item()
    view = _build_pending_drop_view(state)
    assert view["active"] is True
    # sell_price учитывает «Торговец»; при skill=0 (default) == price.
    assert view["item"] == {
        "type": "ring", "grade": "a-grade", "characteristic": "luck",
        "bonus": 3, "quality": 80.0, "price": 120, "sell_price": 120.0,
    }


def test_pending_drop_view_sell_price_applies_trader():
    """sell_price в баннере учитывает навык «Торговец» (как реальная продажа)."""
    from web.main import _build_pending_drop_view
    state = GameState.default_new_game()
    state.gym.trader = 50  # +50% к цене продажи
    state.pending_drop = _make_pending_item(price=120)
    view = _build_pending_drop_view(state)
    assert view["item"]["price"] == 120          # сырая цена не тронута
    assert view["item"]["sell_price"] == 180.0   # 120 × 1.5


def test_dashboard_renders_pending_banner_when_active():
    """GET /status с активным pending → баннер «Найдена находка» в HTML."""
    _setup_state(_state_with_pending_and_full_inventory())
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'id="pending-drop"' in body
    assert "Найдена находка" in body
    # Кнопка sell-new с ценой (format_money, trader skill=0 → 120.00).
    assert "💰 Продать находку (120.00 $)" in body
    assert 'hx-post="/web/drop/sell_new"' in body
    # Кнопки «Отложить» больше нет — баннер не закрывается вручную.
    assert 'hx-post="/web/drop/skip"' not in body
    assert "Отложить" not in body


def test_dashboard_no_banner_when_pending_none():
    """Без pending — баннер отсутствует."""
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'id="pending-drop"' not in body


def test_inventory_section_auto_opens_when_pending_active():
    """При active pending инвентарь раскрывается автоматически (open атрибут)."""
    _setup_state(_state_with_pending_and_full_inventory())
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    inv_start = body.find('id="inventory"')
    inv_section = body[inv_start:inv_start + 3000]
    assert "<details open" in inv_section


def test_inventory_renders_normal_buttons_when_pending():
    """4.50.2 follow-up — при active pending инвентарь показывает ОБЫЧНЫЕ
    кнопки (Надеть/Продать), а не спец-кнопку «Продать + взять находку».
    Освобождение слота авто-подбирает находку через auto_collect_pending_drop."""
    _setup_state(_state_with_pending_and_full_inventory())
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    import re
    # Спец-кнопки sell_existing в инвентаре больше нет.
    assert 'hx-post="/web/drop/sell_existing"' not in body
    # Зато есть обычные sell-кнопки — по одной на каждый из 10 предметов.
    sell_forms = re.findall(r'hx-post="/web/inventory/sell"', body)
    assert len(sell_forms) == 10


def test_inventory_no_sell_keep_buttons_without_pending():
    """Без pending sell-existing кнопок нет."""
    state = GameState.default_new_game()
    state.inventory = [_make_pending_item()]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'hx-post="/web/drop/sell_existing"' not in body


# ----- POST /web/drop/* endpoints -----

def test_post_web_drop_sell_new_resolves_and_returns_fragment():
    """sell_new: pending продан за price, money += price, баннер исчезает."""
    state = _state_with_pending_and_full_inventory()
    initial_money = state.money
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/drop/sell_new")
    assert response.status_code == 200
    assert state.pending_drop is None
    assert state.money == initial_money + 120
    # Pending banner ушёл из обновлённого fragment.
    assert 'id="pending-drop"' not in response.text


def test_post_web_drop_sell_existing_swaps_item():
    """sell_existing: index=0 → item[0] продан, pending в инвентаре."""
    state = _state_with_pending_and_full_inventory()
    initial_money = state.money
    pending = state.pending_drop
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/drop/sell_existing", data={"index": 0})
    assert response.status_code == 200
    assert state.pending_drop is None
    assert state.money == initial_money + 25  # price проданного c-grade
    assert state.inventory[-1] is pending     # pending в конце инвентаря
    assert len(state.inventory) == 10
    assert 'id="pending-drop"' not in response.text


def test_post_web_drop_sell_existing_invalid_index_returns_error():
    """Out-of-range индекс → drop_error в баннере, pending не тронут."""
    state = _state_with_pending_and_full_inventory()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/drop/sell_existing", data={"index": 999})
    assert response.status_code == 200
    assert state.pending_drop is not None  # без мутации
    assert "Неверный индекс" in response.text


def test_post_web_drop_skip_endpoint_removed():
    """Эндпоинт «Отложить» удалён — баннер находки не закрывается вручную."""
    _setup_state(_state_with_pending_and_full_inventory())
    with TestClient(app) as client:
        response = client.post("/web/drop/skip")
    assert response.status_code == 404


# ----- POST /api/drop/* endpoints -----

def test_post_api_drop_sell_new_returns_json():
    """JSON sell_new: ok=True, money обновлён, pending=None."""
    state = _state_with_pending_and_full_inventory()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/drop/sell_new")
    data = response.json()
    assert data == {
        "ok": True,
        "money": 220.0,             # 100 + 120
        "inventory_size": 10,
        "pending_drop": None,
    }


def test_post_api_drop_sell_existing_returns_json():
    """JSON sell_existing: ok=True, inventory_size=10, money обновлён."""
    state = _state_with_pending_and_full_inventory()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/drop/sell_existing", json={"index": 0})
    data = response.json()
    assert data["ok"] is True
    assert data["money"] == 125.0  # 100 + 25 c-grade
    assert data["inventory_size"] == 10
    assert data["pending_drop"] is None


def test_post_api_drop_sell_existing_invalid_index():
    """JSON sell_existing с out-of-range index → 422 + error."""
    state = _state_with_pending_and_full_inventory()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/drop/sell_existing", json={"index": 999})
    assert response.status_code == 422
    assert "Неверный индекс" in response.json()["error"]


def test_post_api_drop_sell_new_no_pending():
    """JSON sell_new при pending=None → 422 + error."""
    _setup_state()  # default state — pending=None
    with TestClient(app) as client:
        response = client.post("/api/drop/sell_new")
    assert response.status_code == 422
    assert "Нет активной находки" in response.json()["error"]


# ----- Auto-collect on render (4.50.2 hook in _dashboard_context) -----

def test_auto_collect_fires_in_dashboard_when_room_freed():
    """Pending существует но cap расширилась через backpack_skill (например игрок
    прокачал в gym): _dashboard_context вызывает auto_collect_pending_drop и
    pending переезжает в инвентарь без UI prompt'а."""
    state = GameState.default_new_game()
    state.inventory = [_make_pending_item(grade='c-grade') for _ in range(10)]
    state.pending_drop = _make_pending_item(grade='a-grade')
    state.gym.backpack_skill = 1  # cap=11 → есть место
    _setup_state(state)

    with TestClient(app) as client:
        response = client.get("/status")
    # auto_collect должен сработать в _dashboard_context.
    assert state.pending_drop is None
    assert len(state.inventory) == 11
    assert 'id="pending-drop"' not in response.text
    # Игрок должен УВИДЕТЬ, что находка подобрана — баннер в session-events.
    assert "Находка подобрана" in response.text


# ----- 4.54.6 — Web STALE response (Form + JSON) -----

def test_web_work_start_returns_stale_fragment_on_concurrent_save(monkeypatch):
    """POST /web/work/start при save_safe STALE → HTML fragment с auto-reload скриптом."""
    from google_sheets_db import GameStateRepo

    # Mock save_safe → STALE (concurrent write detected).
    monkeypatch.setattr(GameStateRepo, "save_safe",
                        lambda self, sd, expected_last_modified: "STALE")
    # И load для diff в _stale_response.
    # autouse fixture уже мокает load для returning {} dict.

    _setup_state(_state_for_work())
    with TestClient(app) as client:
        response = client.post("/web/work/start", data={"work_type": "watchman", "hours": "1"})

    assert response.status_code == 200
    assert 'stale-toast' in response.text
    assert 'Перезагружаю' in response.text
    assert 'window.location.reload' in response.text


def test_api_work_start_returns_409_with_stale_flag(monkeypatch):
    """POST /api/work/start при STALE → 409 + {ok: False, stale: True, diff}."""
    from google_sheets_db import GameStateRepo

    monkeypatch.setattr(GameStateRepo, "save_safe",
                        lambda self, sd, expected_last_modified: "STALE")

    _setup_state(_state_for_work())
    with TestClient(app) as client:
        response = client.post("/api/work/start", json={"work_type": "watchman", "hours": 1})

    assert response.status_code == 409
    payload = response.json()
    assert payload["ok"] is False
    assert payload["stale"] is True
    assert "diff" in payload


def test_web_gym_start_returns_stale_fragment(monkeypatch):
    """POST /web/gym/start при STALE → stale fragment."""
    from google_sheets_db import GameStateRepo

    monkeypatch.setattr(GameStateRepo, "save_safe",
                        lambda self, sd, expected_last_modified: "STALE")

    state = GameState.default_new_game()
    state.steps.today = 5000
    state.steps.can_use = 5000
    state.energy = 50
    state.money = 1000.0
    _setup_state(state)

    with TestClient(app) as client:
        response = client.post("/web/gym/start", data={"skill_name": "stamina"})

    assert response.status_code == 200
    assert 'stale-toast' in response.text


def test_web_level_allocate_returns_stale_fragment(monkeypatch):
    """POST /web/level/allocate при STALE → stale fragment."""
    from google_sheets_db import GameStateRepo

    monkeypatch.setattr(GameStateRepo, "save_safe",
                        lambda self, sd, expected_last_modified: "STALE")

    state = GameState.default_new_game()
    state.char_level.up_skills = 1
    _setup_state(state)

    with TestClient(app) as client:
        response = client.post("/web/level/allocate", data={"skill": "stamina"})

    assert response.status_code == 200
    assert 'stale-toast' in response.text


def test_stale_response_logs_sync_conflict_event(monkeypatch):
    """STALE-flow логирует event sync_conflict с source='web' через log_event."""
    from google_sheets_db import GameStateRepo
    import history

    monkeypatch.setattr(GameStateRepo, "save_safe",
                        lambda self, sd, expected_last_modified: "STALE")

    events = []

    def capture_event(event_type, **payload):
        events.append((event_type, payload))

    monkeypatch.setattr(history, "log_event", capture_event)

    _setup_state(_state_for_work())
    with TestClient(app) as client:
        client.post("/web/work/start", data={"work_type": "watchman", "hours": "1"})

    sync_events = [e for e in events if e[0] == 'sync_conflict']
    assert len(sync_events) >= 1
    payload = sync_events[0][1]
    assert payload.get('source') == 'web'
    assert payload.get('endpoint') == 'work'


# ============================================================================
# 4.48.3 — Web: Adventure (start endpoints + auto-finalize + drop notification)
# ============================================================================


def _state_for_adventure(can_use_steps=5000, energy=50):
    """Helper: state с достаточными ресурсами для walk_easy."""
    s = GameState.default_new_game()
    s.steps.today = can_use_steps
    s.steps.can_use = can_use_steps
    s.energy = energy
    s.date_last_enter = str(datetime.now().date())
    return s


# ----- _build_adventure_view (helper) -----

def test_adventure_view_walk_easy_unlocked_by_default():
    """walk_easy всегда unlocked (no unlock entry)."""
    from web.main import _build_adventure_view
    state = _state_for_adventure()
    _setup_state(state)
    view = _build_adventure_view(state)
    walk_easy = next(a for a in view['adventures'] if a['name'] == 'walk_easy')
    assert walk_easy['locked'] is False
    assert walk_easy['unlock_hint'] is None


def test_adventure_view_walk_locked_until_own_need(monkeypatch):
    """Свой порог прогулки (таблица ADVENTURE_UNLOCK_NEED) по-прежнему работает:
    с порогом 3 район закрыт, пока озеро пройдено 2 раза. С 0.3.0k таблица пуста."""
    import adventure_data
    from web.main import _build_adventure_view
    monkeypatch.setitem(adventure_data.ADVENTURE_UNLOCK_NEED, 'walk_easy', 3)
    state = _state_for_adventure()
    state.adventure.counters['walk_easy'] = 2  # недостаточно
    _setup_state(state)
    view = _build_adventure_view(state)
    walk_normal = next(a for a in view['adventures'] if a['name'] == 'walk_normal')
    assert walk_normal['locked'] is True
    assert 'Прогулка вокруг озера' in walk_normal['unlock_hint']
    # 4.34 — прогресс-формат: 2/3 (67%) + глиф-бар у первой запертой.
    assert '2/3' in walk_normal['unlock_hint']
    assert '67%' in walk_normal['unlock_hint']
    assert walk_normal['unlock_bar'] is not None
    assert '▰▰▱' == walk_normal['unlock_bar']


def test_adventure_view_walk_normal_unlocked_after_first_walk_easy():
    from web.main import _build_adventure_view
    state = _state_for_adventure()
    state.adventure.counters['walk_easy'] = 1
    _setup_state(state)
    view = _build_adventure_view(state)
    walk_normal = next(a for a in view['adventures'] if a['name'] == 'walk_normal')
    assert walk_normal['locked'] is False


def test_adventure_view_progress_bar_only_on_first_locked():
    """4.34 — глиф-бар прогресса только у ПЕРВОЙ запертой прогулки; более
    глубокие запертые показывают «заблокировано» без бара."""
    from web.main import _build_adventure_view
    state = _state_for_adventure()
    state.adventure.counters['walk_easy'] = 0  # всё кроме walk_easy заперто
    _setup_state(state)
    view = _build_adventure_view(state)
    walk_normal = next(a for a in view['adventures'] if a['name'] == 'walk_normal')
    walk_hard = next(a for a in view['adventures'] if a['name'] == 'walk_hard')
    # Первая запертая — бар есть.
    assert walk_normal['locked'] is True
    assert walk_normal['unlock_bar'] == '▱'  # 0/1
    assert '0/1' in walk_normal['unlock_hint']
    # Глубже — бара нет, просто «заблокировано».
    assert walk_hard['locked'] is True
    assert walk_hard['unlock_bar'] is None
    assert walk_hard['unlock_hint'] == 'заблокировано'


def test_adventure_view_can_afford_reflects_resources():
    from web.main import _build_adventure_view
    state = _state_for_adventure(can_use_steps=5000, energy=50)
    _setup_state(state)
    view = _build_adventure_view(state)
    walk_easy = next(a for a in view['adventures'] if a['name'] == 'walk_easy')
    assert walk_easy['can_afford'] is True


def test_adventure_view_can_afford_false_when_insufficient_steps():
    from web.main import _build_adventure_view
    state = _state_for_adventure(can_use_steps=100, energy=50)
    _setup_state(state)
    view = _build_adventure_view(state)
    walk_easy = next(a for a in view['adventures'] if a['name'] == 'walk_easy')
    assert walk_easy['can_afford'] is False
    assert walk_easy['missing']['steps'] > 0


def test_adventure_view_probabilities_contain_at_least_one_grade():
    """compute_grade_probabilities → пары (grade, percent) для template."""
    from web.main import _build_adventure_view
    state = _state_for_adventure()
    _setup_state(state)
    view = _build_adventure_view(state)
    walk_easy = next(a for a in view['adventures'] if a['name'] == 'walk_easy')
    assert len(walk_easy['probabilities']) >= 1
    grade, pct = walk_easy['probabilities'][0]
    assert '%' in pct


def test_adventure_view_grade_labels_use_full_form():
    """Drop labels — полные формы «X-Grade» / «S+ Grade», не одиночные буквы.
    Игроку понятнее «B-Grade [29%]» чем «B [29%]» (4.48.3 polish после feedback)."""
    from web.main import _build_adventure_view
    state = _state_for_adventure()
    _setup_state(state)
    view = _build_adventure_view(state)
    # walk_easy → C-Grade присутствует.
    walk_easy = next(a for a in view['adventures'] if a['name'] == 'walk_easy')
    grade_labels = [g for g, _ in walk_easy['probabilities']]
    assert 'C-Grade' in grade_labels
    # walk_15k имеет тиры A/B/C/S — проверяем что несколько полных меток.
    state.adventure.counters['walk_hard'] = 3  # unlock walk_15k
    view = _build_adventure_view(state)
    walk_15k = next(a for a in view['adventures'] if a['name'] == 'walk_15k')
    walk_15k_labels = [g for g, _ in walk_15k['probabilities']]
    # walk_15k drops include B и A as minimum.
    assert any('-Grade' in g for g in walk_15k_labels)
    # Никаких одиночных букв.
    for g in walk_15k_labels:
        assert len(g) > 1, f'Label «{g}» – single char, ожидалась полная форма'


def test_adventure_view_s_plus_grade_uses_space_format():
    """S+ → «S+ Grade» (с пробелом, не «S+-Grade» с двойным дашем)."""
    from web.main import _GRADE_LABELS
    assert _GRADE_LABELS['s+grade'] == 'S+ Grade'
    assert _GRADE_LABELS['c-grade'] == 'C-Grade'
    assert _GRADE_LABELS['b-grade'] == 'B-Grade'
    assert _GRADE_LABELS['a-grade'] == 'A-Grade'
    assert _GRADE_LABELS['s-grade'] == 'S-Grade'


def test_adventure_view_active_flag_when_adventure_running():
    from web.main import _build_adventure_view
    state = _state_for_adventure()
    state.adventure.active = True
    state.adventure.name = 'walk_easy'
    state.adventure.end_ts = datetime.now().timestamp() + 600
    _setup_state(state)
    view = _build_adventure_view(state)
    assert view['active'] is True
    assert view['active_name'] == 'walk_easy'


# ----- _validate_and_apply_adventure -----

def test_validate_apply_adventure_rejects_when_already_active():
    from web.main import _validate_and_apply_adventure
    state = _state_for_adventure()
    state.adventure.active = True
    state.adventure.name = 'walk_easy'
    _setup_state(state)
    err = _validate_and_apply_adventure(state, 'walk_normal')
    assert err is not None
    assert 'уже идёт' in err


def test_validate_apply_adventure_rejects_unknown_name():
    from web.main import _validate_and_apply_adventure
    state = _state_for_adventure()
    _setup_state(state)
    err = _validate_and_apply_adventure(state, 'walk_nonexistent')
    assert err is not None
    assert 'Неизвестное' in err


def test_validate_apply_adventure_rejects_locked():
    from web.main import _validate_and_apply_adventure
    state = _state_for_adventure()
    state.adventure.counters['walk_easy'] = 0
    _setup_state(state)
    err = _validate_and_apply_adventure(state, 'walk_normal')
    assert err is not None
    assert 'Заблокировано' in err


def test_validate_apply_adventure_rejects_insufficient_resources():
    from web.main import _validate_and_apply_adventure
    state = _state_for_adventure(can_use_steps=10, energy=2)
    _setup_state(state)
    err = _validate_and_apply_adventure(state, 'walk_easy')
    assert err is not None
    assert 'Не хватает ресурсов' in err


def test_validate_apply_adventure_success_sets_state():
    from web.main import _validate_and_apply_adventure
    state = _state_for_adventure()
    _setup_state(state)
    err = _validate_and_apply_adventure(state, 'walk_easy')
    assert err is None
    assert state.adventure.active is True
    assert state.adventure.name == 'walk_easy'
    assert state.adventure.end_ts is not None


# ----- POST /web/adventure/start (Form) -----

def test_web_adventure_start_form_success_returns_fragment():
    state = _state_for_adventure()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/adventure/start", data={"adv_name": "walk_easy"})
    assert response.status_code == 200
    assert state.adventure.active is True
    assert state.adventure.name == 'walk_easy'


def test_web_adventure_start_form_locked_shows_error_in_body():
    state = _state_for_adventure()
    state.adventure.counters['walk_easy'] = 0
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/adventure/start", data={"adv_name": "walk_normal"})
    assert response.status_code == 200
    assert 'Заблокировано' in response.text
    assert state.adventure.active is False


# ----- 0.3.0o: находка ждёт решения – прогулку не начать -----

def _waiting_find(item_type="ring", grade="s-grade"):
    return {"item_name": ["Кольцо"], "item_type": [item_type], "grade": [grade],
            "characteristic": ["speed_skill"], "bonus": [4], "quality": [40.0], "price": [60]}


def _fill_inventory(state):
    from bonus import backpack_capacity
    state.inventory = [{"item_name": ["Шлем"], "item_type": ["helmet"], "grade": ["c-grade"],
                        "characteristic": ["stamina"], "bonus": [1], "quality": [50.0], "price": [25]}
                       for _ in range(backpack_capacity(state))]


def test_adventure_cannot_start_while_a_find_is_waiting():
    """Решение владельца: пока находка с прошлой прогулки ждёт (инвентарь был
    полон), новую начать нельзя – иначе следующая находка продалась бы сама.
    Правило одно для формы, API и обоих интерфейсов; ресурсы не списываются."""
    from adventure_data import ADVENTURE_BLOCKED_BY_FIND_TEXT
    state = _state_for_adventure()
    _fill_inventory(state)
    state.pending_drop = _waiting_find()
    steps, energy = state.steps.can_use, state.energy
    _setup_state(state)
    with TestClient(app) as client:
        form = client.post("/web/adventure/start", data={"adv_name": "walk_easy"})
        v2 = client.post("/web/adventure/start", data={"adv_name": "walk_easy"},
                         headers={"X-2Walks-UI": "v2:adventure"})
        api = client.post("/api/adventure/start", json={"adv_name": "walk_easy"})
    assert state.adventure.active is False
    assert (state.steps.can_use, state.energy) == (steps, energy)
    assert state.pending_drop is not None
    assert ADVENTURE_BLOCKED_BY_FIND_TEXT in form.text and ADVENTURE_BLOCKED_BY_FIND_TEXT in v2.text
    assert api.json()["ok"] is False and api.json()["error"] == ADVENTURE_BLOCKED_BY_FIND_TEXT
    # Находку продали – прогулка снова доступна.
    with TestClient(app) as client:
        client.post("/web/drop/sell_new")
        assert state.pending_drop is None
        client.post("/web/adventure/start", data={"adv_name": "walk_easy"})
    assert state.adventure.active is True


def test_v2_adventure_screen_and_tile_show_the_waiting_find():
    """Экран: вместо кнопки «Начать» – причина и неактивная кнопка, формы старта
    нет ни в окне карты, ни в списке. Главный: плитка серая, на значке – тип
    ждущего предмета, плитка остаётся ссылкой на экран."""
    from adventure_data import ADVENTURE_BLOCKED_BY_FIND_TEXT
    state = _state_for_adventure(can_use_steps=50000, energy=200)
    _fill_inventory(state)
    state.pending_drop = _waiting_find("necklace")
    _setup_state(state)
    with TestClient(app) as client:
        screen = client.get("/status", headers={"X-2Walks-UI": "v2:adventure"}).text
        home = client.get("/status", headers=_V2_HEADERS).text
        classic = client.get("/status").text
    assert 'hx-post="/web/adventure/start"' not in screen
    assert screen.count(f'<p class="hint hint-warn walk-blocked">{ADVENTURE_BLOCKED_BY_FIND_TEXT}</p>') >= 2
    assert '<button type="button" class="btn btn-wide" disabled>Начать</button>' in screen
    assert 'id="pending-drop"' in screen                    # плашка находки с кнопками – на месте
    tile = re.search(r'<a class="tile tile-adventure( tile-off)?" href="/adventure">(.*?)</a>', home, re.S)
    assert tile and tile.group(1) == " tile-off"
    assert f'<span class="tile-badge tile-badge-off">📿</span>' in tile.group(2)
    assert home.count("tile-off") == 1                      # остальные плитки не серые
    assert ADVENTURE_BLOCKED_BY_FIND_TEXT in classic and 'hx-post="/web/adventure/start"' not in classic
    # Незнакомый тип находки – значок подарка, а не пустая плашка.
    state.pending_drop = _waiting_find("что-то")
    with TestClient(app) as client:
        home = client.get("/status", headers=_V2_HEADERS).text
    assert f'<span class="tile-badge tile-badge-off">🎁</span>' in home


def test_running_adventure_is_not_touched_by_a_waiting_find():
    """Правило закрывает только СТАРТ. Прогулка, которая уже идёт (например,
    начата до обновления игры), а находка при этом ждёт: плитка показывает
    процент и не серая, прогулка заканчивается как обычно – вторая находка
    при занятом слоте уходит в автопродажу (страховка), первая остаётся ждать."""
    import time as _time
    state = _state_for_adventure(can_use_steps=50000, energy=200)
    _fill_inventory(state)
    waiting = _waiting_find("necklace")
    state.pending_drop = waiting
    now = int(_time.time())
    state.adventure.active = True
    state.adventure.name = "walk_easy"
    state.adventure.start_ts = now - 600
    state.adventure.end_ts = now + 600
    _setup_state(state)
    with TestClient(app) as client:
        home = client.get("/status", headers=_V2_HEADERS).text
        tile = re.search(r'<a class="tile tile-adventure( tile-off)?" href="/adventure">(.*?)</a>', home, re.S)
        assert tile and tile.group(1) is None and "tile-badge-pct" in tile.group(2)
        assert state.adventure.active is True
        # Таймер дошёл – прогулка закрывается, ждущая находка на месте.
        state.adventure.end_ts = now - 1
        assert client.get("/status", headers=_V2_HEADERS).status_code == 200
    assert state.adventure.active is False
    assert state.pending_drop is waiting
    assert state.adventure.counters.get("walk_easy", 0) == 1


def test_adventure_with_full_inventory_warns_but_lets_go():
    """Инвентарь полон, находки нет: идти можно (находка встанет в ожидание), но
    над кнопкой предупреждение. Плитка обычная."""
    from adventure_data import ADVENTURE_FULL_INVENTORY_SHORT, ADVENTURE_FULL_INVENTORY_TEXT
    state = _state_for_adventure(can_use_steps=50000, energy=200)
    _setup_state(state)
    with TestClient(app) as client:
        roomy = client.get("/status", headers={"X-2Walks-UI": "v2:adventure"}).text
    assert ADVENTURE_FULL_INVENTORY_TEXT not in roomy and "walk-blocked" not in roomy
    _fill_inventory(state)
    with TestClient(app) as client:
        screen = client.get("/status", headers={"X-2Walks-UI": "v2:adventure"}).text
        home = client.get("/status", headers=_V2_HEADERS).text
        classic = client.get("/status").text
        assert f'<p class="hint hint-warn walk-full">{ADVENTURE_FULL_INVENTORY_TEXT}</p>' in screen
        assert 'hx-post="/web/adventure/start"' in screen and "walk-blocked" not in screen
        # В окне прогулки на карте – то же одной строкой (кнопка должна остаться на виду).
        assert f'{ADVENTURE_FULL_INVENTORY_SHORT}</p>' in screen and 'class="walk-full-line"' in screen
        assert "tile-off" not in home
        assert ADVENTURE_FULL_INVENTORY_TEXT in classic and 'hx-post="/web/adventure/start"' in classic
        client.post("/web/adventure/start", data={"adv_name": "walk_easy"})
    assert state.adventure.active is True


# ----- POST /api/adventure/start (JSON) -----

def test_api_adventure_start_json_success():
    state = _state_for_adventure()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/adventure/start", json={"adv_name": "walk_easy"})
    assert response.status_code == 200
    payload = response.json()
    assert payload['ok'] is True
    assert payload['adventure']['active'] is True


def test_api_adventure_start_json_already_active_returns_409():
    state = _state_for_adventure()
    state.adventure.active = True
    state.adventure.name = 'walk_easy'
    state.adventure.end_ts = datetime.now().timestamp() + 600
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/adventure/start", json={"adv_name": "walk_normal"})
    assert response.status_code == 409
    payload = response.json()
    assert payload['ok'] is False


def test_api_adventure_start_json_validation_error_returns_422():
    state = _state_for_adventure(can_use_steps=10)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/adventure/start", json={"adv_name": "walk_easy"})
    assert response.status_code == 422
    assert response.json()['ok'] is False


def test_api_adventure_start_json_stale_returns_409(monkeypatch):
    from google_sheets_db import GameStateRepo
    monkeypatch.setattr(GameStateRepo, "save_safe",
                        lambda self, sd, expected_last_modified: "STALE")
    state = _state_for_adventure()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/adventure/start", json={"adv_name": "walk_easy"})
    assert response.status_code == 409
    payload = response.json()
    assert payload.get('stale') is True


# ----- _finalize_adventure_with_drop_capture + drop_notification -----

def test_finalize_does_nothing_when_adventure_not_active():
    from web.main import _finalize_adventure_with_drop_capture
    state = _state_for_adventure()
    state.adventure.active = False
    _setup_state(state)
    _finalize_adventure_with_drop_capture(state)
    assert state.last_adventure_drop is None


def test_finalize_does_nothing_when_end_ts_in_future():
    from web.main import _finalize_adventure_with_drop_capture
    state = _state_for_adventure()
    state.adventure.active = True
    state.adventure.name = 'walk_easy'
    state.adventure.end_ts = datetime.now().timestamp() + 600
    _setup_state(state)
    _finalize_adventure_with_drop_capture(state)
    assert state.adventure.active is True  # still active
    assert state.last_adventure_drop is None


def test_finalize_captures_dropped_item_when_inventory_grows(monkeypatch):
    """adventure_check_done → Drop_Item.item_collect добавляет item в inventory →
    finalize wrapper захватывает его в state.last_adventure_drop."""
    from web.main import _finalize_adventure_with_drop_capture
    from drop import Drop_Item

    state = _state_for_adventure()
    state.adventure.active = True
    state.adventure.name = 'walk_easy'
    state.adventure.end_ts = datetime.now().timestamp() - 1
    _setup_state(state)

    test_item = {
        'item_name': ['helmet'], 'item_type': ['helmet'], 'grade': ['a-grade'],
        'characteristic': ['stamina'], 'bonus': [8],
        'quality': [80.0], 'price': [50],
    }
    def fake_collect(self, hard, state, deferred_events=None):
        state.inventory.append(test_item)
    monkeypatch.setattr(Drop_Item, "item_collect", fake_collect)

    _finalize_adventure_with_drop_capture(state)

    assert state.adventure.active is False  # finalized
    assert state.last_adventure_drop is test_item


def test_finalize_captures_pending_drop_when_inventory_full(monkeypatch):
    """Inventory полон → drop → pending_drop → finalize захватывает pending."""
    from web.main import _finalize_adventure_with_drop_capture
    from drop import Drop_Item

    state = _state_for_adventure()
    state.adventure.active = True
    state.adventure.name = 'walk_easy'
    state.adventure.end_ts = datetime.now().timestamp() - 1
    _setup_state(state)

    pending_item = {
        'item_name': ['ring'], 'item_type': ['ring'], 'grade': ['b-grade'],
        'characteristic': ['luck'], 'bonus': [3],
        'quality': [50.0], 'price': [20],
    }
    def fake_collect(self, hard, state, deferred_events=None):
        state.pending_drop = pending_item
    monkeypatch.setattr(Drop_Item, "item_collect", fake_collect)

    _finalize_adventure_with_drop_capture(state)

    assert state.last_adventure_drop is pending_item


def _session_events_section(body: str) -> str:
    """Вырезает <section id="session-events">…</section> для scoped-ассертов
    (4.48.12.1 — кнопки дропа теперь внутри баннера «Приключение пройдено»,
    а не в отдельной секции; нельзя ловить wear/sell из секций инвентаря)."""
    start = body.find('id="session-events"')
    if start == -1:
        return ''
    end = body.find('</section>', start)
    return body[start:end if end != -1 else None]


def test_adventure_done_banner_shows_drop_result():
    """4.48.12.1 — баннер «Приключение пройдено» показывает итог дропа inline."""
    state = _state_for_adventure()
    item = {
        'item_name': ['helmet'], 'item_type': ['helmet'], 'grade': ['a-grade'],
        'characteristic': ['stamina'], 'bonus': [8], 'quality': [80.0], 'price': [50],
    }
    state.inventory = [item]
    state.push_session_event(
        'adventure_done', name='walk_easy',
        drop={'disposition': 'inventory', 'item_type': 'helmet',
              'grade': 'a-grade', 'characteristic': 'stamina', 'bonus': 8,
              'quality': 80.0, 'price': 50},
        drop_ref=item)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    sec = _session_events_section(body)
    assert 'Приключение пройдено' in sec
    assert 'Нашли' in sec
    assert 'Helmet' in sec


def test_adventure_done_banner_shows_nothing_found():
    """4.48.12.1 — drop=None → баннер пишет «Находок нет»."""
    state = _state_for_adventure()
    state.push_session_event('adventure_done', name='walk_easy',
                             drop=None, drop_ref=None)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    sec = _session_events_section(body)
    assert 'Приключение пройдено' in sec
    assert 'Находок нет' in sec
    assert '/web/equipment/wear' not in sec


# ----- 4.48.12: session-events баннеры завершения активностей -----

def test_session_events_long_shift_shows_days_and_total():
    """work_done баннер с долгой сменой показывает дни + всего часов."""
    state = GameState.default_new_game()
    state.push_session_event('work_done', vacancy='factory',
                             hours=1578, earned=3440.04)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    assert 'за 65д 18ч (1578ч)' in body


def test_session_events_banner_renders_work_and_level():
    """Баннеры work_done + level_up рендерятся с текстом и кнопкой allocate."""
    state = GameState.default_new_game()
    state.push_session_event('work_done', vacancy='factory', hours=4, earned=20.0)
    state.push_session_event('level_up', from_level=5, to_level=6, points_gained=1)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    assert 'Смена завершена' in body
    assert 'за 4ч' in body  # <1 дня → просто часы
    assert 'Завод' in body  # _WORK_DISPLAY title для factory
    assert 'Повышение уровня' in body
    assert '5 → 6' in body
    # level_up имеет кнопку «Распределить» (action=allocate).
    assert 'Распределить' in body
    # dismiss-кнопки присутствуют (по id).
    assert '/web/notifications/dismiss' in body


def test_session_events_skill_upgrade_shows_from_to():
    """skill_upgraded баннер показывает честный from→to и название навыка."""
    state = GameState.default_new_game()
    state.push_session_event('skill_upgraded', skill='stamina',
                             from_level=5, to_level=6)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    assert 'Обучение завершено' in body
    assert 'Stamina' in body
    assert '5 → 6' in body


def test_session_events_dismiss_one_removes_by_id():
    """POST /web/notifications/dismiss убирает одно уведомление по id."""
    state = GameState.default_new_game()
    e1 = state.push_session_event('work_done', vacancy='factory', hours=4, earned=20.0)
    e2 = state.push_session_event('level_up', from_level=1, to_level=2, points_gained=1)
    _setup_state(state)
    with TestClient(app) as client:
        resp = client.post("/web/notifications/dismiss", data={"id": e1['id']})
    assert resp.status_code == 200
    remaining = [e['id'] for e in game.state.session_events]
    assert remaining == [e2['id']]
    # Оставшийся баннер всё ещё в выдаче.
    assert 'Повышение уровня' in resp.text


def test_session_events_dismiss_all_clears():
    """POST /web/notifications/dismiss_all очищает буфер целиком."""
    state = GameState.default_new_game()
    state.push_session_event('work_done', vacancy='factory', hours=4, earned=20.0)
    state.push_session_event('level_up', from_level=1, to_level=2, points_gained=1)
    _setup_state(state)
    with TestClient(app) as client:
        resp = client.post("/web/notifications/dismiss_all")
    assert resp.status_code == 200
    assert game.state.session_events == []


def test_api_notifications_dismiss_by_id_and_all():
    """JSON dismiss: по id и (id=None) все."""
    state = GameState.default_new_game()
    e1 = state.push_session_event('work_done', vacancy='factory', hours=4, earned=20.0)
    state.push_session_event('level_up', from_level=1, to_level=2, points_gained=1)
    _setup_state(state)
    with TestClient(app) as client:
        r1 = client.post("/api/notifications/dismiss", json={"id": e1['id']})
        assert r1.json() == {"ok": True, "remaining": 1}
        r2 = client.post("/api/notifications/dismiss", json={})
        assert r2.json() == {"ok": True, "remaining": 0}
    assert game.state.session_events == []


def test_adventure_done_banner_has_wear_and_sell_buttons():
    """4.48.12.1 — баннер дропа показывает Надеть/Продать когда предмет в инвентаре."""
    state = _state_for_adventure()
    item = {
        'item_name': ['helmet'], 'item_type': ['helmet'], 'grade': ['a-grade'],
        'characteristic': ['stamina'], 'bonus': [8], 'quality': [80.0], 'price': [50],
    }
    state.inventory = [item]
    state.push_session_event(
        'adventure_done', name='walk_easy',
        drop={'disposition': 'inventory', 'item_type': 'helmet',
              'grade': 'a-grade', 'characteristic': 'stamina', 'bonus': 8,
              'quality': 80.0, 'price': 50},
        drop_ref=item)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    sec = _session_events_section(body)
    assert 'Надеть' in sec
    assert 'Продать' in sec
    assert '/web/equipment/wear' in sec
    assert '/web/inventory/sell' in sec


def test_adventure_done_banner_ring_shows_two_finger_buttons():
    """4.48.12.1 — кольцо в баннере дропа даёт две кнопки (палец 1 / палец 2)."""
    state = _state_for_adventure()
    ring = {
        'item_name': ['ring'], 'item_type': ['ring'], 'grade': ['a-grade'],
        'characteristic': ['luck'], 'bonus': [3], 'quality': [80.0], 'price': [60],
    }
    state.inventory = [ring]
    state.push_session_event(
        'adventure_done', name='walk_easy',
        drop={'disposition': 'inventory', 'item_type': 'ring',
              'grade': 'a-grade', 'characteristic': 'luck', 'bonus': 3,
              'quality': 80.0, 'price': 60},
        drop_ref=ring)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    sec = _session_events_section(body)
    assert 'finger_01' in sec
    assert 'finger_02' in sec
    assert 'На палец 1' in sec


def test_adventure_done_banner_no_buttons_when_item_not_in_inventory():
    """4.48.12.1 — если находка ушла в pending/продана (нет в инвентаре) —
    итог показывается, но без кнопок Надеть/Продать (drop_ref не в инвентаре)."""
    state = _state_for_adventure()
    item = {
        'item_name': ['helmet'], 'item_type': ['helmet'], 'grade': ['a-grade'],
        'characteristic': ['stamina'], 'bonus': [8], 'quality': [80.0], 'price': [50],
    }
    state.inventory = []  # предмет НЕ в инвентаре (например в pending_drop)
    state.push_session_event(
        'adventure_done', name='walk_easy',
        drop={'disposition': 'pending', 'item_type': 'helmet',
              'grade': 'a-grade', 'characteristic': 'stamina', 'bonus': 8,
              'quality': 80.0, 'price': 50},
        drop_ref=None)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    sec = _session_events_section(body)
    assert 'Нашли' in sec
    assert '/web/equipment/wear' not in sec


def test_session_events_survive_status_render():
    """4.48.12 — баннеры НЕ чистятся на обычном render (только по явному dismiss)."""
    state = GameState.default_new_game()
    state.push_session_event('work_done', vacancy='factory', hours=4, earned=20.0)
    _setup_state(state)
    with TestClient(app) as client:
        client.get("/status")
        client.get("/status")
    # После двух рендеров уведомление всё ещё на месте.
    assert len(game.state.session_events) == 1


# ----- 4.48.5.1 (0.2.5a): adventure STALE rollback -----

def test_finalize_adventure_stale_rollback(monkeypatch):
    """STALE → adventure rollback: inventory / counters / pending не изменились,
    state.finalize_stale=True, adventure всё ещё active."""
    from web.main import _finalize_adventure_with_drop_capture
    from drop import Drop_Item
    import persistence as _pers

    state = _state_for_adventure()
    state.adventure.active = True
    state.adventure.name = 'walk_easy'
    state.adventure.end_ts = datetime.now().timestamp() - 1
    state.inventory = []
    state.adventure.counters = {'walk_easy': 5}
    _setup_state(state)

    test_item = {
        'item_name': ['helmet'], 'item_type': ['helmet'], 'grade': ['a-grade'],
        'characteristic': ['stamina'], 'bonus': [8],
        'quality': [80.0], 'price': [50],
    }
    def fake_collect(self, hard, state, deferred_events=None):
        state.inventory.append(test_item)
    monkeypatch.setattr(Drop_Item, "item_collect", fake_collect)
    # Override conftest's mock to simulate STALE.
    monkeypatch.setattr(_pers, "save_characteristic", lambda: "STALE")

    _finalize_adventure_with_drop_capture(state)

    # Rollback — adventure ещё active, inventory пустой, counter не изменился.
    assert state.adventure.active is True
    assert state.adventure.name == 'walk_easy'
    assert state.inventory == []
    assert state.adventure.counters.get('walk_easy') == 5
    assert state.last_adventure_drop is None
    # Флаг STALE поднят.
    assert state.finalize_stale is True
    # 4.48.12 — на STALE уведомление adventure_done НЕ добавлено.
    assert state.session_events == []


def test_finalize_adventure_ok_commits(monkeypatch):
    """save → OK: adventure финализирован, drop в inventory, finalize_stale=False."""
    from web.main import _finalize_adventure_with_drop_capture
    from drop import Drop_Item
    import persistence as _pers

    state = _state_for_adventure()
    state.adventure.active = True
    state.adventure.name = 'walk_easy'
    state.adventure.end_ts = datetime.now().timestamp() - 1
    state.inventory = []
    state.adventure.counters = {}
    _setup_state(state)

    test_item = {
        'item_name': ['helmet'], 'item_type': ['helmet'], 'grade': ['a-grade'],
        'characteristic': ['stamina'], 'bonus': [8],
        'quality': [80.0], 'price': [50],
    }
    def fake_collect(self, hard, state, deferred_events=None):
        state.inventory.append(test_item)
    monkeypatch.setattr(Drop_Item, "item_collect", fake_collect)
    monkeypatch.setattr(_pers, "save_characteristic", lambda: "OK")

    _finalize_adventure_with_drop_capture(state)

    # Commit — adventure cleared, drop captured.
    assert state.adventure.active is False
    assert state.adventure.name is None
    assert state.inventory == [test_item]
    assert state.adventure.counters.get('walk_easy') == 1
    assert state.last_adventure_drop is test_item
    assert state.finalize_stale is False
    # 4.48.12 — добавлено уведомление «приключение пройдено» (дроп — отдельно).
    kinds = [e['kind'] for e in state.session_events]
    assert 'adventure_done' in kinds
    adv_ev = next(e for e in state.session_events if e['kind'] == 'adventure_done')
    assert adv_ev['name'] == 'walk_easy'


# ----- 4.48.5.1.1: deferred log_event (no phantom history on STALE) -----

def test_finalize_adventure_logs_deferred_events_on_ok(monkeypatch):
    """4.48.5.1.1 — на OK commit отложенные события (drop + adventure_done)
    логируются ПОСЛЕ save (через emit_or_defer буфер)."""
    from web.main import _finalize_adventure_with_drop_capture
    from drop import Drop_Item
    import history as _hist
    import persistence as _pers
    logged: list = []
    monkeypatch.setattr(_hist, "log_event", lambda t, **p: logged.append((t, p)))

    state = _state_for_adventure()
    state.adventure.active = True
    state.adventure.name = 'walk_easy'
    state.adventure.end_ts = datetime.now().timestamp() - 1
    state.inventory = []
    state.adventure.counters = {}
    _setup_state(state)

    test_item = {
        'item_name': ['helmet'], 'item_type': ['helmet'], 'grade': ['a-grade'],
        'characteristic': ['stamina'], 'bonus': [8], 'quality': [80.0], 'price': [50],
    }
    def fake_collect(self, hard, state, deferred_events=None):
        state.inventory.append(test_item)
        from history import emit_or_defer
        emit_or_defer(deferred_events, 'drop', adventure=hard)
    monkeypatch.setattr(Drop_Item, "item_collect", fake_collect)
    monkeypatch.setattr(_pers, "save_characteristic", lambda: "OK")

    _finalize_adventure_with_drop_capture(state)

    types = [t for t, _ in logged]
    assert 'drop' in types
    assert 'adventure_done' in types


def test_finalize_adventure_no_phantom_log_on_stale(monkeypatch):
    """4.48.5.1.1 — на STALE rollback'е отложенные события НЕ логируются
    (нет phantom-записей в history → не искажают triumph-backfill)."""
    from web.main import _finalize_adventure_with_drop_capture
    from drop import Drop_Item
    import history as _hist
    import persistence as _pers
    logged: list = []
    monkeypatch.setattr(_hist, "log_event", lambda t, **p: logged.append((t, p)))

    state = _state_for_adventure()
    state.adventure.active = True
    state.adventure.name = 'walk_easy'
    state.adventure.end_ts = datetime.now().timestamp() - 1
    state.inventory = []
    state.adventure.counters = {'walk_easy': 5}
    _setup_state(state)

    test_item = {
        'item_name': ['helmet'], 'item_type': ['helmet'], 'grade': ['a-grade'],
        'characteristic': ['stamina'], 'bonus': [8], 'quality': [80.0], 'price': [50],
    }
    def fake_collect(self, hard, state, deferred_events=None):
        state.inventory.append(test_item)
        from history import emit_or_defer
        emit_or_defer(deferred_events, 'drop', adventure=hard)
    monkeypatch.setattr(Drop_Item, "item_collect", fake_collect)
    monkeypatch.setattr(_pers, "save_characteristic", lambda: "STALE")

    _finalize_adventure_with_drop_capture(state)

    assert logged == []  # ни drop, ни adventure_done — claim откатан
    assert state.finalize_stale is True


def test_emit_or_defer_buffers_when_list_passed(monkeypatch):
    """4.48.5.1.1 — emit_or_defer: список → буфер (без log_event); None → лог сразу."""
    import history as _hist
    logged: list = []
    monkeypatch.setattr(_hist, "log_event", lambda t, **p: logged.append((t, p)))

    buf: list = []
    _hist.emit_or_defer(buf, 'drop', adventure='walk_easy')
    assert buf == [('drop', {'adventure': 'walk_easy'})]
    assert logged == []  # в буфер, не в лог

    _hist.emit_or_defer(None, 'drop', adventure='walk_easy')
    assert logged == [('drop', {'adventure': 'walk_easy'})]  # сразу в лог


# ----- 4.48.5.1: web endpoint returns STALE response when finalize_stale=True -----

def test_dashboard_returns_stale_full_page_when_finalize_stale_set():
    """GET / при state.finalize_stale=True → STALE full-page response (с
    auto-reload script), а не обычный dashboard."""
    state = GameState.default_new_game()
    state.finalize_stale = True
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/classic")
    body = response.text
    assert 'Финализация прервана' in body or 'Перезагружаю' in body
    assert 'window.location.reload' in body
    # После рендера флаг должен быть сброшен.
    assert game.state.finalize_stale is False


def test_status_fragment_returns_stale_fragment_when_finalize_stale_set():
    """GET /status при state.finalize_stale=True → fragment STALE response
    (для HTMX swap), а не обычный fragment."""
    state = GameState.default_new_game()
    state.finalize_stale = True
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'stale-toast' in body or 'обновлено извне' in body
    assert 'window.location.reload' in body
    assert game.state.finalize_stale is False


def test_drop_notification_banner_absent_when_none():
    state = _state_for_adventure()
    state.last_adventure_drop = None
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'Из приключения выпало' not in body


def test_drop_notification_cleared_after_steps_mutation():
    """Banner исчезает после первого успешного mutation (steps submit)."""
    state = _state_for_adventure()
    state.last_adventure_drop = {
        'item_name': ['helmet'], 'item_type': ['helmet'], 'grade': ['a-grade'],
        'characteristic': ['stamina'], 'bonus': [8],
        'quality': [80.0], 'price': [50],
    }
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/steps",
                               data={"steps": str(state.steps.today + 100)})
    assert state.last_adventure_drop is None
    assert 'Из приключения выпало' not in response.text


def test_drop_notification_cleared_after_work_mutation():
    """Banner исчезает после mutation через _persist_and_handle_stale (work_start)."""
    state = _state_for_adventure(can_use_steps=10000, energy=100)
    state.last_adventure_drop = {
        'item_name': ['ring'], 'item_type': ['ring'], 'grade': ['c-grade'],
        'characteristic': ['luck'], 'bonus': [1],
        'quality': [40.0], 'price': [10],
    }
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/work/start",
                               data={"work_type": "watchman", "hours": "1"})
    assert state.last_adventure_drop is None
    assert 'Из приключения выпало' not in response.text


# ----- Adventure section rendering -----

def test_adventure_section_shows_locked_with_hint():
    state = _state_for_adventure()
    state.adventure.counters['walk_easy'] = 0
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert '🔒' in body
    assert 'Прогулка вокруг озера' in body
    assert 'Прогулка по району' in body


def test_adventure_section_shows_start_button_for_unlocked_affordable():
    state = _state_for_adventure(can_use_steps=5000, energy=50)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert '▶ Старт' in body
    assert 'walk_easy' in body


def test_adventure_section_shows_summary_when_active():
    state = _state_for_adventure()
    state.adventure.active = True
    state.adventure.name = 'walk_easy'
    state.adventure.end_ts = datetime.now().timestamp() + 600
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert '▶ Старт' not in body
    assert 'идёт' in body


# ============================================================================
# 4.48.6 — Web: Inventory + Equipment (sell / wear / unwear endpoints + views)
# ============================================================================


def _make_inv_item(item_type='ring', grade='a-grade', characteristic='luck',
                   bonus=3, quality=80.0, price=120, item_name=None):
    """Helper: item-dict в legacy list-обёрточном формате (как `_make_item` в test_loadout)."""
    return {
        'item_name': [item_name or item_type],
        'item_type': [item_type],
        'grade': [grade],
        'characteristic': [characteristic],
        'bonus': [bonus],
        'quality': [quality],
        'price': [price],
    }


# ----- _sort_inventory_view -----

def test_sort_inventory_view_default():
    """Default sort = (item_type, characteristic, -bonus)."""
    from web.main import _sort_inventory_view
    inv = [
        _make_inv_item(item_type='ring', bonus=5),
        _make_inv_item(item_type='helmet', bonus=3),
        _make_inv_item(item_type='ring', bonus=10),
    ]
    sorted_pairs = _sort_inventory_view(inv, 'default')
    # helmet < ring alphabetically, ring 10 > ring 5
    assert [p[0] for p in sorted_pairs] == [1, 2, 0]  # helmet, ring-10, ring-5


def test_sort_inventory_view_by_grade():
    """Sort by grade = s+ → s → a → b → c."""
    from web.main import _sort_inventory_view
    inv = [
        _make_inv_item(grade='c-grade'),
        _make_inv_item(grade='s+grade'),
        _make_inv_item(grade='b-grade'),
    ]
    sorted_pairs = _sort_inventory_view(inv, 'grade')
    assert [p[0] for p in sorted_pairs] == [1, 2, 0]  # s+, b, c


def test_sort_inventory_view_by_price_desc():
    from web.main import _sort_inventory_view
    inv = [
        _make_inv_item(price=50),
        _make_inv_item(price=200),
        _make_inv_item(price=100),
    ]
    sorted_pairs = _sort_inventory_view(inv, 'price')
    assert [p[0] for p in sorted_pairs] == [1, 2, 0]  # 200, 100, 50


def test_sort_inventory_view_by_bonus_desc():
    from web.main import _sort_inventory_view
    inv = [
        _make_inv_item(bonus=2),
        _make_inv_item(bonus=8),
        _make_inv_item(bonus=5),
    ]
    sorted_pairs = _sort_inventory_view(inv, 'bonus')
    assert [p[0] for p in sorted_pairs] == [1, 2, 0]


def test_sort_inventory_view_invalid_key_falls_to_default():
    from web.main import _sort_inventory_view
    inv = [_make_inv_item(item_type='ring'), _make_inv_item(item_type='helmet')]
    sorted_pairs = _sort_inventory_view(inv, 'unknown_sort_key')
    # falls to default → helmet first.
    assert [p[0] for p in sorted_pairs] == [1, 0]


def test_sort_inventory_view_preserves_orig_index():
    """orig_index в результате должен соответствовать позиции в исходном inv."""
    from web.main import _sort_inventory_view
    inv = [_make_inv_item(bonus=i) for i in range(5)]
    sorted_pairs = _sort_inventory_view(inv, 'bonus')
    # Bonuses 0,1,2,3,4 → sorted desc → 4,3,2,1,0 → orig_indices 4,3,2,1,0.
    assert [p[0] for p in sorted_pairs] == [4, 3, 2, 1, 0]


# ----- _build_inventory_view -----

def test_inventory_view_includes_sort_metadata():
    from web.main import _build_inventory_view
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item()]
    _setup_state(state)
    view = _build_inventory_view(state, 'grade')
    assert view['current_sort'] == 'grade'
    assert ('default', 'По типу') in view['sort_options']
    assert ('grade', 'По grade (S+ → C)') in view['sort_options']


def test_inventory_view_marks_equipment_items():
    """is_equipment=True для ring/helmet/etc; False для food."""
    from web.main import _build_inventory_view
    state = GameState.default_new_game()
    state.inventory = [
        _make_inv_item(item_type='ring'),
        _make_inv_item(item_type='cheeseburger'),  # food, не equipment
    ]
    _setup_state(state)
    view = _build_inventory_view(state, 'default')
    # default sort: cheeseburger before ring alphabetically.
    items_by_type = {i['item_type']: i for i in view['items']}
    assert items_by_type['ring']['is_equipment'] is True
    assert items_by_type['cheeseburger']['is_equipment'] is False


def test_inventory_view_ring_has_two_eligible_slots():
    from web.main import _build_inventory_view
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item(item_type='ring')]
    _setup_state(state)
    view = _build_inventory_view(state, 'default')
    assert view['items'][0]['eligible_slots'] == ['finger_01', 'finger_02']


def test_inventory_view_non_ring_has_one_eligible_slot():
    from web.main import _build_inventory_view
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item(item_type='helmet')]
    _setup_state(state)
    view = _build_inventory_view(state, 'default')
    assert view['items'][0]['eligible_slots'] == ['head']


def test_inventory_view_applies_trader_to_sell_price():
    """sell_price учитывает trader skill (4.28)."""
    from web.main import _build_inventory_view
    state = GameState.default_new_game()
    state.gym.trader = 50  # +50%
    state.inventory = [_make_inv_item(price=100)]
    _setup_state(state)
    view = _build_inventory_view(state, 'default')
    # 100 * 1.5 = 150
    assert view['items'][0]['sell_price'] == 150.0
    # price_raw остаётся оригинал.
    assert view['items'][0]['price_raw'] == 100


# ----- _build_inventory_view: группировка по типу (вариант C) -----

def test_inventory_view_groups_by_type_canonical_order():
    """groups: типы в каноническом порядке (helmet → necklace → ... → backpack),
    каждая группа с emoji/label/count, пустые типы пропущены."""
    from web.main import _build_inventory_view
    state = GameState.default_new_game()
    state.inventory = [
        _make_inv_item(item_type='shoes'),
        _make_inv_item(item_type='helmet'),
        _make_inv_item(item_type='ring'),
        _make_inv_item(item_type='ring'),
    ]
    _setup_state(state)
    groups = _build_inventory_view(state, 'default')['groups']
    # Канонический порядок: helmet перед ring перед shoes; necklace/t-shirt/backpack отсутствуют.
    assert [g['type'] for g in groups] == ['helmet', 'ring', 'shoes']
    by_type = {g['type']: g for g in groups}
    assert by_type['ring']['count'] == 2
    assert by_type['helmet']['count'] == 1
    assert by_type['ring']['label'] == 'Кольца'
    assert by_type['ring']['emoji'] == '💍'
    # Сумма по группам == плоскому списку.
    assert sum(g['count'] for g in groups) == len(state.inventory)


def test_inventory_view_groups_preserve_sorted_order_within_group():
    """Внутри группы порядок следует выбранной сортировке (по bonus desc)."""
    from web.main import _build_inventory_view
    state = GameState.default_new_game()
    state.inventory = [
        _make_inv_item(item_type='ring', bonus=1),
        _make_inv_item(item_type='ring', bonus=5),
        _make_inv_item(item_type='ring', bonus=3),
    ]
    _setup_state(state)
    groups = _build_inventory_view(state, 'bonus')['groups']
    ring_items = groups[0]['items']
    assert [i['bonus'] for i in ring_items] == [5, 3, 1]


def test_inventory_view_groups_empty_inventory():
    """Пустой инвентарь → groups == []."""
    from web.main import _build_inventory_view
    state = GameState.default_new_game()
    state.inventory = []
    _setup_state(state)
    assert _build_inventory_view(state, 'default')['groups'] == []


def test_inventory_view_groups_unknown_type_fallback():
    """Тип вне канона (food) попадает в fallback-группу в конце с 📦."""
    from web.main import _build_inventory_view
    state = GameState.default_new_game()
    state.inventory = [
        _make_inv_item(item_type='helmet'),
        _make_inv_item(item_type='cheeseburger'),  # не equipment, вне канона
    ]
    _setup_state(state)
    groups = _build_inventory_view(state, 'default')['groups']
    assert groups[0]['type'] == 'helmet'
    assert groups[-1]['type'] == 'cheeseburger'
    assert groups[-1]['emoji'] == '📦'


def test_dashboard_renders_inventory_group_header():
    """Render: при helmet в инвентаре в HTML появляется групповой заголовок
    «Шлемы» и класс inv-group (защита шаблона от регрессии)."""
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item(item_type='helmet')]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/classic").text
    assert "inv-group" in body
    assert "Шлемы" in body


# ----- _build_equipment_view -----

def test_equipment_view_all_slots():
    from web.main import _build_equipment_view
    state = GameState.default_new_game()
    _setup_state(state)
    view = _build_equipment_view(state)
    slot_attrs = [s['slot_attr'] for s in view['slots']]
    # 4.51 — добавлен слот 'back' (рюкзак) → 8 слотов.
    assert slot_attrs == ['head', 'neck', 'torso', 'finger_01',
                          'finger_02', 'legs', 'foots', 'back']


def test_equipment_view_can_unequip_false_for_empty_slot():
    from web.main import _build_equipment_view
    state = GameState.default_new_game()
    _setup_state(state)
    view = _build_equipment_view(state)
    for slot in view['slots']:
        assert slot['item'] is None
        assert slot['can_unequip'] is False


def test_equipment_view_can_unequip_true_when_item_and_inv_not_full():
    from web.main import _build_equipment_view
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(item_type='helmet')
    _setup_state(state)
    view = _build_equipment_view(state)
    head_slot = next(s for s in view['slots'] if s['slot_attr'] == 'head')
    assert head_slot['can_unequip'] is True
    assert head_slot['block_reason'] is None


def test_equipment_view_blocks_unequip_when_inventory_full():
    """Inventory заполнен до cap → can_unequip=False с понятным reason."""
    from web.main import _build_equipment_view
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(item_type='helmet')
    state.inventory = [_make_inv_item() for _ in range(10)]  # 10/10 default cap
    _setup_state(state)
    view = _build_equipment_view(state)
    head_slot = next(s for s in view['slots'] if s['slot_attr'] == 'head')
    assert head_slot['can_unequip'] is False
    assert 'Рюкзак полон' in head_slot['block_reason']
    assert view['inventory_full'] is True


# ----- 4.48.6.1: candidates — «Надеть»/«Заменить» из секции Экипировки -----

def test_equipment_view_candidates_filtered_by_slot_type():
    """Кандидаты слота — только предметы подходящего item_type."""
    from web.main import _build_equipment_view
    state = GameState.default_new_game()
    state.inventory = [
        _make_inv_item(item_type='necklace', characteristic='energy_max', bonus=4),
        _make_inv_item(item_type='helmet', characteristic='stamina', bonus=5),
        _make_inv_item(item_type='ring', characteristic='luck', bonus=2),
    ]
    _setup_state(state)
    view = _build_equipment_view(state)
    by_attr = {s['slot_attr']: s for s in view['slots']}
    assert [c['index'] for c in by_attr['neck']['candidates']] == [0]
    assert [c['index'] for c in by_attr['head']['candidates']] == [1]
    # Кольцо предлагается в оба ring-слота.
    assert [c['index'] for c in by_attr['finger_01']['candidates']] == [2]
    assert [c['index'] for c in by_attr['finger_02']['candidates']] == [2]
    # legs — нет типа в игре, torso/foots/back — нет предметов.
    for attr in ('legs', 'torso', 'foots', 'back'):
        assert by_attr[attr]['candidates'] == []


def test_equipment_view_candidates_sorted_bonus_then_quality():
    """Лучшие кандидаты сверху: bonus desc, потом quality desc."""
    from web.main import _build_equipment_view
    state = GameState.default_new_game()
    state.inventory = [
        _make_inv_item(item_type='necklace', bonus=2, quality=90.0),
        _make_inv_item(item_type='necklace', bonus=4, quality=30.0),
        _make_inv_item(item_type='necklace', bonus=4, quality=70.0),
    ]
    _setup_state(state)
    view = _build_equipment_view(state)
    neck = next(s for s in view['slots'] if s['slot_attr'] == 'neck')
    assert [c['index'] for c in neck['candidates']] == [2, 1, 0]


def test_equipment_candidate_label_format():
    """Label кандидата: имя, короткий grade, bonus+характеристика, качество."""
    from web.main import _equipment_candidate_label
    label = _equipment_candidate_label(_make_inv_item(
        item_type='necklace', grade='s-grade', characteristic='energy_max',
        bonus=4, quality=32.0))
    assert 'Necklace' in label
    assert 'S' in label
    assert '+4 Energy_Max' in label
    assert 'Q 32.0' in label


def test_equipment_candidate_label_backpack_and_broken():
    """Рюкзак — «+N слотов»; broken (quality=0) — префикс 🔨."""
    from web.main import _equipment_candidate_label
    label = _equipment_candidate_label(_make_inv_item(
        item_type='backpack', grade='b-grade', characteristic='backpack_capacity',
        bonus=4, quality=50.0))
    assert '+4 слотов' in label
    broken = _equipment_candidate_label(_make_inv_item(quality=0))
    assert broken.startswith('🔨')


def test_equipment_empty_slot_with_candidates_renders_wear_form():
    """Пустой слот с кандидатами → select + «Надеть» вместо «— пусто —»."""
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item(item_type='necklace',
                                      characteristic='energy_max', bonus=4)]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    eq_section = body.split('<section id="equipment">')[1].split('</section>')[0]
    assert '🧥 Надеть' in eq_section
    assert 'name="inventory_index"' in eq_section
    # Слот neck больше не показывает плейсхолдер (там форма).
    assert eq_section.count('– пусто –') < 8


def test_equipment_occupied_slot_with_candidates_renders_swap_button():
    """Занятый слот с кандидатами → кнопка 🔄 (заменить) рядом со Снять."""
    state = GameState.default_new_game()
    state.equipment.neck = _make_inv_item(item_type='necklace',
                                          characteristic='stamina', bonus=4)
    state.inventory = [_make_inv_item(item_type='necklace',
                                      characteristic='energy_max', bonus=4)]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    eq_section = body.split('<section id="equipment">')[1].split('</section>')[0]
    assert '🔄' in eq_section
    assert '🗑 Снять' in eq_section


def test_equipment_empty_slot_without_candidates_keeps_placeholder():
    """Пустой слот без кандидатов — прежний «— пусто —», без форм."""
    state = GameState.default_new_game()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    eq_section = body.split('<section id="equipment">')[1].split('</section>')[0]
    assert eq_section.count('– пусто –') == 8  # все слоты пустые, инвентарь пуст
    assert '🧥 Надеть' not in eq_section
    assert '🔄' not in eq_section


def test_equipment_wear_from_section_endpoint_flow():
    """Полный flow: POST /web/equipment/wear с select-параметрами надевает в слот."""
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item(item_type='necklace',
                                      characteristic='energy_max', bonus=4)]
    _setup_state(state)
    with TestClient(app) as client:
        resp = client.post("/web/equipment/wear",
                           data={'inventory_index': 0, 'slot_attr': 'neck',
                                 'sort': 'default'})
    assert resp.status_code == 200
    assert state.equipment.neck is not None
    assert state.equipment.neck['characteristic'] == ['energy_max']
    assert state.inventory == []


# ----- _validate_and_apply_sell -----

def test_validate_sell_rejects_invalid_index():
    from web.main import _validate_and_apply_sell
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item()]
    _setup_state(state)
    assert _validate_and_apply_sell(state, -1) is not None
    assert _validate_and_apply_sell(state, 99) is not None


def test_validate_sell_success_removes_item_and_credits_money():
    from web.main import _validate_and_apply_sell
    state = GameState.default_new_game()
    state.money = 1000.0
    state.inventory = [_make_inv_item(price=100)]
    _setup_state(state)
    err = _validate_and_apply_sell(state, 0)
    assert err is None
    assert len(state.inventory) == 0
    assert state.money > 1000.0  # money increased by sell price (with trader)


# ----- _validate_and_apply_wear -----

def test_validate_wear_non_ring_auto_picks_slot():
    """Для helmet — slot_attr=None разрешён, auto = head."""
    from web.main import _validate_and_apply_wear
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item(item_type='helmet')]
    _setup_state(state)
    err = _validate_and_apply_wear(state, 0, slot_attr=None)
    assert err is None
    assert state.equipment.head is not None


def test_validate_wear_ring_requires_explicit_slot():
    """Для ring slot_attr=None → error (нужно явно finger_01 или finger_02)."""
    from web.main import _validate_and_apply_wear
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item(item_type='ring')]
    _setup_state(state)
    err = _validate_and_apply_wear(state, 0, slot_attr=None)
    assert err is not None
    assert 'явный выбор' in err


def test_validate_wear_ring_to_explicit_finger():
    from web.main import _validate_and_apply_wear
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item(item_type='ring')]
    _setup_state(state)
    err = _validate_and_apply_wear(state, 0, slot_attr='finger_02')
    assert err is None
    assert state.equipment.finger_02 is not None
    assert state.equipment.finger_01 is None


def test_validate_wear_rejects_invalid_slot_for_item_type():
    from web.main import _validate_and_apply_wear
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item(item_type='helmet')]
    _setup_state(state)
    err = _validate_and_apply_wear(state, 0, slot_attr='finger_01')
    assert err is not None
    assert 'не подходит' in err


def test_validate_wear_rejects_non_equipment_item():
    """Food items нельзя надевать."""
    from web.main import _validate_and_apply_wear
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item(item_type='cheeseburger')]
    _setup_state(state)
    err = _validate_and_apply_wear(state, 0)
    assert err is not None
    assert 'не является экипировкой' in err


def test_validate_wear_swap_returns_old_to_inventory():
    """Если slot занят — auto-swap (старый → inventory)."""
    from web.main import _validate_and_apply_wear
    state = GameState.default_new_game()
    old = _make_inv_item(item_type='helmet', bonus=2)
    new = _make_inv_item(item_type='helmet', bonus=8)
    state.equipment.head = old
    state.inventory = [new]
    _setup_state(state)
    err = _validate_and_apply_wear(state, 0)
    assert err is None
    assert state.equipment.head is new
    assert old in state.inventory


# ----- _validate_and_apply_unwear -----

def test_validate_unwear_rejects_invalid_slot():
    from web.main import _validate_and_apply_unwear
    state = GameState.default_new_game()
    _setup_state(state)
    err = _validate_and_apply_unwear(state, 'invalid_slot')
    assert err is not None
    assert 'Неверный слот' in err


def test_validate_unwear_rejects_empty_slot():
    from web.main import _validate_and_apply_unwear
    state = GameState.default_new_game()
    _setup_state(state)
    err = _validate_and_apply_unwear(state, 'head')
    assert err is not None
    assert 'пуст' in err


def test_validate_unwear_rejects_when_inventory_full():
    from web.main import _validate_and_apply_unwear
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(item_type='helmet')
    state.inventory = [_make_inv_item() for _ in range(10)]  # at cap
    _setup_state(state)
    err = _validate_and_apply_unwear(state, 'head')
    assert err is not None
    assert 'Рюкзак полон' in err


def test_validate_unwear_success_moves_item_to_inventory():
    from web.main import _validate_and_apply_unwear
    state = GameState.default_new_game()
    helmet = _make_inv_item(item_type='helmet')
    state.equipment.head = helmet
    _setup_state(state)
    err = _validate_and_apply_unwear(state, 'head')
    assert err is None
    assert state.equipment.head is None
    assert helmet in state.inventory


# ----- POST /web/inventory/sell -----

def test_web_inventory_sell_form_success():
    state = GameState.default_new_game()
    state.money = 1000.0
    state.inventory = [_make_inv_item(price=50)]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/inventory/sell",
                               data={"index": "0", "sort": "default"})
    assert response.status_code == 200
    assert len(state.inventory) == 0


def test_api_inventory_sell_json_success():
    state = GameState.default_new_game()
    state.money = 500.0
    state.inventory = [_make_inv_item(price=80)]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/inventory/sell", json={"index": 0})
    assert response.status_code == 200
    assert response.json()['ok'] is True
    assert len(state.inventory) == 0


def test_api_inventory_sell_invalid_index_returns_422():
    state = GameState.default_new_game()
    state.inventory = []
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/inventory/sell", json={"index": 5})
    assert response.status_code == 422


# ----- POST /web/equipment/wear -----

def test_web_equipment_wear_form_non_ring_success():
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item(item_type='helmet')]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/equipment/wear",
                               data={"inventory_index": "0", "slot_attr": "head",
                                     "sort": "default"})
    assert response.status_code == 200
    assert state.equipment.head is not None


def test_api_equipment_wear_ring_explicit_finger_02():
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item(item_type='ring')]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/equipment/wear",
                               json={"inventory_index": 0, "slot_attr": "finger_02"})
    assert response.status_code == 200
    assert state.equipment.finger_02 is not None
    assert state.equipment.finger_01 is None


def test_api_equipment_wear_ring_without_slot_returns_422():
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item(item_type='ring')]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/equipment/wear",
                               json={"inventory_index": 0})
    assert response.status_code == 422


# ----- POST /web/equipment/unwear -----

def test_web_equipment_unwear_form_success():
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(item_type='helmet')
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/equipment/unwear",
                               data={"slot_attr": "head", "sort": "default"})
    assert response.status_code == 200
    assert state.equipment.head is None


def test_api_equipment_unwear_full_inventory_returns_422():
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(item_type='helmet')
    state.inventory = [_make_inv_item() for _ in range(10)]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/equipment/unwear",
                               json={"slot_attr": "head"})
    assert response.status_code == 422
    assert 'Рюкзак полон' in response.json()['error']


# ----- STALE handling -----

def test_api_inventory_sell_stale_returns_409(monkeypatch):
    from google_sheets_db import GameStateRepo
    monkeypatch.setattr(GameStateRepo, "save_safe",
                        lambda self, sd, expected_last_modified: "STALE")
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item(price=50)]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/inventory/sell", json={"index": 0})
    assert response.status_code == 409
    assert response.json().get('stale') is True


# ----- Section rendering -----

def test_inventory_section_renders_sort_dropdown_when_not_empty():
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item()]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'name="sort"' in body
    assert 'По типу' in body  # default label
    assert 'По grade' in body


def test_inventory_section_renders_sell_button():
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item(item_type='ring', price=50)]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert '💰 Продать' in body
    assert '/web/inventory/sell' in body


def test_inventory_section_renders_two_buttons_for_ring():
    """Ring → 2 кнопки 'На палец 1' / 'На палец 2'."""
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item(item_type='ring')]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'На палец 1' in body
    assert 'На палец 2' in body


def test_inventory_section_renders_single_wear_button_for_helmet():
    state = GameState.default_new_game()
    state.inventory = [_make_inv_item(item_type='helmet')]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Один Wear button для helmet, без 'На палец'.
    assert '🧥 Надеть' in body
    assert 'На палец 1' not in body


def test_equipment_section_renders_unwear_button_when_can():
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(item_type='helmet')
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert '🗑 Снять' in body
    assert '/web/equipment/unwear' in body


def test_equipment_section_disables_unwear_when_inventory_full():
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(item_type='helmet')
    state.inventory = [_make_inv_item() for _ in range(10)]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Кнопка показана, но disabled.
    assert 'disabled' in body
    assert 'Рюкзак полон' in body  # warning под кнопками


# ============================================================================
# 4.63.3 — Web UI для optimizer + presets (Phase 3 зонтичной 4.63)
# ============================================================================


# ----- _build_loadout_view -----

def test_loadout_view_includes_four_characteristics():
    from web.main import _build_loadout_view
    state = GameState.default_new_game()
    _setup_state(state)
    view = _build_loadout_view(state)
    keys = [c['key'] for c in view['characteristics']]
    assert keys == ['stamina', 'energy_max', 'speed_skill', 'luck']


def test_loadout_view_current_bonus_reflects_equipment():
    """current_bonus = sum bonuses from equipment по characteristic."""
    from web.main import _build_loadout_view
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(characteristic='stamina', bonus=8)
    state.equipment.torso = _make_inv_item(item_type='t-shirt',
                                            characteristic='stamina', bonus=5)
    state.equipment.foots = _make_inv_item(item_type='shoes',
                                            characteristic='luck', bonus=3)
    _setup_state(state)
    view = _build_loadout_view(state)
    by_key = {c['key']: c for c in view['characteristics']}
    assert by_key['stamina']['current_bonus'] == 13
    assert by_key['luck']['current_bonus'] == 3
    assert by_key['energy_max']['current_bonus'] == 0


def test_loadout_view_empty_presets():
    from web.main import _build_loadout_view
    state = GameState.default_new_game()
    _setup_state(state)
    view = _build_loadout_view(state)
    assert view['presets'] == []


def test_loadout_view_presets_summary_with_bonuses():
    from web.main import _build_loadout_view
    from loadout import save_preset
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(characteristic='stamina', bonus=8)
    state.equipment.torso = _make_inv_item(item_type='t-shirt',
                                            characteristic='luck', bonus=4)
    _setup_state(state)
    save_preset(state, 'training')
    view = _build_loadout_view(state)
    assert len(view['presets']) == 1
    preset = view['presets'][0]
    assert preset['name'] == 'training'
    assert preset['slots_filled'] == 2
    assert preset['bonuses']['stamina'] == 8
    assert preset['bonuses']['luck'] == 4


# ----- _build_optimize_preview -----

def test_optimize_preview_returns_diff_and_bonus_change():
    from web.main import _build_optimize_preview
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(item_type='helmet',
                                            characteristic='energy_max', bonus=3)
    state.inventory = [_make_inv_item(item_type='helmet',
                                       characteristic='energy_max', bonus=10)]
    _setup_state(state)
    preview = _build_optimize_preview(state, 'energy_max')
    assert preview['kind'] == 'optimize'
    assert preview['subject_key'] == 'energy_max'
    assert '🔋' in preview['subject_label']
    # diff должен показывать замену head слота.
    assert any('Голова' in d['slot_label'] for d in preview['diff_items'])
    assert preview['bonus_before'] == 3
    assert preview['bonus_after'] == 10


def test_optimize_preview_empty_diff_when_optimal():
    from web.main import _build_optimize_preview
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(item_type='helmet',
                                            characteristic='stamina', bonus=10)
    _setup_state(state)
    preview = _build_optimize_preview(state, 'stamina')
    assert preview['diff_items'] == []
    assert preview['bonus_before'] == preview['bonus_after']


# ----- _build_preset_preview -----

def test_preset_preview_returns_none_for_unknown_name():
    from web.main import _build_preset_preview
    state = GameState.default_new_game()
    _setup_state(state)
    assert _build_preset_preview(state, 'nonexistent') is None


def test_preset_preview_includes_diff_and_warnings_for_lost_items():
    from web.main import _build_preset_preview
    state = GameState.default_new_game()
    # Preset вручную — содержит item которого нет в pool.
    state.equipment_presets['p1'] = {
        'head': {'item_name': ['lost'], 'item_type': ['helmet'], 'grade': ['s-grade'],
                 'characteristic': ['stamina'], 'bonus': [99], 'quality': [100], 'price': [200]},
        'neck': None, 'torso': None, 'finger_01': None, 'finger_02': None,
        'legs': None, 'foots': None,
    }
    _setup_state(state)
    preview = _build_preset_preview(state, 'p1')
    assert preview is not None
    assert preview['kind'] == 'preset'
    assert len(preview['warnings']) == 1  # lost item warning


# ----- _validate_and_apply_optimize -----

def test_validate_optimize_rejects_unknown_characteristic():
    from web.main import _validate_and_apply_optimize
    state = GameState.default_new_game()
    _setup_state(state)
    err = _validate_and_apply_optimize(state, 'unknown_char')
    assert err is not None
    assert 'Неподдерживаемая' in err


def test_validate_optimize_applies_swap_from_inventory():
    from web.main import _validate_and_apply_optimize
    state = GameState.default_new_game()
    # helmet item_type → попадает в head слот (ring item_type попал бы в finger_01/02).
    weak = _make_inv_item(item_type='helmet', characteristic='stamina', bonus=3)
    strong = _make_inv_item(item_type='helmet', characteristic='stamina', bonus=8)
    state.equipment.head = weak
    state.inventory = [strong]
    _setup_state(state)
    err = _validate_and_apply_optimize(state, 'stamina')
    assert err is None
    assert state.equipment.head is strong
    assert weak in state.inventory


# ----- _validate_and_apply_save_preset / load / delete -----

def test_validate_save_preset_success():
    from web.main import _validate_and_apply_save_preset
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(bonus=5)
    _setup_state(state)
    err = _validate_and_apply_save_preset(state, 'training')
    assert err is None
    assert 'training' in state.equipment_presets


def test_validate_save_preset_rejects_empty_name():
    from web.main import _validate_and_apply_save_preset
    state = GameState.default_new_game()
    _setup_state(state)
    err = _validate_and_apply_save_preset(state, '   ')
    assert err is not None


def test_validate_load_preset_success():
    from web.main import _validate_and_apply_save_preset, _validate_and_apply_load_preset
    state = GameState.default_new_game()
    h1 = _make_inv_item(characteristic='stamina', bonus=5)
    h2 = _make_inv_item(characteristic='energy_max', bonus=8)
    state.equipment.head = h1
    state.inventory = [h2]
    _setup_state(state)
    _validate_and_apply_save_preset(state, 'stamina_load')
    # Swap to h2.
    state.equipment.head = h2
    state.inventory = [h1]
    # Load → back to h1.
    err = _validate_and_apply_load_preset(state, 'stamina_load')
    assert err is None
    assert state.equipment.head is h1


def test_validate_load_preset_unknown_name():
    from web.main import _validate_and_apply_load_preset
    state = GameState.default_new_game()
    _setup_state(state)
    err = _validate_and_apply_load_preset(state, 'missing')
    assert err is not None
    assert 'не найден' in err


def test_validate_delete_preset_success():
    from web.main import _validate_and_apply_save_preset, _validate_and_apply_delete_preset
    state = GameState.default_new_game()
    _setup_state(state)
    _validate_and_apply_save_preset(state, 'p1')
    err = _validate_and_apply_delete_preset(state, 'p1')
    assert err is None
    assert 'p1' not in state.equipment_presets


# ----- POST /web/loadout/* + /web/preset/* -----

def test_web_loadout_preview_returns_fragment_with_preview_banner():
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(characteristic='energy_max', bonus=3)
    state.inventory = [_make_inv_item(characteristic='energy_max', bonus=10)]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/loadout/preview",
                               data={"characteristic": "energy_max"})
    assert response.status_code == 200
    body = response.text
    assert 'Preview оптимизации' in body
    assert '✅ Применить' in body
    assert '❌ Отмена' in body
    # State не мутирован.
    assert state.equipment.head['bonus'] == [3]


def test_web_loadout_optimize_applies_mutation():
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(item_type='helmet',
                                            characteristic='stamina', bonus=3)
    state.inventory = [_make_inv_item(item_type='helmet',
                                       characteristic='stamina', bonus=8)]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/loadout/optimize",
                               data={"characteristic": "stamina"})
    assert response.status_code == 200
    assert state.equipment.head['bonus'] == [8]


def test_web_preset_save_creates_preset():
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(bonus=5)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/preset/save",
                               data={"name": "my_loadout"})
    assert response.status_code == 200
    assert 'my_loadout' in state.equipment_presets


def test_web_preset_delete_removes_preset():
    from loadout import save_preset
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(bonus=5)
    _setup_state(state)
    save_preset(state, 'p1')
    with TestClient(app) as client:
        response = client.post("/web/preset/delete",
                               data={"name": "p1"})
    assert response.status_code == 200
    assert 'p1' not in state.equipment_presets


# ----- POST /api/loadout/* + /api/preset/* -----

def test_api_loadout_optimize_success():
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(item_type='helmet',
                                            characteristic='energy_max', bonus=3)
    state.inventory = [_make_inv_item(item_type='helmet',
                                       characteristic='energy_max', bonus=10)]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/loadout/optimize",
                               json={"characteristic": "energy_max"})
    assert response.status_code == 200
    payload = response.json()
    assert payload['ok'] is True
    assert payload['characteristic'] == 'energy_max'
    assert payload['bonus_after'] == 10


def test_api_loadout_optimize_unknown_char_returns_422():
    state = GameState.default_new_game()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/loadout/optimize",
                               json={"characteristic": "unknown"})
    assert response.status_code == 422


def test_api_preset_save_success():
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(bonus=5)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/preset/save",
                               json={"name": "training"})
    assert response.status_code == 200
    payload = response.json()
    assert payload['ok'] is True
    assert payload['name'] == 'training'
    assert payload['presets_count'] == 1


def test_api_preset_load_unknown_returns_422():
    state = GameState.default_new_game()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/preset/load",
                               json={"name": "missing"})
    assert response.status_code == 422


def test_api_preset_delete_unknown_returns_422():
    state = GameState.default_new_game()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/preset/delete",
                               json={"name": "missing"})
    assert response.status_code == 422


# ----- STALE handling -----

def test_api_loadout_optimize_stale_returns_409(monkeypatch):
    from google_sheets_db import GameStateRepo
    monkeypatch.setattr(GameStateRepo, "save_safe",
                        lambda self, sd, expected_last_modified: "STALE")
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(item_type='helmet',
                                            characteristic='stamina', bonus=3)
    state.inventory = [_make_inv_item(item_type='helmet',
                                       characteristic='stamina', bonus=8)]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/loadout/optimize",
                               json={"characteristic": "stamina"})
    assert response.status_code == 409
    assert response.json().get('stale') is True


# ----- Section rendering -----

def test_loadout_section_renders_characteristic_dropdown():
    state = GameState.default_new_game()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'Auto-Optimizer' in body
    assert 'Stamina' in body
    assert 'Energy Max' in body


def test_loadout_section_renders_save_preset_form():
    state = GameState.default_new_game()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert '💾 Сохранить' in body
    assert '/web/preset/save' in body


def test_loadout_section_shows_no_presets_message_when_empty():
    state = GameState.default_new_game()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'нет сохранённых' in body.lower()


def test_loadout_section_renders_preset_with_load_and_delete():
    from loadout import save_preset
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(characteristic='stamina', bonus=8)
    _setup_state(state)
    save_preset(state, 'training')
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'training' in body
    assert '📥 Preview Load' in body
    assert '🗑 Delete' in body


# ============================================================================
# 4.48.9 — Web: Банк (депозиты + кредиты)
# ============================================================================


def _state_for_bank(money=1000.0, banking=5, loan_capacity=10, loan_reduction=0):
    """Helper: state с unlocked bank skills + money."""
    s = GameState.default_new_game()
    s.money = money
    s.gym.banking_interest_rate = banking
    s.gym.loan_capacity = loan_capacity
    s.gym.loan_interest_reduction = loan_reduction
    s.date_last_enter = str(datetime.now().date())
    return s


# ----- _build_bank_view -----

def test_bank_view_locked_when_no_skills():
    from web.main import _build_bank_view
    state = GameState.default_new_game()  # banking=0, loan_capacity=0
    _setup_state(state)
    view = _build_bank_view(state)
    assert view['can_open_deposit'] is False
    assert view['can_take_loan'] is False
    assert view['locked_reason'] is not None


def test_bank_view_unlocked_when_skills_present():
    from web.main import _build_bank_view
    state = _state_for_bank()
    _setup_state(state)
    view = _build_bank_view(state)
    assert view['can_open_deposit'] is True
    assert view['can_take_loan'] is True
    assert view['locked_reason'] is None


def test_bank_view_rates_reflect_skills():
    from web.main import _build_bank_view
    state = _state_for_bank(banking=10, loan_reduction=20)
    _setup_state(state)
    view = _build_bank_view(state)
    assert view['rate_deposit_pct'] == 10.0  # 0% base + 10/level
    assert view['rate_loan_pct'] == 80.0  # 100% base - 20/level


def test_bank_view_max_loan_amount():
    """max_loan = loan_capacity * 100."""
    from web.main import _build_bank_view
    state = _state_for_bank(loan_capacity=7)
    _setup_state(state)
    view = _build_bank_view(state)
    assert view['max_loan_amount'] == 700
    assert view['loan_available'] == 700  # nothing borrowed


# ----- _validate_and_apply_bank_op -----

def test_bank_op_rejects_unknown_op():
    from web.main import _validate_and_apply_bank_op
    state = _state_for_bank()
    _setup_state(state)
    err = _validate_and_apply_bank_op(state, 'unknown_op', 100)
    assert err is not None
    assert 'Неизвестная' in err


def test_bank_op_deposit_success_moves_money_to_deposit():
    from web.main import _validate_and_apply_bank_op
    state = _state_for_bank(money=500.0)
    _setup_state(state)
    err = _validate_and_apply_bank_op(state, 'deposit', 200)
    assert err is None
    assert state.money == 300.0
    assert state.bank.deposit_amount == 200


def test_bank_op_deposit_rejects_when_skill_zero():
    from web.main import _validate_and_apply_bank_op
    state = GameState.default_new_game()
    state.money = 500.0  # banking=0 still
    _setup_state(state)
    err = _validate_and_apply_bank_op(state, 'deposit', 100)
    assert err is not None
    assert 'Banking Interest Rate' in err


def test_bank_op_deposit_rejects_insufficient_money():
    from web.main import _validate_and_apply_bank_op
    state = _state_for_bank(money=50.0)
    _setup_state(state)
    err = _validate_and_apply_bank_op(state, 'deposit', 100)
    assert err is not None
    assert 'Недостаточно денег' in err


def test_bank_op_deposit_rejects_zero_amount():
    from web.main import _validate_and_apply_bank_op
    state = _state_for_bank()
    _setup_state(state)
    err = _validate_and_apply_bank_op(state, 'deposit', 0)
    assert err is not None
    assert 'положительной' in err


def test_bank_op_deposit_all_moves_wallet_money():
    from web.main import _validate_and_apply_bank_op
    state = _state_for_bank(money=123.45)
    _setup_state(state)
    err = _validate_and_apply_bank_op(state, 'deposit_all')
    assert err is None
    assert state.money == 0
    assert state.bank.deposit_amount == 123.45


def test_bank_op_deposit_all_rejects_empty_wallet():
    from web.main import _validate_and_apply_bank_op
    state = _state_for_bank(money=0.0)
    _setup_state(state)
    err = _validate_and_apply_bank_op(state, 'deposit_all')
    assert err is not None
    assert 'пуст' in err


def test_bank_op_withdraw_success():
    import time as _time
    from web.main import _validate_and_apply_bank_op
    state = _state_for_bank(money=0.0)
    state.bank.deposit_amount = 500.0
    state.bank.deposit_last_interest_ts = _time.time()  # ts=now → accrue=0
    _setup_state(state)
    err = _validate_and_apply_bank_op(state, 'withdraw', 100)
    assert err is None
    assert state.money == 100.0


def test_bank_op_withdraw_rejects_amount_too_large():
    import time as _time
    from web.main import _validate_and_apply_bank_op
    state = _state_for_bank(money=0.0)
    state.bank.deposit_amount = 50.0
    state.bank.deposit_last_interest_ts = _time.time()
    _setup_state(state)
    err = _validate_and_apply_bank_op(state, 'withdraw', 100)
    assert err is not None
    assert 'больше доступного' in err


def test_bank_op_withdraw_all_clears_deposit():
    import time as _time
    import pytest
    from web.main import _validate_and_apply_bank_op
    state = _state_for_bank(money=0.0)
    state.bank.deposit_amount = 250.0
    state.bank.deposit_last_interest_ts = _time.time()
    _setup_state(state)
    err = _validate_and_apply_bank_op(state, 'withdraw_all')
    assert err is None
    # μ-проценты могут добавиться за elapsed между ts и accrue.
    assert state.money == pytest.approx(250.0, abs=0.01)
    assert state.bank.deposit_amount == 0  # withdraw_all всегда чистит


def test_bank_op_take_loan_success():
    from web.main import _validate_and_apply_bank_op
    state = _state_for_bank(money=0.0, loan_capacity=5)
    _setup_state(state)
    err = _validate_and_apply_bank_op(state, 'take_loan', 300)
    assert err is None
    assert state.money == 300.0
    assert state.bank.loan_amount == 300


def test_bank_op_take_loan_rejects_when_no_capacity():
    from web.main import _validate_and_apply_bank_op
    state = GameState.default_new_game()  # loan_capacity=0
    _setup_state(state)
    err = _validate_and_apply_bank_op(state, 'take_loan', 100)
    assert err is not None
    assert 'Loan Capacity' in err


def test_bank_op_take_loan_rejects_when_exceeds_limit():
    from web.main import _validate_and_apply_bank_op
    state = _state_for_bank(loan_capacity=3)  # max=300
    _setup_state(state)
    err = _validate_and_apply_bank_op(state, 'take_loan', 500)
    assert err is not None
    assert 'больше доступного лимита' in err


def test_bank_op_repay_loan_success():
    import time as _time
    import pytest
    from web.main import _validate_and_apply_bank_op
    state = _state_for_bank(money=500.0)
    state.bank.loan_amount = 200.0
    state.bank.loan_last_interest_ts = _time.time()
    _setup_state(state)
    err = _validate_and_apply_bank_op(state, 'repay_loan', 100)
    assert err is None
    assert state.money == 400.0
    # μ-проценты могут накопиться за elapsed между ts и accrue в _repay_loan.
    assert state.bank.loan_amount == pytest.approx(100, abs=0.01)


def test_bank_op_repay_all_clears_loan():
    """repay_all с large money (без проблем с накопленными %% за elapsed)."""
    from web.main import _validate_and_apply_bank_op
    state = _state_for_bank(money=999_999.0)  # достаточно покрыть любые μ-проценты
    state.bank.loan_amount = 200.0
    # ts=now чтобы elapsed=0 → accrue=0.
    import time as _time
    state.bank.loan_last_interest_ts = _time.time()
    _setup_state(state)
    err = _validate_and_apply_bank_op(state, 'repay_all')
    assert err is None
    assert state.bank.loan_amount == 0


def test_bank_op_repay_rejects_no_loan():
    from web.main import _validate_and_apply_bank_op
    state = _state_for_bank()
    _setup_state(state)
    err = _validate_and_apply_bank_op(state, 'repay_loan', 100)
    assert err is not None
    assert 'Нет долга' in err


# ----- POST /web/bank/* -----

def test_web_bank_deposit_form_success():
    """POST через TestClient → render → accrue_deposit добавляет μ-проценты,
    поэтому asserts через `approx` (~1e-9 tolerance)."""
    import pytest
    state = _state_for_bank(money=500.0)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/bank/deposit", data={"amount": "200"})
    assert response.status_code == 200
    assert state.bank.deposit_amount == pytest.approx(200, abs=0.001)


def test_web_bank_take_loan_form_success():
    import pytest
    state = _state_for_bank(money=0.0)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/bank/take_loan", data={"amount": "300"})
    assert response.status_code == 200
    assert state.bank.loan_amount == pytest.approx(300, abs=0.001)


def test_web_bank_withdraw_all_form():
    state = _state_for_bank(money=0.0)
    state.bank.deposit_amount = 150.0
    import time as _time
    state.bank.deposit_last_interest_ts = _time.time()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/web/bank/withdraw_all")
    assert response.status_code == 200
    assert state.bank.deposit_amount == 0  # withdraw_all точно обнуляет
    assert state.money >= 150.0  # μ-проценты могут добавиться, но не отнять


# ----- POST /api/bank/* -----

def test_api_bank_deposit_json_success():
    state = _state_for_bank(money=500.0)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/bank/deposit", json={"amount": 200})
    assert response.status_code == 200
    payload = response.json()
    assert payload['ok'] is True
    assert payload['money'] == 300.0
    assert payload['deposit'] == 200


def test_api_bank_take_loan_returns_money_loan_state():
    state = _state_for_bank(money=0.0)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/bank/take_loan", json={"amount": 250})
    assert response.status_code == 200
    payload = response.json()
    assert payload['money'] == 250.0
    assert payload['loan'] == 250


def test_api_bank_deposit_insufficient_money_returns_422():
    state = _state_for_bank(money=50.0)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/bank/deposit", json={"amount": 100})
    assert response.status_code == 422


def test_api_bank_deposit_zero_amount_returns_422():
    """Pydantic gt=0 rejects 0."""
    state = _state_for_bank()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/bank/deposit", json={"amount": 0})
    assert response.status_code == 422


def test_api_bank_repay_all_no_loan_returns_422():
    state = _state_for_bank()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/bank/repay_all")
    assert response.status_code == 422


# ----- STALE handling -----

def test_api_bank_deposit_stale_returns_409(monkeypatch):
    from google_sheets_db import GameStateRepo
    monkeypatch.setattr(GameStateRepo, "save_safe",
                        lambda self, sd, expected_last_modified: "STALE")
    state = _state_for_bank(money=500.0)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/bank/deposit", json={"amount": 100})
    assert response.status_code == 409
    assert response.json().get('stale') is True


# ----- Section rendering -----

def test_bank_section_renders_summary_for_locked_state():
    state = GameState.default_new_game()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Locked state — summary с замочком + лозунгом про прокачку.
    assert '🏦' in body
    assert '🔒' in body


def test_bank_section_renders_deposit_and_loan_blocks_when_unlocked():
    state = _state_for_bank()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert '💰 Депозит' in body
    assert '💸 Кредит' in body
    assert '/web/bank/deposit' in body
    assert '/web/bank/take_loan' in body


def test_bank_section_hides_withdraw_when_no_deposit():
    """Withdraw кнопки не рендерятся когда депозит=0."""
    state = _state_for_bank()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert '/web/bank/withdraw' not in body


def test_bank_section_hides_repay_when_no_loan():
    state = _state_for_bank()
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert '/web/bank/repay' not in body


def test_bank_section_take_loan_hx_confirm_includes_rate():
    """hx-confirm на take_loan должен показывать rate-инфо в тексте."""
    state = _state_for_bank(loan_reduction=20)  # rate 80%
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'годовых' in body
    assert '80.0%' in body or '80%' in body


# ============================================================================
# 4.61 — Web: warning о low/broken equipped items + 🔨 СЛОМАН marker
# ============================================================================


def _eq_item_with_qual(quality, char='stamina', bonus=5):
    return {'characteristic': [char], 'bonus': [bonus], 'quality': [quality],
            'item_name': ['x'], 'item_type': ['helmet'], 'grade': ['a-grade'], 'price': [50]}


def test_low_quality_warning_absent_when_all_items_full_quality():
    state = GameState.default_new_game()
    state.equipment.head = _eq_item_with_qual(quality=80)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'Сломано:' not in body
    assert 'Требует ремонта:' not in body


def test_low_quality_warning_shows_broken_count_when_broken_equipped():
    state = GameState.default_new_game()
    state.equipment.head = _eq_item_with_qual(quality=0)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'Сломано: 1 предмет' in body
    assert '🔨' in body


def test_low_quality_warning_shows_low_count():
    state = GameState.default_new_game()
    state.equipment.head = _eq_item_with_qual(quality=15)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'Требует ремонта: 1' in body
    assert 'Сломано:' not in body  # quality=15 не broken


def test_equipment_section_marks_broken_item_with_marker():
    """Equipment row для broken item содержит 🔨 СЛОМАН marker + +0 bonus."""
    state = GameState.default_new_game()
    state.equipment.head = _eq_item_with_qual(quality=0, bonus=10)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Marker + bonus override.
    assert '🔨 СЛОМАН' in body
    # +0 вместо +10 для broken item.
    head_section_pos = body.find('Голова:')
    next_row_pos = body.find('Шея:', head_section_pos)
    head_row = body[head_section_pos:next_row_pos]
    assert '+0' in head_row
    assert '+10' not in head_row


def test_equipment_section_shows_full_bonus_for_non_broken_item():
    state = GameState.default_new_game()
    state.equipment.head = _eq_item_with_qual(quality=80, bonus=10)
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    head_section_pos = body.find('Голова:')
    next_row_pos = body.find('Шея:', head_section_pos)
    head_row = body[head_section_pos:next_row_pos]
    # Не сломан → +10, без СЛОМАН marker.
    assert '+10' in head_row
    assert '🔨 СЛОМАН' not in head_row


# ============================================================================
# 4.62.7 — Triumphs Web UI (pinned banner + unclaimed banner + title badge +
# main section с pin/claim/seal/backfill endpoints).
# ============================================================================

def test_dashboard_renders_triumphs_section_at_bottom():
    """4.62.7.1 — Main Triumphs section теперь в самом конце dashboard'а
    после Inventory (перенесена 25.05.2026 — gameplay-блоки приоритетнее
    visible сверху)."""
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/status")
    assert response.status_code == 200
    body = response.text
    inventory_pos = body.find('id="inventory"')
    triumphs_pos = body.find('id="triumphs"')
    # Triumphs ниже inventory.
    assert inventory_pos < triumphs_pos
    # И ниже Bank/Gym/Equipment (все gameplay блоки).
    assert body.find('id="bank"') < triumphs_pos
    assert body.find('id="gym"') < triumphs_pos
    assert body.find('id="equipment"') < triumphs_pos


def test_pinned_banner_visible_when_pinned():
    """При пинне ≥1 triumph'а — banner над Stats."""
    state = GameState.default_new_game()
    state.pinned_triumphs = ['marathoner']
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'id="triumphs-pinned"' in body
    # Marathoner name присутствует в pinned section.
    pinned_pos = body.find('id="triumphs-pinned"')
    pinned_section = body[pinned_pos:pinned_pos + 2000]
    assert 'Marathoner' in pinned_section


def test_pinned_banner_hidden_when_empty():
    """Если ничего не запинено — banner отсутствует."""
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/status")
    assert 'id="triumphs-pinned"' not in response.text


def test_unclaimed_banner_visible_when_queue_nonempty():
    """При unclaimed > 0 — banner с count + claim_all button."""
    state = GameState.default_new_game()
    state.unclaimed_unlocks = [
        {'triumph_id': 'marathoner', 'tier': 1, 'unlocked_ts': 1.0, 'kind': 'triumph'},
        {'triumph_id': 'marathoner', 'tier': 2, 'unlocked_ts': 2.0, 'kind': 'triumph'},
    ]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    assert 'id="triumphs-unclaimed"' in body
    assert 'Достижение выполнено' in body and 'Marathoner – ступени 1–2 из 5' in body
    assert 'закрытых' not in body
    assert '/web/triumphs/claim_all' in body
    # 4.62.7.6 — крестик = серверный dismiss (HTMX POST), а не localStorage.
    assert '/web/triumphs/dismiss_unclaimed' in body


def test_unclaimed_banner_hidden_after_server_dismiss():
    """4.62.7.6 — POST /web/triumphs/dismiss_unclaimed ставит dismissed_date =
    date_last_enter → баннер не рендерится (server-side, переживает refresh)."""
    from datetime import date
    state = GameState.default_new_game()
    state.date_last_enter = str(date.today())
    state.unclaimed_unlocks = [
        {'triumph_id': 'marathoner', 'tier': 1, 'unlocked_ts': 1.0, 'kind': 'triumph'},
    ]
    _setup_state(state)
    with TestClient(app) as client:
        # До dismiss — баннер виден.
        assert 'id="triumphs-unclaimed"' in client.get("/status").text
        # Dismiss.
        resp = client.post("/web/triumphs/dismiss_unclaimed")
        assert resp.status_code == 200
        assert 'id="triumphs-unclaimed"' not in resp.text
        # Поле выставлено + переживает повторный рендер (refresh).
        assert game.state.unclaimed_banner_dismissed_date == str(date.today())
        assert 'id="triumphs-unclaimed"' not in client.get("/status").text


def test_unclaimed_banner_reappears_on_new_day():
    """4.62.7.6 — на rollover (date_last_enter != dismissed_date) баннер виден снова."""
    state = GameState.default_new_game()
    state.date_last_enter = '2026-05-27'
    state.unclaimed_banner_dismissed_date = '2026-05-26'  # скрыт вчера
    state.unclaimed_unlocks = [
        {'triumph_id': 'marathoner', 'tier': 1, 'unlocked_ts': 1.0, 'kind': 'triumph'},
    ]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    assert 'id="triumphs-unclaimed"' in body  # новый день → баннер вернулся


def test_unclaimed_banner_dismissed_round_trip():
    """Новое поле unclaimed_banner_dismissed_date переживает to_dict/from_dict."""
    state = GameState.default_new_game()
    state.unclaimed_banner_dismissed_date = '2026-05-27'
    restored = GameState.from_dict(state.to_dict())
    assert restored.unclaimed_banner_dismissed_date == '2026-05-27'


def test_title_badge_visible_in_stats_header():
    """state.title non-None → badge 👑 <title> в Stats header."""
    state = GameState.default_new_game()
    state.title = 'Marathoner'
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get("/status")
    body = response.text
    # Badge в Stats header.
    stats_pos = body.find('id="stats"')
    stats_section = body[stats_pos:stats_pos + 1500]
    assert '👑 Marathoner' in stats_section


def test_web_pin_toggle_form():
    """POST /web/triumphs/pin — pin/unpin toggle через form."""
    _setup_state()
    state = game.state
    assert state.pinned_triumphs == []
    with TestClient(app) as client:
        # Pin
        r1 = client.post("/web/triumphs/pin", data={"triumph_id": "marathoner"})
        assert r1.status_code == 200
        assert 'marathoner' in state.pinned_triumphs
        # Unpin (toggle)
        r2 = client.post("/web/triumphs/pin", data={"triumph_id": "marathoner"})
        assert r2.status_code == 200
        assert 'marathoner' not in state.pinned_triumphs


def test_web_pin_cap_3_blocked():
    """4-й pin при cap 3 → error message в triumphs_error, state не мутируется."""
    state = GameState.default_new_game()
    state.pinned_triumphs = ['marathoner', 'stamina', 'endurance']
    _setup_state(state)
    with TestClient(app) as client:
        r = client.post("/web/triumphs/pin", data={"triumph_id": "adventurer"})
    assert r.status_code == 200
    # adventurer НЕ добавлен.
    assert 'adventurer' not in state.pinned_triumphs
    assert len(state.pinned_triumphs) == 3
    # Error message в body.
    assert '3 закреплено' in r.text


def test_web_claim_form_one_tier():
    """4.62.7.1 — POST /web/triumphs/claim удаляет ОДИН tier (oldest)."""
    state = GameState.default_new_game()
    state.unclaimed_unlocks = [
        {'triumph_id': 'marathoner', 'tier': 1, 'unlocked_ts': 1.0, 'kind': 'triumph'},
        {'triumph_id': 'marathoner', 'tier': 2, 'unlocked_ts': 2.0, 'kind': 'triumph'},
        {'triumph_id': 'marathoner', 'tier': 3, 'unlocked_ts': 3.0, 'kind': 'triumph'},
    ]
    _setup_state(state)
    with TestClient(app) as client:
        r = client.post(
            "/web/triumphs/claim",
            data={"triumph_id": "marathoner", "kind": "triumph"},
        )
    assert r.status_code == 200
    # Только oldest (tier 1) удалён, tier 2 и 3 остались.
    assert len(state.unclaimed_unlocks) == 2
    remaining_tiers = sorted(e['tier'] for e in state.unclaimed_unlocks)
    assert remaining_tiers == [2, 3]


def test_web_claim_all_form():
    """POST /web/triumphs/claim_all — clear весь queue."""
    state = GameState.default_new_game()
    state.unclaimed_unlocks = [
        {'triumph_id': 'marathoner', 'tier': 1, 'unlocked_ts': 1.0, 'kind': 'triumph'},
        {'triumph_id': 'stamina', 'tier': 2, 'unlocked_ts': 2.0, 'kind': 'triumph'},
    ]
    _setup_state(state)
    with TestClient(app) as client:
        r = client.post("/web/triumphs/claim_all")
    assert r.status_code == 200
    assert state.unclaimed_unlocks == []


def test_api_pin_toggle_json():
    """POST /api/triumphs/pin — JSON Pydantic mirror."""
    _setup_state()
    with TestClient(app) as client:
        r = client.post(
            "/api/triumphs/pin",
            json={"triumph_id": "marathoner"},
        )
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert "marathoner" in data["pinned"]


def test_api_claim_json_one_tier():
    """4.62.7.1 — POST /api/triumphs/claim удаляет ОДИН tier (oldest)."""
    state = GameState.default_new_game()
    state.unclaimed_unlocks = [
        {'triumph_id': 'marathoner', 'tier': 1, 'unlocked_ts': 1.0, 'kind': 'triumph'},
        {'triumph_id': 'marathoner', 'tier': 2, 'unlocked_ts': 2.0, 'kind': 'triumph'},
    ]
    _setup_state(state)
    with TestClient(app) as client:
        r = client.post(
            "/api/triumphs/claim",
            json={"triumph_id": "marathoner", "kind": "triumph"},
        )
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    # 1 tier удалён (oldest=tier 1), tier 2 остался.
    assert data["unclaimed_count"] == 1
    assert state.unclaimed_unlocks[0]['tier'] == 2


def test_api_seal_toggle_rejects_locked():
    """POST /api/triumphs/seal_toggle когда seal locked → 422."""
    _setup_state()
    with TestClient(app) as client:
        r = client.post(
            "/api/triumphs/seal_toggle",
            json={"cat_key": "steps"},
        )
    assert r.status_code == 422
    data = r.json()
    assert data["ok"] is False
    assert 'не открыт' in data["error"]


def test_web_seal_toggle_sets_title_when_unlocked(monkeypatch):
    """Когда seal unlocked → toggle сетит/снимает state.title."""
    import triumphs
    # Mock is_seal_unlocked → True для cat='steps'
    monkeypatch.setattr(triumphs, 'is_seal_unlocked',
                        lambda s, k: True)
    _setup_state()
    state = game.state
    with TestClient(app) as client:
        # Надеть
        r1 = client.post("/web/triumphs/seal_toggle", data={"cat_key": "steps"})
        assert r1.status_code == 200
        assert state.title == 'Marathoner'  # SEALS['steps']['name']
        # Снять (toggle)
        r2 = client.post("/web/triumphs/seal_toggle", data={"cat_key": "steps"})
        assert r2.status_code == 200
        assert state.title is None



# ===== 4.48.11 — Кузница (Repair + Crafting) web =====

def _forge_item(item_type='shoes', grade='a-grade', quality=50.0,
                characteristic='stamina', bonus=3):
    """Item-dict в legacy list-обёртках (для forge web тестов)."""
    return {
        'item_type': [item_type],
        'item_name': [item_type],
        'grade': [grade],
        'characteristic': [characteristic],
        'bonus': [bonus],
        'quality': [quality],
        'price': [int(quality * 1.5)],
    }


def _forge_unlocked_state(**gym_overrides):
    """Состояние с разблокированной Кузницей (forge_steps_saving=1 по умолчанию —
    не влияет на quality-расчёты в repair-тестах) + ресурсы."""
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.gym.forge_steps_saving = 1
    for k, v in gym_overrides.items():
        setattr(state.gym, k, v)
    # today + can_use оба (как _state_for_gym): _dashboard_context
    # пересчитывает can_use из today, иначе ресурсы обнулятся на рендере.
    state.steps.today = 1_000_000
    state.steps.can_use = 1_000_000
    state.money = 1_000_000.0
    state.energy = 100_000
    state.energy_time_stamp = datetime.now().timestamp()
    return state


def test_forge_view_locked_without_skill():
    """Без forge-навыка секция Кузницы показывает locked-сообщение."""
    _setup_state()  # default — все forge-навыки 0
    with TestClient(app) as client:
        body = client.get("/status").text
    assert 'id="forge"' in body
    assert 'Заблокирована' in body


def test_forge_view_unlocked_shows_repair_item():
    """С forge-навыком + повреждённым предметом — он в списке ремонта."""
    state = _forge_unlocked_state()
    state.inventory.append(_forge_item(quality=42.0))
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    assert 'id="forge"' in body
    assert 'Заблокирована' not in body
    assert '/web/forge/repair' in body  # форма ремонта отрисована


def test_web_forge_repair_success():
    """4.59.4.2 — POST /web/forge/repair СТАРТУЕТ таймерный ремонт: списывает
    ресурсы + предмет уходит в кузницу (результат по таймеру, не сразу)."""
    state = _forge_unlocked_state()
    state.inventory.append(_forge_item(quality=50.0))
    _setup_state(state)
    st = game.state
    with TestClient(app) as client:
        # Baseline после первого рендера — can_use уже пересчитан с бонусами
        # (включая live daily +1% за today >= 10k), иначе recompute в POST
        # перекрыл бы стоимость ремонта и assert ниже ложно падал.
        client.get("/status")
        pre_steps = st.steps.can_use
        r = client.post("/web/forge/repair",
                        data={"item_key": "inv:0", "percent": "10"})
    assert r.status_code == 200
    # Предмет ушёл в кузницу, сессия активна, ресурсы списаны (результат позже).
    assert len(st.inventory) == 0
    assert st.forge.active is True
    assert st.forge.op_type == 'repair'
    assert st.forge.payload['item']['quality'][0] == 50.0  # ещё не применено
    assert st.steps.can_use < pre_steps


def test_web_forge_repair_clamps_over_max():
    """percent больше доступного → clamp к max (не падает, стартует на максимум)."""
    state = _forge_unlocked_state()
    # today лимитирует can_use (recompute из today): ~5% (5000 / 990 eff steps)
    state.steps.today = 5_000
    state.steps.can_use = 5_000
    state.inventory.append(_forge_item(quality=10.0))
    _setup_state(state)
    st = game.state
    with TestClient(app) as client:
        r = client.post("/web/forge/repair",
                        data={"item_key": "inv:0", "percent": "99"})
    assert r.status_code == 200
    # Сессия стартовала, percent заклампился к max (< 99).
    assert st.forge.active is True
    assert 1 <= st.forge.payload['percent'] < 99


def test_web_forge_repair_bad_key_shows_error():
    """Невалидный ключ → fragment с ошибкой, без падения."""
    state = _forge_unlocked_state()
    _setup_state(state)
    with TestClient(app) as client:
        r = client.post("/web/forge/repair",
                        data={"item_key": "inv:999", "percent": "5"})
    assert r.status_code == 200
    assert 'не найден' in r.text.lower()


def test_api_forge_repair_success():
    """JSON API: старт ремонта возвращает ok; сессия активна (результат по таймеру)."""
    state = _forge_unlocked_state()
    state.inventory.append(_forge_item(quality=50.0))
    _setup_state(state)
    with TestClient(app) as client:
        r = client.post("/api/forge/repair",
                        json={"item_key": "inv:0", "percent": 10})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert game.state.forge.active is True
    assert game.state.forge.op_type == 'repair'


def test_api_forge_repair_bad_key_returns_422():
    state = _forge_unlocked_state()
    _setup_state(state)
    with TestClient(app) as client:
        r = client.post("/api/forge/repair",
                        json={"item_key": "inv:5", "percent": 5})
    assert r.status_code == 422
    assert r.json()["ok"] is False


def test_web_forge_craft_preview_shows_result():
    """2 идентичных предмета → preview banner с результатом next grade."""
    state = _forge_unlocked_state()
    state.inventory.append(_forge_item(grade='a-grade', quality=60.0, characteristic='luck'))
    state.inventory.append(_forge_item(grade='a-grade', quality=80.0, characteristic='luck'))
    _setup_state(state)
    with TestClient(app) as client:
        r = client.post("/web/forge/craft/preview",
                        data={"item_a": "inv:0", "item_b": "inv:1"})
    assert r.status_code == 200
    assert 'Результат крафта' in r.text
    assert '/web/forge/craft' in r.text  # кнопка Скрафтить


def test_web_forge_craft_preview_same_item_error():
    """Один и тот же предмет дважды → ошибка."""
    state = _forge_unlocked_state()
    state.inventory.append(_forge_item(grade='a-grade', quality=60.0))
    _setup_state(state)
    with TestClient(app) as client:
        r = client.post("/web/forge/craft/preview",
                        data={"item_a": "inv:0", "item_b": "inv:0"})
    assert r.status_code == 200
    assert 'РАЗНЫХ' in r.text


def test_web_forge_craft_success():
    """4.59.4.2 — POST /web/forge/craft СТАРТУЕТ таймерный крафт: 2 источника
    уходят в кузницу, результат (s-grade) появится по таймеру."""
    state = _forge_unlocked_state()
    state.inventory.append(_forge_item(grade='a-grade', quality=60.0, characteristic='luck'))
    state.inventory.append(_forge_item(grade='a-grade', quality=80.0, characteristic='luck'))
    _setup_state(state)
    st = game.state
    with TestClient(app) as client:
        r = client.post("/web/forge/craft",
                        data={"item_a": "inv:0", "item_b": "inv:1"})
    assert r.status_code == 200
    # Источники ушли в кузницу (инвентарь пуст), результат в сессии.
    assert len(st.inventory) == 0
    assert st.forge.active is True
    assert st.forge.op_type == 'craft'
    assert st.forge.payload['result']['grade'][0] == 's-grade'
    assert st.forge.payload['result']['quality'][0] == 70.0  # avg(60,80)


def test_api_forge_craft_splus_cap_returns_422():
    """s+grade нельзя крафтить → 422."""
    state = _forge_unlocked_state()
    state.inventory.append(_forge_item(grade='s+grade', quality=90.0, characteristic='luck'))
    state.inventory.append(_forge_item(grade='s+grade', quality=90.0, characteristic='luck'))
    _setup_state(state)
    with TestClient(app) as client:
        r = client.post("/api/forge/craft",
                        json={"item_a": "inv:0", "item_b": "inv:1"})
    assert r.status_code == 422
    assert r.json()["ok"] is False


# ----- 4.59.4.2 — таймерное поведение web (active session / финализатор) -----

def test_web_forge_blocks_new_op_when_active():
    """При активной forge-сессии новый ремонт отклоняется («занята»)."""
    from forge import start_repair_session
    state = _forge_unlocked_state()
    item = _forge_item(quality=50.0)
    state.inventory.append(item)
    start_repair_session(state, item, 10)  # активная сессия
    _setup_state(state)
    with TestClient(app) as client:
        r = client.post("/web/forge/repair", data={"item_key": "inv:0", "percent": "5"})
    assert r.status_code == 200
    assert 'занята' in r.text.lower()


def test_forge_active_session_renders_and_hides_forms():
    """Активная сессия → блок «⏱ Активные сессии» + forge показывает «Идёт»,
    формы repair/craft скрыты."""
    from forge import start_repair_session
    state = _forge_unlocked_state()
    item = _forge_item(item_type='shoes', grade='a-grade', quality=50.0)
    state.inventory.append(item)
    start_repair_session(state, item, 10)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    assert 'modal-forge-session' in body  # сессия + модалка
    assert 'Идёт' in body
    assert '/web/forge/repair' not in body  # формы скрыты в active-режиме


def test_forge_finalizes_in_dashboard(monkeypatch):
    """Истёкший таймер финализируется в _dashboard_context (GET /status):
    результат применён, сессия очищена."""
    monkeypatch.setattr('persistence.save_characteristic', lambda: "OK")
    from forge import start_repair_session
    import time as _t
    state = _forge_unlocked_state()
    item = _forge_item(item_type='shoes', grade='a-grade', quality=50.0)
    state.inventory.append(item)
    start_repair_session(state, item, 10)
    state.forge.end_ts = _t.time() - 1  # таймер истёк
    _setup_state(state)
    with TestClient(app) as client:
        client.get("/status")  # _dashboard_context → forge_check_done
    st = game.state
    assert st.forge.active is False
    assert len(st.inventory) == 1
    assert st.inventory[0]['quality'][0] == 60.0  # +10 (forge_repair_quality=0 → ×1.0)


# ===== 4.51 — Рюкзак (web display + wear) =====

def _make_backpack_inv(grade='a-grade', quality=80.0):
    from bonus import BACKPACK_GRADE_SLOTS
    return {'item_type': ['backpack'], 'item_name': ['backpack'], 'grade': [grade],
            'characteristic': ['backpack_capacity'], 'bonus': [BACKPACK_GRADE_SLOTS[grade]],
            'quality': [quality], 'price': [int(quality)]}


def test_web_inventory_backpack_shows_slots():
    """Рюкзак в инвентаре показывается как «+N слотов» + кнопка надеть."""
    state = GameState.default_new_game()
    state.inventory = [_make_backpack_inv(grade='a-grade')]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    assert 'слотов' in body
    assert '/web/equipment/wear' in body


def test_web_equipment_wear_backpack_increases_capacity():
    from bonus import backpack_capacity, BASE_BACKPACK_CAPACITY
    state = GameState.default_new_game()
    state.inventory = [_make_backpack_inv(grade='s-grade')]  # +8
    _setup_state(state)
    st = game.state
    with TestClient(app) as client:
        r = client.post("/web/equipment/wear",
                        data={"inventory_index": "0", "slot_attr": "back", "sort": "default"})
    assert r.status_code == 200
    assert st.equipment.back is not None
    assert st.equipment.back['item_type'][0] == 'backpack'
    assert backpack_capacity(st) == BASE_BACKPACK_CAPACITY + 8


def test_web_equipment_view_back_slot_shows_slots():
    state = GameState.default_new_game()
    state.equipment.back = _make_backpack_inv(grade='b-grade')  # +4
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    assert 'Спина' in body
    assert 'слотов' in body


# ----- 4.69: новый интерфейс (с 0.2.7z — по умолчанию на «/»; старый — /classic) -----

def _emo(emoji: str) -> str:
    """Как `ui.mini` выводит эмодзи, когда картинки значка нет (в тестах папка
    картинок пустая)."""
    return f'<span aria-hidden="true">{emoji}</span>'


_V2_HEADERS = {"X-2Walks-UI": "v2"}


def test_v2_home_renders_main_screen():
    _setup_state()
    with TestClient(app) as client:
        response = client.get("/")
    assert response.status_code == 200
    body = response.text
    for label in ("Шаги", "Энергия", "Деньги", "Уровень",
                  "Работа", "Приключение", "Спортзал", "Банк", "Кузница",
                  "Экипировка", "Главная", "Персонаж", "Инвентарь", "Достижения"):
        assert label in body
    assert 'class="tabbar"' in body
    assert '/static/v2/app.css' in body
    assert VERSION in body
    # Старый интерфейс сюда не подмешан.
    assert '📊 Stats' not in body
    assert 'picocss' not in body


def test_v2_home_uses_async_reload_and_shared_guard():
    """Та же модель, что у GET /: shell из памяти + GET /reload, общий JS
    (guard от двойного нажатия, таймеры) подключён из _scripts.html."""
    _setup_state()
    with TestClient(app) as client:
        body = client.get("/").text
    assert 'hx-get="/reload"' in body
    assert 'class="screen-home reloading"' in body
    assert '''hx-headers='{"X-2Walks-UI": "v2", "X-2Walks-Save": "alex"}\'''' in body
    assert 'let mutationInFlight = false;' in body
    assert 'function formatRemaining(seconds)' in body
    assert 'id="save-overlay"' in body


def test_v2_home_does_not_mutate_state(monkeypatch):
    """GET / (новый главный) — read-only (defer_sync): ни Sheets-reload, ни persist."""
    calls = []
    monkeypatch.setattr("web.main.try_reload_state", lambda: calls.append("reload"))
    monkeypatch.setattr("web.main.persist_state_to_cloud", lambda: calls.append("persist"))
    state = GameState.default_new_game()
    state.date_last_enter = "2000-01-01"          # rollover ждёт /reload
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/").text
    assert calls == []
    assert game.state.date_last_enter == "2000-01-01"
    assert 'Начался новый день' in body


def test_v2_header_switches_fragment_for_get_endpoints():
    _setup_state()
    with TestClient(app) as client:
        for path in ("/status", "/reload"):
            new = client.get(path, headers=_V2_HEADERS).text
            old = client.get(path).text
            assert 'class="tabbar"' in new and '📊 Stats' not in new, path
            assert 'class="tabbar"' not in old and '📊 Stats' in old, path


def test_v2_header_switches_fragment_for_mutation_endpoint():
    """Mutation-endpoint'ы про v2 не знают — фрагмент подменяется в единой
    точке рендера. Ошибка валидации шагов показывается в v2-форме."""
    state = GameState.default_new_game()
    state.steps.today = 500
    _setup_state(state)
    with TestClient(app) as client:
        new = client.post("/web/steps", data={"steps": "100"}, headers=_V2_HEADERS).text
        old = client.post("/web/steps", data={"steps": "100"}).text
    assert 'class="tabbar"' in new
    assert 'form-visible' in new and '❌' in new
    assert 'class="tabbar"' not in old
    assert game.state.steps.today == 500


def test_v2_stale_fragment_still_returned():
    """STALE-ответ важнее выбора шаблона: toast + reload, как в старом UI."""
    state = GameState.default_new_game()
    state.finalize_stale = True
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    assert 'window.location.reload' in body
    assert 'class="tabbar"' not in body
    assert game.state.finalize_stale is False


def test_v2_active_work_session_card_and_modal():
    state = _state_for_work()
    state.work.active = True
    state.work.work_type = "watchman"
    state.work.salary = 2
    state.work.hours = 4
    state.work.start = datetime.now() - timedelta(hours=1)
    state.work.end = datetime.now() + timedelta(hours=3)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    assert '<span class="session-sub">Сторож</span>' in body
    assert 'data-open-session-modal="modal-work-session"' in body
    assert 'id="modal-work-session"' in body          # общая модалка подключена
    assert 'class="session session-work"' in body      # сама карточка, не модалка
    assert 'class="bar bar-blue" data-progress-start-ts=' in body
    # Плитка «Работа» — процент идущей смены с сотыми, обновляется общим JS (0.2.9a).
    # Значок — ещё и полоса: заливка `--pct` равна проценту (её же обновляет JS).
    badges = re.findall(r'<span class="tile-badge tile-badge-pct" data-progress-fill style="--pct: (\d+\.\d\d)%">'
                        r'<span data-progress-start-ts="[\d.]+" data-progress-end-ts="[\d.]+">(\d+\.\d\d)</span>%</span>', body)
    assert len(badges) == 1 and badges[0][0] == badges[0][1] and 'идёт</span>' not in body
    scripts = (Path(__file__).resolve().parent.parent / "web" / "templates" / "_scripts.html").read_text(encoding="utf-8")
    assert 'closest("[data-progress-fill]")' in scripts and 'setProperty("--pct"' in scripts


def test_v2_no_sessions_block_when_idle():
    _setup_state()
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    assert 'id="active-sessions"' not in body
    assert 'tile-badge-pct' not in body and 'идёт</span>' not in body


def test_v2_locked_tiles_have_lock_badge():
    """Новая игра: банк и кузница закрыты — на плитках замок."""
    _setup_state()
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    assert body.count('<span class="tile-badge">🔒</span>') == 2


def test_v2_tile_and_tab_links_point_to_existing_old_sections():
    """Пока экранов локаций в v2 нет, плитки/вкладки ведут в секции старого
    интерфейса — id секции должен существовать, иначе ссылка никуда не ведёт."""
    import re
    _setup_state()
    with TestClient(app) as client:
        new = client.get("/").text
        old = client.get("/classic").text
    targets = set(re.findall(r'class="(?:tile|tab)[^"]*" href="/#([a-z-]+)"', new))
    # «Работа», «Приключение», «Спортзал», «Банк» уже имеют экраны в новом
    # интерфейсе — их плитки туда и ведут.
    assert targets == set()                                  # в старый интерфейс не ведёт ничего
    assert 'class="tab" href="/triumphs"' in new
    assert 'class="tab" href="/character"' in new
    assert 'class="tile tile-forge" href="/forge"' in new
    assert 'class="tile tile-equipment" href="/equipment"' in new
    assert 'class="tab" href="/inventory"' in new
    assert 'class="tile tile-bank" href="/bank"' in new
    assert 'class="tile tile-gym" href="/gym"' in new
    assert 'class="tile tile-work" href="/work"' in new
    assert 'class="tile tile-adventure" href="/adventure"' in new
    for section_id in targets:
        assert f'<section id="{section_id}">' in old, section_id
    assert 'function openHashSection()' in old


def test_v2_asset_placeholder_then_image(monkeypatch, tmp_path):
    """Графика подключается по имени файла: нет файла — заглушка, появился —
    <img>; у карточки смены сначала ищется картинка вакансии, потом общая."""
    import web.main as web_main
    monkeypatch.setattr(web_main, "_V2_IMG_DIR", tmp_path)
    assert web_main._v2_asset("tile-work") is None

    (tmp_path / "tile-work.png").write_bytes(b"x")
    (tmp_path / "session-work.webp").write_bytes(b"x")
    assert web_main._v2_asset("tile-work").startswith("/static/v2/img/tile-work.png?m=")
    assert web_main._v2_asset("session-work-watchman", "session-work").startswith(
        "/static/v2/img/session-work.webp?m=")

    (tmp_path / "session-work-watchman.jpg").write_bytes(b"x")
    assert "session-work-watchman.jpg" in web_main._v2_asset(
        "session-work-watchman", "session-work")

    _setup_state()
    with TestClient(app) as client:
        body = client.get("/").text
    assert '<img src="/static/v2/img/tile-work.png?m=' in body


def test_v2_pct_is_clamped():
    from web.main import _v2_pct
    assert _v2_pct(5, 0) == 0.0
    assert _v2_pct(-5, 10) == 0.0
    assert _v2_pct(50, 10) == 100.0
    assert _v2_pct(1, 3) == 33.33


def test_old_dashboard_links_to_v2_and_keeps_own_fragment():
    _setup_state()
    with TestClient(app) as client:
        body = client.get("/classic").text
    assert 'href="/"' in body
    assert 'class="tabbar"' not in body
    assert '📊 Stats' in body


def test_v2_training_adventure_forge_session_cards():
    """Все ветки _build_v2_sessions: каждая активная сессия даёт карточку,
    модалку и бейдж «идёт» на своей плитке."""
    from forge import start_repair_session
    state = _forge_unlocked_state()
    item = _forge_item(item_type='shoes', grade='a-grade', quality=50.0)
    state.inventory.append(item)
    start_repair_session(state, item, 10)
    state.training.active = True
    state.training.skill_name = "stamina"
    state.training.time_end = datetime.now() + timedelta(minutes=10)
    state.training.timestamp = (datetime.now() - timedelta(minutes=2)).timestamp()
    state.gym.stamina = 4
    state.adventure.active = True
    state.adventure.name = "walk_easy"
    state.adventure.start_ts = datetime.now().timestamp() - 60
    state.adventure.end_ts = datetime.now().timestamp() + 600
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    # Заголовок карточки — в две строки: локация и под ней название.
    assert '<span class="session-sub">Stamina → 5 ур.</span>' in body
    assert '<span class="session-sub">Прогулка вокруг озера</span>' in body
    # Кузница (0.3.0i): что делается и с чем – «Ремонт +10%» / «👟 Обувь · Stamina +3»
    # (название предмета – в своём блоке: в узкой карточке его прячет CSS).
    assert ('<span class="session-sub"><span aria-hidden="true">👟</span> '
            '<span class="sub-name">Обувь · </span>Stamina +3</span>') in body
    for kind in ('Спортзал', 'Приключение', 'Ремонт +10%'):
        # Название локации — без значка перед ним (0.2.9d: значок дублировал плитку).
        assert f'<span class="session-kind">{kind}</span>' in body
    assert ' · ' not in body.split('id="active-sessions"', 1)[1].split('session-timer', 1)[0]
    for kind in ("training", "adventure", "forge"):
        assert f'class="session session-{kind}"' in body
        assert f'data-open-session-modal="modal-{kind}-session"' in body
        assert f'id="modal-{kind}-session"' in body
    assert body.count('class="tile-badge tile-badge-pct"') == 3     # Спортзал, Приключение, Кузница
    # Банк закрыт (замок), Кузница открыта и занята («идёт», без замка).
    assert body.count('<span class="tile-badge">🔒</span>') == 1


def test_v2_forge_session_lines_say_what_is_made():
    """0.3.0i: карточка кузницы на главном – «Крафт S+» / «📿 Ожерелье · Stamina +5»,
    «Ремонт +10%» / предмет без грейда; у рюкзака – слоты; без предмета в
    сессии – прежняя подпись."""
    from web.main import _v2_forge_session_lines
    state = GameState()
    state.forge.active = True
    state.forge.op_type = "craft"
    state.forge.payload = {"result": _forge_item('necklace', 's+grade', 90.0, 'stamina', 5)}
    assert _v2_forge_session_lines(state, "x") == ("Крафт S+", "Stamina +5", "Ожерелье", "📿")
    state.forge.payload = {"result": _forge_item('backpack', 'a-grade', 90.0, 'backpack_capacity', 6)}
    assert _v2_forge_session_lines(state, "x") == ("Крафт A", "+6 слотов", "Рюкзак", "🎒")
    state.forge.op_type = "repair"
    # Ремонт: грейда в строке нет; сломанный предмет – бонус по номиналу.
    state.forge.payload = {"item": _forge_item('t-shirt', 's-grade', 0.0, 'energy_max', 4), "percent": 7}
    assert _v2_forge_session_lines(state, "x") == ("Ремонт +7%", "Energy Max +4", "Футболка", "👕")
    state.forge.payload = {}
    assert _v2_forge_session_lines(state, "Necklace s+grade") == ("Кузница", "Necklace s+grade", "", "")


def test_v2_forge_craft_card_and_window_through_a_real_session():
    """0.3.0i: настоящая сессия крафта → на главном «Крафт A» / «Обувь · Stamina +3»,
    а окно сессии озаглавлено по-русски, без английской подписи старого
    интерфейса."""
    from forge import start_craft_session
    state = _forge_unlocked_state()
    state.steps.today = state.steps.can_use = 50000
    state.energy = 200
    state.money = 5000.0
    a, b = _forge_item(grade='b-grade', quality=90.0), _forge_item(grade='b-grade', quality=90.0)
    state.inventory.extend([a, b])
    assert start_craft_session(state, a, b)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    assert '<span class="session-kind">Крафт A</span>' in body
    assert '<span class="sub-name">Обувь · </span>Stamina +3</span>' in body
    # В узкой карточке название предмета скрыто, в карточке на всю ширину – нет.
    import web.main as wm
    css = (Path(wm.__file__).parent / "static" / "v2" / "app.css").read_text()
    assert ".sessions-compact .sub-name { display: none; }" in css
    assert ":last-of-type .sub-name { display: inline; }" in css
    window = body.split('id="modal-forge-session"', 1)[1].split('</dialog>', 1)[0]
    assert 'Крафт · Обувь A · +3 Stamina' in window
    assert 'a-grade' not in window and 'Shoes' not in window


def test_v2_forge_done_note_shows_the_item_with_wear_button():
    """0.3.0i: «Крафт завершён» / «Ремонт завершён» – предмет строкой как в
    Инвентаре и «Надеть» (индекс – по живому инвентарю); без английской
    подписи. Предмет ушёл из инвентаря – строка остаётся, кнопок нет."""
    import copy
    state = _forge_unlocked_state()
    crafted = _forge_item('necklace', 's+grade', 87.5, 'stamina', 5)
    repaired = _forge_item('ring', 'a-grade', 50.0, 'luck', 3)
    state.inventory.extend([_forge_item(), crafted, repaired])
    state.push_session_event('forge_crafted', item_type='necklace', characteristic='stamina',
                             to_grade='s+grade', item=copy.deepcopy(crafted), item_ref=crafted)
    state.push_session_event('forge_repaired', item_type='ring', grade='a-grade',
                             from_quality=40.0, to_quality=50.0,
                             item=copy.deepcopy(repaired), item_ref=repaired)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    notes = body.split('id="session-events"', 1)[1].split('</section>', 1)[0]
    craft, repair = notes.split('Ремонт завершён')
    assert 'Крафт завершён' in craft and 'Necklace' not in notes and 's+grade' not in notes
    assert '<span class="vac-title">Ожерелье</span>' in craft
    assert '+5 Stamina' in craft and '87.50' in craft and 'grade-sp' in craft
    assert 'name="inventory_index" value="1"' in craft and '>Надеть<' in craft
    assert 'href="/inventory"' in craft
    # Ремонт: «качество 40.00 → 50.00», у кольца – два пальца.
    assert '<span class="vac-title">Кольцо</span>' in repair
    assert 'качество 40.00 → <b' in repair and '>50.00</b>' in repair
    assert repair.count('name="inventory_index" value="2"') == 2
    assert 'На палец 1' in repair and 'На палец 2' in repair
    # Кнопка из сообщения действительно надевает: кольцо на второй палец.
    form = repair.split('На палец 2', 1)[0].rsplit('<form', 1)[1]
    assert 'hx-post="/web/equipment/wear"' in form and 'name="slot_attr" value="finger_02"' in form
    with TestClient(app) as client:
        after = client.post("/web/equipment/wear", data={"inventory_index": "2", "slot_attr": "finger_02"},
                            headers=_V2_HEADERS).text
    assert state.equipment.finger_02 is repaired
    # Предмет надет – кнопок нет, даже если в инвентаре лежит точно такой же.
    state.inventory.append(copy.deepcopy(repaired))
    with TestClient(app) as client:
        twin = client.get("/status", headers=_V2_HEADERS).text
    assert 'slot_attr' not in twin.split('Ремонт завершён', 1)[1].split('Закрыть все')[0]
    state.inventory.pop()
    ring_note = after.split('Ремонт завершён', 1)[1].split('</div>\n    <div class="note"', 1)[0]
    assert '<span class="vac-title">Кольцо</span>' in ring_note and 'slot_attr' not in ring_note.split('Закрыть все')[0]
    # Состояние перечитано (в инвентаре другие объекты) – кнопка находит такой
    # же предмет по полям.
    state.inventory[1] = copy.deepcopy(crafted)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    craft = body.split('id="session-events"', 1)[1].split('Ремонт завершён')[0]
    assert 'name="inventory_index" value="1"' in craft
    # Рюкзак из сообщения не надевается (замена меняет вместимость) – только «В инвентарь».
    pack = _forge_item('backpack', 'c-grade', 60.0, 'backpack_capacity', 2)
    state.inventory.append(pack)
    state.push_session_event('forge_repaired', item_type='backpack', grade='c-grade', from_quality=50.0,
                             to_quality=60.0, item=copy.deepcopy(pack), item_ref=pack)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    pack_note = body.split('<span class="vac-title">Рюкзак</span>', 1)[1].split('Закрыть все', 1)[0]
    assert 'href="/inventory"' in pack_note and 'slot_attr' not in pack_note
    # Предмет продан – строка есть, кнопок нет.
    del state.inventory[1]
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    craft = body.split('id="session-events"', 1)[1].split('Ремонт завершён')[0]
    assert '<span class="vac-title">Ожерелье</span>' in craft
    assert 'inventory_index' not in craft
    # Событие без снимка (старое) – прежний текст.
    state.session_events.clear()
    state.push_session_event('forge_crafted', item_type='necklace', characteristic='stamina', to_grade='s+grade')
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    assert 'Крафт завершён' in body and 'note-item' not in body


def test_v2_pending_drop_banner():
    _setup_state(_state_with_pending_and_full_inventory())
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    assert 'class="tabbar"' in body
    assert 'id="pending-drop"' in body
    assert "💰 Продать находку (120.00 $)" in body
    assert 'hx-post="/web/drop/sell_new"' in body
    assert 'href="/inventory"' in body


def test_v2_session_event_banner_with_drop_actions():
    state = _state_for_adventure()
    item = {
        'item_name': ['helmet'], 'item_type': ['helmet'], 'grade': ['a-grade'],
        'characteristic': ['stamina'], 'bonus': [8], 'quality': [80.0], 'price': [50],
    }
    state.inventory = [item]
    state.push_session_event(
        'adventure_done', name='walk_easy',
        drop={'disposition': 'inventory', 'item_type': 'helmet',
              'grade': 'a-grade', 'characteristic': 'stamina', 'bonus': 8,
              'quality': 80.0, 'price': 50},
        drop_ref=item)
    state.push_session_event('work_done', vacancy='factory', hours=4, earned=20.0)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    assert 'class="tabbar"' in body
    assert 'Приключение пройдено' in body and 'Смена завершена' in body
    assert 'Нашли' in body and 'Helmet' in body
    assert body.count('hx-post="/web/notifications/dismiss"') == 2
    assert 'hx-post="/web/notifications/dismiss_all"' in body
    assert 'hx-post="/web/equipment/wear"' in body
    assert 'href="/inventory" class="btn btn-ghost">🎒 В инвентарь' in body
    with TestClient(app) as client:
        inv = client.get("/status", headers={"X-2Walks-UI": "v2:inventory"}).text
    # На самом экране инвентаря ссылка на него не нужна, кнопки находки — на месте.
    assert 'В инвентарь' not in inv and 'Приключение пройдено' in inv
    assert 'hx-post="/web/notifications/dismiss"' in inv
    assert 'name="inventory_index" value="0"' in body
    assert 'hx-post="/web/inventory/sell"' in body


def test_v2_low_quality_warning_and_title_badge():
    state = GameState.default_new_game()
    state.title = "Король"
    state.equipment.head = {
        'item_name': ['helmet'], 'item_type': ['helmet'], 'grade': ['a-grade'],
        'characteristic': ['stamina'], 'bonus': [8], 'quality': [0.0], 'price': [0],
    }
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    assert 'class="title-badge"' in body and 'Король' in body
    assert 'class="stats-warn" href="/forge"' in body
    assert 'Сломано: 1' in body
    assert '<span class="tile-badge">1/8</span>' in body


def test_v2_steps_success_updates_fragment():
    state = GameState.default_new_game()
    state.steps.today = 500
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/steps", data={"steps": "4321"}, headers=_V2_HEADERS).text
    assert game.state.steps.today == 4321
    assert 'class="tabbar"' in body
    assert 'form-visible' not in body
    assert 'placeholder="Сегодня: 4 321"' in body


def test_v2_work_start_returns_session_card():
    """Обычная мутация из нового интерфейса: endpoint тот же, ответ — v2."""
    _setup_state(_state_for_work())
    with TestClient(app) as client:
        body = client.post("/web/work/start", data={"work_type": "watchman", "hours": "1"},
                           headers=_V2_HEADERS).text
    assert game.state.work.active is True
    assert 'class="session session-work"' in body
    assert '<span class="session-sub">Сторож</span>' in body
    assert 'class="tabbar"' in body


def test_v2_header_other_value_keeps_old_fragment():
    _setup_state()
    with TestClient(app) as client:
        upper = client.get("/status", headers={"X-2Walks-UI": "V2"}).text
        other = client.get("/status", headers={"X-2Walks-UI": "v3"}).text
    assert 'class="tabbar"' in upper
    assert 'class="tabbar"' not in other and '📊 Stats' in other


def test_v2_full_page_stale():
    state = GameState.default_new_game()
    state.finalize_stale = True
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/").text
    assert 'window.location.reload' in body
    assert 'class="tabbar"' not in body


def test_v2_shows_action_error_even_without_source_banner():
    """Отказ действия не должен пройти молча: продажа по несуществующему
    индексу отвечает v2-фрагментом с текстом ошибки (ключ drop_error)."""
    _setup_state()
    with TestClient(app) as client:
        body = client.post("/web/inventory/sell", data={"index": "99"},
                           headers=_V2_HEADERS).text
    assert 'class="tabbar"' in body
    assert 'class="note note-error"' in body


@pytest.mark.parametrize("path,data", [
    ("/web/notifications/dismiss", {"id": "1"}),
    ("/web/notifications/dismiss_all", {}),
    ("/web/drop/sell_new", {}),
    ("/web/triumphs/claim_all", {}),
    ("/web/triumphs/dismiss_unclaimed", {}),
    ("/web/equipment/wear", {"inventory_index": "99"}),
    ("/web/inventory/sell", {"index": "99"}),
])
def test_v2_every_endpoint_used_by_home_returns_v2_fragment(path, data):
    _setup_state()
    with TestClient(app) as client:
        response = client.post(path, data=data, headers=_V2_HEADERS)
    assert response.status_code == 200
    assert 'class="tabbar"' in response.text
    assert '📊 Stats' not in response.text


def test_shared_script_refreshes_bfcache_and_clears_overlay_on_error():
    """ПРОВЕРКА НАЛИЧИЯ (JS не исполняется): общий скрипт обоих интерфейсов
    подтягивает свежий фрагмент при возврате из bfcache (иначе кнопки
    инвентаря адресуют устаревшие индексы) и снимает overlay на 5xx/таймауте."""
    _setup_state()
    with TestClient(app) as client:
        for path in ("/classic", "/"):
            body = client.get(path).text
            assert 'trigger.dataset.reloadPath || trigger.getAttribute("hx-get")' in body, path
            assert '"htmx:responseError", "htmx:timeout"' in body, path


def test_v2_two_sessions_use_compact_layout_one_does_not():
    """Две и больше активных сессий — компактная раскладка (два столбца),
    чтобы плитки локаций помещались на экран телефона; одна — обычная."""
    state = _state_for_work()
    state.work.active = True
    state.work.work_type = "watchman"
    state.work.salary = 2
    state.work.hours = 4
    state.work.start = datetime.now() - timedelta(hours=1)
    state.work.end = datetime.now() + timedelta(hours=3)
    _setup_state(state)
    with TestClient(app) as client:
        one = client.get("/status", headers=_V2_HEADERS).text
    assert 'class="sessions"' in one and 'sessions-compact' not in one

    state.training.active = True
    state.training.skill_name = "stamina"
    state.training.time_end = datetime.now() + timedelta(minutes=10)
    state.training.timestamp = (datetime.now() - timedelta(minutes=2)).timestamp()
    with TestClient(app) as client:
        two = client.get("/status", headers=_V2_HEADERS).text
    assert 'class="sessions sessions-compact"' in two
    assert 'session-emoji' not in two            # значков в заголовках компактных карточек нет


def test_v2_money_uses_space_separator_and_streak_days():
    state = GameState.default_new_game()
    state.money = 1770.9
    state.steps.daily_bonus = 4
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    assert '<span class="stat-val">1 770.90 $</span>' in body
    assert '<span class="stat-val">4 дн.</span>' in body


# ----- 4.69.2.0 / 4.69.2.1: каркас экранов нового интерфейса + экран «Работа» -----

_V2_WORK = {"X-2Walks-UI": "v2:work"}


def _mark_synced(monkeypatch, seconds_ago=5, ok=True):
    """Подменяет «последнюю синхронизацию» — от неё зависит, какой запрос
    страница сделает после загрузки (/status или /reload)."""
    status = web_sync.ReloadStatus(ok=ok, at=datetime.now() - timedelta(seconds=seconds_ago))
    monkeypatch.setattr("web.main.get_last_reload", lambda: status)


def test_v2_work_screen_renders():
    _setup_state(_state_for_work())
    with TestClient(app) as client:
        response = client.get("/work")
    assert response.status_code == 200
    body = response.text
    assert '<h1 class="screen-title">Работа</h1>' in body
    assert 'class="back" href="/"' in body
    assert '"X-2Walks-UI": "v2:work"' in body.split("<body", 1)[1].split(">", 1)[0]
    assert 'class="screen-work' in body
    assert 'class="resbar"' in body
    assert 'class="tabbar"' in body
    for title in ("Сторож", "Завод", "Курьер", "Экспедитор"):
        assert f'<span class="vac-title">{title}</span>' in body
    # Главный экран сюда не подмешан.
    assert 'class="tiles"' not in body and 'id="stats"' not in body


def test_v2_unknown_screen_is_404_and_home_alias_too():
    _setup_state()
    with TestClient(app) as client:
        assert client.get("/nope").status_code == 404
        assert client.get("/home").status_code == 404
        assert client.get("/").status_code == 200


def test_v2_header_selects_screen_fragment():
    """`v2:work` → фрагмент «Работы»; `v2` → главный; неизвестный экран →
    главный (а не разметка старого интерфейса); регистр не важен."""
    _setup_state(_state_for_work())
    with TestClient(app) as client:
        work = client.get("/status", headers=_V2_WORK).text
        home = client.get("/status", headers=_V2_HEADERS).text
        unknown = client.get("/status", headers={"X-2Walks-UI": "v2:nope"}).text
        upper = client.get("/status", headers={"X-2Walks-UI": "V2:WORK"}).text
    assert 'class="vacancies"' in work and 'class="tiles"' not in work
    assert 'class="tiles"' in home and 'class="vacancies"' not in home
    assert 'class="tiles"' in unknown and '📊 Stats' not in unknown
    assert 'class="vacancies"' in upper


def test_v2_work_vacancy_choices_default_to_max():
    """Чипы часов повторяют варианты старого интерфейса (тот же билдер), по
    умолчанию выбран наибольший; итог под чипами — для него."""
    import re
    from web.main import _build_work_vacancies
    _setup_state(_state_for_work())
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_WORK).text
    vac = next(v for v in _build_work_vacancies(game.state) if v["key"] == "factory")
    assert vac["max_hours"] > 1
    expected = len(vac["hour_options"]) + (1 if vac["max_option"] else 0)
    factory = body[body.index('<span class="vac-title">Завод</span>'):
                   body.index('<span class="vac-title">Курьер</span>')]
    assert f'до {vac["max_hours"]} ч' in factory
    assert factory.count('type="radio" name="hours"') == expected
    assert re.findall(r'name="hours" value="(\d+)" checked', factory) == [str(vac["max_hours"])]
    assert 'name="work_type" value="factory"' in factory
    assert 'hx-post="/web/work/start"' in factory
    assert f'<b data-sum="steps">{vac["max_hours"] * vac["steps_per_hour"]}</b>' in factory
    # Атрибут data-energy зарезервирован за счётчиком энергии — у чипов его нет.
    assert factory.count('data-energy=') == 0


def test_v2_hour_choices_include_max_chip_and_single_default():
    from web.main import _v2_hour_choices
    hourly = [{"h": h, "steps": h * 10, "energy": h, "salary": h * 2.0, "real_time": f"{h}h"}
              for h in range(1, 9)]
    top = {"h": 11, "steps": 110, "energy": 11, "salary": 22.0, "real_time": "11h"}
    with_max = _v2_hour_choices(hourly, top)
    assert [c["label"] for c in with_max] == ["1", "2", "3", "4", "5", "6", "7", "8", "Max · 11 ч"]
    assert [c["h"] for c in with_max if c["checked"]] == [11]
    assert with_max[-1]["is_max"] is True and not any(c["is_max"] for c in with_max[:-1])
    without = _v2_hour_choices(hourly[:3], None)
    assert [c["h"] for c in without if c["checked"]] == [3]
    assert _v2_hour_choices([], None) == []
    assert "checked" not in hourly[0]          # исходные варианты не мутируются


def test_v2_work_vacancy_without_resources_shows_shortfall():
    state = _state_for_work(steps_can_use=100, energy=1)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_WORK).text
    assert 'нет ресурсов' in body
    assert 'Не хватает на 1 ч' in body
    assert 'type="radio" name="hours"' not in body
    # 0.3.0i: только нехватка – «🏃 68», без «нужно … (есть …)».
    assert 'нужно' not in body and '(есть' not in body
    from work import Work
    req = Work(state).work_requirements["watchman"]
    first = body.split('Не хватает на 1 ч:', 1)[1].split('</p>', 1)[0]
    assert f'<span aria-hidden="true">🏃</span> <b>{req["steps"] - 100}</b> шаг' in first
    # Сам расчёт: шаги и энергия, только то, чего не хватает.
    from web.main import _v2_work_missing
    probe = GameState()
    probe.steps.can_use, probe.energy = 100, 2
    assert _v2_work_missing(probe, {"steps": 168, "energy": 4}) == [
        {"emoji": "🏃", "n": 68, "word": "шагов"}, {"emoji": "🔋", "n": 2, "word": "энергии"}]
    probe.energy = 50
    assert _v2_work_missing(probe, {"steps": 168, "energy": 4}) == [
        {"emoji": "🏃", "n": 68, "word": "шагов"}]
    # 0.3.0j: слово после числа склоняется – 1 шаг, 2 шага, 21 шаг, 11 шагов.
    for have, word in ((167, "шаг"), (166, "шага"), (147, "шаг"), (157, "шагов"), (163, "шагов")):
        probe.steps.can_use = have
        assert _v2_work_missing(probe, {"steps": 168, "energy": 4})[0]["word"] == word
    probe.steps.can_use, probe.energy = 500, 3
    assert _v2_work_missing(probe, {"steps": 168, "energy": 4}) == [
        {"emoji": "🔋", "n": 1, "word": "энергия"}]
    probe.energy = 50
    probe.steps.can_use = 500
    assert _v2_work_missing(probe, {"steps": 168, "energy": 4}) == []
    assert _v2_work_missing(probe, None) == []
    # 0.3.0j: одна нехватка – в строку, две – каждая своей строкой с тире.
    from web.main import templates
    macro = templates.env.get_template("v2/_macros.html").module.missing
    one = str(macro([{"emoji": "🏃", "n": 2, "word": "шага"}]))
    assert 'miss-line' not in one and '–' not in one and '<b>2</b> шага' in one
    two = str(macro([{"emoji": "🏃", "n": 1168, "word": "шагов"},
                     {"emoji": "🔋", "n": 14, "word": "энергии"}]))
    assert two.count('class="miss miss-line">– ') == 2 and ' · ' not in two


def test_v2_work_start_from_work_screen_shows_active_shift():
    _setup_state(_state_for_work())
    with TestClient(app) as client:
        body = client.post("/web/work/start", data={"work_type": "watchman", "hours": "2"},
                           headers=_V2_WORK).text
    assert game.state.work.active is True and game.state.work.hours == 2
    assert 'Идёт смена · Сторож' in body
    assert 'data-open-session-modal="modal-work-session"' in body
    assert 'id="modal-work-session"' in body
    assert 'hx-post="/web/work/add_hours"' in body
    assert 'class="vacancies"' not in body          # вакансию сменить нельзя до конца смены
    assert 'Время в смене' in body
    assert '<span>+1</span>' in body                # чипы добавления часов с «+»


def test_v2_work_add_hours_and_error_note():
    _setup_state(_state_for_work())
    with TestClient(app) as client:
        client.post("/web/work/start", data={"work_type": "watchman", "hours": "1"}, headers=_V2_WORK)
        ok = client.post("/web/work/add_hours", data={"hours": "2"}, headers=_V2_WORK).text
        bad = client.post("/web/work/add_hours", data={"hours": "999"}, headers=_V2_WORK).text
    assert game.state.work.hours == 3
    assert 'Идёт смена · Сторож' in ok and 'note-error' not in ok
    assert 'class="note note-error"' in bad          # отказ виден на экране «Работа»
    assert 'Идёт смена · Сторож' in bad


def test_v2_work_screen_shows_finish_notification():
    """Плашки общие для всех экранов: «Смена завершена» видна и на «Работе»."""
    state = _state_for_work()
    state.push_session_event('work_done', vacancy='factory', hours=4, earned=20.0)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_WORK).text
    assert 'Смена завершена' in body
    assert 'hx-post="/web/notifications/dismiss"' in body
    assert 'class="vacancies"' in body


def test_v2_navigation_uses_cheap_status_when_recently_synced(monkeypatch):
    """Переход между экранами не должен каждый раз ходить в Sheets: после
    недавней успешной синхронизации страница зовёт /status и без overlay."""
    _setup_state(_state_for_work())
    _mark_synced(monkeypatch, seconds_ago=5)
    with TestClient(app) as client:
        body = client.get("/work").text
    assert 'hx-get="/status" data-reload-path="/reload?soft=1"' in body
    assert 'reloading' not in body.split("<body", 1)[1].split(">", 1)[0]


@pytest.mark.parametrize("kwargs", [{"seconds_ago": 600}, {"seconds_ago": 5, "ok": False}])
def test_v2_navigation_uses_full_reload_when_stale_or_failed(monkeypatch, kwargs):
    _setup_state(_state_for_work())
    _mark_synced(monkeypatch, **kwargs)
    with TestClient(app) as client:
        body = client.get("/work").text
    assert 'hx-get="/reload" data-reload-path="/reload?soft=1"' in body
    assert 'class="screen-work reloading"' in body


def test_v2_navigation_uses_full_reload_on_new_day(monkeypatch):
    state = _state_for_work()
    state.date_last_enter = "2000-01-01"
    _setup_state(state)
    _mark_synced(monkeypatch, seconds_ago=5)
    with TestClient(app) as client:
        body = client.get("/").text
    assert 'hx-get="/reload"' in body
    assert 'Начался новый день' in body


def test_v2_static_urls_carry_mtime():
    """css/js нового интерфейса — с ?m=<mtime>: правка видна без сброса кэша."""
    import re
    _setup_state()
    with TestClient(app) as client:
        body = client.get("/").text
        assert re.search(r'href="/static/v2/app\.css\?m=\d+"', body)
        js = re.search(r'src="(/static/v2/app\.js\?m=\d+)"', body)
        assert js and client.get(js.group(1)).status_code == 200


def test_v2_money_filter():
    from web.main import _v2_money
    assert _v2_money(1770.9) == "1 770.90"
    assert _v2_money(1234567.5) == "1 234 567.50"
    assert _v2_money(0) == "0.00"


def test_v2_hours_form_js_contract():
    """ПРОВЕРКА НАЛИЧИЯ (JS не исполняется): итог под чипами перерисовывает
    app.js по data-o-* выбранного чипа в элементы data-sum. Переименование на
    одной стороне молча заморозит итог на «Max» при отправке другого варианта."""
    from pathlib import Path
    _setup_state(_state_for_work())
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_WORK).text
    assert 'data-hours-form' in body
    for key in ("time", "steps", "cost", "salary"):
        assert f'data-o-{key}="' in body
        assert f'data-sum="{key}"' in body
    js = (Path(__file__).resolve().parent.parent / 'web' / 'static' / 'v2' / 'app.js').read_text(encoding='utf-8')
    assert '["time", "steps", "cost", "salary"]' in js
    assert '"data-o-" + key' in js
    assert '[data-hours-form]' in js


def test_v2_work_active_facts_use_effective_salary():
    """Ставка и итог активной смены — с бонусом к зарплате, как в старом UI."""
    from web.main import _v2_money
    state = _state_for_work()
    state.gym.earnings_boost = 50
    _setup_state(state)
    with TestClient(app) as client:
        client.post("/web/work/start", data={"work_type": "watchman", "hours": "2"}, headers=_V2_WORK)
        body = client.get("/status", headers=_V2_WORK).text
    rate = round(game.state.work.salary * 1.5, 2)
    assert rate != game.state.work.salary
    assert f'<span>Ставка</span><b>{_v2_money(rate)} $/ч</b>' in body
    assert '<span>Время в смене</span><b>2ч</b>' in body
    assert f'<span>Итог за смену</span><b>{_v2_money(round(rate * 2, 2))} $</b>' in body


def test_v2_work_active_without_resources_shows_add_shortfall():
    state = _state_for_work(steps_can_use=0, energy=0)
    state.steps.today = 0
    state.work.active = True
    state.work.work_type = "watchman"
    state.work.salary = 2
    state.work.hours = 4
    state.work.start = datetime.now() - timedelta(hours=1)
    state.work.end = datetime.now() + timedelta(hours=3)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_WORK).text
    assert 'Не хватает на +1 ч' in body
    assert 'нужно' not in body and '(есть' not in body
    add = body.split('Не хватает на +1 ч:', 1)[1].split('</p>', 1)[0]
    from work import Work
    req = Work(state).work_requirements["watchman"]
    # Шагов ноль – не хватает всей цены часа (энергия за время теста восстановилась).
    assert f'<span aria-hidden="true">🏃</span> <b>{req["steps"]}</b>' in add
    assert 'type="radio"' not in body
    assert 'Сменить вакансию можно после' in body
    assert 'Идёт смена · Сторож' in body


def test_v2_stale_conflict_forces_full_reload_on_next_page_load(monkeypatch):
    """После STALE страница перезагружается сама — эта загрузка обязана сходить
    в Sheets, даже если синхронизация была секунду назад. Иначе откатившееся
    действие осталось бы в памяти сервера и показывалось бы как выполненное."""
    from google_sheets_db import GameStateRepo
    _setup_state(_state_for_work())
    with TestClient(app) as client:
        client.get("/reload", headers=_V2_WORK)                 # успешная синхронизация «только что»
        assert web_sync.get_last_reload().ok is True
        assert 'hx-get="/status"' in client.get("/work").text  # окно свежести действует
        monkeypatch.setattr(GameStateRepo, "save_safe",
                            lambda self, sd, expected_last_modified: "STALE")
        stale = client.post("/web/work/start", data={"work_type": "watchman", "hours": "1"},
                            headers=_V2_WORK).text
        assert 'window.location.reload' in stale
        assert web_sync.get_last_reload() is None
        after = client.get("/work").text
    assert 'hx-get="/reload"' in after
    assert 'class="screen-work reloading"' in after


def test_v2_finalizer_stale_also_invalidates_freshness():
    state = GameState.default_new_game()
    state.finalize_stale = True
    _setup_state(state)
    with TestClient(app) as client:
        client.get("/reload", headers=_V2_HEADERS)
        game.state.finalize_stale = True
        client.get("/status", headers=_V2_HEADERS)
        assert web_sync.get_last_reload() is None
        assert 'hx-get="/reload"' in client.get("/").text


def test_soft_reload_skips_sheets_only_when_fresh(monkeypatch):
    """`/reload?soft=1` (возврат «Назад» в новом интерфейсе): при свежей
    синхронизации в Sheets не ходим; иначе и без soft — ходим как обычно."""
    calls = []
    real = web_sync.try_reload_state
    monkeypatch.setattr("web.main.try_reload_state", lambda: (calls.append(1), real())[1])
    _setup_state()
    with TestClient(app) as client:
        client.get("/reload?soft=1", headers=_V2_HEADERS)      # ещё не синхронизировались → полный
        assert len(calls) == 1
        soft = client.get("/reload?soft=1", headers=_V2_HEADERS)
        assert len(calls) == 1 and 'class="tabbar"' in soft.text   # свежо → пропуск
        client.get("/reload", headers=_V2_HEADERS)              # без soft — всегда полный
        assert len(calls) == 2
        web_sync.invalidate_last_reload()
        client.get("/reload?soft=1", headers=_V2_HEADERS)
        assert len(calls) == 3


def test_shared_script_keeps_status_get_quiet():
    """ПРОВЕРКА НАЛИЧИЯ: GET /status (переход между экранами) не показывает
    overlay «Сохраняем...» — ничего не сохраняется."""
    _setup_state()
    with TestClient(app) as client:
        body = client.get("/").text
    assert 'cfg.path.indexOf("/status") === 0' in body
    assert 'if (isQuiet) return;' in body


def test_v2_resbar_shows_steps_left_and_total():
    """Полоска ресурсов на экране локации: шаги «осталось / всего», как на главном."""
    state = _state_for_work(steps_can_use=1342)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_WORK).text
    resbar = body[body.index('class="resbar"'):body.index('</div>', body.index('class="resbar"'))]
    total = "{:,}".format(game.state.steps.today + 0).replace(",", " ")
    assert "1 342 / " in resbar
    assert resbar.count(" / ") == 2          # шаги и энергия
    assert total.split()[0] in resbar


def test_v2_energy_eta_text():
    from web.main import _v2_energy_eta
    now = 1_000_000.0
    assert _v2_energy_eta(71, 71, 60, now, now) == ""                 # полная
    assert _v2_energy_eta(80, 71, 60, now, now) == ""                 # выше максимума
    assert _v2_energy_eta(67, 71, 60, now, now) == "4 мин"
    assert _v2_energy_eta(67, 71, 60, now - 30, now) == "4 мин"       # 3.5 мин → вверх
    assert _v2_energy_eta(67, 71, 60, now - 60, now) == "3 мин"
    assert _v2_energy_eta(0, 71, 61, now, now) == "1 ч 13 мин"        # 4331 с
    assert _v2_energy_eta(0, 60, 60, now, now) == "1 ч 0 мин"
    assert _v2_energy_eta(70, 71, 60, now - 600, now) == ""           # уже должна была восстановиться
    assert _v2_energy_eta(10, 71, 0, now, now) == ""                  # нет интервала
    # 0.3.0i: дробный интервал.
    assert _v2_energy_eta(0, 71, 54.6, now, now) == "1 ч 5 мин"       # 3876.6 с
    assert _v2_energy_eta(70, 71, 54.6, now - 54, now) == "1 мин"
    assert _v2_energy_eta(0, 100, 40.2, now, now) == "1 ч 7 мин"      # ровно 4020 с, не 68 мин
    assert _v2_energy_eta(0, 72, 54.6, 0.0, 0.0) == "1 ч 6 мин"       # время полной зарядки


def test_v2_home_shows_energy_eta_only_when_not_full():
    import re
    state = GameState.default_new_game()
    _setup_state(state)
    with TestClient(app) as client:
        full = client.get("/status", headers=_V2_HEADERS).text
        game.state.energy = max(0, game.state.energy - 10)
        game.state.energy_time_stamp = datetime.now().timestamp()
        low = client.get("/status", headers=_V2_HEADERS).text
    assert re.search(r'id="energy-eta"[^>]* hidden></span>', full)
    assert re.search(r'id="energy-eta" title="До полной энергии">\d+ мин</span>', low)
    # JS-близнец на месте (ПРОВЕРКА НАЛИЧИЯ — JS не исполняется).
    from pathlib import Path
    js = (Path(__file__).resolve().parent.parent / 'web' / 'static' / 'v2' / 'app.js').read_text(encoding='utf-8')
    assert 'function energyEtaText(energy, max, interval, stamp, now)' in js


# ----- 4.69.2.2: экран «Приключение» нового интерфейса -----

_V2_ADV = {"X-2Walks-UI": "v2:adventure"}


def test_v2_adventure_screen_renders_walk_list():
    _setup_state(_state_for_adventure())
    with TestClient(app) as client:
        response = client.get("/adventure")
    assert response.status_code == 200
    body = response.text
    assert '<h1 class="screen-title">Приключение</h1>' in body
    assert '"X-2Walks-UI": "v2:adventure"' in body.split("<body", 1)[1].split(">", 1)[0]
    assert 'class="screen-adventure' in body
    assert 'class="resbar"' in body and 'class="tabbar"' in body
    for _, label in __import__("web.main", fromlist=["x"])._ADVENTURE_DISPLAY:
        assert f'<span class="vac-title">{label}</span>' in body
    # Открыта одна прогулка (первая), остальные шесть заперты и не раскрываются.
    assert body.count('<details class="card vacancy" name="vacancy" id="walk-') == 1
    assert body.count('class="card walk-locked"') == 6
    assert 'data-journey' not in body
    assert 'class="tiles"' not in body and 'id="stats"' not in body


def test_v2_adventure_open_walk_shows_cost_odds_and_price_button():
    from web.main import _build_adventure_view
    _setup_state(_state_for_adventure())
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_ADV).text
    easy = next(a for a in _build_adventure_view(game.state)["adventures"] if a["name"] == "walk_easy")
    assert easy["can_afford"] and easy["probabilities"]
    assert 'hx-post="/web/adventure/start"' in body
    assert 'name="adv_name" value="walk_easy"' in body
    assert 'class="btn btn-wide btn-price"' in body
    # Цена именно на кнопке (те же числа есть и в строке прогулки).
    cost = body.split('class="btn-cost"', 1)[1].split('</button>', 1)[0]
    # Значки — через общий `ui.mini` (без картинок — эмодзи в span).
    assert f'<span>{_emo("🏃")} {easy["cost_steps"]:,}</span>'.replace(",", " ") in cost
    assert f'<span>{_emo("🔋")} {easy["cost_energy"]}</span>' in cost
    from functions_02 import format_minutes
    assert f'<span>{_emo("🕑")} {format_minutes(easy["cost_time_min"])}</span>' in cost
    for grade, pct in easy["probabilities"]:
        # 0.2.9b: шансы — строками (грейд слева, процент справа); без бонуса — одно число.
        assert re.search(rf'<span class="odds-name">{re.escape(grade)}</span>\s*<span class="odds-val"><b>{re.escape(pct)}</b></span>', body)
    assert 'Пройдено раз: <b>0</b>' in body
    # Первая запертая — с прогрессом разблокировки, глубже — просто «заблокировано».
    assert '0/1 (0%) прохождений' in body
    assert body.count('<span class="walk-hint">заблокировано</span>') == 5


def test_v2_adventure_unlocked_walks_follow_counters():
    state = _state_for_adventure()
    state.adventure.counters = {"walk_easy": 3, "walk_normal": 1}
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_ADV).text
    # С 0.3.0k следующая открывается с первого прохождения: озеро, район и лес.
    assert body.count('<details class="card vacancy" name="vacancy" id="walk-') == 3
    assert body.count('class="card walk-locked"') == 4
    assert 'Пройдено раз: <b>3</b>' in body and 'Пройдено раз: <b>1</b>' in body


def test_v2_adventure_without_resources_shows_shortfall_and_no_button():
    _setup_state(_state_for_adventure(can_use_steps=100, energy=1))
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_ADV).text
    assert '<span class="rate-short"><span aria-hidden="true">🏃</span> 2 500</span>' in body   # нехватка — красным в строке цены
    # Энергию к моменту рендера восполняет регенерация — проверяем шаги.
    assert f'Не хватает: {_emo("🏃")} 2 400' in body
    assert 'hx-post="/web/adventure/start"' not in body


def test_v2_adventure_start_shows_journey():
    _setup_state(_state_for_adventure())
    with TestClient(app) as client:
        body = client.post("/web/adventure/start", data={"adv_name": "walk_easy"},
                           headers=_V2_ADV).text
    assert game.state.adventure.active is True
    assert 'Идёт · Прогулка вокруг озера' in body
    assert 'data-open-session-modal="modal-adventure-session"' in body
    assert 'id="modal-adventure-session"' in body
    assert 'data-journey-start-ts="' in body and 'data-journey-end-ts="' in body
    # Серверное «сейчас» — по нему app.js поправляет часы телефона.
    assert 'data-journey-now-ts="' in body
    js = open("web/static/v2/app.js", encoding="utf-8").read()
    assert "journeyNowTs" in js and "journeyOffset" in js
    assert 'data-phase-out="Идём к озеру"' in body
    assert 'data-phase-back="Идём домой"' in body
    assert '<p class="journey-phase" data-journey-phase aria-live="polite">Идём к озеру</p>' in body
    assert 'Шансы на находку' in body
    assert 'class="vacancies"' not in body           # вторую прогулку начать нельзя
    assert 'data-journey-claim' in body and 'hidden>Посмотреть, что нашли' in body


def test_v2_adventure_start_error_is_visible_on_screen():
    _setup_state(_state_for_adventure())
    with TestClient(app) as client:
        body = client.post("/web/adventure/start", data={"adv_name": "walk_30k"},
                           headers=_V2_ADV).text
    assert game.state.adventure.active is False
    assert 'class="note note-error"' in body and 'Заблокировано' in body
    assert 'class="vacancies"' in body


@pytest.mark.parametrize("elapsed_share, phase_text, back", [
    (0.20, "Идём к озеру", False),
    (0.50, "Гуляем у озера", False),
    (0.80, "Идём домой", True),
])
def test_v2_adventure_journey_phase_follows_time(elapsed_share, phase_text, back):
    state = _state_for_adventure()
    now = datetime.now().timestamp()
    state.adventure.active = True
    state.adventure.name = "walk_easy"
    state.adventure.start_ts = now - 1000 * elapsed_share
    state.adventure.end_ts = now + 1000 * (1 - elapsed_share)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_ADV).text
    assert f'aria-live="polite">{phase_text}</p>' in body
    assert ('class="card panel journey is-back"' in body) is back
    pos = float(body.split('style="--journey-x: ', 1)[1].split(";", 1)[0])
    expected = {0.20: 0.20 / 0.45, 0.50: 1.0, 0.80: 0.20 / 0.45}[elapsed_share]
    assert abs(pos - expected) < 0.02


def _expired_adventure_state():
    state = _state_for_adventure()
    now = datetime.now().timestamp()
    state.adventure.active = True
    state.adventure.name = "walk_easy"
    state.adventure.start_ts = now - 2000
    state.adventure.end_ts = now - 5
    return state


def test_v2_adventure_expired_walk_on_page_load_offers_claim(monkeypatch):
    """Страница открыта после конца прогулки: shell рисуется без финализатора
    (defer_sync) — человечек дома, таймеров дорожки нет, кнопка итога видна."""
    _setup_state(_expired_adventure_state())
    _mark_synced(monkeypatch, seconds_ago=5)
    with TestClient(app) as client:
        body = client.get("/adventure").text
    assert game.state.adventure.active is True           # shell ничего не финализирует
    assert 'aria-live="polite">Вернулись домой</p>' in body
    assert 'data-journey-timer title="Осталось до конца отрезка" hidden>' in body   # таймер скрыт
    assert 'data-journey-start-ts' not in body
    assert 'style="--journey-x: 0.0;"' in body
    claim = body.split('data-journey-claim', 1)[1].split('>', 1)[0]
    assert 'hx-get="/status"' in claim and 'hx-disabled-elt="this"' in claim
    assert ' hidden' not in claim


def test_v2_adventure_claim_request_finalizes_and_returns_walk_list(monkeypatch):
    """«Посмотреть, что нашли» = GET /status с экрана: прогулка закрывается,
    приходит список и плашка итога."""
    monkeypatch.setattr("persistence.save_characteristic", lambda: "OK")
    _setup_state(_expired_adventure_state())
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_ADV).text
    assert game.state.adventure.active is False
    assert 'Приключение пройдено' in body
    assert 'class="vacancies"' in body and 'data-journey' not in body


def test_v2_journey_leg_and_clock_helpers():
    """0.3.0r: жёлтая полоса показывает долю ТЕКУЩЕГО отрезка (туда / на месте /
    обратно – каждый заполняется заново). JS-близнецы – journeyLeg, journeyClock."""
    from web.main import _v2_clock, _v2_journey_leg
    assert _v2_journey_leg(0) == 0.0 and _v2_journey_leg(None) == 0.0
    assert _v2_journey_leg(22.5) == pytest.approx(0.5)
    assert _v2_journey_leg(50) == pytest.approx(0.5)      # середина стоянки на месте
    assert _v2_journey_leg(77.5) == pytest.approx(0.5)    # середина дороги домой
    assert _v2_journey_leg(100) == 1.0 and _v2_journey_leg(300) == 1.0
    assert _v2_clock(0) == "0:00:00" and _v2_clock(-5) == "0:00:00"
    assert _v2_clock(4320) == "1:12:00" and _v2_clock(86400 * 2 + 3 * 3600 + 245) == "2д 3:04:05"
    js = open("web/static/v2/app.js", encoding="utf-8").read()
    for name in ("function journeyLeg(p)", "function journeyClock(sec)", "function routeSplit(pts, pos, back)"):
        assert name in js


def test_v2_route_for_every_walk_and_split():
    """0.3.0r: у каждой прогулки есть маршрут по карте-картинке – от двери дома до
    своей точки на карте; деление маршрута отдаёт пройденное, остаток и героя."""
    import web.main as wm
    w, h = wm._V2_ADVENTURE_ROAD_SIZE
    for name, spot in wm._V2_ADVENTURE_MAP_RASTER.items():
        route = wm._v2_route(name)
        assert len(route) > 8, name
        assert wm._V2_ADVENTURE_ROUTE_UPTO[name] < len(wm._V2_ADVENTURE_ROAD), name
        assert route[0] == (205.0, 1078.0)
        assert route[-1] == (round(spot[0] * w / 100, 1), round(spot[1] * h / 100, 1))
        assert all(0 <= x <= w and 0 <= y <= h for x, y in route), name
    assert wm._v2_route("walk_unknown") == []
    line = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0)]
    half = wm._v2_route_split(line, 0.5)
    assert (half["x"], half["y"]) == (10.0, 0.0) and half["done"][0] == (0.0, 0.0)
    q = wm._v2_route_split(line, 0.25)
    assert (q["x"], q["y"]) == (5.0, 0.0) and q["rest"][-1] == (5.0, 0.0) and q["rest"][0] == (10.0, 10.0)
    assert q["flip"] is False and wm._v2_route_split(line, 0.25, back=True)["flip"] is True
    # Обратный путь: красным – пройденное от места до героя, пунктиром – путь до дома.
    b = wm._v2_route_split(line, 0.25, back=True)
    assert b["done"][0] == (10.0, 10.0) and b["done"][-1] == (5.0, 0.0)
    assert b["rest"] == [(0.0, 0.0), (5.0, 0.0)]
    home = wm._v2_route_split(line, 0.0, back=True)
    assert home["done"][0] == (10.0, 10.0) and home["done"][-1] == (0.0, 0.0)
    start, end = wm._v2_route_split(line, 0.0), wm._v2_route_split(line, 1.0)
    assert (start["x"], start["y"]) == (0.0, 0.0) and (end["x"], end["y"]) == (10.0, 10.0)
    assert wm._v2_route_split(line, 7)["x"] == 10.0 and wm._v2_route_split(line, -1)["x"] == 0.0


def test_v2_adventure_progress_bar_and_times():
    """0.3.0r: под дорожкой – процент текущего отрезка с сотыми и жёлтая полоса;
    0.3.0s: перед процентом – таймер до конца отрезка, строки времени нет."""
    state = _state_for_adventure()
    now = datetime.now().timestamp()
    state.adventure.active = True
    state.adventure.name = "walk_easy"
    state.adventure.start_ts = now - 900
    state.adventure.end_ts = now + 3600 * 3 - 900        # три часа, прошло 15 минут
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_ADV).text
    pct = float(body.split('data-journey-pct>', 1)[1].split('%', 1)[0])
    assert pct == pytest.approx(900 / (3 * 3600 * 0.45) * 100, abs=0.3)
    assert f'data-journey-fill style="width: {pct:.2f}%;"' in body
    # 0.3.0s: вместо строки времени – таймер до конца отрезка перед процентом.
    left = body.split('data-journey-left>', 1)[1].split('<', 1)[0]
    assert left.startswith("1:05:5") or left == "1:06:00"
    head = body.split('class="journey-head"', 1)[1].split('class="journey-bar"', 1)[0]
    assert head.index('data-journey-phase') < head.index('data-journey-timer') < head.index('data-journey-pct')
    assert 'data-journey-timer title="Осталось до конца отрезка">' in head      # не hidden
    assert 'journey-times' not in body and 'data-journey-elapsed' not in body and 'прошло' not in head
    assert 'data-left-out' not in body
    # Картинки карты в тестах нет – остаётся прежняя дорожка.
    assert 'class="journey-track"' in body and 'data-jmap' not in body


def test_v2_adventure_map_window_with_the_map_picture(tmp_path, monkeypatch):
    """0.3.0r: с картой-картинкой дорожку заменяет окно карты – маршрут по тропе,
    герой, дом и место, кнопки масштаба и указатели за кадр."""
    import web.main as wm
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    (tmp_path / "adventure-map.webp").write_bytes(b"x")
    (tmp_path / "icon-steps.webp").write_bytes(b"x")
    state = _state_for_adventure()
    now = datetime.now().timestamp()
    state.adventure.active = True
    state.adventure.name = "walk_easy"
    state.adventure.start_ts = now - 800
    state.adventure.end_ts = now + 200                    # 80% – идём обратно
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_ADV).text
    assert 'class="journey-track"' not in body
    assert 'data-jmap data-jmap-w="900" data-jmap-h="1285" data-jmap-route="205.0,1078.0 ' in body
    # 80% – обратный путь: пунктир (осталось) начинается у дома, красная линия – у места.
    end = wm._v2_route("walk_easy")[-1]
    assert body.count('data-jmap-rest points="205.0,1078.0 ') == 2
    assert body.count(f'data-jmap-done points="{end[0]:.1f},{end[1]:.1f} ') == 2
    assert 'data-jmap-mark="home"' in body and 'data-jmap-mark="dest"' in body
    assert '>Озеро</span>' in body and '>Дом</span>' in body
    assert 'data-jmap-hero style="left: ' in body and '/static/v2/img/icon-steps.webp' in body
    assert 'data-jmap-zoom="in"' in body and 'data-jmap-zoom="out"' in body and 'data-jmap-center' in body
    assert 'data-jmap-edge="dest" hidden' in body and 'data-jmap-edge="home" hidden' in body
    assert 'journey is-back journey-has-map"' in body
    assert 'aria-live="polite">Идём домой</p>' in body
    js = open("web/static/v2/app.js", encoding="utf-8").read()
    for name in ("function setupJourneyMaps()", "function jmapSetZoom(", "function jmapFit(", "function jmapEdges("):
        assert name in js


@pytest.mark.parametrize("share, left_start, pct", [
    (0.50, "0:00:5", 50.0),     # на месте: до конца стоянки 50 с из 1000
    (0.80, "0:03:2", 55.56),            # обратно: осталось 200 с
])
def test_v2_adventure_times_follow_the_phase(share, left_start, pct):
    state = _state_for_adventure()
    now = datetime.now().timestamp()
    state.adventure.active = True
    state.adventure.name = "walk_easy"
    state.adventure.start_ts = now - 1000 * share
    state.adventure.end_ts = now + 1000 * (1 - share)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_ADV).text
    left = body.split('data-journey-left>', 1)[1].split('<', 1)[0]
    assert left.startswith(left_start) or left in ("0:00:50", "0:03:20"), left
    assert float(body.split('data-journey-pct>', 1)[1].split('%', 1)[0]) == pytest.approx(pct, abs=0.5)


def test_v2_adventure_short_phase_text_for_the_district():
    """0.3.0s: подпись фазы короткая – помещается в одну строку с таймером."""
    state = _state_for_adventure()
    now = datetime.now().timestamp()
    state.adventure.active = True
    state.adventure.name = "walk_normal"
    state.adventure.start_ts = now - 500
    state.adventure.end_ts = now + 500
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_ADV).text
    assert 'aria-live="polite">В конце района</p>' in body
    assert 'data-phase-back="Идём домой"' in body


def test_v2_adventure_map_hero_stands_at_the_place(tmp_path, monkeypatch):
    """На месте (45–55% времени) герой стоит на точке места, пунктира не осталось;
    прогулка без маршрута при карте-картинке показывает прежнюю дорожку."""
    import web.main as wm
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    (tmp_path / "adventure-map.webp").write_bytes(b"x")
    state = _state_for_adventure()
    now = datetime.now().timestamp()
    state.adventure.active = True
    state.adventure.name = "walk_easy"
    state.adventure.start_ts, state.adventure.end_ts = now - 500, now + 500
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_ADV).text
        dest = body.split('data-jmap-mark="dest" style="', 1)[1].split('"', 1)[0]
        hero = body.split('data-jmap-hero style="', 1)[1].split('"', 1)[0]
        assert hero == dest
        end = wm._v2_route("walk_easy")[-1]
        assert f'data-jmap-rest points="{end[0]:.1f},{end[1]:.1f}"' in body
        monkeypatch.delitem(wm._V2_ADVENTURE_ROUTE_UPTO, "walk_easy")
        body = client.get("/status", headers=_V2_ADV).text
    assert 'data-jmap' not in body and 'class="journey-track"' in body


def test_v2_adventure_map_window_needs_the_raster_map(tmp_path, monkeypatch):
    """Запасная карта, нарисованная кодом, имеет другую тропу – маршрута на ней нет."""
    import web.main as wm
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    (tmp_path / "adventure-map.svg").write_text("<svg/>", encoding="utf-8")
    state = _state_for_adventure()
    now = datetime.now().timestamp()
    state.adventure.active = True
    state.adventure.name = "walk_easy"
    state.adventure.start_ts, state.adventure.end_ts = now - 100, now + 900
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_ADV).text
    assert 'data-jmap' not in body and 'class="journey-track"' in body


def test_v2_journey_helper_positions():
    """Туда 0→1 за первые 45%, стоим до 55%, обратно 1→0; на 100% — дома.
    JS-близнец journeyState в app.js обязан считать так же."""
    from web.main import _v2_journey
    assert _v2_journey(0) == (0.0, "out")
    assert _v2_journey(22.5) == (0.5, "out")
    assert _v2_journey(45) == (1.0, "at")
    assert _v2_journey(55) == (1.0, "at")
    assert _v2_journey(77.5) == (0.5, "back")
    assert _v2_journey(100) == (0.0, "done")
    assert _v2_journey(250) == (0.0, "done") and _v2_journey(-5) == (0.0, "out")
    assert _v2_journey(None) == (0.0, "out")
    from pathlib import Path
    js = (Path(__file__).parent.parent / "web" / "static" / "v2" / "app.js").read_text(encoding="utf-8")
    assert "JOURNEY_OUT = 0.45, JOURNEY_BACK = 0.55" in js
    assert "function journeyState(p)" in js


def test_v2_adventure_unknown_name_in_save_does_not_break_screen(monkeypatch):
    """Имя прогулки из сейва, которого нет в таблице: экран рисуется с общими
    подписями, а в путь к картинке мусор не попадает."""
    state = _state_for_adventure()
    now = datetime.now().timestamp()
    state.adventure.active = True
    state.adventure.name = "../../etc"
    state.adventure.start_ts = now - 10
    state.adventure.end_ts = now + 990
    _setup_state(state)
    import web.main as web_main
    asked: list = []
    real_asset = web_main._v2_asset
    monkeypatch.setattr(web_main, "_v2_asset", lambda *names: asked.extend(names) or real_asset(*names))
    with TestClient(app) as client:
        response = client.get("/status", headers=_V2_ADV)
    assert response.status_code == 200
    assert asked and not any(".." in name for name in asked)
    assert 'data-phase-out="Идём к цели"' in response.text
    assert 'Шансы на находку' not in response.text


def test_v2_adventure_done_notification_visible_on_screen():
    state = _state_for_adventure()
    state.push_session_event('adventure_done', name='walk_easy', drop=None, drop_ref=None)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_ADV).text
    assert 'Приключение пройдено' in body
    assert 'class="vacancies"' in body


def test_v2_price_button_macro_skips_zero_resources():
    from web.main import templates
    tpl = templates.env.from_string(
        '{% import "v2/_macros.html" as ui with context %}'
        '{{ ui.price_button("Начать", steps=12500, money=1770.9) }}')
    html = tpl.render()
    assert '<span class="btn-label">Начать</span>' in html
    assert f'{_emo("🏃")} 12 500' in html and f'{_emo("💰")} 1 770.90 $' in html and '🔋' not in html and '🕑' not in html
    full = templates.env.from_string(
        '{% import "v2/_macros.html" as ui with context %}'
        '{{ ui.price_button("Начать", energy=30, time="2 ч. 0 мин.") }}').render()
    assert f'<span>{_emo("🔋")} 30</span>' in full and f'<span>{_emo("🕑")} 2 ч. 0 мин.</span>' in full and '🏃' not in full


# ----- 4.69.2.3: экран «Спортзал» нового интерфейса -----

_V2_GYM = {"X-2Walks-UI": "v2:gym"}


def test_v2_gym_groups_cover_every_skill_exactly_once():
    from web.main import _GYM_SKILL_DISPLAY, _V2_GYM_GROUPS
    listed = [key for _, _, _, keys in _V2_GYM_GROUPS for key in keys]
    assert sorted(listed) == sorted(_GYM_SKILL_DISPLAY)
    assert len(listed) == len(set(listed)) == 24


def test_v2_gym_screen_renders_groups_and_skills():
    from web.main import _GYM_SKILL_DISPLAY, _V2_GYM_GROUPS
    _setup_state(_state_for_gym())
    with TestClient(app) as client:
        response = client.get("/gym")
    assert response.status_code == 200
    body = response.text
    assert '<h1 class="screen-title">Спортзал</h1>' in body
    assert '"X-2Walks-UI": "v2:gym"' in body.split("<body", 1)[1].split(">", 1)[0]
    assert body.count('name="gym-group" data-remember="gym-group"') == len(_V2_GYM_GROUPS) == 7
    for key, _, title, _ in _V2_GYM_GROUPS:
        assert f'data-remember-id="{key}"' in body
        assert f'<span class="vac-title">{title}</span>' in body
    assert body.count('<details class="skill') == 24
    for meta in _GYM_SKILL_DISPLAY.values():
        assert f'<span class="skill-title">{meta["title"]}</span>' in body
    assert 'class="tiles"' not in body and 'id="stats"' not in body
    assert 'id="active-sessions"' not in body


def test_v2_gym_skill_row_shows_level_cost_and_confirm_button():
    from web.main import _build_gym_skills
    _setup_state(_state_for_gym())
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_GYM).text
    stamina = next(s for s in _build_gym_skills(game.state) if s["key"] == "stamina")
    assert stamina["can_afford"]
    row = body[body.index('<span class="skill-title">Stamina</span>'):
               body.index('<span class="skill-title">Energy Max</span>')]
    assert f'{stamina["current_level"]} → {stamina["next_level"]}' in row
    assert stamina["effect"] in row
    assert 'hx-post="/web/gym/start"' in row and 'name="skill_name" value="stamina"' in row
    assert 'hx-confirm="Прокачать Stamina (' in row
    cost = row.split('skill-rates">', 1)[1].split('</summary>', 1)[0]
    assert f'{_emo("🏃")} {stamina["cost"]["steps"]:,}'.replace(",", " ") in cost
    assert f'{_emo("🔋")} {stamina["cost"]["energy"]}' in cost
    assert f'{_emo("🕑")} {stamina["cost"]["real_time"]}' in cost
    assert f'Тренировать до {stamina["next_level"]} ур.</button>' in row
    assert 'rate-short' not in row
    assert 'class="gym-ready"' in body               # зелёная точка у группы


def test_v2_gym_without_resources_marks_shortfall_and_hides_button():
    _setup_state(_state_for_gym(steps=0, energy=0, money=0))
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_GYM).text
    assert 'hx-post="/web/gym/start"' not in body
    assert 'class="gym-ready"' not in body
    assert f'class="rate-short">{_emo("🏃")}' in body
    assert 'Не хватает:' in body


def test_v2_gym_start_shows_training_and_hides_buttons():
    _setup_state(_state_for_gym())
    with TestClient(app) as client:
        body = client.post("/web/gym/start", data={"skill_name": "stamina"}, headers=_V2_GYM).text
    assert game.state.training.active is True
    assert 'id="active-sessions"' in body and 'data-open-session-modal="modal-training-session"' in body
    assert 'Идёт · Stamina' in body
    assert 'Новую тренировку можно начать после завершения этой.' in body
    assert 'hx-post="/web/gym/start"' not in body      # одна тренировка за раз
    assert 'Этот навык сейчас тренируется.' in body
    assert '<details class="skill skill-training"' in body
    # Прогресс продублирован в заголовке группы: процент, таймер, полоса.
    grp = body[body.index('data-remember-id="body"'):body.index('data-remember-id="steps"')]
    head = grp.split('</summary>', 1)[0]
    assert 'class="vac-max gym-pct"' in head and 'data-end-ts="' in head
    assert '<progress class="bar bar-blue gym-group-bar"' in head
    assert 'class="gym-ready"' not in body
    assert body.count('<details class="skill') == 24  # цены остаются видны


def test_v2_gym_start_error_is_visible_on_screen():
    _setup_state(_state_for_gym(steps=0, energy=0, money=0))
    with TestClient(app) as client:
        body = client.post("/web/gym/start", data={"skill_name": "stamina"}, headers=_V2_GYM).text
    assert game.state.training.active is False
    assert 'class="note note-error"' in body
    assert 'name="gym-group"' in body


def test_v2_gym_maxed_skill_has_no_button():
    from skill_training_data import MAX_GYM_SKILL_LEVEL
    state = _state_for_gym(steps=10**7, energy=10**4, money=10**7)
    state.gym.stamina = MAX_GYM_SKILL_LEVEL
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_GYM).text
    row = body[body.index('<span class="skill-title">Stamina</span>'):
               body.index('<span class="skill-title">Energy Max</span>')]
    assert f'{MAX_GYM_SKILL_LEVEL} · макс' in row
    assert 'hx-post="/web/gym/start"' not in row and 'skill-rates' not in row
    assert 'Достигнут максимум по таблице.' in row


def _gym_backpack_rows(body: str, title: str = "Размер инвентаря") -> list[tuple[str, str, str]]:
    """Строки таблицы в раскрытой строке навыка: (класс, подпись, значение)."""
    row = body[body.index(f'<span class="skill-title">{title}</span>'):]
    table = row.split('<ul class="ch-rows skill-table">', 1)[1].split('</ul>', 1)[0]
    return re.findall(
        r'<li class="(ch-row[^"]*)">\s*<span class="ch-row-label">([^<]*)</span>\s*'
        r'<b class="ch-row-value">([^<]*)</b>', table)


def test_v2_gym_backpack_skill_shows_where_the_slots_come_from():
    """0.3.0o (выбор владельца): у «Размера инвентаря» – таблица «база + навык +
    надетый рюкзак = всего», итог совпадает с вместимостью на вкладке «Инвентарь»."""
    from bonus import backpack_capacity
    state = _state_for_gym()
    state.gym.backpack_skill = 7
    state.equipment.back = {"item_name": ["Рюкзак"], "item_type": ["backpack"], "grade": ["a-grade"],
                            "characteristic": ["backpack_capacity"], "bonus": [6],
                            "quality": [80.0], "price": [100]}
    _setup_state(state)
    assert backpack_capacity(state) == 23
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_GYM).text
    assert _gym_backpack_rows(body) == [
        ("ch-row", "База", "10"),
        ("ch-row", "Навык", "7 → 8"),
        ("ch-row", "Надетый рюкзак", "+6"),
        ("ch-row ch-row-total", "Всего слотов в рюкзаке", "23 → 24"),
    ]
    row = body[body.index('<span class="skill-title">Размер инвентаря</span>'):]
    assert '<p class="hint">+1 слот за уровень</p>' in row
    assert "база 10" not in body
    # Таблица – только у «Размера инвентаря», Neatness и «Обучения».
    assert body.count('class="ch-rows skill-table"') == 3


def test_v2_gym_backpack_skill_table_without_backpack_broken_and_maxed():
    from skill_training_data import MAX_GYM_SKILL_LEVEL
    state = _state_for_gym()
    state.gym.backpack_skill = 3
    _setup_state(state)
    with TestClient(app) as client:
        rows = _gym_backpack_rows(client.get("/status", headers=_V2_GYM).text)
    assert rows[2] == ("ch-row ch-row-zero", "Надетый рюкзак", "0")
    assert rows[3] == ("ch-row ch-row-total", "Всего слотов в рюкзаке", "13 → 14")
    # Сломанный рюкзак слотов не даёт – и в таблице ноль с пометкой.
    state.equipment.back = {"item_name": ["Рюкзак"], "item_type": ["backpack"], "grade": ["s-grade"],
                            "characteristic": ["backpack_capacity"], "bonus": [8],
                            "quality": [0.0], "price": [0]}
    # На максимуме навыка стрелок нет.
    state.gym.backpack_skill = MAX_GYM_SKILL_LEVEL
    with TestClient(app) as client:
        rows = _gym_backpack_rows(client.get("/status", headers=_V2_GYM).text)
    assert rows == [
        ("ch-row", "База", "10"),
        ("ch-row", "Навык", str(MAX_GYM_SKILL_LEVEL)),
        ("ch-row ch-row-zero", "Надетый рюкзак (сломан)", "0"),
        ("ch-row ch-row-total", "Всего слотов в рюкзаке", str(10 + MAX_GYM_SKILL_LEVEL)),
    ]


def test_v2_gym_neatness_shows_steps_per_percent_of_quality():
    """0.3.0o (выбор владельца): у Neatness – сколько потраченных шагов уходит на
    1% качества без навыка, сейчас и после прокачки, и прибавка за уровень.
    Числа сверены с настоящим износом."""
    from inventory import Wear_Equipped_Items
    from skill_training_data import MAX_GYM_SKILL_LEVEL
    state = _state_for_gym()
    state.gym.neatness_in_using_things = 13
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_GYM).text
    assert _gym_backpack_rows(body, "Neatness") == [
        ("ch-row ch-row-zero", "Без навыка", "100 000"),
        ("ch-row", "Сейчас (13 ур.)", "114 943"),
        ("ch-row", "После прокачки (14 ур.)", "116 279"),
        ("ch-row ch-row-total", "Прибавка за уровень", "+1 336"),
    ]
    row = body[body.index('<span class="skill-title">Neatness</span>'):]
    assert '<p class="hint">−1% к износу экипировки за уровень</p>' in row
    assert 'Потраченных шагов на 1% качества:</p>' in row
    # Сверка с механикой: 114 943 потраченных шага снимают с предмета ровно 1%.
    item = {"item_name": ["Шлем"], "item_type": ["helmet"], "grade": ["c-grade"],
            "characteristic": ["stamina"], "bonus": [1], "quality": [50.0], "price": [25]}
    state.equipment.head = item
    Wear_Equipped_Items(state).decrease_durability(114_943)
    assert abs(item["quality"][0] - 49.0) < 0.001
    # На максимуме – без «после прокачки» и прибавки.
    state.gym.neatness_in_using_things = MAX_GYM_SKILL_LEVEL
    with TestClient(app) as client:
        rows = _gym_backpack_rows(client.get("/status", headers=_V2_GYM).text, "Neatness")
    assert rows == [
        ("ch-row ch-row-zero", "Без навыка", "100 000"),
        ("ch-row ch-row-total", f"Сейчас ({MAX_GYM_SKILL_LEVEL} ур.)", "142 857"),
    ]


def test_v2_gym_inspiration_shows_steps_to_next_level():
    """0.3.0o (выбор владельца): у «Обучения» – сколько шагов осталось потратить
    до следующего уровня без навыка, сейчас и после прокачки. «Сейчас» – то же
    число, что «До N-го уровня» на экране «Персонаж»."""
    from level import CharLevel
    state = _state_for_gym()
    state.gym.inspiration = 11
    state.char_level.level = 13
    state.steps.total_used = int(CharLevel.LEVEL_THRESHOLDS[13]) - 299_185
    state.steps.xp_bonus = 0.0
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_GYM).text
        character = client.get("/status", headers={"X-2Walks-UI": "v2:character"}).text
    assert _gym_backpack_rows(body, "Обучение") == [
        ("ch-row ch-row-zero", "Без навыка", "299 185"),
        ("ch-row", "Сейчас (11 ур.)", "269 537"),
        ("ch-row", "После прокачки (12 ур.)", "267 130"),
        ("ch-row ch-row-total", "Экономия за уровень", "−2 407"),
    ]
    row = body[body.index('<span class="skill-title">Обучение</span>'):]
    assert '<p class="hint">+1% к опыту за уровень</p>' in row
    assert 'Потратить шагов до 14-го уровня:</p>' in row
    assert "До 14-го уровня: <b>269 537</b> шагов" in character


def test_v2_gym_inspiration_at_level_cap_shows_xp_per_thousand_steps():
    """На максимальном уровне персонажа копить нечего – правило в общем виде."""
    from level import CharLevel
    state = _state_for_gym()
    state.gym.inspiration = 11
    state.char_level.level = CharLevel.MAX_LEVEL
    state.steps.total_used = int(max(CharLevel.LEVEL_THRESHOLDS.values())) + 5
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_GYM).text
    assert _gym_backpack_rows(body, "Обучение") == [
        ("ch-row ch-row-zero", "Без навыка", "1 000"),
        ("ch-row", "Сейчас (11 ур.)", "1 110"),
        ("ch-row", "После прокачки (12 ур.)", "1 120"),
        ("ch-row ch-row-total", "Прибавка за уровень", "+10"),
    ]
    assert 'Опыта за 1 000 потраченных шагов:</p>' in body


def test_v2_gym_unlisted_skill_falls_into_other_group(monkeypatch):
    """Новый навык, который забыли вписать в группы, не пропадает с экрана."""
    import web.main as web_main
    groups = tuple((k, e, t, tuple(x for x in keys if x != "trader"))
                   for k, e, t, keys in web_main._V2_GYM_GROUPS)
    monkeypatch.setattr(web_main, "_V2_GYM_GROUPS", groups)
    state = _state_for_gym()
    _setup_state(state)
    view = web_main._build_v2_gym_view(state, {"gym_skills": web_main._build_gym_skills(state)})
    other = next(g for g in view["groups"] if g["key"] == "other")
    assert "trader" in [s["key"] for s in other["skills"]]
    assert sum(len(g["skills"]) for g in view["groups"]) == 24


def test_v2_gym_group_memory_script_present():
    js = open("web/static/v2/app.js", encoding="utf-8").read()
    assert 'details[data-remember]' in js and 'function restoreRemembered()' in js
    assert 'localStorage.setItem("v2:" + key, value)' in js
    assert 'opened.matches("details[name]")' in js


def _gym_view(state):
    import web.main as web_main
    return web_main._build_v2_gym_view(state, {"gym_skills": web_main._build_gym_skills(state)})


def test_v2_gym_group_composition():
    state = _state_for_gym()
    state.gym.stamina, state.gym.speed_skill, state.gym.trader = 3, 4, 2
    _setup_state(state)
    view = _gym_view(state)
    assert [(g["key"], len(g["skills"])) for g in view["groups"]] == [
        ("body", 5), ("steps", 3), ("energy", 3), ("money", 3), ("bank", 3), ("forge", 4), ("other", 3)]
    assert "trader" in [s["key"] for g in view["groups"] if g["key"] == "money" for s in g["skills"]]
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_GYM).text
    assert 'сумма уровней' not in body          # в заголовке группы её нет — решение владельца


def test_v2_gym_ready_dot_is_per_group():
    """Точка — только у группы, где есть навык, на который хватает ресурсов."""
    from skill_training_data import MAX_GYM_SKILL_LEVEL
    state = _state_for_gym()
    for field in ("money_saving", "earnings_boost", "trader"):
        setattr(state.gym, field, MAX_GYM_SKILL_LEVEL)          # группа «Деньги» целиком на максимуме
    _setup_state(state)
    ready = {g["key"]: g["ready"] for g in _gym_view(state)["groups"]}
    assert ready["money"] is False and ready["body"] is True and ready["bank"] is True
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_GYM).text
    money = body[body.index('data-remember-id="money"'):body.index('data-remember-id="bank"')]
    assert 'class="gym-ready"' not in money
    assert body.count('class="gym-ready"') == 6


def test_v2_gym_money_in_row_and_full_confirm_text():
    from web.main import _build_gym_skills, _v2_money
    state = _state_for_gym()
    state.gym.money_saving = 7                                   # дробная цена после скидки
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_GYM).text
    sk = next(s for s in _build_gym_skills(game.state) if s["key"] == "stamina")
    assert sk["cost"]["money"] != int(sk["cost"]["money"])
    money = _v2_money(sk["cost"]["money"])
    row = body[body.index('<span class="skill-title">Stamina</span>'):
               body.index('<span class="skill-title">Energy Max</span>')]
    assert f'<span>{_emo("💰")} {money} $</span>' in row
    steps = f'{sk["cost"]["steps"]:,}'.replace(",", " ")
    assert (f'hx-confirm="Прокачать Stamina (0 → 1)? Спишется: 🏃 {steps} 🔋 {sk["cost"]["energy"]} '
            f'💰 {money} $, займёт {sk["cost"]["real_time"]}."') in row


def test_v2_gym_partial_shortfall_marks_only_missing_resource():
    _setup_state(_state_for_gym(money=0))
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_GYM).text
    row = body[body.index('<span class="skill-title">Stamina</span>'):
               body.index('<span class="skill-title">Energy Max</span>')]
    assert row.count('class="rate-short"') == 1 and f'class="rate-short">{_emo("💰")}' in row
    assert f'Не хватает: {_emo("💰")}' in row and '🏃' not in row.split('Не хватает:', 1)[1].split('</p>', 1)[0]
    assert 'hx-post="/web/gym/start"' not in row


def test_v2_gym_training_marks_only_its_skill_and_group():
    _setup_state(_state_for_gym())
    with TestClient(app) as client:
        client.post("/web/gym/start", data={"skill_name": "stamina"}, headers=_V2_GYM)
        page = client.get("/gym").text                         # загрузка страницы во время тренировки
        again = client.post("/web/gym/start", data={"skill_name": "trader"}, headers=_V2_GYM).text
    assert game.state.training.skill_name == "stamina"
    assert page.count('<details class="skill skill-training"') == 1
    assert page.count('class="vac-max gym-pct"') == 1 and page.count('gym-group-bar') == 2
    assert page.count('<span class="gym-what">Тренируется: Stamina → 1</span>') == 1
    assert page.count('<span>навыков: ') == 6
    assert page.count('class="gym-timer" data-end-ts=') == 1
    assert 'id="active-sessions"' in page and 'id="modal-training-session"' in page
    row = page[page.index('<span class="skill-title">Stamina</span>'):
               page.index('<span class="skill-title">Energy Max</span>')]
    assert '<span class="skill-progress">Тренируется · осталось <span data-end-ts=' in row
    assert '0 → 1' in row and 'Этот навык сейчас тренируется.' in row
    assert 'skill-rates' not in row                               # цена уже уплачена
    view = _gym_view(game.state)
    assert [g["key"] for g in view["groups"] if g["in_training"]] == ["body"]
    # Повторный старт (устаревшая страница): отказ виден на этом же экране.
    assert 'class="note note-error"' in again and 'name="gym-group"' in again


def test_v2_gym_leftovers_shown_even_without_other_group(monkeypatch):
    import web.main as web_main
    monkeypatch.setattr(web_main, "_V2_GYM_GROUPS",
                        tuple(g for g in web_main._V2_GYM_GROUPS if g[0] != "other"))
    state = _state_for_gym()
    _setup_state(state)
    view = _gym_view(state)
    assert view["groups"][-1]["key"] == "other"
    assert sum(len(g["skills"]) for g in view["groups"]) == 24


def test_v2_gym_active_training_without_skill_name_still_blocks_start():
    """Битый сейв: active без имени навыка — сервер старт не даст, значит и
    экран кнопок не показывает."""
    state = _state_for_gym()
    state.training.active = True
    state.training.skill_name = None
    _setup_state(state)
    view = _gym_view(state)
    assert view["active"] is True and not any(g["ready"] for g in view["groups"])


def test_v2_gym_finish_button_for_expired_timer():
    _setup_state(_state_for_gym())
    with TestClient(app) as client:
        body = client.post("/web/gym/start", data={"skill_name": "stamina"}, headers=_V2_GYM).text
    btn = body.split('class="btn btn-wide gym-claim"', 1)[1].split('>', 1)[0]
    assert ' hidden' in btn and 'data-claim-end-ts="' in btn and 'data-claim-now-ts="' in btn
    assert 'hx-get="/status"' in btn and 'hx-disabled-elt="this"' in btn
    js = (__import__("pathlib").Path(__file__).parent.parent / "web/static/v2/app.js").read_text(encoding="utf-8")
    assert "function syncClaims()" in js and "claimOffset" in js


# ----- 4.69.2.4: экран «Банк» нового интерфейса -----

_V2_BANK = {"X-2Walks-UI": "v2:bank"}


def _bank_view(state):
    """`v2.bank` так, как его получает шаблон."""
    from web.main import _build_bank_view, _build_v2_bank_view
    return _build_v2_bank_view(state, {"bank_view": _build_bank_view(state)})


def _bank_ops(card):
    return {op["key"]: op for op in card["ops"]}


def test_v2_bank_screen_renders_both_cards():
    _setup_state(_state_for_bank(money=1000.0, banking=12, loan_capacity=15, loan_reduction=15))
    with TestClient(app) as client:
        response = client.get("/bank")
    assert response.status_code == 200
    body = response.text
    assert '<h1 class="screen-title">Банк</h1>' in body
    assert '"X-2Walks-UI": "v2:bank"' in body.split("<body", 1)[1].split(">", 1)[0]
    assert 'id="bank-deposit"' in body and 'id="bank-loan"' in body
    assert '<span class="bank-rate">12.0% годовых</span>' in body
    assert '<span class="bank-rate bank-rate-loan">85.0% годовых</span>' in body
    assert '<span>Лимит 1 500 $</span>' in body and '<span>доступно 1 500 $</span>' in body
    for action in ('deposit', 'deposit_all', 'take_loan'):
        assert f'hx-post="/web/bank/{action}"' in body
    # Пустой депозит и нет долга: снимать и гасить нечего — подсказки вместо форм.
    assert 'На депозите пусто.' in body and 'Долга нет.' in body
    assert 'hx-post="/web/bank/withdraw"' not in body and 'hx-post="/web/bank/repay_loan"' not in body
    assert 'class="tiles"' not in body and 'id="stats"' not in body


def test_v2_home_tile_leads_to_bank_screen():
    _setup_state(_state_for_bank())
    with TestClient(app) as client:
        body = client.get("/").text
    assert 'href="/bank"' in body and 'href="/#bank"' not in body


def test_v2_bank_confirm_only_on_take_loan():
    state = _state_for_bank(money=500.0, loan_reduction=20)
    state.bank.deposit_amount = 300.0
    state.bank.deposit_last_interest_ts = time.time()
    state.bank.loan_amount = 200.0
    state.bank.loan_last_interest_ts = time.time()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_BANK).text
    assert body.count('hx-confirm=') == 1
    form = body.split('hx-post="/web/bank/take_loan"', 1)[1].split('>', 1)[0]
    assert 'hx-confirm="Взять кредит под 80.0% годовых? Проценты начисляются каждую секунду."' in form
    for action in ('deposit', 'deposit_all', 'withdraw', 'withdraw_all', 'take_loan',
                   'repay_loan', 'repay_all'):
        assert body.count(f'hx-post="/web/bank/{action}"') == 1, action


def test_v2_bank_quick_amounts_and_all():
    state = _state_for_bank(money=1000.75)
    view = _bank_view(state)
    op = _bank_ops(view["deposit"])["in"]
    assert op["max"] == 1000
    assert op["chips"] == [
        {"label": "25%", "amount": 250, "all": False},
        {"label": "50%", "amount": 500, "all": False},
        {"label": "Всё", "amount": 1000, "all": True},
    ]
    # «Всё» уходит на отдельный адрес и забирает копейки.
    assert op["all_action"] == "/web/bank/deposit_all" and op["all_amount"] == 1000.75


def test_v2_bank_small_amounts_drop_duplicate_chips():
    view = _bank_view(_state_for_bank(money=1.0))
    op = _bank_ops(view["deposit"])["in"]
    assert [c["label"] for c in op["chips"]] == ["Всё"]
    view = _bank_view(_state_for_bank(money=3.0))
    assert [(c["label"], c["amount"]) for c in _bank_ops(view["deposit"])["in"]["chips"]] == [
        ("50%", 1), ("Всё", 3)]


def test_v2_bank_cents_only_offers_just_all_button():
    state = _state_for_bank(money=0.4)
    _setup_state(state)
    op = _bank_ops(_bank_view(state)["deposit"])["in"]
    assert op["max"] == 0 and op["chips"] == [] and op["all_action"] == "/web/bank/deposit_all"
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_BANK).text
    pane = body.split('data-bank-pane="in"', 1)[1].split('id="bank-loan"', 1)[0]
    assert 'Внести всё · 0.40 $' in pane and 'data-amount-input' not in pane
    assert op["usable"]


def test_v2_bank_empty_wallet_shows_hint():
    op = _bank_ops(_bank_view(_state_for_bank(money=0.0))["deposit"])["in"]
    assert op["max"] == 0 and not op["all_action"] and op["empty"] == "В кошельке нет денег."


def test_v2_bank_loan_room_counts_cents_of_debt():
    """Долг 100.50 при лимите 1000: взять можно 899 — 900 сервер отклонит."""
    from web.main import _validate_and_apply_bank_op
    state = _state_for_bank(money=0.0)
    state.bank.loan_amount = 100.5
    state.bank.loan_last_interest_ts = time.time()
    view = _bank_view(state)
    assert view["loan"]["room"] == 899
    assert _bank_ops(view["loan"])["take"]["max"] == 899
    _setup_state(state)
    # 6.11: отказ называет честный свободный лимит, а не общее «не удалось».
    assert 'доступно: 899 $' in _validate_and_apply_bank_op(state, 'take_loan', 900)
    assert _validate_and_apply_bank_op(state, 'take_loan', 899) is None


def test_v2_bank_repay_all_only_when_wallet_covers_debt():
    state = _state_for_bank(money=50.0)
    state.bank.loan_amount = 200.0
    state.bank.loan_last_interest_ts = time.time()
    view = _bank_view(state)
    op = _bank_ops(view["loan"])["repay"]
    assert op["max"] == 50 and not op["all_action"]
    assert op["chips"][-1] == {"label": "Всё", "amount": 50, "all": False}
    state.money = 500.0
    state.bank.loan_amount = 200.5
    op = _bank_ops(_bank_view(state)["loan"])["repay"]
    assert op["max"] == 201                            # ceil(долг): такая сумма закрывает кредит
    assert op["all_action"] == "/web/bank/repay_all"
    assert op["all_amount"] == pytest.approx(200.5, abs=0.01)


def test_v2_bank_per_day_and_used_limit():
    state = _state_for_bank(banking=10, loan_capacity=10, loan_reduction=0)
    state.bank.deposit_amount = 3650.0
    state.bank.deposit_last_interest_ts = time.time()
    state.bank.loan_amount = 365.0
    state.bank.loan_last_interest_ts = time.time()
    state.bank.total_interest_earned = 12.34
    view = _bank_view(state)
    assert view["deposit"]["per_day"] == pytest.approx(1.0, abs=0.001)   # 3650 × 10% / 365
    assert view["loan"]["per_day"] == pytest.approx(1.0, abs=0.001)      # 365 × 100% / 365
    assert view["loan"]["used_pct"] == pytest.approx(36.5, abs=0.01)
    assert view["deposit"]["earned"] == 12.34
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_BANK).text
    assert '≈ +1.000 $ в день' in body and '≈ −1.000 $ в день' in body
    assert 'заработано за всё время: +12.34 $' in body
    assert 'class="bank-sum bank-debt"' in body


def test_v2_bank_locked_without_skills_links_to_gym_group():
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    _setup_state(state)
    view = _bank_view(state)
    assert view["locked"] and not view["deposit"]["ops"] and not view["loan"]["ops"]
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_BANK).text
    assert body.count('data-remember-set="gym-group" data-remember-value="bank"') == 2
    assert 'Banking Interest Rate' in body and 'Loan Capacity' in body
    assert 'hx-post="/web/bank/' not in body
    assert body.count('bank-locked') == 2


def test_v2_bank_gym_link_targets_existing_group():
    from web.main import _V2_GYM_GROUPS
    assert "bank" in [key for key, _, _, _ in _V2_GYM_GROUPS]


def test_v2_bank_debt_without_capacity_can_still_be_repaid():
    state = _state_for_bank(money=500.0, loan_capacity=0)
    state.bank.loan_amount = 100.0
    state.bank.loan_last_interest_ts = time.time()
    view = _bank_view(state)
    assert [op["key"] for op in view["loan"]["ops"]] == ["repay"]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_BANK).text
    assert 'hx-post="/web/bank/repay_loan"' in body and 'hx-post="/web/bank/take_loan"' not in body
    assert body.split('id="bank-loan"', 1)[1].count('data-bank-tab=') == 1   # одна кнопка


def test_v2_bank_deposit_keeps_player_on_bank_screen():
    state = _state_for_bank(money=1000.0)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/bank/deposit", data={"amount": 400}, headers=_V2_BANK).text
    assert state.money == pytest.approx(600.0) and state.bank.deposit_amount == pytest.approx(400.0, abs=0.01)
    assert 'id="bank-deposit"' in body and '<div class="bank-sum">400.00 $</div>' in body
    assert 'class="tiles"' not in body and 'id="bank"' not in body
    # Теперь есть что снимать: форма «Снять» на месте.
    assert 'hx-post="/web/bank/withdraw"' in body and 'hx-post="/web/bank/withdraw_all"' in body


def test_v2_bank_error_is_visible_on_screen():
    state = _state_for_bank(money=10.0)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/bank/deposit", data={"amount": 400}, headers=_V2_BANK).text
    assert 'class="note note-error"' in body and 'Недостаточно денег' in body
    assert state.money == 10.0 and 'id="bank-deposit"' in body


def test_v2_bank_forms_collapsed_until_asked():
    """Экран открывают чаще посмотреть: все формы свёрнуты, кнопки не нажаты."""
    state = _state_for_bank(money=500.0)
    state.bank.deposit_amount = 300.0
    state.bank.deposit_last_interest_ts = time.time()
    state.bank.loan_amount = 100.0
    state.bank.loan_last_interest_ts = time.time()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_BANK).text
    assert body.count('data-bank-pane=') == 4
    for key in ("in", "out", "take", "repay"):
        assert f'data-bank-pane="{key}" hidden>' in body
        assert re.search(rf'data-bank-tab="{key}" aria-expanded="false"\s*>', body)
    assert 'is-on' not in body and 'disabled' not in body


def test_v2_bank_impossible_operation_is_disabled_button_without_form():
    state = _state_for_bank(money=0.0)
    state.bank.deposit_amount = 300.0
    state.bank.deposit_last_interest_ts = time.time()
    view = _bank_view(state)
    usable = {op["key"]: op["usable"] for card in ("deposit", "loan") for op in view[card]["ops"]}
    assert usable == {"in": False, "out": True, "take": True, "repay": False}
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_BANK).text
    assert re.search(r'data-bank-tab="in" aria-expanded="false"\s+disabled title="В кошельке нет денег."', body)
    assert re.search(r'data-bank-tab="repay" aria-expanded="false"\s+disabled title="Долга нет."', body)
    assert 'data-bank-pane="in"' not in body and 'data-bank-pane="repay"' not in body
    assert 'data-bank-pane="out" hidden>' in body and 'data-bank-pane="take" hidden>' in body


def test_v2_bank_amount_form_markup():
    """Разметка, на которой держится JS поля суммы и путь «всё до копейки»."""
    _setup_state(_state_for_bank(money=1000.75))
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_BANK).text
    pane = body.split('data-bank-pane="in"', 1)[1].split('data-bank-pane="out"', 1)[0]
    assert 'data-amount-form data-amount-verb="Внести"' in pane
    assert 'max="1000"' in pane and 'data-amount-input' in pane
    for amount in (250, 500):
        assert re.search(rf'<button type="button" class="chip-btn" data-amount-chip data-amount="{amount}"\s*>', pane)
    assert re.search(r'data-amount-chip data-amount="1000"\s+data-amount-all>Всё<', pane)
    assert 'class="btn btn-wide amount-main" data-amount-label>Внести<' in pane
    all_btn = pane.split('amount-all"', 1)[1]
    assert all_btn.startswith(' hx-post="/web/bank/deposit_all"') and 'Внести всё · 1 000.75 $' in all_btn
    assert '<button type="button" class="btn btn-wide amount-all"' in pane


def test_v2_bank_withdraw_operation():
    state = _state_for_bank(money=0.0)
    state.bank.deposit_amount = 300.6
    state.bank.deposit_last_interest_ts = None
    op = _bank_ops(_bank_view(state)["deposit"])["out"]
    assert op["max"] == 300 and op["action"] == "/web/bank/withdraw"
    assert op["all_action"] == "/web/bank/withdraw_all" and op["all_amount"] == 300.6
    state.bank.deposit_amount = 0.5
    op = _bank_ops(_bank_view(state)["deposit"])["out"]
    assert op["max"] == 0 and op["chips"] == [] and op["all_action"] == "/web/bank/withdraw_all"


def test_v2_money_filter_decimals():
    from web.main import _v2_money
    assert _v2_money(1770.9) == '1 770.90'
    assert _v2_money(0.09824, 3) == '0.098' and _v2_money(1234.5, 3) == '1 234.500'


def test_v2_bank_exhausted_limit_and_tiny_per_day():
    state = _state_for_bank(money=0.0, banking=1, loan_capacity=1)
    state.bank.deposit_amount = 100.0                   # 1% годовых → 0.0027 $ в день
    state.bank.deposit_last_interest_ts = time.time()
    state.bank.loan_amount = 150.0                      # долг выше лимита 100
    state.bank.loan_last_interest_ts = time.time()
    view = _bank_view(state)
    assert view["loan"]["room"] == 0 and view["loan"]["used_pct"] == 100.0
    assert _bank_ops(view["loan"])["take"]["max"] == 0
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_BANK).text
    assert 'Кредитный лимит исчерпан.' in body
    assert 'В кошельке нет денег на погашение.' in body
    assert '≈ +0.003 $ в день' in body and '≈ −0.411 $ в день' in body


def test_v2_home_bank_tile_shows_deposit_and_debt():
    state = _state_for_bank(money=100.0)
    state.bank.deposit_amount = 512.25
    state.bank.deposit_last_interest_ts = None
    state.bank.loan_amount = 100.0
    state.bank.loan_last_interest_ts = None
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/").text
    tile = body.split('class="tile tile-bank"', 1)[1].split('</a>', 1)[0]
    assert '<span class="tile-badge">512.25 $</span>' in tile
    assert '<span class="tile-badge tile-badge-debt">−100.00 $</span>' in tile
    # Долг есть только у Банка.
    assert body.count('tile-badge-debt') == 1


def test_v2_home_bank_tile_without_deposit_and_debt():
    _setup_state(_state_for_bank())
    with TestClient(app) as client:
        body = client.get("/").text
    tile = body.split('class="tile tile-bank"', 1)[1].split('</a>', 1)[0]
    assert 'tile-badge' not in tile                      # банк открыт, но пуст
    locked = GameState.default_new_game()
    locked.date_last_enter = str(datetime.now().date())
    _setup_state(locked)
    with TestClient(app) as client:
        body = client.get("/").text
    tile = body.split('class="tile tile-bank"', 1)[1].split('</a>', 1)[0]
    assert '<span class="tile-badge">🔒</span>' in tile and 'tile-badge-debt' not in tile


def test_v2_tile_money_drops_cents_on_large_sums():
    from web.main import _v2_tile_money
    assert _v2_tile_money(512.25) == '512.25 $'
    assert _v2_tile_money(9999.99) == '9 999.99 $'
    assert _v2_tile_money(12540.25) == '12 540 $'
    assert _v2_tile_money(1254000.0) == '1.25M $'


# ----- 4.69.2.5: экран «Инвентарь» нового интерфейса -----

_V2_INV = {"X-2Walks-UI": "v2:inventory"}


def _inv_item(item_type='ring', grade='c-grade', characteristic='luck', bonus=1,
              quality=80.0, price=100):
    return {'item_name': [item_type], 'item_type': [item_type], 'grade': [grade],
            'characteristic': [characteristic], 'bonus': [bonus],
            'quality': [quality], 'price': [price]}


def _state_for_inventory(items=None):
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.inventory = items if items is not None else [
        _inv_item('ring', 'c-grade', 'luck', 1, price=100),
        _inv_item('shoes', 's-grade', 'stamina', 4, quality=55.5, price=400),
        _inv_item('ring', 'a-grade', 'energy_max', 3, price=300),
    ]
    return state


def _inv_view(state):
    from web.main import _build_inventory_view, _build_v2_inventory_view
    from bonus import backpack_capacity
    return _build_v2_inventory_view(state, {
        "inventory_view": _build_inventory_view(state),
        "inventory_capacity": backpack_capacity(state)})


def test_v2_inventory_screen_renders_items_newest_first():
    _setup_state(_state_for_inventory())
    with TestClient(app) as client:
        response = client.get("/inventory")
    assert response.status_code == 200
    body = response.text
    assert '<h1 class="screen-title">Инвентарь</h1>' in body
    assert '"X-2Walks-UI": "v2:inventory"' in body.split("<body", 1)[1].split(">", 1)[0]
    assert 'Занято <b>3</b> из <b>10</b>' in body
    assert body.count('data-inv-item') == 3
    # Сервер отдаёт «новые сверху»: индексы 2, 1, 0.
    assert re.findall(r'data-inv-idx="(\d+)"', body) == ['2', '1', '0']
    assert '<span class="vac-title">Кольцо</span>' in body and '<span class="vac-title">Обувь</span>' in body
    assert '<span class="item-bonus">+3 Energy Max</span>' in body
    assert '<span class="item-bonus">+4 Stamina</span>' in body
    assert '<span>качество <b class="q q-high">55.50</b></span>' in body
    assert '<span class="grade grade-s">S</span>' in body and '<span class="grade grade-a">A</span>' in body
    assert 'class="tiles"' not in body and 'id="stats"' not in body


def test_v2_inventory_tab_is_active_and_links_to_screen():
    _setup_state(_state_for_inventory())
    with TestClient(app) as client:
        inv = client.get("/inventory").text
        home = client.get("/").text
        bank = client.get("/bank").text
    assert 'class="tab is-active" href="/inventory" aria-current="page"' in inv
    assert inv.count('aria-current="page"') == 1
    assert 'class="tab" href="/inventory"' in home and 'class="tab is-active" href="/"' in home
    assert 'class="tab is-active" href="/"' in bank          # локация — подсвечена «Главная»


def test_v2_inventory_filters_and_sorts_markup():
    _setup_state(_state_for_inventory())
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_INV).text
    assert 'data-inv-filter="all" aria-pressed="true" aria-label="Все: 3">Все<' in body
    assert re.search(r'data-inv-filter="ring" aria-pressed="false"\s+aria-label="Кольца: 2"', body)
    assert re.search(r'data-inv-filter="shoes" aria-pressed="false"\s+aria-label="Обувь: 1"', body)
    assert 'data-inv-filter="helmet"' not in body               # пустые типы не показываются
    assert re.findall(r'data-inv-sort="(\w+)"', body) == ['new', 'grade', 'type', 'quality']
    assert 'data-inv-quality="55.5"' in body and 'data-inv-quality="80.0"' in body
    ring_a = body.split('data-inv-idx="2"', 1)[1].split('>', 1)[0]
    assert 'data-inv-type="ring"' in ring_a and 'data-inv-type-rank="3"' in ring_a
    assert 'data-inv-grade-rank="2"' in ring_a and 'data-inv-bonus="3"' in ring_a


def test_v2_inventory_single_type_has_no_filter_chips():
    _setup_state(_state_for_inventory([_inv_item(), _inv_item(bonus=2)]))
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_INV).text
    assert 'data-inv-filter' not in body and 'data-inv-sort="grade"' in body
    _setup_state(_state_for_inventory([_inv_item()]))
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_INV).text
    assert 'data-inv-sort' not in body


def test_v2_inventory_ring_has_two_fingers_and_sell_with_confirm():
    state = _state_for_inventory()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_INV).text
    ring = body.split('data-inv-idx="2"', 1)[1].split('</details>', 1)[0]
    assert ring.count('hx-post="/web/equipment/wear"') == 2
    assert 'name="slot_attr" value="finger_01"' in ring and 'name="slot_attr" value="finger_02"' in ring
    assert '>На палец 1<' in ring and '>На палец 2<' in ring
    assert ring.count('name="inventory_index" value="2"') == 2
    assert 'hx-confirm="Продать «Кольцо A · +3 Energy Max» за 300.00 $?"' in ring
    assert 'name="index" value="2"' in ring and '>Продать · 300.00 $<' in ring
    shoes = body.split('data-inv-idx="1"', 1)[1].split('</details>', 1)[0]
    assert shoes.count('hx-post="/web/equipment/wear"') == 1 and '>Надеть<' in shoes
    # Подтверждение — только у продажи.
    assert body.count('hx-confirm=') == 3


def test_v2_inventory_sell_price_includes_trader_skill():
    state = _state_for_inventory([_inv_item(price=200)])
    state.gym.trader = 10
    assert _inv_view(state)["rows"][0]["sell_price"] == pytest.approx(220.0)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_INV).text
    assert '>Продать · 220.00 $<' in body and 'за 220.00 $?"' in body


@pytest.mark.parametrize("screen", ["work", "adventure", "gym", "bank"])
def test_v2_location_screens_highlight_home_tab(screen):
    _setup_state(_state_for_inventory())
    with TestClient(app) as client:
        body = client.get(f"/{screen}").text
    assert 'class="tab is-active" href="/" aria-current="page"' in body
    assert body.count('aria-current="page"') == 1


def test_v2_inventory_compare_with_worn_item():
    state = _state_for_inventory([
        _inv_item('shoes', 'a-grade', 'stamina', 3),
        _inv_item('shoes', 'c-grade', 'stamina', 1),
        _inv_item('shoes', 'b-grade', 'stamina', 2),
        _inv_item('shoes', 'b-grade', 'luck', 5),
    ])
    state.equipment.foots = _inv_item('shoes', 'b-grade', 'stamina', 2)
    by_index = {it["index"]: it for it in _inv_view(state)["rows"]}
    assert [by_index[i]["compare"][0]["verdict"] for i in range(4)] == ['up', 'down', 'same', '']
    assert by_index[0]["compare"][0] == {"slot": "Ступни", "worn": "B · +2 Stamina", "verdict": "up"}
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_INV).text
    assert '▲ этот лучше' in body and '▼ этот хуже' in body and '= так же' in body
    assert '<span class="item-compare-slot">Ступни:</span>' in body


def test_v2_inventory_compare_empty_slot_and_two_fingers():
    state = _state_for_inventory([_inv_item('ring', 'a-grade', 'luck', 3)])
    state.equipment.finger_02 = _inv_item('ring', 'c-grade', 'luck', 1)
    compare = _inv_view(state)["rows"][0]["compare"]
    assert compare == [
        {"slot": "Палец 1", "worn": "", "verdict": ""},
        {"slot": "Палец 2", "worn": "C · +1 Luck", "verdict": "up"},
    ]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_INV).text
    assert '<span>пусто</span>' in body


def test_v2_inventory_broken_item_marked_and_counts_as_zero():
    state = _state_for_inventory([_inv_item('shoes', 's-grade', 'stamina', 4, quality=0)])
    state.equipment.foots = _inv_item('shoes', 'c-grade', 'stamina', 1)
    item = _inv_view(state)["rows"][0]
    assert item["broken"] and item["bonus_value"] == 0 and item["bonus_label"] == "+4 Stamina"
    assert item["compare"][0]["verdict"] == "down"          # сломанный S хуже целого C
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_INV).text
    assert 'item-broken' in body and '<span aria-hidden="true">🛠</span> сломан' in body and '<a href="/forge">Починить в Кузнице</a>' in body
    # Надетый сломанный предмет тоже считается за ноль.
    state.inventory = [_inv_item('shoes', 'c-grade', 'stamina', 1)]
    state.equipment.foots = _inv_item('shoes', 's-grade', 'stamina', 4, quality=0)
    worn = _inv_view(state)["rows"][0]["compare"][0]
    assert worn == {"slot": "Ступни", "worn": "S · +4 Stamina · сломан", "verdict": "up"}


def test_v2_inventory_backpack_shows_slots():
    # Слоты — по грейду (A = 6, C = 2), поле bonus у рюкзака не читается.
    state = _state_for_inventory([_inv_item('backpack', 'a-grade', 'backpack_capacity', 1)])
    state.equipment.back = _inv_item('backpack', 'c-grade', 'backpack_capacity', 9)
    item = _inv_view(state)["rows"][0]
    assert item["name"] == "Рюкзак" and item["bonus_label"] == "+6 слотов" and item["bonus_value"] == 6
    assert item["compare"][0] == {"slot": "Спина", "worn": "C · +2 слотов", "verdict": "up"}
    state.equipment.back = _inv_item('backpack', 's-grade', 'backpack_capacity', 8, quality=0)
    worn = _inv_view(state)["rows"][0]["compare"][0]
    assert worn == {"slot": "Спина", "worn": "S · +8 слотов · сломан", "verdict": "up"}   # сломанный = 0


def test_v2_inventory_shop_consumable_with_empty_fields_renders():
    """Расходник из магазина: grade/quality — пустые списки (TASKS 6.14)."""
    food = {'item_name': ['cheeseburger'], 'item_type': ['food'], 'grade': [],
            'characteristic': ['energy'], 'bonus': [5], 'quality': [], 'price': [10]}
    state = _state_for_inventory([food])
    item = _inv_view(state)["rows"][0]
    assert item["wear"] == [] and item["compare"] == [] and item["emoji"] == "📦"
    assert not item["broken"] and item["quality"] == ""
    assert item["name"] == "Cheeseburger" and item["grade"] == "" and item["title"] == "Cheeseburger · +5 Energy"
    drink = dict(food, item_name=['coffee'], item_type=['drink'], bonus=[25])
    view = _inv_view(_state_for_inventory([food, drink]))
    assert [(f["key"], f["text"]) for f in view["filters"]] == [("drink", "Drink"), ("food", "Food")]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_INV).text
    assert 'hx-post="/web/equipment/wear"' not in body and 'hx-post="/web/inventory/sell"' in body
    assert 'class="grade' not in body and 'hx-confirm="Продать «Cheeseburger · +5 Energy» за' in body


def test_v2_inventory_empty_state():
    _setup_state(_state_for_inventory([]))
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_INV).text
    assert 'Инвентарь пуст' in body and 'href="/adventure"' in body
    assert 'data-inv-list' not in body and 'Занято <b>0</b> из <b>10</b>' in body


def test_v2_inventory_full_mark():
    state = _state_for_inventory([_inv_item() for _ in range(10)])
    view = _inv_view(state)
    assert view["full"] and view["used_pct"] == 100.0
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_INV).text
    assert '<span class="inv-full">полон</span>' in body


def test_v2_inventory_sell_keeps_player_on_screen():
    state = _state_for_inventory()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/inventory/sell", data={"index": 1}, headers=_V2_INV).text
    assert len(state.inventory) == 2 and state.money == pytest.approx(400.0)
    assert 'data-inv-list' in body and body.count('data-inv-item') == 2
    assert 'class="tiles"' not in body and 'id="inventory"' not in body
    assert 'Обувь' not in body.split('data-inv-list', 1)[1]


def test_v2_inventory_wear_moves_item_to_slot_and_swaps():
    state = _state_for_inventory()
    state.equipment.finger_01 = _inv_item('ring', 'c-grade', 'luck', 2)
    worn_before = state.equipment.finger_01
    target = state.inventory[2]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/equipment/wear",
                           data={"inventory_index": 2, "slot_attr": "finger_01"}, headers=_V2_INV).text
    assert state.equipment.finger_01 is target
    assert any(it is worn_before for it in state.inventory) and len(state.inventory) == 3
    assert body.count('data-inv-item') == 3 and 'note-error' not in body


def test_v2_inventory_error_is_visible_on_screen():
    _setup_state(_state_for_inventory())
    with TestClient(app) as client:
        body = client.post("/web/inventory/sell", data={"index": 99}, headers=_V2_INV).text
    assert 'class="note note-error"' in body and 'data-inv-list' in body


def test_v2_notices_link_to_inventory_screen_except_on_it():
    state = _state_with_pending_and_full_inventory()
    _setup_state(state)
    with TestClient(app) as client:
        home = client.get("/status", headers={"X-2Walks-UI": "v2"}).text
        inv = client.get("/status", headers=_V2_INV).text
    assert 'href="/inventory" class="btn btn-ghost">🎒 Освободить место' in home
    assert 'Найдена находка' in inv and 'Освободить место' not in inv
    assert '/#inventory' not in home and '/#inventory' not in inv


@pytest.mark.parametrize("quality, css", [
    (100.0, "q-high"), (50.0, "q-high"), (49.9, "q-mid"), (20.0, "q-mid"),
    (19.9, "q-low"), (0.1, "q-low"),
])
def test_v2_inventory_quality_colour_zones(quality, css):
    """Пороги — как у Кузницы в CLI: от 50 зелёное, 20–50 жёлтое, ниже 20 красное."""
    state = _state_for_inventory([_inv_item(quality=quality)])
    assert _inv_view(state)["rows"][0]["quality_class"] == css
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_INV).text
    assert f'<b class="q {css}">{quality:.2f}</b>' in body


def test_v2_quality_class_without_quality():
    from web.main import _v2_quality_class
    assert _v2_quality_class({'quality': []}) == "" and _v2_quality_class({}) == ""


def test_v2_inventory_quality_value_for_sorting():
    """Сортировка «Качество» — на стороне браузера по data-inv-quality; предмет
    без качества (расходник) получает значение выше любого настоящего."""
    food = {'item_name': ['cheeseburger'], 'item_type': ['food'], 'grade': [],
            'characteristic': ['energy'], 'bonus': [5], 'quality': [], 'price': [10]}
    state = _state_for_inventory([_inv_item(quality=0), _inv_item(quality=100.0), food])
    values = {row["index"]: row["quality_value"] for row in _inv_view(state)["rows"]}
    assert values == {0: 0.0, 1: 100.0, 2: 999.0}


def test_v2_inventory_quality_sort_exists_in_js():
    from pathlib import Path
    js = (Path(__file__).resolve().parent.parent / "web" / "static" / "v2" / "app.js").read_text(encoding="utf-8")
    assert '"quality": function (a, b) { return a.quality - b.quality' in js


# ----- «Дубли» на экране «Инвентарь» -----

def _dups(state):
    from web.main import _v2_inventory_duplicates
    return _v2_inventory_duplicates(state)


def test_v2_duplicates_worse_item_when_better_is_worn():
    state = _state_for_inventory([
        _inv_item('helmet', 'a-grade', 'stamina', 3),      # 0: хуже надетого — дубль
        _inv_item('helmet', 'a-grade', 'luck', 3),         # 1: другая характеристика — не дубль
        _inv_item('helmet', 's+grade', 'stamina', 5),      # 2: лучше надетого — не дубль
    ])
    state.equipment.head = _inv_item('helmet', 's-grade', 'stamina', 4)
    duplicates, craft = _dups(state)
    # Лучший из всех — предмет 2 в инвентаре; он и назван причиной.
    assert duplicates == {0: "в инвентаре S+ · +5 Stamina"} and craft == set()


def test_v2_duplicates_reason_names_worn_item():
    state = _state_for_inventory([_inv_item('helmet', 'a-grade', 'stamina', 3)])
    state.equipment.head = _inv_item('helmet', 's-grade', 'stamina', 4)
    assert _dups(state)[0] == {0: "надет S · +4 Stamina"}


def test_v2_duplicates_ring_needs_two_better():
    state = _state_for_inventory([_inv_item('ring', 'b-grade', 'luck', 2)])
    state.equipment.finger_01 = _inv_item('ring', 's-grade', 'luck', 4)
    assert _dups(state)[0] == {}                           # пальцев два: +2 встанет на второй
    state.inventory.append(_inv_item('ring', 'c-grade', 'luck', 1))
    assert _dups(state)[0] == {1: "надет S · +4 Luck; в инвентаре B · +2 Luck"}
    state.equipment.finger_02 = _inv_item('ring', 'a-grade', 'luck', 3)
    duplicates, _ = _dups(state)
    assert set(duplicates) == {0, 1}
    assert duplicates[0] == "надет S · +4 Luck; надет A · +3 Luck"


def test_v2_duplicates_third_ring_is_duplicate():
    state = _state_for_inventory([
        _inv_item('ring', 'c-grade', 'luck', 1),
        _inv_item('ring', 'b-grade', 'luck', 2),
        _inv_item('ring', 'a-grade', 'luck', 3),
    ])
    assert set(_dups(state)[0]) == {0}                     # два лучших остаются под два пальца


def test_v2_duplicates_craft_pair_is_not_duplicate():
    """Решение владельца: пара для крафта — не лишний предмет."""
    state = _state_for_inventory([
        _inv_item('helmet', 'c-grade', 'stamina', 1),      # 0 ┐ пара C → B
        _inv_item('helmet', 'c-grade', 'stamina', 1),      # 1 ┘
        _inv_item('helmet', 'b-grade', 'stamina', 2),      # 2: одиночный, хуже надетого — дубль
    ])
    state.equipment.head = _inv_item('helmet', 's-grade', 'stamina', 4)
    duplicates, craft = _dups(state)
    assert set(duplicates) == {2} and craft == {0, 1}


def test_v2_duplicates_craft_pair_with_worn_item():
    state = _state_for_inventory([_inv_item('helmet', 'a-grade', 'stamina', 3)])
    state.equipment.head = _inv_item('helmet', 'a-grade', 'stamina', 3)
    duplicates, craft = _dups(state)
    assert duplicates == {} and craft == {0}               # такой же надет — пара A → S


def test_v2_duplicates_s_plus_twins_are_duplicates():
    """S+ крафтить некуда — второй такой же действительно лишний."""
    state = _state_for_inventory([_inv_item('helmet', 's+grade', 'stamina', 5, quality=40.0)])
    state.equipment.head = _inv_item('helmet', 's+grade', 'stamina', 5, quality=90.0)
    duplicates, craft = _dups(state)
    assert set(duplicates) == {0} and craft == set()


def test_v2_duplicates_equal_items_keep_better_quality():
    state = _state_for_inventory([
        _inv_item('helmet', 's+grade', 'stamina', 5, quality=30.0),
        _inv_item('helmet', 's+grade', 'stamina', 5, quality=80.0),
    ])
    assert set(_dups(state)[0]) == {0}                     # остаётся более качественный


def test_v2_duplicates_broken_counts_as_zero():
    # Сломанный S не дубль из-за целого C: после ремонта он лучше.
    state = _state_for_inventory([
        _inv_item('helmet', 's-grade', 'stamina', 4, quality=0),
        _inv_item('helmet', 'c-grade', 'stamina', 1),
    ])
    assert _dups(state)[0] == {}
    # Дубль — только если не нужен и после ремонта: есть целый не хуже номинала.
    state.equipment.head = _inv_item('helmet', 's+grade', 'stamina', 5)
    duplicates, _ = _dups(state)
    assert set(duplicates) == {0, 1} and duplicates[0] == "надет S+ · +5 Stamina"
    # Сломанный надетый не делает дублем целый предмет в инвентаре.
    state = _state_for_inventory([_inv_item('helmet', 'c-grade', 'stamina', 1)])
    state.equipment.head = _inv_item('helmet', 's-grade', 'stamina', 4, quality=0)
    assert _dups(state)[0] == {}


def test_v2_duplicates_ignore_consumables_and_single_items():
    food = {'item_name': ['cheeseburger'], 'item_type': ['food'], 'grade': [],
            'characteristic': ['energy'], 'bonus': [5], 'quality': [], 'price': [10]}
    state = _state_for_inventory([food, dict(food), _inv_item('helmet', 'a-grade', 'stamina', 3)])
    assert _dups(state) == ({}, set())


def test_v2_duplicates_backpack_by_slots():
    state = _state_for_inventory([_inv_item('backpack', 'c-grade', 'backpack_capacity', 2)])
    state.equipment.back = _inv_item('backpack', 'a-grade', 'backpack_capacity', 6)
    assert _dups(state)[0] == {0: "надет A · +6 слотов"}


def test_v2_inventory_duplicates_button_and_marks():
    state = _state_for_inventory([
        _inv_item('helmet', 'a-grade', 'stamina', 3),
        _inv_item('shoes', 'c-grade', 'luck', 1),
        _inv_item('shoes', 'c-grade', 'luck', 1),
    ])
    state.equipment.head = _inv_item('helmet', 's-grade', 'stamina', 4)
    view = _inv_view(state)
    assert view["duplicates"] == 1
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_INV).text
    assert 'data-inv-dups aria-pressed="false">Дубли 1<' in body
    assert body.count('data-inv-dup>') == 1
    helmet = body.split('data-inv-idx="0"', 1)[1].split('</details>', 1)[0]
    assert 'data-inv-dup>' in helmet.split('<summary>', 1)[0]
    assert '<b>Дубль.</b> Есть не хуже: надет S · +4 Stamina.' in helmet
    shoes = body.split('data-inv-idx="2"', 1)[1].split('</details>', 1)[0]
    assert 'Пара для крафта' in shoes and 'data-inv-dup' not in shoes.split('<summary>', 1)[0]
    assert 'data-inv-none hidden' in body


def test_v2_inventory_without_duplicates_has_no_button():
    _setup_state(_state_for_inventory())
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_INV).text
    assert 'data-inv-dups' not in body and 'data-inv-dup>' not in body


def test_v2_inventory_rows_show_sell_price():
    """Цена продажи (с «Торговцем») — в верхней строке каждого предмета, при
    любой сортировке и в «Дублях»."""
    state = _state_for_inventory([
        _inv_item('helmet', 'a-grade', 'stamina', 3, price=300),
        _inv_item('shoes', 'c-grade', 'luck', 1, price=120),
    ])
    state.equipment.head = _inv_item('helmet', 's-grade', 'stamina', 4)
    state.gym.trader = 10
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_INV).text
    helmet = body.split('data-inv-idx="0"', 1)[1].split('</summary>', 1)[0]
    assert '<span class="item-price">330.00 $</span>' in helmet
    assert '<span class="grade grade-a">A</span>' in helmet
    assert body.count('class="item-price"') == 2
    css = (Path(__file__).resolve().parent.parent / "web" / "static" / "v2" / "app.css").read_text(encoding="utf-8")
    rule = css.split('.item-price {', 1)[1].split('}', 1)[0]
    assert 'display: none' not in rule


def test_v2_home_streak_hidden_until_first_day():
    """Серия 0 — блока нет; пройдено 10 000 шагов сегодня — появляется «1 дн.»."""
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.steps.daily_bonus = 0
    state.steps.today = 9999
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    assert 'Серия' not in body and 'дн.</span>' not in body
    assert '<span class="stat-cap">Деньги</span>' in body
    state.steps.today = 10000
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    assert '<span class="stat-cap">Серия</span>' in body and '<span class="stat-val">1 дн.</span>' in body


# ----- ревью 02.12.2026: «Дубли» и Банк, недостающие случаи -----

def test_v2_duplicates_craft_pair_takes_one_slot_not_two():
    """Надето кольцо A, второе такое же в инвентаре (пара для крафта) и кольцо B.
    После крафта пары останется ОДНО кольцо S — B нужен на второй палец."""
    state = _state_for_inventory([
        _inv_item('ring', 'a-grade', 'stamina', 3),        # 0: пара с надетым
        _inv_item('ring', 'b-grade', 'stamina', 2),        # 1: НЕ дубль
    ])
    state.equipment.finger_01 = _inv_item('ring', 'a-grade', 'stamina', 3)
    duplicates, craft = _dups(state)
    assert duplicates == {} and craft == {0}
    # Третье кольцо хуже обоих — уже лишнее: пара (один слот) + B (второй).
    state.inventory.append(_inv_item('ring', 'c-grade', 'stamina', 1))
    duplicates, _ = _dups(state)
    assert duplicates == {2: "надет A · +3 Stamina; в инвентаре B · +2 Stamina"}


def test_v2_duplicates_three_identical_take_two_slots():
    """Три одинаковых: пара даст один предмет, третий остаётся — два слота."""
    state = _state_for_inventory([
        _inv_item('ring', 'a-grade', 'stamina', 3),
        _inv_item('ring', 'a-grade', 'stamina', 3),
        _inv_item('ring', 'a-grade', 'stamina', 3),
        _inv_item('ring', 'c-grade', 'stamina', 1),
    ])
    duplicates, craft = _dups(state)
    assert craft == {0, 1, 2} and set(duplicates) == {3}


def test_v2_duplicates_single_slot_pair_still_makes_worse_item_duplicate():
    state = _state_for_inventory([
        _inv_item('helmet', 'a-grade', 'stamina', 3),
        _inv_item('helmet', 'a-grade', 'stamina', 3),
        _inv_item('helmet', 'c-grade', 'stamina', 1),
    ])
    duplicates, craft = _dups(state)
    assert craft == {0, 1} and set(duplicates) == {2}


def test_v2_duplicates_worn_wins_tie_even_with_lower_quality():
    # Закрепляет текущее правило; известный недостаток — TASKS 6.38 («надетый
    # выигрывает ничью при любом качестве»). При смене правила тест менять.
    state = _state_for_inventory([_inv_item('helmet', 's+grade', 'stamina', 5, quality=90.0)])
    state.equipment.head = _inv_item('helmet', 's+grade', 'stamina', 5, quality=40.0)
    assert set(_dups(state)[0]) == {0}


def test_v2_duplicates_equal_items_keep_earlier_one():
    state = _state_for_inventory([
        _inv_item('helmet', 's+grade', 'stamina', 5, quality=70.0),
        _inv_item('helmet', 's+grade', 'stamina', 5, quality=70.0),
    ])
    assert set(_dups(state)[0]) == {1}


def test_v2_inventory_broken_duplicate_mentions_repair():
    state = _state_for_inventory([_inv_item('helmet', 's-grade', 'stamina', 4, quality=0)])
    state.equipment.head = _inv_item('helmet', 's+grade', 'stamina', 5)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_INV).text
    assert 'Он не понадобится и после ремонта.' in body


def test_v2_inventory_quality_two_decimals_rounding():
    state = _state_for_inventory([_inv_item(quality=61.037)])
    assert _inv_view(state)["rows"][0]["quality"] == "61.04"


def test_v2_bank_sub_cent_remainder_can_be_taken():
    state = _state_for_bank(money=0.004)
    op = _bank_ops(_bank_view(state)["deposit"])["in"]
    assert op["usable"] and op["max"] == 0 and op["all_action"] == "/web/bank/deposit_all"
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_BANK).text
    assert 'Внести всё · 0.004 $' in body and 'data-bank-pane="in" hidden>' in body
    # «Пыль» от дробной арифметики операцией не считается.
    dust = _bank_ops(_bank_view(_state_for_bank(money=5e-17))["deposit"])["in"]
    assert not dust["usable"] and not dust["all_action"]


def test_v2_bank_no_empty_sub_line_for_tiny_deposit():
    state = _state_for_bank(money=0.0, banking=1)
    state.bank.deposit_amount = 10.0                    # 1% годовых → 0.0003 $ в день
    state.bank.deposit_last_interest_ts = time.time()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_BANK).text
    deposit = body.split('id="bank-deposit"', 1)[1].split('id="bank-loan"', 1)[0]
    assert 'class="bank-sub"' not in deposit and '<div class="bank-sum">10.00 $</div>' in deposit


@pytest.mark.parametrize("amount, text", [
    (9999.994, '9 999.99 $'), (10000.0, '10 000 $'), (999999.4, '999 999 $'), (1000000.0, '1.00M $'),
])
def test_v2_tile_money_boundaries(amount, text):
    from web.main import _v2_tile_money
    assert _v2_tile_money(amount) == text


def test_v2_duplicates_two_broken_items_ranked_by_nominal():
    """Два сломанных разного грейда: дублем не становится ни один (целой замены нет)."""
    state = _state_for_inventory([
        _inv_item('helmet', 's-grade', 'stamina', 4, quality=0),
        _inv_item('helmet', 'c-grade', 'stamina', 1, quality=0),
    ])
    assert _dups(state)[0] == {}


def test_v2_inventory_filter_is_not_persisted_in_js():
    js = (Path(__file__).resolve().parent.parent / "web" / "static" / "v2" / "app.js").read_text(encoding="utf-8")
    assert 'remember("inv-filter"' not in js and 'remembered("inv-filter"' not in js
    assert 'remember("inv-sort"' in js


def test_v2_duplicates_two_identical_worn_rings_are_not_a_craft_pair():
    """Оба одинаковых кольца надеты — это экипировка, а не заготовка: оба пальца
    заняты, кольцо хуже в инвентаре — дубль."""
    state = _state_for_inventory([_inv_item('ring', 'c-grade', 'luck', 1)])
    state.equipment.finger_01 = _inv_item('ring', 'a-grade', 'luck', 3)
    state.equipment.finger_02 = _inv_item('ring', 'a-grade', 'luck', 3)
    duplicates, craft = _dups(state)
    assert duplicates == {0: "надет A · +3 Luck; надет A · +3 Luck"} and craft == set()


def test_v2_duplicates_craft_pair_with_broken_member():
    """Пара из целого и сломанного: слот закрывает целый, со своим бонусом."""
    state = _state_for_inventory([
        _inv_item('helmet', 'a-grade', 'stamina', 3, quality=0),   # 0: сломан, пара с 1
        _inv_item('helmet', 'a-grade', 'stamina', 3),              # 1
        _inv_item('helmet', 'b-grade', 'stamina', 2),              # 2: хуже целого A — дубль
    ])
    duplicates, craft = _dups(state)
    assert craft == {0, 1} and duplicates == {2: "в инвентаре A · +3 Stamina"}


def test_v2_duplicates_backpack_broken_judged_by_grade_slots():
    # Сломанный надетый A (как замена = 0) не делает дублем целый C.
    state = _state_for_inventory([_inv_item('backpack', 'c-grade', 'backpack_capacity', 2)])
    state.equipment.back = _inv_item('backpack', 'a-grade', 'backpack_capacity', 6, quality=0)
    assert _dups(state)[0] == {}
    # Сломанный A в инвентаре не дубль из-за целого C (номинал 6 > 2), но дубль при целом S.
    state = _state_for_inventory([_inv_item('backpack', 'a-grade', 'backpack_capacity', 6, quality=0)])
    state.equipment.back = _inv_item('backpack', 'c-grade', 'backpack_capacity', 2)
    assert _dups(state)[0] == {}
    state.equipment.back = _inv_item('backpack', 's-grade', 'backpack_capacity', 8)
    assert _dups(state)[0] == {0: "надет S · +8 слотов"}


def test_v2_duplicates_broken_worn_ring_does_not_fill_a_finger():
    state = _state_for_inventory([_inv_item('ring', 'c-grade', 'luck', 1)])
    state.equipment.finger_01 = _inv_item('ring', 's-grade', 'luck', 4)
    state.equipment.finger_02 = _inv_item('ring', 'a-grade', 'luck', 3, quality=0)
    assert _dups(state)[0] == {}          # целых не хуже — одно, пальцев два


def test_v2_home_streak_shown_for_stored_streak_before_todays_steps():
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.steps.daily_bonus = 3
    state.steps.today = 100
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    assert '<span class="stat-cap">Серия</span>' in body and '<span class="stat-val">3 дн.</span>' in body


# ----- 4.69.2.6: экран «Экипировка» нового интерфейса -----

_V2_EQ = {"X-2Walks-UI": "v2:equipment"}


def _state_for_equipment():
    state = _state_for_inventory([
        _inv_item('helmet', 'a-grade', 'stamina', 3, quality=61.0),      # 0: хуже надетого
        _inv_item('helmet', 's+grade', 'stamina', 5, quality=90.0),      # 1: лучше надетого
        _inv_item('helmet', 's-grade', 'luck', 4, quality=77.0),         # 2: другая характеристика
        _inv_item('ring', 'b-grade', 'luck', 2),                         # 3
    ])
    state.equipment.head = _inv_item('helmet', 's-grade', 'stamina', 4, quality=83.8)
    state.equipment.foots = _inv_item('shoes', 'c-grade', 'energy_max', 1, quality=0)
    return state


def _eq_view(state, preview=None):
    from web.main import (_build_equipment_view, _build_loadout_view,
                          _build_v2_equipment_view)
    from equipment_bonus import (equipment_energy_max_bonus, equipment_luck_bonus,
                                 equipment_speed_skill_bonus, equipment_stamina_bonus)
    return _build_v2_equipment_view(state, {
        "equipment_view": _build_equipment_view(state),
        "loadout_view": _build_loadout_view(state),
        "loadout_preview": preview,
        "equipment_worn": 2, "equipment_total_slots": 8,
        "equipment_stamina_bonus": equipment_stamina_bonus(state),
        "equipment_energy_max_bonus": equipment_energy_max_bonus(state),
        "equipment_speed_skill_bonus": equipment_speed_skill_bonus(state),
        "equipment_luck_bonus": equipment_luck_bonus(state),
    })


def _eq_slot(view, key):
    return next(sl for sl in view["slots"] if sl["key"] == key)


def test_v2_equipment_screen_renders_slots_and_tabs():
    _setup_state(_state_for_equipment())
    with TestClient(app) as client:
        response = client.get("/equipment")
    assert response.status_code == 200
    body = response.text
    assert '<h1 class="screen-title">Экипировка</h1>' in body
    assert '"X-2Walks-UI": "v2:equipment"' in body.split("<body", 1)[1].split(">", 1)[0]
    assert 'Надето <b>2</b> из <b>8</b>' in body
    for label in ("Голова", "Шея", "Торс", "Палец 1", "Палец 2", "Ноги", "Ступни", "Спина"):
        assert f'<span class="eq-slot-label">{label}</span>' in body
    assert re.findall(r'data-eq-tab="(\w+)"', body) == ['slots', 'optimize', 'presets']
    assert re.findall(r'data-eq-pane="(\w+)"', body) == ['slots', 'optimize', 'presets']
    assert 'data-eq-force' not in body
    assert 'class="tab is-active" href="/" aria-current="page"' in body
    assert 'class="tiles"' not in body and 'id="stats"' not in body


def test_v2_home_tile_leads_to_equipment_screen():
    _setup_state(_state_for_equipment())
    with TestClient(app) as client:
        body = client.get("/").text
    assert 'class="tile tile-equipment" href="/equipment"' in body


def test_v2_equipment_legs_slot_is_planned_and_grey():
    """Слот «Ноги» заложен на будущее (решение владельца): серый, не раскрывается."""
    state = _state_for_equipment()
    view = _eq_view(state)
    assert [sl["key"] for sl in view["slots"] if sl["planned"]] == ["legs"]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_EQ).text
    legs = body.split('<span class="eq-slot-label">Ноги</span>', 1)
    assert 'eq-planned' in legs[0].rsplit('<div class="card item', 1)[1]
    assert 'пока не добавлено' in legs[1][:200]
    assert body.count('<details class="card item eq-slot') == 7


def test_v2_equipment_worn_item_row_and_broken_mark():
    state = _state_for_equipment()
    view = _eq_view(state)
    head = _eq_slot(view, "head")["item"]
    assert head["name"] == "Шлем" and head["bonus_label"] == "+4 Stamina" and head["quality"] == "83.80"
    assert head["grade"] == "S" and head["grade_class"] == "grade-s" and not head["broken"]
    assert _eq_slot(view, "foots")["item"]["broken"]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_EQ).text
    assert '<span class="item-bonus">+4 Stamina</span>' in body
    assert 'качество <b class="q q-high">83.80</b>' in body
    assert '<span aria-hidden="true">🛠</span> сломан' in body and '<a href="/forge">Починить в Кузнице</a>' in body


def test_v2_equipment_candidates_sorted_with_verdicts():
    view = _eq_view(_state_for_equipment())
    head = _eq_slot(view, "head")
    # Сначала та же характеристика (лучший сверху), потом остальные.
    assert [(c["index"], c["verdict"]) for c in head["candidates"]] == [(1, "up"), (0, "down"), (2, "")]
    assert head["better"]
    finger = _eq_slot(view, "finger_01")
    assert [c["index"] for c in finger["candidates"]] == [3] and finger["better"]     # пусто, но есть что надеть
    assert not _eq_slot(view, "foots")["better"] and _eq_slot(view, "foots")["candidates"] == []


def test_v2_equipment_candidate_forms_and_no_confirm():
    _setup_state(_state_for_equipment())
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_EQ).text
    head = body.split('<span class="eq-slot-label">Голова</span>', 1)[1].split('</details>', 1)[0]
    assert head.count('hx-post="/web/equipment/wear"') == 3
    assert head.count('name="slot_attr" value="head"') == 4          # три замены + «Снять»
    for index in (0, 1, 2):
        assert f'name="inventory_index" value="{index}"' in head
    assert '▲ лучше' in head and '▼ хуже' in head and '>Заменить<' in head
    assert 'hx-post="/web/equipment/unwear"' in head and '>Снять<' in head
    finger = body.split('<span class="eq-slot-label">Палец 1</span>', 1)[1].split('</details>', 1)[0]
    assert '>Надеть<' in finger and 'unwear' not in finger
    assert 'class="gym-ready eq-better"' in body
    # Подтверждений на «Снять» / «Заменить» нет (всё обратимо); на вкладке слотов — ни одного.
    assert 'hx-confirm' not in body.split('data-eq-pane="optimize"', 1)[0]


def test_v2_equipment_unwear_blocked_when_inventory_full():
    state = _state_for_equipment()
    state.inventory += [_inv_item() for _ in range(6)]               # 10 из 10
    view = _eq_view(state)
    head = _eq_slot(view, "head")
    assert view["inventory_full"] and not head["can_unequip"] and 'полон' in head["block_reason"]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_EQ).text
    assert 'hx-post="/web/equipment/unwear"' not in body
    assert '<button type="button" class="btn btn-ghost btn-wide" disabled>Снять</button>' in body
    assert '<a href="/inventory">Освободить место</a>' in body
    assert 'hx-post="/web/equipment/wear"' in body                   # замена работает и при полном


def test_v2_equipment_backpack_downgrade_asks_confirmation():
    """Рюкзак похуже: предметов станет больше вместимости — только предупреждаем
    (решение владельца), сама механика не меняется."""
    state = _state_for_inventory([_inv_item('backpack', 'c-grade', 'backpack_capacity', 2)]
                                 + [_inv_item() for _ in range(14)])  # 15 предметов
    state.equipment.back = _inv_item('backpack', 's+grade', 'backpack_capacity', 10)   # вместимость 20
    back = _eq_slot(_eq_view(state), "back")
    warn = back["candidates"][0]["warn"]
    assert warn.startswith("Инвентарь вместит 12, а предметов будет 15.")
    assert back["unwear_warn"].startswith("Инвентарь вместит 10, а предметов будет 16.")
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_EQ).text
    spine = body.split('<span class="eq-slot-label">Спина</span>', 1)[1].split('</details>', 1)[0]
    assert spine.count('hx-confirm="Инвентарь вместит') == 2
    # Рюкзак получше или тот же запас — без вопроса.
    state.inventory = [_inv_item('backpack', 'a-grade', 'backpack_capacity', 6)] + [_inv_item() for _ in range(5)]
    back = _eq_slot(_eq_view(state), "back")
    assert back["candidates"][0]["warn"] == "" and back["unwear_warn"] == ""


def test_v2_equipment_bonus_summary():
    state = _state_for_equipment()
    state.equipment.back = _inv_item('backpack', 'a-grade', 'backpack_capacity', 6)
    bonuses = {b["label"]: b["value"] for b in _eq_view(state)["bonuses"]}
    # Сломанная обувь (+1 Energy Max) в сумму не входит.
    assert bonuses == {"Stamina": 4, "Energy Max": 0, "Speed": 0, "Luck": 0, "Инвентарь": 6}
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_EQ).text
    assert 'Stamina <b>+4</b>' in body and 'Инвентарь <b>+6 сл.</b>' in body
    assert 'class="eq-bonus eq-bonus-zero"' in body


def test_v2_equipment_wear_and_unwear_stay_on_screen():
    state = _state_for_equipment()
    better = state.inventory[1]
    old = state.equipment.head
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/equipment/wear", data={"inventory_index": 1, "slot_attr": "head"},
                           headers=_V2_EQ).text
        assert state.equipment.head is better and any(it is old for it in state.inventory)
        assert 'data-eq-tabs' in body and 'class="tiles"' not in body and 'id="equipment"' not in body
        assert '<span class="item-bonus">+5 Stamina</span>' in body
        body = client.post("/web/equipment/unwear", data={"slot_attr": "head"}, headers=_V2_EQ).text
    assert state.equipment.head is None and 'data-eq-tabs' in body and 'note-error' not in body


def test_v2_equipment_optimize_preview_and_apply():
    state = _state_for_equipment()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/loadout/preview", data={"characteristic": "stamina"}, headers=_V2_EQ).text
        assert 'data-eq-force="optimize"' in body and 'id="eq-preview"' in body
        preview = body.split('id="eq-preview"', 1)[1].split('</section>', 1)[0]
        assert 'Подбор под' in preview and '<span class="eq-change-slot">Голова<' in preview
        assert '+4 Stamina' in preview and '+5 Stamina' in preview
        # Шагов сегодня ещё нет – в шагах разницы не видно, итог показывает сам
        # бонус предметов (а не «0 → 0 (0)»); прибавка слота – в процентах.
        assert state.steps.today == 0
        assert 'eq-total eq-total-main' in preview and 'Stamina</span>' in preview
        assert '<b>+4</b> → <b>+5</b>' in preview and '<span class="cmp-up">(+1)</span>' in preview
        assert 'Шаги на сегодня' not in preview and '+1%</b>' in preview
        # 0.3.0j: в строке «было → стало» качества нет ни у старого, ни у нового предмета.
        assert 'class="q ' not in preview.split('class="eq-changes"', 1)[1].split('</ul>', 1)[0]
        assert 'hx-post="/web/loadout/optimize"' in preview and 'name="characteristic" value="stamina"' in preview
        assert 'hx-get="/status"' in preview and '>Отмена<' in preview
        assert state.equipment.head['bonus'] == [4]                 # предпросмотр ничего не меняет
        body = client.post("/web/loadout/optimize", data={"characteristic": "stamina"}, headers=_V2_EQ).text
    assert state.equipment.head['bonus'] == [5]
    assert 'id="eq-preview"' not in body and 'data-eq-force' not in body


def test_v2_equipment_optimize_preview_when_nothing_to_change():
    state = _state_for_equipment()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/loadout/preview", data={"characteristic": "speed_skill"}, headers=_V2_EQ).text
    preview = body.split('id="eq-preview"', 1)[1].split('</section>', 1)[0]
    assert 'менять нечего' in preview and 'hx-post="/web/loadout/optimize"' not in preview and '>Закрыть<' in preview


def test_v2_equipment_optimize_buttons_show_current_bonus():
    _setup_state(_state_for_equipment())
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_EQ).text
    pane = body.split('data-eq-pane="optimize"', 1)[1].split('data-eq-pane="presets"', 1)[0]
    assert pane.count('hx-post="/web/loadout/preview"') == 4
    for key in ("stamina", "energy_max", "speed_skill", "luck"):
        assert f'name="characteristic" value="{key}"' in pane
    # Stamina: надето +4, в инвентаре есть +5 — можно улучшить; Luck: +0 → +6
    # (шлем +4 и кольцо +2); Energy Max и Speed: предметов нет.
    assert re.search(r'\+4 <span aria-hidden="true">→</span>.*?<b>\+5</b>', pane, re.S)
    assert re.search(r'\+0 <span aria-hidden="true">→</span>.*?<b>\+6</b>', pane, re.S)
    assert pane.count('нет предметов') == 2 and pane.count('eq-opt-idle') == 2
    assert 'подбор надевает лучший рюкзак' in pane


def test_v2_equipment_presets_save_preview_load_delete():
    state = _state_for_equipment()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_EQ).text
        assert 'Наборов пока нет' in body and '>Наборы<' in body
        body = client.post("/web/preset/save", data={"name": "Ходьба"}, headers=_V2_EQ).text
        assert 'Ходьба' in state.equipment_presets
        assert '<b class="eq-preset-name">Ходьба</b>' in body and '>Наборы 1<' in body
        assert 'предметов: 2' in body and '🏃</span> +4' in body
        assert 'hx-confirm="Удалить набор «Ходьба»? Предметы останутся."' in body
        assert body.count('hx-confirm=') == 1                       # подтверждение — только у удаления
        # Меняем экипировку и смотрим, что набор вернёт.
        client.post("/web/equipment/wear", data={"inventory_index": 1, "slot_attr": "head"}, headers=_V2_EQ)
        body = client.post("/web/preset/preview_load", data={"name": "Ходьба"}, headers=_V2_EQ).text
        assert 'data-eq-force="presets"' in body
        preview = body.split('id="eq-preview"', 1)[1].split('</section>', 1)[0]
        assert 'Набор' in preview and 'Голова' in preview and 'hx-post="/web/preset/load"' in preview
        assert 'name="name" value="Ходьба"' in preview
        # Итог по характеристике, которая меняется (шлем +5 → +4 Stamina).
        assert '<b>+5</b> → <b>+4</b>' in preview and '<span class="cmp-down">(−1)</span>' in preview
        assert 'eq-total-main' not in preview and 'eq-gain' not in preview
        body = client.post("/web/preset/load", data={"name": "Ходьба"}, headers=_V2_EQ).text
        assert state.equipment.head['bonus'] == [4] and 'id="eq-preview"' not in body
        body = client.post("/web/preset/delete", data={"name": "Ходьба"}, headers=_V2_EQ).text
    assert state.equipment_presets == {} and 'Наборов пока нет' in body


def test_v2_equipment_error_is_visible_on_screen():
    _setup_state(_state_for_equipment())
    with TestClient(app) as client:
        body = client.post("/web/equipment/wear", data={"inventory_index": 99, "slot_attr": "head"},
                           headers=_V2_EQ).text
    assert 'class="note note-error"' in body and 'data-eq-tabs' in body


def test_v2_equipment_preset_preview_warns_about_lost_item():
    state = _state_for_equipment()
    _setup_state(state)
    with TestClient(app) as client:
        client.post("/web/preset/save", data={"name": "Старый"}, headers=_V2_EQ)
        # Шлем из набора «уходит»: надеваем другой, а прежний убираем из инвентаря.
        client.post("/web/equipment/wear", data={"inventory_index": 1, "slot_attr": "head"}, headers=_V2_EQ)
        state.inventory = [it for it in state.inventory
                           if not (it['item_type'] == ['helmet'] and it['bonus'] == [4] and it['characteristic'] == ['stamina'])]
        body = client.post("/web/preset/preview_load", data={"name": "Старый"}, headers=_V2_EQ).text
    preview = body.split('id="eq-preview"', 1)[1].split('</section>', 1)[0]
    assert 'Голова: предмета из набора больше нет – слот останется как есть.' in preview
    assert 'preset' not in preview and 'eq-changes' not in preview
    assert 'Менять нечего.' in preview and 'уже надет' not in preview
    assert 'hx-post="/web/preset/load"' not in preview and '>Закрыть<' in preview


def test_v2_equipment_optimize_swap_works_at_full_inventory():
    """Подбор при полном инвентаре: обмен «снял — надел» число предметов не
    меняет — предпросмотр не блокируется и «Применить» проходит."""
    state = _state_for_equipment()
    state.inventory += [_inv_item() for _ in range(6)]               # 10 из 10
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/loadout/preview", data={"characteristic": "stamina"}, headers=_V2_EQ).text
        preview = body.split('id="eq-preview"', 1)[1].split('</section>', 1)[0]
        assert 'Не хватит места' not in preview and 'hx-post="/web/loadout/optimize"' in preview
        body = client.post("/web/loadout/optimize", data={"characteristic": "stamina"}, headers=_V2_EQ).text
    assert 'note-error' not in body and state.equipment.head['bonus'] == [5]
    assert len(state.inventory) == 10


def test_v2_equipment_preview_blocked_when_result_does_not_fit():
    """Набор с пустым слотом снимает предмет и ничего не надевает взамен — при
    полном инвентаре итог не помещается: вместо «Применить» — объяснение."""
    state = _state_for_equipment()
    state.equipment.foots = None
    _setup_state(state)
    with TestClient(app) as client:
        client.post("/web/preset/save", data={"name": "Без обуви"}, headers=_V2_EQ)
        state.equipment.foots = _inv_item('shoes', 'c-grade', 'energy_max', 1)
        state.inventory += [_inv_item() for _ in range(6)]           # 10 из 10
        body = client.post("/web/preset/preview_load", data={"name": "Без обуви"}, headers=_V2_EQ).text
        preview = body.split('id="eq-preview"', 1)[1].split('</section>', 1)[0]
        assert 'Не хватит места: после переодевания в инвентаре окажется 11 предметов, а помещается 10.' in preview
        assert '<a href="/inventory">Освободить место</a>' in preview
        assert 'hx-post="/web/preset/load"' not in preview and '>Закрыть<' in preview
        assert 'eq-changes' in preview                                # что поменялось бы — видно
        # 0.3.0j: в строке «было → стало» числа качества нет (в слотах оно остаётся).
        changes = preview.split('class="eq-changes"', 1)[1].split('</ul>', 1)[0]
        assert 'class="q ' not in changes and 'class="grade grade-mini' in changes
        assert 'class="q ' in body.split('id="eq-preview"', 1)[0] + body.split('</section>', 1)[1]
        # Сервер и правда отказал бы — и отказ виден на этом экране.
        body = client.post("/web/preset/load", data={"name": "Без обуви"}, headers=_V2_EQ).text
    assert 'class="note note-error"' in body and 'data-eq-tabs' in body
    assert state.equipment.foots is not None


def test_v2_equipment_preset_save_error_is_visible():
    _setup_state(_state_for_equipment())
    with TestClient(app) as client:
        body = client.post("/web/preset/save", data={"name": "   "}, headers=_V2_EQ).text
    assert 'class="note note-error"' in body and 'data-eq-tabs' in body


def test_v2_equipment_backpack_into_empty_slot_never_warns():
    """Надеть рюкзак в пустой слот: предметов на один меньше, вместимость больше."""
    state = _state_for_inventory([_inv_item('backpack', 'c-grade', 'backpack_capacity', 2)]
                                 + [_inv_item() for _ in range(9)])   # 10 из 10
    back = _eq_slot(_eq_view(state), "back")
    assert back["item"] is None and back["candidates"][0]["warn"] == "" and back["unwear_warn"] == ""
    # Сломанный рюкзак слотов не даёт, но и хуже не делает: 9 предметов при вместимости 10.
    state.inventory[0] = _inv_item('backpack', 's-grade', 'backpack_capacity', 8, quality=0)
    assert _eq_slot(_eq_view(state), "back")["candidates"][0]["warn"] == ""


def test_v2_equipment_verdict_same_and_broken_worn():
    state = _state_for_inventory([_inv_item('helmet', 's-grade', 'stamina', 4),
                                  _inv_item('helmet', 'c-grade', 'stamina', 1)])
    state.equipment.head = _inv_item('helmet', 's-grade', 'stamina', 4)
    head = _eq_slot(_eq_view(state), "head")
    assert [(c["index"], c["verdict"]) for c in head["candidates"]] == [(0, "same"), (1, "down")]
    assert not head["better"]
    state.equipment.head = _inv_item('helmet', 's-grade', 'stamina', 4, quality=0)   # сломан → 0
    head = _eq_slot(_eq_view(state), "head")
    assert [c["verdict"] for c in head["candidates"]] == ["up", "up"] and head["better"]


def test_v2_equipment_numbers_use_effective_bonus_everywhere():
    """Сломанный предмет = 0 и в сводке, и на кнопках подбора, и в предпросмотре."""
    state = _state_for_inventory([_inv_item('helmet', 's+grade', 'stamina', 5, quality=0)])   # сломан
    state.equipment.head = _inv_item('helmet', 'a-grade', 'stamina', 3)
    state.equipment.foots = _inv_item('shoes', 'c-grade', 'stamina', 1, quality=0)             # сломан
    view = _eq_view(state)
    assert {b["label"]: b["value"] for b in view["bonuses"]}["Stamina"] == 3
    assert next(c for c in view["characteristics"] if c["key"] == "stamina")["current_bonus"] == 3
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/loadout/preview", data={"characteristic": "stamina"}, headers=_V2_EQ).text
    preview = body.split('id="eq-preview"', 1)[1].split('</section>', 1)[0]
    # С 0.2.7u подбор считает сломанный предмет за ноль и не выбирает его:
    # надетый целый A остаётся, менять нечего.
    assert 'Сейчас уже надето лучшее' in preview and 'hx-post="/web/loadout/optimize"' not in preview
    stamina = next(c for c in _eq_view(state)["characteristics"] if c["key"] == "stamina")
    assert stamina["max_bonus"] == 3 and stamina["status"] == "max"
    assert '✓ максимум' in body


def test_v2_equipment_backpack_upgrade_never_warns_even_when_overfull():
    state = _state_for_inventory([_inv_item('backpack', 'a-grade', 'backpack_capacity', 6)]
                                 + [_inv_item() for _ in range(19)])  # 20 предметов при вместимости 12
    state.equipment.back = _inv_item('backpack', 'c-grade', 'backpack_capacity', 2)
    assert _eq_slot(_eq_view(state), "back")["candidates"][0]["warn"] == ""


def test_v2_equipment_dot_ignores_broken_candidate_for_empty_slot():
    state = _state_for_inventory([_inv_item('necklace', 's-grade', 'luck', 4, quality=0)])
    neck = _eq_slot(_eq_view(state), "neck")
    assert neck["candidates"] and not neck["better"]


def test_v2_equipment_item_in_planned_slot_is_shown_and_removable():
    state = _state_for_inventory([])
    state.equipment.legs = _inv_item('pants', 'c-grade', 'stamina', 1)
    legs = _eq_slot(_eq_view(state), "legs")
    assert not legs["planned"] and legs["item"]["bonus_label"] == "+1 Stamina" and legs["can_unequip"]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_EQ).text
    assert 'eq-planned' not in body and 'name="slot_attr" value="legs"' in body


def test_v2_equipment_candidate_without_quality_sorts_last():
    legacy = _inv_item('helmet', 's-grade', 'stamina', 4)
    del legacy['quality']
    state = _state_for_inventory([legacy, _inv_item('helmet', 's-grade', 'stamina', 4, quality=95.0)])
    assert [c["index"] for c in _eq_slot(_eq_view(state), "head")["candidates"]] == [1, 0]


def test_v2_grade_badges_all_have_shadow():
    """Тень («подставка») — у плашки любого грейда, не только S+: задаёт базовый
    .grade, цвет — переменная у каждого грейда."""
    css = (Path(__file__).resolve().parent.parent / "web" / "static" / "v2" / "app.css").read_text(encoding="utf-8")
    base = css.split('.grade {', 1)[1].split('}', 1)[0]
    assert 'box-shadow: 0 2px 0 var(--grade-edge)' in base and '--grade-edge:' in base
    for name in ('grade-b', 'grade-a', 'grade-s', 'grade-sp'):
        rule = css.split(f'.{name} {{', 1)[1].split('}', 1)[0]
        assert '--grade-edge:' in rule and 'box-shadow' not in rule


def test_v2_equipment_optimize_button_states():
    """«+0 → +21» / «✓ максимум» / «нет предметов» — по тому, что можно собрать."""
    state = _state_for_inventory([_inv_item('helmet', 'a-grade', 'energy_max', 3),
                                  _inv_item('ring', 's-grade', 'energy_max', 4),
                                  _inv_item('ring', 'b-grade', 'energy_max', 2)])
    state.equipment.head = _inv_item('helmet', 's+grade', 'stamina', 5)
    by_key = {c["key"]: c for c in _eq_view(state)["characteristics"]}
    assert (by_key["energy_max"]["current_bonus"], by_key["energy_max"]["max_bonus"],
            by_key["energy_max"]["status"]) == (0, 9, "gain")           # 3 + 4 + 2
    assert (by_key["stamina"]["current_bonus"], by_key["stamina"]["max_bonus"],
            by_key["stamina"]["status"]) == (5, 5, "max")
    assert by_key["luck"]["status"] == "none" and by_key["speed_skill"]["status"] == "none"
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_EQ).text
    pane = body.split('data-eq-pane="optimize"', 1)[1].split('data-eq-pane="presets"', 1)[0]
    assert '✓ максимум' in pane and pane.count('нет предметов') == 2
    assert pane.count(' disabled>') == 3                                 # всё, кроме Energy Max
    energy = pane.split('value="energy_max"', 1)[1].split('</form>', 1)[0]
    assert 'disabled' not in energy and '<b>+9</b>' in energy


def test_v2_equipment_preview_shows_gains_and_losses():
    """Подбор под одну характеристику снимает предметы на другую — в итоге видно
    и прирост, и потери; выбранная характеристика первой. С 0.3.0j строки
    показывают то, что получится в игре: запас энергии, шаги на сегодня, удачу."""
    from bonus import compute_energy_max
    from drop import current_luck
    state = _state_for_inventory([_inv_item('helmet', 'a-grade', 'energy_max', 3),
                                  _inv_item('ring', 's-grade', 'energy_max', 4)])
    state.equipment.head = _inv_item('helmet', 's+grade', 'stamina', 5)
    state.equipment.finger_01 = _inv_item('ring', 's-grade', 'luck', 4)
    state.steps.today, state.steps.used = 1000, 1010
    _setup_state(state)
    with TestClient(app) as client:
        home = client.get("/status", headers=_V2_EQ).text          # состояние после финализаторов
        emax, luck, free = compute_energy_max(state), current_luck(state), state.steps.can_use
        steps_max = int(re.search(r'class="res">.*?/ ([\d ]+)</span>', home, re.S).group(1).replace(' ', ''))
        body = client.post("/web/loadout/preview", data={"characteristic": "energy_max"}, headers=_V2_EQ).text
    preview = body.split('id="eq-preview"', 1)[1].split('</section>', 1)[0]
    rows = re.findall(r'<li class="eq-total([^"]*)">.*?</span> (\w[\w ]*)</span>.*?<b>([\d ]+)</b> → <b>([\d ]+)</b>\s*'
                      r'<span class="(cmp-\w+)">\(([-+−][\d ]+)\)', preview, re.S)
    fmt = lambda n: f"{n:,}".replace(",", " ")
    assert rows == [(' eq-total-main', 'Запас энергии', fmt(emax), fmt(emax + 7), 'cmp-up', '+7'),
                    ('', 'Шаги на сегодня', fmt(steps_max), fmt(steps_max - 50), 'cmp-down', '−50'),
                    ('', 'Luck', fmt(luck), fmt(luck - 4), 'cmp-down', '−4')]
    # Потеря шагов (50) больше свободного остатка – предупреждение до «Применить».
    assert 0 < free <= 50
    assert f'После переодевания свободных шагов не останется (сейчас {free}).' in preview
    # После «Применить» игра показывает ровно то, что обещал предпросмотр.
    with TestClient(app) as client:
        after = client.post("/web/loadout/optimize", data={"characteristic": "energy_max"}, headers=_V2_EQ).text
    assert compute_energy_max(state) == emax + 7 and current_luck(state) == luck - 4
    assert int(re.search(r'class="res">.*?/ ([\d ]+)</span>', after, re.S).group(1).replace(' ', '')) == steps_max - 50
    # Граница плашки: потеря ровно равна остатку – плашка есть; остаток на шаг больше – нет.
    for used, shown in ((1000, True), (999, False)):
        state = _state_for_inventory([_inv_item('helmet', 'a-grade', 'energy_max', 3)])
        state.equipment.head = _inv_item('helmet', 's+grade', 'stamina', 5)
        state.steps.today, state.steps.used = 1000, used
        _setup_state(state)
        with TestClient(app) as client:
            client.get("/status", headers=_V2_EQ)
            assert state.steps.can_use == (50 if shown else 51)
            body = client.post("/web/loadout/preview", data={"characteristic": "energy_max"}, headers=_V2_EQ).text
        assert ('свободных шагов не останется (сейчас 50).' in body) is shown
    # Хватает свободных шагов – плашки нет.
    state.steps.used = 0
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/loadout/preview", data={"characteristic": "energy_max"}, headers=_V2_EQ).text
    assert 'свободных шагов не останется' not in body


def test_v2_equipment_optimize_preview_shows_gain_per_slot():
    """0.3.0j: справа от названия слота – прибавка этой замены к характеристике
    подбора: новая характеристика – весь бонус, та же – разница, сломанный
    надетый считается за ноль, свободный палец – весь бонус нового кольца. Сумма по строкам = итог. У набора прибавки нет."""
    broken = _inv_item('t-shirt', 's-grade', 'energy_max', 4)
    broken['quality'] = [0]
    state = _state_for_inventory([_inv_item('helmet', 'a-grade', 'energy_max', 3),
                                  _inv_item('ring', 's+grade', 'energy_max', 5),
                                  _inv_item('t-shirt', 'b-grade', 'energy_max', 2)])
    state.equipment.head = _inv_item('helmet', 's+grade', 'stamina', 5)
    state.equipment.finger_01 = _inv_item('ring', 'a-grade', 'energy_max', 3)
    state.equipment.torso = broken
    state.equipment.neck = _inv_item('necklace', 'a-grade', 'energy_max', 3)
    state.inventory.append(_inv_item('necklace', 's+grade', 'energy_max', 5))   # +3 → +5 той же характеристики
    state.equipment.back = _inv_item('backpack', 'c-grade', 'backpack_capacity', 2)
    state.inventory.append(_inv_item('backpack', 'a-grade', 'backpack_capacity', 6))
    _setup_state(state)
    with TestClient(app) as client:
        client.post("/web/preset/save", data={"name": "Как есть"}, headers=_V2_EQ)
        body = client.post("/web/loadout/preview", data={"characteristic": "energy_max"}, headers=_V2_EQ).text
        preview = body.split('id="eq-preview"', 1)[1].split('</section>', 1)[0]
        gains = {slot: (cls, num) for slot, cls, num in re.findall(
            r'<span class="eq-change-slot">([^<]+)<b class="eq-gain (cmp-\w+)">.*?([-+]\d+)</b>', preview, re.S)}
        assert gains == {'Голова': ('cmp-up', '+3'), 'Торс': ('cmp-up', '+2'), 'Шея': ('cmp-up', '+2'),
                         'Палец 2': ('cmp-up', '+5')}   # надетое кольцо +3 остаётся на первом пальце
        # Рюкзак подбор меняет заодно: строка есть, прибавки (нулевой) у неё нет.
        assert '<span class="eq-change-slot">Спина</span>' in preview
        # Сломанный надетый предмет помечен – это объясняет замену.
        assert 'item-broken-mark' in preview
        # Заголовок – со значком характеристики, а не голым эмодзи (как итог под списком).
        from web.main import _v2_icons
        assert 'Подбор под ' + str(_v2_icons(None, '🔋 Energy Max')) in preview
        total = re.search(r'eq-total-main.*?<span class="cmp-up">\(\+(\d+)\)', preview, re.S).group(1)
        assert int(total) == sum(int(num) for _, num in gains.values())
        client.post("/web/loadout/optimize", data={"characteristic": "energy_max"}, headers=_V2_EQ)
        body = client.post("/web/preset/preview_load", data={"name": "Как есть"}, headers=_V2_EQ).text
        preview = body.split('id="eq-preview"', 1)[1].split('</section>', 1)[0]
        assert 'eq-changes' in preview and 'eq-gain' not in preview


def test_v2_equipment_preview_steps_and_speed_totals():
    """0.3.0j: итог подбора – игровые значения. Stamina – шаги на сегодня (процент
    от пройденного, округление как в игре), прибавка слота – в процентах;
    Speed – общий Speed в процентах. После «Применить» числа совпадают."""
    read_max = lambda text: int(re.search(r'class="res">.*?/ ([\d ]+)</span>', text, re.S).group(1).replace(' ', ''))
    state = _state_for_equipment()
    state.steps.today = 1050                    # 4% = 42, 5% = 52.5 → 52: +10 шагов
    _setup_state(state)
    with TestClient(app) as client:
        before = read_max(client.get("/status", headers=_V2_EQ).text)
        body = client.post("/web/loadout/preview", data={"characteristic": "stamina"}, headers=_V2_EQ).text
        preview = body.split('id="eq-preview"', 1)[1].split('</section>', 1)[0]
        fmt = lambda n: f"{n:,}".replace(",", " ")
        assert 'Шаги на сегодня</span>' in preview
        assert f'<b>{fmt(before)}</b> → <b>{fmt(before + 10)}</b>' in preview
        assert '<span class="cmp-up">(+10)</span>' in preview and '+1%</b>' in preview
        after = client.post("/web/loadout/optimize", data={"characteristic": "stamina"}, headers=_V2_EQ).text
    assert read_max(after) == before + 10

    state = _state_for_inventory([_inv_item('shoes', 'a-grade', 'speed_skill', 4)])
    state.equipment.foots = _inv_item('shoes', 'b-grade', 'speed_skill', 2)
    state.gym.speed_skill, state.char_level.skill_speed = 6, 2
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/loadout/preview", data={"characteristic": "speed_skill"}, headers=_V2_EQ).text
        character = client.get("/status", headers=_V2_CH).text
    preview = body.split('id="eq-preview"', 1)[1].split('</section>', 1)[0]
    assert 'Speed</span>' in preview and '<b>10%</b> → <b>12%</b>' in preview
    assert '<span class="cmp-up">(+2%)</span>' in preview and '+2</b>' in preview
    assert '<span class="ch-total">10%</span>' in character       # «было» – то же, что на «Персонаже»


# ----- 4.69.2.7: экран «Кузница» нового интерфейса -----

_V2_FORGE = {"X-2Walks-UI": "v2:forge"}


def _fg_view(state, preview=None):
    from web.main import _build_v2_forge_view
    return _build_v2_forge_view(state, {"forge_craft_preview": preview})


def _state_for_v2_forge():
    state = _forge_unlocked_state()
    state.inventory += [
        _forge_item('helmet', 'a-grade', quality=61.0, characteristic='stamina', bonus=3),      # inv:0
        _forge_item('ring', 'b-grade', quality=45.5, characteristic='luck', bonus=2),           # inv:1 ┐ пара + третий
        _forge_item('ring', 'b-grade', quality=80.0, characteristic='luck', bonus=2),           # inv:2 ┤
        _forge_item('ring', 'b-grade', quality=12.0, characteristic='luck', bonus=2),           # inv:3 ┘
    ]
    state.equipment.head = _forge_item('helmet', 's-grade', quality=12.4, characteristic='stamina', bonus=4)
    state.equipment.foots = _forge_item('shoes', 'c-grade', quality=100.0, characteristic='energy_max', bonus=1)
    return state


def test_v2_forge_screen_renders_tabs_and_lists():
    _setup_state(_state_for_v2_forge())
    with TestClient(app) as client:
        response = client.get("/forge")
    assert response.status_code == 200
    body = response.text
    assert '<h1 class="screen-title">Кузница</h1>' in body
    assert '"X-2Walks-UI": "v2:forge"' in body.split("<body", 1)[1].split(">", 1)[0]
    assert re.findall(r'data-fg-tab="(\w+)"', body) == ['repair', 'craft']
    assert re.findall(r'data-fg-pane="(\w+)"', body) == ['repair', 'craft']
    assert 'data-fg-force' not in body
    # Пять предметов с качеством ниже 100 (обувь 100 — не в списке), одна группа крафта.
    assert body.count('data-fg-item') == 5 and body.count('class="card item fg-craft"') == 1
    assert '>Ремонт 5<span class="gym-ready eq-better fg-dot"' in body     # точка: можно начать
    assert '>Крафт 1<span class="gym-ready eq-better fg-dot"' in body
    assert 'class="tiles"' not in body and 'id="stats"' not in body


def test_v2_home_tile_leads_to_forge_screen():
    _setup_state(_state_for_v2_forge())
    with TestClient(app) as client:
        body = client.get("/").text
    assert 'class="tile tile-forge" href="/forge"' in body


def test_v2_forge_repair_rows_worst_first_with_worn_mark():
    view = _fg_view(_state_for_v2_forge())
    rows = view["repair"]
    assert [r["key"] for r in rows] == ["inv:3", "slot:head", "inv:1", "inv:0", "inv:2"]
    head = rows[1]
    assert head["worn"] and head["where"] == "Голова" and head["name"] == "Шлем" and head["grade"] == "S"
    assert rows[0]["where"] == "инвентарь" and not rows[0]["worn"]
    assert [r["grade_rank"] for r in rows] == [3, 1, 3, 2, 3]


def test_v2_forge_suggested_percent_reaches_safe_quality():
    """Ниже 20 — предлагаем дотянуть до 20; иначе 5%; не больше доступного."""
    rows = {r["key"]: r for r in _fg_view(_state_for_v2_forge())["repair"]}
    assert rows["slot:head"]["suggested"] == 8          # 12.4 → 20.4
    assert rows["inv:3"]["suggested"] == 8              # 12.0 → 20.0
    assert rows["inv:0"]["suggested"] == 5 and rows["inv:2"]["suggested"] == 5
    assert rows["inv:0"]["quick"] == [1, 5, 10]
    # Навык качества ремонта: 1% чинит 1.3 — до 20 хватает 6%.
    state = _state_for_v2_forge()
    state.gym.forge_repair_quality = 30
    assert {r["key"]: r for r in _fg_view(state)["repair"]}["slot:head"]["suggested"] == 6
    # Почти целый предмет: чинить можно только на 2% — предложение не больше.
    state.inventory[0]['quality'] = [98.0]
    row = {r["key"]: r for r in _fg_view(state)["repair"]}["inv:0"]
    assert row["max_pct"] == 2 and row["suggested"] == 2 and row["quick"] == [1]
    # «+10» при максимуме 10 не дублирует кнопку «Макс».
    state.inventory[0]['quality'] = [90.0]
    assert {r["key"]: r for r in _fg_view(state)["repair"]}["inv:0"]["quick"] == [1, 5]


def test_v2_forge_cost_table_matches_server_formulas():
    from forge import repair_cost_effective, repair_duration
    from functions_02 import format_minutes
    state = _state_for_v2_forge()
    state.gym.forge_steps_saving = 7
    state.gym.forge_money_saving = 13
    state.gym.forge_speed = 20
    costs = _fg_view(state)["costs"]
    assert len(costs) == 100
    for pct in (1, 5, 37, 100):
        steps, money, energy = repair_cost_effective(pct, state)
        assert costs[pct - 1] == [steps, round(float(money), 2), energy,
                                  format_minutes(repair_duration(pct, state) // 60)]


def test_v2_forge_repair_form_markup_and_confirm():
    state = _state_for_v2_forge()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_FORGE).text
    assert "data-fg-costs='[[" in body and 'data-fg-mult="1.0"' in body
    head = body.split('name="item_key" value="slot:head"', 1)
    form = head[0].rsplit('<form', 1)[1] + head[1].split('</form>', 1)[0]
    assert 'hx-post="/web/forge/repair"' in form and 'data-fg-worn-item' in form
    # В живом рендере энергия ограничена максимумом (50) → чинить можно на 5%,
    # хотя до безопасных 20 нужно 8: предложение не превышает доступного.
    assert 'name="percent"' in form and 'value="5"' in form and 'data-fg-pct' in form
    assert 'max="5"' in form and 'data-fg-max="5"' in form
    # Подтверждение с ценой для предложенного процента (решение владельца: ремонт спрашивает).
    confirm = re.search(r'hx-confirm="([^"]*)"', form).group(1)
    assert confirm.startswith('Починить «Шлем S · +4 Stamina» на 5%? Спишется: 🏃 4 950, 🔋 50, 💰 500.00 $.')
    assert 'На это время предмет будет снят.' in confirm
    assert re.findall(r'data-fg-set="(\d+)"', form) == ['1', '5'] and '>1%<' in form and 'data-fg-step="-1"' in form
    assert '>Макс 5%<' in form and '>Починить на 5%<' in form
    assert 'Качество станет <b data-fg-out="quality">17.40</b>' in form
    assert 'хватит примерно на 500 000 шагов' in form            # 5% × 100 000 шагов
    assert '<b data-fg-out="steps">4 950</b>' in form
    # Предмет из инвентаря не изнашивается — «хватит на…» не пишем.
    inv = body.split('name="item_key" value="inv:0"', 1)[1].split('</form>', 1)[0]
    assert 'хватит примерно' not in inv and 'будет снят' not in body.split('value="inv:0"', 1)[0].rsplit('<form', 1)[1]


def test_v2_forge_repair_starts_session_and_keeps_screen():
    state = _state_for_v2_forge()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/forge/repair", data={"item_key": "slot:head", "percent": "8"},
                           headers=_V2_FORGE).text
    assert state.forge.active and state.forge.op_type == 'repair' and state.equipment.head is None
    assert 'data-fg-tabs' in body and 'class="tiles"' not in body and 'id="forge"' not in body
    assert 'Кузница занята' in body and 'data-claim-end-ts=' in body and '>Забрать из кузницы<' in body
    assert 'Ремонт · Шлем S · +8%' in body          # подпись операции по-русски, не «Helmet s-grade»
    assert 'Helmet s-grade' not in body.split('id="active-sessions"', 1)[1].split('</button>', 1)[0]
    # Списки остаются (планировать следующее), запуск — нет.
    assert body.count('data-fg-item') == 4
    assert 'hx-post="/web/forge/repair"' not in body and 'hx-post="/web/forge/craft/preview"' in body
    assert 'Починить можно, когда кузница освободится.' in body
    assert 'fg-dot' not in body


def test_v2_forge_old_interface_still_hides_lists_when_active():
    """`include_lists_when_active` — только для нового экрана."""
    from forge import start_repair_session
    from web.main import _build_forge_view
    state = _state_for_v2_forge()
    start_repair_session(state, state.inventory[0], 5)
    assert _build_forge_view(state)["repair_items"] == [] and _build_forge_view(state)["active"]
    full = _build_forge_view(state, include_lists_when_active=True)
    assert full["active"] and full["active_session"] and len(full["repair_items"]) == 4


def test_v2_forge_repair_without_resources_shows_hint():
    state = _state_for_v2_forge()
    state.money = 0.0
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_FORGE).text
    assert 'Не хватает ресурсов даже на 1%.' in body and 'hx-post="/web/forge/repair"' not in body
    assert not _fg_view(state)["repair_ready"]


def test_v2_forge_duplicate_item_is_marked():
    """Шлем A +3 при надетом S +4 — дубль: чинить его, возможно, незачем."""
    rows = {r["key"]: r for r in _fg_view(_state_for_v2_forge())["repair"]}
    assert rows["inv:0"]["duplicate"] and not rows["slot:head"]["duplicate"]
    _setup_state(_state_for_v2_forge())
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_FORGE).text
    # Отметка — короткой плашкой в самой строке, сразу после названия (видно без
    # раскрытия); длинной надписи в раскрытой части больше нет.
    assert body.count('class="dup-pill"') == 1
    top = body.split('class="dup-pill"', 1)[0].rsplit('class="item-top"', 1)[1]
    assert 'class="vac-title"' in top and 'fg-where' not in top
    assert 'У тебя есть предмет не хуже –' not in body


def test_v2_forge_craft_group_lists_all_candidates_unchecked():
    """Игрок сам выбирает два из всех подходящих (решение владельца)."""
    view = _fg_view(_state_for_v2_forge())
    assert len(view["craft"]) == 1
    group = view["craft"][0]
    assert (group["name"], group["char"], group["from_grade"], group["to_grade"]) == ("Кольцо", "Luck", "B", "A")
    assert group["from_label"] == "+2 Luck" and group["to_label"] == "+3 Luck"
    assert [c["key"] for c in group["candidates"]] == ["inv:1", "inv:2", "inv:3"] and not group["only_pair"]
    _setup_state(_state_for_v2_forge())
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_FORGE).text
    pane = body.split('data-fg-pane="craft"', 1)[1]
    assert pane.count('data-fg-check') == 3 and 'data-fg-check checked' not in pane
    assert 'name="item_a" value=""' in pane and 'name="item_b" value=""' in pane
    assert 'data-fg-pick-submit disabled>Показать результат<' in pane
    assert 'Выбери два предмета:' in pane and 'hx-confirm' not in pane


def test_v2_forge_craft_exact_pair_is_prechecked():
    state = _state_for_v2_forge()
    del state.inventory[3]
    group = _fg_view(state)["craft"][0]
    assert group["only_pair"]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_FORGE).text
    pane = body.split('data-fg-pane="craft"', 1)[1]
    assert pane.count('data-fg-check checked') == 2
    assert 'name="item_a" value="inv:1"' in pane and 'name="item_b" value="inv:2"' in pane
    assert 'data-fg-pick-submit >Показать результат<' in pane and 'Пара:' in pane


def test_v2_forge_craft_preview_then_confirmed_craft():
    state = _state_for_v2_forge()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/forge/craft/preview", data={"item_a": "inv:1", "item_b": "inv:3"},
                           headers=_V2_FORGE).text
        assert 'data-fg-force="craft"' in body and 'id="fg-preview"' in body
        preview = body.split('id="fg-preview"', 1)[1].split('</section>', 1)[0]
        # Качество исходных предметов – цветное, по тем же трём зонам (0.3.0m).
        assert 'Кольцо · <b class="q q-mid">45.50</b>' in preview
        assert 'Кольцо · <b class="q q-low">12.00</b>' in preview and 'Кольцо · +3 Luck' in preview
        assert 'Качество <b class="q q-mid">28.75</b> – среднее из двух<br>Цена продажи <b>' in preview
        assert 'hx-post="/web/forge/craft"' in preview
        assert 'name="item_a" value="inv:1"' in preview and 'name="item_b" value="inv:3"' in preview
        # Крафт подтверждается и предпросмотром, и окном (решение владельца).
        confirm = re.search(r'hx-confirm="([^"]*)"', preview).group(1)
        assert confirm.startswith('Объединить два предмета «Кольцо B» в один «Кольцо A»? Оба исходных предмета исчезнут.')
        assert 'hx-get="/status"' in preview and '>Отмена<' in preview
        assert not state.forge.active and len(state.inventory) == 4          # предпросмотр ничего не меняет
        body = client.post("/web/forge/craft", data={"item_a": "inv:1", "item_b": "inv:3"},
                           headers=_V2_FORGE).text
    assert state.forge.active and state.forge.op_type == 'craft' and len(state.inventory) == 2
    assert 'id="fg-preview"' not in body and 'Кузница занята' in body


def test_v2_forge_craft_preview_warns_about_worn_item():
    state = _state_for_v2_forge()
    state.equipment.finger_01 = state.inventory.pop(1)                       # кольцо B надето
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/forge/craft/preview", data={"item_a": "slot:finger_01", "item_b": "inv:1"},
                           headers=_V2_FORGE).text
    preview = body.split('id="fg-preview"', 1)[1].split('</section>', 1)[0]
    assert 'Надетых предметов в паре: 1 – он будет снят, слот останется пустым.' in preview
    assert 'надет · Палец 1' in body


def test_v2_forge_craft_error_is_visible_on_screen():
    _setup_state(_state_for_v2_forge())
    with TestClient(app) as client:
        body = client.post("/web/forge/craft/preview", data={"item_a": "inv:1", "item_b": "inv:1"},
                           headers=_V2_FORGE).text
    assert 'class="note note-error"' in body and 'data-fg-tabs' in body and 'id="fg-preview"' not in body


def test_v2_forge_s_plus_pair_is_not_offered():
    state = _forge_unlocked_state()
    state.inventory += [_forge_item('ring', 's+grade', quality=50.0, characteristic='luck', bonus=5),
                        _forge_item('ring', 's+grade', quality=60.0, characteristic='luck', bonus=5)]
    view = _fg_view(state)
    assert view["craft"] == [] and not view["craft_ready"]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_FORGE).text
    # 0.3.0i: заголовок, схема «S + S → S+» и короткий текст по центру.
    empty = body.split('class="card panel fg-empty"')[-1].split('</section>', 1)[0]
    assert '<p class="fg-empty-h">Улучшать нечего</p>' in empty
    assert empty.count('class="fg-scheme-it"') == 3
    assert empty.count('grade grade-s"') == 2 and empty.count('grade grade-sp"') == 1
    assert 'Два одинаковых дают один грейдом выше.<br>Одинаковые – тип, характеристика и грейд.' in empty


def test_v2_forge_locked_links_to_gym_group():
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    assert _fg_view(state)["locked"]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_FORGE).text
    assert 'закрыта' in body and 'Forge Steps Saving' in body
    assert 'data-remember-set="gym-group" data-remember-value="forge"' in body
    assert 'data-fg-tabs' not in body and 'hx-post="/web/forge' not in body


def test_v2_forge_gym_link_targets_existing_group():
    from web.main import _V2_GYM_GROUPS
    assert "forge" in [key for key, _, _, _ in _V2_GYM_GROUPS]


def test_v2_inventory_links_to_forge():
    state = _state_for_inventory([_inv_item('shoes', 'c-grade', 'luck', 1),
                                  _inv_item('shoes', 'c-grade', 'luck', 1),
                                  _inv_item('helmet', 'a-grade', 'stamina', 3, quality=0)])
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_INV).text
    assert '<a href="/forge#craft">В Кузницу</a>' in body
    assert '<a href="/forge">Починить в Кузнице</a>' in body


# ----- ревью 03.12.2026: «Кузница», недостающие случаи -----

def test_v2_forge_almost_intact_item_is_not_listed():
    """Качество 99…100: меньше целого процента до 100 — чинить нечего, и дело не
    в ресурсах. В список и счётчик вкладки такой предмет не попадает."""
    state = _forge_unlocked_state()
    state.equipment.head = _forge_item('helmet', 's-grade', quality=99.95, characteristic='stamina', bonus=4)
    state.inventory.append(_forge_item('helmet', 'a-grade', quality=98.5, characteristic='stamina', bonus=3))
    view = _fg_view(state)
    assert [r["key"] for r in view["repair"]] == ["inv:0"] and view["repair"][0]["max_pct"] == 1
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_FORGE).text
    assert body.count('data-fg-item') == 1 and 'Не хватает ресурсов' not in body


def test_v2_forge_ready_dots_follow_resources():
    state = _state_for_v2_forge()
    view = _fg_view(state)
    assert view["repair_ready"] and view["craft_ready"] and view["craft"][0]["startable"]
    state.money = 0.0
    view = _fg_view(state)
    assert not view["repair_ready"] and not view["craft_ready"]
    group = view["craft"][0]
    assert not group["startable"] and group["short"] == {"steps": False, "money": True, "energy": False}
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_FORGE).text
    assert 'fg-dot' not in body and 'eq-better' not in body
    assert f'<span class="rate-short">{_emo("💰")}' in body


def test_v2_forge_craft_session_title_and_no_start_forms():
    state = _state_for_v2_forge()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/forge/craft", data={"item_a": "inv:1", "item_b": "inv:2"},
                           headers=_V2_FORGE).text
    assert state.forge.active and state.forge.op_type == 'craft'
    assert 'Крафт · Кольцо A · +3 Luck' in body and '>Забрать из кузницы<' in body
    assert 'hx-post="/web/forge/repair"' not in body and 'hx-post="/web/forge/craft"' not in body


def test_v2_forge_preview_when_it_cannot_be_started():
    state = _state_for_v2_forge()
    _setup_state(state)
    with TestClient(app) as client:
        state.money = 0.0
        body = client.post("/web/forge/craft/preview", data={"item_a": "inv:1", "item_b": "inv:2"},
                           headers=_V2_FORGE).text
        preview = body.split('id="fg-preview"', 1)[1].split('</section>', 1)[0]
        assert 'Не хватает ресурсов.' in preview and 'hx-post="/web/forge/craft"' not in preview
        assert '>Закрыть<' in preview
        # Кузница занята другой операцией — предпросмотр виден, запуска нет.
        state.money = 1_000_000.0
        client.post("/web/forge/repair", data={"item_key": "inv:0", "percent": "1"}, headers=_V2_FORGE)
        body = client.post("/web/forge/craft/preview", data={"item_a": "inv:0", "item_b": "inv:1"},
                           headers=_V2_FORGE).text
    preview = body.split('id="fg-preview"', 1)[1].split('</section>', 1)[0]
    assert 'Кузница занята – начать можно после текущей операции.' in preview
    assert 'hx-post="/web/forge/craft"' not in preview


def test_v2_forge_backpack_craft_group_shows_slots():
    state = _forge_unlocked_state()
    state.inventory += [_forge_item('backpack', 'c-grade', quality=50.0, characteristic='backpack_capacity', bonus=2),
                        _forge_item('backpack', 'c-grade', quality=70.0, characteristic='backpack_capacity', bonus=2)]
    group = _fg_view(state)["craft"][0]
    assert (group["name"], group["from_label"], group["to_label"]) == ("Рюкзак", "+2 слотов", "+4 слотов")


def test_v2_forge_repair_row_attributes_for_sorting():
    _setup_state(_state_for_v2_forge())
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_FORGE).text
    head = body.split('value="slot:head"', 1)[0].rsplit('<details', 1)[1].split('>', 1)[0]
    assert 'data-fg-quality="12.4"' in head and 'data-fg-grade-rank="1"' in head and 'data-fg-is-worn' in head
    inv = body.split('value="inv:0"', 1)[0].rsplit('<details', 1)[1].split('>', 1)[0]
    assert 'data-fg-is-worn' not in inv and 'data-fg-grade-rank="2"' in inv


def test_old_forge_section_renders_active_session_without_forms():
    """Перестройка `_build_forge_view` не изменила старый интерфейс."""
    from forge import start_repair_session
    state = _state_for_v2_forge()
    start_repair_session(state, state.inventory[0], 5)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
    section = body.split('<section id="forge">', 1)[1].split('</section>', 1)[0]
    assert 'hx-post="/web/forge/repair"' not in section and 'hx-post="/web/forge/craft/preview"' not in section


def test_v2_forge_full_inventory_item_waits_in_forge_and_can_be_worn():
    """0.3.0m (решение владельца): оба исходных предмета надеты, инвентарь полон –
    крафт начать можно; готовый предмет ждёт в кузнице (плашка на экране), кузница
    занята, «Надеть» кладёт его прямо в свободный слот."""
    state = _forge_unlocked_state()
    state.equipment.finger_01 = _forge_item('ring', 'a-grade', quality=50.0, characteristic='luck', bonus=3)
    state.equipment.finger_02 = _forge_item('ring', 'a-grade', quality=60.0, characteristic='luck', bonus=3)
    state.inventory += [_forge_item('helmet', 'c-grade', quality=100.0) for _ in range(10)]     # 10 из 10
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/forge/craft/preview",
                           data={"item_a": "slot:finger_01", "item_b": "slot:finger_02"}, headers=_V2_FORGE).text
        preview = body.split('id="fg-preview"', 1)[1].split('</section>', 1)[0]
        assert 'готовый предмет подождёт в кузнице' in preview and 'они будут сняты' in preview
        assert 'hx-post="/web/forge/craft"' in preview
        # Один из двух лежит в инвентаре – место освободится, подсказки нет.
        state.inventory[0], kept = state.equipment.finger_02, state.inventory[0]
        state.equipment.finger_02 = None
        body = client.post("/web/forge/craft/preview",
                           data={"item_a": "slot:finger_01", "item_b": "inv:0"}, headers=_V2_FORGE).text
        assert 'подождёт в кузнице' not in body.split('id="fg-preview"', 1)[1].split('</section>', 1)[0]
        state.equipment.finger_02, state.inventory[0] = state.inventory[0], kept
        client.post("/web/forge/craft", data={"item_a": "slot:finger_01", "item_b": "slot:finger_02"},
                    headers=_V2_FORGE)
        assert state.forge.active and state.equipment.finger_01 is None and state.equipment.finger_02 is None
        # Пока таймер идёт – плашки нет.
        assert 'id="forge-ready"' not in client.get("/status", headers=_V2_FORGE).text
        state.forge.end_ts = datetime.now().timestamp() - 5
        body = client.get("/status", headers=_V2_FORGE).text
        # Готово, но положить некуда: сессия не закрыта, инвентарь не превышен.
        assert state.forge.active and len(state.inventory) == 10
        note = body.split('id="forge-ready"', 1)[1].split('</section>', 1)[0]
        assert 'Крафт завершён – предмет ждёт в кузнице' in note and 'Кольцо' in note
        assert 'value="finger_01"' in note and 'value="finger_02"' in note
        assert 'Забрать из кузницы' not in body
        # Новую операцию начать нельзя – кузница занята готовым предметом.
        err = client.post("/web/forge/repair", data={"item_key": "inv:0", "percent": "1"}, headers=_V2_FORGE).text
        assert 'в ней ждёт готовый предмет' in err and state.forge.op_type == 'craft'
        err = client.post("/web/forge/craft", data={"item_a": "inv:0", "item_b": "inv:1"}, headers=_V2_FORGE).text
        assert 'в ней ждёт готовый предмет' in err and state.forge.op_type == 'craft'
        # Карточка сессии – «Завершено», подсказка под ней – про ждущий предмет.
        assert 'timer-finished' in body and 'готовый предмет ждёт, пока' in body
        # Плашка видна и на главном.
        assert 'id="forge-ready"' in client.get("/status", headers={"X-2Walks-UI": "v2"}).text
        body = client.post("/web/forge/wear_ready", data={"slot_attr": "finger_02"}, headers=_V2_FORGE).text
    worn = state.equipment.finger_02
    assert worn is not None and worn['grade'] == ['s-grade'] and worn['quality'] == [55.0]
    assert not state.forge.active and state.equipment.finger_01 is None and len(state.inventory) == 10
    assert 'id="forge-ready"' not in body


def _waiting_ring_state():
    """Кольцо скрафчено, таймер дошёл, инвентарь полон, оба пальца свободны."""
    from forge import start_craft_session
    state = _forge_unlocked_state()
    a = _forge_item('ring', 'a-grade', quality=50.0, characteristic='luck', bonus=3)
    b = _forge_item('ring', 'a-grade', quality=60.0, characteristic='luck', bonus=3)
    state.equipment.finger_01, state.equipment.finger_02 = a, b
    state.inventory += [_forge_item('helmet', 'c-grade', quality=100.0) for _ in range(10)]
    _setup_state(state)
    assert start_craft_session(state, a, b) is not None
    state.forge.end_ts = datetime.now().timestamp() - 5
    return state


def test_forge_wear_ready_stale_answers_once_and_clears_the_flag(monkeypatch):
    """Ревью 0.3.0m: конфликт сохранений на «Надеть» из кузницы – stale-ответ,
    откат (предмет в кузнице, слот пуст) и снятый флаг: следующая страница не
    показывает второе сообщение о перезагрузке. То же для API (409)."""
    from google_sheets_db import GameStateRepo
    state = _waiting_ring_state()
    monkeypatch.setattr(GameStateRepo, "save_safe", lambda self, sd, expected_last_modified: "STALE")
    with TestClient(app) as client:
        response = client.post("/web/forge/wear_ready", data={"slot_attr": "finger_01"}, headers=_V2_FORGE)
        assert 'stale-toast' in response.text
        assert state.forge.active and state.equipment.finger_01 is None and state.finalize_stale is False
        assert 'stale-toast' not in client.get("/status", headers=_V2_FORGE).text
        response = client.post("/api/forge/wear_ready", json={"slot_attr": "finger_01"})
        assert response.status_code == 409
        assert state.forge.active and state.finalize_stale is False
        # Флаг, оставшийся от другого финализатора, не превращает обычный отказ в конфликт.
        state.finalize_stale = True
        response = client.post("/api/forge/wear_ready", json={"slot_attr": "head"})
        assert response.status_code == 422 and state.finalize_stale is False


def test_api_forge_wear_ready():
    state = _waiting_ring_state()
    with TestClient(app) as client:
        r = client.post("/api/forge/wear_ready", json={"slot_attr": "bogus"})
        assert r.status_code == 422 and r.json()["error"] == 'Неизвестный слот.'
        r = client.post("/api/forge/wear_ready", json={"slot_attr": "head"})        # слот не для кольца
        assert r.status_code == 422 and state.forge.active
        r = client.post("/api/forge/wear_ready", json={})                           # без слота – первый свободный
        assert r.status_code == 200 and r.json() == {"ok": True}
        assert state.equipment.finger_01 is not None and not state.forge.active
        r = client.post("/api/forge/wear_ready", json={})                           # ждать уже нечего
        assert r.status_code == 422 and r.json()["error"] == 'В кузнице нет готового предмета.'


def test_old_interface_shows_waiting_forge_item_and_wears_it():
    state = _waiting_ring_state()
    with TestClient(app) as client:
        body = client.get("/status").text
        assert 'ждёт в кузнице' in body and 'hx-post="/web/forge/wear_ready"' in body
        assert 'value="finger_01"' in body and 'value="finger_02"' in body
        client.post("/web/forge/wear_ready", data={"slot_attr": "finger_02"})
    assert state.equipment.finger_02 is not None and not state.forge.active


def test_v2_repaired_backpack_waits_and_is_worn_back():
    """Рюкзак в ремонте уменьшает вместимость – инвентарь становится полным, и
    рюкзак ждёт в кузнице; «Надеть» возвращает его на спину уже починенным."""
    import forge
    from forge import start_repair_session
    state = _forge_unlocked_state()
    pack = _forge_item('backpack', 'c-grade', quality=30.0, characteristic='backpack_capacity', bonus=2)
    state.equipment.back = pack
    state.inventory += [_forge_item('helmet', 'c-grade', quality=100.0) for _ in range(11)]    # 11 из 12
    _setup_state(state)
    assert start_repair_session(state, pack, 5)
    state.forge.end_ts = datetime.now().timestamp() - 5
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_FORGE).text
        note = body.split('id="forge-ready"', 1)[1].split('</section>', 1)[0]
        assert 'Ремонт завершён – предмет ждёт в кузнице' in note and 'Рюкзак' in note
        assert '30.00 →' in note and 'value="back"' in note and '>Надеть<' in note
        client.post("/web/forge/wear_ready", data={"slot_attr": ""}, headers=_V2_FORGE)
    assert state.equipment.back is pack and pack['quality'][0] == pytest.approx(35.0)
    assert not state.forge.active and len(state.inventory) == 11
    assert [e['kind'] for e in state.session_events][-1] == 'forge_repaired'
    # Таблица «тип → слоты» у кузницы совпадает с веб-таблицей (подпись кнопки
    # берётся из одной, слоты – из другой).
    from web.main import _ITEM_TYPE_TO_SLOTS
    assert {k: list(v) for k, v in forge.FORGE_ITEM_SLOTS.items()} == _ITEM_TYPE_TO_SLOTS


def test_v2_home_forge_tile_shows_craft_count():
    """0.3.0m: на плитке «Кузница» – сколько групп можно скрафтить (надетые
    считаются наравне с инвентарём). Жёлтый – хватает ресурсов, серый – нет;
    пар нет – значка нет; идёт операция – процент."""
    def forge_tile(body):
        return body.split('class="tile tile-forge"', 1)[1].split('</a>', 1)[0]
    home = {"X-2Walks-UI": "v2"}
    state = _forge_unlocked_state()
    _setup_state(state)
    with TestClient(app) as client:
        assert 'tile-badge' not in forge_tile(client.get("/status", headers=home).text)       # пар нет
        state.equipment.finger_01 = _forge_item('ring', 'a-grade', characteristic='luck')
        state.equipment.finger_02 = _forge_item('ring', 'a-grade', characteristic='luck')    # пара из надетых
        state.inventory += [_forge_item('helmet', 'c-grade'), _forge_item('helmet', 'c-grade'),
                            _forge_item('shoes', 's+grade'), _forge_item('shoes', 's+grade')]  # S+ не в счёт
        tile = forge_tile(client.get("/status", headers=home).text)
        assert '<span class="tile-badge">🔨 2</span>' in tile
        state.money = 0.0                                                    # ни на одну не хватает
        tile = forge_tile(client.get("/status", headers=home).text)
        assert '<span class="tile-badge tile-badge-off">🔨 2</span>' in tile
        state.money = 1_000_000.0
        client.post("/web/forge/craft", data={"item_a": "slot:finger_01", "item_b": "slot:finger_02"},
                    headers=_V2_FORGE)
        tile = forge_tile(client.get("/status", headers=home).text)
        assert 'tile-badge-pct' in tile and 'tile-badge-off' not in tile and '🔨 2' not in tile


def test_v2_forge_waiting_item_goes_to_inventory_when_space_appears():
    """Место в инвентаре появилось – готовый предмет уходит в него сам на следующем
    рендере; занятый слот «Надеть» не предлагает."""
    state = _forge_unlocked_state()
    state.inventory += [_forge_item('helmet', 'c-grade', quality=40.0) for _ in range(10)]
    _setup_state(state)
    from forge import start_repair_session
    target = _forge_item('shoes', 'a-grade', quality=30.0)
    state.equipment.foots = target
    assert start_repair_session(state, target, 5)              # надетый предмет – в ремонт
    state.equipment.foots = _forge_item('shoes', 'c-grade', quality=90.0)    # слот заняли другим
    state.forge.end_ts = datetime.now().timestamp() - 5
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_FORGE).text
        note = body.split('id="forge-ready"', 1)[1].split('</section>', 1)[0]
        assert 'Ремонт завершён – предмет ждёт в кузнице' in note
        assert '/web/forge/wear_ready' not in note and 'Освободить место' in note
        # Надеть некуда – отказ текстом, предмет остаётся в кузнице.
        client.post("/web/forge/wear_ready", data={"slot_attr": "foots"}, headers=_V2_FORGE)
        assert state.forge.active
        state.inventory.pop()
        body = client.get("/status", headers=_V2_FORGE).text
    assert not state.forge.active and len(state.inventory) == 10
    assert state.inventory[-1] is target and target['quality'][0] > 30.0
    assert 'id="forge-ready"' not in body


def test_v2_forge_suggested_percent_has_no_float_overshoot():
    state = _forge_unlocked_state(forge_repair_quality=30)
    state.equipment.head = _forge_item('helmet', 's-grade', quality=12.2, characteristic='stamina', bonus=4)
    assert _fg_view(state)["repair"][0]["suggested"] == 6           # 7.8 / 1.3 = ровно 6


def test_v2_home_repair_warning_links_to_forge_screen():
    state = _forge_unlocked_state()
    state.equipment.head = _forge_item('helmet', 's-grade', quality=0, characteristic='stamina', bonus=4)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    assert 'Сломано' in body and 'href="/forge"' in body and '/#forge' not in body


def test_v2_notice_banners_have_card_like_shadow():
    """Плашки уведомлений — с плотной «подставкой», как карточки: одной мягкой
    тени на синем фоне почти не видно."""
    css = (Path(__file__).resolve().parent.parent / "web" / "static" / "v2" / "app.css").read_text(encoding="utf-8")
    note = css.split('\n.note {', 1)[1].split('}', 1)[0]
    assert 'box-shadow: 0 5px 0 rgba(12, 40, 95, 0.22), 0 12px 24px rgba(12, 40, 95, 0.22)' in note


def test_v2_forge_unit_price_label_and_cost_plate():
    _setup_state(_state_for_v2_forge())
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_FORGE).text
    block = body.split('class="fg-unit-price"', 1)[1].split('</div>', 1)[0]
    assert '<span class="fg-unit-label">Цена 1% ремонта</span>' in block
    assert 'class="vac-rates fg-cost"' in block
    for piece in (f'{_emo("🏃")} <b>990</b>', f'{_emo("🔋")} <b>10</b>',
                  f'{_emo("💰")} <b>100.00</b> $', f'{_emo("🕑")} <b>60 мин.</b>'):
        assert piece in block


def test_v2_forge_cost_plate_has_shadow():
    css = (Path(__file__).resolve().parent.parent / "web" / "static" / "v2" / "app.css").read_text(encoding="utf-8")
    rule = css.split('\n.fg-cost {', 1)[1].split('}', 1)[0]
    assert 'box-shadow: 0 2px 0 #d3c8ab' in rule


def test_v2_forge_craft_candidate_row_uses_shadow_instead_of_border():
    css = (Path(__file__).resolve().parent.parent / "web" / "static" / "v2" / "app.css").read_text(encoding="utf-8")
    rule = css.split('\n.fg-cand {', 1)[1].split('}', 1)[0]
    assert 'border: 0' in rule and 'box-shadow: 0 2px 0 #d3c8ab' in rule


def test_v2_screen_tabs_use_shadow_instead_of_border():
    """Все «фишки» (вкладки, фильтры, сортировки, быстрые суммы, закрепление,
    часы работы) и строки экипировки — без обводки, с тенью-«подставкой»
    (0.2.9: общий стиль в одном месте, а не по экранам)."""
    css = (Path(__file__).resolve().parent.parent / "web" / "static" / "v2" / "app.css").read_text(encoding="utf-8")
    def rule(selector):
        return css.split('\n' + selector + ' {', 1)[1].split('}', 1)[0]
    base = rule('.chip-btn')
    assert 'border: 0' in base and 'box-shadow: 0 2px 0 #d3c8ab' in base
    assert '.chip-btn.is-on { background: var(--blue); color: #fff; box-shadow: 0 3px 0 #1262b8' in css
    hours = rule('.chip-opt span')
    assert 'border:' not in hours and 'box-shadow: 0 2px 0 #d3c8ab' in hours
    for sel in ('.eq-cand', '.eq-changes li', '.eq-preset'):
        r = rule(sel)
        assert 'border:' not in r and 'box-shadow: 0 2px 0 #d3c8ab' in r, sel
    # Ни одна фишка не возвращает рамку точечным правилом.
    assert not re.search(r'\.chip-btn[^{]*\{[^}]*border: 2px', css)



# ----- 4.69.2.8: экран «Персонаж» нового интерфейса -----

_V2_CH = {"X-2Walks-UI": "v2:character"}


def _state_for_character():
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.steps.today = 8000
    state.steps.used = 1000
    state.steps.total_used = 104_000          # 4-й уровень (порог 100k), до 5-го — по таблице
    state.steps.total_walked = 250_000
    state.steps.daily_bonus = 3
    state.steps.daily_streak_record = 14
    state.days_played = 42
    state.char_level.level = 4
    state.char_level.up_skills = 2
    state.char_level.skill_stamina = 5
    state.char_level.skill_energy_max = 3
    state.char_level.skill_speed = 2
    state.char_level.skill_luck = 1
    state.gym.stamina = 12
    state.gym.energy_max_skill = 8
    state.gym.speed_skill = 6
    state.gym.luck_skill = 4
    state.gym.energy_regen_skill = 10
    state.equipment.head = _inv_item('helmet', 's-grade', 'stamina', 4)
    state.equipment.neck = _inv_item('necklace', 'a-grade', 'energy_max', 3)
    state.equipment.finger_01 = _inv_item('ring', 'b-grade', 'luck', 2)
    return state


def _ch_body(state, headers=None):
    _setup_state(state)
    with TestClient(app) as client:
        return client.get("/status", headers=headers or _V2_CH).text


def _ch_block(body, block_id):
    return body.split(f'id="{block_id}"', 1)[1].split('</section>', 1)[0]


def _ch_rows(block):
    return re.findall(r'<span class="ch-row-label">([^<]*)</span>\s*(?:<span class="ch-row-note">([^<]*)</span>\s*)?'
                      r'<b class="ch-row-value">([^<]*)</b>', block)


def test_v2_character_screen_renders_and_tab_is_active():
    _setup_state(_state_for_character())
    with TestClient(app) as client:
        response = client.get("/character")
        home = client.get("/").text
    assert response.status_code == 200
    body = response.text
    assert '<h1 class="screen-title">Персонаж</h1>' in body
    assert '"X-2Walks-UI": "v2:character"' in body.split("<body", 1)[1].split(">", 1)[0]
    assert 'class="tab is-active" href="/character" aria-current="page"' in body
    assert body.count('aria-current="page"') == 1
    assert 'class="tab" href="/character"' in home
    for block in ("ch-level", "ch-skills", "ch-steps", "ch-energy", "ch-streak", "ch-stats"):
        assert f'id="{block}"' in body
    # Порядок блоков — как в старом интерфейсе.
    order = [body.index(f'id="{b}"') for b in ("ch-level", "ch-skills", "ch-steps", "ch-energy", "ch-streak", "ch-stats")]
    assert order == sorted(order)
    assert 'class="tiles"' not in body and 'id="stats"' not in body


def test_v2_character_level_block_shows_steps_to_next():
    from level import CharLevel
    state = _state_for_character()
    body = _ch_body(state)
    block = _ch_block(body, "ch-level")
    level = state.char_level.level
    to_next = CharLevel.LEVEL_THRESHOLDS[level] - state.steps.total_used
    assert f'Уровень {level}</h2>' in block
    assert f'До {level + 1}-го уровня: <b>{to_next:,}</b> шагов'.replace(",", " ") in block
    assert '<p class="hint">Уровень растёт от потраченных шагов.</p>' in block
    assert '<p class="hint">Потрачено: <b>104 000</b></p>' in block
    # Фразы «За каждый уровень — одно очко навыка» больше нет (решение владельца).
    assert 'одно очко навыка' not in block and 'Обучение' not in block


def test_v2_character_level_block_at_cap_and_with_inspiration():
    from level import CharLevel
    state = _state_for_character()
    state.steps.xp_bonus = 1500.0
    block = _ch_block(_ch_body(state), "ch-level")
    assert '<p class="hint">Навык «Обучение» добавил ещё <b>1 500</b>.</p>' in block and 'одно очко навыка' not in block
    # «До следующего» — по эффективному опыту (потрачено + бонус «Обучения»).
    to_next = CharLevel.LEVEL_THRESHOLDS[state.char_level.level] - state.steps.total_used - 1500
    assert f'<b>{to_next:,}</b> шагов'.replace(",", " ") in block
    state.char_level.level = CharLevel.MAX_LEVEL
    state.steps.total_used = 50_000_000
    block = _ch_block(_ch_body(state), "ch-level")
    assert 'Достигнут максимальный уровень.' in block and '-го уровня' not in block


def test_v2_character_skill_points_forms_and_confirm():
    state = _state_for_character()
    block = _ch_block(_ch_body(state), "ch-skills")
    assert 'доступно: 2' in block and 'ch-points-ready' in _ch_body(state)
    assert block.count('hx-post="/web/level/allocate"') == 5
    for key in ("stamina", "energy_max", "speed", "energy_regen", "luck"):
        assert f'name="skill" value="{key}"' in block
    assert 'hx-confirm="Прокачать Stamina (5 → 6)? Отменить нельзя."' in block
    assert '<b class="ch-skill-level">5</b>' in block and '<b class="ch-skill-level">0</b>' in block
    # Очков нет — уровни видны, кнопок нет.
    state.char_level.up_skills = 0
    body = _ch_body(state)
    block = _ch_block(body, "ch-skills")
    assert 'доступно: 0' in block and 'hx-post' not in block and 'ch-points-ready' not in body
    assert '<b class="ch-skill-level">5</b>' in block


def test_v2_character_allocate_stays_on_screen():
    state = _state_for_character()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/level/allocate", data={"skill": "luck"}, headers=_V2_CH).text
    assert state.char_level.skill_luck == 2 and state.char_level.up_skills == 1
    assert 'id="ch-skills"' in body and 'доступно: 1' in body and 'class="tiles"' not in body
    assert 'hx-confirm="Прокачать Luck (2 → 3)? Отменить нельзя."' in body


def test_v2_character_allocate_error_is_visible():
    state = _state_for_character()
    state.char_level.up_skills = 0
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/level/allocate", data={"skill": "luck"}, headers=_V2_CH).text
    assert 'class="note note-error"' in body and 'id="ch-skills"' in body
    assert state.char_level.skill_luck == 1


def test_v2_character_steps_breakdown_matches_game_formulas():
    from bonus import daily_steps_bonus, equipment_bonus_stamina_steps, level_steps_bonus
    from functions import total_bonus_steps
    from skill_bonus import stamina_skill_bonus_def
    state = _state_for_character()
    body = _ch_body(state)
    block = _ch_block(body, "ch-steps")
    rows = _ch_rows(block)

    def fmt(n):
        return f"{n:,}".replace(",", " ")
    assert rows == [
        ("Пройдено сегодня", "", "8 000"),
        ("Спортзал · Stamina", "+12%", "+" + fmt(stamina_skill_bonus_def(state))),
        ("Экипировка", "+4%", "+" + fmt(equipment_bonus_stamina_steps(state))),
        ("Очки уровня", "+5%", "+" + fmt(level_steps_bonus(state))),
        ("Серия дней", "+3%", "+" + fmt(daily_steps_bonus(state))),
        # 0.3.0i: итог под чертой – сумма процентов и сумма шагов.
        ("Всего бонусов", "+24%", "+1 920"),
    ]
    total = 8000 + total_bonus_steps(state)
    assert total == 8000 + 960 + 320 + 400 + 240
    assert f'<span class="ch-total">{fmt(total)}</span>' in block
    assert 'class="ch-row ch-row-total"' in block and 'всего +' not in block
    assert 'Бонусы считаются от пройденного сегодня. Потрачено' in block


def test_v2_character_energy_breakdown_sums_to_total():
    from bonus import compute_energy_max
    state = _state_for_character()
    block = _ch_block(_ch_body(state), "ch-energy")
    rows = _ch_rows(block)
    assert [(r[0], r[2]) for r in rows] == [
        ("База", "50"), ("Спортзал · Energy Max", "+8"), ("Экипировка", "+3"),
        ("Очки уровня", "+3"), ("Серия дней", "+3"), ("Всего бонусов", "+17")]
    assert 'class="ch-row ch-row-total"' in block
    assert compute_energy_max(state) == 67 and '<span class="ch-total">67</span>' in block


def test_v2_character_other_characteristics():
    from bonus import energy_regen_interval
    from drop import current_luck
    state = _state_for_character()
    view_body = _ch_body(state)
    assert current_luck(state) == 7
    speed = view_body.split('</span> Speed</h2>', 1)[1].split('</section>', 1)[0]
    assert '<span class="ch-total">8%</span>' in speed
    assert [(r[0], r[2]) for r in _ch_rows(speed)] == [("Спортзал", "6"), ("Экипировка", "0"), ("Очки уровня", "2")]
    luck = view_body.split('</span> Luck</h2>', 1)[1].split('</section>', 1)[0]
    assert '<span class="ch-total">7</span>' in luck
    assert [(r[0], r[2]) for r in _ch_rows(luck)] == [("Спортзал", "4"), ("Экипировка", "2"), ("Очки уровня", "1")]
    regen = view_body.split('</span> Energy Regen</h2>', 1)[1].split('</section>', 1)[0]
    assert [(r[0], r[2]) for r in _ch_rows(regen)] == [("Спортзал", "10"), ("Очки уровня", "0")]
    assert 'Работа, тренировки и приключения короче' in speed and 'Выше шанс находки' in luck
    assert '<span class="ch-total">10%</span>' in regen
    # 0.3.0i: дробный интервал, энергия в час и время полной зарядки.
    assert energy_regen_interval(60, state) == 54.0
    assert '+1 энергия каждые 54.0 сек · 66.7 в час.' in regen
    assert 'С нуля до полной – 1 ч 1 мин.' in regen      # 67 энергии × 54 сек
    # Energy Regen стоит сразу под «Запасом энергии», до Speed и Luck.
    assert (view_body.index('Запас энергии') < view_body.index('</span> Energy Regen</h2>')
            < view_body.index('</span> Speed</h2>') < view_body.index('</span> Luck</h2>'))


def test_v2_gym_energy_regen_row_shows_now_and_next():
    """0.3.0i: в раскрытой строке навыка Energy Regen – сколько сейчас (секунды
    и энергия в час) и что даст следующий уровень; очки уровня учтены."""
    state = GameState.default_new_game()
    state.gym.energy_regen_skill = 7
    state.char_level.skill_energy_regen = 2
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers={"X-2Walks-UI": "v2:gym"}).text
    assert 'Сейчас: +1 за 54.6 сек · 65.9 в час' in body
    assert 'Станет: +1 за 54.0 сек · 66.7 в час' in body
    assert body.count('class="hint skill-detail"') == 2      # только у этого навыка
    # Дробный интервал доходит до счётчика энергии в браузере как есть.
    with TestClient(app) as client:
        home = client.get("/status", headers=_V2_HEADERS).text
    assert 'data-energy-interval="54.6"' in home
    # На максимуме навыка следующего уровня нет – только «Сейчас».
    state.gym.energy_regen_skill = 30
    with TestClient(app) as client:
        body = client.get("/status", headers={"X-2Walks-UI": "v2:gym"}).text
    assert 'Сейчас: +1 за 40.8 сек' in body and 'Станет:' not in body


def test_v2_character_streak_block():
    state = _state_for_character()
    block = _ch_block(_ch_body(state), "ch-streak")
    assert '<span class="ch-total">3 дн.</span>' in block and '8 000 / 10 000' in block
    assert 'До зачёта сегодняшнего дня: <b>2 000</b> шагов' in block
    assert 'Сейчас серия даёт +3% и +3.' in block and 'Рекорд: 14 дн.' in block
    assert 'value="80.00"' in block and 'bar-blue' in block
    state.steps.today = 12_000
    block = _ch_block(_ch_body(state), "ch-streak")
    assert '<span class="ch-total">4 дн.</span>' in block and 'Сегодняшний день засчитан.' in block
    assert 'bar-green' in block and 'value="100.00"' in block


def test_v2_character_stats_block():
    rows = _ch_rows(_ch_block(_ch_body(_state_for_character()), "ch-stats"))
    assert [(r[0], r[2]) for r in rows] == [
        ("Дней в игре", "43"), ("Всего пройдено шагов", "258 000"),          # 250 000 + сегодняшние 8 000
        ("Всего потрачено шагов", "104 000"), ("Рекорд серии, дней", "14")]


def test_v2_character_tab_badge_only_on_home():
    """Счётчик нераспределённых очков — на вкладке «Персонаж», только на главном
    экране (решение владельца)."""
    state = _state_for_character()
    _setup_state(state)
    with TestClient(app) as client:
        home = client.get("/status", headers=_V2_HEADERS).text
        bank = client.get("/status", headers={"X-2Walks-UI": "v2:bank"}).text
        character = client.get("/status", headers=_V2_CH).text
    assert home.count('class="tab-badge"') == 1 and home.split('class="tab-badge"', 1)[1].startswith('>2<')
    # Счётчик — внутри вкладки «Персонаж», а не соседней.
    tab = home.split('class="tab" href="/character"', 1)[1].split('</a>', 1)[0]
    assert 'class="tab-badge"' in tab and 'нераспределённых очков навыков' in tab
    # Не внутри значка: у неактивной вкладки он приглушён фильтром.
    # Счётчик — после закрытия .tab-ico (внутри неё эмодзи-<span> или картинка-<img>).
    ico = re.search(r'<span class="tab-ico">(?:<img[^>]*>|<span[^>]*>.*?</span>)</span>', tab, re.S)
    assert ico and tab.index('class="tab-badge"') > ico.end() - 1
    assert 'tab-badge' not in bank and 'tab-badge' not in character
    from web.main import _V2_SCREENS
    with TestClient(app) as client:
        from web.main import _V2_OWNER_SCREENS
        for screen in _V2_SCREENS:
            # Экраны владельца без входа не отдаются (вместо них – главный).
            if screen != "home" and screen not in _V2_OWNER_SCREENS:
                text = client.get("/status", headers={"X-2Walks-UI": f"v2:{screen}"}).text
                assert 'tab-badge' not in text, screen
    state.char_level.up_skills = 0
    with TestClient(app) as client:
        assert 'tab-badge' not in client.get("/status", headers=_V2_HEADERS).text


def test_v2_links_to_character_screen():
    state = _state_for_character()
    state.push_session_event('level_up', level=4, up_skills=2)
    _setup_state(state)
    with TestClient(app) as client:
        home = client.get("/status", headers=_V2_HEADERS).text
    assert '<a class="chip" href="/character">' in home
    assert '<a href="/character" class="btn"><span aria-hidden="true">🎯</span> Распределить очки</a>' in home
    with TestClient(app) as client:
        character = client.get("/status", headers=_V2_CH).text
    assert 'Распределить очки' not in character           # на самом экране кнопка не нужна
    assert '/#skills' not in home and '/#bonuses' not in home


def test_v2_templates_have_no_links_to_replaced_old_sections():
    """Экраны, которые уже есть в новом интерфейсе, не должны вести в старый."""
    folder = Path(__file__).resolve().parent.parent / "web" / "templates" / "v2"
    for path in folder.glob("*.html"):
        text = path.read_text(encoding="utf-8")
        for anchor in ("/#skills", "/#bonuses", "/#forge", "/#bank", "/#inventory", "/#equipment", "/#gym"):
            assert anchor not in text, (path.name, anchor)


def test_v2_character_title_badge_and_progress():
    state = _state_for_character()
    block = _ch_block(_ch_body(state), "ch-level")
    assert 'ch-title' not in block
    assert re.search(r'<progress class="bar bar-yellow" value="(\d+\.\d\d)"', block)
    state.title = "Marathoner"
    assert 'class="title-badge ch-title"' in _ch_block(_ch_body(state), "ch-level")


def test_v2_character_record_not_below_current_streak():
    """Рекорд обновляется на смене дня, серия на экране включает сегодняшний."""
    state = _state_for_character()
    state.steps.daily_bonus = 14
    state.steps.daily_streak_record = 14
    state.steps.today = 12_000
    block = _ch_block(_ch_body(state), "ch-streak")
    assert '<span class="ch-total">15 дн.</span>' in block and 'Рекорд: 15 дн.' in block


def test_v2_character_zero_state_and_broken_equipment():
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    body = _ch_body(state)
    steps = _ch_block(body, "ch-steps")
    assert ('Всего бонусов', '+0%', '+0') in _ch_rows(steps) and steps.count('ch-row-zero') == 5
    assert 'Уровень 0</h2>' in body and 'До 1-го уровня' in body
    assert 'Сейчас серия даёт +0% и +0.' in _ch_block(body, "ch-streak")
    # Сломанный предмет бонуса не даёт — в таблице ноль, итог без него.
    state = _state_for_character()
    state.equipment.neck['quality'] = [0]
    energy = _ch_block(_ch_body(state), "ch-energy")
    assert ("Экипировка", "", "+0") in _ch_rows(energy) and '<span class="ch-total">64</span>' in energy


def test_v2_character_steps_to_next_level_account_for_inspiration():
    """С «Обучением» шаг даёт больше опыта — шагов до уровня нужно меньше."""
    import math
    from level import CharLevel
    state = _state_for_character()
    state.gym.inspiration = 20
    xp_left = CharLevel.LEVEL_THRESHOLDS[state.char_level.level] - state.steps.total_used
    block = _ch_block(_ch_body(state), "ch-level")
    assert f'<b>{math.ceil(xp_left / 1.2):,}</b> шагов'.replace(",", " ") in block


def test_v2_character_negative_points_are_treated_as_none():
    state = _state_for_character()
    state.char_level.up_skills = -1
    body = _ch_body(state)
    assert 'доступно: 0' in body and 'hx-post="/web/level/allocate"' not in body and 'ch-points-ready' not in body


# ----- 4.69.2.9: экран «Достижения» нового интерфейса -----

_V2_TR = {"X-2Walks-UI": "v2:triumphs"}


def _state_for_triumphs():
    """Marathoner: взято 3 ступени из 5, две из них не собраны; Wayfarer — одна,
    собрана; один закреплён."""
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.steps.total_used = 1_204_000
    state.steps.total_walked = 150_000
    state.triumphs = {
        'marathoner': {'tier': 3, 'count': 0, 'unlocked_at': 1.0},
        'wayfarer': {'tier': 1, 'count': 0, 'unlocked_at': 1.0},
        '__synth_done__': {'done': True},
    }
    state.unclaimed_unlocks = [
        {'triumph_id': 'marathoner', 'tier': 2, 'unlocked_ts': 10.0, 'kind': 'triumph'},
        {'triumph_id': 'marathoner', 'tier': 3, 'unlocked_ts': 20.0, 'kind': 'triumph'},
    ]
    state.pinned_triumphs = ['wayfarer']
    return state


def _tr_body(state, headers=None):
    _setup_state(state)
    with TestClient(app) as client:
        return client.get("/status", headers=headers or _V2_TR).text


def _tr_pane(body, name):
    rest = body.split(f'data-tr-pane="{name}"', 1)[1]
    return rest.split('data-tr-pane="', 1)[0] if 'data-tr-pane="' in rest else rest.split('class="tr-backfill"', 1)[0]


def test_v2_triumphs_screen_renders_and_tab_is_active():
    from triumphs_data import TRIUMPHS
    _setup_state(_state_for_triumphs())
    with TestClient(app) as client:
        response = client.get("/triumphs")
        home = client.get("/").text
    assert response.status_code == 200
    body = response.text
    assert '<h1 class="screen-title">Достижения</h1>' in body
    assert '"X-2Walks-UI": "v2:triumphs"' in body.split("<body", 1)[1].split(">", 1)[0]
    assert 'class="tab is-active" href="/triumphs" aria-current="page"' in body
    assert body.count('aria-current="page"') == 1
    assert 'class="tab" href="/triumphs"' in home
    assert re.findall(r'data-tr-tab="(\w+)"', body) == ['all', 'unclaimed', 'seals']
    assert re.findall(r'data-tr-pane="(\w+)"', body) == ['all', 'unclaimed', 'seals']
    # На вкладке «Все» — каждое достижение каталога, по одному разу.
    assert _tr_pane(body, "all").count('<li class="tr-row') == len(TRIUMPHS)
    assert 'class="tiles"' not in body and 'id="stats"' not in body


def test_v2_triumphs_summary_counts_claimed_tiers_and_score():
    from triumphs import total_score
    state = _state_for_triumphs()
    body = _tr_body(state)
    summary = body.split('id="tr-summary"', 1)[1].split('</section>', 1)[0]
    # Собрано: Marathoner 1 (3 взято − 2 не собрано) + Wayfarer 1 = 2 ступени → 20 очков.
    assert total_score(state) == 20 and 'Очки: 20</h2>' in summary
    assert 'Собрано ступеней: <b>2</b> из <b>' in summary and 'Не собрано: <b>2</b>' in summary
    assert 'hx-post="/web/triumphs/claim_all"' in summary
    assert 'hx-confirm="Собрать все награды сразу – 2? Отменить нельзя."' in summary
    assert '>Собрать все · 2<' in summary


def test_v2_triumphs_row_shows_tier_dots_and_progress():
    body = _tr_body(_state_for_triumphs())
    row = _tr_pane(body, "all").split('<span class="tr-name">Marathoner</span>', 1)[1].split('</li>', 1)[0]
    # 5 ступеней: одна собрана, две взяты и ждут сбора, две впереди.
    assert re.findall(r'tr-dot tr-dot-(\w+)', row) == ['done', 'pending', 'pending', 'todo', 'todo']
    assert 'aria-label="Ступень 3 из 5"' in row
    assert '1 204 000 / 5 000 000' in row
    assert re.search(r'<progress class="bar bar-blue" value="5\.10"', row)      # (1 204 000 − 1M) / 4M


def test_v2_triumphs_claim_takes_one_tier_at_a_time():
    """Решение владельца: собирать по одной ступени."""
    state = _state_for_triumphs()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_TR).text
        row = _tr_pane(body, "all").split('<span class="tr-name">Marathoner</span>', 1)[1].split('</li>', 1)[0]
        assert 'hx-post="/web/triumphs/claim"' in row and 'name="kind" value="triumph"' in row
        assert '>Собрать ступень 2 · ещё 1<' in row and 'hx-confirm' not in row
        body = client.post("/web/triumphs/claim", data={"triumph_id": "marathoner", "kind": "triumph"},
                           headers=_V2_TR).text
        assert len(state.unclaimed_unlocks) == 1 and state.unclaimed_unlocks[0]['tier'] == 3
        row = _tr_pane(body, "all").split('<span class="tr-name">Marathoner</span>', 1)[1].split('</li>', 1)[0]
        assert '>Собрать ступень 3<' in row and 'data-tr-tabs' in body and 'class="tiles"' not in body
        body = client.post("/web/triumphs/claim", data={"triumph_id": "marathoner", "kind": "triumph"},
                           headers=_V2_TR).text
    assert state.unclaimed_unlocks == []
    assert 'hx-post="/web/triumphs/claim"' not in body and 'hx-post="/web/triumphs/claim_all"' not in body
    assert 'Всё собрано.' in _tr_pane(body, "unclaimed")


def test_v2_triumphs_unclaimed_pane_lists_only_rows_with_rewards():
    body = _tr_body(_state_for_triumphs())
    pane = _tr_pane(body, "unclaimed")
    assert pane.count('<li class="tr-row') == 1 and 'Marathoner' in pane and 'Wayfarer' not in pane
    assert '>Несобранные 2<' in body
    category = _tr_pane(body, "all").split('<span class="vac-title">Шаги</span>', 1)[1].split('</summary>', 1)[0]
    assert 'собрать 2' in category and 'ступеней: 2 из 10' in category


def test_v2_triumphs_claim_all_requires_confirm_and_collects_everything():
    state = _state_for_triumphs()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/triumphs/claim_all", headers=_V2_TR).text
    assert state.unclaimed_unlocks == [] and 'Очки: 40</h2>' in body
    assert 'data-tr-tabs' in body and '>Несобранные<' in body


def test_v2_triumphs_pin_unpin_and_cap():
    state = _state_for_triumphs()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_TR).text
        pinned = body.split('id="tr-pinned"', 1)[1].split('</section>', 1)[0]
        assert 'Wayfarer' in pinned and '1 из 3' in pinned and 'hx-post' not in pinned
        way = _tr_pane(body, "all").split('<span class="tr-name">Wayfarer</span>', 1)[1].split('</li>', 1)[0]
        assert 'tr-pin is-on' in way and 'Закреплено' in way
        client.post("/web/triumphs/pin", data={"triumph_id": "marathoner"}, headers=_V2_TR)
        assert state.pinned_triumphs == ['wayfarer', 'marathoner']
        state.pinned_triumphs = ['wayfarer', 'marathoner', 'stamina']
        body = client.get("/status", headers=_V2_TR).text
        other = _tr_pane(body, "all").split('<span class="tr-name">Adventurer</span>', 1)[1].split('</li>', 1)[0]
        assert 'disabled' in other and 'сначала открепи одно' in other        # лимит три
        body = client.post("/web/triumphs/pin", data={"triumph_id": "wayfarer"}, headers=_V2_TR).text
    assert 'wayfarer' not in state.pinned_triumphs and 'data-tr-tabs' in body


def test_v2_triumphs_without_pins_has_no_pinned_block():
    state = _state_for_triumphs()
    state.pinned_triumphs = []
    assert 'id="tr-pinned"' not in _tr_body(state)


def test_v2_triumphs_seals_pane_and_title_toggle():
    from triumphs_data import SEALS, TRIUMPHS
    state = _state_for_triumphs()
    # Категория «Шаги» пройдена до конца → печать Marathoner доступна.
    for tid in ('marathoner', 'wayfarer'):
        state.triumphs[tid] = {'tier': len(TRIUMPHS[tid]['tiers']), 'count': 0, 'unlocked_at': 1.0}
    state.unclaimed_unlocks = [{'triumph_id': 'steps', 'tier': 1, 'unlocked_ts': 5.0, 'kind': 'seal'}]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_TR).text
        pane = _tr_pane(body, "seals")
        assert pane.count('<li class="tr-seal') == len(SEALS)
        assert pane.count('tr-seal-locked') == len(SEALS) - 1
        assert f'>Печати 1/{len(SEALS)}<' in body
        steps = pane.split('Marathoner', 1)[1].split('</li>', 1)[0]
        assert 'получена' in steps and 'name="cat_key" value="steps"' in steps and '>Надеть<' in steps
        assert 'name="kind" value="seal"' in steps and '>Собрать<' in steps
        locked = pane.split('Globetrotter', 1)[1].split('</li>', 1)[0]
        assert 'пройдено до конца: 0 из' in locked and 'hx-post' not in locked
        body = client.post("/web/triumphs/seal_toggle", data={"cat_key": "steps"}, headers=_V2_TR).text
        assert state.title == 'Marathoner'
        assert '<span class="tr-worn">надет</span>' in body and '>Снять<' in body
        assert 'class="title-badge ch-title"' in body.split('id="tr-summary"', 1)[1].split('</section>', 1)[0]
        client.post("/web/triumphs/seal_toggle", data={"cat_key": "steps"}, headers=_V2_TR)
    assert state.title is None


def test_v2_triumphs_backfill_button_has_confirm():
    body = _tr_body(_state_for_triumphs())
    form = body.split('hx-post="/web/triumphs/backfill_sheets"', 1)[1].split('</form>', 1)[0]
    assert 'hx-confirm="Пересчитать счётчики достижений по истории событий из облака?' in form


def test_v2_triumphs_error_is_visible_on_screen():
    _setup_state(_state_for_triumphs())
    with TestClient(app) as client:
        body = client.post("/web/triumphs/pin", data={"triumph_id": "no_such_triumph"}, headers=_V2_TR).text
    assert 'class="note note-error"' in body and 'data-tr-tabs' in body


def test_v2_home_unclaimed_banner_links_to_screen_instead_of_collecting():
    """Решение владельца: сначала посмотреть, потом собрать."""
    _setup_state(_state_for_triumphs())
    with TestClient(app) as client:
        home = client.get("/status", headers=_V2_HEADERS).text
    banner = home.split('id="triumphs-unclaimed"', 1)[1].split('</section>', 1)[0]
    assert '<a href="/triumphs#unclaimed" class="btn">Посмотреть и собрать</a>' in banner
    assert banner.count('href="/triumphs#unclaimed"') == 1
    # Описание стоит справа от медали, в одном столбце с названием и ступенью.
    text = banner.split('class="note-award-text"', 1)[1].split('<div class="btn-row">', 1)[0]
    assert 'note-award-name' in text and 'class="note-desc"' in text
    assert 'claim_all' not in banner
    assert 'Достижение выполнено' in banner
    assert '<span class="note-award-name">Marathoner</span>' in banner and '<small>ступени <b>2–3</b> из <b>5</b></small>' in banner
    assert 'class="tr-medal tr-medal-' in banner            # медаль раздела


def test_v2_no_links_to_old_interface_sections_remain():
    """Все экраны есть в новом интерфейсе — в старый не ведёт ни одна ссылка
    (кроме явной «старый интерфейс» в подвале)."""
    folder = Path(__file__).resolve().parent.parent / "web" / "templates" / "v2"
    for path in folder.glob("*.html"):
        assert 'href="/#' not in path.read_text(encoding="utf-8"), path.name


# ----- ревью 04.12.2026: «Достижения», недостающие случаи -----

def test_v2_triumphs_unclaimed_pane_shows_waiting_seal_and_seal_claim_works():
    """Ждёт сбора только печать — «Несобранные» не пустые: печать там же, со
    своей кнопкой; сбор печати (kind=seal) работает с экрана."""
    from triumphs_data import TRIUMPHS
    state = _state_for_triumphs()
    for tid in ('marathoner', 'wayfarer'):
        state.triumphs[tid] = {'tier': len(TRIUMPHS[tid]['tiers']), 'count': 0, 'unlocked_at': 1.0}
    state.unclaimed_unlocks = [{'triumph_id': 'steps', 'tier': 1, 'unlocked_ts': 5.0, 'kind': 'seal'}]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_TR).text
        pane = _tr_pane(body, "unclaimed")
        assert 'Всё собрано' not in pane and 'Marathoner' in pane and 'name="kind" value="seal"' in pane
        assert '<li class="tr-row' not in pane                                   # строк достижений нет
        body = client.post("/web/triumphs/claim", data={"triumph_id": "steps", "kind": "seal"},
                           headers=_V2_TR).text
    assert state.unclaimed_unlocks == [] and 'data-tr-tabs' in body
    assert 'Всё собрано.' in _tr_pane(body, "unclaimed") and 'name="kind" value="seal"' not in body
    # Строка на вкладке «Все»: пройдено до конца — «все ступени», зелёная полоса.
    row = _tr_pane(body, "all").split('<span class="tr-name">Marathoner</span>', 1)[1].split('</li>', 1)[0]
    assert 'все ступени' in row and 'bar-green' in row


def test_v2_triumphs_pinned_dots_count_all_unclaimed_tiers():
    state = _state_for_triumphs()
    state.pinned_triumphs = ['marathoner']
    body = _tr_body(state)
    pinned = body.split('id="tr-pinned"', 1)[1].split('</section>', 1)[0]
    assert re.findall(r'tr-dot tr-dot-(\w+)', pinned) == ['done', 'pending', 'pending', 'todo', 'todo']
    assert 'собрать 2' in pinned


def test_v2_triumph_number_rounds_floats_down():
    from web.main import _v2_triumph_number
    assert _v2_triumph_number(23.96) == "23.9" and _v2_triumph_number(99.97) == "99.9"
    assert _v2_triumph_number(1204000) == "1 204 000" and _v2_triumph_number(24.0) == "24"


def test_v2_triumphs_new_game_empty_state():
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    body = _tr_body(state)
    summary = body.split('id="tr-summary"', 1)[1].split('</section>', 1)[0]
    assert 'Очки: 0</h2>' in summary and 'Собрано ступеней: <b>0</b>' in summary
    assert 'claim_all' not in body and 'id="tr-pinned"' not in body and '>Печати 0/7<' in body
    assert 'Всё собрано.' in _tr_pane(body, "unclaimed")


def test_v2_home_unclaimed_banner_dismiss_keeps_home_screen():
    state = _state_for_triumphs()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/triumphs/dismiss_unclaimed", headers=_V2_HEADERS).text
    assert 'id="triumphs-unclaimed"' not in body and 'class="tiles"' in body
    assert len(state.unclaimed_unlocks) == 2                     # скрыли плашку, но ничего не собрали


def test_v2_triumphs_claim_buttons_have_shadow():
    state = _state_for_triumphs()
    body = _tr_body(state)
    assert '>Собрать все · 2<' in body and 'class="btn btn-wide tr-claim"' in body
    assert 'class="btn btn-small tr-claim">Собрать ступень' in body
    css = (Path(__file__).resolve().parent.parent / "web" / "static" / "v2" / "app.css").read_text(encoding="utf-8")
    rule = css.split('\n.tr-claim {', 1)[1].split('}', 1)[0]
    assert 'box-shadow: 0 3px 0 #1262b8, 0 6px 14px' in rule


def test_pages_disable_phone_number_detection():
    """Safari на iPhone подчёркивал длинные числа как телефоны («2 861 233 /
    5 000 000») — отключено на всех страницах обоих интерфейсов."""
    _setup_state(_state_for_triumphs())
    with TestClient(app) as client:
        for url in ("/", "/triumphs", "/character", "/"):
            head = client.get(url).text.split("</head>", 1)[0]
            assert '<meta name="format-detection" content="telephone=no, date=no, address=no, email=no">' in head, url


def test_v2_triumphs_collect_badge_has_shadow():
    css = (Path(__file__).resolve().parent.parent / "web" / "static" / "v2" / "app.css").read_text(encoding="utf-8")
    rule = css.split('\n.tr-cat-count {', 1)[1].split('}', 1)[0]
    assert 'box-shadow: 0 2px 0 #1f8f1f' in rule


def test_v2_equipment_optimize_preview_includes_better_backpack():
    state = _state_for_equipment()
    state.equipment.back = _inv_item('backpack', 'c-grade', 'backpack_capacity', 2)
    state.inventory.append(_inv_item('backpack', 'a-grade', 'backpack_capacity', 6))
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/loadout/preview", data={"characteristic": "stamina"}, headers=_V2_EQ).text
        preview = body.split('id="eq-preview"', 1)[1].split('</section>', 1)[0]
        assert '<span class="eq-change-slot">Спина</span>' in preview and '+6 слотов' in preview
        client.post("/web/loadout/optimize", data={"characteristic": "stamina"}, headers=_V2_EQ)
    assert state.equipment.back['grade'] == ['a-grade']


# ----- 4.69.3: новый интерфейс по умолчанию, старый — /classic -----

def test_root_is_new_interface_and_classic_is_old():
    _setup_state()
    with TestClient(app) as client:
        new = client.get("/")
        old = client.get("/classic")
    assert new.status_code == 200 and old.status_code == 200
    assert 'class="tiles"' in new.text and '"X-2Walks-UI": "v2"' in new.text
    assert '<section id="stats">' in old.text and 'class="tiles"' not in old.text
    # 0.3.0l (решение владельца): из нового интерфейса ссылки на старый нет –
    # он остаётся по прямому адресу; обратная ссылка в подвале старого на месте.
    assert 'href="/classic"' not in new.text and '>старый интерфейс<' not in new.text
    assert 'class="footnote"' in new.text
    assert '<a href="/">новый интерфейс</a>' in old.text


def test_every_screen_has_short_address():
    from web.main import _V2_SCREENS
    _setup_state()
    with TestClient(app) as client:
        from web.main import _V2_OWNER_SCREENS
        for screen, meta in _V2_SCREENS.items():
            if screen == "home":
                continue
            if screen in _V2_OWNER_SCREENS:
                # Экран владельца: без входа (как в этих тестах) – «нет такой страницы».
                assert client.get(f"/{screen}").status_code == 404, screen
                continue
            response = client.get(f"/{screen}")
            assert response.status_code == 200, screen
            assert f'<h1 class="screen-title">{meta["title"]}</h1>' in response.text, screen
            assert f'"X-2Walks-UI": "v2:{screen}"' in response.text, screen


def test_old_v2_addresses_redirect_to_new_ones():
    """Старые закладки и ярлык на телефоне продолжают работать."""
    _setup_state()
    with TestClient(app) as client:
        home = client.get("/v2", follow_redirects=False)
        bank = client.get("/v2/bank", follow_redirects=False)
        unknown = client.get("/v2/nope", follow_redirects=False)
        followed = client.get("/v2/gym")
    assert home.status_code == 302 and home.headers["location"] == "/"
    assert bank.status_code == 302 and bank.headers["location"] == "/bank"
    assert unknown.status_code == 404
    assert followed.status_code == 200 and '<h1 class="screen-title">Спортзал</h1>' in followed.text


def test_screen_routes_do_not_shadow_other_top_level_routes():
    _setup_state()
    with TestClient(app) as client:
        assert client.get("/healthz").json()["status"] == "ok"
        assert client.get("/status").status_code == 200
        assert client.get("/no-such-page").status_code == 404


def test_new_interface_links_use_short_addresses():
    """В шаблонах нового интерфейса не осталось ссылок на /v2."""
    import re as _re
    folder = Path(__file__).resolve().parent.parent / "web" / "templates" / "v2"
    for path in folder.glob("*.html"):
        text = path.read_text(encoding="utf-8")
        assert not _re.search(r'href="/v2(/|")', text), path.name
    _setup_state()
    with TestClient(app) as client:
        home = client.get("/status", headers=_V2_HEADERS).text
        bank = client.get("/status", headers={"X-2Walks-UI": "v2:bank"}).text
    assert 'class="tile tile-bank" href="/bank"' in home and 'class="tab is-active" href="/"' in home
    assert '<a class="back" href="/"' in bank


def test_classic_keeps_inventory_sort():
    _setup_state()
    with TestClient(app) as client:
        body = client.get("/classic?sort=grade").text
    assert 'hx-get="/reload?sort=grade"' in body or 'sort=grade' in body
    _setup_state(_state_for_inventory())          # форма сортировки — когда есть предметы
    with TestClient(app) as client:
        fragment = client.get("/status").text
    assert '<form method="get" action="/classic"' in fragment


def test_screen_keys_do_not_clash_with_top_level_routes():
    """Маршрут экрана `/<ключ>` регистрируется раньше `/status`, `/reload` и
    прочих — ключ, совпавший с ними, молча перехватил бы чужой адрес."""
    from web.main import _V2_SCREENS
    reserved = {"status", "reload", "classic", "healthz", "static", "web", "api", "v2"}
    assert not reserved & set(_V2_SCREENS)


# ----- 6.10: не больше 20 000 шагов за один ввод (веб и API) -----

def test_web_steps_rejects_more_than_20k_per_update():
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.steps.today = 3000
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/steps", data={"steps": 25000}, headers=_V2_HEADERS).text.replace('\u00a0', ' ')
        assert state.steps.today == 3000
        assert 'За один раз можно добавить не больше 20 000 шагов.' in body
        assert 'Сейчас 3 000 – введи сначала не больше 23 000' in body and 'class="err"' in body
        client.post("/web/steps", data={"steps": 23000}, headers=_V2_HEADERS)
        assert state.steps.today == 23000
        client.post("/web/steps", data={"steps": 25000}, headers=_V2_HEADERS)
    assert state.steps.today == 25000


def test_api_steps_rejects_more_than_20k_per_update():
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/steps", json={"steps": 100000})
    assert response.status_code == 422
    data = response.json()
    assert data["applied"] is False and 'не больше 20 000' in data["error"].replace('\u00a0', ' ')
    assert state.steps.today == 0


def test_old_interface_shows_step_limit_error():
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/steps", data={"steps": 1000000}).text.replace('\u00a0', ' ')
    assert 'не больше 20 000 шагов' in body and state.steps.today == 0


def test_web_steps_limit_counts_from_value_entered_elsewhere(monkeypatch):
    """Шаги, введённые с другого устройства (уже в steps_log), учитываются:
    +10 000 к чужим 15 000 проходят, хотя этот процесс видел только 3 000."""
    import google_sheets_db
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.steps.today = 3000
    _setup_state(state)
    monkeypatch.setattr(google_sheets_db.StepsLogRepo, 'for_day',
                        lambda self, day: [{'ts': 1.0, 'steps': 15000, 'source': 'manual'}])
    with TestClient(app) as client:
        body = client.post("/web/steps", data={"steps": 25000}, headers=_V2_HEADERS).text
    assert state.steps.today == 25000 and 'не больше' not in body


def test_cli_steps_limit_counts_from_value_entered_elsewhere(monkeypatch):
    import google_sheets_db
    from functions import steps_today_set
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    monkeypatch.setattr(google_sheets_db.StepsLogRepo, 'for_day',
                        lambda self, day: [{'ts': 1.0, 'steps': 18000, 'source': 'web'}])
    steps_today_set(30000, state)                       # +12 000 к 18 000 с телефона
    assert state.steps.today == 30000


# ----- 6.19: сбор печати по одной в старом интерфейсе -----

def test_old_interface_seal_claim_button():
    from triumphs_data import TRIUMPHS
    state = _state_for_triumphs()
    for tid in ('marathoner', 'wayfarer'):
        state.triumphs[tid] = {'tier': len(TRIUMPHS[tid]['tiers']), 'count': 0, 'unlocked_at': 1.0}
    state.unclaimed_unlocks = [{'triumph_id': 'steps', 'tier': 1, 'unlocked_ts': 5.0, 'kind': 'seal'}]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status").text
        assert 'name="kind" value="seal"' in body and '🎁 Собрать' in body
        body = client.post("/web/triumphs/claim", data={"triumph_id": "steps", "kind": "seal"}).text
    assert state.unclaimed_unlocks == [] and 'name="kind" value="seal"' not in body


# ----- 6.11 / 6.12: банк -----

def test_bank_free_loan_room_counts_cents_everywhere():
    """Долг 50.14 при лимите 100: доступно 49 — в старом интерфейсе, в проверке
    сервера и в CLI-расчёте; 49 проходит."""
    from bank import can_take_loan, free_loan_room
    from web.main import _build_bank_view, _validate_and_apply_bank_op
    state = _state_for_bank(money=0.0, loan_capacity=1)
    state.bank.loan_amount = 50.14
    state.bank.loan_last_interest_ts = time.time()
    assert free_loan_room(state) == 49 and _build_bank_view(state)['loan_available'] == 49
    _setup_state(state)
    assert 'доступно: 49 $' in _validate_and_apply_bank_op(state, 'take_loan', 50)
    assert _validate_and_apply_bank_op(state, 'take_loan', 49) is None
    assert free_loan_room(state) == 0 and not can_take_loan(state)       # 99.14: целого $ не осталось


def test_bank_repay_closes_loan_when_less_than_a_cent_left():
    """Долг за время ввода перешёл через целое (201.0001): «Погасить 201»
    закрывает кредит, списав точную сумму, — микро-долга не остаётся."""
    from bank import _repay_loan
    state = _state_for_bank(money=500.0)
    state.bank.loan_amount = 201.0001
    state.bank.loan_last_interest_ts = time.time()
    assert _repay_loan(state, 201)
    assert state.bank.loan_amount == 0.0 and state.bank.loan_last_interest_ts is None
    assert abs(state.money - (500.0 - 201.0001)) < 1e-6
    # В кошельке ровно 201 — доли цента прощаются, а не отказ.
    state.money, state.bank.loan_amount = 201.0, 201.004
    state.bank.loan_last_interest_ts = time.time()
    assert _repay_loan(state, 201) and state.bank.loan_amount == 0.0 and state.money == 0.0
    # Остаток от цента и больше — обычный частичный платёж.
    state.money, state.bank.loan_amount = 500.0, 201.5
    state.bank.loan_last_interest_ts = time.time()
    assert _repay_loan(state, 201) and abs(state.bank.loan_amount - 0.5) < 1e-6


def test_bank_repay_all_reports_shortfall():
    from web.main import _validate_and_apply_bank_op
    state = _state_for_bank(money=100.0)
    state.bank.loan_amount = 150.25
    state.bank.loan_last_interest_ts = time.time()
    _setup_state(state)
    err = _validate_and_apply_bank_op(state, 'repay_all')
    assert err.startswith('Не хватает денег: долг 150.2') and 'в кошельке 100.00 $' in err
    assert state.bank.loan_amount > 150


# ----- 6.9: время в POST /api/steps -----

@pytest.mark.parametrize("bad_ts", [
    time.time() * 1000,                    # миллисекунды — «год 58375»
    time.time() + 3600,                    # час в будущем
    time.time() - 2 * 86400,               # позавчера
])
def test_api_steps_rejects_bad_ts(bad_ts):
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/steps", json={"steps": 5000, "ts": bad_ts})
    assert response.status_code == 422
    assert state.steps.today == 0


def test_api_steps_accepts_ts_from_today():
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    _setup_state(state)
    with TestClient(app) as client:
        response = client.post("/api/steps", json={"steps": 5000, "ts": time.time() - 1})
    assert response.status_code == 200 and state.steps.today == 5000


# ----- 6.2: смена дня до сверки со steps_log -----

def test_reload_rolls_day_over_before_merging_today_steps(monkeypatch):
    """Облако застряло на вчерашней дате (вчера 6 000), сегодня уже введено
    12 000. Сегодняшние шаги не должны уйти во «вчера»: серия не растёт,
    вчера = 6 000, сегодня = 12 000."""
    from datetime import timedelta
    from google_sheets_db import GameStateRepo, StepsLogRepo
    today = datetime.now().date()
    yesterday = today - timedelta(days=1)
    stale = GameState.default_new_game()
    stale.date_last_enter = str(yesterday)
    stale.steps.today = 6000
    snapshot = stale.to_dict()
    monkeypatch.setattr(GameStateRepo, "load", lambda self: dict(snapshot))
    by_day = {str(today): [{'ts': 2.0, 'steps': 12000, 'source': 'web'}],
              str(yesterday): [{'ts': 1.0, 'steps': 6000, 'source': 'manual'}]}
    monkeypatch.setattr(StepsLogRepo, "for_day", lambda self, day, user_id=None: by_day.get(day, []))
    _setup_state()
    with TestClient(app) as client:
        client.get("/reload")
    s = game.state
    assert s.date_last_enter == str(today)
    assert s.steps.yesterday == 6000 and s.steps.today == 12000
    assert s.steps.daily_bonus == 0 and s.steps.daily_streak_record == 0


def test_web_steps_rollover_conflict_shows_stale_and_does_not_log(monkeypatch):
    """Облако недоступно для загрузки, смена дня локально, сохранение — STALE:
    шаги не пишутся, «Состояние обновлено извне» (API — 409)."""
    from datetime import timedelta
    import web.main as wm
    from google_sheets_db import GameStateRepo, StepsLogRepo
    appended = []
    monkeypatch.setattr(StepsLogRepo, "append", lambda self, **k: appended.append(k))
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date() - timedelta(days=1))
    _setup_state(state)
    monkeypatch.setattr(wm, "persist_state_to_cloud", lambda: "STALE")
    monkeypatch.setattr(wm, "try_reload_state", lambda: type("R", (), {"ok": False})())
    monkeypatch.setattr(GameStateRepo, "load", lambda self: state.to_dict())
    with TestClient(app) as client:
        body = client.post("/web/steps", data={"steps": 5000}, headers=_V2_HEADERS).text
        assert appended == [] and 'window.location.reload' in body
        state.date_last_enter = str(datetime.now().date() - timedelta(days=1))   # снова вчера
        api = client.post("/api/steps", json={"steps": 5000})
    assert appended == [] and api.status_code == 409


def test_web_steps_on_new_day_takes_cloud_state_first(monkeypatch):
    """В облаке день уже сменён другим процессом (сегодня 3 000 с телефона):
    ввод шагов в устаревшей памяти сначала берёт облако — смена дня не
    повторяется, «new_day» второй раз не пишется, шаги проходят."""
    from datetime import timedelta
    import history
    from google_sheets_db import GameStateRepo, StepsLogRepo
    events = []
    monkeypatch.setattr(history, "log_event", lambda t, **p: events.append(t))
    appended = []
    monkeypatch.setattr(StepsLogRepo, "append", lambda self, **k: appended.append(k))
    cloud = GameState.default_new_game()
    cloud.date_last_enter = str(datetime.now().date())
    cloud.steps.today = 3000
    snapshot = cloud.to_dict()
    monkeypatch.setattr(GameStateRepo, "load", lambda self: dict(snapshot))
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date() - timedelta(days=1))
    _setup_state(state)
    with TestClient(app) as client:
        client.post("/web/steps", data={"steps": 8000}, headers=_V2_HEADERS)
    assert game.state.steps.today == 8000 and len(appended) == 1
    assert 'new_day' not in events


# ----- Плашка «Нашли»: цена с навыком «Торговец» (0.2.9) -----

@pytest.mark.parametrize("headers", [{}, _V2_HEADERS])
def test_adventure_done_drop_price_includes_trader(headers):
    """Базовая цена 64 $, «Торговец» 6 → в плашке и в подтверждении продажи
    67.84 $ (продажа и так шла по этой цене)."""
    state = _state_for_adventure()
    state.gym.trader = 6
    item = {
        'item_name': ['helmet'], 'item_type': ['helmet'], 'grade': ['a-grade'],
        'characteristic': ['stamina'], 'bonus': [8], 'quality': [80.0], 'price': [64],
    }
    state.inventory = [item]
    state.push_session_event(
        'adventure_done', name='walk_easy',
        drop={'disposition': 'inventory', 'item_type': 'helmet', 'grade': 'a-grade',
              'characteristic': 'stamina', 'bonus': 8, 'quality': 80.0, 'price': 64},
        drop_ref=item)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=headers).text
    assert '67.84 $' in body and 'Продать за 67.84 $?' in body
    assert '· 64 $' not in body
    assert state.session_events[0]['drop']['price'] == 64          # снапшот события не тронут


def test_adventure_done_force_sold_price_not_doubled():
    """Авто-продажа уже записала цену с «Торговцем» — плашка не умножает второй раз."""
    state = _state_for_adventure()
    state.gym.trader = 6
    state.push_session_event(
        'adventure_done', name='walk_easy',
        drop={'disposition': 'sold', 'item_type': 'helmet', 'grade': 'a-grade',
              'characteristic': 'stamina', 'bonus': 8, 'quality': 80.0, 'price': 67.84},
        drop_ref=None)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    assert '67.84 $' in body and '71.91' not in body


def test_web_steps_reload_conflict_after_day_change_is_reported(monkeypatch):
    """Загрузка сменила день, но сохранение упёрлось в повторный конфликт —
    шаги не пишутся, ответ — конфликт, а не успех."""
    from datetime import timedelta
    import web.main as wm
    from google_sheets_db import StepsLogRepo
    appended = []
    monkeypatch.setattr(StepsLogRepo, "append", lambda self, **k: appended.append(k))
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date() - timedelta(days=1))
    _setup_state(state)

    def failing_reload():
        game.state.date_last_enter = str(datetime.now().date())   # смена дня прошла в памяти
        return type("R", (), {"ok": False})()
    monkeypatch.setattr(wm, "try_reload_state", failing_reload)
    with TestClient(app) as client:
        api = client.post("/api/steps", json={"steps": 5000})
    assert api.status_code == 409 and appended == []


# ----- 6.14: еда из магазина (пустые grade / quality) не роняет интерфейсы -----

def _cheeseburger():
    """Ровно так, как его собирает Shop.shop_menu_food_and_water."""
    from shop import _empty_item
    cb = _empty_item()
    cb['item_name'].append('cheeseburger')
    cb['item_type'].append('food')
    cb['characteristic'].append('energy')
    cb['bonus'].append(5)
    cb['price'].append(2)
    return cb


@pytest.mark.parametrize("path,headers", [
    ("/status", {}), ("/status", _V2_HEADERS), ("/status", {"X-2Walks-UI": "v2:inventory"}),
    ("/status", {"X-2Walks-UI": "v2:forge"}), ("/status", {"X-2Walks-UI": "v2:equipment"}),
    ("/inventory", {}), ("/forge", {}), ("/classic", {}),
])
def test_food_in_inventory_does_not_break_web(path, headers):
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.gym.forge_steps_saving = 1           # Кузница открыта — раньше дашборд падал целиком
    state.inventory = [_cheeseburger(), _cheeseburger()]
    _setup_state(state)
    with TestClient(app) as client:
        response = client.get(path, headers=headers)
    assert response.status_code == 200


def test_food_in_inventory_cli_paths(capsys, monkeypatch):
    """CLI: просмотр, продажа, Кузница, сравнение состояний — без IndexError."""
    import forge
    import inventory
    from sync_diff import diff_states
    state = GameState.default_new_game()
    state.gym.forge_steps_saving = 1
    state.inventory = [_cheeseburger()]
    inventory.inventory_view(state)
    assert 'Food' in capsys.readouterr().out
    assert forge.find_craftable_groups(state) == []
    assert forge.repair_candidates(state) == []
    answers = iter(['1', '1'])
    monkeypatch.setattr('builtins.input', lambda *a: next(answers))
    monkeypatch.setattr(inventory, 'inventory_menu', lambda s: None)
    inventory.sold_item(state)
    assert state.inventory == [] and state.money == 2
    before = GameState.default_new_game().to_dict()
    after = GameState.default_new_game()
    after.inventory = [_cheeseburger()]
    diff_states(before, after.to_dict())
    # Отложенная находка-еда в подсказке выбора.
    state.pending_drop = _cheeseburger()
    state.inventory = [_cheeseburger()]
    monkeypatch.setattr('builtins.input', lambda *a: '0')
    inventory._pending_drop_prompt(state)
    # Продажа еды из подсказки — сообщение после продажи тоже не падает.
    monkeypatch.setattr('builtins.input', lambda *a: '1')
    inventory._pending_drop_prompt(state)
    assert 'Продан предмет: Food' in capsys.readouterr().out
    assert state.pending_drop is None


def test_bank_repay_all_forgives_less_than_a_cent():
    """Долг 100.004 (на экране 100.00), в кошельке 100.00 — «Погасить всё» закрывает кредит."""
    from web.main import _validate_and_apply_bank_op
    state = _state_for_bank(money=100.0)
    state.bank.loan_amount = 100.004
    state.bank.loan_last_interest_ts = time.time()
    _setup_state(state)
    assert _validate_and_apply_bank_op(state, 'repay_all') is None
    assert state.bank.loan_amount == 0.0 and state.money == 0.0


def test_v2_work_active_long_shift_hours_in_days():
    """«Время в смене» от суток — дни и часы с точным числом: 55 → «2д 7ч [55ч]»
    (и в окне подробностей смены)."""
    state = _state_for_work()
    state.work.active = True
    state.work.work_type = 'watchman'
    state.work.salary = 5.6
    state.work.hours = 55
    state.work.start = datetime.now()
    state.work.end = datetime.now() + timedelta(hours=55)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_WORK).text
    assert '<span>Время в смене</span><b>2д 7ч [55ч]</b>' in body
    assert '<strong>2д 7ч [55ч]</strong>' in body


def test_v2_asset_picks_svg_and_prefers_raster(tmp_path, monkeypatch):
    """0.2.9a: значки можно класть SVG; растр с тем же именем — в приоритете."""
    import web.main as wm
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    (tmp_path / "icon-steps.svg").write_text("<svg/>", encoding="utf-8")
    assert wm._v2_asset("icon-steps").startswith("/static/v2/img/icon-steps.svg?m=")
    (tmp_path / "icon-steps.png").write_bytes(b"x")
    assert wm._v2_asset("icon-steps").startswith("/static/v2/img/icon-steps.png?m=")


def test_v2_item_rows_use_item_pictures(tmp_path, monkeypatch):
    """0.2.9a: строки Инвентаря, слоты Экипировки и Кузница показывают картинку
    типа предмета (`item-<тип>`), а без файла — эмодзи."""
    import web.main as wm
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    state = _state_for_equipment()
    state.gym.forge_steps_saving = 1
    _setup_state(state)
    with TestClient(app) as client:
        inv = client.get("/status", headers=_V2_INV).text
        assert 'class="art-img"' not in inv and 'class="vac-art item-art"><span aria-hidden="true">' in inv
        (tmp_path / "item-helmet.svg").write_text("<svg/>", encoding="utf-8")
        (tmp_path / "item-ring.svg").write_text("<svg/>", encoding="utf-8")
        pages = {h["X-2Walks-UI"]: client.get("/status", headers=h).text
                 for h in (_V2_INV, _V2_EQ, {"X-2Walks-UI": "v2:forge"})}
    for name, body in pages.items():
        assert 'class="art-img"' in body and '/static/v2/img/item-' in body, name
    # Слот «Голова» берёт картинку шлема, «Ноги» (типа предметов нет) — эмодзи.
    eq = pages["v2:equipment"]
    assert '/static/v2/img/item-helmet.svg' in eq and '👖' in eq
    # Своя картинка слота без типов предметов: slot-legs.
    (tmp_path / "slot-legs.svg").write_text("<svg/>", encoding="utf-8")
    with TestClient(app) as client:
        eq = client.get("/status", headers=_V2_EQ).text
    assert '/static/v2/img/slot-legs.svg' in eq and '👖' not in eq


def test_v2_equipment_summary_uses_drawn_icons(tmp_path, monkeypatch):
    """0.2.9a: сводка Экипировки («Надето», бонусы) показывает нарисованные значки
    вместо эмодзи; без файла — эмодзи."""
    import web.main as wm
    state = _state_for_equipment()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_EQ).text
        assert 'class="mini-ico"' not in body and '<span>Надето <b>' in body   # у «Надето» значка нет
        monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
        for name in ("icon-steps", "icon-luck"):
            (tmp_path / f"{name}.svg").write_text("<svg/>", encoding="utf-8")
        body = client.get("/status", headers=_V2_EQ).text
    summary = body.split('class="eq-bonuses"', 1)[1].split('</div>', 1)[0]
    assert '/static/v2/img/icon-steps.svg' in summary and '/static/v2/img/icon-luck.svg' in summary
    assert '🏃' not in summary and '🍀' not in summary
    assert '⚡' in summary                                    # файла нет — эмодзи
    assert '🧥' not in body
    # Значок стоит в строке с подписью, а не отдельной строкой (общее `img {display:block}`).
    css = (Path(__file__).resolve().parent.parent / "web" / "static" / "v2" / "app.css").read_text(encoding="utf-8")
    assert 'display: inline-block' in css.split('\n.mini-ico {', 1)[1].split('}', 1)[0]


def test_v2_equipment_optimizer_marks_maxed_characteristic():
    """Кнопка характеристики, собранной на максимум, помечена `eq-opt-max` (тень)."""
    state = _state_for_equipment()
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_EQ).text
    buttons = re.findall(r'<button type="submit" class="btn btn-ghost btn-wide eq-opt-btn([^"]*)"[^>]*>(.*?)</button>', body, re.S)
    assert buttons
    for classes, inner in buttons:
        assert ('eq-opt-max' in classes) == ('✓ максимум' in inner)
    css = (Path(__file__).resolve().parent.parent / "web" / "static" / "v2" / "app.css").read_text(encoding="utf-8")
    assert 'box-shadow: 0 3px 0' in css.split('.btn.eq-opt-max:disabled {', 1)[1].split('}', 1)[0]


def test_v2_screen_header_resources_use_drawn_icons(tmp_path, monkeypatch):
    """0.2.9a: полоска ресурсов в шапке экранов — нарисованные значки вместо
    эмодзи (шаги, энергия, деньги); счётчик энергии сохраняет data-атрибуты."""
    import web.main as wm
    _setup_state(_state_for_work())
    with TestClient(app) as client:
        plain = client.get("/status", headers=_V2_WORK).text
        monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
        for name in ("icon-steps", "icon-energy", "icon-money"):
            (tmp_path / f"{name}.svg").write_text("<svg/>", encoding="utf-8")
        drawn = client.get("/status", headers=_V2_WORK).text
    bar = lambda body: body.split('class="resbar"', 1)[1].split('</div>', 1)[0]
    assert '🏃' in bar(plain) and '💰' in bar(plain) and 'mini-ico' not in bar(plain)
    for name in ("icon-steps", "icon-energy", "icon-money"):
        assert f'/static/v2/img/{name}.svg' in bar(drawn)
    assert '🏃' not in bar(drawn) and '🔋' not in bar(drawn) and '💰' not in bar(drawn)
    assert 'data-energy=' in bar(drawn) and 'data-energy-interval=' in bar(drawn)


def test_v2_medal_rim_thresholds():
    from web.main import _v2_medal_rim
    assert [_v2_medal_rim(c, 10) for c in (0, 1, 4, 5, 9, 10)] == \
        ['grey', 'bronze', 'bronze', 'silver', 'silver', 'gold']
    assert _v2_medal_rim(0, 0) == 'grey' and _v2_medal_rim(3, 0) == 'grey'


def test_v2_triumphs_categories_show_progress_medals(tmp_path, monkeypatch):
    """0.2.9a: у категории — медаль с ободом по прогрессу; без картинки — эмодзи."""
    import web.main as wm
    from triumphs_data import TRIUMPHS
    state = _state_for_triumphs()
    state.unclaimed_unlocks = []
    for tid, spec in TRIUMPHS.items():                     # категория «Шаги» закрыта полностью
        if spec.get('category') == 'steps':
            state.triumphs[tid] = {'tier': len(spec['tiers']), 'count': 0, 'unlocked_at': 1.0}
    _setup_state(state)
    with TestClient(app) as client:
        plain = client.get("/status", headers=_V2_TR).text
        assert 'class="tr-medal' not in plain and 'vac-art-gym' in plain
        monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
        (tmp_path / "cat-steps.svg").write_text("<svg/>", encoding="utf-8")
        (tmp_path / "cat-drops.svg").write_text("<svg/>", encoding="utf-8")
        body = client.get("/status", headers=_V2_TR).text
    steps = body.split('data-remember-id="steps"', 1)[1].split('</summary>', 1)[0]
    assert 'tr-medal tr-medal-gold' in steps and 'cat-steps.svg' in steps
    drops = body.split('data-remember-id="drops"', 1)[1].split('</summary>', 1)[0]
    assert 'tr-medal tr-medal-grey' in drops and 'cat-drops.svg' in drops
    gym = body.split('data-remember-id="gym"', 1)[1].split('</summary>', 1)[0]
    assert 'tr-medal' not in gym and 'vac-art-gym' in gym          # картинки нет — эмодзи
    # Таблица медалей покрывает все категории, у которых есть достижения.
    with_triumphs = {spec.get('category') for spec in TRIUMPHS.values()}
    assert with_triumphs <= set(wm._V2_TRIUMPH_MEDALS)


def test_v2_triumph_rows_show_description():
    """0.2.9a: под названием достижения — короткое описание, что оно считает."""
    body = _tr_body(_state_for_triumphs())
    row = _tr_pane(body, "all").split('<span class="tr-name">Wayfarer</span>', 1)[1].split('</li>', 1)[0]
    assert '<p class="tr-desc">Проходи шаги – считается всё, что введено с браслета</p>' in row
    assert body.count('class="tr-desc"') >= 61


def test_v2_triumphs_section_order_follows_catalog():
    """0.2.9a: достижения раздела идут в порядке каталога — части от простого к
    сложному, общие в конце (раньше экран сортировал по id)."""
    body = _tr_pane(_tr_body(_state_for_triumphs()), "all")
    def names(cat):
        block = body.split(f'data-remember-id="{cat}"', 1)[1].split('</details>', 1)[0]
        return re.findall(r'class="tr-name">([^<]*)<', block)
    assert names('work') == ['Сторож', 'Заводчанин', 'Курьер', 'Экспедитор', 'Hard Worker', 'Iron Worker']
    assert names('adventures')[-1] == 'Adventurer' and names('adventures')[0] == 'Stroller'
    assert names('drops') == ['C-Grade Collector', 'B-Grade Collector', 'A-Grade Collector',
                              'S-Grade Collector', 'S+ Grade Collector', 'Collector']
    assert names('energy') == ['Workhorse', 'Disciplined', 'Pathfinder', 'Endurance']


def test_v2_locked_walk_shows_its_picture_with_a_lock(tmp_path, monkeypatch):
    """0.3.0h: закрытая прогулка – картинка места (серой её делает CSS) и замок
    в углу, на карте и в списке; без картинки – прежний блок с одним замком."""
    import web.main as wm
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    _setup_state(state)
    hdr = {"X-2Walks-UI": "v2:adventure"}
    with TestClient(app) as client:
        bare = client.get("/status", headers=hdr).text
        assert 'class="map-lock"' not in bare and 'class="walk-lock"' not in bare
        monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
        # Без картинки – прежний замок ВНУТРИ квадрата, и на карте, и в списке.
        bare_node = bare.split('data-map-pick="walk_hard"', 1)[1].split('</button>', 1)[0]
        assert '🔒' in bare_node.split('class="map-dot"', 1)[1].split('map-label', 1)[0]
        assert '🔒' in bare.split('class="card walk-locked"')[1].split('class="vac-body"', 1)[0]
        (tmp_path / "adventure-walk_hard.webp").write_bytes(b"x")
        (tmp_path / "adventure-walk_easy.webp").write_bytes(b"x")      # открытая: картинка есть, замка нет
        (tmp_path / "adventure-walk_hard-wide.webp").write_bytes(b"x")
        body = client.get("/status", headers=hdr).text
    assert body.count('class="map-lock"') == 1 and body.count('class="walk-lock"') == 1
    open_node = body.split('data-map-pick="walk_easy"', 1)[1].split('</button>', 1)[0]
    assert 'adventure-walk_easy.webp' in open_node and 'map-lock' not in open_node
    # У закрытой прогулки с обложкой счётчика прохождений на обложке нет.
    locked_pane = body.split('data-map-pane="walk_hard"', 1)[1].split('data-map-pane=', 1)[0]
    assert 'adventure-walk_hard-wide.webp' in locked_pane and 'adv-done' not in locked_pane
    node = body.split('data-map-pick="walk_hard"', 1)[1].split('</button>', 1)[0]
    assert 'adventure-walk_hard.webp' in node and 'class="map-lock"' in node
    row = body.split('class="card walk-locked"')[2]                # район, затем лес
    assert 'adventure-walk_hard.webp' in row.split('</div>', 1)[0]
    from pathlib import Path
    css = (Path(wm.__file__).parent / "static" / "v2" / "app.css").read_text(encoding="utf-8")
    assert '.map-node.is-locked .map-dot img, .walk-locked .vac-art img { filter: grayscale(1)' in css


def test_v2_walk_window_shows_item_type_chances(tmp_path, monkeypatch):
    """0.3.0h: в окне прогулки – строка «Какой предмет выпадет»: шесть типов с
    шансом из `drop.type_probabilities`; рамка – у единственного лидера."""
    import re
    import drop
    import web.main as wm
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    _setup_state(state)
    hdr = {"X-2Walks-UI": "v2:adventure"}
    with TestClient(app) as client:
        body = client.get("/status", headers=hdr).text
        pane = body.split('data-map-pane="walk_easy"', 1)[1].split('data-map-pane=', 1)[0]
        assert len(re.findall(r'<span class="ty(?: ty-top)?"', pane)) == 6 and 'Какой предмет выпадет' in pane
        assert 'ty-top' not in pane                    # удача 0: пять типов равны, лидера нет
        shown = [float(x) for x in re.findall(r'<b>([0-9.]+)<i class="ty-pct">%</i></b>', pane.split('class="types"', 1)[1])]
        assert shown == [19.0, 19.0, 19.0, 19.0, 19.0, 5.0]
        locked = body.split('data-map-pane="walk_30k"', 1)[1].split('</section>', 1)[0]
        assert 'class="types"' not in locked           # у закрытой прогулки строки нет
        # Удача и готовый S+ шлем: буст уходит остальным типам, шлем – без буста.
        state.gym.luck_skill = 10
        state.inventory.append({'item_name': ['x'], 'item_type': ['helmet'], 'grade': ['s+grade'],
                                'characteristic': ['stamina'], 'bonus': [5], 'quality': [90.0], 'price': [1]})
        body = client.get("/status", headers=hdr).text
        pane = body.split('data-map-pane="walk_easy"', 1)[1].split('data-map-pane=', 1)[0]
        shown = [float(x) for x in re.findall(r'<b>([0-9.]+)<i class="ty-pct">%</i></b>', pane.split('class="types"', 1)[1])]
        probs = drop.type_probabilities(state)
        order = [t for t, _, _ in wm._ITEM_TYPE_GROUP_LABELS]
        assert shown == [round(probs[t] * 100, 1) for t in order]
        assert abs(sum(probs.values()) - 1.0) < 1e-9 and probs['helmet'] < probs['necklace']
        # Обложка есть – счётчик прохождений на ней, отдельной строки в окне нет.
        monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
        (tmp_path / "adventure-walk_easy-wide.webp").write_bytes(b"x")
        body = client.get("/status", headers=hdr).text
        pane = body.split('data-map-pane="walk_easy"', 1)[1].split('data-map-pane=', 1)[0]
        assert 'class="adv-done"' in pane and 'walk-done' not in pane
        # В раскрытой строке списка – та же строка типов и прежний счётчик.
        row = body.split('id="walk-walk_easy"', 1)[1].split('</details>', 1)[0]
        assert 'class="types"' in row and 'walk-done' in row
        # Один тип заметно нужнее остальных – рамка ровно у него.
        for t in ('necklace', 't-shirt', 'ring', 'shoes', 'backpack'):
            state.inventory.append({'item_name': ['x'], 'item_type': [t], 'grade': ['s+grade'],
                                    'characteristic': ['stamina'], 'bonus': [5], 'quality': [90.0], 'price': [1]})
        state.inventory[:] = [it for it in state.inventory if it['item_type'] != ['helmet']]
        # Кольца считаются по надетым пальцам, не по инвентарю.
        ring = next(it for it in state.inventory if it['item_type'] == ['ring'])
        state.equipment.finger_01, state.equipment.finger_02 = dict(ring), dict(ring)
        body = client.get("/status", headers=hdr).text
        pane = body.split('data-map-pane="walk_easy"', 1)[1].split('data-map-pane=', 1)[0]
        assert pane.count('class="ty ty-top"') == 1
        assert 'class="ty ty-top" title="Шлемы"' in pane


def test_drop_type_row_covers_every_drop_type():
    """Строка «Какой предмет выпадет» берёт подписи из `_ITEM_TYPE_GROUP_LABELS`:
    тип, добавленный только в `drop._DROP_TYPES`, молча выпал бы из строки."""
    import drop
    import web.main as wm
    assert set(drop._DROP_TYPES) <= {t for t, _, _ in wm._ITEM_TYPE_GROUP_LABELS}


def test_v2_adventure_map_nodes(tmp_path, monkeypatch):
    """0.2.9b: на экране «Приключение» — карта: точка на каждую прогулку (кнопка),
    под картой — карточки прогулок (показывается выбранная); фон — картинка."""
    import web.main as wm
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.adventure.counters['walk_easy'] = 3            # открыта вторая прогулка
    _setup_state(state)
    hdr = {"X-2Walks-UI": "v2:adventure"}
    with TestClient(app) as client:
        body = client.get("/status", headers=hdr).text
        assert body.count('class="map-node') == 7 == len(wm._V2_ADVENTURE_MAP)
        assert body.count('map-node is-open') == 2 and body.count('map-node is-locked') == 5
        # Все точки — кнопки (и закрытые), у каждой своя скрытая карточка под картой.
        assert body.count('<button type="button" class="map-node') == 7
        panes = body.split('data-map-panes', 1)[1].split('</section>', 1)[0]
        # Пока ничего не выбрано, блока карточки нет (скрыт целиком), подсказки нет;
        # закрыть выбранную — крестик.
        assert 'data-map-panes role="dialog" aria-modal="true" aria-label="Прогулка" hidden' in body and 'Нажми на точку' not in body
        assert 'data-map-close' in panes
        # Листание прогулок: стрелки, счётчик и свайп по карточке.
        assert 'data-map-step="-1"' in panes and 'data-map-step="1"' in panes and 'data-map-count' in panes
        # Дом в начале тропы — ссылка на главный экран.
        assert re.search(r'<a class="map-home" href="/"[^>]*aria-label="На главный экран"', body)
        # Окна прогулок лежат в разметке карты; сторона «сверху / снизу» больше
        # не используется (0.2.9i: окно — под полоской ресурсов).
        view = body.split('class="adv-map-view"', 1)[1]
        assert view.index('data-map-panes') < view.index('</section>')
        assert 'data-map-card' not in body
        for name, (x, y, label) in wm._V2_ADVENTURE_MAP.items():
            assert 0 < x < 100 and 0 < y < 100, name
        assert [v[2] for v in wm._V2_ADVENTURE_MAP.values()] == ['Озеро', 'Район', 'Лес', '15к', '20к', '25к', '30к']
        css = (Path(__file__).resolve().parent.parent / "web" / "static" / "v2" / "app.css").read_text(encoding="utf-8")
        # Пропорция блока = пропорции картинки карты (иначе точки съедут с тропы).
        assert 'aspect-ratio: 360 / 514' in css.split('.adv-map-view {', 1)[1].split('}', 1)[0]
        svg = (Path(__file__).resolve().parent.parent / "web" / "static" / "v2" / "img" / "adventure-map.svg").read_text(encoding="utf-8")
        assert 'viewBox="0 0 360 514"' in svg
        assert 'margin-bottom: var(--gap)' in css.split('.adv-map {', 1)[1].split('}', 1)[0]   # отступ до списка
        # 0.2.9i: карточка — окно по центру экрана поверх затемнения.
        pick = css.split('\n.adv-pick {', 1)[1].split('}', 1)[0]
        assert 'position: fixed' in pick and 'top: var(--adv-top' in pick
        # Окно — под полоской ресурсов; она и шапка остаются яркими над затемнением.
        assert 'body.map-open .topbar, body.map-open .resbar { position: relative; z-index: 42; }' in css
        # Окно сжато по содержимому: у него задан только верх (с top + bottom
        # Safari растягивает position: fixed на всю высоту — пробовали, откатили).
        assert 'bottom:' not in pick and 'height: fit-content' not in pick
        js = (Path(__file__).resolve().parent.parent / "web" / "static" / "v2" / "app.js").read_text(encoding="utf-8")
        assert 'function placeMapWindow(open)' in js and 'classList.toggle("map-open", !!open)' in js
        assert '.adv-backdrop {' in css and 'data-map-backdrop data-map-close hidden' in body
        for name in wm._V2_ADVENTURE_MAP:
            assert f'data-map-pick="{name}"' in body and f'data-map-pane="{name}" hidden' in panes
        easy = panes.split('data-map-pane="walk_easy"', 1)[1].split('data-map-pane="', 1)[0]
        # Хватает — кнопка «Начать»; не хватает — нехватка в скобках в строке цены (0.2.9i).
        assert 'name="adv_name" value="walk_easy"' in easy or '(−' in easy
        locked = panes.split('data-map-pane="walk_hard"', 1)[1].split('data-map-pane="', 1)[0]
        assert '🔒' in locked and 'adv_name' not in locked          # закрытая: условие, без старта
        assert 'background-image' not in body.split('class="adv-map-view"', 1)[1].split('>', 1)[0]
        monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
        (tmp_path / "adventure-map.svg").write_text("<svg/>", encoding="utf-8")
        body = client.get("/status", headers=hdr).text
    assert "background-image: url('/static/v2/img/adventure-map.svg" in body
    js = (Path(__file__).resolve().parent.parent / "web" / "static" / "v2" / "app.js").read_text(encoding="utf-8")
    assert 'data-map-close' in js and 'mapPicked === name ? null : name' in js
    assert 'function stepMapPick' in js and '"touchend"' in js and '" из "' in js
    assert 'btn.disabled = !found || next < 0 || next >= names.length' in js      # края — стрелка гаснет
    assert 'data-map-pick' in js and 'data-map-pane' in js and 'scrollIntoView' not in js.split('applyMapPick', 1)[1].split('Запоминание раскрытой группы', 1)[0]


def test_v2_adventure_map_marks_running_walk():
    state = _state_for_adventure()
    _setup_state(state)
    hdr = {"X-2Walks-UI": "v2:adventure"}
    with TestClient(app) as client:
        client.post("/web/adventure/start", data={"adv_name": "walk_easy"}, headers=hdr)
        body = client.get("/status", headers=hdr).text
    assert body.count('map-node is-current') == 1
    # Пока идёт прогулка, карта — ниже таймера и дорожки «туда и обратно».
    assert body.index('data-journey') < body.index('class="card adv-map"')
    assert 'data-map-pick' not in body and 'data-map-panes' not in body   # идёт прогулка — точки не нажимаются


def test_v2_adventure_odds_rows_show_bonus():
    """0.2.9b: шансы находки — строками; при бонусе за пустые заходы «было → стало»
    (вторая цифра зелёная) у каждого грейда и у итога, под строками — откуда прибавка."""
    from drop import compute_grade_probabilities, compute_grade_probabilities_with_pity
    from web.main import _v2_adventure_odds
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    plain_view = _v2_adventure_odds(state, 'walk_easy')
    assert plain_view['bonus'] is None and not any(r['boosted'] for r in plain_view['rows'])
    assert plain_view['rows'][-1]['label'] == 'Любой предмет' and plain_view['rows'][-1]['total']
    state.adventure.pity['walk_easy'] = 2
    view = _v2_adventure_odds(state, 'walk_easy')
    base = compute_grade_probabilities('walk_easy', state)
    now = compute_grade_probabilities_with_pity('walk_easy', state)
    total = view['rows'][-1]
    assert total['base'] == f"{(1 - base['nothing']) * 100:.2f}%" and total['now'] == f"{(1 - now['nothing']) * 100:.2f}%"
    # Прибавка – разница ПОКАЗАННЫХ чисел строки, а не неокруглённых долей.
    gain = f"{float(total['now'][:-1]) - float(total['base'][:-1]):.2f}"
    assert total['boosted'] and view['bonus'] == {'count': 2, 'word': 'пустых захода', 'gain': gain}
    grade_rows = view['rows'][:-1]
    assert grade_rows and all(r['boosted'] for r in grade_rows)
    for r in grade_rows:                                   # числа — из расчёта самой игры
        key = next(k for k in now if now[k] >= 0.0001 and f"{now[k] * 100:.2f}%" == r['now'] and k != 'nothing')
        assert r['base'] == f"{base[key] * 100:.2f}%"
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers={"X-2Walks-UI": "v2:adventure"}).text
    pane = body.split('data-map-pane="walk_easy"', 1)[1].split('data-map-pane="', 1)[0]
    assert f'<span class="odds-base">{total["base"]}</span>' in pane
    assert f'<b class="cmp-up">{total["now"]}</b>' in pane
    # 0.3.0h: «Бонус» с большой, число жирным, прибавка к шансу находки.
    assert f'Бонус за <b>2</b> пустых захода: <b class="cmp-up">+{gain}%</b>' in pane
    other = body.split('data-map-pane="walk_normal"', 1)[1].split('data-map-pane="', 1)[0]
    assert 'cmp-up' not in other and 'odds-note' not in other     # без бонуса — одно число
    assert 'class="odds"' not in body                              # прежних блоков в ряд больше нет


def test_ru_plural_runs():
    from web.main import _ru_plural
    f = lambda n: _ru_plural(n, 'пустой заход', 'пустых захода', 'пустых заходов')
    assert [f(n) for n in (1, 2, 4, 5, 11, 12, 21, 22, 25)] == [
        'пустой заход', 'пустых захода', 'пустых захода', 'пустых заходов', 'пустых заходов',
        'пустых заходов', 'пустой заход', 'пустых захода', 'пустых заходов']


def test_v2_away_report_has_close_button_and_web_tags_events():
    """0.2.9b: у отчёта «Пока тебя не было» есть крестик; веб помечает события как 'web'."""
    import history
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    _setup_state(state)
    state.startup_report = [{'ts': 1.0, 'type': 'work_done', 'payload': {'vacancy': 'factory', 'hours': 55, 'salary': 308.0}}]
    state.startup_report_since_ts = time.time() - 3600
    with TestClient(app) as client:
        assert history.CLIENT == 'web'
        page = client.get("/").text
        again = client.get("/").text
    block = page.split('id="away-report"', 1)[1].split('</section>', 1)[0]
    assert 'data-away-close' in block and 'Пока тебя не было' in block
    assert 'id="away-report"' not in again                    # одноразовый
    js = (Path(__file__).resolve().parent.parent / "web" / "static" / "v2" / "app.js").read_text(encoding="utf-8")
    assert 'data-away-close' in js


# ----- 0.2.9c: порог открытия у каждой прогулки свой + отметки на карте -----

def test_unlock_need_is_one_for_every_walk():
    """0.3.0k (решение владельца): следующая прогулка открывается с первого прохождения."""
    from adventure_data import ADVENTURE_PREREQ, adventure_data_table, unlock_need
    assert {unlock_need(n) for n in adventure_data_table} == {1}
    assert unlock_need('unknown_walk') == 1                          # по умолчанию
    assert set(ADVENTURE_PREREQ.values()) <= {'walk_easy', 'walk_normal', 'walk_hard', 'walk_15k', 'walk_20k', 'walk_25k'}


def test_every_walk_opens_next_after_first_completion():
    """Любая прогулка пройдена один раз → следующая открыта (и короткие тоже)."""
    from web.main import _build_adventure_view, _validate_and_apply_adventure
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    locked = {a['name']: a['locked'] for a in _build_adventure_view(state)['adventures']}
    assert locked['walk_easy'] is False and locked['walk_normal'] is True  # новая игра: открыто только озеро
    state.adventure.counters.update({'walk_easy': 1, 'walk_normal': 1})
    locked = {a['name']: a['locked'] for a in _build_adventure_view(state)['adventures']}
    assert locked['walk_normal'] is False and locked['walk_hard'] is False
    assert locked['walk_15k'] is True                                      # лес ещё не пройден
    err = _validate_and_apply_adventure(state, 'walk_15k')
    assert 'нужно ещё 1 прохождение «Прогулка в лес»' in err
    state.adventure.counters.update({'walk_hard': 1, 'walk_15k': 1})
    view = {a['name']: a for a in _build_adventure_view(state)['adventures']}
    assert view['walk_15k']['locked'] is False and view['walk_20k']['locked'] is False
    assert view['walk_25k']['locked'] is True
    assert '0/1 (0%) прохождений «Прогулка 20к шагов»' in view['walk_25k']['unlock_hint']


def test_cli_adventure_menu_uses_per_walk_need(capsys):
    from adventure import Adventure
    from adventure_data import adventure_data_table
    state = GameState.default_new_game()
    state.adventure.counters.update({'walk_easy': 3, 'walk_normal': 3, 'walk_hard': 3, 'walk_15k': 1})
    Adventure(adventure_data_table, state)._render_adventure_menu()
    out = capsys.readouterr().out
    assert '🔒 Прогулка 20к шагов' not in out                          # открыта с первого прохождения 15к
    assert '🔒 Прогулка 25к шагов' in out and '0/1' in out


def test_v2_adventure_map_check_marks(monkeypatch):
    """Зелёная галочка — прогулка пройдена хотя бы раз (с 0.3.0k порог у всех 1);
    у непройденной и закрытой замком отметки нет."""
    from web.main import _v2_walk_check
    assert _v2_walk_check('walk_easy', 0, False) is None
    assert _v2_walk_check('walk_easy', 1, False)['kind'] == 'done'
    assert _v2_walk_check('walk_20k', 1, False)['kind'] == 'done'
    assert _v2_walk_check('walk_30k', 1, False)['kind'] == 'done'
    assert _v2_walk_check('walk_20k', 5, True) is None
    # Жёлтая отметка «начато» – только у прогулки со своим порогом больше 1.
    import adventure_data
    monkeypatch.setitem(adventure_data.ADVENTURE_UNLOCK_NEED, 'walk_normal', 3)
    assert _v2_walk_check('walk_normal', 2, False) == {'kind': 'part', 'text': 'пройдено 2 из 3'}
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.adventure.counters.update({'walk_easy': 3, 'walk_normal': 1})
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers={"X-2Walks-UI": "v2:adventure"}).text
    def node(name):
        return body.split(f'data-map-pick="{name}"', 1)[1].split('</button>', 1)[0]
    assert 'map-check map-check-done' in node('walk_easy') and 'пройдено' in node('walk_easy')
    assert 'map-check map-check-part' in node('walk_normal') and 'пройдено 1 из 3' in node('walk_normal')
    assert 'map-check' not in node('walk_hard')
    # Те же отметки — на значках прогулок в списке под картой.
    def row(name):
        return body.split(f'id="walk-{name}"', 1)[1].split('</summary>', 1)[0]
    assert 'map-check-done walk-check' in row('walk_easy') and 'map-check-part walk-check' in row('walk_normal')


def test_v2_adventure_map_raster_layout(tmp_path, monkeypatch):
    """0.2.9d: у карты-картинки (webp из ChatGPT) своя раскладка точек, а домик
    нарисован на ней — значка нет, ссылка на главный экран лежит поверх него.
    Без картинки или с нарисованной кодом (svg) — прежняя раскладка и значок."""
    import web.main as wm
    assert set(wm._V2_ADVENTURE_MAP_RASTER) == set(wm._V2_ADVENTURE_MAP)
    assert [v[2] for v in wm._V2_ADVENTURE_MAP_RASTER.values()] == ['Озеро', 'Район', 'Лес', '15к', '20к', '25к', '30к']
    ys = [v[1] for v in wm._V2_ADVENTURE_MAP_RASTER.values()]
    assert ys == sorted(ys, reverse=True)                      # маршрут снизу вверх
    assert all(4 < x < 96 and 4 < y < 93 for x, y, _ in wm._V2_ADVENTURE_MAP_RASTER.values())
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    _setup_state(state)
    hdr = {"X-2Walks-UI": "v2:adventure"}
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    with TestClient(app) as client:
        (tmp_path / "adventure-map.svg").write_text("<svg/>", encoding="utf-8")
        drawn = client.get("/status", headers=hdr).text
        (tmp_path / "adventure-map.webp").write_bytes(b"x")
        photo = client.get("/status", headers=hdr).text
    x, y, _ = wm._V2_ADVENTURE_MAP["walk_easy"]
    assert f'data-map-pick="walk_easy" aria-pressed="false"\n                style="left: {x}%; top: {y}%"' in drawn
    assert 'class="map-home" href="/"' in drawn and '🏠' in drawn.split('class="map-home"', 1)[1].split('</a>', 1)[0]
    x, y, _ = wm._V2_ADVENTURE_MAP_RASTER["walk_easy"]
    assert f'style="left: {x}%; top: {y}%"' in photo and "adventure-map.webp" in photo
    home = photo.split('class="map-home map-home-area"', 1)[1].split('</a>', 1)[0]
    assert 'href="/"' in home and '🏠' not in home


def test_v2_work_tile_and_compact_card_show_vacancy_portrait(tmp_path, monkeypatch):
    """0.2.9d: во время смены плитка «Работа» показывает портрет идущей вакансии
    (со своим кадрированием); без портрета — общая картинка плитки. В заголовке
    карточки сессии значка нет — ни эмодзи, ни портрета (дублировал плитку)."""
    import web.main as wm
    state = _state_for_work()
    state.work.active = True
    state.work.work_type = 'courier_foot'
    state.work.salary = 10.0
    state.work.hours = 4
    state.work.start = datetime.now()
    state.work.end = datetime.now() + timedelta(hours=4)
    _setup_state(state)
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    (tmp_path / "tile-work.webp").write_bytes(b"x")
    def work_tile(body):
        return body.split('class="tile tile-work"', 1)[1].split('</a>', 1)[0]
    with TestClient(app) as client:
        plain = client.get("/status", headers=_V2_HEADERS).text
        (tmp_path / "session-work-courier_foot.webp").write_bytes(b"x")
        drawn = client.get("/status", headers=_V2_HEADERS).text
    assert 'tile-work.webp' in work_tile(plain) and 'object-position' not in work_tile(plain)
    assert 'session-thumb' not in plain and 'session-emoji' not in plain
    tile = work_tile(drawn)
    assert 'session-work-courier_foot.webp' in tile and 'tile-work.webp' not in tile
    assert f'style="object-position: {wm._V2_WORK_TILE_FOCUS["courier_foot"]}"' in tile
    assert 'session-thumb' not in drawn and 'session-emoji' not in drawn
    assert set(wm._V2_WORK_TILE_FOCUS) == set(wm._WORK_DISPLAY)        # кадр задан для каждой вакансии


def test_v2_shell_uses_background_picture(tmp_path, monkeypatch):
    """0.2.9e: если есть картинка фона, страница берёт её и цвет её низа под
    вкладки; без картинки остаётся градиент из стилей."""
    import web.main as wm
    _setup_state()
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    with TestClient(app) as client:
        plain = client.get("/").text
        (tmp_path / "bg.webp").write_bytes(b"x")
        pic = client.get("/work").text
    assert '--page-bg' not in plain.split('<body', 1)[1].split('>', 1)[0]
    body_tag = pic.split('<body', 1)[1].split('>', 1)[0]
    assert "--page-bg: url('/static/v2/img/bg.webp" in body_tag
    assert f'--page-bottom: {wm._V2_BG_BOTTOM};' in body_tag


# ----- 6.3: пустой ответ Sheets не применяется -----

def test_try_reload_state_ignores_empty_load(monkeypatch):
    """6.3 — load в окне между clear и update чужого save возвращает `{}`.
    Такой ответ НЕ применяется: state в памяти остаётся прежним (не «пустой
    персонаж»), смена дня не срабатывает, статус — ok=False."""
    from google_sheets_db import GameStateRepo

    state = GameState.default_new_game()
    state.money = 1234.5
    state.char_level.level = 7
    state.inventory = [{'item_name': ['ring']}]
    state.steps.today = 8000
    _setup_state(state)
    date_before = state.date_last_enter      # одно чтение: тест не зависит от полуночи

    monkeypatch.setattr(web_sync, "_EMPTY_LOAD_RETRY_SEC", 0)
    monkeypatch.setattr(GameStateRepo, "load", lambda self: {})
    persist_calls = []
    monkeypatch.setattr(web_sync, "persist_state_to_cloud",
                        lambda: persist_calls.append(1))

    status = web_sync.try_reload_state()

    assert status.ok is False
    assert 'пуст' in status.error
    assert game.state is state
    assert state.money == 1234.5
    assert state.char_level.level == 7
    assert len(state.inventory) == 1
    assert state.steps.today == 8000
    assert state.date_last_enter == date_before
    assert persist_calls == []


def test_try_reload_state_recovers_after_empty_load(monkeypatch):
    """6.3 — следующий reload с нормальным ответом проходит как обычно."""
    from google_sheets_db import GameStateRepo

    state = GameState.default_new_game()
    state.money = 100.0
    _setup_state(state)
    fresh = state.to_dict()
    fresh['money'] = 700.0

    monkeypatch.setattr(web_sync, "_EMPTY_LOAD_RETRY_SEC", 0)
    monkeypatch.setattr(GameStateRepo, "load", lambda self: {})
    assert web_sync.try_reload_state().ok is False
    monkeypatch.setattr(GameStateRepo, "load", lambda self: fresh)
    assert web_sync.try_reload_state().ok is True
    assert state.money == 700.0


def test_try_reload_state_retries_empty_load_once(monkeypatch):
    """6.3 — окно пустого чтения длится доли секунды: одна повторная попытка
    делает гонку незаметной (ok=True, без плашки «Cloud sync failed»)."""
    from google_sheets_db import GameStateRepo

    state = GameState.default_new_game()
    state.money = 100.0
    _setup_state(state)
    fresh = state.to_dict()
    fresh['money'] = 700.0
    answers = [{}, fresh]
    monkeypatch.setattr(web_sync, "_EMPTY_LOAD_RETRY_SEC", 0)
    monkeypatch.setattr(GameStateRepo, "load", lambda self: answers.pop(0))

    assert web_sync.try_reload_state().ok is True
    assert state.money == 700.0 and answers == []


def test_try_reload_state_rollover_retry_empty_load_restores_state(monkeypatch):
    """6.3 (ревью) — смена дня ушла в STALE, а повторное чтение попало в окно
    пустого листа: в памяти не остаётся ни «пустой персонаж», ни сменённый, но
    не сохранённый день — возвращается состояние первой загрузки, ok=False,
    второго сохранения нет."""
    from google_sheets_db import GameStateRepo

    state = GameState.default_new_game()
    state.money = 555.0
    state.char_level.level = 7
    state.steps.today = 8000
    state.date_last_enter = '2020-01-01'
    _setup_state(state)
    state.date_last_enter = '2020-01-01'
    first = state.to_dict()
    answers = [first, {}, {}]
    monkeypatch.setattr(web_sync, "_EMPTY_LOAD_RETRY_SEC", 0)
    monkeypatch.setattr(GameStateRepo, "load", lambda self: answers.pop(0))
    persists = []
    monkeypatch.setattr(web_sync, "persist_state_to_cloud",
                        lambda: persists.append(1) or "STALE")

    status = web_sync.try_reload_state()

    assert status.ok is False
    assert persists == [1]
    assert state.money == 555.0 and state.char_level.level == 7
    assert state.date_last_enter == '2020-01-01'      # день не остался сменённым
    assert state.steps.today == 8000


# ----- 6.31: pity в STALE-снапшоте финализатора приключения -----

def test_finalize_adventure_stale_restores_pity_after_empty_walk(monkeypatch):
    """6.31 — пустой заход даёт pity +1; на STALE-откате счётчик возвращается
    (иначе повторная финализация задвоила бы +1)."""
    from web.main import _finalize_adventure_with_drop_capture
    from drop import Drop_Item

    state = _state_for_adventure()
    state.adventure.active = True
    state.adventure.name = 'walk_easy'
    state.adventure.end_ts = datetime.now().timestamp() - 1
    state.adventure.pity['walk_easy'] = 2
    _setup_state(state)

    # Настоящий item_collect, грейд-ролл всегда пустой → pity 2 → 3.
    monkeypatch.setattr(Drop_Item, "one_item_random_grade",
                        lambda self, hard, state: None)
    monkeypatch.setattr("persistence.save_characteristic", lambda: "STALE")

    _finalize_adventure_with_drop_capture(state)

    assert state.finalize_stale is True
    assert state.adventure.active is True
    assert state.adventure.pity['walk_easy'] == 2


def test_finalize_adventure_stale_restores_pity_after_drop(monkeypatch):
    """6.31 — дроп сбрасывает pity в 0; на STALE-откате находка отменена, а
    накопленный pity не сгорает."""
    from web.main import _finalize_adventure_with_drop_capture
    from drop import Drop_Item

    state = _state_for_adventure()
    state.adventure.active = True
    state.adventure.name = 'walk_easy'
    state.adventure.end_ts = datetime.now().timestamp() - 1
    state.adventure.pity['walk_easy'] = 4
    state.adventure.pity['walk_hard'] = 1
    _setup_state(state)
    inv_before = list(state.inventory)

    def fake_collect(self, hard, state, deferred_events=None):
        state.adventure.pity[hard] = 0
        state.inventory.append({'item_name': ['ring'], 'item_type': ['ring'],
                                'grade': ['c-grade'], 'characteristic': ['luck'],
                                'bonus': [1], 'quality': [50.0], 'price': [5]})
    monkeypatch.setattr(Drop_Item, "item_collect", fake_collect)
    monkeypatch.setattr("persistence.save_characteristic", lambda: "STALE")

    _finalize_adventure_with_drop_capture(state)

    assert state.inventory == inv_before
    assert state.adventure.pity['walk_easy'] == 4
    assert state.adventure.pity['walk_hard'] == 1


def test_finalize_adventure_ok_keeps_pity_change(monkeypatch):
    """6.31 — при успешном сохранении изменение pity остаётся."""
    from web.main import _finalize_adventure_with_drop_capture
    from drop import Drop_Item

    state = _state_for_adventure()
    state.adventure.active = True
    state.adventure.name = 'walk_easy'
    state.adventure.end_ts = datetime.now().timestamp() - 1
    state.adventure.pity['walk_easy'] = 2
    _setup_state(state)
    monkeypatch.setattr(Drop_Item, "one_item_random_grade",
                        lambda self, hard, state: None)

    _finalize_adventure_with_drop_capture(state)

    assert state.adventure.active is False
    assert state.adventure.pity['walk_easy'] == 3


# --- 6.32: payload событий из web совпадает с CLI ---

def test_rollover_stale_sync_conflict_event_has_choice(monkeypatch):
    """6.32 — конфликт при смене дня (второй источник web-`sync_conflict`) тоже
    пишет `choice='reload'`."""
    from google_sheets_db import GameStateRepo

    events = _capture_events(monkeypatch)
    state = GameState.default_new_game()
    _setup_state(state)
    state.date_last_enter = '2020-01-01'
    old = state.to_dict()
    monkeypatch.setattr(GameStateRepo, "load", lambda self: dict(old))
    monkeypatch.setattr(web_sync, "persist_state_to_cloud", lambda: "STALE")

    web_sync.try_reload_state()

    conflicts = [p for t, p in events if t == 'sync_conflict']
    assert conflicts and conflicts[0]['endpoint'] == 'reload_rollover'
    assert conflicts[0]['choice'] == 'reload'


def _capture_events(monkeypatch):
    import history
    events = []
    monkeypatch.setattr(history, "log_event",
                        lambda event_type, **payload: events.append((event_type, payload)))
    return events


def test_web_loadout_optimized_logs_number_of_changed_slots(monkeypatch):
    """`slots_changed` — число переодетых слотов (как в CLI), а не число
    предупреждений: раньше отчёт показывал «0 слот.» при реальной замене."""
    from web.main import _validate_and_apply_optimize
    events = _capture_events(monkeypatch)
    state = GameState.default_new_game()
    state.equipment.head = _make_inv_item(item_type='helmet', characteristic='stamina', bonus=3)
    state.inventory = [
        _make_inv_item(item_type='helmet', characteristic='stamina', bonus=8),
        _make_inv_item(item_type='necklace', characteristic='stamina', bonus=5),
    ]
    _setup_state(state)
    assert _validate_and_apply_optimize(state, 'stamina') is None
    payload = [p for t, p in events if t == 'loadout_optimized'][0]
    assert payload['slots_changed'] == 2
    assert payload['warnings_count'] == 0


def test_web_preset_applied_logs_number_of_changed_slots(monkeypatch):
    """`preset_applied` из web раньше всегда писал `slots_changed=0`."""
    from web.main import _validate_and_apply_save_preset, _validate_and_apply_load_preset
    state = GameState.default_new_game()
    h1 = _make_inv_item(characteristic='stamina', bonus=5)
    h2 = _make_inv_item(characteristic='energy_max', bonus=8)
    state.equipment.head = h1
    state.inventory = [h2]
    _setup_state(state)
    _validate_and_apply_save_preset(state, 'stamina_load')
    state.equipment.head = h2
    state.inventory = [h1]
    events = _capture_events(monkeypatch)
    assert _validate_and_apply_load_preset(state, 'stamina_load') is None
    payload = [p for t, p in events if t == 'preset_applied'][0]
    assert payload['slots_changed'] == 1


def test_web_sync_conflict_event_has_choice(monkeypatch):
    """Web-конфликт несёт `choice` (как CLI) — в отчёте «(web, reload)», не «(web, ?)»."""
    from google_sheets_db import GameStateRepo
    monkeypatch.setattr(GameStateRepo, "save_safe",
                        lambda self, sd, expected_last_modified: "STALE")
    events = _capture_events(monkeypatch)
    _setup_state(_state_for_work())
    with TestClient(app) as client:
        client.post("/web/work/start", data={"work_type": "watchman", "hours": "1"})
    payload = [p for t, p in events if t == 'sync_conflict'][0]
    assert payload.get('choice') == 'reload'


# --- 6.23 / 6.21: блок мутаций на время синхронизации, снятие overlay ---

def test_shared_script_blocks_mutations_while_syncing():
    """6.23 — ПРОВЕРКА НАЛИЧИЯ, не поведения (JS-раннера в проекте нет): пока
    страница синхронизируется (body.reloading), guard от двойного нажатия
    не пропускает и мутации. Блок привязан к СВОИМ запросам /reload: чужой
    запрос его не снимает; после неудачной синхронизации действие перезагружает
    страницу; во время синхронизации гасится только отправка, не чипы и галочки."""
    _setup_state()
    with TestClient(app) as client:
        for path in ("/classic", "/"):
            body = client.get(path).text
            assert 'function syncPending()' in body, path
            assert 'return mutationInFlight || syncPending();' in body, path
            assert 'if (mutationsBlocked() || syncStale) {' in body, path        # слой 2
            assert 'function isSubmitClick(target)' in body, path                # слой 1: только отправка
            assert 'if (!(syncPending() || syncStale) || !isSubmitClick(e.target)) return;' in body, path
            # Снятие — только завершением своего /reload (и страховочным таймером).
            assert 'const pendingReloads = new Set();' in body, path
            assert 'function reloadFinished(e, ok)' in body, path
            assert body.count('reloadFinished(e, false);') == 3, path            # onLoadError, ошибки/таймаут, сеть
            assert 'reloadFinished(e, !!(e.detail && e.detail.successful));' in body, path
            assert 'classList.remove("reloading", "navigating")' not in body, path   # не «на любой swap»
            assert 'function armSyncGuardTimer()' in body, path
            assert 'document.body.classList.add("reloading");' in body, path
            # Неудачная синхронизация: действие перезагружает страницу.
            assert body.count('window.location.reload();') >= 3, path
    # Навигация не блокируется: оверлей старого интерфейса на время синхронизации
    # не ловит нажатия (правило — в самой странице).
    classic = TestClient(app).get("/classic").text
    rule = classic.split('body.reloading #save-overlay', 1)[1].split('}', 1)[0]
    assert 'pointer-events' not in rule


def test_v2_overlay_does_not_capture_taps_while_syncing():
    """6.23 — блокируются только мутации: в стилях нового интерфейса overlay
    перехватывает нажатия лишь при идущей мутации, не при синхронизации."""
    from pathlib import Path
    css = (Path(__file__).resolve().parent.parent / 'web' / 'static' / 'v2' / 'app.css').read_text(encoding='utf-8')
    assert 'body.mutation-in-flight #save-overlay { pointer-events: auto; opacity: 1; }' in css
    rule = css.split('body.reloading #save-overlay', 1)[1].split('}', 1)[0]
    assert 'pointer-events' not in rule


def test_shared_script_clears_navigating_overlay_on_bfcache_restore():
    """6.21 (сценарий 2) — ПРОВЕРКА НАЛИЧИЯ: при возврате из bfcache общий
    скрипт снимает body.navigating («Загрузка…» из beforeunload) в обоих
    интерфейсах."""
    _setup_state()
    with TestClient(app) as client:
        for path in ("/classic", "/"):
            body = client.get(path).text
            handler = body.split('window.addEventListener("pageshow", (e) => {', 1)[1].split('htmx.ajax(', 1)[0]
            assert 'if (!e.persisted) return;' in handler, path
            assert 'document.body.classList.remove("navigating", "htmx-saving");' in handler, path
            assert 'document.body.classList.add("navigating");' in body, path


def test_v2_work_screen_resource_icons_come_from_one_table(tmp_path, monkeypatch):
    """0.2.9g — значки ресурсов на экране «Работа» берутся из одной таблицы
    (`_V2_EMOJI_ICONS`): в шапке, в строке вакансии, в итоге выбора часов и в
    готовой строке «Не хватает…» с сервера — одна и та же картинка; эмодзи
    ресурса голым текстом в разметке экрана не остаётся."""
    import web.main as wm
    state = _state_for_work()
    state.steps.can_use = 0
    state.steps.today = 0          # шагов нет → у вакансий плашка «Не хватает на 1 ч»
    _setup_state(state)
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    for name in ("icon-steps", "icon-energy", "icon-money"):
        (tmp_path / f"{name}.svg").write_text("<svg/>", encoding="utf-8")
    with TestClient(app) as client:
        body = client.get("/status", headers={"X-2Walks-UI": "v2:work"}).text
    assert 'Не хватает на 1 ч' in body
    for emoji, name in (("🏃", "icon-steps"), ("🔋", "icon-energy"), ("💰", "icon-money")):
        assert emoji not in body, emoji
        assert body.count(f'/static/v2/img/{name}.svg') >= 2, name      # шапка + строки вакансий
    warn = body.split('Не хватает на 1 ч', 1)[1].split('</p>', 1)[0]
    assert 'icon-steps.svg' in warn and 'class="mini-ico"' in warn


def test_v2icons_filter_escapes_text_and_keeps_emoji_without_picture(tmp_path, monkeypatch):
    """Фильтр `v2icons`: текст экранируется; нет картинки — эмодзи остаётся."""
    import web.main as wm
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    assert str(wm._v2_icons(None, '🏃 <b>5</b>')) == '🏃 &lt;b&gt;5&lt;/b&gt;'
    (tmp_path / "icon-steps.svg").write_text("<svg/>", encoding="utf-8")
    out = str(wm._v2_icons(None, '🏃 нужно 5 · 🕑'))
    assert out.startswith('<img src="/static/v2/img/icon-steps.svg') and 'нужно 5 · 🕑' in out
    assert wm._v2_icons(None, None) == ''
    # Таблица из данных экрана (собрана один раз на ответ) — берётся она.
    assert str(wm._v2_icons({'v2': {'emoji_img': {'🏃': '/x.svg'}}}, '🏃 1')) == '<img src="/x.svg" alt="" class="mini-ico"> 1'


def test_v2_gym_screen_resource_icons_come_from_one_table(tmp_path, monkeypatch):
    """0.2.9g — «Спортзал»: цена навыка, плашка «Не хватает» и значок навыка
    берут картинки из той же таблицы, что шапка. Эмодзи ресурса остаётся только
    в тексте подтверждения (`hx-confirm` — системное окно, картинок там нет)."""
    import re
    import web.main as wm
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    _setup_state(state)                      # ресурсов нет → у навыков «Не хватает»
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    for name in ("icon-steps", "icon-energy", "icon-money"):
        (tmp_path / f"{name}.svg").write_text("<svg/>", encoding="utf-8")
    with TestClient(app) as client:
        body = client.get("/status", headers={"X-2Walks-UI": "v2:gym"}).text
    visible = re.sub(r'hx-confirm="[^"]*"', '', body)
    for emoji in ("🏃", "🔋", "💰"):
        assert emoji not in visible, emoji
    warn = body.split('Не хватает:', 1)[1].split('</p>', 1)[0]
    assert 'icon-steps.svg' in warn
    ico = body.split('class="skill-ico"', 1)[1].split('</span>', 1)[0]
    assert 'class="mini-ico"' in ico                     # значок навыка Stamina — тот же человечек


def test_v2_forge_screen_resource_icons_come_from_one_table(tmp_path, monkeypatch):
    """0.2.9g — «Кузница»: цена 1% ремонта, цена выбранного процента и цены
    крафта берут значки из той же таблицы, что шапка. Эмодзи ресурса остаётся
    только в тексте подтверждения (`hx-confirm`)."""
    import re
    import web.main as wm
    _setup_state(_state_for_v2_forge())
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    for name in ("icon-steps", "icon-energy", "icon-money"):
        (tmp_path / f"{name}.svg").write_text("<svg/>", encoding="utf-8")
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_FORGE).text
    visible = re.sub(r'hx-confirm="[^"]*"', '', body)
    for emoji in ("🏃", "🔋", "💰"):
        assert emoji not in visible, emoji
    unit = body.split('class="fg-unit-price"', 1)[1].split('</div>', 1)[0]
    assert 'icon-steps.svg' in unit and 'icon-money.svg' in unit
    assert 'data-fg-out="steps"' in body                 # число по-прежнему обновляет app.js


def test_v2_settings_screen_is_the_fifth_tab():
    """«Настройки» – пятая вкладка: вход и приложение. С экрана «Персонаж» блок
    входа ушёл туда."""
    _setup_state(_state_for_character())
    with TestClient(app) as client:
        response = client.get("/settings")
        home = client.get("/").text
        character = client.get("/character").text
        fragment = client.get("/status", headers={"X-2Walks-UI": "v2:settings"}).text
    assert response.status_code == 200
    body = response.text
    assert '<h1 class="screen-title">Настройки</h1>' in body
    assert '"X-2Walks-UI": "v2:settings"' in body.split("<body", 1)[1].split(">", 1)[0]
    assert 'class="tab is-active" href="/settings" aria-current="page"' in fragment
    assert fragment.count('aria-current="page"') == 1
    for page in (home, character, fragment):
        assert page.count('<a class="tab') == 5 and 'href="/settings"' in page
        assert [page.index(f'href="{href}"', page.index('class="tabbar"')) for href in
                ('/', '/character', '/inventory', '/triumphs', '/settings')] == sorted(
            page.index(f'href="{href}"', page.index('class="tabbar"')) for href in
            ('/', '/character', '/inventory', '/triumphs', '/settings'))
    # Вход в тестах выключен: блок приложения есть, блока игрока нет.
    assert 'id="st-app"' in fragment and '/classic' not in fragment and 'id="st-auth-off"' in fragment
    assert 'id="st-account"' not in fragment
    # Версия – в карточке; подвал страницы её не повторяет.
    assert 'class="footnote"' not in body and 'class="footnote"' in home
    with TestClient(app) as client:
        old = client.get("/v2/settings", follow_redirects=False)
    assert old.status_code == 302 and old.headers["location"] == "/settings"
    assert 'hx-post="/web/invite"' not in fragment
    assert 'id="ch-account"' not in character and 'id="st-account"' not in character


def test_v2_tab_pictures_are_used_when_present(tmp_path, monkeypatch):
    import web.main as wm
    _setup_state(_state_for_character())
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    (tmp_path / "tab-settings.webp").write_bytes(b"x")
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    bar = body.split('class="tabbar"', 1)[1]
    assert 'tab-settings.webp' in bar and bar.count('<img') == 1     # остальным – запасной значок


def test_v2_character_screen_icons_come_from_one_table(tmp_path, monkeypatch):
    """0.2.9g — «Персонаж»: значки характеристик у очков навыков и в заголовках
    блоков (шаги, энергия, Speed, Luck, уровень, серия) — те же картинки, что в
    шапке и в карточке статистики на главном."""
    import re
    import web.main as wm
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.steps.daily_bonus = 3
    _setup_state(state)
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    names = ("icon-steps", "icon-energy", "icon-speed", "icon-luck", "icon-level", "icon-streak")
    for name in names:
        (tmp_path / f"{name}.svg").write_text("<svg/>", encoding="utf-8")
    with TestClient(app) as client:
        body = client.get("/status", headers={"X-2Walks-UI": "v2:character"}).text
    visible = re.sub(r'hx-confirm="[^"]*"', '', body)
    for emoji in ("🏃", "🔋", "⚡", "🍀", "⭐", "🔥"):
        assert emoji not in visible, emoji
    titles = ''.join(re.findall(r'<h2 class="panel-title">.*?</h2>', body, re.S))
    for name in names:
        assert f'{name}.svg' in titles, name


def test_v2_inventory_type_filter_uses_item_pictures(tmp_path, monkeypatch):
    """0.2.9g — значки типов в фильтре Инвентаря и «Занято N из M» — те же
    картинки, что в строках предметов: один файл `item-<тип>` на оба места
    (таблица значков достраивается из `_ITEM_TYPE_GROUP_LABELS`)."""
    import web.main as wm
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.inventory = [
        {'item_name': ['ring'], 'item_type': ['ring'], 'grade': ['c-grade'],
         'characteristic': ['luck'], 'bonus': [1], 'quality': [80.0], 'price': [10]},
        {'item_name': ['helmet'], 'item_type': ['helmet'], 'grade': ['b-grade'],
         'characteristic': ['stamina'], 'bonus': [2], 'quality': [70.0], 'price': [20]},
    ]
    _setup_state(state)
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    for name in ("item-ring", "item-helmet", "item-backpack"):
        (tmp_path / f"{name}.svg").write_text("<svg/>", encoding="utf-8")
    assert {e: u.split('?')[0] for e, u in wm._v2_emoji_img().items()} == {
        "💍": "/static/v2/img/item-ring.svg", "🪖": "/static/v2/img/item-helmet.svg",
        "🎒": "/static/v2/img/item-backpack.svg"}
    with TestClient(app) as client:
        body = client.get("/status", headers={"X-2Walks-UI": "v2:inventory"}).text
    chips = body.split('class="inv-chips"', 1)[1].split('</div>', 1)[0]
    assert 'item-ring.svg' in chips and 'item-helmet.svg' in chips
    assert '💍' not in chips and '🪖' not in chips
    cap = body.split('class="inv-cap"', 1)[1].split('</div>', 1)[0]
    assert 'item-backpack.svg' in cap and '🎒' not in cap
    # Строка предмета берёт ту же картинку.
    assert wm._v2_item_img('ring').split('?')[0] == "/static/v2/img/item-ring.svg"


def test_v2_script_keeps_tapped_section_header_in_place():
    """0.2.9h — ПРОВЕРКА НАЛИЧИЯ (JS-раннера нет): раскрытие блока сворачивает
    соседний с тем же name; скрипт докручивает страницу так, чтобы нажатый
    заголовок остался на месте (на «Достижениях» он улетал за экран).
    Поведение проверено в браузере 07.12.2026."""
    from pathlib import Path
    js = (Path(__file__).resolve().parent.parent / 'web' / 'static' / 'v2' / 'app.js').read_text(encoding='utf-8')
    assert 'function keepTapAnchor()' in js
    assert 'e.target.closest("details[name] > summary")' in js
    assert 'requestAnimationFrame(keepTapAnchor);' in js
    assert js.count('keepTapAnchor();') >= 1                 # и в обработчике toggle (старые браузеры)
    assert 'window.scrollBy(0, shift)' in js


def test_v2_adventure_map_has_home_button_on_picture_map(tmp_path, monkeypatch):
    """0.2.9i — видимая кнопка «Дом» на карте-картинке (ссылка на главный экран).
    Сейчас она ВЫКЛЮЧЕНА (решение владельца) — тест проверяет и это, и что
    включённая она работает: картинка домика с карты, без неё — значок вкладки
    «Главная»; на нарисованной кодом карте кнопки нет."""
    import web.main as wm
    assert wm._V2_ADVENTURE_MAP_HOME_BUTTON_ON is False
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    _setup_state(state)
    hdr = {"X-2Walks-UI": "v2:adventure"}
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    (tmp_path / "tab-home.svg").write_text("<svg/>", encoding="utf-8")
    with TestClient(app) as client:
        (tmp_path / "adventure-map.svg").write_text("<svg/>", encoding="utf-8")
        drawn = client.get("/status", headers=hdr).text
        (tmp_path / "adventure-map.webp").write_bytes(b"x")
        off = client.get("/status", headers=hdr).text
        monkeypatch.setattr(wm, "_V2_ADVENTURE_MAP_HOME_BUTTON_ON", True)
        photo = client.get("/status", headers=hdr).text
    assert 'map-node-home' not in drawn
    assert 'map-node-home' not in off                    # выключена по умолчанию
    assert 'class="map-home map-home-area"' in off       # невидимая ссылка на домике осталась
    btn = photo.split('class="map-node map-node-home"', 1)[1].split('</a>', 1)[0]
    x, y = wm._V2_ADVENTURE_MAP_HOME_BUTTON
    assert 'href="/"' in btn and f'left: {x}%; top: {y}%' in btn
    # Картинки домика нет — значок вкладки «Главная».
    assert 'tab-home.svg' in btn and 'map-dot-icon' in btn and '<span class="map-label">Дом</span>' in btn
    assert 'data-map-pick' not in btn                    # не прогулка: карточку не открывает
    assert x < 20 and y > 85                             # левый нижний угол карты
    (tmp_path / "adventure-home.webp").write_bytes(b"x")
    with TestClient(app) as client:
        pic = client.get("/status", headers=hdr).text
    btn = pic.split('class="map-node map-node-home"', 1)[1].split('</a>', 1)[0]
    assert 'adventure-home.webp' in btn and 'tab-home.svg' not in btn and 'map-dot-icon' not in btn


def test_v2_short_steps_format():
    """0.2.9i — цена коротко для подписи точки и нехватки. Округление — ВВЕРХ до
    десятой (ревью 08.12.2026): подпись не обещает меньше, чем спишется, а
    нехватка «(−2.5к)» не меньше настоящей."""
    from web.main import _v2_short_steps
    assert [_v2_short_steps(n) for n in (950, 1000, 2275, 2250, 4550, 9100, 10000, 13650, 27300)] == \
        ['950', '1к', '2.3к', '2.3к', '4.6к', '9.1к', '10к', '13.7к', '27.3к']
    assert [_v2_short_steps(n) for n in (2201, 2249, 1049, 2449, 25749)] == ['2.3к', '2.3к', '1.1к', '2.5к', '25.8к']


def test_v2_adventure_map_labels_show_price_and_missing_resources():
    """0.2.9i — подпись точки: «место · значок шагов и настоящая цена». Цена
    зелёная, если шагов хватает, и красная, если нет; не хватает энергии —
    батарея после цены. У дальних место — пока базовое число («30к · 27.3к»).
    Во время идущей прогулки цена обычного цвета и батареи нет."""
    from web.main import _build_adventure_view
    state = _state_for_adventure()
    state.adventure.counters = {n: 3 for n in ('walk_easy', 'walk_normal', 'walk_hard', 'walk_15k',
                                               'walk_20k', 'walk_25k')}
    state.steps.today = 6000
    state.steps.can_use = 6000
    state.energy = 35
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_ADV).text
    cost = {a["name"]: a for a in _build_adventure_view(game.state)["adventures"]}

    def label(page, name):
        return page.split(f'data-map-pick="{name}"', 1)[1].split('</button>', 1)[0].split('class="map-label">', 1)[1]

    easy = label(body, 'walk_easy')
    assert not cost['walk_easy']['missing']['steps'] and not cost['walk_easy']['missing']['energy']
    # Значок шагов стоит ПЕРЕД числом; цена зелёная; батареи нет.
    assert easy.startswith(f'Озеро · <span class="map-price map-price-ok">{_emo("🏃")}{_wm_short(cost["walk_easy"]["cost_steps"])}</span>')
    assert 'map-short' not in easy
    far = label(body, 'walk_30k')
    assert far.startswith(f'30к · <span class="map-price map-price-no">{_emo("🏃")}{_wm_short(cost["walk_30k"]["cost_steps"])}</span>')
    assert f'<span class="map-short" aria-hidden="true">{_emo("🔋")}</span>' in far
    assert 'не хватает шагов, не хватает энергии' in body.split('data-map-pick="walk_30k"', 1)[1].split('>', 1)[0]
    assert 'не хватает' not in body.split('data-map-pick="walk_easy"', 1)[1].split('>', 1)[0]

    state.adventure.active = True
    state.adventure.name = 'walk_easy'
    state.adventure.end_ts = datetime.now().timestamp() + 600
    with TestClient(app) as client:
        walking = client.get("/status", headers=_V2_ADV).text
    assert 'map-price-ok' not in walking and 'map-price-no' not in walking and 'map-short' not in walking
    assert '<span class="map-price">' in walking


def _wm_short(steps):
    from web.main import _v2_short_steps
    return _v2_short_steps(int(steps))


def test_v2_adventure_card_has_wide_cover_picture(tmp_path, monkeypatch):
    """0.2.9i — в карточке прогулки обложка: широкая картинка места
    (`adventure-<прогулка>-wide`) с названием поверх; без картинки — обычный
    заголовок. Затемнение показывает и прячет app.js вместе с карточкой."""
    from pathlib import Path
    import web.main as wm
    state = _state_for_adventure()
    state.adventure.counters['walk_easy'] = 3            # открыта и вторая прогулка
    _setup_state(state)
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    (tmp_path / "adventure-walk_easy-wide.webp").write_bytes(b"x")
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_ADV).text
    easy = body.split('data-map-pane="walk_easy"', 1)[1].split('data-map-pane="', 1)[0]
    cover = easy.split('class="adv-cover"', 1)[1].split('</div>', 1)[0]
    assert 'adventure-walk_easy-wide.webp' in cover and '<h2 class="panel-title">' in cover
    assert 'Пройдено раз:' in easy
    other = body.split('data-map-pane="walk_normal"', 1)[1].split('data-map-pane="', 1)[0]
    assert 'adv-cover' not in other and '<h2 class="panel-title">' in other
    assert 'Пройдено раз:' in other
    js = (Path(__file__).resolve().parent.parent / 'web' / 'static' / 'v2' / 'app.js').read_text(encoding='utf-8')
    assert 'document.querySelector("[data-map-backdrop]")' in js and 'backdrop.hidden = !found' in js


def test_v2_adventure_card_price_row_carries_shortage():
    """0.2.9i — в окне прогулки нехватка стоит в строке цены в скобках:
    «🏃 2 275 (−2.2к)», у энергии — точным числом; отдельной плашки «Не хватает»
    и кнопки «Начать» нет. Хватает — скобок нет, кнопка есть."""
    from web.main import _build_adventure_view
    state = _state_for_adventure()
    state.adventure.counters = {n: 3 for n in ('walk_easy', 'walk_normal', 'walk_hard', 'walk_15k',
                                               'walk_20k', 'walk_25k')}
    state.steps.today = 100
    state.steps.can_use = 100
    state.energy = 3
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_ADV).text
    easy = next(a for a in _build_adventure_view(game.state)["adventures"] if a["name"] == "walk_easy")
    pane = body.split('data-map-pane="walk_easy"', 1)[1].split('data-map-pane="', 1)[0]
    rates = pane.split('walk-rates-card">', 1)[1].split('</span>\n                </span>', 1)[0]
    steps = f'{easy["cost_steps"]:,}'.replace(",", " ")
    # 2 500 шагов при 100 в запасе: не хватает 2 400 → коротко «2.4к».
    assert easy["missing"]["steps"] == easy["cost_steps"] - 100
    assert f'class="rate-short">{_emo("🏃")} {steps} (−{_wm_short(easy["missing"]["steps"])})</span>' in rates
    # Энергия — точным числом; проверяем на 30к: её цена выше любого запаса в тесте.
    import re
    far = body.split('data-map-pane="walk_30k"', 1)[1].split('data-map-pane="', 1)[0]
    assert re.search(r'class="rate-short"><span aria-hidden="true">🔋</span> \d+ \(−\d+\)</span>', far)
    assert 'Не хватает' not in pane and 'hx-post="/web/adventure/start"' not in pane

    state.steps.today = 50000
    state.steps.can_use = 50000
    state.energy = 60
    with TestClient(app) as client:
        ok = client.get("/status", headers=_V2_ADV).text
    pane = ok.split('data-map-pane="walk_easy"', 1)[1].split('data-map-pane="', 1)[0]
    assert '(−' not in pane and 'rate-short' not in pane
    assert 'hx-post="/web/adventure/start"' in pane


def test_session_modal_icons_come_from_shared_table_in_v2_only(tmp_path, monkeypatch):
    """0.2.9i — окно подробностей сессии (общее для обоих интерфейсов): в новом
    значки строк идут через общую таблицу (`v2icons`) — «Ставка/час» получает
    тот же мешочек, что шапка; в старом интерфейсе остаются эмодзи."""
    import web.main as wm
    state = _state_for_work()
    state.work.active = True
    state.work.work_type = 'watchman'
    state.work.salary = 2.0
    state.work.hours = 4
    state.work.start = datetime.now()
    state.work.end = datetime.now() + timedelta(hours=4)
    _setup_state(state)
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    (tmp_path / "icon-money.svg").write_text("<svg/>", encoding="utf-8")
    with TestClient(app) as client:
        new = client.get("/status", headers=_V2_HEADERS).text
        old = client.get("/status").text
    modal = new.split('id="modal-work-session"', 1)[1].split('</dialog>', 1)[0]
    assert 'icon-money.svg' in modal and '💰' not in modal
    assert '⏱ Прошло' in modal                          # нарисованного значка нет — остаётся эмодзи
    classic = old.split('id="modal-work-session"', 1)[1].split('</dialog>', 1)[0]
    assert '💰 Ставка/час' in classic and 'icon-money.svg' not in classic


def test_v2_work_hours_summary_uses_shared_icons(tmp_path, monkeypatch):
    """0.2.9g (ревью 08.12.2026) — итог выбора часов на «Работе» («7h · −1512 ·
    −34 · +20 $») берёт значки из общей таблицы: проверяем сам блок `.hours-sum`
    (прежний тест рендерил экран без формы часов)."""
    import web.main as wm
    _setup_state(_state_for_work())
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    for name in ("icon-steps", "icon-energy", "icon-money"):
        (tmp_path / f"{name}.svg").write_text("<svg/>", encoding="utf-8")
    with TestClient(app) as client:
        body = client.get("/status", headers={"X-2Walks-UI": "v2:work"}).text
    block = body.split('class="hours-sum"', 1)[1].split('</div>', 1)[0]
    for emoji, name in (("🏃", "icon-steps"), ("🔋", "icon-energy"), ("💰", "icon-money")):
        assert f'{name}.svg' in block and emoji not in block, name


def test_v2_map_window_closes_on_action_and_cleans_up():
    """0.2.9i (ревью 08.12.2026) — ПРОВЕРКА НАЛИЧИЯ (JS-раннера нет): окно прогулки
    закрывается при любом действии и когда окон на странице нет (прогулка
    идёт) — иначе полоска ресурсов оставалась поднятой, а окно открывалось само
    поверх итога; затемнение нажимается на iPhone; мёртвой «стороны карточки»
    в скрипте нет. Поведение проверено в браузере."""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / 'web' / 'static' / 'v2'
    js = (root / 'app.js').read_text(encoding='utf-8')
    css = (root / 'app.css').read_text(encoding='utf-8')
    gone = js.split('function applyMapPick()', 1)[1].split('var found = false;', 1)[0]
    assert 'mapPicked = null;' in gone and 'placeMapWindow(false);' in gone
    assert 'addEventListener("htmx:beforeSwap"' in js
    assert 'e.key === "Escape" && mapPicked' in js
    assert 'mapCardAt' not in js and 'is-top' not in js and '.is-top' not in css
    assert 'cursor: pointer' in css.split('\n.adv-backdrop {', 1)[1].split('}', 1)[0]
    assert 'opened.contains(tapAnchor.el)' in js


# ----- 4.53.4: второй сейв владельца («с нуля») и переключатель -----

from config import OWNER_SECOND_SAVE_ID as _SECOND
from players import OWNER_ID as _OWNER
from players import use_player as _use_player


def _new_save_client(client):
    client.cookies.set("2walks_save", _SECOND)
    return client


def _hdr(screen: str, player: str) -> dict:
    return {"X-2Walks-UI": "v2" if screen == "home" else f"v2:{screen}", "X-2Walks-Save": player}


def test_save_switch_sets_and_clears_cookie():
    """`POST /save/new` ставит cookie второго сейва, `POST /save/main` снимает;
    оба возвращают на главный. Неизвестный сейв — 404. GET сейв не переключает
    (ссылку браузер может загрузить заранее сам)."""
    _setup_state()
    with TestClient(app) as client:
        r = client.post("/save/new", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/"
        assert f"2walks_save={_SECOND}" in r.headers["set-cookie"]
        assert "HttpOnly" in r.headers["set-cookie"]
        r = client.post("/save/main", follow_redirects=False)
        assert r.status_code == 303
        assert "Max-Age=0" in r.headers["set-cookie"]
        assert client.post("/save/other", follow_redirects=False).status_code == 404
        assert client.get("/save/new", follow_redirects=False).status_code == 405


def test_new_save_starts_from_zero_and_does_not_touch_main_save():
    """Первое обращение ко второму сейву создаёт игру с нуля; основной сейв при
    этом не меняется, а действие во втором сейве в основной не попадает."""
    main = GameState.default_new_game()
    main.money = 5000.0
    main.gym.stamina = 7
    main.steps.today = 9000
    _setup_state(main)
    with TestClient(app) as client:
        assert "5 000.00" in client.get("/status", headers=_V2_HEADERS).text
        _new_save_client(client)
        body = client.get("/", headers=_V2_HEADERS).text
        assert 'class="save-switch is-new"' in body and 'action="/save/main"' in body
        assert f'"X-2Walks-Save": "{_SECOND}"' in body
        with _use_player(_SECOND):
            fresh = game.state
            assert fresh is not None and fresh is not main
            assert fresh.money == 0 and fresh.gym.stamina == 0 and fresh.inventory == []
            assert fresh.char_level.level == 0 and fresh.energy == 50
        r = client.post("/web/steps", data={"steps": "3000"}, headers=_hdr("home", _SECOND))
        assert r.status_code == 200
        with _use_player(_SECOND):
            assert game.state.steps.today == 3000
        assert game.state is main and main.steps.today == 9000 and main.money == 5000.0
        client.cookies.clear()
        body = client.get("/", headers=_V2_HEADERS).text
        assert 'class="save-switch"' in body and 'action="/save/new"' in body
        assert f'"X-2Walks-Save": "{_OWNER}"' in body


def test_new_save_has_bank_and_forge_locked_and_every_screen_renders():
    """У игрока с нуля Банк и Кузница закрыты, остальные локации — нет; ни один
    экран не падает на пустом сейве, и на каждом экране есть пометка сейва."""
    _setup_state()
    with TestClient(app) as client:
        _new_save_client(client)
        from web.main import (_V2_SCREENS, _build_adventure_view, _build_bank_view,
                              _build_forge_view)
        from web.main import _V2_OWNER_SCREENS
        for screen in _V2_SCREENS:
            r = client.get("/status", headers=_hdr(screen, _SECOND))
            assert r.status_code == 200, screen
            if screen != "home" and screen not in _V2_OWNER_SCREENS:
                assert 'class="save-mark"' in r.text, screen
        with _use_player(_SECOND):
            fresh = game.state
            assert _build_bank_view(fresh)["locked_reason"]
            assert _build_forge_view(fresh)["locked"] is True
            assert _build_adventure_view(fresh)["adventures"][0]["locked"] is False
        assert "bank-locked" in client.get("/status", headers=_hdr("bank", _SECOND)).text
        assert "bank-locked" in client.get("/status", headers=_hdr("forge", _SECOND)).text
        # Основной сейв пометки не показывает.
        client.cookies.clear()
        assert 'class="save-mark"' not in client.get("/status", headers=_hdr("work", _OWNER)).text


def test_first_day_from_zero_can_be_played():
    """Первый день с нуля проходится: шаги → смена сторожем → зарплата →
    первая тренировка → первая прогулка. Всё через те же адреса, что жмёт игрок."""
    from datetime import timedelta
    _setup_state()
    with TestClient(app) as client:
        _new_save_client(client)
        h = _hdr("home", _SECOND)
        assert client.post("/web/steps", data={"steps": "12000"}, headers=h).status_code == 200
        with _use_player(_SECOND):
            st = game.state
            assert st.steps.today == 12000 and st.money == 0
        # Смена: сторож, 6 часов (200 шагов и 4 энергии в час, 2 $ в час).
        r = client.post("/web/work/start", data={"work_type": "watchman", "hours": "6"}, headers=h)
        assert r.status_code == 200
        with _use_player(_SECOND):
            assert st.work.active is True and st.work.hours == 6
            st.work.end = datetime.now() - timedelta(seconds=1)      # смена закончилась
        client.get("/status", headers=h)                             # финализация
        with _use_player(_SECOND):
            assert st.work.active is False and st.money == 12.0
        # Первая тренировка: 1000 шагов, 5 энергии, 10 $ — денег со смены хватает.
        r = client.post("/web/gym/start", data={"skill_name": "stamina"}, headers=h)
        assert r.status_code == 200
        with _use_player(_SECOND):
            assert st.training.active is True and st.money == 2.0
        # Первая прогулка: 2500 шагов, 10 энергии.
        r = client.post("/web/adventure/start", data={"adv_name": "walk_easy"}, headers=h)
        assert r.status_code == 200
        with _use_player(_SECOND):
            assert st.adventure.active is True
            assert 11 <= st.energy <= 13          # 50 − 24 − 5 − 10, плюс восстановление за время теста
        assert game.state.steps.today == 0 and game.state.work.active is False   # основной не тронут


def test_unknown_cookie_value_is_the_owner():
    """Допустимое значение cookie одно; с любым другим запрос идёт за владельца
    и нового игрока не создаёт."""
    _setup_state()
    with TestClient(app) as client:
        client.cookies.set("2walks_save", "hacker")
        assert client.get("/status", headers=_V2_HEADERS).status_code == 200
        assert game.loaded_player_ids() == [_OWNER]


@pytest.mark.parametrize("cookie_player,page_player", [(_SECOND, _OWNER), (_OWNER, _SECOND)])
def test_page_of_other_save_is_reloaded_instead_of_acting(cookie_player, page_player):
    """Страница открыта для одного сейва, а выбран уже другой (переключили в
    другой вкладке): действие не выполняется, страница перезагружается. В обе
    стороны — иначе действие со страницы «с нуля» ушло бы в основной сейв."""
    main = GameState.default_new_game()
    _setup_state(main)
    with TestClient(app) as client:
        if cookie_player != _OWNER:
            _new_save_client(client)
        r = client.post("/web/steps", data={"steps": "4000"}, headers=_hdr("home", page_player))
        assert r.headers.get("HX-Refresh") == "true" and r.text == ""
        assert main.steps.today == 0
        assert game.loaded_player_ids() == [_OWNER]              # второй сейв не загружался и не менялся


def test_old_interface_page_also_names_its_save():
    """Старый интерфейс тоже называет свой сейв в запросах (та же защита от
    «чужой вкладки») и показывает пометку второго сейва."""
    _setup_state()
    with TestClient(app) as client:
        body = client.get("/classic").text
        assert f"""hx-headers='{{"X-2Walks-Save": "{_OWNER}"}}'""" in body and "Сейв «С нуля»" not in body
        _new_save_client(client)
        body = client.get("/classic").text
        assert f"""hx-headers='{{"X-2Walks-Save": "{_SECOND}"}}'""" in body and "Сейв «С нуля»" in body


def test_new_save_load_failure_is_503_and_switch_back_still_works(monkeypatch):
    """Сейв второго игрока не прочитан (сеть) — это отказ, а не «игра с нуля»
    поверх существующего сейва; вернуться к основному можно. Запрос страницы
    (htmx) получает команду перезагрузиться — так игрок увидит сообщение."""
    from google_sheets_db import GameStateRepo
    _setup_state()

    def failing_load(self):
        if self.sheet_name.endswith(_SECOND):
            raise RuntimeError("нет сети")
        return game.state.to_dict()

    monkeypatch.setattr(GameStateRepo, "load", failing_load)
    with TestClient(app) as client:
        _new_save_client(client)
        r = client.get("/")
        assert r.status_code == 503 and 'action="/save/main"' in r.text
        r = client.get("/status", headers={**_hdr("home", _SECOND), "HX-Request": "true"})
        assert r.status_code == 200 and r.headers.get("HX-Refresh") == "true"
        with _use_player(_SECOND):
            assert game.state is None
        assert client.post("/save/main", follow_redirects=False).status_code == 303
        assert client.get("/healthz").status_code == 200            # проверка живости от сейва не зависит


def test_empty_read_of_existing_save_does_not_start_from_zero(monkeypatch):
    """Пустой ответ при существующем листе (у листа есть метка времени) — отказ,
    а не игра с нуля."""
    from google_sheets_db import GameStateRepo
    _setup_state()
    monkeypatch.setattr(GameStateRepo, "load",
                        lambda self: {} if self.sheet_name.endswith(_SECOND) else game.state.to_dict())
    monkeypatch.setattr(GameStateRepo, "load_meta",
                        lambda self: 500.0 if self.sheet_name.endswith(_SECOND) else 0.0)
    with TestClient(app) as client:
        _new_save_client(client)
        assert client.get("/").status_code == 503
        with _use_player(_SECOND):
            assert game.state is None


def test_half_loaded_state_is_dropped(monkeypatch):
    """Загрузка упала на середине (состояние уже лежало в памяти): оно
    выбрасывается, следующий запрос загружает заново, а не играет недозагруженным."""
    import characteristics
    _setup_state()
    calls = {"n": 0}
    real = characteristics.apply_steps_log_max_merge

    def flaky(state):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("сбой посреди загрузки")
        return real(state)

    with TestClient(app) as client:
        _new_save_client(client)
        monkeypatch.setattr(characteristics, "apply_steps_log_max_merge", flaky)
        assert client.get("/").status_code == 503
        with _use_player(_SECOND):
            assert game.state is None
        assert client.get("/").status_code == 200
        with _use_player(_SECOND):
            assert game.state is not None


def test_new_save_loads_existing_sheet(monkeypatch):
    """Если у второго сейва уже есть лист — загружается он, а не игра с нуля."""
    from google_sheets_db import GameStateRepo
    _setup_state()
    saved = GameState.default_new_game()
    saved.money = 42.0
    saved.date_last_enter = str(datetime.now().date())
    saved.last_modified = 10.0
    blob = saved.to_dict()
    monkeypatch.setattr(GameStateRepo, "load",
                        lambda self: dict(blob) if self.sheet_name.endswith(_SECOND) else game.state.to_dict())
    with TestClient(app) as client:
        _new_save_client(client)
        assert client.get("/status", headers=_hdr("home", _SECOND)).status_code == 200
        with _use_player(_SECOND):
            assert game.state.money == 42.0


def test_players_list_failure_does_not_block_play(monkeypatch):
    """Список игроков справочный: сбой при его чтении игре не мешает."""
    from google_sheets_db import PlayersRepo
    _setup_state()
    monkeypatch.setattr(PlayersRepo, "all", lambda self: (_ for _ in ()).throw(RuntimeError("нет сети")))
    with TestClient(app) as client:
        _new_save_client(client)
        assert client.get("/status", headers=_hdr("home", _SECOND)).status_code == 200
        with _use_player(_SECOND):
            assert game.state is not None


def test_deleted_sheet_means_from_zero_even_with_local_copy(monkeypatch, tmp_path):
    """Сброс второго сейва = удалить его лист: локальная копия на сервере его не
    возвращает."""
    import json
    import storage
    from google_sheets_db import GameStateRepo
    _setup_state()
    old = GameState.default_new_game()
    old.money = 999.0
    old.last_modified = 50.0
    folder = tmp_path / _SECOND
    folder.mkdir()
    (folder / "state.json").write_text(json.dumps(old.to_dict(), default=str), encoding="utf-8")
    monkeypatch.setattr(storage, "PLAYERS_DIR", str(tmp_path))
    monkeypatch.setattr(GameStateRepo, "load",
                        lambda self: {} if self.sheet_name.endswith(_SECOND) else game.state.to_dict())
    with TestClient(app) as client:
        _new_save_client(client)
        assert client.get("/status", headers=_hdr("home", _SECOND)).status_code == 200
        with _use_player(_SECOND):
            assert game.state.money == 0 and game.state.last_modified == 0.0


def test_v2_gym_group_header_shows_picture_when_present(tmp_path, monkeypatch):
    """Заголовок группы навыков: есть картинка `gym-group-<группа>` — она во всю
    рамку; нет — эмодзи, как раньше."""
    import web.main as wm
    _setup_state()
    with TestClient(app) as client:
        page = client.get("/status", headers={"X-2Walks-UI": "v2:gym"}).text
        assert "gym-group-" not in page and "💪" in page
        monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
        (tmp_path / "gym-group-body.webp").write_bytes(b"x")
        page = client.get("/status", headers={"X-2Walks-UI": "v2:gym"}).text
        assert 'vac-art vac-art-gym"><img src="/static/v2/img/gym-group-body.webp' in page
        assert "gym-group-steps" not in page          # у группы без картинки — эмодзи


def test_compact_session_cards_keep_the_picture_and_use_the_short_timer():
    """Две идущие сессии на главном: карточки узкие, но картинка в разметке есть
    (стили ставят её квадратом в правый верхний угол), а общий скрипт умеет короткую запись времени
    только для таких карточек. JS-раннера в проекте нет – саму запись проверять
    в браузере (см. docs/web_v2.md)."""
    from pathlib import Path

    import web.main as wm
    state = GameState()
    now = datetime.now()
    state.work.active, state.work.work_type, state.work.salary, state.work.hours = True, "watchman", 2, 8
    state.work.start, state.work.end = now, now + timedelta(days=8)
    state.training.active, state.training.skill_name = True, "stamina"
    state.training.timestamp, state.training.time_end = now.timestamp(), now + timedelta(days=1)
    _setup_state(state)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    assert 'class="sessions sessions-compact"' in body
    cards = body.split('id="active-sessions"', 1)[1].split("</section>", 1)[0]
    assert cards.count('class="session-art"') == 2 and cards.count("data-end-ts=") >= 2
    root = Path(wm.__file__).parent
    script = (root / "templates" / "_scripts.html").read_text(encoding="utf-8")
    assert "function formatRemainingShort(" in script
    # Короткая запись – только у таймера карточки: окна сессий лежат в том же
    # блоке .sessions-compact, но обязаны показывать полную запись.
    assert 'el.closest(".sessions-compact .session-timer")' in script
    assert "<dialog" in cards                                         # окна и правда внутри блока
    for dialog in re.findall(r"<dialog.*?</dialog>", cards, re.S):
        assert "data-end-ts=" not in dialog or 'class="session-timer"' not in dialog
    assert len(re.findall(r'class="session-timer">.*?data-end-ts=', cards, re.S)) == 2
    assert "function formatRemaining(" in script                      # полная запись остаётся для всего остального
    css = (root / "static" / "v2" / "app.css").read_text(encoding="utf-8")
    block = css[css.index("@media (max-width: 899px) {   /* тот же порог"):css.index("Плитки локаций")]
    assert not re.search(r"\.sessions-compact \.session-art\s*\{[^}]*display:\s*none", block)
    # Полоса и процент – в одном ряду сетки (без явного ряда процент вставал над полосой).
    assert re.search(r"\.sessions-compact \.session \.bar \{[^}]*grid-row: 3", block)
    assert re.search(r"\.sessions-compact \.session-pct \{[^}]*grid-row: 3", block)
    # Порог узкого экрана один и тот же в стилях и в скрипте.
    assert 'window.matchMedia("(max-width: 899px)")' in script


def test_short_timer_text_by_running_the_script():
    """Короткая запись времени для узких карточек – исполняем саму функцию из
    общего скрипта (нужен node; без него тест пропускается)."""
    import json
    import shutil
    import subprocess
    from pathlib import Path

    import web.main as wm
    node = shutil.which("node")
    if not node:
        pytest.skip("node не установлен")
    script = (Path(wm.__file__).parent / "templates" / "_scripts.html").read_text(encoding="utf-8")
    consts = "".join(re.findall(r"^\s*const _SEC_\w+ = [^\n]+\n", script, re.M))
    full = script[script.index("function formatRemaining("):script.index("// Короткая запись")]
    short = script[script.index("function formatRemainingShort("):script.index("const _compactCards")]
    day = 86400
    cases = {
        0: "0:00:00", -5: "0:00:00", 3661: "1:01:01", day - 1: "23:59:59", day: "1д 0:00:00",
        8 * day + 16 * 3600 + 65: "8д 16:01:05", 10 * day - 1: "9д 23:59:59", 10 * day: "10д 0:00",
        23 * day + 15 * 3600 + 50 * 60 + 18: "23д 15:50", 100 * day - 1: "99д 23:59",
        100 * day: "100д 0ч", 365 * day + 23 * 3600 + 59: "365д 23ч",
    }
    code = consts + full + short + f"""
const cases = {json.dumps({str(k): v for k, v in cases.items()}, ensure_ascii=False)};
const bad = Object.entries(cases).filter(([s, want]) => formatRemainingShort(Number(s)) !== want)
    .map(([s, want]) => s + ': ' + formatRemainingShort(Number(s)) + ' вместо ' + want);
// Полная запись не тронута – она обязана совпадать с консольной игрой.
if (formatRemaining(8 * 86400 + 16 * 3600 + 65) !== '1 нед 1 д 16:01:05') bad.push('formatRemaining изменилась');
console.log(JSON.stringify(bad));
"""
    out = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == []


def test_every_page_shell_links_the_app_icon():
    """0.3.0n: значок игры (домашний экран iPhone и вкладка браузера) –
    картинка-файл; его подключают все три каркаса страниц, оба файла лежат на
    диске, квадратные и без прозрачности (на прозрачном iPhone ставит чёрный)."""
    import struct
    from pathlib import Path

    import web.main as wm
    root = Path(wm.__file__).parent
    for shell in ("v2/shell.html", "v2/auth.html", "dashboard.html"):
        text = (root / "templates" / shell).read_text(encoding="utf-8")
        assert 'rel="apple-touch-icon" href="/static/apple-touch-icon.png"' in text, shell
        assert 'rel="icon" type="image/png" href="/static/favicon.png"' in text, shell
        assert "data:image/svg+xml" not in text, shell
    for name, size in (("apple-touch-icon.png", 180), ("favicon.png", 96)):
        data = (root / "static" / name).read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n", name
        width, height = struct.unpack(">II", data[16:24])
        assert (width, height) == (size, size), name
        # Тип цвета PNG: 2 – RGB без прозрачности.
        assert data[25] == 2, name
    with TestClient(app) as client:
        assert client.get("/static/favicon.png").status_code == 200


def test_v2_logout_still_asks_on_a_browser_without_dialog():
    """Ревью 0.3.0m: старый браузер (iPhone до 15.4) окно игры открыть не может.
    У htmx-форм остаётся окно браузера, а обычная форма выхода уходила бы без
    вопроса – скрипт обязан спросить сам и отменить отправку при отказе."""
    import json
    import shutil
    import subprocess
    from pathlib import Path

    import web.main as wm
    node = shutil.which("node")
    if not node:
        pytest.skip("node не установлен")
    script = (Path(wm.__file__).parent / "static" / "v2" / "app.js").read_text(encoding="utf-8")
    block = script[script.rindex("(function () {\n    var dlg = document.getElementById(\"confirm-dialog\")"):]
    code = """
const handlers = [];
const asked = [];
let answer = false;
global.window = { confirm: (q) => { asked.push(q); return answer; } };
global.document = {
    getElementById: () => ({}),                      // <dialog> без showModal
    addEventListener: (type, fn) => { if (type === 'submit') handlers.push(fn); },
    body: { addEventListener() {} },
};
""" + block + """
const submit = (form) => { let stopped = false; handlers.forEach((fn) => fn({ target: form, preventDefault() { stopped = true; } })); return stopped; };
const logout = { hasAttribute: (a) => a === 'data-confirm-form', getAttribute: () => 'Выйти?' };
const plain = { hasAttribute: () => false, getAttribute: () => null };
const out = {};
answer = false; out.refused = submit(logout);
answer = true; out.agreed = submit(logout);
out.plain = submit(plain);
out.asked = asked;
console.log(JSON.stringify(out));
"""
    out = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == {"refused": True, "agreed": False, "plain": False,
                                      "asked": ["Выйти?", "Выйти?"]}


def test_v2_home_has_a_refresh_button_for_every_player():
    """0.3.0o (просьба владельца): в шапке главного – кнопка «Обновить данные»
    (в игре, открытой с домашнего экрана, обновить больше нечем). Она не форма:
    сверку с сервером запускает общий скрипт. На экранах локаций её нет."""
    _setup_state()
    with TestClient(app) as client:
        home = client.get("/status", headers=_V2_HEADERS).text
        gym = client.get("/status", headers=_V2_GYM).text
        # Тот же адрес, что зовёт кнопка, отдаёт главный экран вместе с ней.
        synced = client.get("/reload", headers=_V2_HEADERS).text
    head = home.split('<header class="topbar">', 1)[1].split("</header>", 1)[0]
    button = re.search(r'<button type="button" class="refresh-btn" data-refresh[^>]*>', head)
    assert button and 'aria-label="Обновить данные"' in button.group(0)
    # Стоит перед переключателем сейвов (слева от него) и не зависит от него.
    if "save-switch-form" in head:
        assert head.index("data-refresh") < head.index("save-switch-form")
    assert "data-refresh" not in gym
    assert "data-refresh" in synced


def test_v2_refresh_button_syncs_with_the_server_but_not_during_an_action():
    """Нажатие – GET /reload в #status-bar с меткой экрана, под блоком
    `reloading`; пока уходит действие игрока или идёт синхронизация – ничего."""
    import json
    import shutil
    import subprocess
    from pathlib import Path

    import web.main as wm
    node = shutil.which("node")
    if not node:
        pytest.skip("node не установлен")
    script = (Path(wm.__file__).parent / "templates" / "_scripts.html").read_text(encoding="utf-8")
    sync = script[script.index("    function syncNow(path) {"):script.index("    /* Кнопка «Обновить» (0.3.0o)")]
    click = script[script.index('    document.addEventListener("click", (e) => {\n        const btn = e.target && e.target.closest && e.target.closest("[data-refresh]");'):]
    click = click[:click.index("\n    });\n") + len("\n    });\n")]
    code = """
const handlers = [];
const calls = [];
const classes = new Set();
let mutationInFlight = false;
let armed = 0;
const overlay = { textContent: '' };
const syncPending = () => classes.has('reloading');
const armSyncGuardTimer = () => { armed += 1; };
const htmx = { ajax: (verb, path, opts) => calls.push([verb, path, opts.target, opts.swap, opts.headers['X-2Walks-UI']]) };
const document = {
    addEventListener: (type, fn) => { if (type === 'click') handlers.push(fn); },
    getElementById: () => overlay,
    body: { classList: { add: (c) => classes.add(c), contains: (c) => classes.has(c) },
            getAttribute: () => '{"X-2Walks-UI": "v2"}' },
};
""" + sync + click + """
const press = (hit) => handlers.forEach((fn) => fn({ target: { closest: (sel) => (hit && sel === '[data-refresh]' ? {} : null) }, preventDefault() {} }));
press(false);                                    // мимо кнопки
press(true);                                     // по кнопке
press(true);                                     // синхронизация уже идёт
classes.clear(); mutationInFlight = true; press(true);   // уходит действие игрока
console.log(JSON.stringify({ calls, armed, text: overlay.textContent }));
"""
    out = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == {
        "calls": [["GET", "/reload", "#status-bar", "innerHTML", "v2"]],
        "armed": 1, "text": "Синхронизирую данные…",
    }


# ---------- Журнал событий (0.3.0o) ----------
_V2_JOURNAL = {"X-2Walks-UI": "v2:journal"}


def _journal_event(event_type: str, ts: float, user_id: str = "alex", **payload) -> dict:
    return {"ts": ts, "type": event_type, "user_id": user_id, "payload": payload}


def _journal_source(monkeypatch, events: list, total=None) -> dict:
    """Подменяет чтение листа истории; считает обращения."""
    import web.main as wm
    calls = {"n": 0}

    def fake():
        calls["n"] += 1
        return list(events), (len(events) if total is None else total)

    monkeypatch.setattr(wm, "_journal_sheet_events", fake)
    return calls


def test_v2_journal_reads_the_sheet_through_storage(monkeypatch):
    """Чтение таблицы – только через `storage` (он отдаёт события одного игрока),
    с начала истории. Этому тесту conftest чтение таблицы не подменяет."""
    import time as _time
    import storage
    import web.main as wm
    asked = []

    def fake(since_ts):
        asked.append(since_ts)
        return [_journal_event("level_up", _time.time(), from_level=1, to_level=2)], 3

    monkeypatch.setattr(storage, "history_since_with_total", fake)
    assert [e["type"] for e in wm._journal_events(fetch=True)] == ["level_up"]
    assert asked == [0]


def test_v2_journal_rows_speak_the_language_of_the_game():
    """Строки журнала – словами экранов игры, а не консольной версии
    («Сторож», «Обучение 11 → 12», плашка грейда), служебное в журнал не идёт."""
    from web.main import _v2_journal_row

    def row(event_type, **payload):
        return _v2_journal_row({"ts": 1.0, "type": event_type, "payload": payload})

    work = row("work_done", vacancy="watchman", hours=759, salary=6072.0)
    assert (work["kind"], work["title"], work["detail"], work["amount"]) == (
        "done", "Смена завершена", "Сторож · 31д 15ч (759ч)", "+6 072.00 $")
    assert work["notable"] is True
    skill = row("skill_upgraded", skill="inspiration", from_level=11, to_level=12)
    assert (skill["title"], skill["detail"]) == ("Навык прокачан", "Обучение 11 → 12")
    # Старое имя навыка без «_skill» тоже узнаётся.
    assert row("skill_upgraded", skill="energy_max", from_level=1, to_level=2)["detail"] == "Energy Max 1 → 2"
    drop = row("drop", adventure="walk_hard", item_type="ring", grade="a-grade",
               characteristic="luck", bonus=4, quality=71.0, price=106)
    assert (drop["kind"], drop["title"], drop["detail"]) == ("find", "Находка", "Кольцо · Luck +4 · качество 71.00")
    assert (drop["grade"], drop["grade_class"]) == ("A", "grade-a")
    backpack = row("drop", item_type="backpack", grade="b-grade", characteristic="backpack_capacity", bonus=4)
    assert backpack["detail"] == "Рюкзак · +4 слотов"
    junk = row("junk_sold", adventure="walk_hard", name="Потёртый компас", price=38.4)
    assert (junk["title"], junk["detail"], junk["amount"]) == ("Вещь на продажу", "Потёртый компас", "+38.40 $")
    craft = row("item_crafted", item_type="necklace", characteristic="stamina", from_grade="s-grade",
                to_grade="s+grade", new_quality=57.68)
    assert (craft["kind"], craft["detail"], craft["grade"]) == ("forge", "Ожерелье · Stamina · качество 57.68", "S+")
    repair = row("item_repaired", item_type="helmet", grade="s-grade", from_quality=18.2, to_quality=23.25)
    assert repair["detail"] == "Шлем · качество 18.20 → 23.25"
    deposit = row("deposit", amount=500, balance_after=1512.54)
    assert (deposit["kind"], deposit["title"], deposit["detail"], deposit["amount"]) == (
        "bank", "Депозит пополнен", "на счёте 1 512.54 $", "−500.00 $")   # из кошелька ушло
    assert row("withdraw", amount=100, balance_after=516.11)["amount"] == "+100.00 $"
    assert row("take_loan", amount=300, debt_after=300.0)["amount"] == "+300.00 $"
    assert deposit["notable"] is False                # своё действие – не «пропущенное»
    assert row("repay_loan", amount=100, debt_after=0.0, closed=True)["title"] == "Кредит закрыт"
    assert row("repay_loan", amount=100, debt_after=50.0)["title"] == "Платёж по кредиту"
    assert row("adventure_done", name="walk_hard")["detail"] == "Прогулка в лес"
    assert row("level_up", from_level=13, to_level=14)["detail"] == "Уровень 13 → 14"
    sold = row("item_sold", item_type="shoes", grade="c-grade", characteristic="stamina", bonus=1, refund=12.5)
    assert (sold["kind"], sold["amount"]) == ("trade", "+12.50 $")
    # Мелочи – отдельный вид, во вкладке «Все».
    assert row("work_extend", vacancy="watchman", added_hours=1, total_hours=759)["kind"] == "minor"
    assert row("steps_set", previous=0, value=12500, source="web")["detail"] == "0 → 12 500"
    # Служебное и незнакомое – не показываем; кривые поля экран не роняют.
    for hidden in ("save", "sync_conflict", "item_equipped", "item_unequipped", "item_restored", "что-то новое"):
        assert row(hidden) is None, hidden
    assert _v2_journal_row({"ts": 1.0, "type": "work_done", "payload": "не словарь"}) is None
    assert row("work_done")["detail"] == "0ч"


def test_v2_journal_picture_name_never_comes_from_the_event(tmp_path, monkeypatch):
    """Картинка строки – только по известным таблицам: поле события в путь файла
    не подставляется, даже если такой файл существует."""
    import web.main as wm
    img = tmp_path / "img"
    img.mkdir()
    (img / "item-ring.webp").write_bytes(b"x")
    (tmp_path / "secret.webp").write_bytes(b"x")
    (img / "session-work-evil.webp").write_bytes(b"x")
    monkeypatch.setattr(wm, "_V2_IMG_DIR", img)

    def picture(event_type, **payload):
        return wm._v2_journal_row({"ts": 1.0, "type": event_type, "payload": payload})["img"]

    assert picture("drop", item_type="ring", grade="a-grade").startswith("/static/v2/img/item-ring.webp")
    assert picture("drop", item_type="../secret", grade="a-grade") is None
    assert picture("work_done", vacancy="evil", hours=1, salary=1) is None
    assert picture("junk_sold", name="../secret", price=1) is None


def test_v2_journal_reads_the_players_own_history_file(tmp_path, monkeypatch):
    """Запасной источник – файл истории ИГРОКА (через `storage.local_path`):
    у каждого свой; битые строки и оборванные байты пропускаются."""
    import json
    import storage
    import web.main as wm

    def path_for(default_path, create_dir=False):
        return str(tmp_path / f"{wm.current_player_id()}-{default_path}")

    monkeypatch.setattr(storage, "local_path", path_for)
    mine = json.dumps(_journal_event("work_done", 5.0, vacancy="watchman", hours=1, salary=1.0), ensure_ascii=False)
    foreign = json.dumps(_journal_event("work_done", 6.0, user_id="misha", vacancy="factory", hours=1, salary=1.0))
    other = json.dumps(_journal_event("level_up", 7.0, user_id=_SECOND, from_level=1, to_level=2))
    (tmp_path / f"{_OWNER}-history.jsonl").write_bytes(
        (mine + "\n" + "не json\n" + "[1, 2]\n" + "\n" + foreign + "\n").encode("utf-8") + b'{"ts": 9, "type": "\xd0\n')
    (tmp_path / f"{_SECOND}-history.jsonl").write_text(other + "\n", encoding="utf-8")
    assert [e["ts"] for e in wm._journal_local_events()] == [5.0]
    with _use_player(_SECOND):
        assert [e["type"] for e in wm._journal_local_events()] == ["level_up"]
    with _use_player("newcomer"):
        assert wm._journal_local_events() == []               # файла нет – пусто, не ошибка


def test_v2_journal_trouble_never_breaks_the_screens(monkeypatch):
    """Журнал только показывает: кривые события и сбой чтения не роняют ни сам
    экран, ни «Настройки» со счётчиком, ни остальные."""
    import time as _time
    import web.main as wm
    now = _time.time()
    crooked = [
        "не событие", None, 42,
        {"ts": "вчера", "type": "work_done", "payload": {}},
        {"ts": now - 5, "type": ["список"], "payload": {}},
        _journal_event("drop", now - 4, item_type="ring", grade=["a-grade"], characteristic="luck", bonus=4),
        _journal_event("work_done", now - 3, vacancy="watchman", hours="много", salary="?"),
        _journal_event("skill_upgraded", 1e18, skill="stamina", from_level=1, to_level=2),
        _journal_event("level_up", now - 1, from_level=1, to_level=2),
    ]
    monkeypatch.setattr(wm, "_journal_local_events", lambda: crooked)
    _journal_source(monkeypatch, crooked)
    _setup_state()
    with TestClient(app) as client:
        journal = client.get("/status", headers=_V2_JOURNAL)
        home = client.get("/status", headers={"X-2Walks-UI": "v2:settings"})
    assert journal.status_code == 200 and home.status_code == 200
    assert "Новый уровень" in journal.text
    # Источник падает целиком – экраны живы, просто без счётчика.
    wm._journal_cache.clear()

    def boom():
        raise RuntimeError("файл истории не читается")

    monkeypatch.setattr(wm, "_journal_local_events", boom)
    with TestClient(app) as client:
        home = client.get("/status", headers={"X-2Walks-UI": "v2:settings"})
        assert home.status_code == 200 and 'data-journal-notable=""' in home.text
        assert client.get("/status", headers=_V2_HEADERS).status_code == 200


def test_v2_journal_waits_a_minute_after_a_failed_read(monkeypatch):
    """Таблица лежит – не ждём сеть на каждом показе журнала: следующая попытка
    не раньше чем через минуту. Два разных события в один миг – две строки."""
    import time as _time
    import web.main as wm
    now = _time.time()
    calls = _journal_source(monkeypatch, [], total=0)
    monkeypatch.setattr(wm, "_journal_local_events", lambda: [
        _journal_event("deposit", now, amount=5, balance_after=5.0),
        _journal_event("deposit", now, amount=7, balance_after=12.0),
        _journal_event("deposit", now, amount=7, balance_after=12.0),      # тот же – повтор
    ])
    _setup_state()
    with TestClient(app) as client:
        client.get("/journal")                                  # полная страница – без сети
        body = client.get("/status", headers=_V2_JOURNAL).text
        client.get("/status", headers=_V2_JOURNAL)
        assert calls["n"] == 1
        wm._journal_cache[_OWNER]["at"] -= wm._JOURNAL_TTL_SEC + 1
        client.get("/status", headers=_V2_JOURNAL)
        assert calls["n"] == 2
    assert body.count("Депозит пополнен") == 2


def test_v2_journal_small_events_do_not_crowd_out_the_main_ones(monkeypatch):
    """Строк «главного» – до 400, мелочей – до 200 сверх того: сотни «+1 час к
    смене» не вытесняют завершённые смены из журнала."""
    import time as _time
    import web.main as wm
    now = _time.time()
    events = [_journal_event("work_extend", now - i, vacancy="watchman", added_hours=1, total_hours=i)
              for i in range(600)]
    events += [_journal_event("work_done", now - 1000 - i, vacancy="watchman", hours=i, salary=1.0)
               for i in range(450)]
    view = wm._build_v2_journal_view(wm._journal_newest(events))
    kinds = [row["kind"] for day in view["days"] for row in day["rows"]]
    assert kinds.count("minor") == wm._JOURNAL_MAX_MINOR_ROWS == 200
    assert kinds.count("done") == wm._JOURNAL_MAX_ROWS == 400
    assert view["count"] == 600


def test_v2_journal_script_marks_new_rows_and_remembers_the_view():
    """Скрипт журнала: важные строки позже отметки на устройстве – новые;
    открытие журнала отмечает всё просмотренным; первое открытие ничего не
    подсвечивает; вне журнала – счётчик на «Настройках»; фильтр и «ещё»."""
    import json
    import shutil
    import subprocess
    from pathlib import Path

    import web.main as wm
    node = shutil.which("node")
    if not node:
        pytest.skip("node не установлен")
    script = (Path(wm.__file__).parent / "static" / "v2" / "app.js").read_text(encoding="utf-8")
    block = script[script.rindex("/* ---------- Журнал событий (0.3.0o) ----------"):]
    code = r"""
function el(attrs, children) {
    const node = { attrs: attrs || {}, children: children || [], hidden: false, textContent: '', classes: new Set() };
    node.getAttribute = (name) => (name in node.attrs ? node.attrs[name] : null);
    node.setAttribute = (name, value) => { node.attrs[name] = value; };
    node.hasAttribute = (name) => name in node.attrs;
    node.classList = { toggle: (c, on) => (on ? node.classes.add(c) : node.classes.delete(c)),
                       add: (c) => node.classes.add(c), remove: (c) => node.classes.delete(c) };
    const match = (n, sel) => { const m = /^\[([\w-]+)(?:=(\w+))?\]$/.exec(sel); return m[1] in n.attrs && (m[2] === undefined || n.attrs[m[1]] === m[2]); };
    const walk = (n, sel, out) => { n.children.forEach((c) => { if (match(c, sel)) out.push(c); walk(c, sel, out); }); return out; };
    node.querySelectorAll = (sel) => walk(node, sel, []);
    node.querySelector = (sel) => walk(node, sel, [])[0] || null;
    node.closest = (sel) => (match(node, sel) ? node : null);
    return node;
}
const row = (ts, kind, notable) => el(Object.assign({ 'data-jr-row': '', 'data-jr-kind': kind, 'data-jr-ts': String(ts) }, notable ? { 'data-jr-notable': '' } : {}), [el({ 'data-jr-dot': '' })]);
function run(stored, page) {
    const store = new Map(stored === null ? [] : [['2walks.journal.seen:alex', String(stored)]]);
    const handlers = {};
    const body = el({ 'hx-headers': '{"X-2Walks-Save": "alex"}' }, page);
    body.addEventListener = (type, fn) => { handlers['body:' + type] = fn; };
    global.window = { localStorage: { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, v) } };
    global.document = { body, querySelector: body.querySelector, querySelectorAll: body.querySelectorAll,
                        addEventListener: (type, fn) => { handlers[type] = fn; } };
    BLOCK
    handlers.DOMContentLoaded();
    return { store, handlers, body, click: (node) => handlers.click({ target: node }) };
}
const journal = (rows) => el({ 'data-journal': '' }, [el({ 'data-jr-day': '' }, rows), el({ 'data-jr-more': '' }), el({ 'data-jr-empty': '' })]);
const isNew = (rows) => rows.map((r) => r.classes.has('jr-new'));
const out = {};

// 1. Первое открытие на устройстве: ничего не подсвечено, отметка = последнее важное.
let rows = [row(300, 'bank', false), row(200, 'done', true), row(100, 'find', true)];
let r = run(null, [journal(rows)]);
out.first = [isNew(rows), r.store.get('2walks.journal.seen:alex')];
// ...и после прихода свежего фрагмента с более поздним событием – тоже ничего.
rows.unshift(row(400, 'done', true)); r.body.children[0].children[0].children = rows; r.handlers['body:htmx:afterSwap']();
out.firstAfterSwap = [isNew(rows), r.store.get('2walks.journal.seen:alex')];

// 2. Отметка 100: новое – только важное позже неё; своё действие (банк) – нет.
rows = [row(300, 'bank', false), row(200, 'done', true), row(100, 'find', true)];
r = run(100, [journal(rows)]);
out.second = [isNew(rows), rows[1].children[0].hidden, rows[2].children[0].hidden, r.store.get('2walks.journal.seen:alex')];
// Подсветка держится, пока страница открыта (перерисовка её не снимает)...
r.handlers['body:htmx:afterSwap'](); out.secondKept = isNew(rows);
// ...а при следующем заходе её уже нет.
rows.forEach((x) => x.classes.clear()); r = run(Number(r.store.get('2walks.journal.seen:alex')), [journal(rows)]);
out.nextVisit = isNew(rows);

// 3. Вне журнала («Настройки»): счётчик, отметка не меняется.
const counter = el({ 'data-journal-count': '', 'data-journal-notable': '200,150,90' });
r = run(100, [counter]);
out.outside = [counter.hidden, counter.textContent, r.store.get('2walks.journal.seen:alex')];
// Первый заход на устройстве сразу на «Настройки»: старое новым не считаем.
const fresh = el({ 'data-journal-count': '', 'data-journal-notable': '200,150,90' });
r = run(null, [fresh]);
out.freshDevice = [fresh.hidden, r.store.get('2walks.journal.seen:alex')];
const one = el({ 'data-journal-count': '', 'data-journal-notable': '200,90' });
run(100, [one]); out.one = one.textContent;
const none = el({ 'data-journal-count': '', 'data-journal-notable': '90' });
run(100, [none]); out.none = [none.hidden, none.textContent];

// 3а. Новый игрок: журнал пуст – отметка всё равно ставится (0), и первое же
// событие при следующем заходе подсвечено. Вне журнала ноль не пишется.
r = run(null, [journal([])]);
out.newcomer = [r.store.get('2walks.journal.seen:alex')];
rows = [row(50, 'done', true)];
r = run(Number(r.store.get('2walks.journal.seen:alex')), [journal(rows)]);
out.newcomer.push(isNew(rows));
r = run(null, [el({ 'data-journal-count': '', 'data-journal-notable': '' })]);
out.newcomer.push(r.store.has('2walks.journal.seen:alex'));

// 4. Фильтр и «Показать ещё»: 60 главных + 5 мелочей.
rows = []; for (let i = 0; i < 60; i++) rows.push(row(1000 - i, i % 2 ? 'done' : 'bank', false));
for (let i = 0; i < 5; i++) rows.push(row(100 - i, 'minor', false));
const chips = ['main', 'bank', 'all'].map((k) => el({ 'data-jr-filter': k }));
r = run(1, [journal(rows)].concat(chips));
const shown = () => rows.filter((x) => !x.hidden).length;
const more = () => r.body.querySelector('[data-jr-more]').hidden;
out.filter = [[shown(), more()]];
r.click(r.body.querySelector('[data-jr-more]')); out.filter.push([shown(), more()]);
r.click(chips[2]); out.filter.push([shown(), more()]);
r.click(r.body.querySelector('[data-jr-more]')); out.filter.push([shown(), more()]);
r.click(chips[1]); out.filter.push([shown(), more(), chips[1].classes.has('is-on'), chips[0].classes.has('is-on')]);
out.firstRow = rows.filter((x) => x.classes.has('jr-first')).length;
console.log(JSON.stringify(out));
""".replace("BLOCK", block)
    out = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == {
        "first": [[False, False, False], "200"],
        "firstAfterSwap": [[False, False, False, False], "400"],
        "second": [[False, True, False], False, True, "200"],
        "secondKept": [False, True, False],
        "nextVisit": [False, False, False],
        "outside": [False, "2 новых", "100"],
        "freshDevice": [True, "200"],
        "one": "1 новое",
        "none": [True, ""],
        "newcomer": ["0", [True], False],
        "filter": [[50, False], [60, True], [50, False], [65, True], [30, True, True, False]],
        "firstRow": 1,
    }


def test_v2_journal_screen_lists_events_by_day_newest_first(monkeypatch):
    import time as _time
    now = _time.time()
    day = 86400
    events = [
        _journal_event("work_done", now - 60, vacancy="watchman", hours=8, salary=64.0),
        _journal_event("deposit", now - 120, amount=500, balance_after=1500.0),
        _journal_event("save", now - 130),
        _journal_event("skill_upgraded", now - day, skill="stamina", from_level=3, to_level=4),
        _journal_event("steps_set", now - 3 * day, previous=0, value=5000, source="web"),
    ]
    calls = _journal_source(monkeypatch, events)
    _setup_state()
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_JOURNAL).text
    assert calls["n"] == 1
    assert 'class="screen-title">Журнал</h1>' in body
    rows = re.findall(r'<li class="jr-row" data-jr-row data-jr-kind="(\w+)" data-jr-ts="([\d.]+)"( data-jr-notable)?>', body)
    assert [(kind, bool(notable)) for kind, _, notable in rows] == [
        ("done", True), ("bank", False), ("done", True), ("minor", False)]
    assert [float(ts) for _, ts, _ in rows] == sorted((float(ts) for _, ts, _ in rows), reverse=True)
    titles = re.findall(r'<h2 class="jr-day-title">([^<]+)</h2>', body)
    assert titles[:2] == ["Сегодня", "Вчера"] and len(titles) == 3 and re.fullmatch(r"\d{1,2} [а-я]+( \d{4})?", titles[2])
    assert "Смена завершена" in body and "Сторож · 8ч" in body and "<b>+64.00 $</b>" in body
    assert "Сохранение" not in body
    filters = re.findall(r'data-jr-filter="(\w+)"', body)
    assert filters == ["main", "done", "find", "forge", "bank", "all"]
    assert "data-jr-more" in body and "hx-post" not in body.split("data-journal>", 1)[1].split("</nav>", 1)[0]
    # Вкладка «Настройки» подсвечена: журнал открывают с неё.
    assert re.search(r'<a class="tab is-active" href="/settings"', body)


def test_v2_journal_page_opens_without_waiting_for_the_sheet(monkeypatch):
    """Полная страница рисуется из того, что уже в памяти; таблицу читает
    свежий фрагмент за ней, и не чаще раза в минуту."""
    import time as _time
    import web.main as wm
    events = [_journal_event("work_done", _time.time() - 60, vacancy="watchman", hours=8, salary=64.0)]
    calls = _journal_source(monkeypatch, events)
    _setup_state()
    with TestClient(app) as client:
        page = client.get("/journal")
        assert page.status_code == 200 and calls["n"] == 0
        assert "Здесь пока пусто" in page.text and '"X-2Walks-UI": "v2:journal"' in page.text
        fresh = client.get("/status", headers=_V2_JOURNAL).text
        assert calls["n"] == 1 and "Смена завершена" in fresh
        client.get("/status", headers=_V2_JOURNAL)
        assert calls["n"] == 1                               # моложе минуты – из памяти
        wm._journal_cache[_OWNER]["at"] -= wm._JOURNAL_TTL_SEC + 1
        client.get("/status", headers=_V2_JOURNAL)
        assert calls["n"] == 2
        # Другие экраны таблицу ради журнала не читают.
        client.get("/status", headers=_V2_HEADERS)
        client.get("/status", headers={"X-2Walks-UI": "v2:settings"})
        assert calls["n"] == 2


def test_v2_journal_adds_events_of_this_process_and_survives_a_dead_sheet(monkeypatch):
    import time as _time
    import history
    import web.main as wm
    now = _time.time()
    # Таблица недоступна (ноль прочитанных строк) – остаётся файл на сервере.
    calls = _journal_source(monkeypatch, [], total=0)
    monkeypatch.setattr(wm, "_journal_local_events",
                        lambda: [_journal_event("adventure_done", now - 500, name="walk_easy")])
    _setup_state()
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_JOURNAL).text
        assert calls["n"] == 1 and "Прогулка вокруг озера" in body
        # Событие, записанное сервером только что, видно без нового чтения таблицы.
        history._remember(_journal_event("skill_upgraded", now, skill="stamina", from_level=3, to_level=4))
        history._remember(_journal_event("work_done", now, user_id="misha", vacancy="factory", hours=1, salary=1.0))
        body = client.get("/status", headers=_V2_JOURNAL).text
    assert body.index("Навык прокачан") < body.index("Приключение пройдено")
    assert "Завод" not in body                               # чужое событие в журнал не попало
    # Таблица ожила, но одной записи в ней нет (запись «по возможности» не
    # прошла) – событие из файла сервера остаётся в журнале.
    _journal_source(monkeypatch, [_journal_event("level_up", now - 900, from_level=1, to_level=2)])
    wm._journal_cache[_OWNER]["at"] -= wm._JOURNAL_TTL_SEC + 1
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_JOURNAL).text
    assert "Новый уровень" in body and "Прогулка вокруг озера" in body
    # Повтор того же события из двух источников – одна строка.
    monkeypatch.setattr(wm, "_journal_local_events",
                        lambda: [_journal_event("skill_upgraded", now, skill="stamina", from_level=3, to_level=4)])
    wm._journal_cache.clear()
    with TestClient(app) as client:
        assert client.get("/status", headers=_V2_JOURNAL).text.count("Навык прокачан") == 1


def test_v2_journal_is_kept_per_player(monkeypatch):
    """Каждый видит только свой журнал: запомненное для одного игрока другому не отдаётся."""
    import time as _time
    import web.main as wm
    now = _time.time()
    monkeypatch.setattr(wm, "_journal_local_events",
                        lambda: [_journal_event("work_done", now, vacancy="watchman", hours=8, salary=64.0)])
    assert [e["type"] for e in wm._journal_events(fetch=False)] == ["work_done"]
    monkeypatch.setattr(wm, "_journal_local_events", lambda: [])
    with _use_player(_SECOND):
        assert wm._journal_events(fetch=False) == []
    assert [e["type"] for e in wm._journal_events(fetch=False)] == ["work_done"]


def test_v2_settings_links_the_journal_and_the_gear_has_no_dot(monkeypatch):
    """На «Настройках» – карточка журнала с отметками времени важных событий
    (счётчик «N новых» считает браузер). Точки на вкладке-шестерёнке нет
    (убрана в 0.3.0q, решение владельца). Своё действие (депозит) важным не считается."""
    import time as _time
    import web.main as wm
    now = _time.time()
    monkeypatch.setattr(wm, "_journal_local_events", lambda: [
        _journal_event("deposit", now - 1, amount=5, balance_after=5.0),
        _journal_event("work_done", now - 10, vacancy="watchman", hours=8, salary=64.0),
        _journal_event("skill_upgraded", now - 20, skill="stamina", from_level=3, to_level=4),
    ])
    _setup_state()
    with TestClient(app) as client:
        settings = client.get("/status", headers={"X-2Walks-UI": "v2:settings"}).text
        home = client.get("/status", headers=_V2_HEADERS).text
        gym = client.get("/status", headers=_V2_GYM).text
    card = settings.split('id="st-journal"', 1)[1].split("</section>", 1)[0]
    assert 'href="/journal"' in card and "Журнал событий" in card
    marks = re.search(r'data-journal-notable="([^"]*)"', card).group(1).split(",")
    assert [round(float(m) - now) for m in marks] == [-10, -20]
    for body in (settings, home, gym):
        assert "data-journal-latest" not in body and "tab-dot" not in body


def test_history_remembers_events_of_this_process_per_player():
    import history
    history._remember({"ts": 1.0, "type": "save", "user_id": _OWNER, "payload": {}})
    history._remember({"ts": 2.0, "type": "save", "user_id": "misha", "payload": {}})
    assert [e["ts"] for e in history.recent_events()] == [1.0]
    assert [e["ts"] for e in history.recent_events("misha")] == [2.0]
    with _use_player(_SECOND):
        assert history.recent_events() == []
    for i in range(history._RECENT_LIMIT + 5):
        history._remember({"ts": float(i), "type": "save", "user_id": _OWNER, "payload": {}})
    assert len(history.recent_events()) == history._RECENT_LIMIT


def test_every_tab_has_a_picture_on_disk():
    """У каждой нижней вкладки есть свой значок-картинка: новая вкладка без
    картинки стояла бы с эмодзи среди нарисованных."""
    from pathlib import Path

    import web.main as wm
    folder = Path(wm.__file__).parent / "static" / "v2" / "img"
    _setup_state()
    with TestClient(app) as client:
        bar = client.get("/status", headers=_V2_HEADERS).text.split('class="tabbar"', 1)[1]
    keys = ["home"] + re.findall(r'href="/([a-z]+)"', bar)
    assert keys == ["home", "character", "inventory", "triumphs", "settings"]
    assert [key for key in keys if not (folder / f"tab-{key}.webp").exists()] == []


def test_every_gym_group_has_a_picture_on_disk():
    """У каждой группы из `_V2_GYM_GROUPS` есть своя картинка: новая группа без
    картинки стояла бы с эмодзи среди нарисованных."""
    from pathlib import Path

    import web.main as wm
    folder = Path(wm.__file__).parent / "static" / "v2" / "img"
    missing = [key for key, *_ in wm._V2_GYM_GROUPS if not list(folder.glob(f"gym-group-{key}.*"))]
    assert missing == []


def test_unclaimed_banner_wording():
    """Плашка о несобранных достижениях понятна новичку: у одного достижения —
    какая ступень и за что оно; у нескольких — сколько и какие; для печати —
    что это печать. Слова «закрытых» и числа в неверном падеже больше нет."""
    from triumphs_data import TRIUMPH_DESCRIPTIONS
    from web.main import _build_triumphs_view

    def view(entries):
        st = GameState.default_new_game()
        st.unclaimed_unlocks = entries
        return _build_triumphs_view(st)['unclaimed']

    one = view([{'triumph_id': 'dedicated', 'tier': 1, 'unlocked_ts': 1.0, 'kind': 'triumph'}])
    assert one['headline'] == 'Достижение выполнено'
    assert one['line'] == 'Dedicated – ступень 1 из 5' and one['desc'] == TRIUMPH_DESCRIPTIONS['dedicated']
    assert (one['award_name'], one['award_tier'], one['award_category']) == ('Dedicated', 'ступень 1 из 5', 'streak')

    several = view([{'triumph_id': t, 'tier': 1, 'unlocked_ts': 1.0, 'kind': 'triumph'}
                    for t in ('dedicated', 'marathoner', 'wayfarer', 'on_fire')])
    assert several['headline'] == 'Выполнено достижений: 4'
    assert several['line'] == 'Dedicated, Marathoner, Wayfarer и ещё 1' and several['desc'] == ''
    assert several['award_name'] == ''

    seal = view([{'triumph_id': 'steps', 'tier': 1, 'unlocked_ts': 1.0, 'kind': 'seal'}])
    assert seal['headline'] == 'Достижение выполнено' and seal['line'].startswith('Печать «')
    assert seal['award_name'].startswith('Печать «') and seal['award_category'] == 'steps' and seal['award_tier'] == ''

    _setup_state()
    game.state.unclaimed_unlocks = [{'triumph_id': 'dedicated', 'tier': 1, 'unlocked_ts': 1.0, 'kind': 'triumph'}]
    with TestClient(app) as client:
        home = client.get("/status", headers=_V2_HEADERS).text
        classic = client.get("/status").text
    for body in (home, classic):
        assert 'Достижение выполнено' in body and TRIUMPH_DESCRIPTIONS['dedicated'] in body
        assert 'закрытых' not in body
    assert 'Dedicated – ступень 1 из 5' in classic                 # старый интерфейс – одной строкой
    # Новый – наградой: медаль раздела «Серия», название и ступень отдельно.
    assert '<span class="note-award-name">Dedicated</span>' in home and '<small>ступень <b>1</b> из <b>5</b></small>' in home
    assert 'class="tr-medal tr-medal-grey"' in home and '--medal-bg: #ffe6c2' in home


def test_achievement_texts_use_short_dash():
    """Правило владельца: в текстах для игрока – короткое тире. Описания
    достижений и плашка о несобранных – уже переведены; длинное сюда не возвращать."""
    from triumphs_data import TRIUMPH_DESCRIPTIONS
    from web.main import _build_triumphs_view
    long_dash = "\u2014"
    assert [k for k, v in TRIUMPH_DESCRIPTIONS.items() if long_dash in v] == []
    st = GameState.default_new_game()
    st.unclaimed_unlocks = [{'triumph_id': 'dedicated', 'tier': 1, 'unlocked_ts': 1.0, 'kind': 'triumph'}]
    u = _build_triumphs_view(st)['unclaimed']
    assert long_dash not in u['headline'] + u['line'] + u['desc']


def test_v2_home_unclaimed_banner_for_several_keeps_separate_button():
    """Несколько достижений – текстовая плашка с кнопкой отдельной строкой (медаль
    и описание показать негде)."""
    state = GameState.default_new_game()
    state.unclaimed_unlocks = [{'triumph_id': t, 'tier': 1, 'unlocked_ts': 1.0, 'kind': 'triumph'}
                               for t in ('dedicated', 'marathoner')]
    _setup_state(state)
    with TestClient(app) as client:
        home = client.get("/status", headers=_V2_HEADERS).text
    banner = home.split('id="triumphs-unclaimed"', 1)[1].split('</section>', 1)[0]
    assert 'Выполнено достижений: 2' in banner and 'Dedicated, Marathoner' in banner
    assert 'note-award' not in banner
    assert '<a href="/triumphs#unclaimed" class="btn">Посмотреть и собрать</a>' in banner



def test_v2_inventory_tab_shows_backpack_fill_on_every_screen():
    """0.3.0j: на вкладке «Инвентарь» – «занято/вместимость», на всех экранах."""
    from bonus import backpack_capacity
    state = _state_for_character()
    state.inventory = [{"item_name": ["Кольцо"], "item_type": ["ring"], "grade": ["c-grade"],
                        "characteristic": ["luck"], "bonus": [1], "quality": [80.0], "price": [10]}
                       for _ in range(3)]
    _setup_state(state)
    expected = f'3/{backpack_capacity(state)}'
    with TestClient(app) as client:
        for screen in ("v2", "v2:bank", "v2:inventory", "v2:character"):
            text = client.get("/status", headers={"X-2Walks-UI": screen}).text
            assert text.count('class="tab-count"') == 1, screen
            tab = text.split('href="/inventory"', 1)[1].split('</a>', 1)[0]
            assert f'class="tab-count">{expected}<' in tab, screen


# ----- 0.3.0k: мусор – вещь на продажу вместо пустого захода -----

def _finish_empty_walk(monkeypatch, name, save_status="OK"):
    """Прогулка закончилась без экипировки: первый прогон грейда пуст, «что
    выпало бы» – S+ качества 80, процент цены 100%, имя – первое из списка."""
    import drop
    from web.main import _finalize_adventure_with_drop_capture
    state = _state_for_adventure()
    state.adventure.active = True
    state.adventure.name = name
    state.adventure.end_ts = datetime.now().timestamp() - 1
    _setup_state(state)
    seq = iter([None])
    monkeypatch.setattr(drop.Drop_Item, "one_item_random_grade", lambda self, hard, state: next(seq, 's+grade'))
    monkeypatch.setattr(drop.Drop_Item, "item_quality", lambda self, state: 80)
    monkeypatch.setattr(drop, "uniform", lambda a, b: 100.0)
    monkeypatch.setattr(drop, "choice", lambda names: names[0])
    monkeypatch.setattr("persistence.save_characteristic", lambda: save_status)
    money = state.money
    _finalize_adventure_with_drop_capture(state)
    return state, money


def test_finalize_empty_far_walk_sells_junk_and_shows_it(monkeypatch):
    import drop
    logged = []
    monkeypatch.setattr("history.log_event", lambda t, **p: logged.append(t))
    state, money = _finish_empty_walk(monkeypatch, 'walk_30k')
    assert 'junk_sold' in logged                                  # после успешного сохранения событие пишется
    assert state.money == pytest.approx(money + 200.0)             # 80 × 2.5 × 100%
    assert state.adventure.pity['walk_30k'] == 1                   # бонус за пустой заход сохраняется
    ev = [e for e in state.session_events if e.get('kind') == 'adventure_done'][-1]
    assert ev['drop'] is None and ev['junk'] == {'name': drop.JUNK_NAMES[0], 'price': 200.0}
    with TestClient(app) as client:
        new = client.get("/status", headers={"X-2Walks-UI": "v2"}).text
        old = client.get("/status").text
    for body in (new, old):
        assert 'Экипировки нет' in body and drop.JUNK_NAMES[0] in body
        assert 'продано за' in body and 'Находок нет' not in body
    # Новый интерфейс (0.3.0m): три строки – «Экипировки нет» / название / «продано за…».
    note = new.split('Экипировки нет</span>', 1)[1].split('</small>', 1)[0]
    assert note.startswith(f'<b>{drop.JUNK_NAMES[0]}</b><span class="junk-sold">продано за')
    assert '200.00' in note
    assert '200.00' in old.split('Экипировки нет. Нашли:', 1)[1].split('</small>', 1)[0]


def test_every_icon_in_emoji_table_has_a_picture_on_disk():
    """Каждому эмодзи из таблицы значков соответствует файл (0.3.0l): запись
    без картинки молча оставляла бы эмодзи среди рисованных значков."""
    from pathlib import Path

    import web.main as wm
    folder = Path(wm.__file__).parent / "static" / "v2" / "img"
    missing = [name for name in set(wm._V2_EMOJI_ICONS.values())
               if not any((folder / f"{name}.{ext}").exists() for ext in wm._V2_IMG_EXTENSIONS)]
    assert missing == []


def test_service_icons_replace_emojis_when_pictures_exist(monkeypatch, tmp_path):
    """Замок, пометка «сломан» и значок в заголовке сообщения – картинками;
    «⚠️» с вариантным селектором заменяется целиком."""
    import web.main as wm
    for name in ("ui-lock", "ui-broken", "ui-warn", "ui-hammer"):
        (tmp_path / f"{name}.webp").write_bytes(b"x")
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    out = str(wm._v2_icons(None, "⚠️ Нет связи · 🔒 закрыт · 🔨"))
    assert out.count('class="mini-ico"') == 3 and "\ufe0f" not in out
    assert "⚠" not in out and "🔒" not in out and "🔨" not in out
    assert str(wm._v2_icons(None, "🔒\ufe0f закрыт")).endswith('class="mini-ico"> закрыт')   # селектор не остаётся
    assert "ui-lock.webp" in wm._v2_emoji_img()["🔒"] and "ui-broken.webp" in wm._v2_emoji_img()["🛠"]


def test_locked_tile_badge_is_a_small_icon_when_picture_exists(monkeypatch, tmp_path):
    """Замок на плитке закрытой Кузницы – значок-картинка внутри плашки; в стилях
    есть правило, которое не даёт ему растянуться на всю плитку (ревью 0.3.0l:
    `.tile-art img` сильнее `.mini-ico`)."""
    from pathlib import Path

    import web.main as wm
    (tmp_path / "ui-lock.webp").write_bytes(b"x")
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    _setup_state()                                                  # навыков кузницы нет → закрыта
    with TestClient(app) as client:
        home = client.get("/status", headers=_V2_HEADERS).text
    badge = home.split('class="tile-badge">', 1)[1].split('</span>', 1)[0]
    assert 'ui-lock.webp' in badge and 'class="mini-ico"' in badge and '🔒' not in badge
    css = (Path(wm.__file__).parent / "static" / "v2" / "app.css").read_text(encoding="utf-8")
    rule = css.split('.tile-art .mini-ico, .adv-cover .mini-ico, .vac-art .mini-ico, .map-dot .mini-ico, .journey-end .mini-ico {', 1)[1].split('}', 1)[0]
    assert 'position: static !important' in rule and 'filter: none !important' in rule


def test_every_junk_name_has_a_picture_on_disk():
    """У каждой вещи на продажу своя картинка (0.3.0l): новое название без
    картинки показывалось бы эмодзи среди нарисованных."""
    from pathlib import Path

    import drop
    import web.main as wm
    folder = Path(wm.__file__).parent / "static" / "v2" / "img"
    assert set(wm._V2_JUNK_IMAGES) == set(drop.JUNK_NAMES)
    assert [f for f in wm._V2_JUNK_IMAGES.values() if not (folder / f"{f}.webp").exists()] == []


def test_junk_notice_shows_picture_when_it_exists(monkeypatch, tmp_path):
    import drop
    import web.main as wm
    state, _ = _finish_empty_walk(monkeypatch, 'walk_30k')
    (tmp_path / "junk-coin.webp").write_bytes(b"x")
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    assert drop.JUNK_NAMES[0] == 'Старая монета'
    with TestClient(app) as client:
        new = client.get("/status", headers={"X-2Walks-UI": "v2"}).text
    block = new.split('class="note-junk"', 1)[1].split('</div>', 1)[0]
    assert '/static/v2/img/junk-coin.webp' in block and 'Старая монета' in block and '200.00' in block
    assert '🪙' not in new                                         # картинка вместо эмодзи
    ev = [e for e in state.session_events if e.get('kind') == 'adventure_done'][-1]
    assert 'img' not in ev['junk']                                 # событие в памяти не трогаем
    assert wm._v2_junk_img('Чего нет в таблице') is None


def test_classic_walk_list_shows_junk_chance_only_on_junk_walks():
    from web.main import _build_adventure_view
    state = _state_for_adventure()
    state.adventure.counters.update({'walk_easy': 1, 'walk_normal': 1, 'walk_hard': 1})
    _setup_state(state)
    view = {a['name']: a for a in _build_adventure_view(state)['adventures']}
    assert view['walk_normal']['junk_pct'] is None and view['walk_hard']['junk_pct'].endswith('%')
    with TestClient(app) as client:
        body = client.get("/status").text
    assert body.count('иначе вещь на продажу [') == 2             # «Лес» и 15к открыты, дальше – замок


def test_finalize_empty_short_walk_still_says_nothing_found(monkeypatch):
    state, money = _finish_empty_walk(monkeypatch, 'walk_easy')
    assert state.money == money
    ev = [e for e in state.session_events if e.get('kind') == 'adventure_done'][-1]
    assert ev['junk'] is None
    with TestClient(app) as client:
        assert 'Находок нет' in client.get("/status", headers={"X-2Walks-UI": "v2"}).text


def test_finalize_junk_is_rolled_back_on_stale(monkeypatch):
    """Сохранение не прошло – деньги за мусор не остаются, события нет."""
    logged = []
    monkeypatch.setattr("history.log_event", lambda t, **p: logged.append(t))
    state, money = _finish_empty_walk(monkeypatch, 'walk_30k', save_status="STALE")
    assert state.money == money and state.adventure.active is True
    assert state.adventure.pity.get('walk_30k', 0) == 0
    assert 'junk_sold' not in logged
    assert not [e for e in state.session_events if e.get('kind') == 'adventure_done']


def test_v2_adventure_odds_show_junk_row_only_on_junk_walks():
    from web.main import _v2_adventure_odds
    state = _state_for_adventure()
    far = _v2_adventure_odds(state, 'walk_20k')['rows']
    assert far[-1]['label'] == 'Вещь на продажу' and far[-1].get('junk') and far[-2]['total']
    # Экипировка + вещь на продажу = 100%: пустого захода нет.
    assert float(far[-1]['now'].rstrip('%')) + float(far[-2]['now'].rstrip('%')) == pytest.approx(100.0, abs=0.011)
    # Один грейд (30к): итог повторял бы строку грейда – его заменяет строка мусора,
    # окно прогулки не становится выше.
    one = _v2_adventure_odds(state, 'walk_30k')['rows']
    assert [bool(r.get('total')) for r in one] == [False, False] and one[-1].get('junk')
    assert len(one) == 2
    assert all(not r.get('junk') for r in _v2_adventure_odds(state, 'walk_normal')['rows'])
    # С бонусом за пустые заходы шанс вещи на продажу падает («было → стало»).
    state.adventure.pity['walk_30k'] = 2
    boosted = _v2_adventure_odds(state, 'walk_30k')['rows'][-1]
    assert boosted['boosted'] and float(boosted['now'].rstrip('%')) < float(boosted['base'].rstrip('%'))


def test_junk_sold_is_in_away_report_and_history_text():
    import report
    assert 'junk_sold' in report.INTERESTING_EVENT_TYPES
    emoji, text = report._event_emoji_text({'type': 'junk_sold', 'payload': {'name': 'Старая монета', 'price': 42.5}})
    assert emoji == '🪙' and 'Старая монета' in text and '42.50 $' in text and '—' not in text


def test_v2_every_confirmation_has_a_game_styled_window():
    """0.3.0m: у каждого подтверждения нового интерфейса – своё содержимое для
    окна в стиле игры (макрос ui.confirm рядом с hx-confirm), а само окно и его
    скрипт есть в каркасе страницы. Новое hx-confirm без шаблона покажет в окне
    простой текст – тест напомнит оформить его как остальные."""
    import re
    from pathlib import Path
    folder = Path(__file__).resolve().parent.parent / "web" / "templates" / "v2"
    total = 0
    for path in sorted(folder.glob("*.html")):
        text = re.sub(r"\{#.*?#\}", "", path.read_text(encoding="utf-8"), flags=re.S)
        asks = len(re.findall(r'hx-confirm="', text)) + len(re.findall(r'data-confirm-form="', text))
        # Окно браузера в новом интерфейсе не вызываем нигде (ревью 0.3.0m: выход
        # на «Настройках» шёл через confirm() и остался бы серым окном).
        assert not re.search(r'(?<!ui\.)\bconfirm\(\s*[\'"]', text), f"{path.name}: окно браузера confirm()"
        windows = len(re.findall(r"\{% call ui\.confirm\(", text))
        assert asks == windows, f"{path.name}: hx-confirm – {asks}, окон ui.confirm – {windows}"
        total += asks
    assert total >= 16
    settings = (folder / "_settings_fragment.html").read_text(encoding="utf-8")
    assert 'action="/logout" data-confirm-form="' in settings
    shell = (folder / "shell.html").read_text(encoding="utf-8")
    assert 'id="confirm-dialog"' in shell and "data-confirm-ok" in shell and "data-confirm-cancel" in shell
    script = (folder.parent.parent / "static" / "v2" / "app.js").read_text(encoding="utf-8")
    assert "htmx:confirm" in script and "issueRequest(true)" in script
    # Пауза после открытия (второе касание двойного нажатия не должно подтвердить)
    # и обычные формы.
    assert "OPEN_GUARD_MS" in script and "data-confirm-form" in script


def test_v2_confirmation_window_content_is_rendered_inside_the_form():
    """Шаблон окна – прямой потомок формы с hx-confirm (скрипт ищет его там);
    в окне крафта – грейды, предупреждение и цена."""
    state = _forge_unlocked_state()
    state.inventory += [_forge_item('ring', 'a-grade', quality=45.5, characteristic='luck', bonus=3),
                        _forge_item('ring', 'a-grade', quality=12.0, characteristic='luck', bonus=3)]
    _setup_state(state)
    with TestClient(app) as client:
        body = client.post("/web/forge/craft/preview", data={"item_a": "inv:0", "item_b": "inv:1"},
                           headers=_V2_FORGE).text
        page = client.get("/forge").text
    form = body.split('hx-post="/web/forge/craft"', 1)[1].split('</form>', 1)[0]
    assert 'hx-confirm="Объединить два предмета' in form
    window = form.split('<template data-confirm', 1)[1].split('</template>', 1)[0]
    assert 'data-title="Скрафтить?"' in window and 'data-ok="Скрафтить"' in window
    assert 'Оба исходных предмета исчезнут.' in window and 'cf-cost' in window and '+4 Luck' in window
    assert 'id="confirm-dialog"' in page
    # Ремонт: цена и качество в окне – живые, из формы.
    repair = body.split('hx-post="/web/forge/repair"', 1)[1].split('</template>', 1)[0]
    assert 'data-ok-from="[data-fg-submit]"' in repair
    assert 'data-confirm-from=\'[data-fg-out="steps"]\'' in repair


# ----- 0.3.0p: находка рядом с надетым в сообщении «Приключение пройдено» -----

def _ring(char='luck', bonus=3, grade='a-grade', quality=71.3):
    return {'item_name': ['ring'], 'item_type': ['ring'], 'grade': [grade],
            'characteristic': [char], 'bonus': [bonus], 'quality': [quality], 'price': [14]}


def _state_with_found(item, **worn):
    state = _state_for_adventure()
    state.inventory = [item]
    for slot, it in worn.items():
        setattr(state.equipment, slot, it)
    state.push_session_event(
        'adventure_done', name='walk_easy',
        drop={'disposition': 'inventory', 'item_type': item['item_type'][0],
              'grade': item['grade'][0], 'characteristic': item['characteristic'][0],
              'bonus': item['bonus'][0], 'quality': item['quality'][0], 'price': 14},
        drop_ref=item)
    _setup_state(state)
    return state


def test_v2_drop_compare_same_other_empty_and_broken():
    from web.main import _v2_drop_compare
    state = GameState.default_new_game()
    state.equipment.finger_01 = _ring(bonus=2, grade='b-grade', quality=41.0)
    state.equipment.finger_02 = _ring(char='stamina', bonus=5, grade='s+grade', quality=26.1)
    cmp = _v2_drop_compare(state, _ring())
    assert cmp['name'] == 'Кольцо' and cmp['found']['quality'] == '71.3'
    one, two = cmp['slots']
    assert (one['slot'], one['change'], one['verdict']) == ('finger_01', 'Luck +1', 'up')
    assert one['worn']['grade'] == 'B' and one['worn']['quality'] == '41.0'
    assert (two['change'], two['verdict']) == ('Luck +3, Stamina −5', '')

    state.equipment.finger_01 = _ring(bonus=5, quality=0.0)      # сломан – даёт 0
    state.equipment.finger_02 = None
    one, two = _v2_drop_compare(state, _ring())['slots']
    assert one['worn']['broken'] and (one['change'], one['verdict']) == ('Luck +3', 'up')
    assert two['worn'] is None and (two['change'], two['verdict']) == ('Luck +3', 'up')

    state.equipment.finger_01 = _ring(bonus=5)
    state.equipment.finger_02 = _ring(bonus=3)
    one, two = _v2_drop_compare(state, _ring())['slots']
    assert (one['change'], one['verdict']) == ('Luck −2', 'down')
    assert (two['change'], two['verdict']) == ('Luck 0', 'same')


def test_v2_drop_compare_survives_odd_items():
    from web.main import _v2_drop_compare
    state = GameState.default_new_game()
    assert _v2_drop_compare(state, {'item_type': ['food'], 'grade': [], 'quality': []}) is None
    assert _v2_drop_compare(state, 'not-a-dict') is None
    state.equipment.finger_01 = {'item_type': ['ring']}           # старый предмет без полей
    assert _v2_drop_compare(state, _ring()) is not None


def test_v2_adventure_done_ring_shows_both_fingers_with_wear_buttons():
    _state_with_found(_ring(), finger_01=_ring(bonus=2, grade='b-grade', quality=41.0))
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    block = body.split('data-drop-compare', 1)[1].split('class="btn-row"', 1)[0]
    assert 'Находка' in block and 'Палец 1' in block and 'Палец 2' in block
    assert 'Luck +1' in block and 'пусто' in block and '41.0' in block
    for slot in ('finger_01', 'finger_02'):
        row = block.split(f'data-drop-slot="{slot}"', 1)[1].split('</form>', 1)[0]
        assert 'hx-post="/web/equipment/wear"' in row
        assert f'name="slot_attr" value="{slot}"' in row and 'name="inventory_index" value="0"' in row
    # прежних кнопок «На палец N» больше нет – надевают из строки слота
    assert 'На палец 1' not in body
    assert 'Продать' in body.split('data-drop-compare', 1)[1]


def test_v2_adventure_done_helmet_shows_single_slot_row():
    helmet = {'item_name': ['helmet'], 'item_type': ['helmet'], 'grade': ['b-grade'],
              'characteristic': ['stamina'], 'bonus': [2], 'quality': [80.0], 'price': [20]}
    _state_with_found(helmet)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    block = body.split('data-drop-compare', 1)[1].split('class="btn-row"', 1)[0]
    assert block.count('data-drop-slot=') == 1 and 'data-drop-slot="head"' in block
    assert 'Голова' in block and 'Stamina +2' in block


def test_v2_adventure_done_wear_from_slot_row_puts_ring_on_that_finger():
    ring = _ring()
    state = _state_with_found(ring, finger_01=_ring(bonus=2))
    with TestClient(app) as client:
        r = client.post("/web/equipment/wear", headers=_V2_HEADERS,
                        data={"inventory_index": 0, "slot_attr": "finger_02"})
    assert r.status_code == 200
    assert state.equipment.finger_02 is ring and state.equipment.finger_01['bonus'] == [2]
    assert 'data-drop-compare' not in r.text and 'Нашли' in r.text   # предмет ушёл – строк нет


def test_classic_adventure_done_ring_keeps_two_finger_buttons():
    _state_with_found(_ring())
    with TestClient(app) as client:
        body = client.get("/status").text
    assert 'На палец 1' in body and 'data-drop-compare' not in body


# ----- 0.3.0p: лимит запросов Google (429) -----

def _quota_failing_load(monkeypatch):
    import sheets_quota
    from google_sheets_db import GameStateRepo

    def load(self):
        raise sheets_quota.SheetsQuotaError(sheets_quota.note_quota('read'), 'read')
    monkeypatch.setattr(GameStateRepo, "load", load)


def test_reload_on_quota_error_marks_status_and_keeps_state(monkeypatch):
    state = GameState.default_new_game()
    state.money = 77.0
    _setup_state(state)
    _quota_failing_load(monkeypatch)

    status = web_sync.try_reload_state()

    assert status.ok is False and status.quota is True
    assert '429' not in status.error and 'Google' in status.error
    assert game.state.money == 77.0


def test_v2_shows_quota_note_with_countdown_instead_of_no_connection(monkeypatch):
    _setup_state()
    _quota_failing_load(monkeypatch)
    with TestClient(app) as client:
        body = client.get("/reload", headers=_V2_HEADERS).text
    assert 'Google ограничил запросы к таблице' in body
    note = body.split('data-quota-left="', 1)[1]
    assert 55 <= int(note.split('"', 1)[0]) <= 60 and 'data-quota-timer' in note
    assert 'Нет связи с облаком' not in body and 'Quota exceeded' not in body


def test_classic_shows_quota_note_with_countdown(monkeypatch):
    _setup_state()
    _quota_failing_load(monkeypatch)
    with TestClient(app) as client:
        body = client.get("/reload").text
    assert 'data-quota-left="' in body and 'Cloud sync failed' not in body


def test_quota_note_disappears_when_pause_is_over(monkeypatch):
    import sheets_quota
    _setup_state()
    sheets_quota.note_quota('read', now=time.time() - 61)
    with TestClient(app) as client:
        body = client.get("/status", headers=_V2_HEADERS).text
    assert 'data-quota-left' not in body


def test_quota_script_retries_sync_once_when_timer_ends():
    import web.main as wmain
    script = (Path(wmain.__file__).parent / "templates" / "_scripts.html").read_text(encoding="utf-8")
    block = script.split("function tickQuota()", 1)[1].split("setInterval(tickQuota, 1000)", 1)[0]
    assert 'syncNow("/reload")' in block and "quotaDone" in block
    assert "mutationInFlight || syncPending()" in block
    # не перерисовывать экран, пока игрок печатает или открыто окно
    assert "document.activeElement" in block and 'dialog[open]' in block


def test_settings_shows_sheet_request_counter_to_owner_only(monkeypatch):
    import sheets_quota
    _setup_state()
    sheets_quota.note_request('read')
    sheets_quota.note_request('read')
    sheets_quota.note_request('write')
    import web.main as wmain
    headers = {"X-2Walks-UI": "v2:settings"}
    with TestClient(app) as client:
        # без входа (как в тестах и в аварийном режиме) владельца нет – счётчика нет
        assert 'data-sheets-usage' not in client.get("/status", headers=headers).text
        monkeypatch.setattr(wmain, "_is_owner_request", lambda: True)
        body = client.get("/status", headers=headers).text
        line = body.split('data-sheets-usage', 1)[1].split('</p>', 1)[0]
        assert 'чтение <b>2</b> из 60' in line and 'запись <b>1</b> из 60' in line


def test_steps_during_write_pause_get_plain_quota_message(monkeypatch):
    import sheets_quota
    from google_sheets_db import StepsLogRepo
    _setup_state()

    def append(self, ts, steps, source, user_id="alex"):
        raise sheets_quota.SheetsQuotaError(sheets_quota.note_quota('write'), 'write')
    monkeypatch.setattr(StepsLogRepo, "append", append)
    with TestClient(app) as client:
        body = client.post("/web/steps", data={"steps": "1200"}, headers=_V2_HEADERS).text
    assert 'Google временно ограничил запросы' in body and 'Sheets unavailable' not in body
    assert 'новые шаги пока не принимаются' in body
    assert game.state.steps.today == 0


def test_read_pause_notice_says_actions_are_saved_as_usual(monkeypatch):
    _setup_state()
    _quota_failing_load(monkeypatch)
    with TestClient(app) as client:
        body = client.get("/reload", headers=_V2_HEADERS).text
    assert 'действия сохраняются как обычно' in body


def test_work_hour_buttons_include_the_leftover_hour():
    """0.3.0q: Сторож, навык 10, 13 энергии – три часа одной суммой (10) и ещё
    «+1 ч» на остаток (3). Кнопка четырёх часов есть, стоит 13 и отправляет
    «3+1»; остальные – как раньше."""
    import web.main as wm
    from work import Work
    _setup_state()
    state = game.state
    state.energy = 13
    state.steps.can_use = 100000
    state.gym.energy_optimization_work = 10
    req = Work(state).work_requirements['watchman']
    options = wm._build_hour_options(state, req, wm._max_work_hours(state, req))
    assert [(o["h"], o["value"], o["energy"]) for o in options] == [
        (1, "1", 3), (2, "2", 7), (3, "3", 10), (4, "3+1", 13)]
    assert wm._parse_work_hours("3+1") == (4, 1) and wm._parse_work_hours("4") == (4, None)
    assert wm._parse_work_hours("много") is None and wm._parse_work_hours("1+2+3") is None
    assert wm._validate_and_apply_work(state, 'watchman', 5) is not None and state.energy == 13
    assert wm._validate_and_apply_work(state, 'watchman', 4, 2) == "Неверная разбивка часов."


def test_work_start_with_leftover_hour_charges_what_the_button_showed():
    """Обе страницы отправляют разбивку с кнопки; энергия успела подрасти на
    единицу – списывается число с кнопки (13), смена на 4 часа."""
    import time as _time
    for headers in (_V2_HEADERS, {}):
        _setup_state()
        with TestClient(app) as client:
            state = game.state
            state.energy = 13
            state.energy_time_stamp = _time.time()       # без восстановления энергии при показе
            state.steps.today = 100000
            state.gym.energy_optimization_work = 10
            page = client.get("/status", headers={"X-2Walks-UI": "v2:work"} if headers else {}).text
            assert 'value="3+1"' in page, re.findall(r'name="hours" value="([^"]+)"', page)
            game.state.energy = 14
            response = client.post("/web/work/start", data={"work_type": "watchman", "hours": "3+1"},
                                   headers=headers)
        assert response.status_code == 200
        assert game.state.work.active and game.state.work.hours == 4
        assert game.state.energy == 1


def test_gift_icon_is_a_picture_in_v2_templates():
    """0.3.0t: 🎁 (находка) – картинка `ui-gift`; в шаблонах нового интерфейса
    эмодзи стоит только внутри `ui.mini`, а не голым текстом."""
    from pathlib import Path

    import web.main as wm
    assert wm._V2_EMOJI_ICONS["🎁"] == "ui-gift"
    for path in (Path(wm.__file__).parent / "templates" / "v2").glob("*.html"):
        text = path.read_text(encoding="utf-8").replace("ui.mini('🎁')", "")
        assert "🎁" not in text, path.name


def test_every_gym_skill_icon_is_in_the_emoji_table():
    """0.3.0u: значок каждого навыка «Спортзала» целиком складывается из
    эмодзи таблицы `_V2_EMOJI_ICONS` – голого эмодзи в строке навыка нет."""
    import web.main as wm
    known = set(wm._V2_EMOJI_ICONS) | {emoji for _, emoji, _ in wm._ITEM_TYPE_GROUP_LABELS}
    for key, meta in wm._GYM_SKILL_DISPLAY.items():
        rest = meta["icon"].replace("\ufe0f", "")
        for emoji in sorted(known, key=len, reverse=True):
            rest = rest.replace(emoji.replace("\ufe0f", ""), "")
        assert rest == "", (key, meta["icon"])


def test_gym_energy_saving_shows_battery_and_forge_skills_differ():
    """0.3.0u (решение владельца): «Экономия энергии» – с батарейкой, не с
    молнией (молния – Speed); у навыков кузницы значки разные."""
    import web.main as wm
    d = wm._GYM_SKILL_DISPLAY
    for key in ("energy_optimization_adventure", "energy_optimization_gym", "energy_optimization_work"):
        assert "🔋" in d[key]["icon"] and "⚡" not in d[key]["icon"]
    forge = [d[k]["icon"] for k in ("forge_steps_saving", "forge_money_saving", "forge_repair_quality", "forge_speed")]
    assert len(set(forge)) == 4 and all(i.startswith("🔨") for i in forge)


def test_gym_skill_icons_become_pictures_when_files_exist(tmp_path, monkeypatch):
    """0.3.0u: строка значка навыка («🗺️🔋») превращается в две картинки,
    вариантный селектор в тексте не остаётся."""
    import web.main as wm
    for name in ("ui-map", "icon-energy"):
        (tmp_path / f"{name}.webp").write_bytes(b"x")
    monkeypatch.setattr(wm, "_V2_IMG_DIR", tmp_path)
    out = str(wm._v2_icons(None, wm._GYM_SKILL_DISPLAY["energy_optimization_adventure"]["icon"]))
    assert out.count('class="mini-ico"') == 2
    assert "ui-map.webp" in out and "icon-energy.webp" in out
    assert "\ufe0f" not in out and "🗺" not in out and "🔋" not in out


def test_third_icon_sheet_emojis_are_in_the_table_and_not_bare_in_templates():
    """0.3.0v: значки третьего листа стоят в общей таблице; в шаблонах нового
    интерфейса куртка и потёртая монета – только через `ui.mini`."""
    from pathlib import Path

    import web.main as wm
    for emoji in "🧥📜🔧🌅📦🛒🪙⏱⏳⏲📅🏁":
        assert emoji in wm._V2_EMOJI_ICONS, emoji
    folder = Path(wm.__file__).parent / "templates" / "v2"
    for path in folder.glob("*.html"):
        text = path.read_text(encoding="utf-8")
        for emoji in ("🧥", "🪙"):
            assert emoji not in text.replace(f"ui.mini('{emoji}')", ""), (path.name, emoji)
    assert "🕒" not in (folder / "shell.html").read_text(encoding="utf-8")
