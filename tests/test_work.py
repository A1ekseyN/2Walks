"""Тесты work.py после миграции на GameState (Phase 4 задачи 1.1, commit 3)."""

from datetime import datetime, timedelta

import pytest

from state import GameState
from work import Work, work_check_done, _speed_bonus_pct


# ----- _speed_bonus_pct -----

def test_speed_bonus_pct_sums_skill_equipment_level():
    state = GameState.default_new_game()
    state.gym.speed_skill = 5
    state.char_level.skill_speed = 3
    state.equipment.head = {
        'characteristic': ['speed_skill'], 'bonus': [2], 'item_name': ['x'],
        'item_type': ['x'], 'grade': ['a-grade'], 'quality': [50.0], 'price': [50],
    }
    assert _speed_bonus_pct(state) == 10


# ----- Work.__init__ -----

def test_work_init_uses_state_for_move_optimization():
    state = GameState.default_new_game()
    state.gym.move_optimization_work = 50  # 50% reduction
    w = Work(state)
    # watchman: base 200, reduced by 50% → 100
    assert w.work_requirements['watchman']['steps'] == 100
    assert w.work_requirements['factory']['steps'] == 250


# ----- Work.check_requirements -----

def test_check_requirements_starts_work_session():
    state = GameState.default_new_game()
    state.gym.move_optimization_work = 0
    state.steps.can_use = 1000
    state.energy = 50
    state.money = 0

    w = Work(state)
    result = w.check_requirements('watchman', working_hours=2)

    assert result is True
    # 2 часа × 200 шагов = 400, 2 × 4 энергии = 8
    assert state.steps.can_use == 1000 - 400
    assert state.energy == 50 - 8
    assert state.work.active is True
    assert state.work.work_type == 'watchman'
    assert state.work.hours == 2
    assert state.work.salary == 2
    assert state.work.end is not None


def test_check_requirements_insufficient_resources_no_session(capsys):
    state = GameState.default_new_game()
    state.gym.move_optimization_work = 0
    state.steps.can_use = 100  # Недостаточно для 1 часа watchman (200)
    state.energy = 50

    w = Work(state)
    result = w.check_requirements('watchman', working_hours=1)

    assert result is False
    assert state.work.active is False
    assert state.steps.can_use == 100  # Не списано
    # Сообщение показывает конкретный дефицит (нужно/есть), а не заглушку.
    out = capsys.readouterr().out
    assert 'Не хватает ресурсов' in out
    assert '🏃 нужно 200 (есть 100)' in out


def test_check_requirements_zero_hours_returns_false():
    state = GameState.default_new_game()
    w = Work(state)
    assert w.check_requirements('watchman', working_hours=0) is False


def test_check_requirements_extends_existing_session():
    """Если уже работаем — добавляются часы к существующей сессии."""
    state = GameState.default_new_game()
    state.gym.move_optimization_work = 0
    state.steps.can_use = 5000
    state.energy = 50
    state.work.active = True
    state.work.work_type = 'watchman'
    state.work.hours = 3
    state.work.start = datetime.now()
    state.work.end = datetime.now() + timedelta(hours=1)
    state.work.salary = 2

    w = Work(state)
    w.check_requirements('watchman', working_hours=2)

    # Часы накапливаются: было 3, добавили 2 → 5.
    assert state.work.hours == 5


# ----- work_check_done -----

def test_work_check_done_timer_not_expired_no_op():
    state = GameState.default_new_game()
    state.work.active = True
    state.work.work_type = 'factory'
    state.work.salary = 5
    state.work.hours = 4
    state.work.end = datetime.now() + timedelta(hours=1)
    state.money = 100

    work_check_done(state)

    # Зарплата не выплачена, сессия активна.
    assert state.work.active is True
    assert state.money == 100


def test_work_check_done_timer_expired_pays_and_clears(monkeypatch, capsys):
    """По таймеру выплачивается зарплата, сессия очищается, save вызывается."""
    saves = []
    monkeypatch.setattr('work.save_characteristic',
                        lambda: (saves.append(True), "OK")[1])

    state = GameState.default_new_game()
    state.work.active = True
    state.work.work_type = 'factory'
    state.work.salary = 5
    state.work.hours = 4
    state.work.start = datetime.now() - timedelta(hours=2)
    state.work.end = datetime.now() - timedelta(seconds=1)
    state.money = 100

    work_check_done(state)

    # 5 × 4 = 20 → +20 к money.
    assert state.money == 120
    assert state.work.active is False
    assert state.work.work_type is None
    assert state.work.hours == 0
    assert state.work.end is None
    assert state.work.start is None
    assert len(saves) == 1
    assert state.finalize_stale is False
    out = capsys.readouterr().out
    assert 'заработали' in out.lower()
    assert '4ч' in out  # формат отработанного времени (< 1 дня; colorama между «за» и «4ч»)


