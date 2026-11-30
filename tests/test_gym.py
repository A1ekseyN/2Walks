"""Тесты gym.py после миграции на GameState (Phase 4 задачи 1.1, commit 3)."""

from datetime import datetime, timedelta

import pytest

from state import GameState
from gym import (
    _next_skill_level,
    _training_cost,
    _apply_speed_bonus,
    format_lvl_up_info,
    Skill_Training,
    skill_training_check_done,
)


# ----- _next_skill_level -----
# В 0.2.1g (4.48.4.1) удалён off-by-one helper `_energy_max_skill_level` —
# теперь все 8 навыков читаются единообразно через `getattr(state.gym, key) + 1`.

def test_next_skill_level_for_stamina():
    state = GameState.default_new_game()
    state.gym.stamina = 4
    assert _next_skill_level(state, 'stamina') == 5


def test_next_skill_level_for_energy_max_skill():
    """После унификации в 0.2.1g — energy_max_skill через тот же путь."""
    state = GameState.default_new_game()
    state.gym.energy_max_skill = 15
    assert _next_skill_level(state, 'energy_max_skill') == 16


# ----- _training_cost -----

def test_training_cost_lookup():
    state = GameState.default_new_game()
    state.gym.stamina = 0  # Уровень 0 → next = 1
    cost = _training_cost(state, 'stamina')
    assert cost == {'steps': 1000, 'energy': 5, 'money': 10, 'time': 5}


# ----- _apply_speed_bonus -----

def test_apply_speed_bonus_zero():
    state = GameState.default_new_game()
    assert _apply_speed_bonus(60, state) == 60


def test_apply_speed_bonus_with_skill():
    state = GameState.default_new_game()
    state.gym.speed_skill = 10
    # 60 - (60/100)*10 = 54
    assert _apply_speed_bonus(60, state) == 54.0


# ----- format_lvl_up_info -----

def test_format_lvl_up_info_contains_cost_marks():
    state = GameState.default_new_game()
    state.gym.stamina = 0
    out = format_lvl_up_info(state, 'stamina')
    assert '🏃' in out
    assert '🔋' in out
    assert '💰' in out
    assert '🕑' in out
    assert '1,000' in out  # 1000 шагов на 1 уровень stamina


# ----- Skill_Training.check_requirements -----

def test_check_requirements_pass(capsys):
    state = GameState.default_new_game()
    state.gym.stamina = 0
    state.steps.can_use = 10000
    state.energy = 50
    state.money = 100

    st = Skill_Training(state=state, name='stamina')
    assert st.check_requirements() is True
    assert 'успешна' in capsys.readouterr().out


def test_check_requirements_fail_insufficient_steps(monkeypatch, capsys):
    """Недостаточно шагов → False, gym_menu вызывается (мокаем input)."""
    monkeypatch.setattr('builtins.input', lambda *a, **k: '0')
    state = GameState.default_new_game()
    state.gym.stamina = 0
    state.steps.can_use = 100  # < 1000 нужных
    state.energy = 50
    state.money = 100

    st = Skill_Training(state=state, name='stamina')
    assert st.check_requirements() is False
    assert 'не достаточно ресурсов' in capsys.readouterr().out.lower()


# ----- Skill_Training.start_skill_training -----

def test_gym_menu_recovers_from_invalid_input_without_recursion(monkeypatch, capsys):
    """1.5.6 regression: gym_menu использует while True вместо рекурсии.
    Серия невалидов → '0' (выход) — должна отработать без RecursionError."""
    from gym import gym_menu
    inputs = iter(['xxx', '99', 'абвгд', '', '0'])
    monkeypatch.setattr('builtins.input', lambda *a, **k: next(inputs))
    state = GameState.default_new_game()
    gym_menu(state)  # должна корректно вернуться без RecursionError
    out = capsys.readouterr().out
    # Меню перерисовывалось несколько раз (минимум 1 раз — кейс старт +
    # 4 невалида = 5 раз).
    assert out.count('Спортзал') >= 4


