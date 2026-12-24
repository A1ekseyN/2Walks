"""Тесты functions.py после миграции на GameState (Phase 4 задачи 1.1).

UI-функции (status_bar, char_info) тестируются через capsys на корректность
основных секций вывода. Логика дня, шагов, энергии — через прямые ассерты.
"""

from datetime import datetime, timedelta

import pytest

from state import GameState
import functions
from functions import (
    timestamp_now,
    energy_time_charge,
    save_game_date_last_enter,
    steps_today_set,
    today_steps_to_yesterday_steps,
    total_bonus_steps,
    bonus_percentage,
    format_steps,
    location_change_map,
    energy_timestamp,
    char_info,
    status_bar,
    steps as steps_fn,
)


# ----- format_steps (pure utility) -----

def test_format_steps_below_10k():
    assert format_steps(0) == "0"
    assert format_steps(999) == "999"
    assert format_steps(9999) == "9999"


def test_format_steps_thousands():
    assert format_steps(10_000) == "10k"
    assert format_steps(123_456) == "123k"
    assert format_steps(999_999) == "999k"


def test_format_steps_millions():
    assert format_steps(1_000_000) == "1.0kk"
    assert format_steps(1_500_000) == "1.5kk"
    assert format_steps(2_750_000) == "2.8kk"


# ----- timestamp_now (pure) -----

def test_timestamp_now_returns_float():
    ts = timestamp_now()
    assert isinstance(ts, float)
    assert ts > 0


# ----- bonus_percentage / total_bonus_steps -----

def test_bonus_percentage_zero_steps_today():
    state = GameState.default_new_game()
    state.steps.today = 0
    assert bonus_percentage(state) == 0


def test_bonus_percentage_with_bonus():
    state = GameState.default_new_game()
    state.steps.today = 10000
    state.gym.stamina = 5  # stamina bonus def: round(10000/100)*5 = 500
    # base 10000, bonus 500 stamina + 100 live daily (10k сегодня → +1%) → 6%
    assert bonus_percentage(state) == 6.0


def test_total_bonus_steps_sums_all_sources():
    state = GameState.default_new_game()
    state.steps.today = 10000
    state.gym.stamina = 3              # stamina bonus: 100*3 = 300
    state.steps.daily_bonus = 2        # daily effective: 2 + 1 live (10k) = 3 → 300
    state.char_level.skill_stamina = 1  # level: 100*1 = 100
    # total = 300 + 0 (equipment) + 300 + 100 = 700
    assert total_bonus_steps(state) == 700


# ----- today_steps_to_yesterday_steps -----

def test_today_steps_to_yesterday_at_10k_increments_bonus():
    state = GameState.default_new_game()
    state.steps.today = 10500
    state.steps.daily_bonus = 3

    yesterday, bonus = today_steps_to_yesterday_steps(state)

    assert yesterday == 10500
    assert bonus == 4
    assert state.steps.yesterday == 10500
    assert state.steps.daily_bonus == 4


def test_today_steps_to_yesterday_below_10k_resets_bonus():
    state = GameState.default_new_game()
    state.steps.today = 8000
    state.steps.daily_bonus = 5

    yesterday, bonus = today_steps_to_yesterday_steps(state)

    assert yesterday == 8000
    assert bonus == 0


def test_today_steps_to_yesterday_accumulates_total_walked():
    """4.62.1.1.1 — реально пройденные накапливаются в total_walked на rollover."""
    state = GameState.default_new_game()
    state.steps.total_walked = 100_000
    state.steps.today = 8500

    today_steps_to_yesterday_steps(state)
    assert state.steps.total_walked == 108_500  # += завершившийся день

    # Следующий день.
    state.steps.today = 12000
    today_steps_to_yesterday_steps(state)
    assert state.steps.total_walked == 120_500