def test_work_check_done_stale_rollback(monkeypatch, capsys):
    """4.48.5.1 (0.2.5a): save_characteristic вернул STALE → claim откатан,
    state.finalize_stale=True, log_event не фаерился, money не зачислен."""
    log_events = []
    monkeypatch.setattr('work.save_characteristic', lambda: "STALE")
    monkeypatch.setattr('history.log_event', lambda *a, **k: log_events.append((a, k)))

    state = GameState.default_new_game()
    state.work.active = True
    state.work.work_type = 'factory'
    state.work.salary = 5
    state.work.hours = 4
    state.work.start = datetime.now() - timedelta(hours=2)
    end_ts = datetime.now() - timedelta(seconds=1)
    state.work.end = end_ts
    state.money = 100

    work_check_done(state)

    # Rollback — деньги НЕ зачислены, work НЕ очищен.
    assert state.money == 100
    assert state.work.active is True
    assert state.work.work_type == 'factory'
    assert state.work.salary == 5
    assert state.work.hours == 4
    assert state.work.end == end_ts
    # Флаг STALE поднят для web endpoint обработки.
    assert state.finalize_stale is True
    # log_event не фаерился (commit не подтверждён).
    assert log_events == []
    # Warning напечатан.
    out = capsys.readouterr().out
    assert 'STALE' in out
    # «Заработали» НЕ напечатано (claim не подтверждён).
    assert 'заработали' not in out.lower()


def test_work_check_done_no_session_no_op():
    state = GameState.default_new_game()
    state.work.end = None
    work_check_done(state)
    assert state.work.active is False


def test_work_check_done_ok_pushes_session_event(monkeypatch):
    """4.48.12 — на OK commit добавляется web-уведомление work_done."""
    monkeypatch.setattr('work.save_characteristic', lambda: "OK")
    state = GameState.default_new_game()
    state.work.active = True
    state.work.work_type = 'factory'
    state.work.salary = 5
    state.work.hours = 4
    state.work.start = datetime.now() - timedelta(hours=2)
    state.work.end = datetime.now() - timedelta(seconds=1)

    work_check_done(state)

    assert len(state.session_events) == 1
    ev = state.session_events[0]
    assert ev['kind'] == 'work_done'
    assert ev['vacancy'] == 'factory'
    assert ev['hours'] == 4
    assert ev['earned'] == 20.0


def test_work_check_done_stale_no_session_event(monkeypatch, capsys):
    """4.48.12 — на STALE-rollback web-уведомление НЕ добавляется."""
    monkeypatch.setattr('work.save_characteristic', lambda: "STALE")
    state = GameState.default_new_game()
    state.work.active = True
    state.work.work_type = 'factory'
    state.work.salary = 5
    state.work.hours = 4
    state.work.start = datetime.now() - timedelta(hours=2)
    state.work.end = datetime.now() - timedelta(seconds=1)

    work_check_done(state)

    assert state.session_events == []


def test_work_choice_recovers_from_invalid_input_without_recursion(monkeypatch):
    """1.5.1 regression: work_choice использует while True вместо рекурсии."""
    inputs = iter(['xxx', '99', '', '0'])
    monkeypatch.setattr('builtins.input', lambda *a, **k: next(inputs))
    state = GameState.default_new_game()
    work = Work(state)
    result = work.work_choice()  # должна вернуть без RecursionError
    assert result == '0'


# ----- Кнопка / ввод «Max» и потолок 24 ч (0.2.7l) -----

def test_max_work_hours_limited_by_steps_energy_and_cap():
    from work import WORK_MAX_HOURS, max_work_hours
    state = GameState.default_new_game()
    req = Work(state).work_requirements['watchman']       # 200 ш/ч, 4 эн/ч
    state.steps.can_use, state.energy = 10_000, 50
    assert max_work_hours(state, req) == 12                # по энергии
    state.steps.can_use, state.energy = 1_000, 50
    assert max_work_hours(state, req) == 5                 # по шагам
    state.steps.can_use, state.energy = 1_000_000, 500
    assert max_work_hours(state, req) == WORK_MAX_HOURS == 24
    state.steps.can_use, state.energy = 100, 500
    assert max_work_hours(state, req) == 0


