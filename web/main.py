"""FastAPI 2Walks web — задачи 4.48.0 + 4.48.1.

Запуск локально для разработки:
    source .venv/bin/activate && uvicorn web.main:app --reload --host 127.0.0.1 --port 8008

Запуск с переменными окружения для VPS (отдельная задача 4.48.0.1):
    WEB_HOST=0.0.0.0 WEB_PORT=8008 uvicorn web.main:app

Endpoints:
- ``GET /healthz`` — health-check (smoke + future load balancer).
- ``GET /`` — dashboard read-only (stats / location / active sessions / inventory / equipment).
- ``GET /status`` — HTML-фрагмент того же содержимого dashboard'а; HTMX обновляет
  его каждые 15 секунд через ``hx-get="/status" hx-trigger="every 15s"``.

CLI (``python game.py``) и web (``uvicorn``) — отдельные процессы. В MVP
запускаем что-то одно за раз; sync resolution — задача 4.54.
"""

from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
import math
import os
import re
import time
from typing import Any, Optional
from urllib.parse import quote

from decimal import ROUND_CEILING, Decimal

from jinja2 import pass_context
from markupsafe import Markup, escape
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, field_validator

from bonus import (
    apply_earnings_boost,
    apply_money_saving,
    apply_move_optimization_gym,
    backpack_capacity,
    DAILY_BONUS_THRESHOLD,
    daily_steps_bonus,
    effective_daily_bonus,
    equipment_bonus_stamina_steps,
    level_steps_bonus,
)
from characteristics import ensure_player_loaded, game, init_game_state
from config import OWNER_SECOND_SAVE_ID
from players import (
    OWNER_ID, current_player_id, normalize_player_id, reset_current_player, set_current_player,
)
from web import auth as web_auth
from skill_training_data import skill_training_table
from gym import (
    Skill_Training,
    _apply_speed_bonus,
    skill_training_check_done,
)
from equipment_bonus import (
    equipment_energy_max_bonus,
    equipment_luck_bonus,
    equipment_speed_skill_bonus,
    equipment_stamina_bonus,
)
from functions import bonus_percentage, energy_time_charge, save_game_date_last_enter, total_bonus_steps
from functions_02 import (
    format_hours, format_minutes, format_money, format_resource_shortfall,
    format_shift_length,
)
from skill_bonus import speed_skill_equipment_and_level_bonus
import storage
from inventory import Wear_Equipped_Items
from level import CharLevel
from locations import icon_loc
from skill_bonus import stamina_skill_bonus_def
from web.sync import (
    get_last_reload, invalidate_last_reload, persist_state_to_cloud, try_reload_state,
)
from work import (
    WORK_HOUR_BUTTONS, WORK_MAX_HOURS, Work, _speed_bonus_pct, max_work_hours,
    split_work_hours, work_check_done, work_energy_cost,
)


from version import VERSION
from item_fields import first

# UI-метаданные для вакансий (key — атрибут в Work.work_requirements).
_WORK_DISPLAY = {
    "watchman":     {"title": "Сторож",     "icon": "🛡"},
    "factory":      {"title": "Завод",      "icon": "🏭"},
    "courier_foot": {"title": "Курьер",     "icon": "🚲"},
    "forwarder":    {"title": "Экспедитор", "icon": "🚚"},
}


def _max_work_hours(state, requirements: dict) -> int:
    """Сколько часов работы покрывают текущие ресурсы (потолок WORK_MAX_HOURS = 24).

    Делегирует в `work.max_work_hours` — единый расчёт с CLI. Максимум по
    энергии включает «остаточный» час (0.3.0q, `work.split_work_hours`).
    Почасовых кнопок в UI — не больше WORK_HOUR_BUTTONS (8); всё, что выше,
    доступно кнопкой «Max».
    """
    return max_work_hours(state, requirements)


def _format_real_time(minutes: int) -> str:
    """Форматирует целое число минут в `Xh Ym` / `Xh` / `Ym`.

    Примеры: 60 → "1h", 90 → "1h 30m", 45 → "45m", 0 → "0m"."""
    h_part, m_part = divmod(int(minutes), 60)
    if h_part == 0:
        return f"{m_part}m"
    if m_part == 0:
        return f"{h_part}h"
    return f"{h_part}h {m_part}m"


def _build_hour_options(state, req: dict, max_hours: int) -> list:
    """Список pre-computed данных для кнопок выбора часов работы.

    Каждая запись — dict `{h, steps, energy, salary, real_time}` где
    steps/energy/salary уже умножены на h, а `real_time` — реальное
    время смены с учётом speed-бонуса (как в work.py:check_requirements:
    `raw_duration - raw_duration * speed_bonus_pct / 100`).

    Salary — после `apply_earnings_boost` (4.23): игрок видит итоговую
    сумму с бонусом в кнопках web Gym, а не базовую цифру.

    Шаблон рендерит формат
    `{h}h 🕑 {real_time} · 🏃 -{steps} · 🔋 -{energy} · 💰 +{salary}` без
    арифметики в Jinja (4.48.5 follow-up — pre-compute в Python).

    Почасовых кнопок не больше WORK_HOUR_BUTTONS (8), даже если `max_hours`
    больше — остальное покрывает кнопка «Max» (`_max_hour_option`).
    """
    return [_hour_option(state, req, h)
            for h in range(1, min(max_hours, WORK_HOUR_BUTTONS) + 1)]


def _hour_option(state, req: dict, h: int) -> dict:
    """Данные одной кнопки выбора часов: `{h, value, steps, energy, salary, real_time}`.

    `value` – что кнопка отправляет: число часов либо «3+1» – три часа одной
    суммой и «остаточный» час отдельно (0.3.0q, `work.split_work_hours`).
    Разбивка едет с кнопкой, чтобы списалось то же число, что на ней показано,
    даже если энергия за это время подросла."""
    base, extra = split_work_hours(state, req['energy'], h)
    speed_bonus_pct = _speed_bonus_pct(state)
    effective_salary = apply_earnings_boost(req['salary'], state)
    return {
        "h": h,
        "value": f"{base}+{extra}" if extra else str(h),
        "steps": h * req['steps'],
        # Скидка навыка – от суммы за все часы (4.22), с 0.3.0q – с
        # «остаточным» часом.
        "energy": work_energy_cost(state, req['energy'], base, extra),
        "salary": round(h * effective_salary, 2),
        "real_time": _format_real_time(round(h * 60 * (1 - speed_bonus_pct / 100))),
    }


def _max_hour_option(state, req: dict, max_hours: int) -> Optional[dict]:
    """Данные кнопки «Max» — запуск на весь доступный максимум (до
    WORK_MAX_HOURS) одним кликом. Только когда максимум больше числа
    почасовых кнопок (9+ ч); при максимуме <= 8 почасовых кнопок достаточно
    — возвращает None."""
    return _hour_option(state, req, max_hours) if max_hours > WORK_HOUR_BUTTONS else None


def _work_one_hour_shortfall(state, req: dict) -> str:
    """Текст «чего не хватает на +1 ч работы» (steps/energy) или "" если хватает.

    Energy через `apply_energy_optimization_work` (как в `_max_work_hours` /
    check_requirements). Деньги в Work — доход, не расход, поэтому не участвуют.
    Используется и для активной смены (+1 ч), и для вакансий с max_hours=0."""
    from bonus import apply_energy_optimization_work
    return format_resource_shortfall(
        steps_need=req['steps'], steps_have=state.steps.can_use,
        energy_need=apply_energy_optimization_work(req['energy'], state),
        energy_have=state.energy,
    )


def _v2_work_missing(state, req: Optional[dict]) -> list:
    """Сколько не хватает на один час работы – для нового интерфейса (0.3.0i,
    выбор владельца): только нехватка, «🏃 68 шагов · 🔋 2 энергии» (слово – с 0.3.0j), без «нужно … (есть …)».
    Те же числа, что у `_work_one_hour_shortfall`; хватает всего – пустой список."""
    from bonus import apply_energy_optimization_work
    if not req:
        return []
    pairs = (("🏃", req['steps'] - state.steps.can_use),
             ("🔋", apply_energy_optimization_work(req['energy'], state) - state.energy))
    words = {"🏃": ("шаг", "шага", "шагов"), "🔋": ("энергия", "энергии", "энергии")}
    return [{"emoji": emoji, "n": lack, "word": _ru_plural(lack, *words[emoji])}
            for emoji, lack in pairs if lack > 0]


def _build_work_vacancies(state) -> list:
    """Собирает данные для меню выбора вакансии (не работаешь).

    salary_per_hour — итоговая ставка с учётом earnings_boost (4.23).
    """
    work_helper = Work(state)
    vacancies = []
    for key, req in work_helper.work_requirements.items():
        meta = _WORK_DISPLAY.get(key, {"title": key.title(), "icon": "🏭"})
        max_hours = _max_work_hours(state, req)
        vacancies.append({
            "key": key,
            "title": meta["title"],
            "icon": meta["icon"],
            "steps_per_hour": req['steps'],
            "energy_per_hour": req['energy'],
            "salary_per_hour": apply_earnings_boost(req['salary'], state),
            "max_hours": max_hours,
            "hour_options": _build_hour_options(state, req, max_hours),
            "max_option": _max_hour_option(state, req, max_hours),
            # Дефицит на +1 ч (когда max_hours=0) — для осмысленного сообщения.
            "shortfall": _work_one_hour_shortfall(state, req) if max_hours == 0 else "",
        })
    return vacancies


# 4.54.6 — Sentinel marker для STALE-конфликта. Validators возвращают это
# вместо обычной ошибки, endpoint'ы детектят и рендерят stale-fragment с
# auto-reload через 2 сек. Сама строка никогда не показывается игроку —
# чисто internal signal.
STALE_MARKER = "__STALE__"


def _persist_and_handle_stale(endpoint: str = "") -> Optional[str]:
    """4.54.6 — wraps persist_state_to_cloud, на STALE возвращает brief diff.

    Returns:
    - None — OK, продолжаем обычный flow.
    - brief diff string — STALE, caller возвращает stale-fragment.

    Логирует `log_event('sync_conflict', source='web', diff=..., endpoint=..., choice='reload')`.

    4.48.3 — На успешный persist сбрасывает `state.last_adventure_drop`
    («🎁 Находка» banner). Реализует «исчезает после любого mutation» поведение.
    """
    status = persist_state_to_cloud()
    if status != "STALE":
        # 4.48.3 — clear adventure drop notification на успешный mutation.
        if game.state is not None:
            game.state.last_adventure_drop = None
        return None
    # Build brief diff для toast.
    from sync_diff import diff_states, format_diff_brief, has_changes
    try:
        fresh = storage.state_repo().load()
    except Exception:  # noqa: BLE001
        fresh = {}
    snapshot = game.state.last_loaded_snapshot or {} if game.state else {}
    diff = diff_states(snapshot, fresh)
    brief = format_diff_brief(diff) if has_changes(diff) else "состояние обновилось"
    from history import log_event
    # 6.32: `choice` как у CLI — веб сам перечитывает состояние (stale-тост + reload).
    log_event('sync_conflict', source='web', diff=brief, endpoint=endpoint, choice='reload')
    return brief


def _stale_response() -> HTMLResponse:
    """4.54.6 — HTML fragment для HTMX swap при STALE.

    Самостоятельно вычисляет brief diff (вне зависимости от того кто и где
    обнаружил STALE) — fresh load Sheets vs `state.last_loaded_snapshot`,
    через `sync_diff.format_diff_brief`. Содержит toast с diff'ом и JS-
    таймером `window.location.reload()` через 2 сек.

    Используется всеми web mutation endpoint'ами при STALE_MARKER от
    validator'ов. Double-load неэффективен (validator уже загружал для
    log_event), но STALE — rare event, оптимизация не критична.
    """
    from sync_diff import diff_states, format_diff_brief, has_changes
    # Страница сейчас перезагрузится — эта загрузка обязана сходить в Sheets.
    invalidate_last_reload()
    try:
        fresh = storage.state_repo().load()
    except Exception:  # noqa: BLE001
        fresh = {}
    snapshot = game.state.last_loaded_snapshot or {} if game.state else {}
    diff = diff_states(snapshot, fresh)
    brief = format_diff_brief(diff) if has_changes(diff) else "состояние обновилось"
    html = (
        f'<div id="status-bar" class="stale-toast" '
        f'style="padding:1rem; background:#ffd2d2; '
        f'border:2px solid #d33; border-radius:.5rem; '
        f'color:#600; font-weight:bold;">'
        f'⚠️ Состояние обновлено извне: {brief}. Перезагружаю...'
        f'</div>'
        f'<script>setTimeout(function(){{window.location.reload();}}, 2000);</script>'
    )
    return HTMLResponse(html)


def _stale_response_full_page() -> HTMLResponse:
    """4.48.5.1 (0.2.5a) — Full HTML page для случая STALE из финализатора.

    Когда `work_check_done` / `skill_training_check_done` /
    `_finalize_adventure_with_drop_capture` детектит STALE (concurrent save
    от CLI / другого web-процесса), мутация откатывается и `state.finalize_stale=True`.
    Endpoint вместо обычного dashboard возвращает эту страницу — полный HTML
    с warning toast'ом + JS `window.location.reload()` через 2 сек.

    Отличается от `_stale_response()`: тот возвращает фрагмент для HTMX swap,
    этот — full page для GET / навигации (F5, переход по адресу).
    """
    from sync_diff import diff_states, format_diff_brief, has_changes
    # Страница сейчас перезагрузится — эта загрузка обязана сходить в Sheets.
    invalidate_last_reload()
    try:
        fresh = storage.state_repo().load()
    except Exception:  # noqa: BLE001
        fresh = {}
    snapshot = game.state.last_loaded_snapshot or {} if game.state else {}
    diff = diff_states(snapshot, fresh)
    brief = format_diff_brief(diff) if has_changes(diff) else "состояние обновилось"
    html = (
        '<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8">'
        '<title>2Walks – STALE</title>'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '</head><body style="font-family: sans-serif; padding: 2rem;">'
        f'<div class="stale-toast" '
        f'style="padding:1rem; background:#ffd2d2; '
        f'border:2px solid #d33; border-radius:.5rem; '
        f'color:#600; font-weight:bold;">'
        f'⚠️ Финализация прервана: {brief}. Перезагружаю...'
        f'</div>'
        f'<script>setTimeout(function(){{window.location.reload();}}, 2000);</script>'
        '</body></html>'
    )
    return HTMLResponse(html)


def _render_dashboard_or_stale(request: Request, template_name: str,
                                context: dict):
    """4.48.5.1 (0.2.5a) — После `_dashboard_context` проверяет
    `state.finalize_stale` и возвращает STALE response (fragment или full page)
    вместо обычного template'а.

    `template_name == "_status_fragment.html"` → fragment STALE (через
    `_stale_response()` для HTMX swap). Иначе — full page STALE (для GET /
    navigation).
    """
    if game.state is not None and game.state.finalize_stale:
        game.state.finalize_stale = False
        if template_name == "_status_fragment.html":
            return _stale_response()
        return _stale_response_full_page()
    # Новый интерфейс: его HTMX-запросы помечены заголовком, и все
    # существующие endpoint'ы отдают ему свой фрагмент вместо старого.
    # Заголовок называет и экран (`v2` — главный, `v2:work` — «Работа»): ответ
    # на действие перерисовывает тот экран, с которого оно пришло.
    screen = context.get("v2_screen")            # полная страница (route /v2[/…])
    if template_name == "_status_fragment.html":
        screen = _v2_screen(request)
        if screen:
            template_name = _V2_SCREENS[screen]["fragment"]
    if screen:
        context["v2"] = _build_v2_view(game.state, context, screen)
    return templates.TemplateResponse(request, template_name, context)


def _stale_json_response() -> JSONResponse:
    """4.54.6 — JSON-вариант STALE response для API endpoint'ов.

    Возвращает 409 Conflict с brief diff. JSON-клиенты (curl / iPhone Shortcut)
    интерпретируют stale=true как «попробуйте позже» — ретрай не делаем
    автоматически, чтобы не залить serverr.
    """
    from sync_diff import diff_states, format_diff_brief, has_changes
    try:
        fresh = storage.state_repo().load()
    except Exception:  # noqa: BLE001
        fresh = {}
    snapshot = game.state.last_loaded_snapshot or {} if game.state else {}
    diff = diff_states(snapshot, fresh)
    brief = format_diff_brief(diff) if has_changes(diff) else "состояние обновилось"
    return JSONResponse(
        {"ok": False, "stale": True, "diff": brief,
         "error": "External state update detected – reload required."},
        status_code=409,
    )


def _parse_work_hours(raw: str) -> Optional[tuple[int, Optional[int]]]:
    """Поле `hours` формы: «4» → (4, None) либо «3+1» → (4, 1): всего часов и
    сколько из них «остаточные» (0.3.0q). Не число – None."""
    parts = str(raw).strip().split("+")
    try:
        if len(parts) == 1:
            return int(parts[0]), None
        if len(parts) == 2:
            base, extra = int(parts[0]), int(parts[1])
            return base + extra, extra
    except ValueError:
        pass
    return None


def _validate_and_apply_work(state, work_type: str, hours: int,
                             extra_hours: Optional[int] = None) -> Optional[str]:
    """Валидирует work_type/hours, применяет смену через Work.check_requirements
    + Wear_Equipped_Items.decrease_durability. На успехе синкает state в
    Sheets+CSV+JSON через _persist_state_to_cloud(). Возвращает текст ошибки
    или None.

    Используется тремя endpoint'ами (web/api start + add_hours)."""
    if work_type not in _WORK_DISPLAY:
        return f"Неизвестная вакансия: {work_type}"
    if not (1 <= hours <= WORK_MAX_HOURS):
        return f"Часы должны быть в диапазоне 1-{WORK_MAX_HOURS} (было: {hours})"
    # «Остаточный» час (0.3.0q) – не больше одного и не вся смена.
    if extra_hours is not None and not (0 <= extra_hours <= 1 and extra_hours < hours):
        return "Неверная разбивка часов."

    work_helper = Work(state)
    req = work_helper.work_requirements[work_type]
    max_hours = _max_work_hours(state, req)
    if hours > max_hours:
        need_energy = work_energy_cost(state, req['energy'], *split_work_hours(state, req['energy'], hours))
        return (f"Не хватает ресурсов: максимум {max_hours} ч "
                f"(нужно {hours * req['steps']} 🏃 + {need_energy} 🔋)")

    # Work.check_requirements делает try_spend + start_work.
    if not work_helper.check_requirements(work_type, hours, extra_hours):
        return "Не удалось списать ресурсы (race condition?)"
    # Износ экипировки — как в CLI (Work.ask_hours делает это после check_requirements).
    Wear_Equipped_Items(state).decrease_durability(hours * req['steps'])
    # Persist: state.work теперь active=True, но без записи в Sheets/CSV
    # игрок потеряет смену при рестарте uvicorn'а или при reload через 4.54.0.
    # 4.54.6 — STALE marker propagation для optimistic concurrency.
    stale = _persist_and_handle_stale(endpoint='work')
    if stale:
        return STALE_MARKER
    return None


# Skill allocation (4.48.8) — отображаемые навыки и эффект.
_SKILL_DISPLAY = {
    "stamina":      {"title": "Stamina",      "icon": "🏃",   "effect": "+1 % к общему количеству шагов"},
    "energy_max":   {"title": "Energy Max",   "icon": "🔋",   "effect": "+1 ед. к общему запасу энергии"},
    "speed":        {"title": "Speed",        "icon": "⚡",   "effect": "+1 % к скорости активностей"},
    "energy_regen": {"title": "Energy Regen", "icon": "🔋⚡", "effect": "+1 % к скорости регенерации энергии"},
    "luck":         {"title": "Luck",         "icon": "🍀",   "effect": "+1 % к удаче дропа"},
}


def _validate_and_apply_skill_allocation(state, skill: str) -> Optional[str]:
    """Валидирует skill, инкрементирует выбранный char_level.skill_<X> на +1
    и декрементирует up_skills. На успехе persist. Возвращает текст ошибки
    или None.

    Используется двумя endpoint'ами (web/api allocate)."""
    if skill not in _SKILL_DISPLAY:
        return f"Неизвестный навык: {skill}"
    if state.char_level.up_skills < 1:
        return "Нет доступных очков навыков для распределения."

    # Атрибут в state.char_level именуется `skill_<key>` для всех 4.
    attr = f"skill_{skill}"
    new_level = getattr(state.char_level, attr) + 1
    setattr(state.char_level, attr, new_level)
    state.char_level.up_skills -= 1
    # 4.6 — log_event распределения очка навыка через web.
    from history import log_event
    log_event('skill_alloc', skill=skill, new_level=new_level)
    stale = _persist_and_handle_stale(endpoint='skill_alloc')
    if stale:
        return STALE_MARKER
    return None


# Gym skill training (4.48.4) — UI-метаданные.
# `field` — атрибут в state.gym, через который читается current level. Для
# 'energy_max_skill' field теперь корректно совпадает с именем (после унификации
# в 0.2.1g / 4.48.4.1 — старый ключ 'energy_max' переименован в 'energy_max_skill').
_GYM_SKILL_DISPLAY: dict[str, dict[str, Any]] = {
    "stamina": {
        "title": "Stamina", "icon": "🏃",
        "field": "stamina",
        "effect": "+1 % к общему кол-во шагов",
        "available": True,
    },
    "energy_max_skill": {
        "title": "Energy Max", "icon": "🔋",
        "field": "energy_max_skill",
        "effect": "+1 ед. к макс энергии",
        "available": True,
    },
    "energy_regen_skill": {
        "title": "Регенерация энергии", "icon": "🔋⚡",
        "field": "energy_regen_skill",
        "effect": "+1 % к скорости регенерации энергии",
        "available": True,
    },
    "speed_skill": {
        "title": "Speed", "icon": "⚡",
        "field": "speed_skill",
        "effect": "+1 % к скорости активностей",
        "available": True,
    },
    "luck_skill": {
        "title": "Luck", "icon": "🍀",
        "field": "luck_skill",
        "effect": "+1 % к удаче дропа",
        "available": True,
    },
    "move_optimization_adventure": {
        "title": "Move Optimization (Adventure)", "icon": "🗺️",
        "field": "move_optimization_adventure",
        "effect": "-1 % шагов на приключения",
        "available": True,
    },
    "move_optimization_gym": {
        "title": "Move Optimization (Gym)", "icon": "🏋",
        "field": "move_optimization_gym",
        "effect": "-1 % шагов на тренировки",
        "available": True,
    },
    "move_optimization_work": {
        "title": "Move Optimization (Work)", "icon": "🏭",
        "field": "move_optimization_work",
        "effect": "-1 % шагов на работу",
        "available": True,
    },
    "energy_optimization_adventure": {
        "title": "Экономия энергии в Adventure", "icon": "🗺️🔋",
        "field": "energy_optimization_adventure",
        "effect": "-1 % энергии на приключения (мин 1)",
        "available": True,
    },
    "energy_optimization_gym": {
        "title": "Экономия энергии в Gym", "icon": "🏋🔋",
        "field": "energy_optimization_gym",
        "effect": "-1 % энергии на тренировки (мин 1)",
        "available": True,
    },
    "energy_optimization_work": {
        "title": "Экономия энергии в Work", "icon": "🏭🔋",
        "field": "energy_optimization_work",
        "effect": "-1 % энергии на смену, применяется к total (мин 1)",
        "available": True,
    },
    "neatness_in_using_things": {
        "title": "Neatness", "icon": "🧰",
        "field": "neatness_in_using_things",
        "effect": "-1 % износ экипировки",
        "available": True,
    },
    "money_saving": {
        "title": "Экономия денег", "icon": "🏷",
        "field": "money_saving",
        "effect": "−1 % к стоимости трат (Спортзал, Магазин)",
        "available": True,
    },
    "earnings_boost": {
        "title": "Бонус к зарплате", "icon": "💵",
        "field": "earnings_boost",
        "effect": "+1 % к зарплате на работе",
        "available": True,
    },
    "trader": {
        "title": "Торговец", "icon": "💎",
        "field": "trader",
        "effect": "+1 % к цене продажи предметов",
        "available": True,
    },
    "banking_interest_rate": {
        "title": "Банковская ставка", "icon": "🏦",
        "field": "banking_interest_rate",
        "effect": "+1 % к годовой ставке депозита",
        "available": True,
    },
    "loan_capacity": {
        "title": "Кредитный лимит", "icon": "💳",
        "field": "loan_capacity",
        "effect": "+100 $ к максимальной сумме кредита",
        "available": True,
    },
    "loan_interest_reduction": {
        "title": "Снижение ставки по кредиту", "icon": "📉",
        "field": "loan_interest_reduction",
        "effect": "−1 % к годовой ставке кредита",
        "available": True,
    },
    "inspiration": {
        "title": "Обучение", "icon": "📚",
        "field": "inspiration",
        "effect": "+1 % к опыту персонажа за потраченные шаги",
        "available": True,
    },
    "backpack_skill": {
        "title": "Размер инвентаря", "icon": "🎒",
        "field": "backpack_skill",
        "effect": "+1 слот к рюкзаку (база 10)",
        "available": True,
    },
    # 4.60 — Forge skills (28.05.2026). Любой ≥1 разблокирует локацию Кузница (CLI).
    "forge_steps_saving": {
        "title": "Кузница: экономия шагов", "icon": "🔨🏃",
        "field": "forge_steps_saving",
        "effect": "-1 % к шагам в Кузнице (ремонт/крафт)",
        "available": True,
    },
    "forge_money_saving": {
        "title": "Кузница: экономия золота", "icon": "🔨💰",
        "field": "forge_money_saving",
        "effect": "-1 % к золоту в Кузнице (ремонт/крафт)",
        "available": True,
    },
    "forge_repair_quality": {
        "title": "Кузница: качество ремонта", "icon": "🔨⭐",
        "field": "forge_repair_quality",
        "effect": "+1 % к восстановленному качеству за ремонт",
        "available": True,
    },
    "forge_speed": {
        "title": "Кузница: скорость работы", "icon": "🔨🕑",
        "field": "forge_speed",
        "effect": "-1 % к длительности ремонта/крафта (4.59.4)",
        "available": True,
    },
}


def _build_gym_skills(state) -> list:
    """Pre-computed список 8 gym-навыков для UI прокачки.

    Каждая запись — dict `{key, title, icon, effect, current_level, next_level,
    cost: {steps, energy, money, time, real_time}, can_afford, missing,
    available, unavailable_reason}`. Стоимость берётся из
    `skill_training_table[next_level]` с поправкой move_optimization_gym
    (steps) и speed-бонусом (real_time).
    """
    options = []
    for key, meta in _GYM_SKILL_DISPLAY.items():
        current = getattr(state.gym, meta["field"])
        next_level = current + 1

        # Cost lookup. skill_training_table может не содержать высоких уровней —
        # тогда стартовать нельзя, missing.cost = True.
        cost_raw = skill_training_table.get(next_level)
        if cost_raw is None:
            options.append({
                "key": key,
                "title": meta["title"],
                "icon": meta["icon"],
                "effect": meta["effect"],
                "current_level": current,
                "next_level": next_level,
                "cost": None,
                "can_afford": False,
                "missing": {"max_level": True},
                "available": False,
                "unavailable_reason": "Достигнут максимум по таблице.",
            })
            continue

        from bonus import apply_energy_optimization_gym
        steps_needed = apply_move_optimization_gym(cost_raw["steps"], state)
        energy_needed = apply_energy_optimization_gym(cost_raw["energy"], state)  # 4.22
        money_needed = apply_money_saving(cost_raw["money"], state)  # 4.20 — float после скидки
        real_minutes = round(_apply_speed_bonus(cost_raw["time"], state))

        missing = {}
        if state.steps.can_use < steps_needed:
            missing["steps"] = steps_needed - state.steps.can_use
        if state.energy < energy_needed:
            missing["energy"] = energy_needed - state.energy
        if state.money < money_needed:
            missing["money"] = money_needed - state.money

        options.append({
            "key": key,
            "title": meta["title"],
            "icon": meta["icon"],
            "effect": meta["effect"],
            "current_level": current,
            "next_level": next_level,
            "cost": {
                "steps": steps_needed,
                "energy": energy_needed,
                "money": money_needed,
                "time": cost_raw["time"],
                "real_time": _format_real_time(real_minutes),
            },
            "can_afford": not missing,
            "missing": missing,
            "available": meta["available"],
            "unavailable_reason": meta.get("unavailable_reason"),
        })
    return options


def _validate_and_apply_training(state, skill_name: str) -> Optional[str]:
    """Валидирует skill_name + наличие активной тренировки + ресурсы. На успехе
    стартует тренировку через CLI helper Skill_Training.start_skill_training()
    (try_spend + start_training + Wear_Equipped_Items.decrease_durability),
    зовёт persist_state_to_cloud(). Возвращает текст ошибки или None."""
    if skill_name not in _GYM_SKILL_DISPLAY:
        return f"Неизвестный навык: {skill_name}"
    meta = _GYM_SKILL_DISPLAY[skill_name]
    if not meta.get("available", True):
        reason: str = meta.get("unavailable_reason", f"Навык '{skill_name}' недоступен.")
        return reason
    if state.training.active:
        return "Тренировка уже идёт – дождись окончания текущей."

    # Pre-flight check ресурсов до try_spend, чтобы вернуть осмысленный текст.
    field = meta["field"]
    current = getattr(state.gym, field)
    next_level = current + 1
    cost_raw = skill_training_table.get(next_level)
    if cost_raw is None:
        return f"Навык '{skill_name}' достиг максимума по таблице (lvl {current})."

    from bonus import apply_energy_optimization_gym
    steps_needed = apply_move_optimization_gym(cost_raw["steps"], state)
    energy_needed = apply_energy_optimization_gym(cost_raw["energy"], state)  # 4.22
    money_needed = apply_money_saving(cost_raw["money"], state)
    if state.steps.can_use < steps_needed:
        return f"Не хватает 🏃: нужно {steps_needed}, есть {state.steps.can_use}."
    if state.energy < energy_needed:
        return f"Не хватает 🔋: нужно {energy_needed}, есть {state.energy}."
    if state.money < money_needed:
        return f"Не хватает 💰: нужно {format_money(money_needed)}, есть {format_money(state.money)}."

    # Старт через существующий CLI helper. Skill_Training.check_requirements
    # печатает в stdout (CLI noise), поэтому ресурсы и потолок уровня (30)
    # проверены выше, и здесь сразу вызываем start_skill_training.
    state.training.skill_name = skill_name  # CLI делает это в gym_menu до Skill_Training
    skill_training = Skill_Training(state=state, name=skill_name)
    skill_training.start_skill_training()
    Wear_Equipped_Items(state).decrease_durability(steps_needed)
    stale = _persist_and_handle_stale(endpoint='gym_start')
    if stale:
        return STALE_MARKER
    return None


def _build_pending_drop_view(state) -> dict:
    """4.50.2 — Pre-computed данные для pending-drop баннера (web).

    Распаковывает list-обёртки legacy item-формата (item['grade'][0] и т.д.)
    в плоский dict для удобного рендера в Jinja. Если pending=None — возвращает
    `{active: False, item: None}`. Bench: вызывается из `_dashboard_context`
    на каждом рендере, выполнение копеечное.
    """
    if state.pending_drop is None:
        return {"active": False, "banner": False, "item": None}
    p = state.pending_drop

    def _first(values):
        if not values:
            return None
        return values[0]

    from bonus import apply_trader
    price_raw = _first(p.get("price")) or 0
    item = {
        "type": _first(p.get("item_type")),
        "grade": _first(p.get("grade")),
        "characteristic": _first(p.get("characteristic")),
        "bonus": _first(p.get("bonus")),
        "quality": _first(p.get("quality")),
        "price": price_raw,
        # 4.28 — фактическая выплата при продаже находки учитывает навык
        # «Торговец» (как _resolve_pending_drop_sell_new и строки инвентаря).
        # Баннер показывает sell_price, чтобы сумма совпадала с реальной.
        "sell_price": apply_trader(float(price_raw), state),
    }
    # `active` — находка существует. Баннер находки не закрывается вручную:
    # висит, пока находка не разрешена (продана через sell_new ИЛИ авто-подобрана
    # при освобождении слота). `banner` оставлен как алиас `active` для шаблона
    # (auto-expand инвентаря + показ баннера) — механизм «Отложить» убран.
    return {
        "active": True,
        "banner": True,
        "item": item,
    }


def _build_skill_options(state) -> list:
    """Pre-computed данные для UI распределения навыков. Каждая запись — dict
    `{key, title, icon, effect, current}` где current = state.char_level.skill_<key>."""
    return [
        {
            "key": key,
            "title": meta["title"],
            "icon": meta["icon"],
            "effect": meta["effect"],
            "current": getattr(state.char_level, f"skill_{key}"),
        }
        for key, meta in _SKILL_DISPLAY.items()
    ]


TEMPLATES_DIR = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
templates.env.globals["format_hours"] = format_hours
templates.env.globals["format_money"] = format_money
templates.env.globals["format_minutes"] = format_minutes
templates.env.globals["format_shift_length"] = format_shift_length


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Этот процесс — веб: метка уходит в каждое событие истории и убирает
    # «свои» события из отчёта «Пока тебя не было» (ставить ДО init_game_state —
    # отчёт строится в нём).
    import history
    history.CLIENT = "web"
    init_game_state()
    yield


app = FastAPI(title="2Walks Web", version=VERSION, lifespan=lifespan)


# ----- Переключатель сейвов владельца (4.53.4) -----
# До появления входа (4.53.5) игрок запроса определяется по cookie: её ставит
# кнопка в шапке главного экрана (`GET /save/<main|new>`). Допустимое значение
# одно — второй сейв владельца; любое другое значение — владелец. Вместе со
# входом этот способ заменяется настоящим.
_SAVE_COOKIE = "2walks_save"
# Каждая страница нового интерфейса называет в запросах свой сейв. Если сейв
# сменили в другой вкладке, действие со старой страницы пришлось бы на другой
# сейв (продажа предмета по номеру строки!) — такой запрос не выполняется,
# страница перезагружается.
_SAVE_HEADER = "x-2walks-save"


def _save_slot(player_id: str) -> str:
    return "new" if player_id == OWNER_SECOND_SAVE_ID else "main"


def _no_player_path(path: str) -> bool:
    """Пути, которым игрок не нужен: статика и проверка живости. Совпадение —
    точное или по папке: будущий адрес вроде `/statistics` сюда попасть не должен."""
    return path == "/healthz" or path.startswith("/static/")


# Страницы входа и регистрации (4.53.5) — открыты без входа.
_AUTH_PATHS = ("/login", "/logout")
_AUTH_PREFIXES = ("/join/", "/play/")


def _auth_path(path: str) -> bool:
    """Страница входа. У `/join/…` и `/play/…` — ровно один отрезок после
    приставки: `/play/../reload` страницей входа не считается."""
    if path in _AUTH_PATHS:
        return True
    for prefix in _AUTH_PREFIXES:
        if path.startswith(prefix):
            rest = path[len(prefix):]
            return bool(rest) and "/" not in rest and rest not in (".", "..")
    return False


def _not_logged_in(request: Request):
    """Ответ на запрос без входа: страница — на форму входа, запрос страницы
    (htmx) — команда перейти туда же, `/api` — отказ в JSON."""
    if request.url.path.startswith("/api/"):
        return JSONResponse({"ok": False, "error": "нужен вход"}, status_code=401)
    if request.headers.get("hx-request"):
        return HTMLResponse("", status_code=200, headers={"HX-Redirect": "/login"})
    return RedirectResponse("/login", status_code=303)


def _note_seen(logged_player: str, with_level: bool = True) -> None:
    """Отметить «игрок сейчас в игре» и его уровень – для списка игроков у
    владельца."""
    if not web_auth.REQUIRED:
        return
    state = game.state
    if state is not None:
        web_auth.note_seen(logged_player, int(state.char_level.level) if with_level else None)


def _closed_response(request: Request):
    """Ответ устройству игрока, которому закрыли доступ."""
    if request.headers.get("hx-request"):
        return HTMLResponse("", status_code=200, headers={"HX-Refresh": "true"})   # страница перезагрузится и покажет текст
    return templates.TemplateResponse(request, "v2/auth.html", {
        "mode": "message", "name": "", "error": web_auth.DISABLED, "action": "",
        "css": _v2_static("app.css"), "version": VERSION,
    }, status_code=403, headers={"Cache-Control": "no-store"})


def _header_player(player_id: str) -> str:
    """Имя игрока для заголовка запроса. Имя может быть кириллицей, а заголовок
    обязан быть латиницей — браузер иначе отказывается отправлять запрос."""
    return quote(player_id, safe="")


def _login_context(request: Request) -> dict:
    """Под каким именем вошли (у владельца — одно на оба сейва) и личный адрес."""
    player = OWNER_ID if _owner_side(current_player_id()) else current_player_id()
    shown = web_auth.shown_name_for_token(request.cookies.get(web_auth.SESSION_COOKIE))
    # Полный адрес — с тем началом, по которому игрок сейчас открыл игру
    # (локально, в домашней сети и на сервере оно разное).
    return {"login_name": shown or web_auth.display_name(player),
            "login_address": _public_base(request) + "/play/" + web_auth.login_id_of(player)}


def _owner_side(player_id: str) -> bool:
    """Игрок — владелец (любой из двух его сейвов)."""
    return player_id in (OWNER_ID, OWNER_SECOND_SAVE_ID)


class _PlayerMiddleware:
    """Назначает запросу игрока и загружает его состояние при первом обращении.

    Чистый ASGI-middleware — намеренно: он выполняется в задаче самого запроса,
    поэтому назначенного игрока видит обработчик (у `BaseHTTPMiddleware` и
    синхронной зависимости — другой контекст, см. `players`). Загрузка
    синхронная, без `await`: запросы по-прежнему идут по одному.
    """

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or _no_player_path(path):
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        second = request.cookies.get(_SAVE_COOKIE) == OWNER_SECOND_SAVE_ID
        if web_auth.REQUIRED:
            # Вход (4.53.5): игрок — тот, чьё устройство запомнено. Страницы
            # входа и регистрации открыты всем; остальное без входа не отдаётся.
            # Запрос на изменение с чужого сайта отклоняется – и вход (иначе
            # страница-ловушка вошла бы в браузере игрока под чужим именем), и
            # любое действие в игре (иначе она нажимала бы кнопки от имени
            # вошедшего игрока: продать предмет, закрыть доступ другу).
            if scope.get("method") not in ("GET", "HEAD", "OPTIONS") \
                    and request.headers.get("sec-fetch-site") == "cross-site":
                await HTMLResponse("Запрос с другого сайта отклонён.", status_code=403)(scope, receive, send)
                return
            if _auth_path(path):
                await self.app(scope, receive, send)
                return
            logged = web_auth.player_for_token(request.cookies.get(web_auth.SESSION_COOKIE))
            session_token = request.cookies.get(web_auth.SESSION_COOKIE)
            if logged is not None and web_auth.known_disabled(logged):
                # Доступ закрыли (с другого сервера или руками в таблице) –
                # устройство забывается здесь и сейчас.
                web_auth.close_session(session_token, logged)
                logged = None
            if logged is None:
                if web_auth.was_closed(session_token) and not path.startswith("/api/"):
                    # Игрок только что вышел, потому что ему закрыли доступ: сказать
                    # прямо, а не молча показать форму входа.
                    await _closed_response(request)(scope, receive, send)
                    return
                await _not_logged_in(request)(scope, receive, send)
                return
            if path.startswith("/save/") and logged != OWNER_ID:
                # Переключатель сейвов — только у владельца.
                await HTMLResponse("Нет такой страницы", status_code=404)(scope, receive, send)
                return
            player = OWNER_SECOND_SAVE_ID if (logged == OWNER_ID and second) else logged
        else:
            player = OWNER_SECOND_SAVE_ID if second else OWNER_ID
        if path.startswith("/save/"):
            # Только меняет cookie — сейв для этого не нужен (и вернуться к
            # основному должно быть можно, даже когда второй не грузится).
            await self.app(scope, receive, send)
            return
        # Страница называет игрока, для которого открыта (а не «основной / новый»:
        # так проверка годится для любого числа игроков).
        page_player = request.headers.get(_SAVE_HEADER)
        if page_player and page_player != _header_player(player):
            # Страница открыта для другого сейва — перезагрузить её целиком.
            response = HTMLResponse("", status_code=200, headers={"HX-Refresh": "true"})
            await response(scope, receive, send)
            return
        if player == OWNER_ID:
            _note_seen(OWNER_ID)
            await self.app(scope, receive, send)
            return
        token = set_current_player(player)
        try:
            try:
                ensure_player_loaded()
            except Exception as error:  # noqa: BLE001 — сейв не прочитан: не играть «с нуля» поверх него
                import traceback
                print(f"Не удалось загрузить сейв игрока {player!r}: {error}")
                traceback.print_exc()
                if request.headers.get("hx-request"):
                    # htmx не показывает ответ с ошибкой — перезагрузить страницу
                    # целиком, чтобы игрок увидел сообщение ниже.
                    response = HTMLResponse("", status_code=200, headers={"HX-Refresh": "true"})
                    await response(scope, receive, send)
                    return
                back = ('<form method="post" action="/save/main"><button>Вернуться к основному сейву</button></form>'
                        if player == OWNER_SECOND_SAVE_ID else "")
                response = HTMLResponse(
                    "Не удалось загрузить сейв из таблицы. Обнови страницу чуть позже. " + back,
                    status_code=503)
                await response(scope, receive, send)
                return
            # Второй сейв владельца – тот же человек: отмечаем владельца, но
            # уровень в списке игроков остаётся от основного сейва.
            _note_seen(OWNER_ID if player == OWNER_SECOND_SAVE_ID else player,
                       with_level=player != OWNER_SECOND_SAVE_ID)
            if player == OWNER_SECOND_SAVE_ID:
                _note_seen(OWNER_SECOND_SAVE_ID)       # и сам второй сейв – его уровень и когда им играли
            await self.app(scope, receive, send)
        finally:
            reset_current_player(token)


app.add_middleware(_PlayerMiddleware)

# Static files (0.2.4l) — apple-touch-icon (180×180 PNG для iOS home-screen),
# favicon.png (96×96, значок вкладки браузера), CSS / картинки. Mount по пути
# /static. С 0.3.0n оба значка — картинка из ChatGPT (герой в красной куртке),
# уменьшенная `sips`; scripts/generate_favicon.py устарел (рисовал эмодзи).
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")


def _compute_progress_pct(start_ts, end_ts, now_ts) -> float:
    """Процент выполнения активной сессии. Защита от деления на ноль / отрицательного.

    Возвращает значение в диапазоне [0, 100]. Если start/end отсутствуют или
    end <= start (не должно быть в нормальной игре, но edge case) — возвращает 0.
    """
    if start_ts is None or end_ts is None or end_ts <= start_ts:
        return 0.0
    return float(max(0.0, min(100.0, (now_ts - start_ts) / (end_ts - start_ts) * 100)))


class StepsAppliedResult:
    """Результат применения новых шагов через `_apply_new_steps()`."""
    def __init__(self, applied: bool, steps_today: int, steps_can_use: int,
                 logged: bool, error: Optional[str] = None):
        self.applied = applied
        self.steps_today = steps_today
        self.steps_can_use = steps_can_use
        self.logged = logged
        self.error = error


def _apply_new_steps(steps_value: int, source: str = "web",
                     ts: Optional[float] = None) -> StepsAppliedResult:
    """Применяет новое значение шагов к state и пишет в steps_log.

    Контракт (4.48.2):
    - Validation: `steps_value > state.steps.today` (строго больше) и прирост
      не больше `bonus.MAX_STEPS_PER_UPDATE` (6.10, 0.2.8 — считается от
      значения, сверенного со steps_log). Иначе applied=False (введённое
      значение не применяется; сверка со steps_log перед отказом могла
      поднять today до уже записанного с другого устройства).
    - Sheets log пишется ДО применения к state. Если падает — state не меняется,
      возвращается applied=False + error.
    - При успехе: state.steps.today обновляется, steps.can_use пересчитывается.
    - Day rollover (4.54.0.2): перед валидацией зовём save_game_date_last_enter
      — если игрок открыл страницу вчера и submit'ит сегодня (или вкладка живёт
      через midnight без F5), state.steps.today обнулится и валидация пройдёт.
      Без этого ввод "100 шагов" блокировался stale значением вчерашних 8k.
    - source — 'web' / 'manual' / 'auto' / etc; пишется в steps_log.
    """
    state = game.state
    if state is None:
        return StepsAppliedResult(False, 0, 0, False, "state not initialized")

    # Day rollover (4.54.0.2): если первое действие на новый день идёт через
    # POST /api/steps (например с iPhone Shortcut, без предварительного GET /),
    # state в RAM ещё с вчера. Без этой проверки ввод "100 шагов" отвергся бы
    # как меньше вчерашних. Если rollover фактически произошёл — persist
    # свежий state, чтобы CLI и web видели одно и то же.
    # 6.2 (0.2.9, по ревью): при смене дня сначала берём состояние из облака
    # (try_reload_state: загрузка → смена дня → сохранение → сверка). Обычный
    # случай — CLI или другое устройство уже сменили день и сохранили: тогда
    # смена дня здесь — no-op, без второго «new_day» в истории и без конфликта.
    if str(state.date_last_enter) != str(datetime.now().date()):
        if try_reload_state().ok:
            state = game.state
        elif str(game.state.date_last_enter) == str(datetime.now().date()):
            # Загрузка прошла и сменила день, но сохранение упёрлось в
            # конфликт (повторный STALE внутри try_reload_state). Смена дня
            # не сохранена — тот же исход, что ниже: шаги не пишем.
            state = game.state
            invalidate_last_reload()
            return StepsAppliedResult(
                applied=False,
                steps_today=state.steps.today,
                steps_can_use=state.steps.can_use,
                logged=False,
                error=STALE_MARKER,
            )
    old_date = state.date_last_enter
    save_game_date_last_enter(state)
    if state.date_last_enter != old_date:
        # Облако недоступно — меняем день локально. Не глотать конфликт:
        # другой процесс записал раньше — шаги не пишем, память пометим
        # устаревшей (следующий запрос — полная загрузка), вызывающий покажет
        # «Состояние обновлено извне» и перезагрузку (API — 409).
        if _persist_and_handle_stale(endpoint='steps_rollover') is not None:
            invalidate_last_reload()
            return StepsAppliedResult(
                applied=False,
                steps_today=state.steps.today,
                steps_can_use=state.steps.can_use,
                logged=False,
                error=STALE_MARKER,
            )

    if steps_value <= state.steps.today:
        return StepsAppliedResult(
            applied=False,
            steps_today=state.steps.today,
            steps_can_use=state.steps.can_use,
            logged=False,
            error=f"Введённое значение должно быть больше текущего ({state.steps.today}).",
        )

    # 6.10 — не больше MAX_STEPS_PER_UPDATE за один ввод (защита от опечатки).
    # Считаем от свежего значения: шаги, введённые с другого устройства или из
    # CLI, этот процесс видит только после сверки с steps_log (иначе честные
    # +10 000 к чужим 15 000 отклонились бы как +22 000 к устаревшим 3 000).
    # Сверка — после смены дня выше, иначе сегодняшние записи ушли бы во вчера.
    # Сверка — только когда ввод превышает лимит относительно памяти: обычный
    # ввод не тратит лишнее чтение таблицы.
    from bonus import steps_increase_error
    too_much = steps_increase_error(state.steps.today, steps_value)
    if too_much:
        from characteristics import apply_steps_log_max_merge
        apply_steps_log_max_merge(state)
        if steps_value <= state.steps.today:
            return StepsAppliedResult(
                applied=False,
                steps_today=state.steps.today,
                steps_can_use=state.steps.can_use,
                logged=False,
                error=f"Введённое значение должно быть больше текущего ({state.steps.today}).",
            )
        too_much = steps_increase_error(state.steps.today, steps_value)
    if too_much:
        return StepsAppliedResult(
            applied=False,
            steps_today=state.steps.today,
            steps_can_use=state.steps.can_use,
            logged=False,
            error=too_much,
        )

    # Пишем в Sheets первым — если упадёт, state не трогаем.
    log_ts = ts if ts is not None else datetime.now().timestamp()
    try:
        storage.append_steps(ts=log_ts, steps=steps_value, source=source)
    except Exception as e:
        return StepsAppliedResult(
            applied=False,
            steps_today=state.steps.today,
            steps_can_use=state.steps.can_use,
            logged=False,
            # 0.3.0p — лимит Google: понятный текст с числом секунд, без
            # английского «Sheets unavailable».
            error=(str(e) if _is_sheets_quota_error(e) else f"Sheets unavailable: {e}"),
        )

    # Применяем к state в памяти (max-merge).
    previous = state.steps.today
    state.steps.today = steps_value
    state.steps.can_use = state.steps.today - state.steps.used + total_bonus_steps(state)
    # 4.6 — log_event ввода шагов через web / api.
    from history import log_event
    log_event('steps_set', source=source, value=steps_value, previous=previous)

    # 4.48.3 — clear «🎁 Находка» banner: steps submit это user-mutation,
    # banner должен исчезнуть. Steps не идут через _persist_and_handle_stale
    # (steps_log append-only, без save_safe) — clearing здесь explicit.
    state.last_adventure_drop = None

    return StepsAppliedResult(
        applied=True,
        steps_today=state.steps.today,
        steps_can_use=state.steps.can_use,
        logged=True,
    )


def _dashboard_context(request: Request, steps_error: Optional[str] = None,
                       steps_form_open: bool = False,
                       work_error: Optional[str] = None,
                       skill_error: Optional[str] = None,
                       gym_error: Optional[str] = None,
                       drop_error: Optional[str] = None,
                       adventure_error: Optional[str] = None,
                       inventory_sort: str = 'default',
                       loadout_error: Optional[str] = None,
                       bank_error: Optional[str] = None,
                       forge_error: Optional[str] = None,
                       triumphs_error: Optional[str] = None,
                       defer_sync: bool = False) -> dict:
    """Собирает все данные, нужные dashboard и status-fragment шаблонам.

    `steps_error` / `steps_form_open` — флаги для отрисовки формы ввода шагов:
    при ошибке валидации/Sheets форма остаётся открытой с подсказкой.

    `work_error` — текст ошибки от валидации Work-формы (показывается прямо
    в блоке Work). При None — никаких сообщений.

    `skill_error` — аналогично для блока Skills (4.48.8).

    `defer_sync` (4.48.5.5) — read-only режим для мгновенного shell-рендера
    GET /. При True пропускаются все side-effect / Sheets / persist вызовы
    (day rollover, level-up persist, auto-finalize сессий, auto-collect drop) —
    рендерим текущий in-memory state как есть. Тяжёлый authoritative sync делает
    `GET /reload` (defer_sync=False) сразу после загрузки страницы. Так GET /
    не блокируется на Sheets и не дублирует не-идемпотентный `new_day` лог.
    View-билдеры и away-report строятся в обоих режимах (это чистый display).
    """
    state = game.state
    if state is None:
        raise RuntimeError("game.state не инициализирован – должен быть вызван init_game_state() в lifespan.")

    # Day rollover (4.54.0.2). Defense-in-depth: основной триггер —
    # try_reload_state на GET /reload, но если вкладка живёт через midnight и
    # делает только submit формы (которые не зовут try_reload_state), без
    # этой проверки рендер показал бы вчерашние today/used/daily_bonus.
    # save_game_date_last_enter idempotent: на тот же день no-op.
    # defer_sync: пропускаем — rollover не идемпотентен (пишет new_day лог),
    # его делает /reload.
    if not defer_sync:
        save_game_date_last_enter(state)

    # Energy regen (0.2.1c follow-up). Каждый рендер пересчитываем энергию
    # по той же формуле, что в CLI (functions.energy_time_charge). Persist
    # в Sheets/CSV не делаем — энергия меняется часто, дёргать Sheets на
    # каждый F5 бессмысленно. При следующей mutation (work start / steps)
    # persist подтянет актуальный state. Если uvicorn рестартанётся —
    # state.energy_time_stamp из Sheets всё ещё валидный, на первый
    # рендер energy_time_charge досчитает прирост за пропущенное время.
    energy_time_charge(state)

    # Level-up detection (0.2.1d / 4.48.8). В CLI update_level() вызывается
    # из status_bar на каждом тике; в web без этой проверки уровень не
    # апается даже после прохождения порога total_used. Web-only игрок
    # никогда не увидел бы очков навыков. Persist если level фактически
    # изменился — иначе CLI после рестарта не увидит новый level (и start_*
    # mutation тоже подхватит, но это требует от игрока что-то сделать).
    char_level = CharLevel(state)
    if not defer_sync:
        pre_level = state.char_level.level
        char_level.update_level()
        if state.char_level.level != pre_level:
            persist_state_to_cloud()

    # Auto-finalize сессий по таймеру (training / work / adventure). Каждый
    # рендер проверяет .end и если время вышло — начисляет награду + persist.
    # Так web не требует отдельного "Claim"-клика (CLI делает то же в main loop).
    # 4.48.5.1 (0.2.5a): atomic save-first pattern — STALE → rollback +
    # state.finalize_stale=True (поднят в _render_dashboard_or_stale).
    # 4.48.3: adventure-финализатор захватывает дроп в state.last_adventure_drop
    # (runtime-only) для «🎁 Находка» banner'а сквозь F5.
    # defer_sync: пропускаем — финализаторы делают persist (Sheets write);
    # /reload через 1-2 сек закроет завершённые сессии (см. 4.48.5.5).
    if not defer_sync:
        skill_training_check_done(state)
        work_check_done(state)
        _finalize_adventure_with_drop_capture(state)
        # 4.59.4.2 — финализатор Кузницы (repair/craft по таймеру). Сам делает
        # save-first persist + STALE-rollback (как work_check_done).
        from forge import forge_check_done
        forge_check_done(state)

    # 4.48.9 — Auto-accrue банковских процентов на каждом render. Симметрично
    # CLI bank_menu (capitalize-on-change). preview_deposit_amount /
    # preview_loan_amount в _build_bank_view учитывают capitalized state.
    # Persist НЕ делается на render (как energy_time_charge) — следующая
    # mutation подтянет snapshot. Idempotent при тут же повторном вызове.
    from bank import accrue_deposit, accrue_loan
    accrue_deposit(state)
    accrue_loan(state)

    # 4.50.2 — Auto-collect pending drop если место освободилось (продажа
    # предмета / прокачка backpack_skill / снятие экипировки) с момента
    # последнего рендера. Симметрично CLI main loop'у в game.py.
    # Persist обязателен: иначе после перезагрузки CLI вытащит stale snapshot
    # и pending воскреснет. Помещаем ПОСЛЕ всех auto-finalize'ов чтобы любое
    # освобождение слота из них (work / training не освобождают, но для
    # будущих расширений) тоже попало под этот хук.
    # defer_sync: пропускаем — auto-collect делает persist; /reload подхватит.
    if not defer_sync:
        from bonus import auto_collect_pending_drop
        if auto_collect_pending_drop(state) is not None:
            persist_state_to_cloud()

    # Параметры для JS-таймера энергии в _status_fragment.html (data-attrs).
    # JS раз в 60 сек обновляет цифру, считая `min(energy + floor((now-stamp)/interval), max)`.
    # 0.2.4i (task 4.21) — interval теперь зависит от energy_regen_skill, не speed_skill.
    from bonus import energy_regen_interval
    energy_interval_sec = energy_regen_interval(60, state)
    # Computed energy_max (4.48.4.1 / 0.2.1g) — теперь не читается из state-кэша,
    # вычисляется из источников каждый рендер.
    from bonus import compute_energy_max
    energy_max_now = compute_energy_max(state)

    # char_level уже создан выше (для update_level call) — переиспользуем.
    now_ts = datetime.now().timestamp()

    # Active sessions — конвертируем datetime в Unix timestamp для JS-таймера и progress-bar.
    training_start_ts = state.training.timestamp if state.training.active and state.training.timestamp else None
    training_end_ts = state.training.time_end.timestamp() if state.training.active and state.training.time_end else None
    work_start_ts = state.work.start.timestamp() if state.work.active and state.work.start else None
    work_end_ts = state.work.end.timestamp() if state.work.active and state.work.end else None
    # 4.23 — earnings_boost preview для активной смены. salary в state базовая,
    # эффективная вычисляется на лету (recompute — реагирует на прокачку skill).
    work_effective_salary = apply_earnings_boost(state.work.salary, state) if state.work.active else 0.0
    work_effective_total = round(work_effective_salary * state.work.hours, 2) if state.work.active else 0.0
    # Adventure start_ts/end_ts уже хранятся как float timestamps.
    adv_start_ts = state.adventure.start_ts if state.adventure.active and state.adventure.start_ts else None
    adv_end_ts = state.adventure.end_ts if state.adventure.active and state.adventure.end_ts else None
    # 4.59.4.2 — Forge session start/end уже float timestamps.
    forge_start_ts = state.forge.timestamp if state.forge.active and state.forge.timestamp else None
    forge_end_ts = state.forge.end_ts if state.forge.active and state.forge.end_ts else None

    adventure_finished = (
        state.adventure.active
        and adv_end_ts is not None
        and adv_end_ts <= now_ts
    )

    # Initial server-side значения прогресс-баров (клиент будет двигать раз в секунду).
    # Work progress вернулся в 0.2.1v (запрос пользователя) — без подписи %, чисто бар.
    training_progress = _compute_progress_pct(training_start_ts, training_end_ts, now_ts)
    work_progress = _compute_progress_pct(work_start_ts, work_end_ts, now_ts)
    adv_progress = _compute_progress_pct(adv_start_ts, adv_end_ts, now_ts)
    forge_progress = _compute_progress_pct(forge_start_ts, forge_end_ts, now_ts)

    # Уровень навыка для текущей тренировки — для отображения "до какого уровня".
    training_skill_target = None
    if state.training.active and state.training.skill_name:
        try:
            training_skill_target = getattr(state.gym, state.training.skill_name) + 1
        except AttributeError:
            training_skill_target = None

    # Кол-во занятых слотов экипировки (для summary `(N/7)`).
    equipment_slots_list = [
        state.equipment.head, state.equipment.neck, state.equipment.torso,
        state.equipment.finger_01, state.equipment.finger_02,
        state.equipment.legs, state.equipment.foots,
        state.equipment.back,  # 4.51 — рюкзак считается в worn-count
    ]
    equipment_worn = sum(1 for s in equipment_slots_list if s is not None)

    # Skill allocation (4.48.8): pre-computed список навыков для UI.
    # Блок видим только если up_skills > 0 (управляется в шаблоне).
    skill_options = _build_skill_options(state)

    # Gym skill training (4.48.4 / 0.2.1e): pre-computed список 8 навыков.
    gym_skills = _build_gym_skills(state)

    # Work UI: либо меню вакансий (когда не работаешь), либо форма "+N часов"
    # (когда уже работаешь). Расчёт max_hours и pre-computed hour_options
    # делаем в Python — Jinja остаётся тонким слоем рендера. Почасовых кнопок
    # до 8, кнопка «Max» — до WORK_MAX_HOURS (24), как в CLI Work.ask_hours.
    work_add_shortfall = ""
    work_add_max_option = None
    if state.work.active and state.work.work_type:
        work_vacancies = []
        work_helper = Work(state)
        cur_req = work_helper.work_requirements.get(state.work.work_type)
        work_max_add_hours = _max_work_hours(state, cur_req) if cur_req else 0
        work_add_hour_options = _build_hour_options(state, cur_req, work_max_add_hours) if cur_req else []
        work_add_max_option = _max_hour_option(state, cur_req, work_max_add_hours) if cur_req else None
        # Не хватает даже на +1 ч — показать конкретный дефицит (4.48.x).
        if cur_req and work_max_add_hours == 0:
            work_add_shortfall = _work_one_hour_shortfall(state, cur_req)
    else:
        work_vacancies = _build_work_vacancies(state)
        work_max_add_hours = 0
        work_add_hour_options = []

    return {
        "request": request,
        # Игрок, для которого отрисована страница: уходит в заголовок каждого её
        # запроса (`X-2Walks-Save`) — и в новом, и в старом интерфейсе.
        "page_player": _header_player(current_player_id()),
        "save_is_new": current_player_id() == OWNER_SECOND_SAVE_ID,
        # Вход (4.53.5): под каким именем вошли (у владельца — одно на оба сейва).
        "auth_on": web_auth.REQUIRED,
        "is_owner": _is_owner_request(),
        **_login_context(request),
        "version": VERSION,
        "state": state,
        "icon_loc": icon_loc(state),
        # Last reload status — UI показывает badge при ok=False (4.54.0).
        "last_reload": get_last_reload(),
        # 0.3.0p — лимит запросов Google: пауза с отсчётом и счётчик запросов
        # этого сервера за минуту (`sheets_quota.usage()`).
        "sheets_usage": _sheets_usage(),
        # Equipment counters (для свёрнутого summary блока).
        "equipment_worn": equipment_worn,
        "equipment_total_slots": 8,  # 4.51 — +слот «Спина» (рюкзак)
        # 4.50 — Capacity inventory (N/cap). cap = 10 + state.gym.backpack_skill.
        "inventory_capacity": backpack_capacity(state),
        # Steps + bonuses
        "stamina_bonus_steps": stamina_skill_bonus_def(state),
        "equipment_stamina_steps": equipment_bonus_stamina_steps(state),
        "daily_steps_bonus": daily_steps_bonus(state),
        "level_steps_bonus": level_steps_bonus(state),
        "total_bonus_steps": total_bonus_steps(state),
        "max_steps": state.steps.today + total_bonus_steps(state),
        "bonus_pct": bonus_percentage(state),
        # Energy + equipment bonuses
        # Эффективный daily-стрик (включая live-вклад сегодняшних 10k+).
        "daily_bonus_effective": effective_daily_bonus(state),
        # 4.68.1 — строка «🔥 Стрик» в Stats: days = effective (до 10k равен
        # хранимому стрику, после — уже с сегодняшним днём), active = порог
        # сегодня пройден, remaining = шагов до активации.
        "streak_view": {
            "days": effective_daily_bonus(state),
            "active": state.steps.today >= DAILY_BONUS_THRESHOLD,
            "remaining": max(0, DAILY_BONUS_THRESHOLD - state.steps.today),
        },
        "equipment_stamina_bonus": equipment_stamina_bonus(state),
        "equipment_energy_max_bonus": equipment_energy_max_bonus(state),
        "equipment_speed_skill_bonus": equipment_speed_skill_bonus(state),
        "equipment_luck_bonus": equipment_luck_bonus(state),
        # Level
        "char_level": char_level.level,
        "char_level_progress": char_level.progress_to_next_level(),
        "char_level_up_skills": state.char_level.up_skills,
        # Active sessions
        "training_start_ts": training_start_ts,
        "training_end_ts": training_end_ts,
        "training_progress": training_progress,
        "training_skill_target": training_skill_target,
        "work_start_ts": work_start_ts,
        "work_end_ts": work_end_ts,
        "work_effective_salary": work_effective_salary,
        "work_effective_total": work_effective_total,
        "work_progress": work_progress,
        "adv_start_ts": adv_start_ts,
        "adv_end_ts": adv_end_ts,
        "adv_progress": adv_progress,
        "adventure_finished": adventure_finished,
        # 4.59.4.2 — Forge session timers (repair/craft).
        "forge_start_ts": forge_start_ts,
        "forge_end_ts": forge_end_ts,
        "forge_progress": forge_progress,
        # Now (для server-side rendering первоначального countdown — клиент потом
        # пересчитывает на JS).
        "now_ts": now_ts,
        # Steps form state (4.48.2): error message + open/closed flag.
        "steps_error": steps_error,
        "steps_form_open": steps_form_open,
        # Energy regen (0.2.1c) — параметры для JS-таймера на клиенте.
        "energy_time_stamp": state.energy_time_stamp,
        "energy_interval_sec": energy_interval_sec,
        "energy_max_now": energy_max_now,
        # Skill allocation (4.48.8): список навыков с current-значениями.
        # Блок рендерится только если up_skills > 0 (state.char_level.up_skills).
        "skill_options": skill_options,
        "skill_error": skill_error,
        # Gym skill training (4.48.4 / 0.2.1e): список 8 навыков с pre-computed cost.
        "gym_skills": gym_skills,
        "gym_error": gym_error,
        # Work UI (4.48.5): меню вакансий или форма "+часы".
        "work_vacancies": work_vacancies,
        "work_max_add_hours": work_max_add_hours,
        "work_add_hour_options": work_add_hour_options,
        "work_add_max_option": work_add_max_option,
        "work_add_shortfall": work_add_shortfall,
        "work_error": work_error,
        # 4.50.2 — Pending drop UI: баннер + inline кнопки в инвентаре.
        # `active` = True если есть невыпавшая находка, `item` = parsed dict.
        "pending_drop_view": _build_pending_drop_view(state),
        "drop_error": drop_error,
        # 4.48.3 — Adventure section: list прогулок (locked/unlocked + costs + drop %).
        "adventure_view": _build_adventure_view(state),
        "adventure_error": adventure_error,
        # 4.48.6 — Inventory + Equipment mutation views (sell/wear/unwear UI).
        "inventory_view": _build_inventory_view(state, inventory_sort),
        "equipment_view": _build_equipment_view(state),
        "inventory_sort": inventory_sort,
        # 4.63.3 — Loadout: optimizer + presets UI.
        "loadout_view": _build_loadout_view(state),
        "loadout_error": loadout_error,
        # loadout_preview = None по дефолту; preview endpoints перезатирают
        # это поле в context dict непосредственно перед рендером.
        "loadout_preview": None,
        # 4.48.9 — Bank: депозиты + кредиты UI.
        "bank_view": _build_bank_view(state),
        "bank_error": bank_error,
        # 4.48.11 — Кузница: Repair + Crafting UI. forge_craft_preview = None
        # по дефолту; craft-preview endpoint перезатирает его перед рендером
        # (two-step preview pattern, как loadout_preview).
        "forge_view": _build_forge_view(state),
        "forge_error": forge_error,
        # 0.3.0m — готовый предмет ждёт в кузнице (инвентарь полон): плашка на
        # всех экранах с «Надеть»; None, когда ждать нечего.
        "forge_ready": _build_forge_ready_view(state),
        "forge_craft_preview": None,
        # 4.61 — Low quality warning для Stats area. Pre-computed dict с
        # broken (quality=0) и low (0 < quality < 20) listами equipped items.
        "low_quality_warning": _build_low_quality_warning(state),
        # 4.2 — «Пока тебя не было» report. Pre-computed view с events
        # списком + meta (since_dt, elapsed_label). has_events=False если
        # пусто (template не рендерит banner). Очищается ниже после rendering.
        "away_report": _build_away_report_view(state),
        # 4.62.7 — Triumphs view (pinned banner + unclaimed banner + main
        # section с categories/seals/backfill). Pre-computed dict с nested
        # structure для template rendering.
        "triumphs_view": _build_triumphs_view(state),
        "triumphs_error": triumphs_error,
        # 4.48.12 — уведомления о завершении активностей (работа / обучение /
        # приключение / кузница / уровень / авто-подбор). Стопка баннеров над
        # Stats. Runtime-only state.session_events, чистятся ТОЛЬКО по явному
        # dismiss (НЕ в _persist_and_handle_stale, НЕ здесь). Display-only —
        # строится в обоих режимах defer_sync.
        "session_events_view": _build_session_events_view(state),
    }


def _build_away_report_view(state) -> dict:
    """4.2 — Pre-compute report view для template. Очищает state.startup_report
    после первого build чтобы banner не появлялся на повторных F5."""
    if not state.startup_report:
        return {'has_events': False}
    from report import build_report_view
    view = build_report_view(state.startup_report, state.startup_report_since_ts)
    # Clear после первого build — banner показывается единожды на uvicorn
    # session. Следующий F5 не покажет (state.startup_report пустой).
    state.startup_report = []
    return view


def _build_forge_ready_view(state) -> Optional[dict]:
    """Готовый предмет, который ждёт в кузнице (0.3.0m): таймер дошёл, инвентарь
    полон. Строка предмета как в Инвентаре + свободные слоты для «Надеть».

    Занятый слот не предлагается (снятый предмет некуда положить), рюкзак – тоже
    по общему правилу сообщений: замена рюкзака меняет вместимость, но здесь слот
    «Спина» свободен, так что рюкзак надеть можно."""
    from forge import forge_ready_item, forge_waiting, forge_wear_slots
    from item_fields import first
    if not forge_waiting(state):
        return None
    item = forge_ready_item(state)
    if not item:
        return None
    row = _v2_item_row(item)
    item_type = first(item, 'item_type', None)
    row["img"] = _v2_item_img(item_type)
    row["emoji"] = next((e for key, e, _ in _ITEM_TYPE_GROUP_LABELS if key == item_type), "📦")
    repair = state.forge.op_type == 'repair'
    source = (state.forge.payload or {}).get('item') if repair else None
    row["quality_from"] = _v2_quality_label(source) if isinstance(source, dict) else ""
    slots = forge_wear_slots(state)
    all_slots = _ITEM_TYPE_TO_SLOTS.get(item_type, [])
    return {
        "item": row,
        "op": "repair" if repair else "craft",
        # Рюкзак в кузнице сам уменьшает вместимость: «инвентарь полон» тут
        # значит «без рюкзака предметы не помещаются» – текст плашки другой.
        "backpack": item_type == "backpack",
        "wear": [{"slot": slot,
                  "label": "Надеть" if len(all_slots) == 1
                  else f"На {_EQUIPMENT_SLOT_LABELS.get(slot, slot).lower()}"}
                 for slot in slots],
        # Для старого интерфейса и API – одной строкой.
        "text": row["title"] + (f" · качество {row['quality']}" if row.get("quality") else ""),
    }


def _forge_note_item(state, ev: dict, quality_from: Any = None) -> Optional[dict]:
    """Предмет в сообщении «Крафт / Ремонт завершён» нового интерфейса (0.3.0i):
    строка как в Инвентаре и кнопки «Надеть».

    Показ – по снимку в событии (переживает продажу и надевание), кнопки – по
    живому инвентарю: индекс ищется по identity, как у находки с прогулки;
    после перечитывания состояния – такой же предмет по полям; предмета в
    инвентаре нет – кнопок нет. Старое событие без снимка – None (сообщение
    остаётся текстом)."""
    snap = ev.get('item')
    if not isinstance(snap, dict) or not snap:
        return None
    row = _v2_item_row(snap)
    from item_fields import first
    item_type = first(snap, 'item_type', None)
    row["img"] = _v2_item_img(item_type)
    row["emoji"] = next((e for key, e, _ in _ITEM_TYPE_GROUP_LABELS if key == item_type), "📦")
    # «Было» – в том же виде, что и «стало» (одна функция подписи качества).
    row["quality_from"] = _v2_quality_label({"quality": [quality_from]}) if quality_from is not None else ""
    ref = ev.get('item_ref')
    index = next((i for i, it in enumerate(state.inventory) if it is ref), None) if ref is not None else None
    worn_now = ref is not None and any(
        getattr(state.equipment, slot, None) is ref
        for slots_of_type in _ITEM_TYPE_TO_SLOTS.values() for slot in slots_of_type)
    if index is None and not worn_now:
        # Состояние перечитано из таблицы (переход между экранами, F5) – предметы
        # в инвентаре уже другие объекты. Ищем такой же по полям: одинаковые
        # предметы взаимозаменяемы, надеть любой из них – то же самое. Если же
        # сам предмет уже надет – не ищем: иначе кнопка указала бы на его близнеца.
        index = next((i for i, it in enumerate(state.inventory) if it == snap), None)
    # Рюкзак из сообщения не надеваем: замена рюкзака меняет вместимость, вопрос
    # об этом задаёт экран «Экипировка» – остаётся «В инвентарь».
    slots = (_ITEM_TYPE_TO_SLOTS.get(item_type, [])
             if index is not None and item_type != 'backpack' else [])
    row["index"] = index
    row["wear"] = [{"slot": slot,
                    "label": "Надеть" if len(slots) == 1
                    else f"На {_EQUIPMENT_SLOT_LABELS.get(slot, slot).lower()}"}
                   for slot in slots]
    return row


def _build_session_events_view(state) -> list:
    """4.48.12 — Pre-compute баннеры о завершении активностей из
    `state.session_events` (runtime-only).

    Каждый элемент: {id, emoji, color, title, text, action}. `action` — None
    или dict для кнопки в баннере (сейчас только level_up → {'type':'allocate'}).
    Дроп остаётся ОТДЕЛЬНЫМ баннером (last_adventure_drop) — здесь его нет.

    НЕ очищает буфер — dismiss только по явной кнопке игрока
    (`/web/notifications/dismiss[_all]`). Display-only, строится в обоих
    режимах defer_sync.
    """
    from functions_02 import format_money, format_shift_hours
    out = []
    for ev in state.session_events:
        kind = ev.get('kind')
        eid = ev.get('id')
        if kind == 'work_done':
            vac_title = _WORK_DISPLAY.get(ev.get('vacancy'), {}).get(
                'title', ev.get('vacancy') or '?')
            out.append({
                'id': eid, 'emoji': '🏭', 'color': '#3b82f6',
                'title': 'Смена завершена',
                'text': (f"{vac_title} · заработано "
                         f"{format_money(ev.get('earned', 0))} $ за "
                         f"{format_shift_hours(ev.get('hours', 0))}"),
                'action': None,
            })
        elif kind == 'skill_upgraded':
            skill = ev.get('skill')
            stitle = _GYM_SKILL_DISPLAY.get(skill, {}).get(
                'title', (skill or '?').replace('_', ' ').title())
            out.append({
                'id': eid, 'emoji': '🏋', 'color': '#8b5cf6',
                'title': 'Обучение завершено',
                'text': (f"Навык {stitle}: "
                         f"{ev.get('from_level')} → {ev.get('to_level')}"),
                'action': None,
            })
        elif kind == 'adventure_done':
            from adventure_data import ADVENTURE_RU_LABELS
            name = ev.get('name')
            label = ADVENTURE_RU_LABELS.get(name, name or '?')
            # 4.48.12.1 — итог дропа в баннере + кнопки Надеть/Продать.
            # `drop` — статичный снапшот (переживает mutation, хранит «что
            # нашли» как лог). Кнопки же завязаны на ЖИВОЙ инвентарь: индекс
            # резолвится по identity (`is`) per-event ref — пока находка лежит
            # в инвентаре. После продажи/надевания/любой mutation предмет
            # уходит из инвентаря → index не найден → кнопки исчезают, текст
            # «Нашли…» остаётся. Per-event ref (а не глобальный
            # last_adventure_drop) корректен при нескольких adventure_done подряд.
            drop = ev.get('drop')
            if drop:
                # Цена продажи — с навыком «Торговец», как в строках инвентаря
                # (продажа и так шла по ней; плашка показывала базовую цену).
                # Авто-продажа (`sold`, drop_force_sold) уже записала цену с
                # «Торговцем» — второй раз не умножаем. Копия — снапшот в
                # событии не трогаем.
                from bonus import apply_trader
                price = float(drop.get('price') or 0)
                sell = price if drop.get('disposition') == 'sold' else apply_trader(price, state)
                drop = dict(drop, sell_price=sell)
            ref = ev.get('drop_ref')
            drop_index = None
            if ref is not None:
                for i, inv_item in enumerate(state.inventory):
                    if inv_item is ref:
                        drop_index = i
                        break
            out.append({
                'id': eid, 'emoji': '🗺', 'color': '#10b981',
                'title': 'Приключение пройдено',
                'text': f"{label}",
                'drop': drop,
                # 0.3.0k — вещь на продажу вместо пустого захода: {'name', 'price'}
                # (цена уже с «Торговцем», деньги начислены) либо None.
                'junk': (dict(ev['junk'], img=_v2_junk_img(ev['junk'].get('name')))
                         if isinstance(ev.get('junk'), dict) else ev.get('junk')),
                'drop_actions': {
                    'can_act': drop_index is not None,
                    'index': drop_index,
                    'is_ring': bool(drop) and drop.get('item_type') == 'ring',
                    # 0.3.0p — находка и надетое в её слотах строками (v2).
                    'compare': (_v2_drop_compare(state, state.inventory[drop_index])
                                if drop_index is not None else None),
                },
                'action': None,
            })
        elif kind == 'forge_repaired':
            itype = (ev.get('item_type') or '?')
            out.append({
                'id': eid, 'emoji': '🔨', 'color': '#0891b2',
                'title': 'Ремонт завершён',
                'text': (f"{str(itype).title()} {ev.get('grade') or ''} · "
                         f"quality {ev.get('from_quality')} → "
                         f"{ev.get('to_quality')}"),
                'item': _forge_note_item(state, ev, quality_from=ev.get('from_quality')),
                'action': None,
            })
        elif kind == 'forge_crafted':
            itype = (ev.get('item_type') or '?')
            out.append({
                'id': eid, 'emoji': '🔨', 'color': '#0891b2',
                'title': 'Крафт завершён',
                'text': f"{str(itype).title()} {ev.get('to_grade') or ''}",
                'item': _forge_note_item(state, ev),
                'action': None,
            })
        elif kind == 'level_up':
            pts = ev.get('points_gained', 0)
            out.append({
                'id': eid, 'emoji': '⭐', 'color': '#f59e0b',
                'title': 'Повышение уровня',
                'text': (f"Уровень {ev.get('from_level')} → "
                         f"{ev.get('to_level')} (+{pts} очк. навыков)"),
                'action': {'type': 'allocate'},
            })
        elif kind == 'drop_auto_collected':
            itype = (ev.get('item_type') or '?')
            out.append({
                'id': eid, 'emoji': '🎁', 'color': '#10b981',
                'title': 'Находка подобрана',
                'text': (f"Освободилось место – {str(itype).title()} "
                         f"{ev.get('grade') or ''} в инвентаре"),
                'action': None,
            })
    return out


def _build_low_quality_warning(state) -> dict:
    """4.61 — Pre-compute warning dict для low/broken equipped items.

    Returns: {'broken': [items quality=0], 'low': [items 0<quality<20]}.
    Шаблон показывает блок warning если любой list не пуст.
    """
    from equipment_bonus import low_quality_equipped_items
    all_low = low_quality_equipped_items(state, threshold=20)
    broken = [i for i in all_low if first(i, 'quality', 0) == 0]
    low = [i for i in all_low if first(i, 'quality', 0) > 0]
    return {'broken': broken, 'low': low}


# ----------------------------------------------------------------------------
# Новый интерфейс (4.69; по умолчанию с 0.2.7z — `/`, старый — `/classic`). На тех же
# endpoint'ах и том же `_dashboard_context`: отличается только шаблонами.
#
# Как фрагмент попадает в нужный интерфейс: страница помечает все свои
# HTMX-запросы заголовком `X-2Walks-UI` (hx-headers на <body>): `v2` — главный
# экран, `v2:<экран>` — экран локации. `_render_dashboard_or_stale` — единая
# точка рендера — подменяет `_status_fragment.html` на фрагмент этого экрана
# (`_V2_SCREENS`). Поэтому ни один mutation-endpoint про v2 не знает.
#
# Экраны — отдельные страницы (`/`, `/work`, …), переход между ними —
# обычная ссылка. Чтобы каждый переход не запускал синхронизацию с Sheets
# (2–5 сек overlay), страница после загрузки зовёт дешёвый `GET /status`, если
# последний успешный reload был меньше `_V2_SYNC_FRESH_SEC` назад, и полный
# `GET /reload` — иначе (см. `_v2_shell`).
#
# Графика подключается постепенно: файл `web/static/v2/img/<имя>.(webp|png|jpg)`
# появился → он рисуется вместо заглушки (эмодзи на градиенте). Список имён —
# `web/static/v2/img/README.md`.
# ----------------------------------------------------------------------------

_V2_UI_HEADER = "x-2walks-ui"
_V2_IMG_DIR = Path(__file__).parent / "static" / "v2" / "img"
# svg — векторные иконки, нарисованные кодом (0.2.9a): чёткие на любом
# размере, 1–3 КБ. Растр в приоритете — если положить .webp с тем же именем,
# возьмётся он.
_V2_IMG_EXTENSIONS = ("webp", "png", "jpg", "svg")


# Экраны нового интерфейса: ключ — имя в адресе (`/<ключ>`) и в заголовке
# (`v2:<ключ>`). Новый экран = запись здесь + фрагмент + ветка в `_build_v2_view`.
_V2_SCREENS: dict[str, dict[str, str]] = {
    "home": {"fragment": "v2/_home_fragment.html", "title": "2Walks"},
    "work": {"fragment": "v2/_work_fragment.html", "title": "Работа"},
    "adventure": {"fragment": "v2/_adventure_fragment.html", "title": "Приключение"},
    "gym": {"fragment": "v2/_gym_fragment.html", "title": "Спортзал"},
    "bank": {"fragment": "v2/_bank_fragment.html", "title": "Банк"},
    "inventory": {"fragment": "v2/_inventory_fragment.html", "title": "Инвентарь"},
    "equipment": {"fragment": "v2/_equipment_fragment.html", "title": "Экипировка"},
    "forge": {"fragment": "v2/_forge_fragment.html", "title": "Кузница"},
    "character": {"fragment": "v2/_character_fragment.html", "title": "Персонаж"},
    "triumphs": {"fragment": "v2/_triumphs_fragment.html", "title": "Достижения"},
    # Вход и приложение (0.3.0g): имя и адрес игрока, приглашение, выход, версия.
    "settings": {"fragment": "v2/_settings_fragment.html", "title": "Настройки"},
    # Список игроков (4.53.6) – экран только для владельца: остальным вместо
    # него отдаётся главный (`_v2_screen`) или 404 (`_v2_shell`).
    "players": {"fragment": "v2/_players_fragment.html", "title": "Игроки"},
    # Журнал событий (0.3.0o) – открывается с «Настроек»; у каждого игрока свой.
    "journal": {"fragment": "v2/_journal_fragment.html", "title": "Журнал"},
}
_V2_OWNER_SCREENS = frozenset({"players"})
# Сколько секунд после успешной синхронизации переход между экранами
# обходится без нового похода в Sheets.
_V2_SYNC_FRESH_SEC = 60


def _v2_screen(request: Request) -> Optional[str]:
    """Экран нового интерфейса, с которого пришёл запрос, или None (старый UI).

    `v2` → главный; `v2:work` → «Работа»; `v2:<неизвестный>` → главный (лучше
    знакомый экран, чем разметка старого интерфейса внутри нового).
    """
    value = request.headers.get(_V2_UI_HEADER, "").strip().lower()
    if value == "v2":
        return "home"
    if value.startswith("v2:"):
        name = value[3:]
        if name in _V2_OWNER_SCREENS and not _is_owner_request():
            return "home"                       # экран владельца другим игрокам не отдаётся
        return name if name in _V2_SCREENS else "home"
    return None


def _v2_money(amount: float, decimals: int = 2) -> str:
    """Деньги в новом интерфейсе: `1 770.90` (разряды через пробел, как шаги).

    `decimals` — знаков после точки; 3 — для мелких сумм вроде процентов за
    день (`0.098`), где два знака округляют слишком грубо."""
    return format_money(amount, decimals).replace(",", " ")


templates.env.filters["v2money"] = _v2_money


# Единая таблица «эмодзи ресурса → нарисованный значок» нового интерфейса
# (0.2.9g, просьба владельца: значки в шапке и в тексте расходились). Ею
# пользуются макрос `ui.mini(emoji)` (эмодзи в шаблоне) и фильтр `v2icons`
# (готовая строка с сервера, например «Не хватает: 🏃 нужно …»). Новый значок
# ресурса — строка здесь и файл в `web/static/v2/img/`; в шаблонах нового
# интерфейса эмодзи ресурса голым текстом не писать. Нет файла — остаётся
# эмодзи.
_V2_EMOJI_ICONS: dict[str, str] = {
    "🏃": "icon-steps", "🔋": "icon-energy", "💰": "icon-money",
    "⚡": "icon-speed", "🍀": "icon-luck", "🎒": "item-backpack",
    "🕑": "icon-time",
    "⭐": "icon-level", "🔥": "icon-streak",      # как в карточке статистики на главном
    # Служебные значки (0.3.0l, лист из ChatGPT). «⚠️» (с вариантным селектором)
    # стоит раньше «⚠»: фильтр `v2icons` заменяет по порядку, иначе селектор
    # остался бы в тексте. 🛠 – пометка «сломан» (щит с трещиной): молот 🔨
    # занят Кузницей. Кубок и домик – те же картинки, что на нижних вкладках.
    "🔒": "ui-lock", "🔨": "ui-hammer", "🛠": "ui-broken", "👑": "ui-crown",
    "📌": "ui-pin", "🏅": "ui-seal", "🎯": "ui-target", "📊": "ui-chart",
    "💸": "ui-loan", "⚠️": "ui-warn", "⚠": "ui-warn", "❌": "ui-error",
    "🔍": "ui-search", "🏆": "tab-triumphs", "🏠": "tab-home",
    "🎁": "ui-gift",                              # находка (0.3.0t)
    # Значки навыков «Спортзала» (0.3.0u, лист из ChatGPT). Карта, гантель и
    # завод – они же в заголовках сообщений о завершённой прогулке, тренировке
    # и смене.
    "🗺": "ui-map", "🏋": "ui-dumbbell", "🏭": "ui-factory",
    "🏷": "ui-tag", "💵": "ui-cash", "💎": "ui-gem",
    "🏦": "ui-bank", "💳": "ui-card", "📉": "ui-down",
    "📚": "ui-books", "🧰": "ui-toolbox",
    # Третий лист (0.3.0v): журнал, сообщения, окно идущей сессии. ⏳ и ⏲ –
    # одни песочные часы; 🪙 – запасной значок «вещь на продажу» (у каждой
    # вещи своя картинка `junk-<ключ>`), 📦 – предмет неизвестного типа.
    "🧥": "ui-wear", "📜": "ui-scroll", "🔧": "ui-wrench", "🌅": "ui-sunrise",
    "📦": "ui-box", "🛒": "ui-basket", "🪙": "junk-oldcoin",
    "⏱": "ui-stopwatch", "⏳": "ui-hourglass", "⏲": "ui-hourglass",
    "📅": "ui-calendar", "🏁": "ui-finish",
}


# Картинка вещи на продажу (0.3.0l): название из `drop.JUNK_NAMES` → файл
# `junk-<ключ>`. Новому названию нужна своя картинка – за этим следит тест.
_V2_JUNK_IMAGES: dict[str, str] = {
    'Старая монета': 'junk-coin', 'Ржавый ключ': 'junk-key',
    'Потёртый компас': 'junk-compass', 'Сломанные часы': 'junk-watch',
    'Медная пуговица': 'junk-button', 'Пустая фляга': 'junk-flask',
    'Обрывок карты': 'junk-map', 'Серебряная ложка': 'junk-spoon',
    'Старинный значок': 'junk-badge', 'Треснувший бинокль': 'junk-binoculars',
}


def _v2_junk_img(name: Any) -> Optional[str]:
    """Адрес картинки вещи на продажу или None (тогда в сообщении – эмодзи)."""
    key = _V2_JUNK_IMAGES.get(str(name or ''))
    return _v2_asset(key) if key else None


def _v2_emoji_img() -> dict[str, str]:
    """Эмодзи → адрес картинки, только для тех, у кого файл есть.

    Типы предметов добавляются из `_ITEM_TYPE_GROUP_LABELS` (🪖 → `item-helmet`
    и т.д.) — то же имя файла, что берёт `_v2_item_img` для строк предметов:
    значок типа в фильтре Инвентаря и картинка в строке предмета — один файл."""
    names = dict(_V2_EMOJI_ICONS)
    names.update({emoji: f"item-{key}" for key, emoji, _ in _ITEM_TYPE_GROUP_LABELS})
    found = ((emoji, _v2_asset(name)) for emoji, name in names.items())
    return {emoji: url for emoji, url in found if url}


@pass_context
def _v2_icons(context: Any, text: Any) -> Markup:
    """Фильтр `v2icons`: в готовой строке заменяет эмодзи ресурсов на те же
    значки, что ставит `ui.mini`. Текст экранируется; без картинок строка
    остаётся как была. Таблицу берёт из данных экрана (`v2.emoji_img` — она
    собирается один раз на ответ); вне экрана — собирает сам."""
    out = str(escape("" if text is None else text))
    v2 = context.get("v2") if context is not None else None
    table = v2.get("emoji_img") if isinstance(v2, dict) and "emoji_img" in v2 else _v2_emoji_img()
    for emoji, url in table.items():
        img = f'<img src="{escape(url)}" alt="" class="mini-ico">'
        # Эмодзи может прийти с вариантным селектором (U+FE0F) – убираем его
        # вместе с эмодзи, иначе невидимый знак остаётся в тексте.
        out = out.replace(emoji + '\ufe0f', img).replace(emoji, img)
    return Markup(out)


templates.env.filters["v2icons"] = _v2_icons
# Глобальная функция для `ui.mini`: макрос работает и без данных экрана.
templates.env.globals["v2_emoji_img"] = _v2_emoji_img


def _v2_static(name: str) -> str:
    """URL своего css/js с `?m=<mtime>`: правка файла видна сразу, без сброса
    кэша браузера (важно при просмотре с телефона во время разработки)."""
    path = Path(__file__).parent / "static" / "v2" / name
    try:
        stamp = int(path.stat().st_mtime)
    except OSError:
        stamp = 0
    return f"/static/v2/{name}?m={stamp}"


def _v2_asset(*names: str) -> Optional[str]:
    """URL первой найденной картинки из `names` или None (тогда — заглушка).

    Несколько имён = от частного к общему (`session-work-watchman` → `session-work`).
    `?m=<mtime>` — чтобы замена файла сразу была видна, без сброса кэша браузера.
    """
    for name in names:
        for ext in _V2_IMG_EXTENSIONS:
            path = _V2_IMG_DIR / f"{name}.{ext}"
            if path.is_file():
                return f"/static/v2/img/{name}.{ext}?m={int(path.stat().st_mtime)}"
    return None


def _v2_regen_text(interval: float) -> str:
    """Скорость регенерации словами: «+1 энергия каждые 54.6 сек · 65.9 в час»
    (0.3.0i; один знак – при базе 60 интервал кратен 0.6 сек)."""
    from bonus import energy_per_hour
    return f"+1 энергия каждые {interval:.1f} сек · {energy_per_hour(interval):.1f} в час"


def _v2_energy_eta(energy: int, energy_max: int, interval_sec: float,
                   stamp: float, now_ts: float) -> str:
    """«Через сколько энергия станет полной»: `38 мин` / `1 ч 12 мин`, пусто —
    если уже полная. Та же арифметика, что у регенерации (+1 за `interval_sec`
    от `stamp`); минуты округляются вверх. JS-близнец — `energyEtaText` в
    `web/static/v2/app.js` (обновляет подпись раз в минуту) — править оба."""
    if energy >= energy_max or not interval_sec or interval_sec <= 0:
        return ""
    seconds = (energy_max - energy) * interval_sec - max(0.0, now_ts - (stamp or now_ts))
    # Дробный интервал: 100 × 40.2 = 4020.0000000001 – без округления минута лишняя.
    seconds = round(seconds, 6)
    if seconds <= 0:
        return ""
    minutes = int(-(-seconds // 60))
    hours, mins = divmod(minutes, 60)
    return f"{hours} ч {mins} мин" if hours else f"{mins} мин"


def _v2_pct(value: float, total: float) -> float:
    if not total or total <= 0:
        return 0.0
    return round(max(0.0, min(100.0, value / total * 100)), 2)


def _v2_forge_percent(payload: dict) -> int:
    """Процент ремонта из сессии – целым (как у финализатора); мусор – 0."""
    try:
        return int(payload.get("percent") or 0)
    except (TypeError, ValueError):
        return 0


def _v2_forge_session_title(state) -> str:
    """Что сейчас в кузнице, одной строкой и полностью: «Крафт · Ожерелье S+ ·
    +5 Stamina», «Ремонт · Ожерелье A · +10%». Заголовок карточки на экране
    «Кузница» и окна сессии на любом экране (готовая подпись старого
    интерфейса английская: «Necklace s+grade»). Предмета в сессии нет – пусто
    (окно тогда покажет прежнюю подпись)."""
    payload = state.forge.payload or {}
    repair = state.forge.op_type == "repair"
    item = payload.get("item") if repair else payload.get("result")
    if not isinstance(item, dict) or not item:
        return ""
    subject = _v2_item_row(item)
    what = " ".join(part for part in (subject["name"], subject["grade"]) if part)
    if repair:
        return f"Ремонт · {what} · +{_v2_forge_percent(payload)}%"
    return f"Крафт · {what} · {subject['bonus_label']}"


def _v2_forge_session_lines(state, fallback: str) -> tuple[str, str, str, str]:
    """Подписи карточки кузницы на главном (0.3.0i, выбор владельца):
    (верхняя строка, бонус, название предмета, эмодзи типа предмета) –
    «Крафт S+» и «[значок] Ожерелье · Stamina +5»; у ремонта «Ремонт +10%».

    Характеристика – словом, число после неё. В узкой карточке (две и больше
    сессий) во второй строке около 14 знаков, поэтому название предмета там
    прячет CSS (`.sub-name`) – остаётся «[значок] Stamina +5»; грейда у ремонта
    нет по той же причине (он виден на экране «Кузница»). Предмета в сессии
    нет или он непонятен – прежние «Кузница» и готовая подпись, без значка."""
    payload = state.forge.payload or {}
    repair = state.forge.op_type == "repair"
    item = payload.get("item") if repair else payload.get("result")
    if not isinstance(item, dict) or not item:
        return "Кузница", fallback, "", ""
    row = _v2_item_row(item)
    if repair:
        percent = _v2_forge_percent(payload)
        title = f"Ремонт +{percent}%" if percent else "Ремонт"
    else:
        title = f"Крафт {row['grade']}".strip()
    # Подпись бонуса – «+5 Stamina»; у рюкзака «+6 слотов» остаётся как есть.
    amount, _, what = row["bonus_label"].partition(" ")
    bonus = row["bonus_label"] if row["char"] == "backpack_capacity" or not what else f"{what} {amount}"
    from item_fields import first
    item_type = first(item, 'item_type', None)
    emoji = next((e for key, e, _ in _ITEM_TYPE_GROUP_LABELS if key == item_type), "")
    return title, bonus, row["name"], emoji


def _build_v2_sessions(state, context: dict) -> list:
    """Карточки активных сессий для главного экрана v2 (до 4 одновременно)."""
    from adventure_data import ADVENTURE_RU_LABELS
    out = []
    if state.work.active:
        display = _WORK_DISPLAY.get(state.work.work_type or "", {})
        out.append({
            "kind": "work", "modal": "modal-work-session",
            "title": "Работа",
            "subtitle": display.get("title") or (state.work.work_type or "?").title(),
            "emoji": display.get("icon", "🏭"),
            # Имя вакансии в путь — только известное (work_type из сейва: мусорное
            # значение не должно уходить в файловую систему).
            "img": (_v2_asset(f"session-work-{state.work.work_type}", "session-work")
                    if state.work.work_type in _WORK_DISPLAY else _v2_asset("session-work")),
            "start_ts": context["work_start_ts"], "end_ts": context["work_end_ts"],
            "progress": context["work_progress"], "finished": False,
        })
    if state.training.active:
        skill = state.training.skill_name or ""
        subtitle = _GYM_SKILL_DISPLAY.get(skill, {}).get(
            "title", skill.replace("_", " ").title() or "?")
        target = context["training_skill_target"]
        if target is not None:
            subtitle = f"{subtitle} → {target} ур."
        out.append({
            "kind": "training", "modal": "modal-training-session",
            "title": "Спортзал", "subtitle": subtitle, "emoji": "🏋",
            "img": _v2_asset("session-gym"),
            "start_ts": context["training_start_ts"], "end_ts": context["training_end_ts"],
            "progress": context["training_progress"], "finished": False,
        })
    if state.adventure.active:
        name = state.adventure.name or ""
        out.append({
            "kind": "adventure", "modal": "modal-adventure-session",
            "title": "Приключение",
            "subtitle": ADVENTURE_RU_LABELS.get(name, name.title() or "?"),
            "emoji": "🗺",
            "img": _v2_asset("session-adventure"),
            "start_ts": context["adv_start_ts"], "end_ts": context["adv_end_ts"],
            "progress": context["adv_progress"],
            "finished": context["adventure_finished"],
        })
    forge_session = context["forge_view"].get("active_session")
    if state.forge.active and forge_session:
        forge_title, forge_sub, forge_item, forge_icon = _v2_forge_session_lines(state, forge_session["label"])
        out.append({
            "kind": "forge", "modal": "modal-forge-session",
            "title": forge_title, "subtitle": forge_sub, "emoji": "🔨",
            "sub_name": forge_item, "sub_icon": forge_icon,      # «[значок] Ожерелье · » перед бонусом
            "full": _v2_forge_session_title(state),      # заголовок окна сессии
            "img": _v2_asset("session-forge"),
            "start_ts": context["forge_start_ts"], "end_ts": context["forge_end_ts"],
            "progress": context["forge_progress"],
            "finished": bool(context.get("forge_ready")),     # предмет готов и ждёт
        })
    return out


def _v2_hour_choices(options: list, max_option: Optional[dict]) -> list:
    """Почасовые варианты + «Max» одним списком для чипов выбора часов.
    Последний вариант (наибольший) выбран по умолчанию — типичный случай
    «запустить на максимум» остаётся в одно нажатие."""
    choices = [dict(opt, is_max=False, label=str(opt["h"])) for opt in options]
    if max_option:
        choices.append(dict(max_option, is_max=True, label=f'Max · {max_option["h"]} ч'))
    for choice in choices:
        choice["checked"] = False
    if choices:
        choices[-1]["checked"] = True
    return choices


def _build_v2_work_view(state, context: dict) -> dict:
    """Экран «Работа»: вакансии с выбором часов либо активная смена с
    добавлением часов. Все цифры — из готового контекста (`work_vacancies`,
    `work_add_hour_options`, …), которым пользуется и старый интерфейс."""
    requirements = Work(state).work_requirements
    if state.work.active and state.work.work_type:
        return {
            "active": True,
            "salary_per_hour": context["work_effective_salary"],
            "total": context["work_effective_total"],
            "hours": state.work.hours,
            "add_choices": _v2_hour_choices(context["work_add_hour_options"],
                                            context["work_add_max_option"]),
            "add_shortfall": context["work_add_shortfall"],
            "add_missing": (_v2_work_missing(state, requirements.get(state.work.work_type))
                            if context["work_add_shortfall"] else []),
            "vacancies": [],
        }
    vacancies = []
    for vac in context["work_vacancies"]:
        vacancies.append({
            "key": vac["key"], "title": vac["title"], "icon": vac["icon"],
            # Та же картинка, что у карточки активной смены этой вакансии.
            "img": _v2_asset(f'session-work-{vac["key"]}', "session-work"),
            "salary_per_hour": vac["salary_per_hour"],
            "steps_per_hour": vac["steps_per_hour"],
            "energy_per_hour": vac["energy_per_hour"],
            "max_hours": vac["max_hours"],
            "choices": _v2_hour_choices(vac["hour_options"], vac["max_option"]),
            "shortfall": vac["shortfall"],
            "missing": _v2_work_missing(state, requirements.get(vac["key"])) if vac["shortfall"] else [],
        })
    return {"active": False, "vacancies": vacancies}


# Куда идёт человечек на дорожке «туда и обратно» (экран «Приключение»):
# значок-заглушка места и подписи фаз. Картинка места — `adventure-<имя>`.
_V2_ADVENTURE_PLACES: dict[str, dict[str, str]] = {
    # `name` – подпись места на карте прогулки (0.3.0r).
    "walk_easy":   {"emoji": "🏞", "out": "Идём к озеру", "at": "Гуляем у озера",
                    "name": "Озеро"},
    "walk_normal": {"emoji": "🏘", "out": "Идём по району", "at": "В конце района",
                    "name": "Район"},
    "walk_hard":   {"emoji": "🌲", "out": "Идём в лес", "at": "Гуляем по лесу",
                    "name": "Лес"},
    "walk_15k":    {"emoji": "🌄", "out": "Идём к холмам", "at": "На холмах",
                    "name": "Холмы"},
    "walk_20k":    {"emoji": "🏕", "out": "Идём к стоянке", "at": "На стоянке",
                    "name": "Стоянка"},
    "walk_25k":    {"emoji": "⛰", "out": "Идём к горе", "at": "У подножия горы",
                    "name": "Гора"},
    "walk_30k":    {"emoji": "🏔", "out": "Идём к вершине", "at": "На вершине",
                    "name": "Вершина"},
}
_V2_ADVENTURE_PLACE_DEFAULT = {"emoji": "🗺", "out": "Идём к цели", "at": "На месте",
                               "name": "Цель"}
# Доли времени прогулки: до OUT — идём туда, до BACK — на месте, дальше — обратно.
_V2_JOURNEY_OUT = 0.45
_V2_JOURNEY_BACK = 0.55


def _v2_journey(progress_pct: float) -> tuple[float, str]:
    """Где человечек на дорожке и какая фаза — по проценту прогулки.

    Возвращает (позиция 0..1 от дома до места, фаза `out`/`at`/`back`/`done`).
    Первые 45% времени идём туда, 45–55% стоим на месте, остаток — обратно.
    JS-близнец — `journeyState` в `web/static/v2/app.js` (двигает человечка
    каждую секунду) — править оба."""
    p = max(0.0, min(1.0, (progress_pct or 0.0) / 100.0))
    if p >= 1.0:
        return 0.0, "done"
    if p < _V2_JOURNEY_OUT:
        return round(p / _V2_JOURNEY_OUT, 4), "out"
    if p <= _V2_JOURNEY_BACK:
        return 1.0, "at"
    return round((1.0 - p) / (1.0 - _V2_JOURNEY_BACK), 4), "back"


def _v2_journey_leg(progress_pct: float) -> float:
    """Доля ТЕКУЩЕГО отрезка прогулки (0..1) – для жёлтой полосы и процента под
    картой: дорога туда, стоянка на месте и дорога домой заполняют полосу каждая
    заново (решение владельца, 0.3.0r). JS-близнец – `journeyLeg` в `app.js`."""
    p = max(0.0, min(1.0, (progress_pct or 0.0) / 100.0))
    if p >= 1.0:
        return 1.0
    if p < _V2_JOURNEY_OUT:
        return p / _V2_JOURNEY_OUT
    if p <= _V2_JOURNEY_BACK:
        return (p - _V2_JOURNEY_OUT) / (_V2_JOURNEY_BACK - _V2_JOURNEY_OUT)
    return (p - _V2_JOURNEY_BACK) / (1.0 - _V2_JOURNEY_BACK)


def _v2_clock(seconds: float) -> str:
    """Время строкой «1:12:00» (с днями – «2д 3:04:05») – таймер под картой
    прогулки. JS-близнец – `journeyClock` в `app.js`."""
    sec = max(0, int(seconds))
    days, rest = divmod(sec, 86400)
    hours, rest = divmod(rest, 3600)
    core = f"{hours}:{rest // 60:02d}:{rest % 60:02d}"
    return f"{days}д {core}" if days else core


# Карта приключений (0.2.9b): прогулка → (x %, y %, короткая подпись). Координаты —
# в процентах от фона `adventure-map` (вертикальный, 360×514 — та же пропорция
# задана блоку карты в CSS, иначе точки съедут с тропы); тропа
# на фоне проходит через те же точки — менять вместе с картинкой. Порядок прогулок —
# цепочка разблокировки, маршрут идёт снизу вверх. Подписи дальних прогулок — как
# в их названиях («15к» … «30к»): так решил владелец.
_V2_ADVENTURE_MAP: dict[str, tuple[float, float, str]] = {
    "walk_easy":   (36.7, 80.2, "Озеро"),
    "walk_normal": (71.7, 74.7, "Район"),
    "walk_hard":   (83.3, 61.5, "Лес"),
    "walk_15k":    (48.9, 55.6, "15к"),
    "walk_20k":    (20.0, 46.3, "20к"),
    "walk_25k":    (42.2, 33.9, "25к"),
    "walk_30k":    (54.4, 14.0, "30к"),
}
_V2_ADVENTURE_MAP_HOME: tuple[float, float] = (12.8, 86.8)


# Раскладка точек для карты-картинки из ChatGPT (`adventure-map.webp`, 0.2.9d):
# у неё своя тропа, поэтому свои координаты (в процентах от картинки 1024×1462 —
# та же пропорция 360:514). Домик нарисован на самой картинке — отдельный значок
# не нужен, ссылка на главный экран лежит поверх него. Нарисованная кодом карта
# (`adventure-map.svg`) осталась запасной со своей раскладкой `_V2_ADVENTURE_MAP`:
# какая картинка найдена, та раскладка и берётся. Менять картинку — менять и точки.
_V2_ADVENTURE_MAP_RASTER: dict[str, tuple[float, float, str]] = {
    "walk_easy":   (32.7, 90.6, "Озеро"),
    "walk_normal": (73.2, 88.2, "Район"),
    "walk_hard":   (72.8, 58.8, "Лес"),
    "walk_15k":    (46.7, 52.7, "15к"),
    "walk_20k":    (45.4, 40.2, "20к"),
    "walk_25k":    (50.8, 27.7, "25к"),
    "walk_30k":    (60.5, 9.2, "30к"),
}
# Кнопка «Дом» на карте-картинке (0.2.9i, просьба владельца) — видимая ссылка на
# главный экран в левом нижнем углу карты. Картинка — тот самый домик над
# озером, вырезанный из карты (`adventure-home`); нет файла — значок вкладки
# «Главная». Невидимая область поверх нарисованного домика осталась (кто
# привык нажимать на него).
_V2_ADVENTURE_MAP_HOME_BUTTON: tuple[float, float] = (10.5, 91.5)
# Кнопка пока ВЫКЛЮЧЕНА (решение владельца 07.12.2026: «уберём, потом добавим»).
# Разметка, стили и картинка `adventure-home.webp` оставлены — чтобы вернуть,
# достаточно поставить True (и выбрать место: варианты — design/map-home-positions.png).
_V2_ADVENTURE_MAP_HOME_BUTTON_ON = False
_V2_ADVENTURE_MAP_RASTER_HOME: tuple[float, float] = (17.4, 78.7)


# Маршрут на карте прогулки (0.3.0r): тропа, нарисованная на карте-картинке
# `adventure-map.webp`, точками в пикселях картинки `_V2_ADVENTURE_ROAD_SIZE`
# (снята с картинки по сетке; первая точка – дверь домика у озера). Прогулка идёт
# по тропе до точки с номером из `_V2_ADVENTURE_ROUTE_UPTO`, затем к своей точке
# на карте (`_V2_ADVENTURE_MAP_RASTER`). Менять картинку карты – менять и тропу.
_V2_ADVENTURE_ROAD_SIZE: tuple[int, int] = (900, 1285)
_V2_ADVENTURE_ROAD: tuple[tuple[int, int], ...] = (
    (205, 1078), (240, 1100), (300, 1122), (380, 1150), (440, 1195), (500, 1238),
    (580, 1240), (630, 1205), (610, 1150), (550, 1112), (480, 1085), (468, 1050),
    (510, 1022), (590, 992), (650, 955), (640, 918), (570, 895), (480, 880),
    (430, 855), (445, 822), (520, 800), (600, 780), (655, 752), (640, 715),
    (560, 692), (470, 675), (430, 655), (440, 625), (520, 602), (590, 580),
    (585, 548), (505, 527), (420, 515), (440, 490), (520, 470), (600, 442),
    (622, 415), (585, 390), (505, 370), (450, 345), (468, 300), (505, 250),
    (530, 190),
)
_V2_ADVENTURE_ROUTE_UPTO: dict[str, int] = {
    "walk_easy": 2, "walk_normal": 8, "walk_hard": 21, "walk_15k": 25,
    "walk_20k": 31, "walk_25k": 38, "walk_30k": 42,
}


def _v2_route(name: str) -> list[tuple[float, float]]:
    """Маршрут прогулки по карте-картинке: плавная линия (сплайн Катмулла – Рома)
    через точки тропы от дома до места. Пусто – у прогулки нет маршрута."""
    upto = _V2_ADVENTURE_ROUTE_UPTO.get(name)
    spot = _V2_ADVENTURE_MAP_RASTER.get(name)
    if upto is None or not spot:
        return []
    w, h = _V2_ADVENTURE_ROAD_SIZE
    pts: list[tuple[float, float]] = [(float(x), float(y)) for x, y in _V2_ADVENTURE_ROAD[:upto + 1]]
    pts.append((spot[0] * w / 100.0, spot[1] * h / 100.0))
    out: list[tuple[float, float]] = []
    for i in range(len(pts) - 1):
        p0, p1, p2, p3 = pts[max(0, i - 1)], pts[i], pts[i + 1], pts[min(len(pts) - 1, i + 2)]
        for k in range(8):
            t = k / 8.0
            out.append(tuple(  # type: ignore[arg-type]
                round(0.5 * (2 * p1[c] + (-p0[c] + p2[c]) * t
                             + (2 * p0[c] - 5 * p1[c] + 4 * p2[c] - p3[c]) * t * t
                             + (-p0[c] + 3 * p1[c] - 3 * p2[c] + p3[c]) * t ** 3), 1)
                for c in (0, 1)))
    out.append((round(pts[-1][0], 1), round(pts[-1][1], 1)))
    return out


def _v2_route_split(points: list[tuple[float, float]], pos: float,
                    back: bool = False) -> dict:
    """Делит маршрут в точке `pos` (0 – дом, 1 – место): пройденная часть (на пути
    туда – от дома до героя, на обратном – от места до героя), остаток,
    где стоит герой и смотрит ли он влево (по ходу движения; на обратном пути ход
    обратный). JS-близнец – `routeSplit` в `app.js` (двигает героя каждую секунду)."""
    pos = max(0.0, min(1.0, pos))
    seg = [math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1])
           for i in range(1, len(points))]
    need = sum(seg) * pos
    done = [points[0]]
    here, rest, dx = points[-1], [points[-1]], 0.0
    for i in range(1, len(points)):
        length = seg[i - 1]
        if need <= length:
            k = need / length if length else 0.0
            here = (points[i - 1][0] + (points[i][0] - points[i - 1][0]) * k,
                    points[i - 1][1] + (points[i][1] - points[i - 1][1]) * k)
            rest = [here] + list(points[i:])
            dx = points[i][0] - points[i - 1][0]
            break
        need -= length
        done.append(points[i])
        dx = points[i][0] - points[i - 1][0]
    done.append(here)
    # Остаток – от места к герою: точки пунктира привязаны к месту и не «ползут».
    rest = rest[::-1]
    if back:
        # Обратный путь: пройдено – от места до героя, осталось – от дома до героя
        # (красная линия растёт от места к дому, как и на пути туда).
        done, rest = rest, done
    return {"done": done, "rest": rest, "x": here[0], "y": here[1],
            "flip": (dx > 0) if back else (dx < 0)}


def _v2_points(points: list[tuple[float, float]]) -> str:
    """Точки линии для SVG: «x,y x,y …»."""
    return " ".join(f"{x:.1f},{y:.1f}" for x, y in points)


def _v2_short_steps(steps: int) -> str:
    """Шаги коротко для подписи на карте и нехватки в окне: 2 275 → «2.3к»,
    13 650 → «13.7к», 10 000 → «10к», 950 → «950». Округление — ВВЕРХ до
    десятой: подпись не обещает меньше, чем спишется, а нехватка «(−2.5к)» не
    меньше настоящей (ввёл столько — хватит)."""
    if steps < 1000:
        return str(int(steps))
    k = (Decimal(int(steps)) / 1000).quantize(Decimal("0.1"), rounding=ROUND_CEILING)
    text = str(k)
    return (text[:-2] if text.endswith(".0") else text) + "к"


def _ru_plural(n: int, one: str, few: str, many: str) -> str:
    """Русское склонение по числу: 1 заход, 2 захода, 5 заходов (11–14 — «заходов»)."""
    n = abs(int(n))
    if 11 <= n % 100 <= 14:
        return many
    if n % 10 == 1:
        return one
    return few if 2 <= n % 10 <= 4 else many


def _v2_walk_check(name: str, done: int, locked: bool) -> Optional[dict]:
    """Отметка прогулки на карте: None — закрыта замком или ещё не пройдена;
    `done` — пройдена нужное число раз (зелёная); `part` — начата (жёлтая)."""
    from adventure_data import unlock_need
    need = unlock_need(name)
    if locked or done <= 0:
        return None
    if done >= need:
        return {"kind": "done", "text": "пройдено"}
    return {"kind": "part", "text": f"пройдено {done} из {need}"}


def _v2_adventure_odds(state, name: str) -> Optional[dict]:
    """Шансы находки строками (0.2.9b): по строке на грейд и итог «Любой предмет».

    У строки два числа: `base` — шанс с учётом удачи, `now` — с учётом ещё и
    бонуса за пустые заходы (на экране «26.05% → 40.48%», вторая цифра зелёная).
    Если бонуса нет, `boosted` ложно и показывается одно число. Счётчик бонуса:
    пустой заход → +1, находка → 0; при счётчике N игра делает N+1 попыток
    (см. `drop.py`). None — прогулка неизвестна или шансов нет."""
    from drop import apply_pity_to_probabilities, compute_grade_probabilities
    try:
        plain = compute_grade_probabilities(name, state)
    except Exception:  # noqa: BLE001 — неизвестная прогулка
        return None
    count = max(0, int(state.adventure.pity.get(name, 0) or 0))
    current = apply_pity_to_probabilities(plain, count)
    boosted = count > 0

    def row(label: str, before: float, after: float, total: bool = False) -> dict:
        return {"label": label, "base": f"{before * 100:.2f}%", "now": f"{after * 100:.2f}%",
                # Прибавку показываем, только если она видна в двух знаках.
                "boosted": boosted and f"{before * 100:.2f}" != f"{after * 100:.2f}", "total": total}

    rows = [row(_GRADE_LABELS.get(grade, grade.upper()), float(plain.get(grade, 0.0)), p)
            for grade, p in current.items() if grade != "nothing" and p >= 0.0001]
    if not rows:
        return None
    rows.append(row("Любой предмет", 1.0 - float(plain.get("nothing", 0.0)),
                    1.0 - float(current.get("nothing", 0.0)), total=True))
    # 0.3.0k — у прогулок с мусором заход без экипировки не пустой: строка с
    # шансом вещи на продажу (он же шанс «ничего» – с бонусом за пустые заходы
    # уменьшается). Ставится после итога, чтобы «Любой предмет» остался про экипировку.
    from drop import junk_gives
    junk_row = None
    if junk_gives(name):
        junk_row = row("Вещь на продажу", float(plain.get("nothing", 0.0)),
                       float(current.get("nothing", 0.0)))
        junk_row["junk"] = True
    # Подпись под шансами: «Бонус за 2 пустых захода: +14.43%» (0.3.0h, просьба
    # владельца: «Бонус» с большой, число жирным). Прибавка – разница ПОКАЗАННЫХ
    # чисел итоговой строки «Любой предмет» (оба уже округлены до сотых): считать
    # от неокруглённых нельзя – подпись расходилась бы со строкой на 0.01.
    bonus = None
    if any(r["boosted"] for r in rows):
        shown_before = round((1.0 - float(plain.get("nothing", 0.0))) * 100, 2)
        shown_after = round((1.0 - float(current.get("nothing", 0.0))) * 100, 2)
        gain = shown_after - shown_before
        bonus = {"count": count,
                 "word": _ru_plural(count, "пустой заход", "пустых захода", "пустых заходов"),
                 "gain": f"{gain:.2f}" if rows[-1]["boosted"] and gain >= 0.005 else ""}
    if junk_row is not None:
        # У прогулки с одним грейдом (30к) итог «Любой предмет» повторяет строку
        # грейда – вместо него встаёт строка мусора: высота окна прогулки не
        # растёт, «Начать» по-прежнему видна без прокрутки на 393×705.
        from adventure_data import adventure_data_table
        table_row: Any = adventure_data_table.get(name) or {}
        if len(table_row.get("drops") or []) == 1 and len(rows) == 2:
            rows.pop()
        rows.append(junk_row)
    return {"rows": rows, "bonus": bonus}


def _v2_drop_types(state) -> list[dict]:
    """Строка «Какой предмет выпадет» в окне прогулки (0.3.0h, выбор владельца):
    шанс каждого типа предмета при находке. Одинаковая у всех прогулок – тип от
    прогулки не зависит (`drop.type_probabilities`). Порядок – как у групп
    инвентаря, чтобы значок всегда стоял на своём месте. `top` – у типа с самым
    высоким шансом, только если он один (при удаче 0 пять типов равны – рамки нет)."""
    from drop import type_probabilities
    probs = type_probabilities(state)
    rows = []
    for item_type, emoji, label in _ITEM_TYPE_GROUP_LABELS:
        if item_type not in probs:
            continue
        rows.append({"type": item_type, "emoji": emoji, "label": label,
                     "img": _v2_asset(f"item-{item_type}"),
                     "pct": f"{probs[item_type] * 100:.1f}", "top": False})
    # Лидер – по ПОКАЗАННЫМ числам: два типа с одинаковым «18.6» не должны
    # отличаться рамкой из-за разницы в сотых.
    if rows:
        best = max(float(r["pct"]) for r in rows)
        leaders = [r for r in rows if float(r["pct"]) == best]
        if len(leaders) == 1:
            leaders[0]["top"] = True
    return rows


def _build_v2_adventure_view(state, context: dict) -> dict:
    """Экран «Приключение»: список прогулок либо идущая прогулка с дорожкой
    «туда и обратно». Цифры — из готового `adventure_view` (тот же билдер, что
    у старого интерфейса); здесь только значки, картинки и дорожка."""
    base = context["adventure_view"]
    walks = []
    for adv in base["adventures"]:
        place = _V2_ADVENTURE_PLACES.get(adv["name"], _V2_ADVENTURE_PLACE_DEFAULT)
        walks.append(dict(
            adv,
            emoji=place["emoji"],
            odds=None if adv["locked"] else _v2_adventure_odds(state, adv["name"]),
            # Та же отметка, что у точки на карте: зелёная — закрыта, жёлтая — начата.
            check=_v2_walk_check(adv["name"], state.adventure.counters.get(adv["name"], 0), bool(adv["locked"])),
            # Имя — из фиксированного списка `_ADVENTURE_DISPLAY`, не из сейва.
            img=_v2_asset(f'adventure-{adv["name"]}'),
            # Широкая картинка места (файл 3:2) — обложка окна прогулки; с 0.3.0h
            # показывается полосой 11:4 (обрезка сверху и снизу — см. `.adv-cover img`).
            img_wide=_v2_asset(f'adventure-{adv["name"]}-wide'),
            # Нехватка шагов коротко — для строки цены в окне: «27 300 (−25.7к)».
            missing_steps_short=_v2_short_steps(int((adv.get("missing") or {}).get("steps") or 0)),
            done_count=state.adventure.counters.get(adv["name"], 0),
        ))
    # Карта: точка на каждую прогулку. Состояние — открыта / закрыта / идёт.
    active_name = (state.adventure.name or "") if base["active"] else ""
    # Раскладка точек — под ту картинку, которая найдена: растровая (ChatGPT) или
    # нарисованная кодом (она же — когда картинки нет вовсе).
    map_img = _v2_asset("adventure-map")
    raster = bool(map_img) and not map_img.split("?", 1)[0].endswith(".svg")
    layout = _V2_ADVENTURE_MAP_RASTER if raster else _V2_ADVENTURE_MAP
    home = _V2_ADVENTURE_MAP_RASTER_HOME if raster else _V2_ADVENTURE_MAP_HOME
    nodes = []
    for w in walks:
        spot = layout.get(w["name"])
        if not spot:
            continue
        nodes.append({
            "name": w["name"], "x": spot[0], "y": spot[1],
            # Подпись точки (0.2.9i, решение владельца): «Озеро · 🏃2.3к» — место
            # и НАСТОЯЩАЯ цена в шагах с учётом скидок; значок шагов стоит перед
            # числом (понятно, что это шаги). У дальних место — пока базовое
            # число («30к · 🏃27.3к»): позже его заменит название.
            "label": spot[2],
            "price": _v2_short_steps(int(w["cost_steps"])),
            # Цена зелёная — шагов хватает, красная — нет; во время идущей
            # прогулки и у закрытых — обычного цвета (None).
            # Находка ждёт (0.3.0o) — пойти нельзя никуда: цена тоже обычного цвета.
            "steps_ok": (None if base["active"] or w["locked"] or base.get("blocked")
                         else not (w.get("missing") or {}).get("steps")),
            # Не хватает энергии — батарея после цены.
            "short_energy": (not base["active"] and not w["locked"] and not base.get("blocked")
                             and bool((w.get("missing") or {}).get("energy"))),
            "title": w["label"], "emoji": w["emoji"], "img": w["img"],
            "locked": bool(w["locked"]), "current": w["name"] == active_name,
            "done_count": w["done_count"],
            # Отметка в углу точки (0.2.9c): зелёная галочка — прогулка закрыта
            # (пройдена столько раз, сколько нужно для следующей); жёлтая —
            # начата, но ещё не закрыта (только при своём пороге больше 1; с 0.3.0k таких нет).
            "check": _v2_walk_check(w["name"], w["done_count"], bool(w["locked"])),
        })
    view: dict = {"active": bool(base["active"]), "walks": walks, "journey": None, "current": None,
                  # 0.3.0o – ждёт находка (старт закрыт) / инвентарь полон (предупреждение).
                  "blocked": bool(base.get("blocked")), "blocked_text": base.get("blocked_text", ""),
                  "full_warning": base.get("full_warning", ""),
                  "full_warning_short": base.get("full_warning_short", ""),
                  "types": _v2_drop_types(state),
                  "map": {"img": map_img, "nodes": nodes,
                          # `drawn` — домик уже есть на картинке: значок не рисуем.
                          "home": {"x": home[0], "y": home[1], "drawn": raster},
                          # Видимая кнопка «Дом» — только на карте-картинке: на
                          # нарисованной кодом значок домика уже стоит.
                          "home_button": ({"x": _V2_ADVENTURE_MAP_HOME_BUTTON[0],
                                           "y": _V2_ADVENTURE_MAP_HOME_BUTTON[1],
                                           "img": _v2_asset("adventure-home"),
                                           "icon": _v2_asset("tab-home")}
                                          if raster and _V2_ADVENTURE_MAP_HOME_BUTTON_ON else None)}}
    if base["active"]:
        name = state.adventure.name or ""
        known = name in _V2_ADVENTURE_PLACES
        place = _V2_ADVENTURE_PLACES.get(name, _V2_ADVENTURE_PLACE_DEFAULT)
        finished = bool(context["adventure_finished"])
        pos, phase = _v2_journey(100.0 if finished else context["adv_progress"])
        phases = {"out": place["out"], "at": place["at"],
                  "back": "Идём домой", "done": "Вернулись домой"}
        view["journey"] = {
            "start_ts": context["adv_start_ts"], "end_ts": context["adv_end_ts"],
            # Серверное «сейчас»: по нему JS поправляет часы телефона, иначе при
            # спешащих часах кнопка итога появлялась бы раньше, чем сервер готов.
            "now_ts": context["now_ts"],
            "pos": pos, "phase": phase, "phases": phases, "text": phases[phase],
            "place_emoji": place["emoji"],
            "place_img": _v2_asset(f"adventure-{name}") if known else None,
            "walker_img": _v2_asset("adventure-walker"),
            "finished": phase == "done",
        }
        j = view["journey"]
        # Полоса текущего отрезка и процент с сотыми (0.3.0r).
        start, end = context["adv_start_ts"], context["adv_end_ts"]
        pct = 100.0 if finished else float(context["adv_progress"] or 0.0)
        j["leg_pct"] = f"{_v2_journey_leg(pct) * 100:.2f}"
        # Таймер перед процентом (0.3.0s, решение владельца): сколько осталось до конца
        # ТЕКУЩЕГО отрезка – до места, до выхода домой, до дома. Отдельной строки
        # времени больше нет. JS-близнец – `syncJourney` в `app.js`.
        j["left_clock"] = ""
        if start and end and end > start:
            total = end - start
            now = min(max(float(context["now_ts"]), start), end)
            edge = {"out": start + total * _V2_JOURNEY_OUT, "at": start + total * _V2_JOURNEY_BACK,
                    "back": end}.get(phase)
            if edge is not None:
                j["left_clock"] = _v2_clock(math.ceil(max(0.0, edge - now)))
        # Карта с маршрутом – только на карте-картинке (у запасной, нарисованной
        # кодом, тропа другая): без неё остаётся прежняя дорожка.
        route = _v2_route(name) if raster else []
        j["map"] = None
        if route:
            rw, rh = _V2_ADVENTURE_ROAD_SIZE
            split = _v2_route_split(route, pos, back=phase in ("back", "done"))
            j["map"] = {
                "img": map_img, "w": rw, "h": rh, "route": _v2_points(route),
                "done": _v2_points(split["done"]), "rest": _v2_points(split["rest"]),
                "hero_x": round(split["x"] / rw * 100, 3), "hero_y": round(split["y"] / rh * 100, 3),
                "flip": split["flip"], "hero_img": _v2_asset("icon-steps"),
                "home_x": round(route[0][0] / rw * 100, 3), "home_y": round(route[0][1] / rh * 100, 3),
                "home_img": _v2_asset("tab-home"),
                "dest_x": round(route[-1][0] / rw * 100, 3), "dest_y": round(route[-1][1] / rh * 100, 3),
                "dest_name": place["name"],
            }
        view["current"] = next((w for w in walks if w["name"] == name), None)
    return view


# Группы навыков на экране «Спортзал»: (ключ, значок, название, навыки).
# Навык из `_GYM_SKILL_DISPLAY`, не попавший ни в одну группу, уходит в «Прочее»
# — новый навык не пропадёт с экрана, даже если его забыли сюда вписать.
_V2_GYM_GROUPS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("body", "💪", "Тело",
     ("stamina", "energy_max_skill", "energy_regen_skill", "speed_skill", "luck_skill")),
    ("steps", "👣", "Экономия шагов",
     ("move_optimization_adventure", "move_optimization_gym", "move_optimization_work")),
    ("energy", "⚡", "Экономия энергии",
     ("energy_optimization_adventure", "energy_optimization_gym", "energy_optimization_work")),
    ("money", "💰", "Деньги", ("money_saving", "earnings_boost", "trader")),
    ("bank", "🏦", "Банк",
     ("banking_interest_rate", "loan_capacity", "loan_interest_reduction")),
    ("forge", "🔨", "Кузница",
     ("forge_steps_saving", "forge_money_saving", "forge_repair_quality", "forge_speed")),
    ("other", "🎒", "Прочее", ("inspiration", "backpack_skill", "neatness_in_using_things")),
)


def _v2_xp_to_next_level(state) -> tuple[bool, int]:
    """(уровень максимальный?, сколько опыта не хватает до следующего уровня)."""
    from level import CharLevel

    char_level = CharLevel(state)
    level = int(state.char_level.level)
    at_cap = level >= char_level.MAX_LEVEL or level not in char_level.LEVEL_THRESHOLDS
    if at_cap:
        return True, 0
    return False, max(0, int(char_level.LEVEL_THRESHOLDS[level]) - char_level._effective_xp())


def _v2_steps_for_xp(xp: int, inspiration: int) -> int:
    """Опыт → шаги: с навыком «Обучение» каждый потраченный шаг даёт
    1 + inspiration/100 опыта, значит шагов нужно меньше. Одна формула для
    «Персонажа» («до следующего уровня») и таблицы навыка в «Спортзале»."""
    import math

    return math.ceil(xp / (1 + max(0, int(inspiration)) / 100))


def _build_v2_gym_view(state, context: dict) -> dict:
    """Экран «Спортзал»: 24 навыка по группам. Цены и «хватает ли ресурсов» —
    из готового `gym_skills` (тот же билдер, что у старого интерфейса); здесь
    только раскладка по группам и отметки «есть что тренировать» / «тренируется»."""
    # Как у карточки сессии и серверной проверки старта: занято, если active.
    training = bool(state.training.active)
    by_key = {skill["key"]: skill for skill in context["gym_skills"]}
    grouped = {key for _, _, _, keys in _V2_GYM_GROUPS for key in keys}
    leftovers = tuple(key for key in by_key if key not in grouped)
    layout = [list(group) for group in _V2_GYM_GROUPS]
    if leftovers:
        other = next((group for group in layout if group[0] == "other"), None)
        if other is not None:
            other[3] = tuple(other[3]) + leftovers
        else:
            layout.append(["other", "🎒", "Прочее", leftovers])
    groups = []
    for group_key, emoji, title, keys in layout:
        skills = []
        for key in keys:
            skill = by_key.get(key)
            if skill is None:
                continue
            startable = bool(skill["cost"] and skill["available"])
            details = []
            if key == "energy_regen_skill":
                # Что навык даёт сейчас и что даст следующий уровень (0.3.0i) –
                # той же формулой, что у самой регенерации; очки уровня учтены.
                from bonus import energy_per_hour, energy_regen_interval_for
                regen = state.gym.energy_regen_skill + state.char_level.skill_energy_regen
                # Коротко – каждая строка должна входить в одну линию на 393 px.
                def regen_line(label: str, total: int) -> str:
                    interval = energy_regen_interval_for(total)
                    return f"{label}: +1 за {interval:.1f} сек · {energy_per_hour(interval):.1f} в час"
                details.append(regen_line("Сейчас", regen))
                if skill["cost"]:
                    details.append(regen_line("Станет", regen + 1))
            table = []
            table_title = ""
            effect = skill["effect"]
            if key == "backpack_skill":
                # Из чего складывается вместимость (0.3.0o, выбор владельца –
                # таблицей, как на «Персонаже»): база + навык + надетый рюкзак.
                # Итог – тот же `bonus.backpack_capacity`, что на вкладке
                # «Инвентарь»; новый источник слотов дописывать и сюда.
                from bonus import (BASE_BACKPACK_CAPACITY, backpack_capacity,
                                   backpack_slots_bonus)
                level = state.gym.backpack_skill
                worn = backpack_slots_bonus(state)
                total = backpack_capacity(state)
                grows = bool(skill["cost"])
                arrow = lambda now: f"{now} → {now + 1}" if grows else str(now)
                back = state.equipment.back
                table = [
                    {"label": "База", "value": str(BASE_BACKPACK_CAPACITY)},
                    {"label": "Навык", "value": arrow(level)},
                    {"label": "Надетый рюкзак" + (" (сломан)" if back and not worn else ""),
                     "value": f"+{worn}" if worn else "0", "zero": not worn},
                    {"label": "Всего слотов в рюкзаке", "value": arrow(total), "total": True},
                ]
                effect = "+1 слот за уровень"
            if key == "neatness_in_using_things":
                # Сколько потраченных шагов уходит на 1% качества (0.3.0o, выбор
                # владельца – таблицей с прибавкой за уровень). Числа – из того
                # же класса, что считает сам износ: формула там изменится –
                # таблица пойдёт за ней.
                from inventory import Wear_Equipped_Items
                per_percent = Wear_Equipped_Items(state).max_durability / 100
                level = state.gym.neatness_in_using_things

                def wear_steps(lvl: int) -> int:
                    return round(per_percent / max(0.01, 1 - lvl / 100))

                def fmt(number: int) -> str:
                    return f"{number:,}".replace(",", " ")
                now = wear_steps(level)
                table = [{"label": "Без навыка", "value": fmt(wear_steps(0)), "zero": True}]
                if skill["cost"]:
                    after = wear_steps(level + 1)
                    table += [
                        {"label": f"Сейчас ({level} ур.)", "value": fmt(now)},
                        {"label": f"После прокачки ({level + 1} ур.)", "value": fmt(after)},
                        {"label": "Прибавка за уровень", "value": f"+{fmt(after - now)}", "total": True},
                    ]
                else:
                    table.append({"label": f"Сейчас ({level} ур.)", "value": fmt(now), "total": True})
                effect = "−1% к износу экипировки за уровень"
                table_title = "Потраченных шагов на 1% качества"
            if key == "inspiration":
                # Сколько шагов осталось потратить до следующего уровня персонажа
                # без навыка, сейчас и после прокачки (0.3.0o, выбор владельца).
                # «Сейчас» – то же число, что «До N-го уровня» на «Персонаже».
                # На максимальном уровне персонажа копить нечего – там правило
                # в общем виде: опыт за 1 000 потраченных шагов.
                level = state.gym.inspiration
                at_cap, xp_left = _v2_xp_to_next_level(state)
                if at_cap or xp_left <= 0:
                    amount = lambda lvl: 1000 + 10 * lvl
                    table_title = "Опыта за 1 000 потраченных шагов"
                    gain_label, sign = "Прибавка за уровень", "+"
                else:
                    amount = lambda lvl: _v2_steps_for_xp(xp_left, lvl)
                    table_title = f"Потратить шагов до {int(state.char_level.level) + 1}-го уровня"
                    gain_label, sign = "Экономия за уровень", "−"
                fmt = lambda number: f"{number:,}".replace(",", " ")
                now = amount(level)
                table = [{"label": "Без навыка", "value": fmt(amount(0)), "zero": True}]
                if skill["cost"]:
                    after = amount(level + 1)
                    table += [
                        {"label": f"Сейчас ({level} ур.)", "value": fmt(now)},
                        {"label": f"После прокачки ({level + 1} ур.)", "value": fmt(after)},
                        {"label": gain_label, "value": f"{sign}{fmt(abs(after - now))}", "total": True},
                    ]
                else:
                    table.append({"label": f"Сейчас ({level} ур.)", "value": fmt(now), "total": True})
                effect = "+1% к опыту за уровень"
            skills.append(dict(
                skill,
                effect=effect,
                table_title=table_title,
                details=details,
                table=table,
                maxed=bool(skill["missing"].get("max_level")),
                startable=startable,
                # Можно начать прямо сейчас: ресурсов хватает и ничего не тренируется.
                ready=startable and skill["can_afford"] and not training,
                in_training=training and state.training.skill_name == key,
            ))
        if not skills:
            continue
        groups.append({
            "key": group_key, "emoji": emoji, "title": title, "skills": skills,
            # Картинка группы в заголовке (0.3.0a) — квадрат во всю рамку, как
            # портрет вакансии; нет файла — эмодзи.
            "img": _v2_asset(f"gym-group-{group_key}"),
            "ready": any(s["ready"] for s in skills),
            "in_training": any(s["in_training"] for s in skills),
        })
    return {"active": training, "groups": groups}


# Быстрые суммы в формах Банка: доля от доступного максимума.
_V2_BANK_SHARES: tuple[tuple[str, float], ...] = (("25%", 0.25), ("50%", 0.5))


def _v2_bank_op(key: str, tab: str, verb: str, action: str, maximum: float, *,
                empty: str, all_action: str = "", all_amount: float = 0.0,
                confirm: str = "", confirm_note: str = "") -> dict:
    """Одна операция Банка для формы: поле суммы, быстрые суммы, кнопка.

    `maximum` — сколько можно указать в поле (целые $, как принимает сервер).
    `all_action` — адрес операции «всё до копейки» (`*_all`); она доступна при
    `all_amount > 0`, даже если целого доллара нет (в кошельке 0.40 $).
    `empty` — причина, по которой операция сейчас невозможна (подсказка серой кнопки).
    """
    from math import floor

    limit = max(0, floor(maximum))
    # Остаток меньше цента забрать можно (иначе он застрянет на депозите), но
    # не «пыль» от дробной арифметики: она показывалась бы как «всё · 0.000 $».
    has_all = bool(all_action) and all_amount >= 0.0005
    chips = []
    for label, share in _V2_BANK_SHARES:
        amount = floor(limit * share)
        if amount >= 1:
            chips.append({"label": label, "amount": amount, "all": False})
    if limit >= 1:
        chips.append({"label": "Всё", "amount": limit, "all": has_all})
    return {
        "key": key, "tab": tab, "verb": verb, "action": action,
        "max": limit, "chips": chips,
        # Есть что отправить: целая сумма в поле или хотя бы «всё» из копеек.
        "usable": limit >= 1 or has_all,
        "all_action": all_action if has_all else "",
        "all_amount": all_amount if has_all else 0.0,
        "empty": empty, "confirm": confirm,
        # Пояснение в окне подтверждения нового интерфейса (без вопроса – он в заголовке).
        "confirm_note": confirm_note,
    }


def _build_v2_bank_view(state, context: dict) -> dict:
    """Экран «Банк»: две карточки (депозит, кредит), в каждой — две операции.

    Суммы, ставки и «можно ли» — из готового `bank_view` (тот же билдер, что у
    старого интерфейса) и чистых функций `bank.py`; здесь только раскладка для
    формы и «сколько в день» (годовая ставка / 365 — для наглядности, это не
    отдельная механика: проценты по-прежнему начисляются непрерывно).
    """
    from math import ceil, floor
    from bank import can_open_deposit

    bv = context["bank_view"]
    money = max(0.0, float(state.money))
    deposit = float(bv["deposit_accrued_preview"])
    loan = float(bv["loan_accrued_preview"])
    limit = int(bv["max_loan_amount"])
    # Свободный лимит — от долга с копейками: при долге 100.50 $ и лимите 1500
    # взять можно 1399, а не 1400. Единый расчёт с сервером — bank.free_loan_room (6.11).
    from bank import free_loan_room
    loan_room = free_loan_room(state)

    deposit_open = can_open_deposit(state)
    deposit_ops = []
    if deposit_open:
        deposit_ops.append(_v2_bank_op(
            "in", "Внести", "Внести", "/web/bank/deposit", money,
            all_action="/web/bank/deposit_all", all_amount=money,
            empty="В кошельке нет денег."))
        deposit_ops.append(_v2_bank_op(
            "out", "Снять", "Снять", "/web/bank/withdraw", deposit if bv["can_withdraw"] else 0,
            all_action="/web/bank/withdraw_all" if bv["can_withdraw"] else "",
            all_amount=deposit, empty="На депозите пусто."))

    rate_loan = float(bv["rate_loan_pct"])
    loan_ops = []
    if limit > 0:
        loan_ops.append(_v2_bank_op(
            "take", "Взять", "Взять", "/web/bank/take_loan",
            loan_room if bv["can_take_loan"] else 0,
            empty="Кредитный лимит исчерпан.",
            confirm=(f"Взять кредит под {rate_loan:.1f}% годовых? "
                     "Проценты начисляются каждую секунду."),
            confirm_note=(f"Ставка {rate_loan:.1f}% годовых. "
                          "Проценты начисляются каждую секунду.")))
    if limit > 0 or loan > 0:
        can_close = bv["can_repay_loan"] and money >= loan
        loan_ops.append(_v2_bank_op(
            "repay", "Погасить", "Погасить", "/web/bank/repay_loan",
            min(floor(money), ceil(loan)) if bv["can_repay_loan"] else 0,
            all_action="/web/bank/repay_all" if can_close else "",
            all_amount=loan,
            empty="Долга нет." if loan <= 0 else "В кошельке нет денег на погашение."))

    rate_deposit = float(bv["rate_deposit_pct"])
    return {
        "locked": bool(bv["locked_reason"]),
        "deposit": {
            "amount": deposit,
            "rate_pct": rate_deposit,
            "per_day": deposit * rate_deposit / 100.0 / 365.0,
            "earned": float(state.bank.total_interest_earned),
            "open": deposit_open,
            "ops": deposit_ops,
        },
        "loan": {
            "amount": loan,
            "rate_pct": rate_loan,
            "per_day": loan * rate_loan / 100.0 / 365.0,
            "limit": limit,
            "room": loan_room,
            "used_pct": _v2_pct(min(loan, limit), limit) if limit > 0 else 0.0,
            "open": limit > 0,
            "ops": loan_ops,
        },
    }


# Экран «Инвентарь»: тип предмета → название в единственном числе (строка).
# Значки и порядок типов — из `_ITEM_TYPE_GROUP_LABELS`.
_V2_ITEM_TYPE_NAMES: dict[str, str] = {
    "helmet": "Шлем", "necklace": "Ожерелье", "t-shirt": "Футболка",
    "ring": "Кольцо", "shoes": "Обувь", "backpack": "Рюкзак",
}
# Характеристика предмета → подпись (английские — как навыки в Спортзале).
_V2_CHARACTERISTIC_NAMES: dict[str, str] = {
    "stamina": "Stamina", "energy_max": "Energy Max",
    "speed_skill": "Speed", "luck": "Luck",
}
# Грейд → css-класс плашки (цвет) — общий для Инвентаря, Экипировки, Кузницы.
_V2_GRADE_CLASSES: dict[str, str] = {
    "c-grade": "grade-c", "b-grade": "grade-b", "a-grade": "grade-a",
    "s-grade": "grade-s", "s+grade": "grade-sp",
}
# Сортировки экрана: применяет app.js (без запроса к серверу), сервер отдаёт
# предметы в порядке «новые сверху».
_V2_INVENTORY_SORTS: tuple[tuple[str, str], ...] = (
    ("new", "Новые"), ("grade", "Грейд"), ("type", "Тип"), ("quality", "Качество"),
)


def _v2_item_bonus(item: dict) -> tuple[str, str, int]:
    """Что даёт предмет: (ключ характеристики, подпись «+4 Energy Max», число).

    Число — действующий бонус: у сломанного предмета 0 (бонуса он не даёт),
    у рюкзака — слоты инвентаря по грейду."""
    from equipment_bonus import _is_broken

    slots = _backpack_slots_for(item)
    if slots is not None:
        # Подпись — номинал по грейду (как «+4 Stamina» у сломанного кольца),
        # число для сравнения — действующее: у сломанного рюкзака 0.
        from bonus import BACKPACK_GRADE_SLOTS
        nominal = BACKPACK_GRADE_SLOTS.get((item.get("grade") or [None])[0], 0)
        return "backpack_capacity", f"+{nominal} слотов", slots
    key = str((item.get("characteristic") or ["?"])[0])
    raw = (item.get("bonus") or [0])[0]
    try:
        bonus = int(raw)
    except (TypeError, ValueError):
        bonus = 0
    name = _V2_CHARACTERISTIC_NAMES.get(key, key.replace("_", " ").title())
    return key, f"+{bonus} {name}", 0 if _is_broken(item) else bonus


def _is_sheets_quota_error(exc: Exception) -> bool:
    import sheets_quota
    return sheets_quota.is_quota_error(exc)


def _sheets_usage() -> dict:
    """Запросы сервера к таблице за последнюю минуту и пауза после отказа 429."""
    import sheets_quota
    return sheets_quota.usage()


def _v2_signed(value: int) -> str:
    """«+3» / «−2» / «0» — минус типографский, как в остальных текстах v2."""
    return f"+{value}" if value > 0 else f"−{-value}" if value < 0 else "0"


def _v2_drop_compare(state, item) -> Optional[dict]:
    """Находка рядом с тем, что надето в её слотах (сообщение «Приключение
    пройдено», 0.3.0p; решение владельца — у кольца два пальца, выбирать вслепую
    неудобно). Строка находки + строка на каждый подходящий слот: грейд, бонус,
    качество и итог замены. Итог считается по действующему бонусу (сломанный
    предмет = 0, рюкзак = слоты): та же характеристика — разница («Luck +1»),
    другая — что прибавится и что уйдёт. Тип без слота (расходник) — None.
    Числа те же, что у сравнения в раскрытой строке «Инвентаря».
    """
    from equipment_bonus import _is_broken
    from item_fields import first

    try:
        item_type = str(first(item, "item_type", ""))
        slots = _ITEM_TYPE_TO_SLOTS.get(item_type) or []
        if not slots:
            return None

        def line(it: dict) -> dict:
            key, label, value = _v2_item_bonus(it)
            grade = first(it, "grade", None)
            quality = first(it, "quality", None)
            try:
                quality_text = f"{float(quality):.1f}"
            except (TypeError, ValueError):
                quality_text = ""
            return {"key": key, "value": value, "bonus_label": label,
                    "grade": grade_short(grade) if grade else "",
                    "grade_class": _V2_GRADE_CLASSES.get(grade, ""),
                    "quality": quality_text, "quality_class": _v2_quality_class(it),
                    "broken": _is_broken(it)}

        def stat(key: str) -> str:
            if key == "backpack_capacity":
                return "Слоты"
            return _V2_CHARACTERISTIC_NAMES.get(key, key.replace("_", " ").title())

        found = line(item)
        rows = []
        for slot in slots:
            worn = getattr(state.equipment, slot, None)
            row: dict = {"slot": slot, "label": _EQUIPMENT_SLOT_LABELS.get(slot, slot),
                         "worn": None, "change": "", "verdict": ""}
            if worn:
                worn_line = line(worn)
                row["worn"] = worn_line
                if worn_line["key"] == found["key"]:
                    diff = found["value"] - worn_line["value"]
                    row["change"] = f"{stat(found['key'])} {_v2_signed(diff)}"
                    row["verdict"] = "up" if diff > 0 else "down" if diff < 0 else "same"
                else:
                    row["change"] = (f"{stat(found['key'])} {_v2_signed(found['value'])}, "
                                     f"{stat(worn_line['key'])} {_v2_signed(-worn_line['value'])}")
            else:
                row["change"] = f"{stat(found['key'])} {_v2_signed(found['value'])}"
                row["verdict"] = "up" if found["value"] > 0 else ""
            rows.append(row)
        return {"name": _V2_ITEM_TYPE_NAMES.get(item_type, item_type.title()),
                "found": found, "slots": rows}
    except Exception:  # noqa: BLE001 — кривой предмет не должен ронять все экраны
        return None


def _v2_quality_class(item: dict) -> str:
    """Цвет качества — те же три зоны, что у Кузницы в CLI (`forge._c_quality`):
    от 50 зелёное, 20–50 жёлтое, ниже 20 красное («пора чинить» — тот же порог,
    что у предупреждения на главном). Нет качества — без цвета."""
    quality = (item.get("quality") or [None])[0]
    try:
        value = float(quality)
    except (TypeError, ValueError):
        return ""
    if value < 20:
        return "q-low"
    return "q-mid" if value < 50 else "q-high"


def _v2_quality_value(item: dict) -> float:
    """Качество числом для сортировки; у предмета без качества (расходник) —
    выше любого настоящего, чтобы он оказался в конце списка «хуже сверху»."""
    quality = (item.get("quality") or [None])[0]
    try:
        return float(quality)
    except (TypeError, ValueError):
        return 999.0


def _v2_quality_label(item: dict) -> str:
    quality = (item.get("quality") or [None])[0]
    if quality is None:
        return ""
    try:
        # Два знака (решение владельца): износ идёт сотыми долями процента.
        return f"{float(quality):.2f}"
    except (TypeError, ValueError):
        return str(quality)


def _v2_inventory_duplicates(state) -> tuple[dict[int, str], set[int]]:
    """Кандидаты на продажу («Дубли») и пары для крафта среди предметов инвентаря.

    Возвращает `({индекс: причина}, {индексы пар для крафта})`.

    Дубль — предмет, у которого уже есть замена не хуже: тот же тип и та же
    характеристика, действующий бонус замены (сломанная = 0, рюкзак = слоты) не
    меньше НОМИНАЛА этого предмета. Номинал, а не действующий бонус — чтобы
    сломанный предмет высокого грейда не предлагался к продаже из-за целого
    низкого: дублем он станет, только если не нужен и после ремонта.
    Сравниваются надетые и лежащие в инвентаре; другая характеристика — это
    предмет под другой набор, не дубль. Слотов под кольцо два, поэтому кольцо —
    дубль, только если не хуже него есть ДВА других.

    Среди равных «оставляем» надетый, затем более качественный, затем лежащий
    раньше — иначе два одинаковых предмета пометили бы друг друга.

    Пара для крафта — НЕ дубль (решение владельца): два предмета с одинаковыми
    тип / характеристика / грейд в Кузнице дают один грейдом выше (кроме S+ —
    выше некуда). Правило то же, что у `forge.find_craftable_groups`, но поля
    читаются с защитой от пустых списков (расходники из магазина).
    """
    from forge import GRADE_NEXT

    # Все предметы игрока: (индекс в инвентаре или None для надетого, предмет).
    owned: list[tuple[Optional[int], dict]] = []
    for slot in _EQUIPMENT_SLOT_LABELS:
        worn = getattr(state.equipment, slot, None)
        if worn:
            owned.append((None, worn))
    owned.extend(enumerate(state.inventory))

    # Пара считается, только если хотя бы один из одинаковых лежит в инвентаре:
    # два одинаковых НАДЕТЫХ кольца — это просто экипировка, а не заготовка.
    craft_counts: dict[tuple, int] = {}
    craft_in_inventory: set[tuple] = set()
    for index, item in owned:
        key = (first(item, "item_type"), first(item, "characteristic"), first(item, "grade"))
        if None not in key and GRADE_NEXT.get(key[2]):
            craft_counts[key] = craft_counts.get(key, 0) + 1
            if index is not None:
                craft_in_inventory.add(key)

    # Группы «одно и то же назначение»: тип + характеристика.
    groups: dict[tuple, list[dict]] = {}
    for index, item in owned:
        item_type = first(item, "item_type")
        if item_type not in _EQUIPMENT_ITEM_TYPES:
            continue
        char_key, label, value = _v2_item_bonus(item)
        craft_key = (item_type, first(item, "characteristic"), first(item, "grade"))
        if item_type == "backpack":
            from bonus import BACKPACK_GRADE_SLOTS
            nominal = BACKPACK_GRADE_SLOTS.get(first(item, "grade"), 0)
        else:
            try:
                nominal = int(first(item, "bonus") or 0)
            except (TypeError, ValueError):
                nominal = 0
        groups.setdefault((item_type, char_key), []).append({
            "index": index, "value": value, "nominal": max(nominal, value),
            "quality": _v2_quality_value(item),
            "label": (f"{grade_short(first(item, 'grade'))} · {label}"
                      + (" · сломан" if value < nominal else "")),
            "craft": craft_counts.get(craft_key, 0) >= 2 and craft_key in craft_in_inventory,
            "craft_key": craft_key,
        })

    duplicates: dict[int, str] = {}
    craft_pairs: set[int] = set()
    for (item_type, _), members in groups.items():
        slots = len(_ITEM_TYPE_TO_SLOTS.get(item_type, [])) or 1
        # Лучшие первыми; при равенстве — надетый, качественнее, раньше в инвентаре.
        members.sort(key=lambda m: (-m["value"], m["index"] is not None,
                                    -m["quality"], m["index"] or 0))
        # Сколько слотов уже «закрыто» предметами не хуже текущего. Пара для
        # крафта закрывает ОДИН слот, а не два: после крафта из двух предметов
        # останется один (иначе при надетом кольце A и втором таком же в
        # инвентаре кольцо B считалось бы дублем, а после крафта пары второй
        # палец остался бы пустым). Из трёх одинаковых — два слота.
        keepers: list[dict] = []
        craft_seen: dict[tuple, int] = {}
        for member in members:
            index = member["index"]
            if member["craft"]:
                if index is not None:
                    craft_pairs.add(index)
                seen = craft_seen.get(member["craft_key"], 0)
                craft_seen[member["craft_key"]] = seen + 1
                if seen % 2 == 0:
                    keepers.append(member)
                continue
            not_worse = [k for k in keepers if k["value"] >= member["nominal"]]
            if index is not None and len(not_worse) >= slots:
                duplicates[index] = "; ".join(
                    f'{"надет" if b["index"] is None else "в инвентаре"} {b["label"]}'
                    for b in not_worse[:slots])
                continue
            keepers.append(member)
    return duplicates, craft_pairs


def _build_v2_inventory_view(state, context: dict) -> dict:
    """Экран «Инвентарь»: предметы строками, новые сверху.

    Берёт готовые строки `inventory_view` (тот же билдер, что у старого
    интерфейса: индекс в `state.inventory`, цена продажи с «Торговцем», слоты)
    и добавляет отображение: значок и название типа, цвет грейда, пометку
    «сломан» и сравнение с тем, что сейчас надето в подходящем слоте. Фильтр и
    сортировку применяет `app.js` по data-атрибутам строк — индексы предметов
    при этом не меняются.
    """
    from equipment_bonus import _is_broken

    type_meta = {key: (rank, emoji, label)
                 for rank, (key, emoji, label) in enumerate(_ITEM_TYPE_GROUP_LABELS)}
    duplicates, craft_pairs = _v2_inventory_duplicates(state)
    items = []
    for row in sorted(context["inventory_view"]["items"],
                      key=lambda r: r["orig_index"], reverse=True):
        index = row["orig_index"]
        if not 0 <= index < len(state.inventory):
            continue
        item = state.inventory[index]
        item_type = row["item_type"]
        rank, emoji, _ = type_meta.get(item_type, (99, "📦", ""))
        char_key, bonus_label, bonus_value = _v2_item_bonus(item)
        # Тип вне таблицы (расходник из магазина) — показываем имя самого предмета.
        name = _V2_ITEM_TYPE_NAMES.get(item_type) or str(
            (item.get("item_name") or [item_type])[0]).replace("_", " ").capitalize()
        # Сравнение с надетым — по строке на каждый подходящий слот (у кольца два).
        compare = []
        wear = []
        for slot in row["eligible_slots"]:
            slot_label = _EQUIPMENT_SLOT_LABELS.get(slot, slot)
            worn = getattr(state.equipment, slot, None)
            entry = {"slot": slot_label, "worn": "", "verdict": ""}
            if worn:
                worn_key, worn_label, worn_value = _v2_item_bonus(worn)
                entry["worn"] = f"{grade_short((worn.get('grade') or [None])[0])} · {worn_label}"
                if _is_broken(worn):
                    entry["worn"] += " · сломан"
                if worn_key == char_key:
                    entry["verdict"] = ("up" if bonus_value > worn_value
                                        else "down" if bonus_value < worn_value else "same")
            compare.append(entry)
            wear.append({"slot": slot,
                         "label": "Надеть" if len(row["eligible_slots"]) == 1
                         else f"На {slot_label.lower()}"})
        grade = row["grade"]
        items.append({
            "index": index,
            "type": item_type,
            "type_rank": rank,
            "emoji": emoji,
            "img": _v2_item_img(item_type),
            "name": name,
            # У расходников грейда нет — плашку не рисуем.
            "grade": grade_short(grade) if grade in _V2_GRADE_CLASSES else "",
            "grade_class": _V2_GRADE_CLASSES.get(grade, ""),
            "grade_rank": _GRADE_ORDER.get(grade, 99),
            "bonus_label": bonus_label,
            "bonus_value": bonus_value,
            "quality": _v2_quality_label(item),
            "quality_class": _v2_quality_class(item),
            "quality_value": _v2_quality_value(item),
            "broken": _is_broken(item),
            # «Дубли»: причина («надет S · +5 Stamina») или пусто; пара для
            # крафта дублем не считается и помечается отдельно.
            "duplicate": duplicates.get(index, ""),
            "craft_pair": index in craft_pairs,
            "sell_price": row["sell_price"],
            "wear": wear,
            "compare": compare,
            "title": (f"{name} {grade_short(grade)} · {bonus_label}"
                      if grade in _V2_GRADE_CLASSES else f"{name} · {bonus_label}"),
        })
    counts: dict[str, int] = {}
    for entry in items:
        counts[entry["type"]] = counts.get(entry["type"], 0) + 1
    filters = [{"key": key, "emoji": emoji, "label": label, "count": counts[key]}
               for key, emoji, label in _ITEM_TYPE_GROUP_LABELS if key in counts]
    known = {key for key, _, _ in _ITEM_TYPE_GROUP_LABELS}
    for key in sorted(k for k in counts if k not in known):
        # У неизвестных типов значок один на всех — различаем подписью.
        filters.append({"key": key, "emoji": "📦", "label": key, "count": counts[key],
                        "text": str(key).replace("_", " ").capitalize()})
    capacity = int(context["inventory_capacity"])
    return {
        # Не «items»: в Jinja `inv.items` — это метод словаря.
        "rows": items,
        "count": len(items),
        "capacity": capacity,
        "used_pct": _v2_pct(len(items), capacity),
        "full": len(items) >= capacity,
        "duplicates": len(duplicates),
        "filters": filters,
        "sorts": [{"key": key, "label": label} for key, label in _V2_INVENTORY_SORTS],
    }


# Экран «Экипировка»: значок слота (совпадает со значком типа предмета).
_V2_SLOT_EMOJI: dict[str, str] = {
    "head": "🪖", "neck": "📿", "torso": "👕", "finger_01": "💍",
    "finger_02": "💍", "legs": "👖", "foots": "👟", "back": "🎒",
}


def _v2_item_img(item_type: Optional[str]) -> Optional[str]:
    """Картинка типа предмета (`item-helmet.svg` и т.д.) или None — тогда эмодзи.
    Для строк Инвентаря, слотов Экипировки и списков Кузницы (0.2.9a)."""
    return _v2_asset(f"item-{item_type}") if item_type else None


def _v2_slot_img(slot: str) -> Optional[str]:
    """Картинка слота экипировки — по типу предмета, который в него надевается;
    у слота без типов предметов — `slot-<слот>` (например, `slot-legs`)."""
    types = _SLOT_TO_ITEM_TYPES.get(slot) or ()
    if types:
        return _v2_item_img(types[0])
    # У слота без типов предметов («Ноги») — своя картинка: slot-<слот>.
    return _v2_asset(f"slot-{slot}")


def _v2_item_row(item: dict) -> dict:
    """Предмет строкой — общий вид для слотов Экипировки и кандидатов на замену
    (те же поля, что у строки Инвентаря)."""
    from equipment_bonus import _is_broken

    item_type = (item.get("item_type") or ["?"])[0]
    grade = (item.get("grade") or [None])[0]
    char_key, bonus_label, bonus_value = _v2_item_bonus(item)
    name = _V2_ITEM_TYPE_NAMES.get(item_type) or str(
        (item.get("item_name") or [item_type])[0]).replace("_", " ").capitalize()
    known = grade in _V2_GRADE_CLASSES
    return {
        "name": name,
        "char": char_key,
        "bonus_label": bonus_label,
        "bonus_value": bonus_value,
        "quality": _v2_quality_label(item),
        "quality_class": _v2_quality_class(item),
        "quality_value": _v2_quality_value(item),
        "grade": grade_short(grade) if known else "",
        "grade_class": _V2_GRADE_CLASSES.get(grade, ""),
        "broken": _is_broken(item),
        "title": (f"{name} {grade_short(grade)} · {bonus_label}" if known
                  else f"{name} · {bonus_label}"),
    }


def _build_v2_equipment_view(state, context: dict) -> dict:
    """Экран «Экипировка»: слоты, автоподбор и наборы на одном экране.

    Слоты и «можно ли снять» — из готового `equipment_view`, подбор и наборы —
    из `loadout_view` / `loadout_preview` (те же билдеры и endpoint'ы, что у
    секций «Экипировка» и «Loadout» старого интерфейса). Здесь — раскладка:
    строка надетого предмета, кандидаты из инвентаря с вердиктом «лучше / хуже»
    и предупреждение о вместимости при смене рюкзака.
    """
    import re

    from bonus import backpack_capacity, backpack_slots_bonus

    capacity = backpack_capacity(state)
    worn_backpack_slots = backpack_slots_bonus(state)
    inventory_count = len(state.inventory)

    def backpack_warning(count_after: int, slots_after: int) -> str:
        """Текст подтверждения, если после действия предметов станет больше, чем
        вместит инвентарь (вместимость зависит от надетого рюкзака). Сама
        механика не меняется — только предупреждаем (решение владельца)."""
        capacity_after = capacity - worn_backpack_slots + slots_after
        # Рюкзак не хуже надетого вместимость не уменьшает — спрашивать не о чем
        # (даже если инвентарь уже переполнен со старого сейва).
        if slots_after >= worn_backpack_slots or count_after <= capacity_after:
            return ""
        return (f"Инвентарь вместит {capacity_after}, а предметов будет {count_after}. "
                "Новые находки не поместятся, пока не освободишь место. Продолжить?")

    slots = []
    for slot_view in context["equipment_view"]["slots"]:
        slot = slot_view["slot_attr"]
        item = slot_view["item"]
        row = _v2_item_row(item) if item else None
        is_back = slot == "back"
        candidates = []
        for candidate in slot_view["candidates"]:
            index = candidate["index"]
            if not 0 <= index < inventory_count:
                continue
            other = state.inventory[index]
            crow = _v2_item_row(other)
            verdict = ""
            if row and row["char"] == crow["char"]:
                verdict = ("up" if crow["bonus_value"] > row["bonus_value"]
                           else "down" if crow["bonus_value"] < row["bonus_value"] else "same")
            warn = ""
            if is_back:
                # Замена — «ноль в ноль» по числу предметов; в пустой слот — на один меньше.
                warn = backpack_warning(inventory_count if item else inventory_count - 1,
                                        crow["bonus_value"])
            candidates.append(dict(crow, index=index, verdict=verdict, warn=warn))
        # Лучшие сверху: сначала с той же характеристикой, что надета, затем по бонусу.
        # Качество «нет данных» (999 — значение для сортировки «хуже сверху») здесь
        # идёт последним, а не первым.
        candidates.sort(key=lambda c: (
            0 if row and c["char"] == row["char"] else 1,
            -c["bonus_value"],
            -(c["quality_value"] if c["quality_value"] <= 100 else -1), c["index"]))
        slots.append({
            "key": slot,
            "label": slot_view["slot_label"],
            "emoji": _V2_SLOT_EMOJI.get(slot, "📦"),
            "img": _v2_slot_img(slot),
            "item": row,
            "candidates": candidates,
            # Слот без типов предметов (сейчас «Ноги») — заложен на будущее. Если в
            # нём всё же что-то надето (старый сейв) — показываем как обычный слот,
            # иначе предмет нельзя было бы ни увидеть, ни снять.
            "planned": not _SLOT_TO_ITEM_TYPES.get(slot) and not item,
            # Точка в свёрнутой строке: есть что надеть лучше; в пустой слот — любой
            # предмет, который что-то даёт (сломанный не в счёт).
            "better": any(c["verdict"] == "up" for c in candidates)
                      or (not item and any(c["bonus_value"] > 0 for c in candidates)),
            "can_unequip": slot_view["can_unequip"],
            "block_reason": slot_view["block_reason"] or "",
            "unwear_warn": backpack_warning(inventory_count + 1, 0) if is_back and item else "",
        })

    bonuses = [
        {"emoji": "🏃", "label": "Stamina", "value": context["equipment_stamina_bonus"], "unit": ""},
        {"emoji": "🔋", "label": "Energy Max", "value": context["equipment_energy_max_bonus"], "unit": ""},
        {"emoji": "⚡", "label": "Speed", "value": context["equipment_speed_skill_bonus"], "unit": ""},
        {"emoji": "🍀", "label": "Luck", "value": context["equipment_luck_bonus"], "unit": ""},
        {"emoji": "🎒", "label": "Инвентарь", "value": worn_backpack_slots, "unit": " сл."},
    ]
    def worn_bonus(char: str, equipment: dict) -> int:
        """Действующий бонус набора предметов по характеристике: сломанные = 0
        (как в сводке сверху и в игре), в отличие от `loadout.total_bonus`,
        который считает номинал."""
        total = 0
        for worn_item in equipment.values():
            if worn_item:
                key, _, value = _v2_item_bonus(worn_item)
                if key == char:
                    total += value
        return total

    current = {slot: getattr(state.equipment, slot, None) for slot in _EQUIPMENT_SLOT_LABELS}
    preview = context.get("loadout_preview")
    loadout = context["loadout_view"]
    # Кнопки подбора: сколько сейчас и сколько можно собрать из того, что есть
    # (тот же расчёт, что сделает подбор). Три состояния: можно улучшить, уже
    # максимум, предметов с такой характеристикой нет.
    from loadout import find_optimal_loadout as _best_loadout, preview_loadout_diff as _loadout_diff

    characteristics = []
    for c in loadout["characteristics"]:
        now = worn_bonus(c["key"], current)
        best = dict(current)
        for slot, _, new_item in _loadout_diff(state, _best_loadout(state, c["key"])):
            best[slot] = new_item
        best_bonus = max(now, worn_bonus(c["key"], best))
        status = "none" if best_bonus <= 0 else "max" if best_bonus <= now else "gain"
        characteristics.append(dict(c, current_bonus=now, max_bonus=best_bonus, status=status))
    # Вкладка, которую надо показать сразу: предпросмотр живёт на своей вкладке.
    tab = ""
    preview_view = None
    if preview:
        from loadout import (find_optimal_loadout, loadout_final_inventory_size,
                             preview_loadout_diff, resolve_preset_to_loadout)
        is_optimize = preview.get("kind") == "optimize"
        tab = "optimize" if is_optimize else "presets"
        # Что поменяется — заново тем же расчётом, что у готового `loadout_preview`,
        # но предметами, а не строками вида «helmet a-grade (+8 stamina)».
        if is_optimize:
            target = find_optimal_loadout(state, preview["subject_key"])
        else:
            target, _ = resolve_preset_to_loadout(state, preview["subject_key"])
        diff = preview_loadout_diff(state, target)
        changes = [{
            "slot": _EQUIPMENT_SLOT_LABELS.get(slot, slot),
            "old": _v2_item_row(old) if old else None,
            "new": _v2_item_row(new_item) if new_item else None,
            # Прибавка этого слота к характеристике подбора (0.3.0j, идея
            # владельца): «+3 Energy Max вместо +5 Stamina» даёт +3, замена
            # +3 на +5 той же характеристики – +2. Теми же действующими
            # значениями, что итог под списком (сломанный = 0), поэтому сумма
            # по строкам сходится с ним. Исключение – Stamina: итог там в шагах,
            # а прибавка слота – в процентах от пройденного («+1%», `gain_unit`),
            # чтобы «+1» рядом со значком шагов не читалось как один шаг.
            # У набора нет одной характеристики – там прибавки нет; нулевая
            # (смена рюкзака) не показывается.
            "gain": (worn_bonus(preview["subject_key"], {slot: new_item})
                     - worn_bonus(preview["subject_key"], {slot: old})) if is_optimize else 0,
        } for slot, old, new_item in diff]
        gain_icon = next((c["icon"] for c in loadout["characteristics"]
                          if c["key"] == preview["subject_key"]), "") if is_optimize else ""
        # То же правило, что в `loadout.apply_loadout`: считается, сколько
        # предметов окажется в инвентаре ПОСЛЕ переодевания (обмен «снял — надел»
        # его не увеличивает). Не помещаются — «Применить» ответил бы отказом,
        # поэтому вместо кнопки сразу объясняем.
        # Бонус «было → станет» — от той же цели и теми же действующими
        # значениями, что и список изменений (не из готового `loadout_preview`:
        # тот посчитан до финализаторов и по номиналу).
        after = dict(current)
        for slot, _, new_item in diff:
            after[slot] = new_item
        bonus_before = worn_bonus(preview["subject_key"], current) if is_optimize else 0
        bonus_after = worn_bonus(preview["subject_key"], after) if is_optimize else 0
        # Итог по всем характеристикам, которые меняются: подбор под одну часто
        # снимает предметы на другую (29 Stamina ради 21 Energy Max) — цену
        # переодевания видно целиком. У подбора выбранная характеристика первой.
        # С 0.3.0j строка показывает не бонус предметов («+0 → +22»), а то, что
        # получится в игре (выбор владельца): запас энергии, шаги на сегодня,
        # общий Speed и общую удачу – «72 → 94 (+22)». «Было» – из тех же
        # значений, что на остальных экранах; «станет» = было + разница бонуса
        # предметов (у шагов – разница шагов, которые даёт Stamina предметов,
        # той же формулой, что `bonus.equipment_bonus_stamina_steps`).
        from drop import current_luck as _current_luck

        def game_total(key: str, before: int, now_after: int) -> dict:
            unit = ""
            if key == "energy_max":
                label, base, delta = "Запас энергии", int(context["energy_max_now"]), now_after - before
            elif key == "stamina":
                per_point = state.steps.today / 100
                label, base = "Шаги на сегодня", int(context["max_steps"])
                delta = round(per_point * now_after) - round(per_point * before)
            elif key == "speed_skill":
                label, unit, delta = "Speed", "%", now_after - before
                base = int(state.gym.speed_skill + before + state.char_level.skill_speed)
            elif key == "luck":
                label, base, delta = "Luck", int(_current_luck(state)), now_after - before
            else:
                label, base, delta = _V2_CHARACTERISTIC_NAMES.get(key, key), before, now_after - before
            if key == "stamina" and delta == 0:
                # Шагов сегодня ещё нет (или их мало) – в шагах разница нулевая,
                # и строка «0 → 0 (0)» выглядела бы так, будто замена ничего не
                # даёт. Показываем сам бонус предметов, как до 0.3.0j.
                return {"key": key, "label": "Stamina", "before": before, "after": now_after,
                        "delta": now_after - before, "unit": "", "plus": True}
            return {"key": key, "label": label, "before": base, "after": base + delta,
                    "delta": delta, "unit": unit, "plus": False}

        totals = []
        for c in loadout["characteristics"]:
            before, now_after = worn_bonus(c["key"], current), worn_bonus(c["key"], after)
            primary = is_optimize and c["key"] == preview["subject_key"]
            if before != now_after or (primary and diff):
                totals.append(dict(game_total(c["key"], before, now_after),
                                   icon=c["icon"], primary=primary))
        totals.sort(key=lambda t: not t["primary"])
        # Потеря Stamina уменьшает шаги на сегодня; если она больше свободного
        # остатка – свободных шагов не останется, и об этом стоит сказать до
        # нажатия «Применить» (0.3.0j).
        steps_warning = ""
        steps_total = next((t for t in totals if t["key"] == "stamina"), None)
        free_now = int(state.steps.can_use)
        if steps_total and steps_total["delta"] < 0 and free_now > 0 and free_now + steps_total["delta"] <= 0:
            steps_warning = f"После переодевания свободных шагов не останется (сейчас {free_now:,}).".replace(",", " ")
        final_size = loadout_final_inventory_size(state, diff)
        blocked = ""
        if changes and final_size > capacity:
            blocked = (f"Не хватит места: после переодевания в инвентаре окажется {final_size} "
                       f"предметов, а помещается {capacity}.")
        # Предупреждения движка («Слот finger_01: предмет из preset не найден…»)
        # — своими словами и с названием слота.
        warnings = []
        for text in preview.get("warnings") or []:
            match = re.match(r"^Слот (\w+):", str(text))
            if match and "не найден" in str(text):
                label = _EQUIPMENT_SLOT_LABELS.get(match.group(1), match.group(1))
                warnings.append(f"{label}: предмета из набора больше нет – слот останется как есть.")
            else:
                warnings.append(str(text))
        if any(new_item is not None and _v2_item_row(new_item)["broken"] for _, _, new_item in diff):
            warnings.append("Среди предметов есть сломанный – бонуса он не даёт, пока не починишь.")
        preview_view = {
            "kind": "optimize" if is_optimize else "preset",
            "subject_key": preview["subject_key"],
            "subject_label": preview["subject_label"],
            "changes": changes,
            "gain_icon": gain_icon,
            "gain_unit": "%" if is_optimize and preview["subject_key"] == "stamina" else "",
            "bonus_before": bonus_before,
            "bonus_after": bonus_after,
            "totals": totals,
            "steps_warning": steps_warning,
            "warnings": warnings,
            "blocked": blocked,
            "apply_endpoint": preview["apply_endpoint"],
            "field": "characteristic" if is_optimize else "name",
        }
    return {
        "worn": context["equipment_worn"],
        "total": context["equipment_total_slots"],
        "bonuses": bonuses,
        "slots": slots,
        "inventory_full": bool(context["equipment_view"]["inventory_full"]),
        "characteristics": characteristics,
        "presets": loadout["presets"],
        "preview": preview_view,
        "force_tab": tab,
    }


# Экран «Кузница»: быстрые проценты ремонта. Ремонт дорогой (1% ≈ 1000 шагов),
# чинят понемногу — поэтому шаги мелкие (решение владельца 03.12.2026).
_V2_REPAIR_QUICK: tuple[int, ...] = (1, 5, 10)
# Ниже этого качества — красная зона (тот же порог, что у цвета качества и
# предупреждения на главном): форма предлагает починить до него.
_V2_REPAIR_SAFE_QUALITY = 20
_V2_REPAIR_DEFAULT_PCT = 5


def _build_v2_forge_view(state, context: dict) -> dict:
    """Экран «Кузница»: ремонт и крафт на двух вкладках.

    Списки — из того же `_build_forge_view`, что у старого интерфейса (с
    `include_lists_when_active`: при идущей операции списки видны, запуск —
    нет). Здесь — отображение предметов строками, таблица цены ремонта по
    процентам (её читает `app.js`, чтобы цена менялась вместе с процентом без
    второй копии формул), предложенный процент и пометки «дубль».
    """
    import math

    from bonus import forge_repair_multiplier
    from forge import repair_cost_effective, repair_duration
    from inventory import Wear_Equipped_Items

    fv = _build_forge_view(state, include_lists_when_active=True)
    preview = context.get("forge_craft_preview")
    if fv["locked"]:
        return {"locked": True, "active": False, "session_title": "", "repair": [], "craft": [], "preview": None,
                "force_tab": "", "repair_ready": False, "craft_ready": False}

    active = bool(fv["active"])
    # Что сейчас в кузнице — своими словами (готовая подпись старого интерфейса
    # английская: «Helmet s-grade»).
    session_title = _v2_forge_session_title(state) if active else ""
    multiplier = forge_repair_multiplier(state)
    duplicates, _ = _v2_inventory_duplicates(state)
    wear = Wear_Equipped_Items(state)
    # Сколько потраченных шагов «съедает» 1% качества надетого предмета.
    steps_per_pct = (wear.max_durability / 100) / wear.neatness_factor if wear.neatness_factor > 0 else 0

    # Цена ремонта на 1…100%: [шаги, деньги, энергия, длительность строкой].
    costs = []
    for pct in range(1, 101):
        steps, money, energy = repair_cost_effective(pct, state)
        costs.append([steps, round(float(money), 2), energy,
                      format_minutes(max(1, repair_duration(pct, state) // 60))])

    repair = []
    for entry in fv["repair_items"]:
        item = _resolve_forge_item(state, entry["key"])
        if item is None:
            continue
        headroom = int(entry["headroom"])
        if headroom < 1:
            # Качество 99…100: чинить можно только целыми процентами, а до 100
            # меньше одного — предмет почти целый, в список не попадает (иначе
            # у него была бы подпись «не хватает ресурсов», хотя дело не в них).
            continue
        row = _v2_item_row(item)
        worn = entry["key"].startswith("slot:")
        slot = entry["key"][5:] if worn else ""
        max_pct = int(entry["max_pct"])
        quality = float(entry["quality_raw"])
        # С чего начать поле: в красной зоне — дотянуть до безопасного порога,
        # иначе небольшой шаг; не больше, чем хватает ресурсов и есть куда чинить.
        if quality < _V2_REPAIR_SAFE_QUALITY:
            # round — от дробной погрешности: 7.8 / 1.3 = 6.000000000000001 → 7.
            suggested = math.ceil(round((_V2_REPAIR_SAFE_QUALITY - quality) / multiplier, 6))
        else:
            suggested = _V2_REPAIR_DEFAULT_PCT
        suggested = max(1, min(suggested, max_pct)) if max_pct >= 1 else 0
        # Значение, равное максимуму, уже есть на кнопке «Макс».
        quick = [q for q in _V2_REPAIR_QUICK if q < max_pct]
        inv_index = int(entry["key"][4:]) if entry["key"].startswith("inv:") else -1
        item_type = (item.get("item_type") or [""])[0]
        repair.append(dict(
            row,
            emoji=_V2_SLOT_EMOJI.get((_ITEM_TYPE_TO_SLOTS.get(item_type) or [""])[0], "📦"),
            img=_v2_item_img(item_type),
            key=entry["key"],
            worn=worn,
            where=_EQUIPMENT_SLOT_LABELS.get(slot, slot) if worn else "инвентарь",
            quality_raw=quality,
            grade_rank=_GRADE_ORDER.get((item.get("grade") or [None])[0], 99),
            headroom=headroom,
            max_pct=max_pct,
            suggested=suggested,
            quick=quick,
            can_repair=max_pct >= 1 and not active,
            duplicate=inv_index in duplicates,
        ))

    craft = []
    for group in fv["craft_groups"]:
        if group["is_capped"] or len(group["candidates"]) < 2:
            continue                      # S+ улучшать некуда — на экране не показываем
        type_name = _V2_ITEM_TYPE_NAMES.get(group["item_type"], str(group["item_type"]).capitalize())
        char_name = _V2_CHARACTERISTIC_NAMES.get(
            group["characteristic"], str(group["characteristic"]).replace("_", " ").title())
        candidates = []
        for cand in group["candidates"]:
            item = _resolve_forge_item(state, cand["key"])
            crow = _v2_item_row(item) if item else None
            candidates.append({
                "key": cand["key"],
                "where": cand["location_label"] if cand["is_equipped"] else "инвентарь",
                "worn": bool(cand["is_equipped"]),
                "quality": crow["quality"] if crow else "",
                "quality_class": crow["quality_class"] if crow else "",
                "broken": bool(crow and crow["broken"]),
                "sell_price": cand["sell_price"],
            })
        only_pair = len(candidates) == 2
        from_grade, to_grade = group["grade"], group["next_grade"]
        is_backpack = group["item_type"] == "backpack"
        if is_backpack:
            from bonus import BACKPACK_GRADE_SLOTS
            from_label = f"+{BACKPACK_GRADE_SLOTS.get(from_grade, 0)} слотов"
            to_label = f"+{BACKPACK_GRADE_SLOTS.get(to_grade, 0)} слотов"
        else:
            source = _resolve_forge_item(state, group["candidates"][0]["key"]) or {}
            from_label = f"+{(source.get('bonus') or [0])[0]} {char_name}"
            to_label = f"+{group['target_bonus']} {char_name}"
        craft.append({
            "emoji": _V2_SLOT_EMOJI.get((_ITEM_TYPE_TO_SLOTS.get(group["item_type"]) or [""])[0], "📦"),
            "img": _v2_item_img(group["item_type"]),
            "name": type_name,
            "char": char_name,
            "count": len(candidates),
            "from_grade": grade_short(from_grade),
            "from_class": _V2_GRADE_CLASSES.get(from_grade, ""),
            "to_grade": grade_short(to_grade),
            "to_class": _V2_GRADE_CLASSES.get(to_grade, ""),
            "from_label": from_label,
            "to_label": to_label,
            "steps": group["cost_steps"],
            "money": group["cost_money"],
            "energy": group["cost_energy"],
            "time": format_minutes(max(1, int(group["duration_sec"]) // 60)),
            "can_afford": bool(group["can_afford"]),
            "short": {"steps": state.steps.can_use < group["cost_steps"],
                      "money": state.money < group["cost_money"],
                      "energy": state.energy < group["cost_energy"]},
            "candidates": candidates,
            "only_pair": only_pair,
            "startable": bool(group["can_afford"]) and not active,
        })

    preview_view = None
    if preview and "error" not in preview:
        name = _V2_ITEM_TYPE_NAMES.get(preview["item_type"], str(preview["item_type"]).capitalize())
        char = _V2_CHARACTERISTIC_NAMES.get(
            preview["characteristic"], str(preview["characteristic"]).replace("_", " ").title())
        if preview["item_type"] == "backpack":
            from bonus import BACKPACK_GRADE_SLOTS
            result_label = f"+{BACKPACK_GRADE_SLOTS.get(preview['to_grade'], 0)} слотов"
        else:
            result_label = f"+{preview['new_bonus']} {char}"
        from bonus import backpack_capacity
        from forge import craft_duration
        # Два исходных предмета уходят (из инвентаря — те, что лежат в нём), один
        # новый приходит в инвентарь. Оба надеты, а инвентарь полон — начать всё
        # равно можно (0.3.0m): готовый предмет подождёт в кузнице. `no_room` —
        # только подсказка об этом.
        sources_in_inventory = sum(1 for key in (preview["key_a"], preview["key_b"])
                                   if str(key).startswith("inv:"))
        no_room = len(state.inventory) - sources_in_inventory + 1 > backpack_capacity(state)
        preview_view = {
            "name": name,
            "from_grade": grade_short(preview["from_grade"]),
            "from_class": _V2_GRADE_CLASSES.get(preview["from_grade"], ""),
            "to_grade": grade_short(preview["to_grade"]),
            "to_class": _V2_GRADE_CLASSES.get(preview["to_grade"], ""),
            "qual_a": f"{float(preview['qual_a']):.2f}",
            "qual_b": f"{float(preview['qual_b']):.2f}",
            # Цвет качества исходных предметов – те же три зоны, что везде (0.3.0m).
            "qual_a_class": _v2_quality_class({"quality": [preview["qual_a"]]}),
            "qual_b_class": _v2_quality_class({"quality": [preview["qual_b"]]}),
            "new_quality": f"{float(preview['new_quality']):.2f}",
            "new_quality_class": _v2_quality_class({"quality": [preview["new_quality"]]}),
            "result_label": result_label,
            "new_price": preview["new_price"],
            "steps": preview["cost_steps"], "money": preview["cost_money"], "energy": preview["cost_energy"],
            "time": format_minutes(max(1, craft_duration(preview["from_grade"], state) // 60)),
            "can_afford": bool(preview["can_afford"]) and not active,
            "short": not bool(preview["can_afford"]),
            "no_room": no_room,
            "was_equipped": int(preview["was_equipped"]),
            "key_a": preview["key_a"], "key_b": preview["key_b"],
        }

    return {
        "locked": False,
        "active": active,
        "session_title": session_title,
        "repair": repair,
        "craft": craft,
        "preview": preview_view,
        # Предпросмотр крафта живёт на вкладке «Крафт».
        "force_tab": "craft" if preview_view else "",
        "repair_ready": any(r["can_repair"] for r in repair),
        "craft_ready": any(c["startable"] for c in craft),
        "costs": costs,
        "multiplier": multiplier,
        "steps_per_pct": steps_per_pct,
    }


def _build_v2_character_view(state, context: dict) -> dict:
    """Экран «Персонаж»: уровень, очки навыков и из чего складывается каждая
    характеристика.

    Ничего не считает заново: слагаемые — те же значения и функции, что у
    секций «Статистика», «Прокачка навыков» и «Бонусы» старого интерфейса
    (`context`, `bonus.py`, `skill_bonus.py`, `drop.current_luck`). Здесь —
    раскладка «источник → вклад → итог».
    """
    import math

    from bonus import DAILY_BONUS_THRESHOLD, ENERGY_MAX_BASE
    from drop import current_luck
    from level import CharLevel

    gym = state.gym
    cl = state.char_level
    char_level = CharLevel(state)
    level = int(cl.level)
    at_cap, to_next_xp = _v2_xp_to_next_level(state)
    to_next = _v2_steps_for_xp(to_next_xp, gym.inspiration)
    streak_days = int(context["daily_bonus_effective"])
    # Рекорд хранится по завершённым дням (обновляется на смене дня), а серия на
    # экране уже включает сегодняшний — рекорд не может быть меньше текущей.
    streak_record = max(int(state.steps.daily_streak_record), streak_days)

    def row(label: str, value, note: str = "", total: bool = False) -> dict:
        return {"label": label, "value": value, "note": note, "total": total}

    today = int(state.steps.today)
    steps_rows = [
        row("Пройдено сегодня", today),
        row("Спортзал · Stamina", context["stamina_bonus_steps"], f"+{gym.stamina}%"),
        row("Экипировка", context["equipment_stamina_steps"], f"+{context['equipment_stamina_bonus']}%"),
        row("Очки уровня", context["level_steps_bonus"], f"+{cl.skill_stamina}%"),
        row("Серия дней", context["daily_steps_bonus"], f"+{streak_days}%"),
        # Итог под чертой (0.3.0i, просьба владельца). Процент – сумма процентов
        # строк выше (решение владельца), а не шаги / пройденное: каждое
        # слагаемое округлено до целого шага, деление дало бы 66.02% при 66%.
        row("Всего бонусов", int(context["total_bonus_steps"]),
            f"+{gym.stamina + context['equipment_stamina_bonus'] + cl.skill_stamina + streak_days}%", total=True),
    ]
    energy_rows = [
        row("База", ENERGY_MAX_BASE),
        row("Спортзал · Energy Max", gym.energy_max_skill),
        row("Экипировка", context["equipment_energy_max_bonus"]),
        row("Очки уровня", cl.skill_energy_max),
        row("Серия дней", streak_days),
        row("Всего бонусов", (gym.energy_max_skill + context["equipment_energy_max_bonus"]
                              + cl.skill_energy_max + streak_days), total=True),
    ]
    speed_total = gym.speed_skill + context["equipment_speed_skill_bonus"] + cl.skill_speed
    luck_total = current_luck(state)
    regen_total = gym.energy_regen_skill + cl.skill_energy_regen
    # Время полной зарядки: вся энергия при нынешнем интервале (та же функция,
    # что считает «до полной через…» на главном).
    full_charge = _v2_energy_eta(0, int(context["energy_max_now"]), context["energy_interval_sec"], 0.0, 0.0)
    others = [
        # Energy Regen – первым: сразу под блоком «Запас энергии» (просьба владельца).
        {"emoji": "🔋", "title": "Energy Regen", "total": f"{regen_total}%",
         "effect": _v2_regen_text(context["energy_interval_sec"]),
         "note": (f"С нуля до полной – {full_charge}." if full_charge else ""),
         "rows": [row("Спортзал", gym.energy_regen_skill), row("Очки уровня", cl.skill_energy_regen)]},
        {"emoji": "⚡", "title": "Speed", "total": f"{speed_total}%",
         "effect": "работа, тренировки и приключения короче на столько процентов",
         "rows": [row("Спортзал", gym.speed_skill), row("Экипировка", context["equipment_speed_skill_bonus"]),
                  row("Очки уровня", cl.skill_speed)]},
        {"emoji": "🍀", "title": "Luck", "total": str(luck_total),
         "effect": "выше шанс находки и её грейд в приключениях",
         "rows": [row("Спортзал", gym.luck_skill), row("Экипировка", context["equipment_luck_bonus"]),
                  row("Очки уровня", cl.skill_luck)]},
    ]
    return {
        "level": {
            "level": level, "at_cap": at_cap,
            "progress": context["char_level_progress"], "to_next": to_next,
            "total_used": int(state.steps.total_used),
            "xp_bonus": int(state.steps.xp_bonus),
            "title": context["triumphs_view"].get("title") or "",
        },
        "points": max(0, int(cl.up_skills)),
        "skills": context["skill_options"],
        "steps": {"total": int(context["max_steps"]), "rows": steps_rows,
                  "bonus": int(context["total_bonus_steps"]), "bonus_pct": float(context["bonus_pct"]),
                  "left": int(state.steps.can_use), "used": int(state.steps.used)},
        "energy": {"total": int(context["energy_max_now"]), "rows": energy_rows},
        "others": others,
        "streak": {
            "days": streak_days,
            "active": bool(context["streak_view"]["active"]),
            "remaining": int(context["streak_view"]["remaining"]),
            "today": today,
            "threshold": DAILY_BONUS_THRESHOLD,
            "pct": _v2_pct(today, DAILY_BONUS_THRESHOLD),
            "record": streak_record,
        },
        "stats": [
            # Счётчик дней растёт на смене дня — сегодняшний (если есть шаги) добавляем сами.
            row("Дней в игре", int(state.days_played) + (1 if today > 0 else 0)),
            # Накопитель пополняется на смене дня — сегодняшние шаги добавляем сами.
            row("Всего пройдено шагов", int(state.steps.total_walked) + today),
            row("Всего потрачено шагов", int(state.steps.total_used)),
            row("Рекорд серии, дней", streak_record),
        ],
    }


import math


# Медали категорий на экране «Достижения» (0.2.9a): категория → (файл символа,
# цвет диска). Часть символов — общие значки интерфейса, часть — свои `cat-*`.
_V2_TRIUMPH_MEDALS: dict[str, tuple[str, str]] = {
    "steps": ("cat-steps", "#cfe9ff"), "adventures": ("cat-adventures", "#d6f2c4"),
    "drops": ("cat-drops", "#e6dcff"), "gym": ("cat-gym", "#dfe6f4"),
    "work": ("cat-work", "#f4e2c4"), "energy": ("cat-energy", "#fff3bf"),
    "progression": ("cat-progression", "#d9e4ff"), "streak": ("cat-streak", "#ffe6c2"),
    "bank": ("cat-bank", "#d8f0ea"), "forge": ("cat-forge", "#ffe0cc"),
    "money": ("cat-money", "#e2f4c8"), "collection": ("cat-collection", "#d7ecff"),
}


def _v2_when(ts: float, now: Optional[float] = None) -> str:
    """Когда это было, коротко: «сейчас», «12 мин назад», «3 ч назад», «вчера»,
    «5 дн. назад», дальше – дата. Ноль – «–»."""
    if not ts:
        return "–"
    now = time.time() if now is None else now
    delta = max(0.0, now - ts)
    if delta < 120:
        return "сейчас"
    if delta < 3600:
        return f"{int(delta // 60)} мин назад"
    if delta < 24 * 3600:
        return f"{int(delta // 3600)} ч назад"
    days = int(delta // (24 * 3600))
    if days == 1:
        return "вчера"
    if days < 30:
        return f"{days} дн. назад"
    return datetime.fromtimestamp(ts).strftime("%d.%m.%Y")


def _v2_invites_left() -> dict:
    """Сколько приглашений осталось у игрока – для кнопки на экране «Настройки».
    По списку из короткой памяти сервера; не прочитался – кнопка без числа."""
    player = OWNER_ID if _owner_side(current_player_id()) else current_player_id()
    if not web_auth.REQUIRED or player == OWNER_ID:
        return {"left": None, "limit": web_auth.INVITES_PER_PLAYER}
    try:
        left = web_auth.invites_left(player, fresh=False)
    except Exception as error:  # noqa: BLE001
        print(f"Остаток приглашений не прочитан: {error}")
        left = None
    return {"left": left, "limit": web_auth.INVITES_PER_PLAYER}


def _build_v2_players_view() -> dict:
    """Экран «Игроки» (только владелец): кто может войти, когда пришёл, кто
    пригласил, когда был в игре, уровень, закрыт ли доступ. Сам игровой
    прогресс других игроков здесь не показывается – только уровень."""
    try:
        rows = web_auth.players_overview()
    except Exception as error:  # noqa: BLE001
        print(f"Список игроков не прочитан: {error}")
        return {"rows": [], "error": web_auth.NO_TABLE}
    def day(ts: float) -> str:
        try:
            return datetime.fromtimestamp(ts).strftime("%d.%m.%Y") if ts else "–"
        except (OverflowError, OSError, ValueError):       # мусор в ячейке таблицы
            return "–"

    return {"error": "", "rows": [{
        "id": r["id"], "name": r["name"], "is_owner": r["is_owner"], "disabled": r["disabled"],
        # Второй сейв владельца – строкой внутри его записи: это не игрок (входа и
        # кода у него нет), но сейв владельца, и владелец хочет его видеть.
        "second": ({"created": day(r["second"]["created_ts"]), "level": r["second"]["level"],
                    "last_seen": _v2_when(r["second"]["last_seen_ts"])} if r.get("second") else None),
        "created": day(r["created_ts"]),
        "invited_by": r["invited_by"], "last_seen": _v2_when(r["last_seen_ts"]),
        "level": r["level"],
    } for r in rows]}


def _v2_award_medal(context: dict) -> Optional[dict]:
    """Медаль раздела для плашки о выполненном достижении: тот же символ, фон и
    обод, что у раздела на экране «Достижения». None – показывать нечего
    (несобранного нет, достижений несколько или раздел неизвестен)."""
    tv = context.get("triumphs_view") or {}
    key = (tv.get("unclaimed") or {}).get("award_category")
    if not key:
        return None
    cat = next((c for c in tv.get("categories", []) if c.get("key") == key), None)
    symbol, medal_bg = _V2_TRIUMPH_MEDALS.get(key, (None, "#e9edf4"))
    if cat is None:
        return None
    emoji = str(cat.get("label", "🏆")).partition(" ")[0]
    return {"img": _v2_asset(symbol) if symbol else None, "bg": medal_bg, "emoji": emoji,
            "rim": _v2_medal_rim(int(cat["unlocked_tiers"]), int(cat["total_tiers"]))}


def _v2_medal_rim(claimed: int, total: int) -> str:
    """Обод медали по доле СОБРАННЫХ ступеней категории: `grey` — ничего,
    `bronze` — меньше половины, `silver` — от половины, `gold` — всё собрано."""
    if total <= 0 or claimed <= 0:
        return "grey"
    if claimed >= total:
        return "gold"
    return "silver" if claimed * 2 >= total else "bronze"


def _v2_triumph_number(value) -> str:
    """Значение счётчика достижения: целые — с разрядами («1 204 000»), дробные
    (часы, деньги) — с одним знаком."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number == int(number):
        return f"{int(number):,}".replace(",", " ")
    # Вниз, а не по правилам округления: 23.96 из 24 не должно выглядеть как 24.0.
    return f"{math.floor(number * 10) / 10:,.1f}".replace(",", " ")


def _build_v2_triumphs_view(state, context: dict) -> dict:
    """Экран «Достижения»: сводка, закреплённые, категории, печати.

    Всё берётся из готового `triumphs_view` (тот же билдер, что у секции
    «Triumphs» старого интерфейса); здесь — отображение: значок и название
    категории отдельно, числа с разрядами, ступени точками (собрана / взята, но
    не собрана / впереди) и метка «есть что собрать» у печатей.
    """
    from triumphs import get_unclaimed_for
    from triumphs_data import TRIUMPHS as _TRIUMPH_CATALOG

    tv = context["triumphs_view"]
    unclaimed_seals = {entry.get("triumph_id") for entry in (state.unclaimed_unlocks or [])
                       if entry.get("kind") == "seal"}

    def triumph_row(t: dict) -> dict:
        total = int(t["total_tiers"])
        tier = min(int(t["current_tier"]), total)          # битые данные: не больше ступеней, чем есть
        # У строк закреплённых в готовом view нет числа несобранных — считаем сами.
        pending = int(t["unclaimed_count"]) if "unclaimed_count" in t else len(get_unclaimed_for(state, t["id"]))
        pending = min(pending, tier)
        claimed = max(0, tier - pending)
        # Точки ступеней: собранные, затем взятые-но-не-собранные, затем будущие.
        dots = ["done"] * claimed + ["pending"] * (tier - claimed) + ["todo"] * max(0, total - tier)
        return {
            "id": t["id"],
            "name": t["name"],
            "desc": _TRIUMPH_CATALOG.get(t["id"], {}).get("description", ""),
            "tier": tier,
            "total": total,
            "dots": dots,
            "value": _v2_triumph_number(t["current_value"]),
            "next": _v2_triumph_number(t["next_threshold"]) if t["next_threshold"] is not None else "",
            "pct": float(t["progress_pct"]),
            "capstone": bool(t["is_capstone"]),
            "pinned": bool(t.get("is_pinned")),
            "unclaimed": pending,
            "claim_tier": t.get("next_unclaimed_tier"),
        }

    categories = []
    for cat in tv["categories"]:
        # Подпись категории в каталоге — «🏃 Шаги»: значок отдельно, текст отдельно.
        emoji, _, title = str(cat["label"]).partition(" ")
        if not title:
            emoji, title = "🏆", str(cat["label"])
        rows = [triumph_row(t) for t in cat["triumphs"]]
        symbol, medal_bg = _V2_TRIUMPH_MEDALS.get(cat["key"], (None, "#e9edf4"))
        categories.append({
            "key": cat["key"], "emoji": emoji, "title": title,
            # Медаль категории (0.2.9a): символ + обод по доле собранных ступеней.
            "img": _v2_asset(symbol) if symbol else None,
            "rim": _v2_medal_rim(int(cat["unlocked_tiers"]), int(cat["total_tiers"])),
            "medal_bg": medal_bg,
            "claimed": int(cat["unlocked_tiers"]), "total": int(cat["total_tiers"]),
            "unclaimed": sum(r["unclaimed"] for r in rows),
            "rows": rows,
        })

    seals = [dict(seal, unclaimed=seal["cat_key"] in unclaimed_seals) for seal in tv["seals"]]
    total_slots = int(tv["total_tier_slots"])
    return {
        "score": int(tv["score"]),
        "title": tv.get("title") or "",
        "claimed": int(tv["total_tier_unlocks"]),
        "total": total_slots,
        "pct": _v2_pct(int(tv["total_tier_unlocks"]), total_slots),
        "seals_unlocked": int(tv["seals_unlocked"]),
        "seals_total": int(tv["seals_total"]),
        "unclaimed": int(tv["unclaimed"]["count"]),
        "pinned": [triumph_row(t) for t in tv["pinned_rows"]],
        "pin_cap": _PINNED_CAP_WEB,
        "pin_cap_reached": bool(tv["pin_cap_reached"]),
        "categories": categories,
        "seals": seals,
        # Печати, которые ждут сбора, — их показывает и вкладка «Несобранные».
        "unclaimed_seals": [seal for seal in seals if seal["unclaimed"]],
        "unclaimed_rows": sum(c["unclaimed"] for c in categories),
    }


# Цвет нижнего края картинки фона (`bg.webp`, 0.2.9e) — для подложки под
# вкладками. Снят с самой картинки; при замене фона — снять заново.
_V2_BG_BOTTOM = "#40aa36"

# Какую часть квадратного портрета вакансии показывать на плитке 3:2 (значение
# CSS object-position). По умолчанию — центр; курьер нарисован в полный рост —
# сдвигаем кадр вверх, чтобы осталась голова и сумка.
_V2_WORK_TILE_FOCUS: dict[str, str] = {
    "watchman": "center 55%", "factory": "center 60%",
    "courier_foot": "center 18%", "forwarder": "center 62%",
}


def _v2_tile_money(amount: float) -> str:
    """Сумма для значка на плитке (ширина ≈ 100 px): `512.25 $`, от 10 000 —
    без копеек (`12 540 $`), от миллиона — `1.25M $`."""
    if amount >= 1_000_000:
        return f"{amount / 1_000_000:.2f}M $"
    if amount >= 10_000:
        return f"{_v2_money(amount, 0)} $"
    return f"{_v2_money(amount)} $"


# ---------- Журнал событий (0.3.0o) ----------
# Лист истории читается не чаще раза в минуту на игрока; между чтениями журнал
# дополняется событиями, записанными этим процессом (`history.recent_events`).
_JOURNAL_TTL_SEC = 60
# Сколько строк отдаём странице; по 50 показывает уже браузер («Показать ещё»).
# Счёт идёт по строкам «главного»; мелочей – отдельно, не больше _JOURNAL_MAX_MINOR_ROWS.
_JOURNAL_MAX_ROWS = 400
_JOURNAL_MAX_MINOR_ROWS = 200
# Сколько последних событий игрока держим в памяти (мелочи вроде «+1 час к
# смене» занимают большую часть – отсюда запас над числом строк на экране).
_JOURNAL_KEEP = 2000
# Сколько отметок времени важных событий уходит на «Настройки» для счётчика.
_JOURNAL_NOTABLE_MARKS = 60
# Игрок → {"events": [...], "at": когда прочитано, "full": из таблицы ли}.
_journal_cache: dict[str, dict] = {}
# То, что игрок мог пропустить: завершения и находки. По ним – подсветка
# «новое», и счётчик на «Настройках» (точка на шестерёнке убрана в 0.3.0q).
_JOURNAL_NOTABLE_TYPES = frozenset({
    "work_done", "skill_upgraded", "level_up", "adventure_done", "drop", "drop_pending",
    "drop_force_sold", "drop_auto_collected", "junk_sold", "item_repaired", "item_crafted",
})
_JOURNAL_MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля",
                   "августа", "сентября", "октября", "ноября", "декабря")
# Фильтры экрана: применяет app.js по data-jr-kind. «Главное» – всё, кроме
# мелочей (старты, ввод шагов, смена дня).
_JOURNAL_FILTERS: tuple[tuple[str, str], ...] = (
    ("main", "Главное"), ("done", "Завершения"), ("find", "Находки"),
    ("forge", "Кузница"), ("bank", "Банк"), ("all", "Все"),
)


def _journal_sheet_events() -> tuple[list[dict], int]:
    """События игрока из листа истории и число прочитанных строк всех игроков
    (ноль – таблицу прочитать не удалось). Отдельная функция – чтобы тесты
    подменяли чтение таблицы только для журнала (`tests/conftest.py`)."""
    return storage.history_since_with_total(0)


def _journal_local_events() -> list[dict]:
    """События игрока из файла истории на сервере (запасной источник)."""
    import json
    import os

    from config import HISTORY_FILE
    path = storage.local_path(HISTORY_FILE)
    events: list[dict] = []
    if not os.path.exists(path):
        return events
    pid = current_player_id()
    try:
        # errors="replace": оборванная запись посреди буквы не должна ронять экран.
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                # Файл и так свой у каждого игрока; проверка – на случай старых
                # общих записей.
                if isinstance(event, dict) and storage._is_mine(event, pid):
                    events.append(event)
    except (OSError, ValueError):
        return []
    return events


def _journal_events(fetch: bool) -> list[dict]:
    """События текущего игрока, новые сверху.

    `fetch=True` – можно сходить в таблицу (если прошлое чтение старше
    `_JOURNAL_TTL_SEC` или его не было); иначе – только то, что уже в памяти,
    при первом обращении – файл истории на сервере. Таблица недоступна –
    остаётся прежнее. Чужих событий здесь нет: `storage` отдаёт только свои.
    """
    import history

    pid = current_player_id()
    cache = _journal_cache.get(pid)
    now = time.time()
    # `at` – когда в последний раз ПРОБОВАЛИ читать таблицу (0 – ни разу): и
    # после сбоя следующая попытка – не раньше чем через минуту, иначе каждый
    # показ журнала при лежащей таблице ждал бы сеть.
    if fetch and (cache is None or now - cache["at"] > _JOURNAL_TTL_SEC):
        try:
            events, total = _journal_sheet_events()
        except Exception:  # noqa: BLE001 – сеть / квота: журнал не должен ронять экран
            events, total = [], 0
        if total > 0:
            # Файл сервера – вдобавок к таблице: запись в таблицу могла не пройти
            # (она «по возможности»), и после перезапуска такое событие иначе
            # пропало бы из журнала. Повторы убирает `_journal_newest`.
            cache = {"events": _journal_newest(list(events) + _journal_local_events()),
                     "at": now, "full": True}
        elif cache is None:
            cache = {"events": _journal_newest(_journal_local_events()), "at": now, "full": False}
        else:
            cache["at"] = now
        _journal_cache[pid] = cache
    if cache is None:
        cache = {"events": _journal_newest(_journal_local_events()), "at": 0.0, "full": False}
        _journal_cache[pid] = cache
    return _journal_newest(list(cache["events"]) + history.recent_events(pid))


def _journal_newest(events: list) -> list[dict]:
    """Чистит и упорядочивает события: только словари с числовым временем, без
    повторов, новые сверху, не больше `_JOURNAL_KEEP` – история растёт годами,
    а экрану нужны последние сотни строк."""
    merged: dict[tuple, dict] = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        try:
            ts = float(event.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        # Повтор – то же событие из двух источников (таблица и память процесса):
        # совпадают время, тип и содержимое. Два разных события в одну сотую
        # секунды (два депозита подряд) остаются двумя строками.
        key = (round(ts, 2), str(event.get("type")), repr(event.get("payload")))
        merged[key] = event
    ordered = sorted(merged.values(), key=lambda e: float(e.get("ts") or 0), reverse=True)
    return ordered[:_JOURNAL_KEEP]


def _journal_notable_ts(events: list[dict]) -> list[str]:
    """Время последних важных событий (новые сверху) – строками для data-атрибута."""
    marks: list[str] = []
    for event in events:
        if str(event.get("type")) in _JOURNAL_NOTABLE_TYPES and _journal_row_or_none(event):
            marks.append(f'{float(event.get("ts") or 0):.3f}')
            if len(marks) >= _JOURNAL_NOTABLE_MARKS:
                break
    return marks


def _journal_item(p: dict, grade_key: str = "grade") -> tuple[str, str, str]:
    """(название предмета, подпись грейда, css-класс грейда) из полей события."""
    item_type = str(p.get("item_type") or "")
    name = _V2_ITEM_TYPE_NAMES.get(item_type) or item_type.replace("_", " ").capitalize() or "Предмет"
    grade = p.get(grade_key)
    known = grade in _V2_GRADE_CLASSES
    return name, (grade_short(grade) if known else ""), _V2_GRADE_CLASSES.get(grade, "")


def _journal_bonus(p: dict) -> str:
    """«Luck +4» / «+6 слотов» – как в строке предмета."""
    char = str(p.get("characteristic") or "")
    bonus = p.get("bonus")
    if not char or bonus in (None, ""):
        return ""
    if char == "backpack_capacity":
        return f"+{bonus} слотов"
    return f'{_V2_CHARACTERISTIC_NAMES.get(char, char.replace("_", " ").capitalize())} +{bonus}'


def _journal_number(value) -> str:
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return "?"


def _journal_skill(key) -> str:
    key = str(key or "")
    for name in (key, f"{key}_skill"):
        if name in _GYM_SKILL_DISPLAY:
            return str(_GYM_SKILL_DISPLAY[name]["title"])
    return key.replace("_", " ").capitalize() or "Навык"


def _v2_journal_row(event: dict) -> Optional[dict]:
    """Событие истории → строка журнала языком экранов игры, или None (служебное
    или незнакомое событие в журнал не идёт). Тексты консольной игры
    (`report._event_emoji_text`) сюда не годятся: «Watchman», «lvl», «s+grade»."""
    from adventure_data import ADVENTURE_RU_LABELS
    from functions_02 import format_shift_hours

    kind_type = str(event.get("type") or "")
    p = event.get("payload") or {}
    if not isinstance(p, dict):
        return None

    def money(value, sign: str = "") -> str:
        try:
            return f"{sign}{_v2_money(float(value))} $"
        except (TypeError, ValueError):
            return ""

    def row(kind: str, emoji: str, title: str, detail: str = "", amount: str = "",
            grade: str = "", grade_class: str = "", img: Optional[str] = None) -> dict:
        return {"kind": kind, "emoji": emoji, "title": title, "detail": detail, "amount": amount,
                "grade": grade, "grade_class": grade_class, "img": img,
                "notable": kind_type in _JOURNAL_NOTABLE_TYPES}

    def join(*parts) -> str:
        return " · ".join(str(part) for part in parts if part not in (None, ""))

    vacancy = str(p.get("vacancy") or "")
    vacancy_title = _WORK_DISPLAY.get(vacancy, {}).get("title") or vacancy.replace("_", " ").capitalize()
    work_img = _v2_asset(f"session-work-{vacancy}") if vacancy in _WORK_DISPLAY else None
    walk = str(p.get("name") or p.get("adventure") or "")
    walk_title = ADVENTURE_RU_LABELS.get(walk, walk.replace("_", " ").capitalize())
    walk_img = (_v2_asset(f"adventure-{walk}", "session-adventure") if walk in ADVENTURE_RU_LABELS
                else _v2_asset("session-adventure"))

    def item_img() -> Optional[str]:
        # Имя файла – только для известного типа: поле события в путь не идёт.
        item_type = str(p.get("item_type") or "")
        return _v2_asset(f"item-{item_type}") if item_type in _V2_ITEM_TYPE_NAMES else None

    if kind_type == "work_done":
        return row("done", "🏭", "Смена завершена", join(vacancy_title, format_shift_hours(p.get("hours") or 0)),
                   money(p.get("salary"), "+"), img=work_img)
    if kind_type == "skill_upgraded":
        return row("done", "🏋", "Навык прокачан",
                   f'{_journal_skill(p.get("skill"))} {p.get("from_level", "?")} → {p.get("to_level", "?")}',
                   img=_v2_asset("session-gym"))
    if kind_type == "level_up":
        return row("done", "⭐", "Новый уровень",
                   f'Уровень {p.get("from_level", "?")} → {p.get("to_level", "?")}', img=_v2_asset("icon-level"))
    if kind_type == "adventure_done":
        return row("done", "🗺", "Приключение пройдено", walk_title, img=walk_img)
    if kind_type in ("drop", "drop_pending", "drop_auto_collected", "drop_force_sold"):
        name, grade, grade_class = _journal_item(p)
        quality = f'качество {_journal_number(p.get("quality"))}' if p.get("quality") not in (None, "") else ""
        title = {"drop": "Находка", "drop_pending": "Находка ждёт места",
                 "drop_auto_collected": "Находка подобрана",
                 "drop_force_sold": "Находка продана – не было места"}[kind_type]
        amount = money(p.get("price"), "+") if kind_type == "drop_force_sold" else ""
        return row("find", "🎁", title, join(name, _journal_bonus(p), quality), amount, grade, grade_class,
                   img=item_img())
    if kind_type == "junk_sold":
        name = str(p.get("name") or "Вещь")
        return row("find", "🪙", "Вещь на продажу", name, money(p.get("price"), "+"),
                   img=_v2_asset(_V2_JUNK_IMAGES.get(name, "")) if name in _V2_JUNK_IMAGES else None)
    if kind_type == "item_repaired":
        name, grade, grade_class = _journal_item(p)
        return row("forge", "🔧", "Ремонт завершён",
                   join(name, f'качество {_journal_number(p.get("from_quality"))} → '
                              f'{_journal_number(p.get("to_quality"))}'),
                   grade=grade, grade_class=grade_class, img=_v2_asset("session-forge"))
    if kind_type == "item_crafted":
        name, grade, grade_class = _journal_item(p, "to_grade")
        return row("forge", "🔨", "Крафт завершён",
                   join(name, _V2_CHARACTERISTIC_NAMES.get(str(p.get("characteristic") or ""), ""),
                        f'качество {_journal_number(p.get("new_quality"))}'),
                   grade=grade, grade_class=grade_class, img=_v2_asset("session-forge"))
    if kind_type in ("deposit", "withdraw"):
        title = "Депозит пополнен" if kind_type == "deposit" else "Снято с депозита"
        # Знак – относительно кошелька, как во всех строках журнала: на депозит
        # деньги из кошелька ушли (−), снятие их вернуло (+). У кредита так же.
        return row("bank", "🏦", title, f'на счёте {money(p.get("balance_after"))}',
                   money(p.get("amount"), "−" if kind_type == "deposit" else "+"), img=_v2_asset("tile-bank"))
    if kind_type in ("take_loan", "repay_loan"):
        title = ("Кредит взят" if kind_type == "take_loan"
                 else "Кредит закрыт" if p.get("closed") else "Платёж по кредиту")
        return row("bank", "💳", title, f'долг {money(p.get("debt_after"))}',
                   money(p.get("amount"), "+" if kind_type == "take_loan" else "−"), img=_v2_asset("ui-loan"))
    if kind_type in ("item_sold", "drop_resolved_sell_new"):
        name, grade, grade_class = _journal_item(p)
        title = "Предмет продан" if kind_type == "item_sold" else "Находка продана"
        return row("trade", "💰", title, join(name, _journal_bonus(p)), money(p.get("refund"), "+"),
                   grade, grade_class, img=item_img())
    if kind_type == "drop_resolved_sell_existing":
        sold = _V2_ITEM_TYPE_NAMES.get(str(p.get("sold_type") or ""), "Предмет")
        kept = _V2_ITEM_TYPE_NAMES.get(str(p.get("kept_type") or ""), "находка")
        return row("trade", "💰", "Предмет продан, находка взята", f"{sold} → {kept}",
                   money(p.get("sold_refund"), "+"))
    if kind_type == "item_bought":
        name = str(p.get("item_name") or p.get("item_type") or "Покупка").replace("_", " ").capitalize()
        return row("trade", "🛒", "Покупка", name, money(p.get("cost"), "−"))
    # ---------- мелочи: только во вкладке «Все» ----------
    if kind_type == "work_start":
        return row("minor", "🏭", "Смена начата", join(vacancy_title, f'{p.get("total_hours", "?")}ч'), img=work_img)
    if kind_type == "work_extend":
        return row("minor", "🏭", "Смена продлена",
                   join(vacancy_title, f'+{p.get("added_hours", "?")}ч (всего {p.get("total_hours", "?")}ч)'),
                   img=work_img)
    if kind_type == "skill_train_start":
        return row("minor", "🏋", "Тренировка начата",
                   f'{_journal_skill(p.get("skill"))} → {p.get("next_level", "?")}', img=_v2_asset("session-gym"))
    if kind_type == "adventure_start":
        return row("minor", "🗺", "Прогулка начата", walk_title, img=walk_img)
    if kind_type == "skill_alloc":
        skill = str(p.get("skill") or "")
        title = _SKILL_DISPLAY.get(skill, {}).get("title") or skill.replace("_", " ").capitalize()
        return row("minor", "🎯", "Очко навыка", f'{title} → {p.get("new_level", "?")}')
    if kind_type == "loadout_optimized":
        char = str(p.get("characteristic") or "")
        return row("minor", "🧥", "Подбор экипировки",
                   join(_V2_CHARACTERISTIC_NAMES.get(char, char), f'слотов: {p.get("slots_changed", 0)}'))
    if kind_type in ("preset_saved", "preset_applied", "preset_deleted"):
        title = {"preset_saved": "Набор сохранён", "preset_applied": "Набор надет",
                 "preset_deleted": "Набор удалён"}[kind_type]
        return row("minor", "🧥", title, str(p.get("name") or ""))
    if kind_type == "new_day":
        return row("minor", "🌅", "Новый день", _journal_day_label(str(p.get("new_date") or ""), today=None))
    if kind_type == "steps_set":
        def num(value) -> str:
            try:
                return f"{int(value):,}".replace(",", " ")
            except (TypeError, ValueError):
                return "?"
        return row("minor", "🏃", "Шаги введены", f'{num(p.get("previous"))} → {num(p.get("value"))}',
                   img=_v2_asset("icon-steps"))
    return None


def _journal_row_or_none(event: dict) -> Optional[dict]:
    """Строка журнала; кривое событие (старый формат, поля не того вида) –
    пропускается, а не роняет экран."""
    try:
        return _v2_journal_row(event)
    except Exception:  # noqa: BLE001 – журнал только показывает
        return None


def _journal_day_label(day: str, today) -> str:
    """«2026-12-22» → «Сегодня» / «Вчера» / «19 декабря» (год – если не текущий).
    `today=None` – без «Сегодня» / «Вчера» (дата внутри строки события)."""
    from datetime import date, timedelta
    try:
        value = date.fromisoformat(day)
    except ValueError:
        return day
    if today is not None:
        if value == today:
            return "Сегодня"
        if value == today - timedelta(days=1):
            return "Вчера"
    label = f"{value.day} {_JOURNAL_MONTHS[value.month - 1]}"
    if value.year != (today or date.today()).year:
        label += f" {value.year}"
    return label


def _build_v2_journal_view(events: list[dict]) -> dict:
    """Экран «Журнал»: последние события по дням, новые сверху. Что показать
    (фильтр, по 50 штук) и что считать новым – решает браузер по data-атрибутам."""
    today = datetime.now().date()
    days: list[dict] = []
    count = 0
    minor = 0
    for event in events:
        if count - minor >= _JOURNAL_MAX_ROWS:
            break
        row = _journal_row_or_none(event)
        if row is None:
            continue
        # Мелочи (ввод шагов, «+1 час к смене») считаются отдельно: иначе они
        # съели бы место, и под фильтром «Главное» осталось бы два десятка строк.
        if row["kind"] == "minor":
            if minor >= _JOURNAL_MAX_MINOR_ROWS:
                continue
            minor += 1
        try:
            ts = float(event.get("ts") or 0)
            moment = datetime.fromtimestamp(ts)
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        row["ts"] = f"{ts:.3f}"
        row["time"] = moment.strftime("%H:%M")
        day = moment.date().isoformat()
        if not days or days[-1]["day"] != day:
            days.append({"day": day, "label": _journal_day_label(day, today), "rows": []})
        days[-1]["rows"].append(row)
        count += 1
    return {"days": days, "count": count,
            "filters": [{"key": key, "label": label} for key, label in _JOURNAL_FILTERS]}


def _build_v2_view(state, context: dict, screen: str) -> dict:
    """Данные нового интерфейса поверх обычного dashboard-контекста (каждому
    экрану из `_V2_SCREENS` — свой ключ: work / adventure / gym / bank / inventory).

    Только display: ничего не мутирует и не считает игровую логику заново —
    берёт готовые значения из `context`. Общая часть (вкладки, сессии, значки)
    нужна каждому экрану; плитки — главному; `work` / `adventure` / `gym` — своим экранам.
    Плитка/вкладка ведёт на экран v2, если он уже есть в `_V2_SCREENS`, иначе —
    в секцию старого интерфейса (`/#gym`).
    """
    def link(key: str) -> str:
        return _v2_path(key) if key in _V2_SCREENS else f"/classic#{key}"

    # Идущая сессия на плитке — процент с сотыми, как на карточке сессии
    # (0.2.9a, просьба владельца; раньше — слово «идёт»). `progress` в плитке —
    # данные для живого обновления (общий JS по data-progress-*-ts).
    sessions = _build_v2_sessions(state, context)
    by_kind = {s["kind"]: s for s in sessions}

    def tile(key: str, label: str, emoji: str, badge: str = "", debt: str = "",
             session: Optional[dict] = None, badge_off: bool = False, off: bool = False) -> dict:
        # `debt` — второй значок, красный, в нижнем углу (долг по кредиту).
        progress = None
        img = _v2_asset(f"tile-{key}")
        img_pos = ""
        if session is not None:
            progress = {"pct": float(session["progress"]),
                        "start_ts": session["start_ts"], "end_ts": session["end_ts"]}
            badge = f'{progress["pct"]:.2f}%'
            # Плитка «Работа» во время смены показывает портрет идущей вакансии
            # вместо общей картинки (0.2.9d, идея владельца): при двух сессиях
            # карточки компактные, и вакансию больше нигде не видно. Портрет
            # квадратный, плитка — 3:2: какую часть кадра показать — в таблице.
            if key == "work" and state.work.work_type in _WORK_DISPLAY:
                portrait = _v2_asset(f"session-work-{state.work.work_type}")
                if portrait:
                    img = portrait
                    img_pos = _V2_WORK_TILE_FOCUS.get(state.work.work_type, "center")
        return {"key": key, "label": label, "emoji": emoji, "badge": badge, "debt": debt,
                # Серый значок: показать есть что, но начать сейчас нельзя.
                "badge_off": bool(badge_off) and progress is None,
                # Серая картинка: локация сейчас закрыта (0.3.0o – ждёт находка).
                "off": bool(off) and progress is None,
                "progress": progress, "img_pos": img_pos,
                "href": link(key), "img": img}

    forge_view = context["forge_view"]
    forge_badge = "🔒" if forge_view.get("locked") else ""
    # Сколько групп можно скрафтить (0.3.0m, решение владельца): то же число, что
    # на вкладке «Крафт» экрана кузницы – надетые предметы считаются наравне с
    # лежащими в инвентаре. Жёлтый значок – хотя бы на одну хватает ресурсов,
    # серый – пары есть, но начать не на что. При идущей операции списки пусты,
    # и на плитке стоит её процент.
    forge_badge_off = False
    if not forge_badge:
        craftable = [g for g in forge_view.get("craft_groups") or []
                     if not g.get("is_capped") and len(g.get("candidates") or []) >= 2]
        if craftable:
            forge_badge = f"🔨 {len(craftable)}"
            forge_badge_off = not any(g.get("can_afford") for g in craftable)
    # Банк: сверху — сколько на депозите, снизу красным — долг; суммы меньше
    # цента не показываем («0.00 $» ничего не сообщает).
    bank_view = context["bank_view"]
    bank_deposit = float(bank_view.get("deposit_accrued_preview") or 0.0)
    bank_loan = float(bank_view.get("loan_accrued_preview") or 0.0)
    if bank_deposit >= 0.005:
        bank_badge = _v2_tile_money(bank_deposit)
    else:
        bank_badge = "🔒" if bank_view.get("locked_reason") else ""
    bank_debt = f"−{_v2_tile_money(bank_loan)}" if bank_loan >= 0.005 else ""
    worn = f'{context["equipment_worn"]}/{context["equipment_total_slots"]}'
    adventure_find_badge = ""
    if context["adventure_view"].get("blocked"):
        find_type = first(state.pending_drop, "item_type", "") if isinstance(state.pending_drop, dict) else ""
        adventure_find_badge = next(
            (emoji for key, emoji, _ in _ITEM_TYPE_GROUP_LABELS if key == find_type), "🎁")
    tiles = [
        tile("work", "Работа", "💼", session=by_kind.get("work")),
        # Находка ждёт решения (0.3.0o, решение владельца): плитка серая, на
        # значке – тип ждущего предмета. Плитка остаётся ссылкой: на экране видно
        # причину и кнопки «Продать» / «Освободить место».
        tile("adventure", "Приключение", "🏞", adventure_find_badge, session=by_kind.get("adventure"),
             badge_off=bool(adventure_find_badge), off=bool(adventure_find_badge)),
        tile("gym", "Спортзал", "🏋", session=by_kind.get("training")),
        tile("bank", "Банк", "🏦", bank_badge, bank_debt),
        tile("forge", "Кузница", "🔨", forge_badge, session=by_kind.get("forge"),
             badge_off=forge_badge_off),
        tile("equipment", "Экипировка", "🧥", worn),
    ]
    # Экраны локаций открываются «из» главного — подсвечена вкладка «Главная»;
    # у экрана-вкладки («Инвентарь») подсвечена своя.
    tabs: list[dict] = [
        {"key": "home", "label": "Главная", "emoji": "🏠", "href": "/"},
        {"key": "character", "label": "Персонаж", "emoji": "👤", "href": link("character")},
        {"key": "inventory", "label": "Инвентарь", "emoji": "🎒", "href": link("inventory")},
        {"key": "triumphs", "label": "Достижения", "emoji": "🏆", "href": link("triumphs")},
        {"key": "settings", "label": "Настройки", "emoji": "⚙️", "href": link("settings")},
    ]
    # «Игроки» открываются с экрана «Настройки» – подсвечена его вкладка.
    active_tab = ("settings" if screen in ("players", "journal")
                  else screen if screen in {tab["key"] for tab in tabs} else "home")
    for tab in tabs:
        tab["active"] = tab["key"] == active_tab
        tab["img"] = _v2_asset(f'tab-{tab["key"]}')
        tab["badge"] = ""
        tab["badge_label"] = ""
        tab["count"] = ""
    # Заполнение рюкзака на вкладке «Инвентарь» – «16/18», жёлтой плашкой, как
    # «7/8» на плитке «Экипировка» (0.3.0j, выбор владельца). На всех экранах:
    # после находки или покупки место видно без перехода в инвентарь.
    for tab in tabs:
        if tab["key"] == "inventory":
            tab["count"] = f'{len(state.inventory)}/{int(context["inventory_capacity"])}'
    # Журнал событий (0.3.0o): время последних важных событий – для счётчика
    # «N новых» на «Настройках» и подсветки в самом журнале. Что из них
    # «новое», решает браузер – отметка «просмотрено до» хранится на устройстве
    # (решение владельца), сервер её не знает. Точки на шестерёнке с 0.3.0q нет
    # (решение владельца: горела почти всегда), поэтому остальным экранам журнал
    # не нужен. Полная страница (`v2_screen` в контексте) рисуется мгновенно, из
    # того, что уже есть в памяти; свежий фрагмент за ней сверяется с таблицей.
    # Сбой журнала (битый файл истории, кривое событие) не должен ронять экран.
    journal_events: list[dict] = []
    journal_notable: list[str] = []
    if screen in ("journal", "settings"):
        try:
            journal_events = _journal_events(fetch=screen == "journal" and "v2_screen" not in context)
            journal_notable = _journal_notable_ts(journal_events)
        except Exception:  # noqa: BLE001
            journal_events, journal_notable = [], []
    # Нераспределённые очки навыков — счётчик на вкладке «Персонаж», только на
    # главном экране (решение владельца): про них легко забыть.
    if screen == "home" and state.char_level.up_skills > 0:
        for tab in tabs:
            if tab["key"] == "character":
                tab["badge"] = str(int(state.char_level.up_skills))
                tab["badge_label"] = "нераспределённых очков навыков"
    view = {
        "screen": screen,
        "title": _V2_SCREENS[screen]["title"],
        "fragment": _V2_SCREENS[screen]["fragment"],
        "header": "v2" if screen == "home" else f"v2:{screen}",
        # Переключатель сейвов владельца (4.53.4): какой сейв открыт и куда
        # ведёт нажатие. `slot` уходит в заголовок каждого запроса страницы.
        # Медаль раздела в плашке «Достижение выполнено» на главном (0.3.0b).
        "award_medal": _v2_award_medal(context) if screen == "home" else None,
        "save": {"on": _owner_side(current_player_id()),      # переключатель — только у владельца
                 "is_new": current_player_id() == OWNER_SECOND_SAVE_ID,
                 "action": "/save/main" if current_player_id() == OWNER_SECOND_SAVE_ID else "/save/new"},
        "css": _v2_static("app.css"),
        "js": _v2_static("app.js"),
        "steps_pct": _v2_pct(state.steps.can_use, context["max_steps"]),
        "energy_eta": _v2_energy_eta(state.energy, context["energy_max_now"],
                                     context["energy_interval_sec"],
                                     context["energy_time_stamp"], context["now_ts"]),
        "sessions": sessions,
        # Заголовок окна сессии кузницы – своими словами (на любом экране).
        "forge_title": next((s["full"] for s in sessions if s["kind"] == "forge"), ""),
        "tiles": tiles,
        "tabs": tabs,
        # Эмодзи → нарисованный значок (0.2.9a): макрос `ui.mini` ставит картинку
        # вместо эмодзи в строках текста (бонусы экипировки и т.п.). Нет файла —
        # остаётся эмодзи.
        "emoji_img": _v2_emoji_img(),
        "bg": _v2_asset("bg"),
        # Цвет низа картинки фона — подложка под вкладками (шов не должен быть виден).
        "bg_bottom": _V2_BG_BOTTOM,
        "logo": _v2_asset("logo"),
        "icons": {name: _v2_asset(f"icon-{name}")
                  for name in ("steps", "energy", "money", "level", "streak")},
    }
    if screen == "work":
        view["work"] = _build_v2_work_view(state, context)
        view["work_session"] = next((s for s in sessions if s["kind"] == "work"), None)
    elif screen == "adventure":
        view["adventure"] = _build_v2_adventure_view(state, context)
        view["adventure_session"] = next((s for s in sessions if s["kind"] == "adventure"), None)
    elif screen == "gym":
        view["gym"] = _build_v2_gym_view(state, context)
        view["gym_session"] = next((s for s in sessions if s["kind"] == "training"), None)
    elif screen == "bank":
        view["bank"] = _build_v2_bank_view(state, context)
    elif screen == "inventory":
        view["inventory"] = _build_v2_inventory_view(state, context)
    elif screen == "equipment":
        view["equipment"] = _build_v2_equipment_view(state, context)
    elif screen == "triumphs":
        view["triumphs"] = _build_v2_triumphs_view(state, context)
    elif screen == "players":
        view["players"] = _build_v2_players_view()
    elif screen == "character":
        view["character"] = _build_v2_character_view(state, context)
    elif screen == "settings":
        view["invites"] = _v2_invites_left()
        view["journal_notable"] = ",".join(journal_notable)
        view["sheets_usage"] = context.get("sheets_usage") if _is_owner_request() else None
    elif screen == "journal":
        view["journal"] = _build_v2_journal_view(journal_events)
    elif screen == "forge":
        view["forge"] = _build_v2_forge_view(state, context)
        view["forge_session"] = next((s for s in sessions if s["kind"] == "forge"), None)
    return view


def _v2_sync_is_fresh(state) -> bool:
    """Можно ли обойтись без похода в Sheets: последний reload успешен, моложе
    `_V2_SYNC_FRESH_SEC`, и день не сменился. STALE-конфликт сбрасывает статус
    (`invalidate_last_reload`), часы, ушедшие назад, свежестью не считаются."""
    if bool(state.date_last_enter) and str(datetime.now().date()) != str(state.date_last_enter):
        return False
    last = get_last_reload()
    return (last is not None and last.ok
            and 0 <= (datetime.now() - last.at).total_seconds() < _V2_SYNC_FRESH_SEC)


def _v2_shell(request: Request, screen: str):
    """Полная страница экрана нового интерфейса. Та же модель, что у GET /:
    мгновенный shell из памяти (defer_sync, без Sheets и мутаций), затем
    страница сама запрашивает свежий фрагмент.

    Какой запрос — решается здесь. Синхронизация была недавно и успешно (и день
    не сменился) → дешёвый `GET /status`: рендер из памяти + финализаторы, без
    похода в Sheets и без overlay — переход между экранами мгновенный. Иначе →
    полный `GET /reload` под overlay «Синхронизирую данные…».
    """
    state = game.state
    if state is None:
        raise RuntimeError("game.state не инициализирован – должен быть вызван init_game_state() в lifespan.")
    if screen in _V2_OWNER_SCREENS and not _is_owner_request():
        raise HTTPException(status_code=404, detail="Нет такого экрана")
    pending_rollover = bool(state.date_last_enter) and \
        str(datetime.now().date()) != str(state.date_last_enter)
    fresh = _v2_sync_is_fresh(state)
    context = _dashboard_context(request, defer_sync=True)
    context["v2_screen"] = screen
    context["auto_reload"] = not fresh
    context["v2_sync_path"] = "/status" if fresh else "/reload"
    context["pending_rollover"] = pending_rollover
    return _render_dashboard_or_stale(request, "v2/shell.html", context)


# 4.69.3 (0.2.7z) — новый интерфейс по умолчанию. Адреса: `/` — главный экран,
# `/<экран>` (`/bank`, `/gym`, …) — экраны, `/classic` — старый интерфейс.
# Прежние адреса `/v2` и `/v2/<экран>` перенаправляют на новые: старые
# закладки и ярлык на телефоне продолжают работать. Перенаправление временное
# (302) — браузер его не запоминает навсегда, если адреса поменяются снова.


def _v2_path(screen: str) -> str:
    """Адрес экрана нового интерфейса: главный — `/`, остальные — `/<экран>`."""
    return "/" if screen == "home" else f"/{screen}"


@app.get("/", response_class=HTMLResponse)
async def dashboard_v2(request: Request):
    """Главный экран (новый интерфейс; с 0.2.7z — по умолчанию)."""
    return _v2_shell(request, "home")


def _make_screen_route(screen: str):
    async def screen_page(request: Request):
        return _v2_shell(request, screen)
    screen_page.__name__ = f"screen_{screen}"
    screen_page.__doc__ = f"Экран «{_V2_SCREENS[screen]['title']}» нового интерфейса."
    return screen_page


# По маршруту на каждый экран — явно, а не `/{screen}`: такой шаблон перехватил
# бы любые адреса верхнего уровня, объявленные ниже (`/status`, `/reload`, …).
for _screen in _V2_SCREENS:
    if _screen != "home":
        app.add_api_route(_v2_path(_screen), _make_screen_route(_screen),
                          methods=["GET"], response_class=HTMLResponse)


# ----- Вход (4.53.5) -----

def _auth_page(request: Request, mode: str, *, name: str = "", error: str = "",
               action: str = "", status_code: int = 200):
    """Страница входа / регистрации. `mode`: login — имя и код; play — код для
    известного имени; join — имя и новый код; pin — новый код; message — только текст."""
    return templates.TemplateResponse(request, "v2/auth.html", {
        "mode": mode, "name": name, "error": error, "action": action,
        "css": _v2_static("app.css"), "version": VERSION,
    }, status_code=status_code, headers={"Cache-Control": "no-store"})


def _logged_in_response(request: Request, player_id: str, shown: str = ""):
    """Запомнить устройство и открыть игру. `shown` — имя для показа, если оно
    уже известно (только что введено при регистрации)."""
    token = web_auth.create_session(player_id, replaces=request.cookies.get(web_auth.SESSION_COOKIE),
                                    shown=shown or web_auth.display_name(player_id))
    response = RedirectResponse("/", status_code=303)
    secure = (request.url.scheme == "https"
              or request.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https")
    response.set_cookie(web_auth.SESSION_COOKIE, token, max_age=web_auth.SESSION_MAX_AGE,
                        httponly=True, samesite="lax", secure=secure, path="/")
    # Вошёл другой человек на том же устройстве — выбор сейва прежнего не наследуется.
    response.delete_cookie(_SAVE_COOKIE, path="/")
    return response


def _session_player(request: Request) -> Optional[str]:
    return web_auth.player_for_token(request.cookies.get(web_auth.SESSION_COOKIE))


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    """Форма входа: имя и код."""
    if not web_auth.REQUIRED or _session_player(request) is not None:
        return RedirectResponse("/", status_code=303)
    return _auth_page(request, "login", action="/login")


@app.post("/login", response_class=HTMLResponse)
async def login_submit(request: Request, name: str = Form(""), pin: str = Form(""),
                       fixed: str = Form("")):
    """Вход по имени и коду. `fixed` — имя пришло из адреса `/play/<имя>`:
    при отказе показываем ту же страницу."""
    player_id, error = web_auth.login(name, pin)
    if player_id is None:
        if fixed:
            return _auth_page(request, "play", name=name, error=error or "", action="/login", status_code=401)
        return _auth_page(request, "login", name=name, error=error or "", action="/login", status_code=401)
    return _logged_in_response(request, player_id)


@app.get("/play/{name}", response_class=HTMLResponse)
async def play_page(request: Request, name: str):
    """Личный адрес игрока: запомненное устройство сразу попадает в игру,
    новое — вводит код. Существует ли такое имя, страница не выдаёт."""
    try:
        login_id = normalize_player_id(name)
    except ValueError:
        return _auth_page(request, "login", action="/login")
    logged = _session_player(request)
    if not web_auth.REQUIRED or (logged is not None and logged == web_auth.player_for_login(login_id)):
        return RedirectResponse("/", status_code=303)
    return _auth_page(request, "play", name=login_id, action="/login")


@app.post("/logout")
async def logout(request: Request):
    """Выйти на этом устройстве."""
    web_auth.drop_session(request.cookies.get(web_auth.SESSION_COOKIE))
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(web_auth.SESSION_COOKIE, path="/")
    response.delete_cookie(_SAVE_COOKIE, path="/")
    return response


_BAD_LINK = web_auth.BAD_LINK


@app.get("/join/{token}", response_class=HTMLResponse)
async def join_page(request: Request, token: str):
    """Приглашение (новый игрок выбирает имя и код) или ссылка для нового кода."""
    try:
        invite = web_auth.find_invite(token)
    except Exception as error:  # noqa: BLE001
        print(f"Приглашение: таблица не прочитана: {error}")
        return _auth_page(request, "message", error="Нет связи с таблицей. Открой ссылку ещё раз чуть позже.",
                          status_code=503)
    if invite is None:
        return _auth_page(request, "message", error=_BAD_LINK, status_code=404)
    if invite["kind"] == "pin":
        return _auth_page(request, "pin", name=web_auth.display_name(invite["player_id"]),
                          action=f"/join/{token}")
    return _auth_page(request, "join", action=f"/join/{token}")


@app.post("/join/{token}", response_class=HTMLResponse)
async def join_submit(request: Request, token: str, name: str = Form(""), pin: str = Form(""),
                      pin_repeat: str = Form("")):
    player_id, error, invite = web_auth.accept_invite(token, name, pin, pin_repeat)
    if player_id is None:
        if invite is None:
            # Ссылки нет (или она уже погашена) — форму показывать незачем.
            status = {_BAD_LINK: 404, web_auth.DISABLED: 403}.get(error or _BAD_LINK, 503)
            return _auth_page(request, "message", error=error or _BAD_LINK, status_code=status)
        # Вид формы и имя — из самой ссылки, а не из запроса.
        status = 503 if error == web_auth.NO_TABLE else 400
        if invite["kind"] == "pin":
            return _auth_page(request, "pin", name=web_auth.display_name(invite["player_id"]), error=error or "",
                              action=f"/join/{token}", status_code=status)
        return _auth_page(request, "join", name=name, error=error or "",
                          action=f"/join/{token}", status_code=status)
    return _logged_in_response(request, player_id,
                               shown=name.strip() if invite and invite["kind"] != "pin" else "")


# ----- Приглашения и управление игроками (4.53.6) -----

def _logged_player() -> str:
    """Кто вошёл (у владельца – одно имя на оба сейва)."""
    return OWNER_ID if _owner_side(current_player_id()) else current_player_id()


def _public_base(request: Request) -> str:
    """Начало адреса для ссылок, которые игрок кому-то передаёт. Если задан
    `TWOWALKS_BASE_URL` (адрес, по которому сервер виден друзьям) – он; иначе
    тот адрес, по которому игрок сам сейчас открыл игру."""
    return (os.getenv("TWOWALKS_BASE_URL") or str(request.base_url)).rstrip("/")


def _join_url(request: Request, token: str) -> str:
    return _public_base(request) + "/join/" + token


def _is_owner_request() -> bool:
    """Запрос от вошедшего владельца. В аварийном режиме без входа владельцем
    выглядит КАЖДЫЙ запрос – поэтому там управления игроками нет вовсе."""
    return web_auth.REQUIRED and _owner_side(current_player_id())


def _owner_only() -> None:
    if not _is_owner_request():
        raise HTTPException(status_code=404, detail="Нет такой страницы")


def _stale_now() -> bool:
    return game.state is not None and bool(game.state.finalize_stale)


@app.post("/web/invite", response_class=HTMLResponse)
async def web_invite(request: Request):
    """Пригласить друга: одноразовая ссылка. Показывается один раз – сохранить
    её может только сам игрок (в таблице лежит отпечаток).

    Приглашение создаётся, только когда ссылку точно будет где показать: запрос
    пришёл с экрана «Настройки», и ответ не заменится сообщением о конфликте
    сохранений. Иначе место из трёх было бы потрачено, а ссылку никто не увидел.
    """
    if not web_auth.REQUIRED:
        raise HTTPException(status_code=404, detail="Нет такой страницы")
    context = _dashboard_context(request)
    if _v2_screen(request) == "character" and not _stale_now():
        # Страница «Персонаж», открытая до 0.3.0g: кнопка приглашения была там.
        # Молча ничего не сделать нельзя – отправляем на «Настройки».
        return HTMLResponse("", status_code=200, headers={"HX-Redirect": "/settings"})
    if _v2_screen(request) != "settings" or _stale_now():
        return _render_dashboard_or_stale(request, "_status_fragment.html", context)
    player = _logged_player()
    token, error, left = web_auth.invite_from(player)
    context["invite"] = {"link": _join_url(request, token) if token else "", "error": error or "",
                         "left": left, "limit": web_auth.INVITES_PER_PLAYER,
                         "unlimited": player == OWNER_ID}
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


def _players_action(request: Request, action):
    """Действие владельца на экране «Игроки»: выполнить и перерисовать экран.
    Как и приглашение – только если ответ точно покажет результат."""
    _owner_only()
    context = _dashboard_context(request)
    if _v2_screen(request) != "players" or _stale_now():
        return _render_dashboard_or_stale(request, "_status_fragment.html", context)
    context["players_notice"] = action()
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/players/disable", response_class=HTMLResponse)
async def web_players_disable(request: Request, player_id: str = Form("")):
    """Закрыть игроку доступ (сейв цел, устройства выходят)."""
    def action() -> dict:
        error = web_auth.set_player_disabled(player_id, True)
        return {"error": error or "", "text": "" if error else "Доступ закрыт."}
    return _players_action(request, action)


@app.post("/web/players/enable", response_class=HTMLResponse)
async def web_players_enable(request: Request, player_id: str = Form("")):
    """Вернуть игроку доступ."""
    def action() -> dict:
        error = web_auth.set_player_disabled(player_id, False)
        return {"error": error or "", "text": "" if error else "Доступ возвращён."}
    return _players_action(request, action)


@app.post("/web/players/pin_link", response_class=HTMLResponse)
async def web_players_pin_link(request: Request, player_id: str = Form("")):
    """Ссылка для нового кода игроку (забыл код). Прежние устройства выйдут,
    когда игрок задаст по ней новый код."""
    def action() -> dict:
        token, error = web_auth.pin_link_for(player_id)
        return {"error": error or "", "text": "" if error else "Ссылка для нового кода – передай её игроку:",
                "link": _join_url(request, token) if token else ""}
    return _players_action(request, action)


@app.post("/save/{slot}")
async def switch_save(slot: str):
    """Переключить сейв владельца: `main` — основной, `new` — игра с нуля.

    Только ставит (или снимает) cookie и возвращает на главный экран; сам сейв
    «с нуля» создаётся при первом обращении к нему. Адрес называет нужный сейв,
    а не «другой» — повторный запрос ничего не меняет. POST, а не GET: ссылку
    браузер может загрузить заранее сам, и сейв переключился бы без нажатия.
    """
    if slot not in ("main", "new"):
        raise HTTPException(status_code=404, detail="Нет такого сейва")
    response = RedirectResponse("/", status_code=303)
    if slot == "new":
        response.set_cookie(_SAVE_COOKIE, OWNER_SECOND_SAVE_ID, max_age=365 * 24 * 3600,
                            httponly=True, samesite="lax", path="/")
    else:
        response.delete_cookie(_SAVE_COOKIE, path="/")
    return response


@app.get("/v2")
async def legacy_v2_home():
    """Прежний адрес нового интерфейса → `/`."""
    return RedirectResponse("/", status_code=302)


@app.get("/v2/{screen}")
async def legacy_v2_screen(screen: str):
    """Прежний адрес экрана (`/bank`) → `/bank`. Неизвестный экран — 404."""
    if screen not in _V2_SCREENS or screen == "home":
        raise HTTPException(status_code=404, detail="Нет такого экрана")
    return RedirectResponse(_v2_path(screen), status_code=302)


@app.get("/healthz")
async def healthz():
    """Health-check для smoke и future load balancer / monitoring."""
    return JSONResponse({
        "status": "ok",
        "state_loaded": game.state is not None,
        "version": VERSION,
    })


@app.get("/classic", response_class=HTMLResponse)
async def dashboard(request: Request, sort: str = 'default'):
    """Старый интерфейс (до 0.2.7z жил на `/`) — лёгкий shell, мгновенный рендер
    (4.48.5.5 / async-reload).

    **Раньше** GET / синхронно блокировался на `try_reload_state()` (2-5 Sheets
    round-trip'ов, особенно на смене дня → persist), и страница «зависала» с
    пустым экраном + нативный браузерный индикатор. Свой overlay-спиннер жил на
    *выгружаемой* странице и не анимировался во время навигации.

    **Теперь** GET / НЕ ходит в Sheets и НЕ делает мутаций (никакого rollover /
    finalize / persist). Рендерит shell из in-memory `game.state` со скелетоном
    в `#status-bar` + overlay-спиннером, затем страница сама дёргает `GET /reload`
    (HTMX `hx-trigger="load"`), который делает тяжёлый sync и swap'ает свежий
    fragment. Спиннер — настоящий, анимированный, с серверным текстом.

    `pending_rollover` — чистая in-memory сверка `date_last_enter` с сегодняшней
    датой (БЕЗ Sheets, БЕЗ side-effect — сам rollover делает уже `/reload`).
    Сервер — источник правды для текста спиннера («новый день» vs «синхронизация»).

    `sort` (4.48.6) — пробрасывается в `/reload?sort=` чтобы inventory sort
    выживал F5.
    """
    state = game.state
    if state is None:
        raise RuntimeError("game.state не инициализирован – должен быть вызван init_game_state() в lifespan.")
    # pending_rollover до построения контекста — defer_sync не трогает дату, но
    # сверка идёт с текущим in-memory date_last_enter (источник правды — сервер).
    pending_rollover = bool(state.date_last_enter) and \
        str(datetime.now().date()) != str(state.date_last_enter)
    # Полный контент из памяти (read-only), без Sheets / rollover / persist.
    context = _dashboard_context(request, inventory_sort=sort, defer_sync=True)
    context["auto_reload"] = True
    context["pending_rollover"] = pending_rollover
    context["inventory_sort"] = sort
    return _render_dashboard_or_stale(request, "dashboard.html", context)


@app.get("/reload", response_class=HTMLResponse)
async def reload_fragment(request: Request, sort: str = 'default', soft: bool = False):
    """Async-reload endpoint (4.48.5.5). Вызывается через HTMX `hx-trigger="load"`
    сразу после мгновенного рендера GET /.

    Делает то, что раньше блокировало GET /: `try_reload_state()` (Sheets load +
    max-merge + day rollover detect/persist + snapshot) → строит полный context
    через `_dashboard_context` (energy regen / level-up / finalizers) → возвращает
    `_status_fragment.html` для swap в `#status-bar`.

    `try_reload_state` silent-fail на сетевой ошибке (рендерит из cached RAM +
    badge через last_reload), поэтому endpoint всегда отдаёт валидный fragment —
    скелетон в `#status-bar` гарантированно заменяется.
    """
    # `soft=1` (новый интерфейс, возврат «Назад» из bfcache): синхронизация была
    # только что — не ходим в Sheets повторно, отдаём то же, что GET /status.
    if not (soft and game.state is not None and _v2_sync_is_fresh(game.state)):
        try_reload_state()
    context = _dashboard_context(request, inventory_sort=sort)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.get("/status", response_class=HTMLResponse)
async def status_fragment(request: Request):
    """HTML-фрагмент для HTMX-полинга (каждые 60 сек). Тот же контент, без
    обёртки с <html>, чтобы HTMX мог подставить через innerHTML.

    НЕ зовёт `try_reload_state()` — рендерит из памяти. Это сохраняет дешёвый
    polling: 1 заход в Sheets на F5, 0 заходов на каждый автообновление (4.54.0).
    """
    context = _dashboard_context(request)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


# ----------------------------------------------------------------------------
# Steps input — задача 4.48.2.
#
# Два endpoint'а с общим helper `_apply_new_steps()`:
#  - POST /api/steps (JSON) — для curl / iPhone Shortcut / любого не-HTMX клиента.
#  - POST /web/steps (form-data → HTML fragment) — для HTMX-формы на dashboard.
# ----------------------------------------------------------------------------


class StepsRequest(BaseModel):
    """Body для POST /api/steps."""
    steps: int = Field(..., ge=0, description="Абсолютное значение шагов за сегодня (с браслета).")
    ts: Optional[float] = Field(default=None, description="Unix timestamp в СЕКУНДАХ; default = server now. Должен приходиться на сегодняшний день сервера и не быть в будущем.")
    source: str = Field(default="web", description="manual / web / auto / etc.")

    @field_validator("ts")
    @classmethod
    def _ts_today(cls, v: Optional[float]) -> Optional[float]:
        """6.9 (0.2.8): `ts` пишется в append-only steps_log как есть.
        Время в миллисекундах (типичная ошибка ярлыка iPhone: ts × 1000) или
        чужой день раньше отравляли журнал. Принимаем только время сегодняшнего
        дня сервера (запись ляжет в ту же «корзину», что и `state.steps.today`)
        и не больше 5 минут в будущее (запас на расхождение часов)."""
        if v is None:
            return v
        now = datetime.now().timestamp()
        if not (v == v) or v > now + 300:            # NaN или будущее
            raise ValueError("ts в будущем или некорректен – нужен Unix timestamp в секундах")
        try:
            day = datetime.fromtimestamp(v).date()
        except (ValueError, OSError, OverflowError):
            raise ValueError("ts вне допустимого диапазона – нужен Unix timestamp в секундах")
        if day != datetime.fromtimestamp(now).date():
            raise ValueError("ts должен приходиться на сегодняшний день")
        return v


@app.post("/api/steps")
async def api_steps(payload: StepsRequest):
    """JSON endpoint для ввода шагов. Применяет max-merge, пишет в steps_log.

    Возвращает 200 + {ok, applied, steps_today, steps_can_use, logged} при
    успехе или валидационном ignore (steps <= today). Возвращает 503 при
    Sheets-ошибке. Возвращает 422 от Pydantic при невалидном теле.
    """
    result = _apply_new_steps(payload.steps, source=payload.source, ts=payload.ts)

    if result.applied:
        return JSONResponse({
            "ok": True,
            "applied": True,
            "steps_today": result.steps_today,
            "steps_can_use": result.steps_can_use,
            "logged": result.logged,
        })

    # not applied → STALE при смене дня (6.2), валидация (steps <= today или
    # прирост больше MAX_STEPS_PER_UPDATE — 6.10), либо Sheets fail.
    if result.error == STALE_MARKER:
        return JSONResponse(
            {"ok": False, "applied": False,
             "error": "Состояние обновлено с другого устройства – повтори запрос."},
            status_code=409,
        )
    if result.error and "Sheets unavailable" in result.error:
        return JSONResponse(
            {"ok": False, "applied": False, "error": result.error},
            status_code=503,
        )
    # Иначе — валидация (например, value <= today).
    return JSONResponse(
        {
            "ok": False,
            "applied": False,
            "steps_today": result.steps_today,
            "error": result.error,
        },
        status_code=422,
    )


@app.post("/web/steps", response_class=HTMLResponse)
async def web_steps(request: Request, steps: int = Form(...)):
    """Form-data endpoint для HTMX-формы на dashboard. Возвращает обновлённый
    `_status_fragment.html`. При ошибке — фрагмент с сообщением и открытой
    формой; при успехе — фрагмент с закрытой формой и обновлёнными числами.
    """
    result = _apply_new_steps(steps, source="web")
    if result.error == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(
        request,
        steps_error=result.error if not result.applied else None,
        steps_form_open=not result.applied,
    )
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


# ----------------------------------------------------------------------------
# Work — задача 4.48.5.
#
# Четыре endpoint'а с общим helper `_validate_and_apply_work()`:
#  - POST /web/work/start (Form: work_type, hours) → HTML fragment.
#  - POST /web/work/add_hours (Form: hours) → HTML fragment, work_type из state.
#  - POST /api/work/start (JSON) — для curl / future iPhone Shortcut.
#  - POST /api/work/add_hours (JSON) — то же, но через JSON.
#
# Финализация смены (зачисление зарплаты, очистка state.work) делается в
# `_dashboard_context()` через `work_check_done(state)` — каждый GET / POST
# проверит state.work.end и закроет смену, если время вышло.
# ----------------------------------------------------------------------------


class WorkStartRequest(BaseModel):
    """Body для POST /api/work/start."""
    work_type: str = Field(..., description="Ключ вакансии: watchman / factory / courier_foot / forwarder.")
    hours: int = Field(..., ge=1, le=WORK_MAX_HOURS, description=f"Кол-во рабочих часов (1-{WORK_MAX_HOURS}).")
    extra_hours: Optional[int] = Field(None, ge=0, le=1, description="Сколько из этих часов – «остаточный», по цене одного часа (0.3.0q). Без поля сервер решает сам.")


class WorkAddHoursRequest(BaseModel):
    """Body для POST /api/work/add_hours."""
    hours: int = Field(..., ge=1, le=WORK_MAX_HOURS, description=f"Сколько часов добавить (1-{WORK_MAX_HOURS}).")
    extra_hours: Optional[int] = Field(None, ge=0, le=1, description="Сколько из этих часов – «остаточный», по цене одного часа (0.3.0q). Без поля сервер решает сам.")


def _work_state_snapshot(state) -> dict:
    """Минимальный snapshot state.work для JSON-ответа."""
    return {
        "active": state.work.active,
        "work_type": state.work.work_type,
        "hours": state.work.hours,
        "salary": state.work.salary,
        "start_ts": state.work.start.timestamp() if state.work.start else None,
        "end_ts": state.work.end.timestamp() if state.work.end else None,
    }


@app.post("/web/work/start", response_class=HTMLResponse)
async def web_work_start(request: Request,
                         work_type: str = Form(...),
                         hours: str = Form(...)):
    """Form-data старт смены. Возвращает обновлённый `_status_fragment.html`.

    Если уже работаешь — игнорируем (нельзя сменить вакансию посреди смены,
    как в CLI). Если ресурсов не хватает — фрагмент с work_error.
    """
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")

    if state.work.active:
        # Стартовать новую смену поверх активной нельзя — UI должен был
        # показать форму "+часы", но кто-то всё равно дёрнул POST /start.
        context = _dashboard_context(
            request,
            work_error="Уже работаешь – заверши смену или используй форму 'Добавить часы'.",
        )
    else:
        parsed = _parse_work_hours(hours)
        err = (_validate_and_apply_work(state, work_type, parsed[0], parsed[1])
               if parsed else "Часы должны быть числом.")
        # 4.54.6 — STALE → специальный fragment с auto-reload.
        if err == STALE_MARKER:
            return _stale_response()
        context = _dashboard_context(request, work_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/work/add_hours", response_class=HTMLResponse)
async def web_work_add_hours(request: Request, hours: str = Form(...)):
    """Form-data добавление часов к активной смене. Берёт work_type из state."""
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")

    if not state.work.active or not state.work.work_type:
        context = _dashboard_context(
            request,
            work_error="Сейчас не работаешь – выбери вакансию.",
        )
    else:
        parsed = _parse_work_hours(hours)
        err = (_validate_and_apply_work(state, state.work.work_type, parsed[0], parsed[1])
               if parsed else "Часы должны быть числом.")
        if err == STALE_MARKER:
            return _stale_response()
        context = _dashboard_context(request, work_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/api/work/start")
async def api_work_start(payload: WorkStartRequest):
    """JSON старт смены. Возвращает 200+work snapshot или 422 с error."""
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)

    # work_check_done вызывается ТОЛЬКО в _dashboard_context (не в API).
    # JSON-клиент явно вызывает start — авто-финализация ему не нужна.
    if state.work.active:
        return JSONResponse(
            {"ok": False, "error": "Already working – нельзя сменить вакансию посреди смены.",
             "work": _work_state_snapshot(state)},
            status_code=409,
        )

    err = _validate_and_apply_work(state, payload.work_type, payload.hours, payload.extra_hours)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({"ok": True, "work": _work_state_snapshot(state)})


@app.post("/api/work/add_hours")
async def api_work_add_hours(payload: WorkAddHoursRequest):
    """JSON добавление часов к активной смене."""
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)

    if not state.work.active or not state.work.work_type:
        return JSONResponse(
            {"ok": False, "error": "Not working – нет активной смены."},
            status_code=409,
        )

    err = _validate_and_apply_work(state, state.work.work_type, payload.hours, payload.extra_hours)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({"ok": True, "work": _work_state_snapshot(state)})


# ----------------------------------------------------------------------------
# Skill allocation — задача 4.48.8.
#
# 2 endpoint'а: POST /web/level/allocate (Form → HTML fragment) и
# POST /api/level/allocate (JSON). Подтверждение делается на клиенте
# через `hx-confirm` HTMX-атрибут (нативный browser confirm) — игрок
# подтверждает каждый клик прежде чем уходит запрос на сервер.
# ----------------------------------------------------------------------------


class SkillAllocateRequest(BaseModel):
    """Body для POST /api/level/allocate."""
    skill: str = Field(..., description="stamina / energy_max / speed / energy_regen / luck")


def _char_level_snapshot(state) -> dict:
    """Минимальный snapshot char_level для JSON-ответа."""
    cl = state.char_level
    return {
        "level": cl.level,
        "up_skills": cl.up_skills,
        "skill_stamina": cl.skill_stamina,
        "skill_energy_max": cl.skill_energy_max,
        "skill_speed": cl.skill_speed,
        "skill_energy_regen": cl.skill_energy_regen,  # 0.2.4i (task 4.21)
        "skill_luck": cl.skill_luck,
    }


@app.post("/web/level/allocate", response_class=HTMLResponse)
async def web_level_allocate(request: Request, skill: str = Form(...)):
    """Form-data распределение +1 очка на выбранный навык."""
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")

    err = _validate_and_apply_skill_allocation(state, skill)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, skill_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/api/level/allocate")
async def api_level_allocate(payload: SkillAllocateRequest):
    """JSON распределение +1 очка."""
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)

    err = _validate_and_apply_skill_allocation(state, payload.skill)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({"ok": True, "char_level": _char_level_snapshot(state)})


# ----------------------------------------------------------------------------
# Gym skill training — задача 4.48.4 (0.2.1e).
#
# 2 endpoint'а: POST /web/gym/start (Form → HTML fragment) и
# POST /api/gym/start (JSON через GymStartRequest). Подтверждение на клиенте
# через `hx-confirm` HTMX-атрибут — игрок подтверждает старт прежде чем
# уходит запрос. Auto-finalize тренировки делает skill_training_check_done
# в _dashboard_context.
# ----------------------------------------------------------------------------


class GymStartRequest(BaseModel):
    """Body для POST /api/gym/start."""
    skill_name: str = Field(..., description="stamina / speed_skill / luck_skill / move_optimization_* / neatness_in_using_things")


def _training_snapshot(state) -> dict:
    """Минимальный snapshot state.training для JSON-ответа."""
    t = state.training
    return {
        "active": t.active,
        "skill_name": t.skill_name,
        "time_end_ts": t.time_end.timestamp() if t.time_end else None,
        "timestamp": t.timestamp,
    }


@app.post("/web/gym/start", response_class=HTMLResponse)
async def web_gym_start(request: Request, skill_name: str = Form(...)):
    """Form-data старт тренировки навыка. Возвращает обновлённый
    `_status_fragment.html`."""
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")

    err = _validate_and_apply_training(state, skill_name)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, gym_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/api/gym/start")
async def api_gym_start(payload: GymStartRequest):
    """JSON старт тренировки навыка."""
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)

    if state.training.active:
        return JSONResponse(
            {"ok": False, "error": "Training already active.",
             "training": _training_snapshot(state)},
            status_code=409,
        )

    err = _validate_and_apply_training(state, payload.skill_name)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({"ok": True, "training": _training_snapshot(state)})


# ============================================================================
# 4.48.3 — Web: Adventure (старт прогулки + auto-finalize + drop notification)
#
# Дизайн (зафиксировано 19.05.2026):
# - 7 прогулок с прогрессивной разблокировкой (3 прохождения предыдущего тира)
# - Locked = greyed-out карточки с progress hint
# - Drop probabilities через drop.compute_grade_probabilities (учитывает luck)
# - Drop notification: «🎁 Находка» banner — runtime-only state.last_adventure_drop,
#   set в _finalize_adventure_with_drop_capture (через delta inventory/pending),
#   cleared на следующем успешном mutation (steps/work/gym/drop/skill_alloc).
#   Banner переживает F5, исчезает после первого клика игрока.
# - Auto-finalize: _finalize_adventure_with_drop_capture(state) в _dashboard_context
#   (рядом с work_check_done / skill_training_check_done).
# - One adventure at a time (как Work/Gym, гарантируется state.adventure.active flag).
# ============================================================================


# Human-friendly labels для UI. Порядок = порядок отображения в section.
_ADVENTURE_DISPLAY: tuple[tuple[str, str], ...] = (
    ('walk_easy',   'Прогулка вокруг озера'),
    ('walk_normal', 'Прогулка по району'),
    ('walk_hard',   'Прогулка в лес'),
    ('walk_15k',    'Прогулка 15к шагов'),
    ('walk_20k',    'Прогулка 20к шагов'),
    ('walk_25k',    'Прогулка 25к шагов'),
    ('walk_30k',    'Прогулка 30к шагов'),
)

# Unlock prerequisites переехали в adventure_data (4.34 — единый источник для
# CLI + web): ADVENTURE_PREREQ + ADVENTURE_UNLOCK_THRESHOLD + ADVENTURE_RU_LABELS.

# Human-readable labels для drop probability display. Полные формы вместо
# одиночных букв — игроку понятнее «B-Grade [29%]» чем «B [29%]». Consistent
# с CLI _format_reward output. Для S+ используется «S+ Grade» с пробелом
# (визуально лучше чем «S+-Grade» c двойным дашем).
_GRADE_LABELS: dict[str, str] = {
    'c-grade':  'C-Grade',
    'b-grade':  'B-Grade',
    'a-grade':  'A-Grade',
    's-grade':  'S-Grade',
    's+grade':  'S+ Grade',
}

# 22.05.2026 — Short grade labels для mobile-friendly UI секций (Equipment,
# Inventory rows) где места мало. Полные «S+ Grade» переносятся на новую
# строку на iPhone screens. Используется через Jinja global `grade_short`.
_GRADE_SHORT: dict[str, str] = {
    'c-grade':  'C',
    'b-grade':  'B',
    'a-grade':  'A',
    's-grade':  'S',
    's+grade':  'S+',
}


def grade_short(grade: Optional[str]) -> str:
    """Jinja helper: 's+grade' → 'S+', 'c-grade' → 'C'. Fallback на upper()."""
    if not grade:
        return '?'
    return _GRADE_SHORT.get(grade, grade.upper())


# 22.05.2026 — Register grade_short как Jinja global (после function definition).
templates.env.globals["grade_short"] = grade_short


class AdventureStartRequest(BaseModel):
    """Body для POST /api/adventure/start."""
    adv_name: str = Field(..., description="walk_easy / walk_normal / ... / walk_30k")


def _adventure_snapshot(state) -> dict:
    """Минимальный snapshot state.adventure для JSON-ответа."""
    a = state.adventure
    return {
        "active": a.active,
        "name": a.name,
        "start_ts": a.start_ts,
        "end_ts": a.end_ts,
    }


def _build_adventure_view(state) -> dict:
    """Pre-compute UI данные для Adventure-секции.

    Returns dict:
    - `active`: bool — активна ли прогулка сейчас (если да — меню стартов скрыто)
    - `active_name`: str | None — для inline summary в details summary
    - `adventures`: list[dict] — 7 элементов, каждый:
        - name (key), label (human), locked (bool), unlock_hint (str|None),
        - cost: {steps, energy, time_minutes}, can_afford (bool), missing dict,
        - probabilities: list[(grade_label, percent_str)] — для отображения %
    """
    from adventure import Adventure
    from adventure_data import adventure_data_table
    from drop import compute_grade_probabilities_with_pity

    is_active = state.adventure.active
    active_name = state.adventure.name if is_active else None

    adv_helper = Adventure(adventure_data_table, state)

    # 4.34 — единый источник цепочки разблокировки + порога.
    from adventure_data import (
        ADVENTURE_PREREQ, ADVENTURE_RU_LABELS, unlock_need,
    )
    from triumphs import _format_progress_bar

    items: list[dict] = []
    first_locked_shown = False  # прогресс-бар только у первой запертой (4.34)
    for name, label in _ADVENTURE_DISPLAY:
        # Locked check.
        locked = False
        unlock_hint = None
        unlock_bar = None
        prereq_key = ADVENTURE_PREREQ.get(name)
        if prereq_key is not None:
            current_count = state.adventure.counters.get(prereq_key, 0)
            need = unlock_need(prereq_key)              # 0.2.9c: свой порог у прогулки
            if current_count < need:
                locked = True
                cur = min(current_count, need)
                if not first_locked_shown:
                    # Первая запертая (реально прокачиваемая) — глиф-бар + прогресс.
                    unlock_bar = _format_progress_bar(cur, need, width=need)
                    pct = round(cur / need * 100)
                    unlock_hint = (f'{cur}/{need} ({pct}%) прохождений '
                                   f'«{ADVENTURE_RU_LABELS[prereq_key]}»')
                    first_locked_shown = True
                else:
                    unlock_hint = 'заблокировано'

        # Cost (адаптированный под move_opt + energy_opt skills).
        adv_data = next(
            (adv['data'] for adv in adv_helper.adventures.values() if adv['name'] == name),
            None,
        )
        if adv_data is None:
            # На случай отсутствия в adv_helper — skip.
            continue
        base_steps = adv_data['steps']
        base_energy = adv_data['energy']
        # Time — финальная длительность с учётом speed_skill bonus.
        from skill_bonus import speed_skill_equipment_and_level_bonus
        final_time_min = speed_skill_equipment_and_level_bonus(adv_data['time'], state)

        can_afford = (
            state.steps.can_use >= base_steps
            and state.energy >= base_energy
        )
        missing = {
            'steps': max(0, base_steps - state.steps.can_use),
            'energy': max(0, base_energy - state.energy),
        }

        # Drop probabilities (учитывает current luck + pity-счётчик, 4.19).
        # Формат: list[(grade_label_human, percent_str)] для template.
        # Skip 'nothing' и грейды с p<0.0001 — чтобы не показывать «C-Grade 0.00%».
        # Labels — полные формы «X-Grade» / «S+ Grade» (consistent с CLI).
        probs = compute_grade_probabilities_with_pity(name, state)
        prob_pairs: list[tuple[str, str]] = []
        for grade, p in probs.items():
            if grade == 'nothing' or p < 0.0001:
                continue
            label_human = _GRADE_LABELS.get(grade, grade.upper())
            prob_pairs.append((label_human, f'{p * 100:.2f}%'))
        # 0.3.0k — у прогулок с мусором заход без экипировки даёт вещь на продажу.
        from drop import junk_gives
        junk_pct = f"{float(probs.get('nothing', 0.0)) * 100:.2f}%" if junk_gives(name) else None

        items.append({
            'name': name,
            'label': label,
            'locked': locked,
            'unlock_hint': unlock_hint,
            'unlock_bar': unlock_bar,
            'cost_steps': base_steps,
            'cost_energy': base_energy,
            'cost_time_min': final_time_min,
            'can_afford': can_afford,
            'missing': missing,
            'probabilities': prob_pairs,
            'junk_pct': junk_pct,
        })

    # 0.3.0o – находка ждёт: старт закрыт (кнопки заменяет причина); инвентарь
    # полон, находки нет: идти можно, над кнопкой – предупреждение.
    from adventure_data import (ADVENTURE_BLOCKED_BY_FIND_TEXT, ADVENTURE_FULL_INVENTORY_SHORT,
                                ADVENTURE_FULL_INVENTORY_TEXT, adventure_blocked_by_find)
    from bonus import inventory_full
    blocked = adventure_blocked_by_find(state)
    return {
        'active': is_active,
        'active_name': active_name,
        'adventures': items,
        'blocked': blocked,
        'blocked_text': ADVENTURE_BLOCKED_BY_FIND_TEXT if blocked else '',
        'full_warning': ADVENTURE_FULL_INVENTORY_TEXT if (not blocked and inventory_full(state)) else '',
        'full_warning_short': ADVENTURE_FULL_INVENTORY_SHORT if (not blocked and inventory_full(state)) else '',
    }


def _finalize_adventure_with_drop_capture(state) -> None:
    """Wrapper вокруг Adventure.adventure_check_done с atomic save + STALE rollback.

    4.48.5.1 (0.2.5a): atomic save-first pattern. Tentative mutate inventory /
    pending_drop / counters / money (forced sale) → save_characteristic → если
    STALE → rollback всех мутаций (claim отменён, fresh reload подтянет state).

    4.48.5.1.1 (26.05.2026): `adventure_check_done` больше НЕ логирует внутри
    себя — события (`drop*` / `adventure_done`) копятся в `deferred` буфер и
    логируются (через `log_event` → triumph `register_event`) ТОЛЬКО после OK
    commit. При STALE rollback'е буфер выбрасывается → нет phantom-записей в
    history и нет phantom triumph-инкремента (искажали бы backfill, 4.6.1 / 4.62).
    Цена: triumph-инкремент персистится в следующий save (RAM-lag, как level-up).

    Если active=False с самого начала — no-op (не сбрасывает существующий
    notification — чтобы banner переживал F5 после finalize'а).
    """
    if not state.adventure.active:
        return
    end_ts = state.adventure.end_ts
    if end_ts is None or end_ts > datetime.now().timestamp():
        return  # ещё не время

    # 4.48.5.1: snapshot для rollback.
    snap_inventory = list(state.inventory)  # shallow copy refs
    snap_pending = state.pending_drop
    snap_adv = (state.adventure.active, state.adventure.name, state.adventure.end_ts)
    snap_counters = dict(state.adventure.counters)
    # 6.31 — pity мутирует item_collect (дроп → 0, пустой заход → +1). Без
    # отката на STALE накопленный pity сгорал (или +1 задваивался при
    # повторной финализации).
    snap_pity = dict(state.adventure.pity)
    snap_money = state.money  # forced sale при full inventory + pending
    snap_drop = state.last_adventure_drop

    # Capture pre-state для drop capture.
    inv_len_before = len(state.inventory)
    pending_before = state.pending_drop

    # Делегируем существующему helper'у (мутирует state). 4.48.5.1.1 — события
    # копятся в `deferred`, логируются ниже только после OK commit.
    from adventure import Adventure
    deferred: list = []
    Adventure.adventure_check_done(self=None, state=state, deferred_events=deferred)

    # Capture what dropped (tentative — для banner).
    if len(state.inventory) > inv_len_before:
        state.last_adventure_drop = state.inventory[-1]
    elif state.pending_drop is not None and pending_before is None:
        state.last_adventure_drop = state.pending_drop

    # Commit в Sheets.
    from persistence import save_characteristic
    status = save_characteristic()
    if status == "STALE":
        # Rollback всех мутаций — adventure result не подтверждён.
        state.inventory = snap_inventory
        state.pending_drop = snap_pending
        state.adventure.active, state.adventure.name, state.adventure.end_ts = snap_adv
        state.adventure.counters = snap_counters
        state.adventure.pity = snap_pity
        state.money = snap_money
        state.last_adventure_drop = snap_drop
        state.finalize_stale = True
        # deferred события НЕ логируем — claim откатан (нет phantom в history
        # + нет triumph-инкремента).
        print('[adventure finalize] STALE – drop откатан, fresh reload подтянет state.')
    else:
        # OK commit — теперь безопасно логировать (history + triumph register_event).
        from history import log_event
        for event_type, payload in deferred:
            log_event(event_type, **payload)
        # 4.48.12.1 — web-уведомление «приключение пройдено» с ИТОГОМ дропа
        # прямо в баннере (бывший отдельный «🎁 Из приключения выпало» баннер
        # объединён сюда). Источник правды — deferred-события item_collect:
        # drop / drop_pending / drop_force_sold (их payload содержит все поля
        # находки). Отсутствие любого из них = «находок нет». `drop_ref` —
        # ссылка на dict предмета в инвентаре, нужна для кнопок Надеть/Продать;
        # ставится только когда находка реально легла в инвентарь (для pending /
        # force-sold кнопок нет — предмет не в инвентаре). session_events не
        # сериализуются (runtime-only), поэтому хранить object-ref безопасно.
        # snap_adv[1] = имя приключения до финализации.
        _disposition = {'drop': 'inventory', 'drop_pending': 'pending',
                        'drop_force_sold': 'sold'}
        drop_summary = None
        drop_ref = None
        for event_type, payload in deferred:
            if event_type in _disposition:
                drop_summary = {
                    'disposition': _disposition[event_type],
                    'item_type': payload.get('item_type'),
                    'grade': payload.get('grade'),
                    'characteristic': payload.get('characteristic'),
                    'bonus': payload.get('bonus'),
                    'quality': payload.get('quality'),
                    'price': payload.get('price'),
                }
                if event_type == 'drop':
                    # last_adventure_drop уже = state.inventory[-1] (выставлено выше).
                    drop_ref = state.last_adventure_drop
                break
        # 0.3.0k — мусор за заход без экипировки (уже продан, деньги начислены).
        junk_summary = None
        for event_type, payload in deferred:
            if event_type == 'junk_sold':
                junk_summary = {'name': payload.get('name'), 'price': payload.get('price')}
                break
        state.push_session_event('adventure_done', name=snap_adv[1],
                                 drop=drop_summary, drop_ref=drop_ref, junk=junk_summary)


def _validate_and_apply_adventure(state, adv_name: str) -> Optional[str]:
    """Валидирует adv_name (включая unlock), стартует через Adventure._enter_adventure
    + decrease_durability. На успехе persist. Возвращает текст ошибки или None.

    Используется двумя endpoint'ами (web/api start)."""
    if state.adventure.active:
        return 'Приключение уже идёт – дождись завершения текущего.'
    # 0.3.0o – пока находка ждёт решения, новую прогулку не начать (правило
    # одно на все интерфейсы – `adventure_data.adventure_blocked_by_find`).
    from adventure_data import ADVENTURE_BLOCKED_BY_FIND_TEXT, adventure_blocked_by_find
    if adventure_blocked_by_find(state):
        return ADVENTURE_BLOCKED_BY_FIND_TEXT
    # Validate adv_name.
    valid_names = {name for name, _ in _ADVENTURE_DISPLAY}
    if adv_name not in valid_names:
        return f'Неизвестное приключение: {adv_name}'
    # Check unlock (4.34 — единый источник: adventure_data).
    from adventure_data import (
        ADVENTURE_PREREQ, ADVENTURE_RU_LABELS, unlock_need,
    )
    prereq_key = ADVENTURE_PREREQ.get(adv_name)
    if prereq_key is not None:
        current_count = state.adventure.counters.get(prereq_key, 0)
        need = unlock_need(prereq_key)                  # 0.2.9c: свой порог у прогулки
        if current_count < need:
            remaining = need - current_count
            word = _ru_plural(remaining, "прохождение", "прохождения", "прохождений")
            return (f'Заблокировано: нужно ещё {remaining} {word} '
                    f'«{ADVENTURE_RU_LABELS[prereq_key]}»')

    # Compute cost via adventure helper (учитывает move_opt + energy_opt skills).
    from adventure import Adventure
    from adventure_data import adventure_data_table
    adv_helper = Adventure(adventure_data_table, state)
    adv_data = next(
        (adv['data'] for adv in adv_helper.adventures.values() if adv['name'] == adv_name),
        None,
    )
    if adv_data is None:
        return f'Ошибка получения данных приключения: {adv_name}'

    # Pre-flight resources check.
    if state.steps.can_use < adv_data['steps'] or state.energy < adv_data['energy']:
        return (f'Не хватает ресурсов: нужно {adv_data["steps"]} 🏃 + '
                f'{adv_data["energy"]} 🔋 (есть {state.steps.can_use} 🏃 + {state.energy} 🔋).')

    # Final time с учётом speed_skill bonus.
    from skill_bonus import speed_skill_equipment_and_level_bonus
    final_time_min = speed_skill_equipment_and_level_bonus(adv_data['time'], state)

    # Spend + start (через actions.try_spend + actions.start_adventure).
    from actions import try_spend, start_adventure as actions_start_adventure
    if not try_spend(state, steps=adv_data['steps'], energy=adv_data['energy']):
        return 'Не удалось списать ресурсы (race condition?)'
    now_ts = datetime.now().timestamp()
    actions_start_adventure(
        state,
        name=adv_name,
        start_ts=now_ts,
        end_ts=now_ts + (final_time_min * 60),
    )

    # Износ экипировки — как в CLI Adventure._enter_adventure.
    from inventory import Wear_Equipped_Items
    Wear_Equipped_Items(state).decrease_durability(adv_data['steps'])

    # log_event как в CLI.
    from history import log_event
    log_event('adventure_start', name=adv_name,
              cost_steps=adv_data['steps'], cost_energy=adv_data['energy'],
              duration_minutes=final_time_min)

    stale = _persist_and_handle_stale(endpoint='adventure_start')
    if stale:
        return STALE_MARKER
    return None


@app.post("/web/adventure/start", response_class=HTMLResponse)
async def web_adventure_start(request: Request, adv_name: str = Form(...)):
    """Form-data старт приключения. Возвращает обновлённый _status_fragment.html."""
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")

    err = _validate_and_apply_adventure(state, adv_name)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, adventure_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/api/adventure/start")
async def api_adventure_start(payload: AdventureStartRequest):
    """JSON старт приключения."""
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)

    if state.adventure.active:
        return JSONResponse(
            {"ok": False, "error": "Adventure already active.",
             "adventure": _adventure_snapshot(state)},
            status_code=409,
        )

    err = _validate_and_apply_adventure(state, payload.adv_name)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({"ok": True, "adventure": _adventure_snapshot(state)})


# ============================================================================
# 4.48.6 — Web: Inventory + Equipment (mutations: sell / wear / unwear)
#
# Дизайн (зафиксировано 19.05.2026):
# - Inline always-visible кнопки на каждой строке (pattern из 4.50.2 sell-existing).
# - Sort dropdown в Inventory секции — server-side reorder через `<select>` form.
#   Hidden `sort` input в mutation-формах preserves выбор через HTMX swap.
# - Ring item: explicit 2 кнопки «На палец 1» / «На палец 2» (не auto-pick).
# - Non-ring при занятом слоте: auto-swap (`hx-confirm` показывает what replaces).
# - Unwear блокируется если `inventory_full` (capacity check) — кнопка disabled.
# - Trader skill (4.28) применяется к sell price preview.
# - Pure helpers `_sell_item_at_index` / `_equip_from_inventory` / `_unequip` —
#   уже существуют в inventory.py / equipment.py (с 4.50 и ранее).
# ============================================================================


# Inventory sort options для UI dropdown. Default = match CLI `_sort_inventory`
# (item_type, characteristic, -bonus). Остальные — для гибкости.
_INVENTORY_SORT_OPTIONS: tuple[tuple[str, str], ...] = (
    ('default', 'По типу'),
    ('grade',   'По grade (S+ → C)'),
    ('price',   'По цене (дорогие первыми)'),
    ('bonus',   'По бонусу'),
)
_VALID_SORT_KEYS: frozenset[str] = frozenset(k for k, _ in _INVENTORY_SORT_OPTIONS)

# Grade order для sort by grade (s+ → s → a → b → c).
_GRADE_ORDER: dict[str, int] = {
    's+grade': 0,
    's-grade': 1,
    'a-grade': 2,
    'b-grade': 3,
    'c-grade': 4,
}

# item_type → list of valid slot_attr (для wear validation).
_ITEM_TYPE_TO_SLOTS: dict[str, list[str]] = {
    'helmet':   ['head'],
    'necklace': ['neck'],
    't-shirt':  ['torso'],
    'ring':     ['finger_01', 'finger_02'],
    'shoes':    ['foots'],
    'backpack': ['back'],   # 4.51 — рюкзак (слот «Спина»)
}
# Set всех equipment item_types (для wear button visibility).
_EQUIPMENT_ITEM_TYPES: frozenset[str] = frozenset(_ITEM_TYPE_TO_SLOTS.keys())

# Обратная карта slot_attr → item_types (для «Надеть» из секции Экипировки).
# Слот `legs` отсутствует намеренно — предметов этого типа в игре нет.
_SLOT_TO_ITEM_TYPES: dict[str, tuple[str, ...]] = {}
for _it, _slots in _ITEM_TYPE_TO_SLOTS.items():
    for _s in _slots:
        _SLOT_TO_ITEM_TYPES[_s] = _SLOT_TO_ITEM_TYPES.get(_s, ()) + (_it,)

# slot_attr → human-readable label (для UI).
_EQUIPMENT_SLOT_LABELS: dict[str, str] = {
    'head':       'Голова',
    'neck':       'Шея',
    'torso':      'Торс',
    'finger_01':  'Палец 1',
    'finger_02':  'Палец 2',
    'legs':       'Ноги',
    'foots':      'Ступни',
    'back':       'Спина',  # 4.51 — рюкзак
}
# Set всех валидных slot_attr (для wear/unwear validation).
_VALID_SLOT_ATTRS: frozenset[str] = frozenset(_EQUIPMENT_SLOT_LABELS.keys())

# Группировка инвентаря по типу (UI «вариант C»). Порядок = канонический
# (как слоты экипировки). item_type → (emoji, заголовок-множественное).
# Типы вне списка попадают в fallback-группу в конце.
_ITEM_TYPE_GROUP_LABELS: tuple[tuple[str, str, str], ...] = (
    ('helmet',   '🪖', 'Шлемы'),
    ('necklace', '📿', 'Ожерелья'),
    ('t-shirt',  '👕', 'Футболки'),
    ('ring',     '💍', 'Кольца'),
    ('shoes',    '👟', 'Обувь'),
    ('backpack', '🎒', 'Рюкзаки'),
)


def _sort_inventory_view(
    inventory: list[dict], sort_key: str
) -> list[tuple[int, dict]]:
    """Возвращает список `(orig_index, item)` отсортированный по sort_key.

    `orig_index` — 0-based индекс в state.inventory (нужен для wear/sell
    endpoints — они оперируют на оригинальном списке, не на sorted view).

    Sort keys: 'default' / 'grade' / 'price' / 'bonus'. Unknown → 'default'.
    """
    if sort_key not in _VALID_SORT_KEYS:
        sort_key = 'default'

    indexed = list(enumerate(inventory))

    def _first(item, key, default=''):
        v = item.get(key)
        return v[0] if v else default

    if sort_key == 'grade':
        def key_fn(pair):
            _, item = pair
            grade = _first(item, 'grade', 'c-grade')
            return (_GRADE_ORDER.get(grade, 999),
                    _first(item, 'item_type'),
                    -int((item.get('bonus') or [0])[0]))
    elif sort_key == 'price':
        def key_fn(pair):
            _, item = pair
            price = (item.get('price') or [0])[0]
            return (-int(price), _first(item, 'item_type'))
    elif sort_key == 'bonus':
        def key_fn(pair):
            _, item = pair
            bonus = (item.get('bonus') or [0])[0]
            return (-int(bonus), _first(item, 'item_type'))
    else:  # 'default'
        def key_fn(pair):
            _, item = pair
            return (_first(item, 'item_type'),
                    _first(item, 'characteristic'),
                    -int((item.get('bonus') or [0])[0]))

    return sorted(indexed, key=key_fn)


def _backpack_slots_for(item) -> Optional[int]:
    """4.51 — для backpack-item возвращает +слоты по грейду (0 если сломан),
    иначе None (не рюкзак). Для display «+N слотов» в инвентаре/экипировке."""
    if item is None or (item.get('item_type') or [None])[0] != 'backpack':
        return None
    from equipment_bonus import _is_broken
    from bonus import BACKPACK_GRADE_SLOTS
    if _is_broken(item):
        return 0
    return BACKPACK_GRADE_SLOTS.get((item.get('grade') or [None])[0], 0)


def _build_inventory_view(state, sort_key: str = 'default') -> dict:
    """Pre-compute UI данные для Inventory секции с sell/wear buttons.

    Returns dict:
    - `items`: list of dict per inventory entry:
        - orig_index (0-based в state.inventory — для form value)
        - item_type, grade, characteristic, bonus, quality (str), price_raw
        - sell_price (с trader bonus 4.28)
        - is_equipment (bool — true если item_type в _EQUIPMENT_ITEM_TYPES)
        - eligible_slots (list[str] — для ring 2 слота, для non-ring 1; пусто если не equipment)
    - `sort_options`: list[(key, label)] для dropdown
    - `current_sort`: выбранный sort_key
    """
    from bonus import apply_trader

    sorted_pairs = _sort_inventory_view(state.inventory, sort_key)
    items_view: list[dict] = []
    for orig_index, item in sorted_pairs:
        item_type = (item.get('item_type') or ['?'])[0]
        price_raw = (item.get('price') or [0])[0]
        sell_price = apply_trader(float(price_raw), state)
        is_equipment = item_type in _EQUIPMENT_ITEM_TYPES
        eligible_slots = _ITEM_TYPE_TO_SLOTS.get(item_type, []) if is_equipment else []
        items_view.append({
            'orig_index': orig_index,
            'item_type': item_type,
            'grade': (item.get('grade') or ['?'])[0],
            'characteristic': (item.get('characteristic') or ['?'])[0],
            'bonus': (item.get('bonus') or [0])[0],
            'quality': (item.get('quality') or [0])[0],
            'price_raw': price_raw,
            'sell_price': sell_price,
            'is_equipment': is_equipment,
            'eligible_slots': eligible_slots,
            # 4.51 — +N слотов для backpack (None если не рюкзак) → display.
            'backpack_slots': _backpack_slots_for(item),
        })

    # Вариант C — группировка по типу. items_view уже отсортирован по sort_key;
    # раскладываем по корзинам (порядок внутри сохраняется), эмитим группы в
    # каноническом порядке; пустые типы пропускаем. Неизвестные типы — в конец.
    buckets: dict[str, list[dict]] = {}
    for entry in items_view:
        buckets.setdefault(entry['item_type'], []).append(entry)
    groups: list[dict] = []
    for type_key, emoji, label in _ITEM_TYPE_GROUP_LABELS:
        bucket = buckets.pop(type_key, None)
        if bucket:
            groups.append({'type': type_key, 'emoji': emoji, 'label': label,
                           'count': len(bucket), 'items': bucket})
    for type_key in sorted(buckets):  # fallback: типы вне канона
        bucket = buckets[type_key]
        groups.append({'type': type_key, 'emoji': '📦', 'label': type_key.title(),
                       'count': len(bucket), 'items': bucket})

    return {
        'items': items_view,
        'groups': groups,
        'sort_options': list(_INVENTORY_SORT_OPTIONS),
        'current_sort': sort_key if sort_key in _VALID_SORT_KEYS else 'default',
    }


def _equipment_candidate_label(item: dict) -> str:
    """Компактный label предмета для `<select>` в секции Экипировки.

    «Necklace S +4 Energy_Max · Q 32» — по образцу строк слотов, но короче
    (селект на iPhone узкий). Рюкзак → «+N слотов» вместо characteristic.
    Broken (quality 0) — префикс 🔨.
    """
    def _f(field, default=None):
        vals = item.get(field)
        return vals[0] if vals else default

    name = str(_f('item_name', '?')).title()
    grade = grade_short(_f('grade'))
    quality = _f('quality', 0)
    q_label = f"{quality:.1f}" if isinstance(quality, float) else str(quality)
    backpack_slots = _backpack_slots_for(item)
    if backpack_slots is not None:
        bonus_label = f"+{backpack_slots} слотов"
    else:
        bonus_label = f"+{_f('bonus', 0)} {str(_f('characteristic', '?')).title()}"
    broken = '🔨 ' if quality == 0 else ''
    return f"{broken}{name} {grade} {bonus_label} · Q {q_label}"


def _build_equipment_view(state) -> dict:
    """Pre-compute UI данные для Equipment секции с unwear buttons.

    Returns dict:
    - `slots`: list of dict per slot (все 8 — head/neck/torso/finger_01/02/legs/foots/back):
        - slot_attr (для form value)
        - slot_label (human — «Голова», «Палец 1», etc.)
        - item (dict | None)
        - can_unequip (bool — false если slot пуст или inventory_full)
        - block_reason (str | None — для tooltip)
        - candidates (list[{index, label}] — предметы инвентаря, подходящие
          в этот слот; для пустого слота → форма «Надеть», для занятого →
          форма «Заменить» (auto-swap в `_equip_from_inventory`, net-zero
          по вместимости — работает и при полном рюкзаке))
    - `inventory_full` (bool — для UI hint о причине disabled кнопок)
    """
    from bonus import backpack_capacity, inventory_full as is_inv_full

    inv_full = is_inv_full(state)
    cap = backpack_capacity(state)
    slots_view: list[dict] = []
    for slot_attr, label in _EQUIPMENT_SLOT_LABELS.items():
        item = getattr(state.equipment, slot_attr)
        if item is None:
            can_unequip = False
            block_reason = None
        elif inv_full:
            can_unequip = False
            block_reason = f'Рюкзак полон ({len(state.inventory)}/{cap}). Сначала продай предмет.'
        else:
            can_unequip = True
            block_reason = None
        # Кандидаты на надевание из инвентаря (лучшие сверху: bonus ↓, quality ↓).
        types_for_slot = _SLOT_TO_ITEM_TYPES.get(slot_attr, ())
        candidates = [
            {'index': idx,
             'label': _equipment_candidate_label(inv_item),
             '_bonus': (inv_item.get('bonus') or [0])[0] or 0,
             '_quality': (inv_item.get('quality') or [0])[0] or 0}
            for idx, inv_item in enumerate(state.inventory)
            if (inv_item.get('item_type') or [None])[0] in types_for_slot
        ]
        candidates.sort(key=lambda c: (-float(c['_bonus']), -float(c['_quality'])))
        slots_view.append({
            'slot_attr': slot_attr,
            'slot_label': label,
            'item': item,
            'can_unequip': can_unequip,
            'block_reason': block_reason,
            'candidates': [{'index': c['index'], 'label': c['label']} for c in candidates],
            # 4.51 — +N слотов для рюкзака (None если в слоте не рюкзак) → display.
            'backpack_slots': _backpack_slots_for(item),
        })

    return {
        'slots': slots_view,
        'inventory_full': inv_full,
    }


def _validate_and_apply_sell(state, inventory_index: int) -> Optional[str]:
    """Продаёт предмет из state.inventory[index]. На успехе persist.

    Возвращает текст ошибки или None. STALE → STALE_MARKER.
    """
    if not (0 <= inventory_index < len(state.inventory)):
        return f'Неверный индекс предмета: {inventory_index} (инвентарь: {len(state.inventory)} предметов).'
    from inventory import _sell_item_at_index
    _sell_item_at_index(state, inventory_index)
    stale = _persist_and_handle_stale(endpoint='inventory_sell')
    if stale:
        return STALE_MARKER
    return None


def _validate_and_apply_wear(state, inventory_index: int,
                              slot_attr: Optional[str] = None) -> Optional[str]:
    """Надевает предмет state.inventory[inventory_index] в slot_attr.

    Для non-ring (helmet/necklace/t-shirt/shoes) — slot_attr может быть None
    (определяется автоматически по item_type через _ITEM_TYPE_TO_SLOTS).
    Для ring — slot_attr обязателен ('finger_01' или 'finger_02').

    Если target slot занят — auto-swap (старый item → inventory), как в CLI.

    Возвращает текст ошибки или None. STALE → STALE_MARKER.
    """
    if not (0 <= inventory_index < len(state.inventory)):
        return f'Неверный индекс предмета: {inventory_index}.'
    item = state.inventory[inventory_index]
    item_type = (item.get('item_type') or [''])[0]
    if item_type not in _EQUIPMENT_ITEM_TYPES:
        return f'Предмет «{item_type}» не является экипировкой (нельзя надеть).'

    eligible_slots = _ITEM_TYPE_TO_SLOTS[item_type]
    if slot_attr is None:
        if len(eligible_slots) != 1:
            return f'Для «{item_type}» требуется явный выбор слота (eligible: {eligible_slots}).'
        slot_attr = eligible_slots[0]
    elif slot_attr not in eligible_slots:
        return f'Слот «{slot_attr}» не подходит для «{item_type}» (eligible: {eligible_slots}).'

    from equipment import _equip_from_inventory
    _equip_from_inventory(state, slot_attr, inventory_index)
    stale = _persist_and_handle_stale(endpoint='equipment_wear')
    if stale:
        return STALE_MARKER
    return None


def _validate_and_apply_unwear(state, slot_attr: str) -> Optional[str]:
    """Снимает предмет со слота. Item уходит в inventory.

    Capacity check: если `inventory_full` — reject (`_unequip` сам бы вернул
    None, но мы делаем pre-check для понятного error message).

    Возвращает текст ошибки или None. STALE → STALE_MARKER.
    """
    if slot_attr not in _VALID_SLOT_ATTRS:
        return f'Неверный слот: «{slot_attr}» (valid: {sorted(_VALID_SLOT_ATTRS)}).'
    if getattr(state.equipment, slot_attr) is None:
        return f'Слот «{_EQUIPMENT_SLOT_LABELS[slot_attr]}» пуст – нечего снимать.'
    from bonus import backpack_capacity, inventory_full as is_inv_full
    if is_inv_full(state):
        cap = backpack_capacity(state)
        return f'Рюкзак полон ({len(state.inventory)}/{cap}). Сначала продай предмет.'

    from equipment import _unequip
    _unequip(state, slot_attr)
    stale = _persist_and_handle_stale(endpoint='equipment_unwear')
    if stale:
        return STALE_MARKER
    return None


class InventorySellRequest(BaseModel):
    """Body для POST /api/inventory/sell — 0-based index в state.inventory."""
    index: int = Field(..., ge=0, description="0-based индекс предмета в state.inventory")


class EquipmentWearRequest(BaseModel):
    """Body для POST /api/equipment/wear.

    `slot_attr` обязателен для ring, опционален для остальных (auto).
    """
    inventory_index: int = Field(..., ge=0, description="0-based индекс в state.inventory")
    slot_attr: Optional[str] = Field(None, description="head/neck/torso/finger_01/finger_02/foots; для ring обязателен")


class EquipmentUnwearRequest(BaseModel):
    """Body для POST /api/equipment/unwear."""
    slot_attr: str = Field(..., description="head/neck/torso/finger_01/finger_02/legs/foots")


class NotificationDismissRequest(BaseModel):
    """Body для POST /api/notifications/dismiss (4.48.12).

    `id` — id уведомления из session_events; None → убрать все.
    """
    id: Optional[int] = Field(None, description="id уведомления; None → убрать все")


@app.post("/web/inventory/sell", response_class=HTMLResponse)
async def web_inventory_sell(request: Request, index: int = Form(...),
                              sort: str = Form('default')):
    """Form-data продажа предмета. Возвращает обновлённый _status_fragment.html."""
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_sell(state, index)
    if err == STALE_MARKER:
        return _stale_response()
    # preserve sort через HTMX swap (hidden form input был передан).
    context = _dashboard_context(request, drop_error=err, inventory_sort=sort)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/api/inventory/sell")
async def api_inventory_sell(payload: InventorySellRequest):
    """JSON продажа предмета."""
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)
    err = _validate_and_apply_sell(state, payload.index)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({"ok": True, "money": state.money,
                         "inventory_size": len(state.inventory)})


@app.post("/web/equipment/wear", response_class=HTMLResponse)
async def web_equipment_wear(request: Request,
                              inventory_index: int = Form(...),
                              slot_attr: Optional[str] = Form(None),
                              sort: str = Form('default')):
    """Form-data надевание предмета."""
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_wear(state, inventory_index, slot_attr)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, drop_error=err)
    context['_inventory_sort'] = sort
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/api/equipment/wear")
async def api_equipment_wear(payload: EquipmentWearRequest):
    """JSON надевание предмета."""
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)
    err = _validate_and_apply_wear(state, payload.inventory_index, payload.slot_attr)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({"ok": True, "inventory_size": len(state.inventory)})


@app.post("/web/equipment/unwear", response_class=HTMLResponse)
async def web_equipment_unwear(request: Request,
                                slot_attr: str = Form(...),
                                sort: str = Form('default')):
    """Form-data снятие предмета."""
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_unwear(state, slot_attr)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, drop_error=err)
    context['_inventory_sort'] = sort
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/api/equipment/unwear")
async def api_equipment_unwear(payload: EquipmentUnwearRequest):
    """JSON снятие предмета."""
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)
    err = _validate_and_apply_unwear(state, payload.slot_attr)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({"ok": True, "inventory_size": len(state.inventory)})


# ============================================================================
# 4.48.12 — Web: dismiss уведомлений о завершении активностей.
#
# session_events — runtime-only буфер (не сериализуется), поэтому dismiss НЕ
# требует persist'а в Sheets: просто убираем event(ы) из RAM и пере-рендерим
# фрагмент. Висят до явного × / «Закрыть все» (см. поле session_events 4.48.12).
# ============================================================================

@app.post("/web/notifications/dismiss", response_class=HTMLResponse)
async def web_notifications_dismiss(request: Request, id: int = Form(...)):
    """Form-data: убрать одно уведомление о завершении по id (×)."""
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    state.session_events = [e for e in state.session_events if e.get('id') != id]
    context = _dashboard_context(request)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/notifications/dismiss_all", response_class=HTMLResponse)
async def web_notifications_dismiss_all(request: Request):
    """Form-data: убрать все уведомления о завершении («Закрыть все»)."""
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    state.session_events = []
    context = _dashboard_context(request)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/api/notifications/dismiss")
async def api_notifications_dismiss(payload: "NotificationDismissRequest"):
    """JSON: убрать одно уведомление по id (id=None → убрать все)."""
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)
    if payload.id is None:
        state.session_events = []
    else:
        state.session_events = [e for e in state.session_events if e.get('id') != payload.id]
    return JSONResponse({"ok": True, "remaining": len(state.session_events)})


# ============================================================================
# 4.63.3 — Web UI для Equipment Auto-Optimizer + Presets (Phase 3 зонтичной 4.63)
#
# Дизайн (зафиксировано 19.05.2026):
# - Двухэтапный UX: Preview fragment → Apply. Preview-endpoint возвращает diff
#   без мутации; Apply-endpoint re-вычисляет (idempotent) + применяет.
# - Apply re-compute защищает от stale preview (если между preview и apply
#   игрок продал item, optimizer выберет новую optimal config).
# - Cancel = HTMX-get на /status (re-render фрагмент без preview context).
# - Pure helpers (loadout.py) делают всю работу — endpoints тонкие обёртки.
# - 6 web endpoints (loadout/preview + /optimize, preset/save + preview_load
#   + load + delete) + 4 API endpoints (без preview).
# - Loadout-banner-в-context pattern: loadout_preview = dict (если активен)
#   или None. Template рендерит preview-карточку условно.
# ============================================================================


_OPTIMIZABLE_CHAR_DISPLAY: tuple[tuple[str, str, str], ...] = (
    ('stamina',     '🏃',  'Stamina'),
    ('energy_max',  '🔋',  'Energy Max'),
    ('speed_skill', '⚡',  'Speed'),
    ('luck',        '🍀',  'Luck'),
)


def _build_loadout_view(state) -> dict:
    """Pre-compute UI данные для Loadout секции (4.63.3).

    Returns dict:
    - `characteristics`: list of dict per supported characteristic:
        - key (stamina / energy_max / speed_skill / luck)
        - icon (emoji), label (human)
        - current_bonus (int — sum of equipment bonuses for this char)
    - `presets`: list of dict per saved preset (sorted by name):
        - name (str)
        - slots_filled (int)
        - bonuses: dict[char_key, int] — totals по 4 chars из preset snapshot
    """
    from loadout import total_bonus, list_presets

    chars_view: list[dict] = []
    for key, icon, label in _OPTIMIZABLE_CHAR_DISPLAY:
        chars_view.append({
            'key': key,
            'icon': icon,
            'label': label,
            'current_bonus': total_bonus(state, key),
        })

    presets_view: list[dict] = []
    for name, snapshot in list_presets(state):
        slots_filled = sum(1 for v in snapshot.values() if v is not None)
        bonuses: dict[str, int] = {k: 0 for k, _, _ in _OPTIMIZABLE_CHAR_DISPLAY}
        for item in snapshot.values():
            if item is None:
                continue
            chars = item.get('characteristic') or []
            bons = item.get('bonus') or []
            for c, b in zip(chars, bons):
                if c in bonuses:
                    bonuses[c] += int(b)
        presets_view.append({
            'name': name,
            'slots_filled': slots_filled,
            'bonuses': bonuses,
        })

    return {
        'characteristics': chars_view,
        'presets': presets_view,
    }


# Human-readable slot labels — match 4.48.6 _EQUIPMENT_SLOT_LABELS.
def _slot_label(slot_attr: str) -> str:
    return _EQUIPMENT_SLOT_LABELS.get(slot_attr, slot_attr)


def _item_short(item: Optional[dict]) -> str:
    """Однострочное описание item для diff: 'helmet a-grade (+8 stamina)' или '(пусто)'."""
    if item is None:
        return '(пусто)'
    item_type = (item.get('item_type') or ['?'])[0]
    grade = (item.get('grade') or ['?'])[0]
    char = (item.get('characteristic') or ['?'])[0]
    bonus = (item.get('bonus') or [0])[0]
    return f'{item_type} {grade} (+{bonus} {char})'


def _build_optimize_preview(state, characteristic: str) -> dict:
    """Compute preview dict для optimize — БЕЗ мутации.

    Returns dict (для template loadout_preview context):
    - kind: 'optimize'
    - subject_key: characteristic key (для apply form)
    - subject_label: human (e.g., '🔋 Energy Max')
    - diff_items: list[{slot_label, old_str, new_str}]
    - bonus_before, bonus_after (int)
    - warnings: list[str] — пустой для optimize (capacity check здесь не делаем)
    - apply_endpoint: '/web/loadout/optimize'
    """
    from loadout import find_optimal_loadout, preview_loadout_diff, total_bonus

    target = find_optimal_loadout(state, characteristic)
    diff = preview_loadout_diff(state, target)
    bonus_before = total_bonus(state, characteristic)

    # Compute bonus_after — sum of bonuses for changed slots в target + неизменившиеся.
    bonus_after = 0
    changed_slots = {s for s, _, _ in diff}
    for slot in _EQUIPMENT_SLOT_LABELS:
        item = target.get(slot) if slot in changed_slots else getattr(state.equipment, slot)
        if item is None:
            continue
        chars = item.get('characteristic') or []
        bons = item.get('bonus') or []
        for c, b in zip(chars, bons):
            if c == characteristic:
                bonus_after += int(b)

    diff_items = [
        {'slot_label': _slot_label(slot),
         'old_str': _item_short(old),
         'new_str': _item_short(new)}
        for slot, old, new in diff
    ]

    label_for_subject = next(
        (f'{icon} {label}' for k, icon, label in _OPTIMIZABLE_CHAR_DISPLAY if k == characteristic),
        characteristic,
    )

    return {
        'kind': 'optimize',
        'subject_key': characteristic,
        'subject_label': label_for_subject,
        'diff_items': diff_items,
        'bonus_before': bonus_before,
        'bonus_after': bonus_after,
        'warnings': [],
        'apply_endpoint': '/web/loadout/optimize',
    }


def _build_preset_preview(state, name: str) -> Optional[dict]:
    """Compute preview dict для load preset — БЕЗ мутации.

    Returns dict как `_build_optimize_preview`, или None если preset не найден.
    """
    from loadout import preview_loadout_diff, resolve_preset_to_loadout

    target, resolve_warnings = resolve_preset_to_loadout(state, name)
    if target is None:
        return None  # preset не найден

    diff = preview_loadout_diff(state, target)
    diff_items = [
        {'slot_label': _slot_label(slot),
         'old_str': _item_short(old),
         'new_str': _item_short(new)}
        for slot, old, new in diff
    ]

    return {
        'kind': 'preset',
        'subject_key': name,
        'subject_label': f'💼 «{name}»',
        'diff_items': diff_items,
        'bonus_before': 0,  # для preset bonus before/after не показываем (multi-char)
        'bonus_after': 0,
        'slots_changed': len(diff),
        'warnings': resolve_warnings,
        'apply_endpoint': '/web/preset/load',
    }


def _validate_and_apply_optimize(state, characteristic: str) -> Optional[str]:
    """Re-compute optimal loadout + apply. Returns error or None / STALE_MARKER."""
    from loadout import (
        OPTIMIZABLE_CHARACTERISTICS, apply_loadout, find_optimal_loadout,
        preview_loadout_diff, total_bonus,
    )
    from history import log_event

    if characteristic not in OPTIMIZABLE_CHARACTERISTICS:
        return f'Неподдерживаемая characteristic: «{characteristic}».'

    bonus_before = total_bonus(state, characteristic)
    target = find_optimal_loadout(state, characteristic)
    # 6.32: число переодетых слотов считаем ДО применения (после — diff пуст), как CLI.
    slots_changed = len(preview_loadout_diff(state, target))
    success, warnings = apply_loadout(state, target)
    if not success:
        # warnings содержит причину (capacity, no changes, etc.)
        return warnings[0] if warnings else 'Не удалось применить loadout.'

    log_event('loadout_optimized',
              characteristic=characteristic,
              slots_changed=slots_changed,
              bonus_before=bonus_before,
              bonus_after=total_bonus(state, characteristic),
              warnings_count=len(warnings))

    stale = _persist_and_handle_stale(endpoint='loadout_optimize')
    if stale:
        return STALE_MARKER
    return None


def _validate_and_apply_save_preset(state, name: str) -> Optional[str]:
    """Сохраняет current equipment как preset. Returns error or None / STALE_MARKER."""
    from loadout import save_preset
    from history import log_event

    success, message = save_preset(state, name)
    if not success:
        return message
    log_event('preset_saved',
              name=name.strip(),
              slots_filled=sum(1 for v in state.equipment_presets[name.strip()].values()
                                if v is not None))
    stale = _persist_and_handle_stale(endpoint='preset_save')
    if stale:
        return STALE_MARKER
    return None


def _validate_and_apply_load_preset(state, name: str) -> Optional[str]:
    """Resolve preset → apply_loadout + persist. Returns error or None / STALE_MARKER."""
    from loadout import apply_loadout, preview_loadout_diff, resolve_preset_to_loadout
    from history import log_event

    target, resolve_warnings = resolve_preset_to_loadout(state, name)
    if target is None:
        return f'Preset «{name}» не найден.'

    # 6.32: число переодетых слотов считаем ДО применения (после — diff пуст), как CLI.
    slots_changed = len(preview_loadout_diff(state, target))
    success, apply_warnings = apply_loadout(state, target)
    if not success:
        return apply_warnings[0] if apply_warnings else 'Не удалось применить preset.'

    log_event('preset_applied',
              name=name,
              slots_changed=slots_changed,
              lost_items_count=len(resolve_warnings),
              apply_warnings_count=len(apply_warnings))

    stale = _persist_and_handle_stale(endpoint='preset_load')
    if stale:
        return STALE_MARKER
    return None


def _validate_and_apply_delete_preset(state, name: str) -> Optional[str]:
    """Удаляет preset. Returns error or None / STALE_MARKER."""
    from loadout import delete_preset
    from history import log_event

    success, message = delete_preset(state, name)
    if not success:
        return message
    log_event('preset_deleted', name=name)
    stale = _persist_and_handle_stale(endpoint='preset_delete')
    if stale:
        return STALE_MARKER
    return None


class LoadoutOptimizeRequest(BaseModel):
    """Body для POST /api/loadout/optimize."""
    characteristic: str = Field(..., description="stamina / energy_max / speed_skill / luck")


class PresetSaveRequest(BaseModel):
    """Body для POST /api/preset/save."""
    name: str = Field(..., min_length=1, description="Имя preset'а (non-empty after strip)")


class PresetLoadRequest(BaseModel):
    """Body для POST /api/preset/load."""
    name: str = Field(..., min_length=1)


class PresetDeleteRequest(BaseModel):
    """Body для POST /api/preset/delete."""
    name: str = Field(..., min_length=1)


# ----- Web endpoints (Form-data, HTMX swap fragment) -----

@app.post("/web/loadout/preview", response_class=HTMLResponse)
async def web_loadout_preview(request: Request, characteristic: str = Form(...)):
    """Compute preview БЕЗ мутации, render fragment с preview banner."""
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    from loadout import OPTIMIZABLE_CHARACTERISTICS
    if characteristic not in OPTIMIZABLE_CHARACTERISTICS:
        context = _dashboard_context(request, loadout_error=f'Неподдерживаемая characteristic: «{characteristic}».')
        return _render_dashboard_or_stale(request, "_status_fragment.html", context)
    preview = _build_optimize_preview(state, characteristic)
    context = _dashboard_context(request)
    context['loadout_preview'] = preview
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/loadout/optimize", response_class=HTMLResponse)
async def web_loadout_optimize(request: Request, characteristic: str = Form(...)):
    """Apply optimization. Re-computes (idempotent) + applies."""
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_optimize(state, characteristic)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, loadout_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/preset/save", response_class=HTMLResponse)
async def web_preset_save(request: Request, name: str = Form(...)):
    """Save current equipment as preset с заданным именем."""
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_save_preset(state, name)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, loadout_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/preset/preview_load", response_class=HTMLResponse)
async def web_preset_preview_load(request: Request, name: str = Form(...)):
    """Compute preview load preset БЕЗ мутации."""
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    preview = _build_preset_preview(state, name)
    if preview is None:
        context = _dashboard_context(request, loadout_error=f'Preset «{name}» не найден.')
        return _render_dashboard_or_stale(request, "_status_fragment.html", context)
    context = _dashboard_context(request)
    context['loadout_preview'] = preview
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/preset/load", response_class=HTMLResponse)
async def web_preset_load(request: Request, name: str = Form(...)):
    """Apply preset (re-resolve + apply)."""
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_load_preset(state, name)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, loadout_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/preset/delete", response_class=HTMLResponse)
async def web_preset_delete(request: Request, name: str = Form(...)):
    """Delete preset."""
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_delete_preset(state, name)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, loadout_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


# ----- JSON API endpoints (без preview — клиенты сами рассчитывают diff) -----

@app.post("/api/loadout/optimize")
async def api_loadout_optimize(payload: LoadoutOptimizeRequest):
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)
    err = _validate_and_apply_optimize(state, payload.characteristic)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    from loadout import total_bonus
    return JSONResponse({"ok": True,
                         "characteristic": payload.characteristic,
                         "bonus_after": total_bonus(state, payload.characteristic)})


@app.post("/api/preset/save")
async def api_preset_save(payload: PresetSaveRequest):
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)
    err = _validate_and_apply_save_preset(state, payload.name)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({"ok": True, "name": payload.name.strip(),
                         "presets_count": len(state.equipment_presets)})


@app.post("/api/preset/load")
async def api_preset_load(payload: PresetLoadRequest):
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)
    err = _validate_and_apply_load_preset(state, payload.name)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({"ok": True, "name": payload.name})


@app.post("/api/preset/delete")
async def api_preset_delete(payload: PresetDeleteRequest):
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)
    err = _validate_and_apply_delete_preset(state, payload.name)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({"ok": True, "presets_count": len(state.equipment_presets)})


# ============================================================================
# 4.48.9 — Web: Банк (депозиты + кредиты)
#
# Дизайн (зафиксировано 19.05.2026):
# - Single dispatcher `_validate_and_apply_bank_op(state, op_name, amount?)` —
#   7 ops × all error paths в одном helper'е.
# - Critical ops (take_loan / withdraw_all / repay_all) с hx-confirm; take_loan
#   с rate-инфо в тексте confirm'а.
# - Disabled buttons при gate-блокировке (skill=0).
# - Auto-accrue в _dashboard_context (без persist на render — symmetric с
#   energy_time_charge).
# - Все pure helpers из bank.py (4.49) переиспользованы — endpoints тонкие
#   обёртки.
# ============================================================================


# Bank op names — для dispatcher и для URL routes.
_BANK_AMOUNT_OPS: frozenset[str] = frozenset({'deposit', 'withdraw', 'take_loan', 'repay_loan'})
_BANK_ALL_OPS: frozenset[str] = frozenset({'deposit_all', 'withdraw_all', 'repay_all'})
_BANK_ALL_VALID_OPS: frozenset[str] = _BANK_AMOUNT_OPS | _BANK_ALL_OPS


def _build_bank_view(state) -> dict:
    """Pre-compute UI данные для Bank секции.

    Возвращает dict со всеми полями нужными template'у:
    - deposit / loan (raw values from state.bank)
    - deposit_accrued_preview / loan_accrued_preview (virtual с capitalized %)
    - rate_deposit_pct / rate_loan_pct (current annual rates с учётом скиллов)
    - max_loan_amount (loan_capacity × 100)
    - can_open_deposit / can_withdraw / can_take_loan / can_repay_loan (gate flags)
    - locked_reason (str | None — для summary при полной блокировке)
    """
    from bank import (
        can_open_deposit, can_repay_loan, can_take_loan, can_withdraw,
        current_deposit_rate_pct, current_loan_rate_pct, free_loan_room, max_loan,
        preview_deposit_amount, preview_loan_amount,
    )

    bank = state.bank
    rate_deposit = current_deposit_rate_pct(state)
    rate_loan = current_loan_rate_pct(state)
    max_loan_v = max_loan(state)

    can_dep = can_open_deposit(state)
    can_wdr = can_withdraw(state)
    can_loan = can_take_loan(state)
    can_repay = can_repay_loan(state)

    # locked_reason — для summary inline если игрок ещё не открыл банк.
    if not can_dep and not can_loan and bank.deposit_amount == 0 and bank.loan_amount == 0:
        locked_reason = 'прокачай Banking Interest Rate или Loan Capacity'
    else:
        locked_reason = None

    return {
        'deposit': bank.deposit_amount,
        'deposit_accrued_preview': preview_deposit_amount(state),
        'loan': bank.loan_amount,
        'loan_accrued_preview': preview_loan_amount(state),
        'rate_deposit_pct': rate_deposit,
        'rate_loan_pct': rate_loan,
        'max_loan_amount': max_loan_v,
        'loan_available': free_loan_room(state),
        'can_open_deposit': can_dep,
        'can_withdraw': can_wdr,
        'can_take_loan': can_loan,
        'can_repay_loan': can_repay,
        'locked_reason': locked_reason,
    }


def _validate_and_apply_bank_op(state, op_name: str,
                                  amount: Optional[int] = None) -> Optional[str]:
    """Единый dispatcher для 7 bank операций. Делегирует в bank.py pure helpers
    + persist + STALE marker.

    Returns:
    - None — success.
    - error string — validation failure (insufficient / locked / gate).
    - STALE_MARKER — concurrent save detected, caller возвращает stale response.
    """
    from math import floor
    from bank import (
        _deposit, _deposit_all, _repay_loan, _repay_loan_all,
        _take_loan, _withdraw, _withdraw_all,
        LOAN_DUST, can_open_deposit, can_repay_loan, can_take_loan,
        can_withdraw, free_loan_room, max_loan, preview_loan_amount,
    )

    if op_name not in _BANK_ALL_VALID_OPS:
        return f'Неизвестная операция: «{op_name}».'

    # Pre-validate amount для amount-based ops.
    if op_name in _BANK_AMOUNT_OPS:
        if amount is None:
            return 'Сумма не указана.'
        try:
            amount_int = int(amount)
        except (ValueError, TypeError):
            return f'Сумма должна быть целым числом (получено: {amount!r}).'
        if amount_int <= 0:
            return 'Сумма должна быть положительной (целое число > 0).'
        amount = amount_int

    # Dispatch с explicit pre-checks для понятных error messages.
    if op_name == 'deposit':
        if not can_open_deposit(state):
            return 'Депозит закрыт – прокачай Banking Interest Rate в Спортзале.'
        if state.money < amount:
            return f'Недостаточно денег в кошельке (есть: {state.money:,.2f} $).'
        if not _deposit(state, amount):
            return f'Не удалось внести {amount} $.'

    elif op_name == 'deposit_all':
        if not can_open_deposit(state):
            return 'Депозит закрыт – прокачай Banking Interest Rate.'
        if state.money <= 0:
            return 'Кошелёк пуст – нечего вносить.'
        moved = _deposit_all(state)
        if moved <= 0:
            return 'Не удалось перенести деньги на депозит.'

    elif op_name == 'withdraw':
        if not can_withdraw(state):
            return 'Снятие недоступно – нет депозита или skill=0.'
        available = floor(state.bank.deposit_amount)
        if amount > available:
            return f'Сумма больше доступного депозита (доступно: {available} $).'
        if not _withdraw(state, amount):
            return f'Не удалось снять {amount} $.'

    elif op_name == 'withdraw_all':
        if not can_withdraw(state):
            return 'Снятие недоступно – нет депозита или skill=0.'
        paid = _withdraw_all(state)
        if paid <= 0:
            return 'Депозит пуст.'

    elif op_name == 'take_loan':
        # 6.11: гейт и текст — по долгу с процентами (preview, без
        # капитализации: начисление только при смене тела долга —
        # docs/bank_retro_bonus.md).
        if not can_take_loan(state):
            cap = max_loan(state)
            if cap == 0:
                return 'Кредит недоступен – прокачай Loan Capacity в Спортзале.'
            return (f'Свободного лимита меньше 1 $ (долг {preview_loan_amount(state):.2f} '
                    f'из {cap} $). Кредит берут целыми долларами.')
        available = free_loan_room(state)
        if amount > available:
            return f'Сумма больше доступного лимита (доступно: {available} $).'
        if not _take_loan(state, amount):
            return f'Не удалось взять кредит {amount} $.'

    elif op_name == 'repay_loan':
        if not can_repay_loan(state):
            return 'Нет долга для погашения.'
        if state.money < amount:
            return f'Недостаточно денег в кошельке (есть: {state.money:,.2f} $).'
        if not _repay_loan(state, amount):
            return f'Не удалось погасить {amount} $.'

    elif op_name == 'repay_all':
        if not can_repay_loan(state):
            return 'Нет долга для погашения.'
        debt = preview_loan_amount(state)
        if state.money < debt - LOAN_DUST:
            return (f'Не хватает денег: долг {debt:,.2f} $, '
                    f'в кошельке {state.money:,.2f} $.')
        paid = _repay_loan_all(state)
        if paid <= 0:
            return 'Нет долга для погашения.'

    stale = _persist_and_handle_stale(endpoint=f'bank_{op_name}')
    if stale:
        return STALE_MARKER
    return None


class BankAmountRequest(BaseModel):
    """Body для amount-based POST /api/bank/* — deposit / withdraw / take_loan / repay_loan."""
    amount: int = Field(..., gt=0, description="Положительное целое число.")


def _bank_json_response(state, ok: bool, error: Optional[str] = None,
                        status_code: int = 200):
    """Helper: standard JSON response для bank API endpoints."""
    if not ok:
        return JSONResponse({"ok": False, "error": error}, status_code=status_code)
    return JSONResponse({
        "ok": True,
        "money": state.money,
        "deposit": state.bank.deposit_amount,
        "loan": state.bank.loan_amount,
    })


# ----- Web endpoints (Form, HTMX swap) -----

@app.post("/web/bank/deposit", response_class=HTMLResponse)
async def web_bank_deposit(request: Request, amount: int = Form(...)):
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_bank_op(state, 'deposit', amount)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, bank_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/bank/deposit_all", response_class=HTMLResponse)
async def web_bank_deposit_all(request: Request):
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_bank_op(state, 'deposit_all')
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, bank_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/bank/withdraw", response_class=HTMLResponse)
async def web_bank_withdraw(request: Request, amount: int = Form(...)):
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_bank_op(state, 'withdraw', amount)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, bank_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/bank/withdraw_all", response_class=HTMLResponse)
async def web_bank_withdraw_all(request: Request):
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_bank_op(state, 'withdraw_all')
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, bank_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/bank/take_loan", response_class=HTMLResponse)
async def web_bank_take_loan(request: Request, amount: int = Form(...)):
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_bank_op(state, 'take_loan', amount)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, bank_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/bank/repay_loan", response_class=HTMLResponse)
async def web_bank_repay_loan(request: Request, amount: int = Form(...)):
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_bank_op(state, 'repay_loan', amount)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, bank_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/bank/repay_all", response_class=HTMLResponse)
async def web_bank_repay_all(request: Request):
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_bank_op(state, 'repay_all')
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, bank_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


# ----- JSON API endpoints -----

@app.post("/api/bank/deposit")
async def api_bank_deposit(payload: BankAmountRequest):
    state = game.state
    if state is None:
        return _bank_json_response(state, False, "state not initialized", status_code=503)
    err = _validate_and_apply_bank_op(state, 'deposit', payload.amount)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return _bank_json_response(state, False, err, status_code=422)
    return _bank_json_response(state, True)


@app.post("/api/bank/deposit_all")
async def api_bank_deposit_all():
    state = game.state
    if state is None:
        return _bank_json_response(state, False, "state not initialized", status_code=503)
    err = _validate_and_apply_bank_op(state, 'deposit_all')
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return _bank_json_response(state, False, err, status_code=422)
    return _bank_json_response(state, True)


@app.post("/api/bank/withdraw")
async def api_bank_withdraw(payload: BankAmountRequest):
    state = game.state
    if state is None:
        return _bank_json_response(state, False, "state not initialized", status_code=503)
    err = _validate_and_apply_bank_op(state, 'withdraw', payload.amount)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return _bank_json_response(state, False, err, status_code=422)
    return _bank_json_response(state, True)


@app.post("/api/bank/withdraw_all")
async def api_bank_withdraw_all():
    state = game.state
    if state is None:
        return _bank_json_response(state, False, "state not initialized", status_code=503)
    err = _validate_and_apply_bank_op(state, 'withdraw_all')
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return _bank_json_response(state, False, err, status_code=422)
    return _bank_json_response(state, True)


@app.post("/api/bank/take_loan")
async def api_bank_take_loan(payload: BankAmountRequest):
    state = game.state
    if state is None:
        return _bank_json_response(state, False, "state not initialized", status_code=503)
    err = _validate_and_apply_bank_op(state, 'take_loan', payload.amount)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return _bank_json_response(state, False, err, status_code=422)
    return _bank_json_response(state, True)


@app.post("/api/bank/repay_loan")
async def api_bank_repay_loan(payload: BankAmountRequest):
    state = game.state
    if state is None:
        return _bank_json_response(state, False, "state not initialized", status_code=503)
    err = _validate_and_apply_bank_op(state, 'repay_loan', payload.amount)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return _bank_json_response(state, False, err, status_code=422)
    return _bank_json_response(state, True)


@app.post("/api/bank/repay_all")
async def api_bank_repay_all():
    state = game.state
    if state is None:
        return _bank_json_response(state, False, "state not initialized", status_code=503)
    err = _validate_and_apply_bank_op(state, 'repay_all')
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return _bank_json_response(state, False, err, status_code=422)
    return _bank_json_response(state, True)


# ===== 4.48.11 — Кузница (Repair + Crafting) web =====
#
# Forge-операции instant (таймеры — отдельная задача 4.59.4). Все pure-хелперы
# из forge.py переиспользуются как есть. Предметы идентифицируются стабильными
# ключами `slot:<attr>` (экипировка) / `inv:<orig_index>` (инвентарь) — резолв
# в живой item на apply (как 4.48.6 inventory). Repair UX = поле % + «Макс»;
# Crafting UX = two-step preview (как loadout/drop).


def _resolve_forge_item(state, key: str) -> Optional[dict]:
    """`slot:<attr>` → equipment slot item; `inv:<index>` → inventory item.

    None если ключ невалиден / слот пуст / индекс вне диапазона (stale-защита:
    список мог измениться между render и submit).
    """
    if not isinstance(key, str):
        return None
    if key.startswith('slot:'):
        attr = key[5:]
        if attr in _VALID_SLOT_ATTRS:
            item = getattr(state.equipment, attr)
            return item if isinstance(item, dict) else None
        return None
    if key.startswith('inv:'):
        try:
            idx = int(key[4:])
        except ValueError:
            return None
        if 0 <= idx < len(state.inventory):
            item = state.inventory[idx]
            return item if isinstance(item, dict) else None
        return None
    return None


def _forge_item_key(state, item: dict, slot_attr: Optional[str]) -> Optional[str]:
    """Стабильный ключ для craft-кандидата. Equipped → `slot:<attr>`,
    inventory → `inv:<index>` (identity-поиск по state.inventory)."""
    if slot_attr is not None:
        return f'slot:{slot_attr}'
    for i, inv_item in enumerate(state.inventory):
        if inv_item is item:
            return f'inv:{i}'
    return None


def _forge_busy_text(state) -> str:
    from forge import forge_waiting
    if forge_waiting(state):
        return 'Кузница занята – в ней ждёт готовый предмет. Надень его или освободи место в инвентаре.'
    return 'Кузница занята – дождись завершения текущей операции.'


def _build_forge_view(state, include_lists_when_active: bool = False) -> dict:
    """Pre-compute UI данные для секции Кузницы.

    `include_lists_when_active` — для экрана `/forge`: при идущей операции
    тоже отдать списки ремонта и крафта (планировать следующую), а не пустые,
    как в старом интерфейсе. `active` / `active_session` при этом те же.

    locked=True (+ пустые списки) если ни один forge-навык не ≥1 —
    зеркало `locations.forge_location` gate. Иначе:
    - `repair_items`: [{key, item_type, grade, quality, headroom, max_pct, can_repair}]
      sorted by quality asc; `repair_cost_per_pct` = effective цена за 1%.
    - `craft_groups`: [{item_type, characteristic, grade, next_grade, target_bonus,
      cost_*, can_afford, count, candidates:[{key, quality, sell_price,
      location_label, is_equipped}], is_capped}].
    """
    g = state.gym
    locked = (g.forge_steps_saving < 1 and g.forge_money_saving < 1
              and g.forge_repair_quality < 1 and g.forge_speed < 1)
    if locked:
        return {'locked': True, 'active': False, 'active_session': None,
                'repair_items': [], 'craft_groups': [],
                'has_repair': False, 'has_craft': False,
                'repair_cost_per_pct': None}

    # 4.59.4.2 — одна операция за раз: при активной forge-сессии формы скрыты,
    # показываем только активную сессию (детали + countdown в active-sessions).
    fs = state.forge
    if fs.active:
        p = fs.payload
        if fs.op_type == 'repair':
            item = p.get('item', {})
            label = (f"{str((item.get('item_type') or ['?'])[0]).title()} "
                     f"{(item.get('grade') or ['?'])[0]}")
            detail = f"ремонт +{p.get('percent', 0)}%"
        else:
            res = p.get('result', {})
            label = (f"{str((res.get('item_type') or ['?'])[0]).title()} "
                     f"{p.get('to_grade', '?')}")
            detail = (f"крафт → +{(res.get('bonus') or [0])[0]} "
                      f"{str((res.get('characteristic') or [''])[0]).title()}")
        active_session = {
            'op_type': fs.op_type,
            'label': label,
            'detail': detail,
            'end_ts': fs.end_ts,
            'start_ts': fs.timestamp,
        }
        if not include_lists_when_active:
            return {
                'locked': False,
                'active': True,
                'active_session': active_session,
                'repair_items': [], 'craft_groups': [],
                'has_repair': False, 'has_craft': False,
                'repair_cost_per_pct': None,
            }
    else:
        active_session = None

    from forge import (
        _EQUIPMENT_SLOTS, max_repair_percent, repair_cost_effective,
        find_craftable_groups, GRADE_BONUS_VALUE, repair_duration, craft_duration,
    )
    from bonus import apply_trader

    eff_steps, eff_money, eff_energy = repair_cost_effective(1, state)

    repair_items: list[dict] = []

    def _add_repair(key: str, item: dict) -> None:
        q = (item.get('quality') or [None])[0]
        if q is None or q >= 100:
            return
        max_pct = max_repair_percent(state, item)
        repair_items.append({
            'key': key,
            'item_type': (item.get('item_type') or ['?'])[0],
            'grade': (item.get('grade') or ['?'])[0],
            'characteristic': (item.get('characteristic') or ['?'])[0],
            'quality': round(float(q), 2),
            'quality_raw': float(q),
            'headroom': max(0, int(100 - q)),
            'max_pct': max_pct,
            'can_repair': max_pct >= 1,
        })

    for attr, _label in _EQUIPMENT_SLOTS:
        item = getattr(state.equipment, attr)
        if item is not None:
            _add_repair(f'slot:{attr}', item)
    for idx, item in enumerate(state.inventory):
        _add_repair(f'inv:{idx}', item)
    repair_items.sort(key=lambda e: e['quality_raw'])

    craft_groups: list[dict] = []
    for grp in find_craftable_groups(state):
        grade = grp['grade']
        next_grade = grp['next_grade']
        steps, money, energy = grp['cost']
        candidates: list[dict] = []
        for item, _location, slot_attr in grp['candidates']:
            ckey = _forge_item_key(state, item, slot_attr)
            if ckey is None:
                continue
            q = (item.get('quality') or [0])[0]
            candidates.append({
                'key': ckey,
                'quality': round(float(q), 2),
                'sell_price': apply_trader(float((item.get('price') or [0])[0]), state),
                'location_label': _EQUIPMENT_SLOT_LABELS.get(slot_attr, 'Инвентарь') if slot_attr else 'Инвентарь',
                'is_equipped': slot_attr is not None,
            })
        craft_groups.append({
            'item_type': grp['item_type'],
            'characteristic': grp['characteristic'],
            'grade': grade,
            'next_grade': next_grade,
            'target_bonus': GRADE_BONUS_VALUE.get(next_grade) if next_grade else None,
            'cost_steps': steps,
            'cost_money': money,
            'cost_energy': energy,
            'can_afford': (state.steps.can_use >= steps and state.money >= money
                           and state.energy >= energy) if next_grade else False,
            'count': len(candidates),
            'candidates': candidates,
            'is_capped': next_grade is None,
            # 4.59.4.2 — длительность крафта (секунды) для отображения.
            'duration_sec': craft_duration(grade, state) if next_grade else 0,
        })

    return {
        'locked': False,
        'active': bool(fs.active),
        'active_session': active_session,
        'repair_items': repair_items,
        'has_repair': bool(repair_items),
        'repair_cost_per_pct': {'steps': eff_steps, 'money': eff_money, 'energy': eff_energy},
        # 4.59.4.2 — длительность ремонта за 1% (секунды) для подсказки в UI.
        'repair_duration_per_pct_sec': repair_duration(1, state),
        'craft_groups': craft_groups,
        'has_craft': bool(craft_groups),
    }


def _build_craft_preview(state, key_a: str, key_b: str) -> dict:
    """Compute craft preview БЕЗ мутации. Returns dict с данными результата
    или `{'error': msg}`. Apply re-валидирует через `craft_item` (idempotent)."""
    from forge import (
        GRADE_NEXT, GRADE_BONUS_VALUE, GRADE_PRICE_MULTIPLIER,
        crafting_cost_effective, _item_key,
    )

    item_a = _resolve_forge_item(state, key_a)
    item_b = _resolve_forge_item(state, key_b)
    if item_a is None or item_b is None:
        return {'error': 'Предметы не найдены (список обновился) – обнови страницу.'}
    if item_a is item_b:
        return {'error': 'Нужно выбрать два РАЗНЫХ предмета.'}
    ka = _item_key(item_a)
    kb = _item_key(item_b)
    if ka is None or kb is None or ka != kb:
        return {'error': 'Предметы должны быть одного типа, характеристики и грейда.'}

    item_type, characteristic, grade = ka
    next_grade = GRADE_NEXT.get(grade)
    if next_grade is None:
        return {'error': f'{grade} – максимальный грейд, улучшать нельзя.'}

    qa = float((item_a.get('quality') or [0])[0])
    qb = float((item_b.get('quality') or [0])[0])
    new_quality = round((qa + qb) / 2, 2)
    steps, money, energy = crafting_cost_effective(grade, state)

    was_equipped = 0
    for it in (item_a, item_b):
        for attr in _VALID_SLOT_ATTRS:
            if getattr(state.equipment, attr) is it:
                was_equipped += 1
                break

    return {
        'key_a': key_a, 'key_b': key_b,
        'item_type': item_type, 'characteristic': characteristic,
        'from_grade': grade, 'to_grade': next_grade,
        'qual_a': round(qa, 2), 'qual_b': round(qb, 2),
        'new_quality': new_quality,
        'new_bonus': GRADE_BONUS_VALUE[next_grade],
        'new_price': int(new_quality * GRADE_PRICE_MULTIPLIER[next_grade]),
        'cost_steps': steps, 'cost_money': money, 'cost_energy': energy,
        'can_afford': (state.steps.can_use >= steps and state.money >= money
                       and state.energy >= energy),
        'was_equipped': was_equipped,
    }


def _validate_and_apply_repair(state, item_key: str, percent) -> Optional[str]:
    """Resolve key → item → СТАРТ таймерного ремонта на `percent`% (clamp к
    max_affordable). Предмет уходит в кузницу, результат применит
    forge_check_done по таймеру. None при успехе, текст ошибки иначе,
    STALE_MARKER при concurrent save (4.59.4.2)."""
    from forge import max_repair_percent, start_repair_session

    if state.forge.active:
        return _forge_busy_text(state)
    item = _resolve_forge_item(state, item_key)
    if item is None:
        return 'Предмет не найден (список обновился) – обнови страницу.'
    if (item.get('quality') or [None])[0] is None:
        return 'Этот предмет нельзя ремонтировать.'
    try:
        pct = int(percent)
    except (ValueError, TypeError):
        return 'Процент должен быть целым числом.'
    if pct < 1:
        return 'Процент должен быть ≥ 1.'
    max_pct = max_repair_percent(state, item)
    if max_pct < 1:
        return 'Недостаточно ресурсов даже на 1% ремонта.'
    if pct > max_pct:
        pct = max_pct  # «Макс»-friendly: чиним на сколько хватает
    if not start_repair_session(state, item, pct):
        return 'Не удалось начать ремонт (ресурсы / уже идёт операция).'
    stale = _persist_and_handle_stale(endpoint='forge_repair')
    if stale:
        return STALE_MARKER
    return None


def _validate_and_apply_forge_wear(state, slot_attr: Optional[str]) -> Optional[str]:
    """Надеть готовый предмет прямо из кузницы (0.3.0m). Сохранение делает сам
    `forge.forge_wear_ready` (save-first, как финализатор); при конфликте он
    откатывается и ставит `finalize_stale` – ответ уйдёт stale-тостом."""
    from forge import forge_wear_ready
    slot = (slot_attr or '').strip() or None
    if slot is not None and slot not in _VALID_SLOT_ATTRS:
        return 'Неизвестный слот.'
    # Флаг мог остаться от прошлого финализатора – иначе обычный отказ («слот
    # занят») ушёл бы stale-тостом.
    state.finalize_stale = False
    err = forge_wear_ready(state, slot)
    if state.finalize_stale:
        # Ответ уходит stale-тостом мимо `_render_dashboard_or_stale` (он один
        # снимает флаг) – снимаем сами, иначе следующая страница показала бы
        # второе сообщение о перезагрузке. Запись о конфликте – как у остальных
        # действий (`_persist_and_handle_stale`).
        state.finalize_stale = False
        from history import log_event
        log_event('sync_conflict', source='web', diff='состояние обновилось',
                  endpoint='forge_wear_ready', choice='reload')
        return STALE_MARKER
    return err


def _validate_and_apply_craft(state, key_a: str, key_b: str) -> Optional[str]:
    """Resolve 2 ключа → СТАРТ таймерного крафта (heavy-валидация в
    start_craft_session). Источники уходят в кузницу, результат появится по
    таймеру. None при успехе (4.59.4.2)."""
    from forge import start_craft_session

    if state.forge.active:
        return _forge_busy_text(state)
    item_a = _resolve_forge_item(state, key_a)
    item_b = _resolve_forge_item(state, key_b)
    if item_a is None or item_b is None:
        return 'Предметы не найдены (список обновился) – обнови страницу.'
    if item_a is item_b:
        return 'Нужно выбрать два РАЗНЫХ предмета.'
    if start_craft_session(state, item_a, item_b) is None:
        return 'Крафт не удался – проверь грейд и ресурсы.'
    stale = _persist_and_handle_stale(endpoint='forge_craft')
    if stale:
        return STALE_MARKER
    return None


class ForgeRepairRequest(BaseModel):
    """Body для POST /api/forge/repair."""
    item_key: str = Field(..., description="`slot:<attr>` или `inv:<index>`")
    percent: int = Field(..., gt=0, description="Сколько % восстановить (clamp к max)")


class ForgeCraftRequest(BaseModel):
    """Body для POST /api/forge/craft — 2 ключа предметов одной группы."""
    item_a: str
    item_b: str


# ----- Web endpoints (Form, HTMX swap) -----

@app.post("/web/forge/repair", response_class=HTMLResponse)
async def web_forge_repair(request: Request, item_key: str = Form(...),
                           percent: str = Form(...)):
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_repair(state, item_key, percent)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, forge_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/forge/craft/preview", response_class=HTMLResponse)
async def web_forge_craft_preview(request: Request, item_a: str = Form(...),
                                  item_b: str = Form(...)):
    """Compute craft preview БЕЗ мутации → fragment с preview banner."""
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    preview = _build_craft_preview(state, item_a, item_b)
    if 'error' in preview:
        context = _dashboard_context(request, forge_error=preview['error'])
        return _render_dashboard_or_stale(request, "_status_fragment.html", context)
    context = _dashboard_context(request)
    context['forge_craft_preview'] = preview
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/forge/craft", response_class=HTMLResponse)
async def web_forge_craft(request: Request, item_a: str = Form(...),
                          item_b: str = Form(...)):
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_craft(state, item_a, item_b)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, forge_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


# ----- JSON API endpoints -----

class ForgeWearReadyRequest(BaseModel):
    """Body для POST /api/forge/wear_ready — слот нужен только кольцу."""
    slot_attr: Optional[str] = None


@app.post("/web/forge/wear_ready", response_class=HTMLResponse)
async def web_forge_wear_ready(request: Request, slot_attr: str = Form("")):
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_forge_wear(state, slot_attr)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, forge_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/api/forge/wear_ready")
async def api_forge_wear_ready(payload: ForgeWearReadyRequest):
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)
    err = _validate_and_apply_forge_wear(state, payload.slot_attr)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({"ok": True})


@app.post("/api/forge/repair")
async def api_forge_repair(payload: ForgeRepairRequest):
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)
    err = _validate_and_apply_repair(state, payload.item_key, payload.percent)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({
        "ok": True,
        "steps": state.steps.can_use,
        "money": state.money,
        "energy": state.energy,
    })


@app.post("/api/forge/craft")
async def api_forge_craft(payload: ForgeCraftRequest):
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)
    err = _validate_and_apply_craft(state, payload.item_a, payload.item_b)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({"ok": True})


# ===== 4.50.2 — Pending drop resolve (web) =====

class DropSellExistingRequest(BaseModel):
    """Body для POST /api/drop/sell_existing — индекс предмета в state.inventory.

    Индекс **0-based по списку state.inventory** (не по отсортированной view).
    Web-форма передаёт реальный индекс из исходного списка через `value=`
    атрибут кнопки — sort применяется только в template на отображение.
    """
    index: int = Field(..., ge=0, description="0-based индекс предмета в state.inventory")


def _validate_and_apply_drop_sell_existing(state, index: int) -> Optional[str]:
    """Resolve pending: продать предмет инвентаря по индексу + положить pending.

    Возвращает None при успехе, текст ошибки иначе. На успех — persist.
    """
    if state.pending_drop is None:
        return "Нет активной находки для resolve."
    if not (0 <= index < len(state.inventory)):
        return f"Неверный индекс предмета: {index} (инвентарь: {len(state.inventory)} предметов)."
    from inventory import _resolve_pending_drop_sell_existing
    _resolve_pending_drop_sell_existing(state, index)
    stale = _persist_and_handle_stale(endpoint='drop_sell_existing')
    if stale:
        return STALE_MARKER
    return None


def _validate_and_apply_drop_sell_new(state) -> Optional[str]:
    """Resolve pending: продать саму находку за base price.

    Возвращает None при успехе, текст ошибки иначе. На успех — persist.
    """
    if state.pending_drop is None:
        return "Нет активной находки для resolve."
    from inventory import _resolve_pending_drop_sell_new
    _resolve_pending_drop_sell_new(state)
    stale = _persist_and_handle_stale(endpoint='drop_sell_new')
    if stale:
        return STALE_MARKER
    return None


@app.post("/web/drop/sell_existing", response_class=HTMLResponse)
async def web_drop_sell_existing(request: Request, index: int = Form(...)):
    """Form-data resolve: продать предмет №index, положить pending."""
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")

    err = _validate_and_apply_drop_sell_existing(state, index)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, drop_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/drop/sell_new", response_class=HTMLResponse)
async def web_drop_sell_new(request: Request):
    """Form-data resolve: продать находку за base price."""
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")

    err = _validate_and_apply_drop_sell_new(state)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, drop_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


def _pending_drop_snapshot(state) -> Optional[dict]:
    """Минимальный JSON-snapshot pending_drop для API ответа."""
    if state.pending_drop is None:
        return None
    p = state.pending_drop

    def _first(values):
        return values[0] if values else None

    return {
        "type": _first(p.get("item_type")),
        "grade": _first(p.get("grade")),
        "characteristic": _first(p.get("characteristic")),
        "bonus": _first(p.get("bonus")),
        "quality": _first(p.get("quality")),
        "price": _first(p.get("price")),
    }


@app.post("/api/drop/sell_existing")
async def api_drop_sell_existing(payload: DropSellExistingRequest):
    """JSON resolve: продать предмет №index, положить pending."""
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)

    err = _validate_and_apply_drop_sell_existing(state, payload.index)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({
        "ok": True,
        "money": state.money,
        "inventory_size": len(state.inventory),
        "pending_drop": _pending_drop_snapshot(state),
    })


@app.post("/api/drop/sell_new")
async def api_drop_sell_new():
    """JSON resolve: продать находку за base price."""
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)

    err = _validate_and_apply_drop_sell_new(state)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err is not None:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({
        "ok": True,
        "money": state.money,
        "inventory_size": len(state.inventory),
        "pending_drop": _pending_drop_snapshot(state),
    })


# ============================================================================
# 4.62.7 — Triumphs Web UI (Pinned banner + Unclaimed banner + Title badge +
# Main section с categories/seals + backfill button).
# Полная архитектура: docs/triumphs.md.
# ============================================================================

_PINNED_CAP_WEB = 3


def _build_triumphs_view(state) -> dict:
    """Pre-computed view для Triumphs section + top banners + title badge.

    Возвращает dict с подразделами:
    - `score`, `title` — общая инфа
    - `unclaimed` — {count, sample_names (≤3), more} для banner
    - `pinned_rows` — list[dict] для pinned banner (≤3)
    - `pin_cap_reached: bool` — disable новых pin кнопок
    - `categories` — list[dict] с triumph'ами per category (с pin/unclaimed
      flags + progress)
    - `seals` — list[dict] (5 seals со статусом + worn flag)
    - `cat_count_done`, `cat_count_total` — для header'а

    Каждый triumph row уже включает `progress_pct`, `is_pinned`,
    `has_unclaimed`, `unclaimed_count` для template (zero-logic в Jinja).
    """
    from triumphs import (
        get_progress, get_unclaimed_for, is_seal_unlocked, total_score,
        next_unclaimed_tier,
    )
    from triumphs_data import CATEGORIES, SEALS, TRIUMPHS

    pinned_ids = list(state.pinned_triumphs or [])
    unclaimed = list(state.unclaimed_unlocks or [])

    # Pinned rows (≤3, skip orphan ids).
    pinned_rows = []
    for tid in pinned_ids[:_PINNED_CAP_WEB]:
        if tid not in TRIUMPHS:
            continue
        p = get_progress(state, tid)
        if p is None:
            continue
        pinned_rows.append({
            'id': tid,
            'name': p['name'],
            'current_tier': p['current_tier'],
            'total_tiers': p['total_tiers'],
            'current_value': p['current_value'],
            'next_threshold': p['next_threshold'],
            'progress_pct': p['progress_pct'],
            'is_capstone': p['is_capstone'],
            'has_unclaimed': len(get_unclaimed_for(state, tid)) > 0,
        })

    # Unclaimed banner — count + первые 3 имени.
    seen: list[tuple] = []
    for entry in unclaimed:
        tid = entry.get('triumph_id')
        kind = entry.get('kind', 'triumph')
        if not tid or (tid, kind) in seen:
            continue
        seen.append((tid, kind))
    sample_names = []
    for tid, kind in seen[:3]:
        if kind == 'seal':
            name = str(SEALS.get(tid, {}).get('name', tid)) + ' (Seal)'
        else:
            name = str(TRIUMPHS.get(tid, {}).get('name', tid))
        sample_names.append(name)
    # Текст плашки (0.3.0b). Раньше — «N закрытых не собрано» и голое название:
    # непонятно новичку и неверно для единицы («1 закрытых»). Теперь заголовок
    # без числа в косвенном падеже, а у одного достижения — какая ступень и за что.
    from triumphs_data import TRIUMPH_DESCRIPTIONS
    # У одного достижения название, ступень и раздел отдаются отдельно: новый
    # интерфейс показывает их «наградой» – медаль раздела и крупное название
    # (решение владельца 09.12.2026), старый – одной строкой `line`.
    award_name = award_tier = award_category = ''
    # Ступень по частям – новый интерфейс выделяет числа жирным.
    award_tier_word = award_tier_nums = ''
    award_tier_total = 0
    if len(seen) == 1:
        only_id, only_kind = seen[0]
        headline = 'Достижение выполнено'
        if only_kind == 'seal':
            award_name = f"Печать «{SEALS.get(only_id, {}).get('name', only_id)}»"
            award_category = str(only_id)               # печать называется по разделу
            line = award_name
            desc = 'Все достижения раздела пройдены до конца'
        else:
            spec = TRIUMPHS.get(only_id, {})
            tiers = sorted(int(e.get('tier') or 0) for e in unclaimed
                           if e.get('triumph_id') == only_id and e.get('kind', 'triumph') == 'triumph')
            which = (f'ступень {tiers[0]}' if len(tiers) == 1 else f'ступени {tiers[0]}–{tiers[-1]}') if tiers else ''
            total = len(spec.get('tiers') or [])
            award_name = str(spec.get('name', only_id))
            award_tier = which + (f' из {total}' if which and total else '')
            if tiers:
                award_tier_word = 'ступень' if len(tiers) == 1 else 'ступени'
                award_tier_nums = str(tiers[0]) if len(tiers) == 1 else f'{tiers[0]}–{tiers[-1]}'
                award_tier_total = total
            award_category = str(spec.get('category', ''))
            line = award_name + (f' – {award_tier}' if award_tier else '')
            desc = str(TRIUMPH_DESCRIPTIONS.get(only_id, ''))
    else:
        headline = f'Выполнено достижений: {len(seen)}'
        more = max(0, len(seen) - 3)
        line = ', '.join(sample_names) + (f' и ещё {more}' if more else '')
        desc = ''
    unclaimed_view = {
        'count': len(unclaimed),
        'sample_names': sample_names,
        'more': max(0, len(seen) - 3),
        'headline': headline, 'line': line, 'desc': desc,
        'award_name': award_name, 'award_tier': award_tier, 'award_category': award_category,
        'award_tier_word': award_tier_word, 'award_tier_nums': award_tier_nums,
        'award_tier_total': award_tier_total,
    }

    # Categories — sub-collapsibles в main section.
    present_cats = {spec.get('category', 'misc') for spec in TRIUMPHS.values()}
    ordered_cats = sorted(
        present_cats,
        key=lambda c: CATEGORIES.get(c, {}).get('order', 999),
    )
    categories_view = []
    for cat_key in ordered_cats:
        cat_meta = CATEGORIES.get(cat_key, {})
        # Порядок — как в каталоге (0.2.9a): он выстроен по смыслу — части от
        # простого к сложному, общие в конце. Раньше сортировали по id.
        triumph_ids = [
            tid for tid, spec in TRIUMPHS.items()
            if spec.get('category') == cat_key
        ]
        triumphs_list = []
        unlocked_count = 0
        # 4.62.7.2 — Tier-level counts (vs triumph-level в `unlocked`/`total`).
        # 4.62.7.3 (refinement 25.05.2026): теперь считаем **claimed** tiers
        # (= unlocked - unclaimed), не просто unlocked. User feedback:
        # «логичнее показывать 0/5 пока не собрал». Когда игрок claim'нет —
        # count растёт. Match с UX: ✨ marker сигналит «есть несобранные»,
        # number растёт по мере acknowledge.
        claimed_tiers_count = 0
        total_tiers_count = 0
        for tid in triumph_ids:
            p = get_progress(state, tid)
            if p is None:
                continue
            if p['current_tier'] > 0:
                unlocked_count += 1
            unclaimed_count = len(get_unclaimed_for(state, tid))
            # Claimed = unlocked - unclaimed. Negative impossible
            # (clamp 0 как safety если данные неконсистентны).
            claimed_for_triumph = max(0, p['current_tier'] - unclaimed_count)
            claimed_tiers_count += claimed_for_triumph
            total_tiers_count += p['total_tiers']
            triumphs_list.append({
                'id': tid,
                'name': p['name'],
                'current_tier': p['current_tier'],
                'total_tiers': p['total_tiers'],
                'current_value': p['current_value'],
                'next_threshold': p['next_threshold'],
                'progress_pct': p['progress_pct'],
                'is_capstone': p['is_capstone'],
                'is_pinned': tid in pinned_ids,
                'has_unclaimed': unclaimed_count > 0,
                'unclaimed_count': unclaimed_count,
                # 4.62.7.1 — Per-tier claim button label.
                'next_unclaimed_tier': next_unclaimed_tier(state, tid),
            })
        categories_view.append({
            'key': cat_key,
            'label': cat_meta.get('label', cat_key.title()),
            'unlocked': unlocked_count,
            'total': len(triumph_ids),
            # 4.62.7.2/3 — Claimed tier progress (= unlocked - unclaimed)
            # used в category label. Растёт по мере того как игрок click'ает
            # claim buttons. Total = max possible tiers в категории.
            # Field name `unlocked_tiers` kept для backwards-compat с template,
            # но semantic теперь "claimed" (см. comment выше).
            'unlocked_tiers': claimed_tiers_count,
            'total_tiers': total_tiers_count,
            'has_unclaimed': any(t['has_unclaimed'] for t in triumphs_list),
            'triumphs': triumphs_list,
        })

    # Seals — sub-section. Order по CATEGORIES.
    seals_list = []
    for cat_key in sorted(
        SEALS.keys(),
        key=lambda c: CATEGORIES.get(c, {}).get('order', 999),
    ):
        meta = SEALS[cat_key]
        cat_triumph_ids = [
            tid for tid, spec in TRIUMPHS.items()
            if spec.get('category') == cat_key
        ]
        total_t = len(cat_triumph_ids)
        capstone_count = sum(
            1 for tid in cat_triumph_ids
            if int(state.triumphs.get(tid, {}).get('tier', 0))
            >= len(TRIUMPHS[tid].get('tiers', []))
            and len(TRIUMPHS[tid].get('tiers', [])) > 0
        )
        is_unlocked = is_seal_unlocked(state, cat_key)
        is_worn = (state.title == meta['name'])
        seals_list.append({
            'cat_key': cat_key,
            'name': meta['name'],
            'icon': meta['icon'],
            'is_unlocked': is_unlocked,
            'is_worn': is_worn,
            # 6.19 — печать ждёт сбора (в очереди есть запись kind='seal').
            'unclaimed': any(
                e.get('kind') == 'seal' and e.get('triumph_id') == cat_key
                for e in (state.unclaimed_unlocks or [])
            ),
            'capstones_count': capstone_count,
            'total_triumphs': total_t,
        })

    cat_count_done = sum(
        1 for c in categories_view if c['unlocked'] == c['total']
    )
    seals_unlocked = sum(1 for s in seals_list if s['is_unlocked'])
    # 4.62.7.2 — Sum tier unlocks across categories (для top header label).
    total_tier_unlocks = sum(c['unlocked_tiers'] for c in categories_view)
    total_tier_slots = sum(c['total_tiers'] for c in categories_view)

    return {
        'score': total_score(state),
        'title': state.title,
        'unclaimed': unclaimed_view,
        'pinned_rows': pinned_rows,
        'pin_cap_reached': len(pinned_ids) >= _PINNED_CAP_WEB,
        'categories': categories_view,
        'seals': seals_list,
        'cat_count_done': cat_count_done,
        'cat_count_total': len(categories_view),
        'seals_unlocked': seals_unlocked,
        'seals_total': len(seals_list),
        # 4.62.7.2 — Granular tier counts для top header.
        'total_tier_unlocks': total_tier_unlocks,
        'total_tier_slots': total_tier_slots,
        'has_pinned': len(pinned_rows) > 0,
        # 4.62.7.6 — баннер скрыт, если игрок dismiss'нул его на текущий игровой
        # день (state.unclaimed_banner_dismissed_date == date_last_enter). На
        # rollover date_last_enter меняется → баннер сам возвращается.
        'has_unclaimed': len(unclaimed) > 0 and
            state.unclaimed_banner_dismissed_date != state.date_last_enter,
    }


# --- Pydantic models ---

class TriumphPinRequest(BaseModel):
    triumph_id: str


class TriumphClaimRequest(BaseModel):
    triumph_id: str
    kind: str = 'triumph'


class TriumphSealRequest(BaseModel):
    cat_key: str


# --- Validate-and-apply helpers ---

def _validate_and_apply_pin(state, triumph_id: str) -> Optional[str]:
    """Toggle pin. Cap 3 enforced. Returns error text, STALE_MARKER, или None.

    Web behavior: при cap 3 и попытке pin 4-го → returns error (UI button
    должен быть disabled, но safety net на server side). Smart-replace
    остаётся только в CLI.
    """
    from triumphs_data import TRIUMPHS
    if triumph_id not in TRIUMPHS:
        return f'Неизвестный triumph: {triumph_id}'
    pinned = list(state.pinned_triumphs or [])
    if triumph_id in pinned:
        pinned.remove(triumph_id)
    else:
        if len(pinned) >= _PINNED_CAP_WEB:
            return (f'У тебя уже {_PINNED_CAP_WEB} закреплено. '
                    f'Сначала открепи что-то.')
        pinned.append(triumph_id)
    state.pinned_triumphs = pinned
    stale = _persist_and_handle_stale(endpoint='triumph_pin')
    if stale:
        return STALE_MARKER
    return None


def _validate_and_apply_claim(state, triumph_id: str, kind: str) -> Optional[str]:
    """4.62.7.1 — Claim **один** (oldest) unclaimed tier для triumph'а+kind.

    Per-tier acknowledge pattern. UI имеет одну кнопку «[✓ Собрать tier N]»,
    клик → claim ONE tier → re-render показывает next tier (если ещё есть).
    Бывший batch-clear переведён на `claim_one_tier` (engine helper остался
    `claim_triumph` для backwards-compat / [a] Собрать всё).
    """
    from triumphs import claim_one_tier
    if kind not in ('triumph', 'seal'):
        return f'Неизвестный kind: {kind}'
    entry = claim_one_tier(state, triumph_id, kind=kind)
    if entry is None:
        return f'Нечего собирать (нет unclaimed entries для {triumph_id}).'
    stale = _persist_and_handle_stale(endpoint='triumph_claim')
    if stale:
        return STALE_MARKER
    return None


def _validate_and_apply_claim_all(state) -> Optional[str]:
    from triumphs import claim_all
    count = claim_all(state)
    if count == 0:
        return 'Нечего собирать (queue пустой).'
    stale = _persist_and_handle_stale(endpoint='triumph_claim_all')
    if stale:
        return STALE_MARKER
    return None


def _validate_and_apply_dismiss_unclaimed(state) -> Optional[str]:
    """4.62.7.6 — скрыть unclaimed-баннер на текущий игровой день (серверный
    dismiss, переживает refresh + синкается). Ставим dismissed_date =
    date_last_enter; на rollover дата изменится → баннер сам вернётся.
    Persist в Sheets (раз в день)."""
    state.unclaimed_banner_dismissed_date = state.date_last_enter
    stale = _persist_and_handle_stale(endpoint='triumph_dismiss_unclaimed')
    if stale:
        return STALE_MARKER
    return None


def _validate_and_apply_seal_toggle(state, cat_key: str) -> Optional[str]:
    """Toggle title: wear / take off."""
    from triumphs import is_seal_unlocked, set_title
    from triumphs_data import SEALS
    if cat_key not in SEALS:
        return f'Неизвестный seal: {cat_key}'
    if not is_seal_unlocked(state, cat_key):
        return 'Seal ещё не открыт (нужно capstone’нуть все triumph’ы категории).'
    name = SEALS[cat_key]['name']
    if state.title == name:
        set_title(state, None)
    else:
        set_title(state, name)
    stale = _persist_and_handle_stale(endpoint='triumph_seal_toggle')
    if stale:
        return STALE_MARKER
    return None


def _validate_and_apply_backfill_sheets(state) -> Optional[str]:
    """4.62.6 — Manual Sheets cross-device backfill из web UI."""
    from triumphs import backfill_from_sheets_history
    feedback = backfill_from_sheets_history(state)
    if feedback is None:
        return ('Sheets недоступен или history пустой. '
                'Попробуй позже или используй CLI [r] re-sync local.')
    # 6.16: пустой feedback ({}) — «добавить нечего», это не ошибка. Сохраняем
    # всё равно: пересчёт мог добавить ступени в очередь сбора / longest_shift.
    stale = _persist_and_handle_stale(endpoint='triumph_backfill')
    if stale:
        return STALE_MARKER
    return None


# --- Web endpoints (Form, HTMX swap) ---

@app.post("/web/triumphs/pin", response_class=HTMLResponse)
async def web_triumphs_pin(request: Request, triumph_id: str = Form(...)):
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_pin(state, triumph_id)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, triumphs_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/triumphs/claim", response_class=HTMLResponse)
async def web_triumphs_claim(request: Request,
                             triumph_id: str = Form(...),
                             kind: str = Form('triumph')):
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_claim(state, triumph_id, kind)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, triumphs_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/triumphs/claim_all", response_class=HTMLResponse)
async def web_triumphs_claim_all(request: Request):
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_claim_all(state)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, triumphs_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/triumphs/dismiss_unclaimed", response_class=HTMLResponse)
async def web_triumphs_dismiss_unclaimed(request: Request):
    """4.62.7.6 — крестик «скрыть на сегодня» для unclaimed-баннера (серверно)."""
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_dismiss_unclaimed(state)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, triumphs_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/triumphs/seal_toggle", response_class=HTMLResponse)
async def web_triumphs_seal_toggle(request: Request, cat_key: str = Form(...)):
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_seal_toggle(state, cat_key)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, triumphs_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


@app.post("/web/triumphs/backfill_sheets", response_class=HTMLResponse)
async def web_triumphs_backfill(request: Request):
    state = game.state
    if state is None:
        raise HTTPException(status_code=503, detail="state not initialized")
    err = _validate_and_apply_backfill_sheets(state)
    if err == STALE_MARKER:
        return _stale_response()
    context = _dashboard_context(request, triumphs_error=err)
    return _render_dashboard_or_stale(request, "_status_fragment.html", context)


# --- API mirrors (JSON) ---

@app.post("/api/triumphs/pin")
async def api_triumphs_pin(req: TriumphPinRequest):
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)
    err = _validate_and_apply_pin(state, req.triumph_id)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({"ok": True, "pinned": list(state.pinned_triumphs or [])})


@app.post("/api/triumphs/claim")
async def api_triumphs_claim(req: TriumphClaimRequest):
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)
    err = _validate_and_apply_claim(state, req.triumph_id, req.kind)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({
        "ok": True,
        "unclaimed_count": len(state.unclaimed_unlocks or []),
    })


@app.post("/api/triumphs/claim_all")
async def api_triumphs_claim_all():
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)
    err = _validate_and_apply_claim_all(state)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({"ok": True, "unclaimed_count": 0})


@app.post("/api/triumphs/seal_toggle")
async def api_triumphs_seal_toggle(req: TriumphSealRequest):
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)
    err = _validate_and_apply_seal_toggle(state, req.cat_key)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({"ok": True, "title": state.title})


@app.post("/api/triumphs/backfill_sheets")
async def api_triumphs_backfill():
    state = game.state
    if state is None:
        return JSONResponse({"ok": False, "error": "state not initialized"}, status_code=503)
    err = _validate_and_apply_backfill_sheets(state)
    if err == STALE_MARKER:
        return _stale_json_response()
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=422)
    return JSONResponse({
        "ok": True,
        "unclaimed_count": len(state.unclaimed_unlocks or []),
    })