def test_today_steps_to_yesterday_increments_days_played():
    """4.62.1.9 — день с активностью (≥1 шаг) → days_played += 1; пустой день нет."""
    state = GameState.default_new_game()
    state.days_played = 5

    state.steps.today = 8000  # активный день
    today_steps_to_yesterday_steps(state)
    assert state.days_played == 6

    state.steps.today = 0     # день без ввода шагов
    today_steps_to_yesterday_steps(state)
    assert state.days_played == 6  # не инкрементился

    state.steps.today = 1     # хоть 1 шаг → активный
    today_steps_to_yesterday_steps(state)
    assert state.days_played == 7


def test_today_steps_to_yesterday_tracks_streak_record():
    """4.62.1.9 — daily_streak_record = max(стрик); не откатывается при обрыве."""
    state = GameState.default_new_game()
    # 3 дня подряд 10k+ → стрик растёт, рекорд = 3.
    for _ in range(3):
        state.steps.today = 12000
        today_steps_to_yesterday_steps(state)
    assert state.steps.daily_bonus == 3
    assert state.steps.daily_streak_record == 3

    # День <10k → текущий стрик сброшен, но рекорд держится.
    state.steps.today = 5000
    today_steps_to_yesterday_steps(state)
    assert state.steps.daily_bonus == 0
    assert state.steps.daily_streak_record == 3  # не откатился


# ----- steps_today_set -----

def test_steps_today_set_higher_replaces():
    state = GameState.default_new_game()
    state.steps.today = 1000
    steps_today_set(2000, state)
    assert state.steps.today == 2000


def test_steps_today_set_lower_keeps_old():
    state = GameState.default_new_game()
    state.steps.today = 5000
    steps_today_set(3000, state)
    assert state.steps.today == 5000


def test_steps_today_set_negative_no_op():
    state = GameState.default_new_game()
    state.steps.today = 1000
    steps_today_set(-5, state)
    assert state.steps.today == 1000


def test_steps_today_set_equal_keeps_value():
    state = GameState.default_new_game()
    state.steps.today = 1500
    steps_today_set(1500, state)
    assert state.steps.today == 1500


# ----- energy_time_charge -----

def test_energy_time_charge_at_max_clamps_and_syncs_stamp():
    state = GameState.default_new_game()
    state.energy = 60
    state.energy_max = 50
    state.energy_time_stamp = 0

    energy_time_charge(state)

    assert state.energy == 50
    # Стамп синкнут к now (ненулевой и близкий к timestamp_now()).
    assert state.energy_time_stamp > 0


def test_energy_time_charge_below_max_recent_no_change():
    """Если elapsed < interval, энергия не меняется."""
    state = GameState.default_new_game()
    state.energy = 30
    state.energy_max = 50
    state.energy_time_stamp = timestamp_now() - 5  # 5 сек < 60 сек интервала

    energy_time_charge(state)

    assert state.energy == 30


def test_energy_time_charge_below_max_adds_points():
    """elapsed > N * interval → +N энергии."""
    state = GameState.default_new_game()
    state.energy = 30
    state.energy_max = 50
    state.energy_time_stamp = timestamp_now() - 185  # 3 интервала по 60 сек + 5 сек остатка

    energy_time_charge(state)

    assert state.energy == 33


def test_energy_time_charge_with_fractional_interval(monkeypatch):
    """0.3.0i: интервал дробный (Energy Regen 9 → 54.6 сек). Ровно десять
    интервалов дают десять единиц (`546 // 54.6` в Python равно 9.0 – на этом
    ловился первый вариант правки), остаток времени сохраняется в отметке."""
    import functions
    now = 1_000_000.0
    monkeypatch.setattr(functions, 'timestamp_now', lambda: now)
    state = GameState.default_new_game()
    state.gym.energy_regen_skill = 9
    state.energy = 10
    state.energy_time_stamp = now - 546
    energy_time_charge(state)
    assert state.energy == 20 and isinstance(state.energy, int)
    assert state.energy_time_stamp == pytest.approx(now)
    # Десять интервалов и 14 секунд сверху: те же десять, 14 секунд в запасе.
    state.energy = 10
    state.energy_time_stamp = now - 560
    energy_time_charge(state)
    assert state.energy == 20
    assert now - state.energy_time_stamp == pytest.approx(14.0)
    # Чуть меньше десяти интервалов – девять.
    state.energy = 10
    state.energy_time_stamp = now - 545.9
    energy_time_charge(state)
    assert state.energy == 19