@pytest.mark.parametrize('typed', ['m', 'ь', 'max', ' M '])
def test_ask_hours_m_starts_max_shift(monkeypatch, typed):
    """CLI: ввод «m» (RU «ь», «max», любой регистр) запускает смену на весь
    доступный максимум (> 8 ч)."""
    monkeypatch.setattr('builtins.input', lambda *a, **k: typed)
    state = GameState.default_new_game()
    state.steps.can_use, state.energy = 10_000, 50
    Work(state).ask_hours('watchman')
    assert state.work.active and state.work.hours == 12
    assert state.steps.can_use == 10_000 - 2400
    assert state.energy == 2


def test_ask_hours_number_above_8_allowed_up_to_max(monkeypatch):
    monkeypatch.setattr('builtins.input', lambda *a, **k: '10')
    state = GameState.default_new_game()
    state.steps.can_use, state.energy = 10_000, 50
    Work(state).ask_hours('watchman')
    assert state.work.hours == 10


def test_ask_hours_without_resources_shows_shortfall_and_returns(monkeypatch, capsys):
    """Не хватает даже на 1 ч — без приглашения с несуществующим диапазоном
    «1 - 1»: печатаем дефицит и выходим, input не вызывается."""
    def no_input(*a, **k):
        raise AssertionError('input не должен вызываться')
    monkeypatch.setattr('builtins.input', no_input)
    state = GameState.default_new_game()
    state.steps.can_use, state.energy = 100, 50
    Work(state).ask_hours('watchman')
    assert not state.work.active
    out = capsys.readouterr().out
    assert 'Не хватает ресурсов даже на 1 час' in out
    assert '1 - 1' not in out


def test_ask_hours_negative_number_is_rejected(monkeypatch):
    """«-12» не превращается в смену на 12 ч (раньше abs())."""
    inputs = iter(['-12', '0', '0'])
    monkeypatch.setattr('builtins.input', lambda *a, **k: next(inputs))
    state = GameState.default_new_game()
    state.steps.can_use, state.energy = 10_000, 50
    Work(state).ask_hours('watchman')
    assert not state.work.active
    assert state.steps.can_use == 10_000


def test_ask_hours_no_wear_when_shift_did_not_start(monkeypatch):
    """check_requirements вернул False → экипировка не изнашивается."""
    import work as work_module
    wear_calls = []

    class FakeWear:
        def __init__(self, state):
            pass

        def decrease_durability(self, steps):
            wear_calls.append(steps)

    monkeypatch.setattr(work_module, 'Wear_Equipped_Items', FakeWear)
    monkeypatch.setattr(Work, 'check_requirements', lambda self, w, h: False)
    monkeypatch.setattr('builtins.input', lambda *a, **k: '3')
    state = GameState.default_new_game()
    state.steps.can_use, state.energy = 10_000, 50
    Work(state).ask_hours('watchman')
    assert wear_calls == []


def test_ask_hours_m_extends_active_shift(monkeypatch):
    """CLI: «Добавить часы» → «m» продлевает активную смену на максимум."""
    inputs = iter(['1', 'm'])
    monkeypatch.setattr('builtins.input', lambda *a, **k: next(inputs))
    state = GameState.default_new_game()
    state.steps.can_use, state.energy = 10_000, 50
    w = Work(state)
    w.check_requirements('watchman', 2)          # активная смена на 2 ч
    w.add_working_hours('watchman')
    assert state.work.hours == 2 + 10            # энергии осталось 42 → 10 ч


def test_max_work_hours_uses_energy_optimization():
    """Навык экономии энергии увеличивает максимум: при 20 % и энергии 50
    watchman (4 эн/ч) — 15 ч (60 × 0.8 = 48 ≤ 50), а не 50 // 4 = 12."""
    from work import max_work_hours
    state = GameState.default_new_game()
    state.gym.energy_optimization_work = 20
    state.steps.can_use, state.energy = 10_000, 50
    req = Work(state).work_requirements['watchman']
    assert max_work_hours(state, req) == 15


