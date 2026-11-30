"""Тесты CharLevel после миграции на GameState (Phase 3 задачи 1.1)."""

from state import GameState
from level import CharLevel


def test_init_with_state():
    state = GameState.default_new_game()
    state.steps.total_used = 25000
    state.char_level.level = 2
    cl = CharLevel(state)
    assert cl.total_used_steps == 25000
    assert cl.level == 2


def test_calculate_level_from_total_used_steps():
    state = GameState.default_new_game()
    state.steps.total_used = 0
    cl = CharLevel(state)
    assert cl.calculate_level_from_total_used_steps() == 0

    state.steps.total_used = 10000   # ровно на пороге уровня 1
    assert cl.calculate_level_from_total_used_steps() == 1

    state.steps.total_used = 19999   # уровень 1 ещё держится
    assert cl.calculate_level_from_total_used_steps() == 1

    state.steps.total_used = 20000   # уровень 2
    assert cl.calculate_level_from_total_used_steps() == 2

    state.steps.total_used = 1_500_000  # порог key=8 (1.3M) пройден → new_level = 9
    assert cl.calculate_level_from_total_used_steps() == 9


def test_update_level_grants_skill_points():
    """При levelup начисляется по 1 очку навыков за каждый перешагнутый уровень."""
    state = GameState.default_new_game()
    state.steps.total_used = 50000  # → уровень 3
    state.char_level.level = 0
    state.char_level.up_skills = 0

    cl = CharLevel(state)
    cl.update_level()

    assert state.char_level.level == 3
    assert state.char_level.up_skills == 3


def test_update_level_no_change_no_points():
    state = GameState.default_new_game()
    state.steps.total_used = 25000
    state.char_level.level = 2
    state.char_level.up_skills = 5

    cl = CharLevel(state)
    cl.update_level()

    assert state.char_level.level == 2
    assert state.char_level.up_skills == 5


def test_update_level_pushes_session_event():
    """4.48.12 — повышение уровня добавляет web-уведомление level_up."""
    state = GameState.default_new_game()
    state.steps.total_used = 50000  # → уровень 3
    state.char_level.level = 0

    CharLevel(state).update_level()

    assert len(state.session_events) == 1
    ev = state.session_events[0]
    assert ev['kind'] == 'level_up'
    assert ev['from_level'] == 0
    assert ev['to_level'] == 3
    assert ev['points_gained'] == 3


def test_update_level_no_change_no_session_event():
    """4.48.12 — без перехода уровня уведомление не добавляется."""
    state = GameState.default_new_game()
    state.steps.total_used = 25000
    state.char_level.level = 2

    CharLevel(state).update_level()

    assert state.session_events == []


def test_progress_to_next_level_at_zero():
    state = GameState.default_new_game()
    state.steps.total_used = 5000
    state.char_level.level = 0
    cl = CharLevel(state)
    # 5000 / 10000 = 50%
    assert cl.progress_to_next_level() == 50.0


def test_progress_to_next_level_mid_level():
    state = GameState.default_new_game()
    state.steps.total_used = 15000
    state.char_level.level = 1  # порог уровня 1 = 10k, уровня 2 = 20k → диапазон 10k
    cl = CharLevel(state)
    # (15000 - 10000) / (20000 - 10000) = 50%
    assert cl.progress_to_next_level() == 50.0


def test_progress_bar_lvl_up_message_when_points_available():
    state = GameState.default_new_game()
    state.char_level.up_skills = 3
    cl = CharLevel(state)
    msg = cl.progress_bar_lvl_up_message()
    assert "+ 3" in msg
    assert "Skill points" in msg


def test_progress_bar_lvl_up_message_when_no_points():
    state = GameState.default_new_game()
    state.char_level.up_skills = 0
    cl = CharLevel(state)
    assert cl.progress_bar_lvl_up_message() == ""


# ---------------------------------------------------------------------------
# 4.27 — Inspiration: effective XP = total_used + int(xp_bonus).
# Без bonus поведение неизменно, с bonus уровень растёт быстрее.
# ---------------------------------------------------------------------------

def test_effective_xp_equals_total_used_when_no_bonus():
    """Без накопленного xp_bonus effective XP = total_used (back-compat)."""
    state = GameState.default_new_game()
    state.steps.total_used = 12345
    cl = CharLevel(state)
    assert cl._effective_xp() == 12345


def test_effective_xp_adds_int_of_xp_bonus():
    state = GameState.default_new_game()
    state.steps.total_used = 10000
    state.steps.xp_bonus = 500.7  # int(500.7) = 500
    cl = CharLevel(state)
    assert cl._effective_xp() == 10500