def test_start_skill_training_spends_resources_and_sets_timer(capsys):
    state = GameState.default_new_game()
    state.gym.stamina = 0
    state.steps.can_use = 10000
    state.steps.used = 0
    state.steps.total_used = 0
    state.energy = 50
    state.money = 100

    st = Skill_Training(state=state, name='stamina')
    st.start_skill_training()

    # Уровень stamina ещё не повышен (это финализатор делает), но ресурсы списаны.
    cost = {'steps': 1000, 'energy': 5, 'money': 10}
    assert state.steps.can_use == 10000 - cost['steps']
    assert state.steps.used == cost['steps']
    assert state.steps.total_used == cost['steps']
    assert state.energy == 50 - cost['energy']
    assert state.money == 100 - cost['money']
    assert state.training.active is True
    assert state.training.skill_name == 'stamina'
    assert state.training.time_end is not None


# ----- skill_training_check_done -----

def test_skill_training_check_done_timer_not_expired_no_op():
    state = GameState.default_new_game()
    state.training.active = True
    state.training.skill_name = 'stamina'
    state.training.time_end = datetime.now() + timedelta(minutes=10)
    state.gym.stamina = 3

    skill_training_check_done(state)

    # Уровень не повышен, сессия не очищена.
    assert state.training.active is True
    assert state.gym.stamina == 3


def test_skill_training_check_done_timer_expired_levels_up(monkeypatch, capsys):
    """По таймеру повышается уровень, чистится сессия, save_characteristic вызывается."""
    saves = []
    monkeypatch.setattr('gym.save_characteristic',
                        lambda: (saves.append(True), "OK")[1])

    state = GameState.default_new_game()
    state.training.active = True
    state.training.skill_name = 'stamina'
    state.training.time_end = datetime.now() - timedelta(seconds=1)
    state.gym.stamina = 3

    skill_training_check_done(state)

    assert state.gym.stamina == 4
    assert state.training.active is False
    assert state.training.skill_name is None
    assert state.training.time_end is None
    assert len(saves) == 1
    assert state.finalize_stale is False
    assert 'улучшен до 4' in capsys.readouterr().out


def test_skill_training_check_done_stale_rollback(monkeypatch, capsys):
    """4.48.5.1 (0.2.5a): STALE → skill-up откатан, training остаётся активным,
    log_event не фаерился, state.finalize_stale=True."""
    log_events = []
    monkeypatch.setattr('gym.save_characteristic', lambda: "STALE")
    monkeypatch.setattr('history.log_event', lambda *a, **k: log_events.append((a, k)))

    state = GameState.default_new_game()
    state.training.active = True
    state.training.skill_name = 'stamina'
    end_ts = datetime.now() - timedelta(seconds=1)
    state.training.time_end = end_ts
    state.gym.stamina = 3

    skill_training_check_done(state)

    # Rollback — skill не повышен, training активен.
    assert state.gym.stamina == 3
    assert state.training.active is True
    assert state.training.skill_name == 'stamina'
    assert state.training.time_end == end_ts
    # Флаг STALE поднят.
    assert state.finalize_stale is True
    # log_event не фаерился.
    assert log_events == []
    # Warning напечатан, «улучшен» НЕ напечатано.
    out = capsys.readouterr().out
    assert 'STALE' in out
    assert 'улучшен' not in out
    # 4.48.12 — на STALE web-уведомление НЕ добавлено.
    assert state.session_events == []


def test_skill_training_check_done_ok_pushes_session_event(monkeypatch):
    """4.48.12 — на OK commit добавляется web-уведомление skill_upgraded
    с честным from→to."""
    monkeypatch.setattr('gym.save_characteristic', lambda: "OK")
    state = GameState.default_new_game()
    state.training.active = True
    state.training.skill_name = 'stamina'
    state.training.time_end = datetime.now() - timedelta(seconds=1)
    state.gym.stamina = 5

    skill_training_check_done(state)

    assert len(state.session_events) == 1
    ev = state.session_events[0]
    assert ev['kind'] == 'skill_upgraded'
    assert ev['skill'] == 'stamina'
    assert ev['from_level'] == 5
    assert ev['to_level'] == 6


# ----- 6.28 (0.2.7m): навык на максимуме таблицы (30) не роняет Спортзал -----

def _all_gym_skill_fields(state):
    from dataclasses import fields
    return [f.name for f in fields(state.gym) if isinstance(getattr(state.gym, f.name), int)]