def test_max_work_hours_zero_cost_branches_and_explicit_cap():
    from work import max_work_hours
    state = GameState.default_new_game()
    state.steps.can_use, state.energy = 1_000, 10
    assert max_work_hours(state, {'steps': 0, 'energy': 5, 'salary': 1}) == 2    # только энергия
    assert max_work_hours(state, {'steps': 100, 'energy': 0, 'salary': 1}) == 10  # только шаги
    assert max_work_hours(state, {'steps': 100, 'energy': 0, 'salary': 1}, cap=4) == 4


def test_ask_hours_without_resources_does_not_print_max_line(monkeypatch, capsys):
    """6.33.7 — при нуле часов не печатается «Max work hours: 0 (…, 1 энергии)»."""
    monkeypatch.setattr('builtins.input', lambda *a, **k: '0')
    state = GameState.default_new_game()
    state.steps.can_use, state.energy = 100, 50
    Work(state).ask_hours('watchman')
    out = capsys.readouterr().out
    assert 'Max work hours' not in out
    assert 'Не хватает ресурсов даже на 1 час' in out


def test_ask_hours_prints_max_line_when_affordable(monkeypatch, capsys):
    """Строка «Max work hours» с верными цифрами печатается, когда на смену хватает."""
    import re
    monkeypatch.setattr('builtins.input', lambda *a, **k: '1')
    state = GameState.default_new_game()
    state.steps.can_use, state.energy = 10_000, 50
    Work(state).ask_hours('watchman')
    plain = re.sub(r'\x1b\[[0-9;]*m', '', capsys.readouterr().out)
    assert 'Max work hours: 12 (2400 шагов, 48 энергии' in plain


def test_work_menu_shows_costs_from_requirements(monkeypatch, capsys):
    """Меню вакансий берёт энергию и зарплату из work_requirements
    (раньше литералы: у Экспедитора «🔋: 50» при реальных 30)."""
    import re
    monkeypatch.setattr('builtins.input', lambda *a, **k: '0')
    state = GameState.default_new_game()
    w = Work(state)
    w.work_choice()
    plain = re.sub(r'\x1b\[[0-9;]*m', '', capsys.readouterr().out)
    req = w.work_requirements['forwarder']
    assert f"4. Экспедитор - 💰: {req['salary']} $ (🏃: {req['steps']} + 🔋: {req['energy']})" in plain
    assert '🔋: 50)' not in plain


# ----- 6.4: рекорд смены пишется ДО save -----

def _finished_shift_state(hours: int, record: int) -> GameState:
    state = GameState.default_new_game()
    state.work.active = True
    state.work.work_type = 'factory'
    state.work.salary = 5
    state.work.hours = hours
    state.work.start = datetime.now() - timedelta(hours=hours)
    state.work.end = datetime.now() - timedelta(seconds=1)
    state.work.longest_shift_hours = record
    return state


def test_work_check_done_longest_shift_in_saved_snapshot(monkeypatch):
    """6.4 — `longest_shift_hours` обновлён к моменту save (попадает в
    записанный снапшот), а не после него."""
    state = _finished_shift_state(hours=30, record=8)
    seen_at_save = []

    def fake_save():
        seen_at_save.append(state.to_dict()['work_longest_shift_hours'])
        return "OK"
    monkeypatch.setattr('work.save_characteristic', fake_save)

    work_check_done(state)

    assert seen_at_save == [30]
    assert state.work.longest_shift_hours == 30


def test_work_check_done_shorter_shift_keeps_record(monkeypatch):
    """6.4 — смена короче рекорда рекорд не трогает."""
    state = _finished_shift_state(hours=4, record=30)
    monkeypatch.setattr('work.save_characteristic', lambda: "OK")

    work_check_done(state)

    assert state.work.longest_shift_hours == 30


def test_work_check_done_stale_rolls_back_longest_shift(monkeypatch):
    """6.4 — на STALE рекорд откатывается вместе с остальным claim'ом."""
    state = _finished_shift_state(hours=30, record=8)
    monkeypatch.setattr('work.save_characteristic', lambda: "STALE")

    work_check_done(state)

    assert state.finalize_stale is True
    assert state.work.active is True
    assert state.work.hours == 30
    assert state.work.longest_shift_hours == 8


# ----- 0.3.0q: «остаточный» час -----

_WATCHMAN = {'steps': 200, 'energy': 4, 'salary': 2}