def test_regen_points_matches_whole_intervals_at_every_level():
    """Ровно k интервалов → k единиц, на волосок раньше → k-1 – для любого
    уровня Energy Regen (общая функция сервера и симулятора)."""
    from bonus import energy_regen_interval_for, regen_points
    for total in range(0, 100):
        interval = energy_regen_interval_for(total)
        for k in (1, 2, 5, 10, 37, 199):
            assert regen_points(round(k * interval, 6), interval) == k, (total, k)
            assert regen_points(k * interval - 0.01, interval) == k - 1, (total, k)
    assert regen_points(100, 0) == 0 and regen_points(-5, 60) == 0


def test_no_free_energy_after_spend_from_max():
    """Conformance-тест на баг "бесплатная энергия после максимума" (bugs.txt,
    задача 2.2.3, исправлено в 0.2.0l).

    Сценарий: игрок 1000 секунд назад был на full (стамп = now-1000), потом
    через actions.try_spend потратил 10 энергии (стамп должен синкнуться к now),
    потом сразу же energy_time_charge → не должно начислиться 16 единиц
    "накопленных" из прошлого."""
    from actions import try_spend
    state = GameState.default_new_game()
    state.energy = 50
    state.energy_max = 50
    state.energy_time_stamp = timestamp_now() - 1000  # давно был на full

    # Трата через try_spend (как делают gym/work/adventure).
    assert try_spend(state, energy=10) is True
    assert state.energy == 40  # списали

    # Сразу после — тик регенерации.
    energy_time_charge(state)

    # Не должно быть начисления "накопленной" энергии.
    # При корректном поведении 2.2.3 — стамп = now → elapsed=0 → energy=40.
    # При багованном поведении (без 2.2.3) — energy ≈ 50 (накатило 10).
    assert state.energy == 40


def test_energy_time_charge_clamps_to_max():
    """Не превышает energy_max."""
    state = GameState.default_new_game()
    state.energy = 48
    state.energy_max = 50
    state.energy_time_stamp = timestamp_now() - 600  # 10 интервалов = +10, но clamp до 50

    energy_time_charge(state)

    assert state.energy == 50


def test_energy_time_charge_uses_energy_regen_not_speed():
    """0.2.4i (task 4.21) — energy_time_charge зависит от energy_regen_skill,
    но НЕ от speed_skill. Прокачка Speed не должна влиять на regen.

    До 0.2.4i эти две механики были связаны (общий speed_skill_equipment_and_level_bonus)."""
    state = GameState.default_new_game()
    state.gym.speed_skill = 50          # speed=50, regen=0
    state.char_level.skill_speed = 30   # тоже не должен влиять
    state.energy = 0
    state.energy_max = 10
    state.energy_time_stamp = timestamp_now() - 60  # ровно один base interval

    energy_time_charge(state)

    # interval = 60 сек (regen=0), elapsed=60 → +1 эн.
    # Если бы speed_skill влиял (как до 0.2.4i): interval = 60 - 60*0.80 = 12 сек,
    # elapsed=60 → 60//12 = 5 единиц энергии → state.energy=5.
    assert state.energy == 1, "speed_skill не должен ускорять regen"


def test_energy_time_charge_accelerates_with_energy_regen_skill():
    """0.2.4i — прокачка energy_regen_skill ускоряет regen."""
    state = GameState.default_new_game()
    state.gym.energy_regen_skill = 50  # interval = 60 - 30 = 30 сек
    state.energy = 0
    state.energy_max = 10
    state.energy_time_stamp = timestamp_now() - 90  # 90 // 30 = 3 единицы

    energy_time_charge(state)

    assert state.energy == 3


# ----- save_game_date_last_enter (same-day path) -----