def test_gym_menu_renders_with_skill_at_max(monkeypatch, capsys):
    """Один навык на 30-м уровне: меню рендерится целиком (раньше KeyError: 31),
    у навыка метка «максимум», остальные показывают цену."""
    from gym import gym_menu
    monkeypatch.setattr('builtins.input', lambda *a, **k: '0')
    state = GameState.default_new_game()
    state.gym.stamina = 30
    gym_menu(state)
    out = capsys.readouterr().out
    assert 'максимум (30 lvl)' in out
    assert out.count('максимум (30 lvl)') == 1
    assert 'Speed' in out
    # У навыка на максимуме показывается текущий уровень 30, а не «31 lvl».
    import re
    plain = re.sub(r'\x1b\[[0-9;]*m', '', out)
    assert re.search(r'Stamina:\s+30 lvl \(максимум', plain)
    assert '31 lvl' not in plain


def test_gym_menu_renders_with_all_skills_at_max(monkeypatch, capsys):
    from gym import gym_menu
    monkeypatch.setattr('builtins.input', lambda *a, **k: '0')
    state = GameState.default_new_game()
    for name in _all_gym_skill_fields(state):
        setattr(state.gym, name, 30)
    gym_menu(state)
    assert 'максимум (30 lvl)' in capsys.readouterr().out


def test_gym_menu_selecting_maxed_skill_does_not_start_training(monkeypatch, capsys):
    """Выбор навыка на максимуме: сообщение, тренировка не стартует, ресурсы целы."""
    from gym import gym_menu
    inputs = iter(['1', '0'])          # 1 = Stamina, затем выход
    monkeypatch.setattr('builtins.input', lambda *a, **k: next(inputs))
    state = GameState.default_new_game()
    state.gym.stamina = 30
    state.steps.can_use, state.energy, state.money = 1_000_000, 500, 100_000.0
    gym_menu(state)
    assert 'достиг максимального уровня (30)' in capsys.readouterr().out
    assert not state.training.active
    assert state.steps.can_use == 1_000_000 and state.money == 100_000.0


def test_training_cost_and_requirements_at_max(capsys):
    from gym import Skill_Training, _is_skill_maxed, _training_cost, format_lvl_up_info, get_lvl_up_info
    state = GameState.default_new_game()
    state.gym.energy_max_skill = 30
    state.steps.can_use, state.energy, state.money = 1_000_000, 500, 100_000.0
    assert _training_cost(state, 'energy_max_skill') is None     # как web: кап 30, без экстраполяции
    assert _is_skill_maxed(state, 'energy_max_skill')
    assert 'максимум' in format_lvl_up_info(state, 'energy_max_skill')
    assert 'максимум' in get_lvl_up_info('energy_max_skill', 31, state)
    training = Skill_Training(state=state, name='energy_max_skill')
    assert training.check_requirements() is False
    training.start_skill_training()                              # no-op, без KeyError
    assert not state.training.active
    assert state.steps.can_use == 1_000_000


def test_skill_at_29_still_trainable():
    from gym import _is_skill_maxed, _training_cost
    from skill_training_data import MAX_GYM_SKILL_LEVEL, skill_training_table
    state = GameState.default_new_game()
    state.gym.stamina = 29
    assert MAX_GYM_SKILL_LEVEL == 30
    assert _training_cost(state, 'stamina') is skill_training_table[30]
    assert not _is_skill_maxed(state, 'stamina')


def test_check_requirements_shortfall_lists_only_missing_resources(capsys):
    """Ровно достаточный ресурс не печатается как «Не хватает - 0»."""
    from gym import Skill_Training, _training_cost
    state = GameState.default_new_game()
    cost = _training_cost(state, 'stamina')
    state.steps.can_use = cost['steps']          # ровно хватает
    state.energy = 0                             # не хватает
    state.money = 1_000_000.0
    assert Skill_Training(state=state, name='stamina').check_requirements() is False
    out = capsys.readouterr().out
    assert '🔋: Не хватает' in out
    assert '🏃: Не хватает' not in out and '💰: Не хватает' not in out


def test_start_skill_training_without_resources_does_not_start():
    """6.13.6 — try_spend вернул False → тренировка не стартует бесплатно."""
    from gym import Skill_Training
    state = GameState.default_new_game()
    state.steps.can_use, state.energy, state.money = 0, 0, 0.0
    Skill_Training(state=state, name='stamina').start_skill_training()
    assert not state.training.active


def test_is_skill_maxed_only_above_table_max():
    """Отрицательное значение навыка (битый сейв) — не «максимум»."""
    from gym import _is_skill_maxed
    state = GameState.default_new_game()
    state.gym.stamina = -1
    assert not _is_skill_maxed(state, 'stamina')
    state.gym.stamina = 30
    assert _is_skill_maxed(state, 'stamina')