def _leftover_state(energy: int, skill: int = 10, steps: int = 100000) -> GameState:
    state = GameState.default_new_game()
    state.energy = energy
    state.steps.can_use = steps
    state.gym.energy_optimization_work = skill
    return state


def test_leftover_hour_is_added_to_the_maximum():
    """Сторож, навык 10: 3 ч одной суммой = 10, 4 ч = 14. При 13 энергии после
    3 часов остаётся 3 – ровно на «+1 ч»; игра делает оба запуска сама."""
    from work import max_work_hours, split_work_hours, work_energy_cost
    state = _leftover_state(13)
    assert max_work_hours(state, _WATCHMAN) == 4
    assert split_work_hours(state, 4, 4) == (3, 1)
    assert work_energy_cost(state, 4, 3, 1) == 13       # 10 за три + 3 за остаточный
    # Часы, на которые хватает обычной суммы, – одной суммой, цена прежняя.
    assert [split_work_hours(state, 4, h) for h in (1, 2, 3)] == [(1, 0), (2, 0), (3, 0)]
    assert [work_energy_cost(state, 4, h) for h in (1, 2, 3, 4)] == [3, 7, 10, 14]


def test_no_leftover_hour_when_the_rest_is_too_small():
    from work import max_work_hours
    assert max_work_hours(_leftover_state(9), _WATCHMAN) == 2     # 7 за два, остаток 2 < 3
    assert max_work_hours(_leftover_state(2), _WATCHMAN) == 0
    assert max_work_hours(_leftover_state(13, skill=0), _WATCHMAN) == 3   # без навыка всё как было


def test_leftover_hours_respect_steps_and_the_cap():
    from work import WORK_MAX_HOURS, max_work_hours
    assert max_work_hours(_leftover_state(13, steps=650), _WATCHMAN) == 3       # шагов на 3 часа
    assert max_work_hours(_leftover_state(1000), _WATCHMAN) == WORK_MAX_HOURS


def test_after_the_maximum_no_more_hour_is_affordable():
    """Главное свойство: после запуска «на максимум» на «+1 ч» уже не хватает,
    а максимум – ровно «на все одной суммой, потом +1, пока хватает». По всем
    вакансиям, уровням навыка и запасам энергии."""
    from bonus import apply_energy_optimization_work as bulk
    from work import max_work_hours, split_work_hours, work_energy_cost
    state = GameState.default_new_game()
    state.steps.can_use = 10 ** 9
    for per_hour in (4, 7, 10, 30):
        req = {'steps': 1, 'energy': per_hour, 'salary': 1}
        for skill in range(0, 101, 3):
            state.gym.energy_optimization_work = skill
            one = bulk(per_hour, state)
            for energy in range(0, 260):
                state.energy = energy
                top = max_work_hours(state, req)
                if top == 0:
                    assert one > energy
                    continue
                base, extra = split_work_hours(state, per_hour, top)
                cost = work_energy_cost(state, per_hour, base, extra)
                assert extra <= 1 and cost <= energy
                assert top == 24 or energy - cost < one, (per_hour, skill, energy)
                # одной суммой больше не взять
                assert base == 24 or bulk(per_hour * (base + 1), state) > energy


def test_start_with_leftover_hour_spends_the_price_of_two_launches(monkeypatch):
    import work as work_module
    monkeypatch.setattr(work_module, 'save_characteristic', lambda: "OK", raising=False)
    state = _leftover_state(13)
    assert work_module.Work(state).check_requirements('watchman', 4) is True     # разбивку решает игра
    assert state.energy == 0 and state.work.active and state.work.hours == 4
    state = _leftover_state(13)
    assert work_module.Work(state).check_requirements('watchman', 5) is False
    assert state.energy == 13 and not state.work.active


def test_split_from_the_button_is_charged_as_shown_even_if_energy_grew(monkeypatch):
    """Кнопка показала «4 ч · 13» при 13 энергии и отправила «3+1». Пока игрок
    нажимал, энергия подросла до 14 – списывается всё равно 13, а не 14."""
    import work as work_module
    monkeypatch.setattr(work_module, 'save_characteristic', lambda: "OK", raising=False)
    state = _leftover_state(14)
    assert work_module.Work(state).check_requirements('watchman', 4, extra_hours=1) is True
    assert state.energy == 1 and state.work.hours == 4