def test_save_game_date_last_enter_same_day_recalcs_can_use():
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.steps.today = 5000
    state.steps.used = 500
    state.gym.stamina = 0
    state.steps.daily_bonus = 0
    state.char_level.skill_stamina = 0

    result = save_game_date_last_enter(state)

    # 5000 - 500 + 0 + 0 + 0 + 0 = 4500
    assert result == 4500
    assert state.steps.can_use == 4500
    # Today/used не сбрасываются — тот же день.
    assert state.steps.today == 5000
    assert state.steps.used == 500


# Вчерашний день: с 0.3.0p давняя дата означает пропущенные дни и рвёт серию.
_YESTERDAY = str(datetime.now().date() - timedelta(days=1))


def test_save_game_date_last_enter_new_day_resets(tmp_path, monkeypatch):
    """Новый день — сбрасывает today/used, переносит в yesterday."""
    monkeypatch.chdir(tmp_path)
    state = GameState.default_new_game()
    state.date_last_enter = _YESTERDAY
    state.steps.today = 12000
    state.steps.used = 2000
    state.steps.daily_bonus = 1

    save_game_date_last_enter(state)

    assert state.steps.today == 0
    assert state.steps.used == 0
    assert state.steps.yesterday == 12000
    assert state.steps.daily_bonus == 2  # +1 за >=10k шагов
    assert state.date_last_enter == str(datetime.now().date())


def test_daily_bonus_increments_when_log_has_10k_yesterday(tmp_path, monkeypatch):
    """2.4: state.steps.today был частичный (5000), но в steps_log за вчера
    лежит 12000 — max-merge должен поднять today до 12000 перед rollover,
    чтобы yesterday>=10k и daily_bonus +=1."""
    from google_sheets_db import StepsLogRepo
    monkeypatch.chdir(tmp_path)

    state = GameState.default_new_game()
    state.date_last_enter = _YESTERDAY
    state.steps.today = 5000  # частичный (web ввод не сохранён в game_state)
    state.steps.daily_bonus = 3

    # Mock: steps_log за вчера содержит 12000 (web ввод).
    monkeypatch.setattr(
        StepsLogRepo, "for_day",
        lambda self, d, user_id=None: [
            {"ts": 1.0, "user_id": "alex", "steps": 12000, "source": "web"}
        ] if d == _YESTERDAY else []
    )

    save_game_date_last_enter(state)

    # После rollover: yesterday = 12000 (из лога), daily_bonus +=1.
    assert state.steps.yesterday == 12000
    assert state.steps.daily_bonus == 4


def test_daily_bonus_resets_when_yesterday_no_log(tmp_path, monkeypatch):
    """2.4: лог пустой за вчера, today=5000 → yesterday=5000 → daily_bonus=0."""
    from google_sheets_db import StepsLogRepo
    monkeypatch.chdir(tmp_path)

    state = GameState.default_new_game()
    state.date_last_enter = _YESTERDAY
    state.steps.today = 5000
    state.steps.daily_bonus = 7

    monkeypatch.setattr(StepsLogRepo, "for_day",
                        lambda self, d, user_id=None: [])

    save_game_date_last_enter(state)

    assert state.steps.yesterday == 5000
    assert state.steps.daily_bonus == 0


def test_daily_bonus_resets_when_log_yesterday_under_10k(tmp_path, monkeypatch):
    """2.4: в логе за вчера лежит 8000 (<10k), today=5000 → max=8000 → yesterday<10k → bonus=0."""
    from google_sheets_db import StepsLogRepo
    monkeypatch.chdir(tmp_path)

    state = GameState.default_new_game()
    state.date_last_enter = _YESTERDAY
    state.steps.today = 5000
    state.steps.daily_bonus = 5

    monkeypatch.setattr(
        StepsLogRepo, "for_day",
        lambda self, d, user_id=None: [
            {"ts": 1.0, "user_id": "alex", "steps": 8000, "source": "web"}
        ]
    )

    save_game_date_last_enter(state)

    assert state.steps.yesterday == 8000
    assert state.steps.daily_bonus == 0