def test_calculate_level_uses_xp_bonus():
    """С xp_bonus уровень считается выше при тех же total_used."""
    state = GameState.default_new_game()
    # Порог уровня 1 (LEVEL_THRESHOLDS[0] = 10000).
    state.steps.total_used = 9000  # без bonus — уровень 0
    cl = CharLevel(state)
    assert cl.calculate_level_from_total_used_steps() == 0
    state.steps.xp_bonus = 1100.0  # effective 10100 → уровень 1
    assert cl.calculate_level_from_total_used_steps() == 1


def test_progress_to_next_level_uses_xp_bonus():
    """Прогресс-бар тоже учитывает xp_bonus."""
    state = GameState.default_new_game()
    state.steps.total_used = 10000
    state.steps.xp_bonus = 5000.0  # effective 15000
    state.char_level.level = 1     # пороги 1=10k, 2=20k → диапазон 10k
    cl = CharLevel(state)
    # (15000 - 10000) / (20000 - 10000) = 50%
    assert cl.progress_to_next_level() == 50.0


def test_progress_to_next_level_at_cap_is_100():
    """6.25 — на максимальном уровне прогресс 100%, а не 0% (шаги / inf)."""
    state = GameState.default_new_game()
    max_level = max(CharLevel.LEVEL_THRESHOLDS) + 1
    state.steps.total_used = 3_000_000
    state.char_level.level = max_level
    cl = CharLevel(state)
    assert cl.progress_to_next_level() == 100.0
    assert "100.00" in cl.progress_bar()
    assert "#" * 33 in cl.progress_bar()


def test_progress_to_next_level_last_level_before_cap_unchanged():
    """6.25 — уровень перед кэпом считает прогресс как раньше."""
    state = GameState.default_new_game()
    state.steps.total_used = 2_275_000   # середина между 2.05M и 2.5M
    state.char_level.level = 11
    assert CharLevel(state).progress_to_next_level() == 50.0


def test_update_level_ignores_downgrade(capsys, monkeypatch):
    """6.26 — XP ниже сохранённого уровня: уровень и очки не трогаем,
    ни сообщения, ни session-event'а, ни записи в history."""
    import history
    logged = []
    monkeypatch.setattr(history, 'log_event', lambda *a, **kw: logged.append(a))
    state = GameState.default_new_game()
    state.steps.total_used = 60_000      # по XP — уровень 3
    state.char_level.level = 5
    state.char_level.up_skills = 1

    CharLevel(state).update_level()

    assert state.char_level.level == 5
    assert state.char_level.up_skills == 1
    assert state.session_events == []
    assert logged == []
    assert "повысил" not in capsys.readouterr().out


def test_level_up_after_ignored_downgrade_grants_only_real_levels():
    """6.26 — после проигнорированного понижения очки начисляются только за
    уровни сверх сохранённого (не за «повторно пройденные»)."""
    state = GameState.default_new_game()
    state.steps.total_used = 60_000      # по XP — уровень 3
    state.char_level.level = 5
    state.char_level.up_skills = 0
    cl = CharLevel(state)
    cl.update_level()                    # понижение проигнорировано

    state.steps.total_used = 250_000     # по XP — уровень 5: без изменений
    cl.update_level()
    assert (state.char_level.level, state.char_level.up_skills) == (5, 0)

    state.steps.total_used = 500_000     # по XP — уровень 6: +1 очко
    cl.update_level()
    assert (state.char_level.level, state.char_level.up_skills) == (6, 1)


def test_cap_reached_via_xp_bonus_shows_100():
    """6.25 — кэп, взятый бонусным XP (Inspiration): update_level + 100%."""
    state = GameState.default_new_game()
    state.steps.total_used = 2_400_000
    state.steps.xp_bonus = 100_000.0     # эффективный XP = ровно 2.5M
    cl = CharLevel(state)
    cl.update_level()
    assert state.char_level.level == max(CharLevel.LEVEL_THRESHOLDS) + 1
    assert cl.progress_to_next_level() == 100.0


def test_level_thresholds_strictly_increasing():
    """Таблица порогов строго возрастает — иначе прогресс делит на ноль."""
    values = [v for _, v in sorted(CharLevel.LEVEL_THRESHOLDS.items())]
    assert all(a < b for a, b in zip(values, values[1:]))


def test_progress_clamped_to_zero_when_level_above_xp():
    """Сохранённый уровень выше уровня по XP (понижение игнорируется, 6.26) —
    прогресс 0%, а не отрицательный; бар ровно 33 символа."""
    state = GameState.default_new_game()
    state.steps.total_used = 60_000
    state.char_level.level = 5
    cl = CharLevel(state)
    assert cl.progress_to_next_level() == 0.0
    assert "[" + "-" * 33 + "]" in cl.progress_bar()


def test_progress_clamped_to_100_when_level_below_xp():
    """Рендер до update_level (уровень отстаёт от XP) — не больше 100%."""
    state = GameState.default_new_game()
    state.steps.total_used = 50_000
    state.char_level.level = 0
    assert CharLevel(state).progress_to_next_level() == 100.0
