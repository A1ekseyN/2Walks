"""Бонусы от навыков персонажа."""

from equipment_bonus import equipment_speed_skill_bonus
from state import GameState


def stamina_skill_bonus_def(state: GameState) -> int:
    # Бонус кол-ва шагов от навыка Stamina: stamina% от пройденного сегодня.
    # С 0.2.7y округление ПОСЛЕ умножения — как у остальных трёх бонусов шагов
    # (экипировка, очки уровня, серия). Раньше шаги округлялись до сотен до
    # умножения: 8 049 шагов × 12% давали +960 вместо +966.
    return round((state.steps.today / 100) * state.gym.stamina)


def speed_skill_equipment_and_level_bonus(x: int, state: GameState) -> int:
    # Уменьшение длительности на сумму speed-бонусов (gym + equipment + level).
    return int(x - (x / 100) * (
        state.gym.speed_skill
        + equipment_speed_skill_bonus(state)
        + state.char_level.skill_speed
    ))