def test_daily_bonus_max_merge_silent_fail_on_sheets_error(tmp_path, monkeypatch):
    """2.4: ошибка в Sheets во время max-merge не должна ломать rollover."""
    from google_sheets_db import StepsLogRepo
    monkeypatch.chdir(tmp_path)

    state = GameState.default_new_game()
    state.date_last_enter = _YESTERDAY
    state.steps.today = 12000  # уже на >10k
    state.steps.daily_bonus = 2

    def failing(self, d, user_id=None):
        raise RuntimeError("Network down")
    monkeypatch.setattr(StepsLogRepo, "for_day", failing)

    save_game_date_last_enter(state)

    # state.steps.today=12000 → yesterday=12000 → bonus +=1.
    # Sheets-ошибка не привела к падению, просто пропустили max-merge.
    assert state.steps.yesterday == 12000
    assert state.steps.daily_bonus == 3


# ----- 0.3.0p: пропущенный день рвёт серию -----

@pytest.mark.parametrize("days_ago, missed", [(1, 0), (2, 1), (8, 7)])
def test_missed_days_counts_whole_days_between(days_ago, missed):
    today = datetime.now().date()
    assert functions._missed_days(str(today - timedelta(days=days_ago)), today) == missed


@pytest.mark.parametrize("bad", ['', None, 'not-a-date', '2999-01-01'])
def test_missed_days_is_zero_for_empty_broken_or_future_date(bad):
    assert functions._missed_days(bad, datetime.now().date()) == 0


def test_missed_day_breaks_streak_even_after_10k(tmp_path, monkeypatch):
    """Последний день входа – 12 000 шагов, потом целый день без игры:
    серия обнуляется (до 0.3.0p росла), рекорд успевает учесть последний день."""
    monkeypatch.chdir(tmp_path)
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date() - timedelta(days=2))
    state.steps.today = 12000
    state.steps.daily_bonus = 14
    state.steps.daily_streak_record = 14
    walked, days = state.steps.total_walked, state.days_played

    save_game_date_last_enter(state)

    assert state.steps.daily_bonus == 0
    assert state.steps.daily_streak_record == 15
    assert state.steps.yesterday == 0          # настоящий вчерашний день пуст
    assert state.steps.total_walked == walked + 12000
    assert state.days_played == days + 1
    assert state.steps.today == 0


def test_missed_day_with_10k_in_steps_log_is_not_a_break(tmp_path, monkeypatch):
    """День сыгран, но в сохранение не попал (таблица лежала), шаги в журнале
    есть – серия продолжается, день идёт в счётчики."""
    from google_sheets_db import StepsLogRepo
    monkeypatch.chdir(tmp_path)
    today = datetime.now().date()
    gap = str(today - timedelta(days=1))
    monkeypatch.setattr(StepsLogRepo, "max_by_day", lambda self, days, user_id=None: {gap: 12000})
    state = GameState.default_new_game()
    state.date_last_enter = str(today - timedelta(days=2))
    state.steps.today = 11000
    state.steps.daily_bonus = 4
    walked, days = state.steps.total_walked, state.days_played

    save_game_date_last_enter(state)

    assert state.steps.daily_bonus == 6
    assert state.steps.yesterday == 12000
    assert state.steps.total_walked == walked + 23000
    assert state.days_played == days + 2


def test_missed_days_one_logged_one_empty_breaks_streak(tmp_path, monkeypatch):
    from google_sheets_db import StepsLogRepo
    monkeypatch.chdir(tmp_path)
    today = datetime.now().date()
    logged = str(today - timedelta(days=2))
    monkeypatch.setattr(StepsLogRepo, "max_by_day", lambda self, days, user_id=None: {logged: 12000})
    state = GameState.default_new_game()
    state.date_last_enter = str(today - timedelta(days=3))
    state.steps.today = 11000
    state.steps.daily_bonus = 4

    save_game_date_last_enter(state)

    assert state.steps.daily_bonus == 0
    assert state.steps.daily_streak_record == 6
    assert state.steps.yesterday == 0


def test_missed_day_with_unreadable_steps_log_keeps_streak(tmp_path, monkeypatch):
    """Журнал шагов не прочитался – что было в пропущенный день, неизвестно:
    серию не обнуляем (последний день засчитан как обычно)."""
    from google_sheets_db import StepsLogRepo
    monkeypatch.chdir(tmp_path)

    def failing(self, days, user_id=None):
        raise RuntimeError("Network down")
    monkeypatch.setattr(StepsLogRepo, "max_by_day", failing)
    for days_ago in (2, 30):                       # и при долгом отсутствии
        state = GameState.default_new_game()
        state.date_last_enter = str(datetime.now().date() - timedelta(days=days_ago))
        state.steps.today = 11000
        state.steps.daily_bonus = 4

        save_game_date_last_enter(state)

        assert state.steps.daily_bonus == 5
        assert state.steps.today == 0


def test_long_absence_reads_log_once_for_last_week(tmp_path, monkeypatch):
    from google_sheets_db import StepsLogRepo
    monkeypatch.chdir(tmp_path)
    asked = []
    monkeypatch.setattr(StepsLogRepo, "max_by_day",
                        lambda self, days, user_id=None: asked.append(list(days)) or {})
    state = GameState.default_new_game()
    state.date_last_enter = '2020-01-01'
    state.steps.daily_bonus = 9

    save_game_date_last_enter(state)

    today = datetime.now().date()
    assert asked == [[str(today - timedelta(days=b)) for b in range(functions.MISSED_DAYS_LOG_CHECK, 0, -1)]]
    assert state.steps.daily_bonus == 0


def test_missed_day_message_only_when_streak_was_lost(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    for streak, shown in ((5, True), (0, False)):
        state = GameState.default_new_game()
        state.date_last_enter = str(datetime.now().date() - timedelta(days=3))
        state.steps.daily_bonus = streak
        save_game_date_last_enter(state)
        assert ('Пропущено дней: 2' in capsys.readouterr().out) is shown


def test_no_missed_day_keeps_streak(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state = GameState.default_new_game()
    state.date_last_enter = _YESTERDAY
    state.steps.today = 12000
    state.steps.daily_bonus = 14

    save_game_date_last_enter(state)

    assert state.steps.daily_bonus == 15
    assert state.steps.yesterday == 12000


def test_new_game_without_date_is_not_a_missed_day(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state = GameState.default_new_game()
    state.date_last_enter = ''
    state.steps.today = 12000

    save_game_date_last_enter(state)

    assert state.steps.daily_bonus == 1


def test_save_game_date_last_enter_does_not_create_save_txt(tmp_path, monkeypatch):
    """save.txt больше не пишется (задача 2.1, версия 0.2.0k) — единственный
    источник правды для day rollover теперь state.date_last_enter."""
    monkeypatch.chdir(tmp_path)
    state = GameState.default_new_game()
    state.date_last_enter = '2020-01-01'

    save_game_date_last_enter(state)

    save_file = tmp_path / 'save.txt'
    assert not save_file.exists(), "save.txt должен не создаваться после 2.1"


# ----- steps() helper -----

def test_steps_returns_can_use():
    """steps() запускает recalc и возвращает steps.can_use."""
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.steps.today = 3000
    state.steps.used = 500

    assert steps_fn(state) == 2500


# ----- location_change_map (no-op) -----

def test_location_change_map_no_op():
    state = GameState.default_new_game()
    state.energy = 30
    state.steps.used = 100
    location_change_map(state)
    # Сейчас стоимость нулевая — состояние не меняется.
    assert state.energy == 30
    assert state.steps.used == 100


# ----- energy_timestamp -----

def test_energy_timestamp_sets_to_now(capsys):
    state = GameState.default_new_game()
    state.energy_time_stamp = 0

    result = energy_timestamp(state)

    assert result > 0
    assert state.energy_time_stamp == result
    captured = capsys.readouterr()
    assert 'Energy TimeStamp Update' in captured.out


# ----- char_info (UI smoke via capsys) -----

def test_char_info_prints_all_sections(capsys):
    state = GameState.default_new_game()
    state.steps.today = 5000
    state.energy = 30
    state.gym.stamina = 7
    state.gym.energy_max_skill = 4
    state.gym.luck_skill = 2

    char_info(state)

    out = capsys.readouterr().out
    assert 'Характеристики персонажа' in out
    assert 'Бонусы за навыки' in out
    assert 'Бонусы экипировки' in out
    assert 'Прокачка навыков от уровня персонажа' in out
    # Конкретные значения отображены
    assert '5,000' in out  # steps_today форматирован запятыми
    assert '+ 7 %' in out  # stamina


# ----- status_bar (UI smoke via capsys) -----

def test_status_bar_smoke_no_active_sessions(tmp_path, monkeypatch, capsys):
    """status_bar() с дефолтным state — печатает шаги/энергию/деньги/локацию без падений."""
    monkeypatch.chdir(tmp_path)
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.steps.today = 8000
    state.energy = 25
    state.money = 100
    state.loc = 'home'

    status_bar(state)

    out = capsys.readouterr().out
    assert 'Steps' in out
    assert 'Energy' in out
    assert 'Money' in out
    assert 'Home' in out


def test_status_bar_streak_shows_remaining_below_threshold(tmp_path, monkeypatch, capsys):
    """4.68.1 — до 10k: строка стрика с хранимым значением + шагами до бонуса."""
    monkeypatch.chdir(tmp_path)
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.steps.today = 8000
    state.steps.daily_bonus = 2

    status_bar(state)

    out = capsys.readouterr().out
    assert '🔥 Стрик' in out
    assert '2 дн' in out
    assert 'до бонуса: 2,000 шагов' in out
    assert '✓' not in out


def test_status_bar_streak_active_after_threshold(tmp_path, monkeypatch, capsys):
    """4.68.1 — 10k пройдено: стрик с live +1, галочка и размер бонуса."""
    monkeypatch.chdir(tmp_path)
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.steps.today = 10500
    state.steps.daily_bonus = 2

    status_bar(state)

    out = capsys.readouterr().out
    assert '🔥 Стрик' in out
    assert '3 дн ✓' in out
    assert '+3% 🏃' in out
    assert 'до бонуса' not in out


def test_status_bar_with_training_active(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.training.active = True
    state.training.skill_name = 'stamina'
    state.training.time_end = datetime.now() + timedelta(minutes=5)

    status_bar(state)

    out = capsys.readouterr().out
    assert 'Улучшаем навык' in out
    assert 'Stamina' in out


def test_status_bar_with_work_active(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.work.active = True
    state.work.work_type = 'factory'
    state.work.salary = 5
    state.work.hours = 3
    state.work.end = datetime.now() + timedelta(hours=1)

    status_bar(state)

    out = capsys.readouterr().out
    assert 'Место работы' in out
    assert 'Factory' in out


# ===========================================================================
# 4.61 — status_bar warning для broken / low-quality equipped items
# ===========================================================================


def _eq_item(char='stamina', bonus=5, quality=80):
    return {'characteristic': [char], 'bonus': [bonus], 'quality': [quality],
            'item_name': ['x'], 'item_type': ['helmet'], 'grade': ['a-grade'], 'price': [50]}


def test_status_bar_no_warning_when_all_items_full_quality(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.equipment.head = _eq_item(quality=80)
    status_bar(state)
    out = capsys.readouterr().out
    assert 'Сломано' not in out
    assert 'Требует ремонта' not in out


def test_status_bar_warning_when_broken_item_equipped(tmp_path, monkeypatch, capsys):
    """quality=0 → красное «🔨 Сломано» warning."""
    monkeypatch.chdir(tmp_path)
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.equipment.head = _eq_item(quality=0)
    status_bar(state)
    out = capsys.readouterr().out
    assert '🔨' in out
    assert 'Сломано: 1' in out


def test_status_bar_warning_when_low_quality_item_equipped(tmp_path, monkeypatch, capsys):
    """0 < quality < 20 → жёлтое «Требует ремонта» warning (но не broken)."""
    monkeypatch.chdir(tmp_path)
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.equipment.head = _eq_item(quality=15)
    status_bar(state)
    out = capsys.readouterr().out
    assert 'Требует ремонта: 1' in out
    assert 'Сломано' not in out  # quality=15 это не broken


def test_status_bar_warns_for_both_broken_and_low_separately(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    state.equipment.head = _eq_item(quality=0)     # broken
    state.equipment.neck = _eq_item(quality=10)    # low
    state.equipment.torso = _eq_item(quality=12)   # low
    status_bar(state)
    out = capsys.readouterr().out
    assert 'Сломано: 1' in out
    assert 'Требует ремонта: 2' in out


# ----- 6.10: не больше 20 000 шагов за один ввод -----

def test_steps_today_set_rejects_more_than_limit_per_update(capsys):
    from functions import steps_today_set
    state = GameState.default_new_game()
    state.steps.today = 5000
    steps_today_set(25001, state)                     # +20 001 — больше лимита
    assert state.steps.today == 5000
    out = capsys.readouterr().out.replace('\u00a0', ' ')     # числа — с неразрывным пробелом
    assert 'не больше 20 000 шагов' in out and 'не больше 25 000' in out
    steps_today_set(25000, state)                     # ровно +20 000 — можно
    assert state.steps.today == 25000
    steps_today_set(30000, state)                     # остаток — вторым вводом
    assert state.steps.today == 30000


def test_steps_increase_error_boundaries():
    from bonus import MAX_STEPS_PER_UPDATE, steps_increase_error
    assert MAX_STEPS_PER_UPDATE == 20000
    assert steps_increase_error(0, 20000) is None
    assert steps_increase_error(0, 20001) is not None
    assert steps_increase_error(15000, 12000) is None   # меньше текущего — не про лимит
    message = steps_increase_error(0, 25000)
    assert '20\u00a0000' in message                       # число не разрывается переносом
    assert 'Сейчас 0 – введи сначала не больше 20 000' in message.replace('\u00a0', ' ')


def test_steps_today_set_reads_cloud_only_when_over_limit(monkeypatch):
    """6.10: обычный ввод не обращается к облаку (CLI работает офлайн)."""
    import characteristics
    from datetime import datetime
    from functions import steps_today_set
    calls = []
    monkeypatch.setattr(characteristics, 'apply_steps_log_max_merge', lambda s: calls.append(1))
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    steps_today_set(12000, state)
    assert calls == [] and state.steps.today == 12000
    steps_today_set(40000, state)                     # +28 000 — сверка перед отказом
    assert calls == [1] and state.steps.today == 12000


# ----- 6.1: запись шагов из CLI — в «корзину» дня состояния -----

def test_steps_log_ts_today_is_now():
    import time as _time
    from datetime import datetime
    from functions import steps_log_ts
    state = GameState.default_new_game()
    state.date_last_enter = str(datetime.now().date())
    assert abs(steps_log_ts(state) - _time.time()) < 5
    state.date_last_enter = ''                               # новая игра — «сейчас»
    assert abs(steps_log_ts(state) - _time.time()) < 5


def test_steps_log_ts_after_midnight_goes_to_previous_day():
    """Сохранил в 00:00:10, смена дня ещё не прошла — запись ложится в
    последнюю секунду вчерашнего дня, а не в сегодняшний."""
    from datetime import datetime, timedelta
    from functions import steps_log_ts
    state = GameState.default_new_game()
    yesterday = datetime.now().date() - timedelta(days=1)
    state.date_last_enter = str(yesterday)
    ts = datetime.fromtimestamp(steps_log_ts(state))
    assert ts.date() == yesterday and (ts.hour, ts.minute, ts.second) == (23, 59, 59)
