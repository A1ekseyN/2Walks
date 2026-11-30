"""CharLevel — отображение и управление уровнем персонажа.

Имя `CharLevel` существует и в `state.py` (dataclass для nested-полей уровня) —
коллизия не реальная, классы живут в разных модулях и не пересекаются по импортам.
"""

from colorama import Fore, Style

from state import GameState


class CharLevel:
    """Отображение / обновление уровня персонажа на основе общего кол-ва потраченных шагов."""

    LEVEL_THRESHOLDS = {
        0: 10000,
        1: 20000,
        2: 50000,
        3: 100000,
        4: 250000,
        5: 500000,
        6: 750000,
        7: 1000000,     # + 250к
        8: 1300000,     # + 300к
        9: 1650000,     # + 350к
        # 4.64 (0.2.7k) — уровни 11..30. С 8-го по 10-й шаг между уровнями рос
        # на 50к за уровень (250к → 300к → 350к); начиная с перехода на 11-й сама прибавка растёт ещё
        # на 5к за уровень (55к, 60к, 65к, ...): 350к → 405к → 465к → 530к ...
        # Пороги 11/12 сдвинулись (было 2.05M / 2.5M). Кэп — уровень 30.
        10: 2055000,    # L11: + 405к
        11: 2520000,    # L12: + 465к
        12: 3050000,    # L13: + 530к
        13: 3650000,    # L14: + 600к
        14: 4325000,    # L15: + 675к
        15: 5080000,    # L16: + 755к
        16: 5920000,    # L17: + 840к
        17: 6850000,    # L18: + 930к
        18: 7875000,    # L19: + 1025к
        19: 9000000,    # L20: + 1125к
        20: 10230000,   # L21: + 1230к
        21: 11570000,   # L22: + 1340к
        22: 13025000,   # L23: + 1455к
        23: 14600000,   # L24: + 1575к
        24: 16300000,   # L25: + 1700к
        25: 18130000,   # L26: + 1830к
        26: 20095000,   # L27: + 1965к
        27: 22200000,   # L28: + 2105к
        28: 24450000,   # L29: + 2250к
        29: 26850000,   # L30: + 2400к
    }
    MAX_LEVEL: int = max(LEVEL_THRESHOLDS) + 1   # 30

    def __init__(self, state: GameState) -> None:
        self._state = state

    @property
    def total_used_steps(self) -> int:
        """Сырое количество потраченных шагов (без bonus от Inspiration).
        Используется для отображения «total used» в status_bar / меню."""
        return self._state.steps.total_used

    def _effective_xp(self) -> int:
        """4.27 — Inspiration: эффективный XP = total_used + накопленный
        forward-only bonus от skill 'inspiration'. Используется для расчёта
        `level` и `progress_to_next_level`. При skill=0 bonus=0 → identity
        со старой логикой (нет регрессии для существующих сейвов)."""
        return self._state.steps.total_used + int(self._state.steps.xp_bonus)

    @property
    def level(self) -> int:
        return self._state.char_level.level

    @level.setter
    def level(self, value: int) -> None:
        self._state.char_level.level = value

    def view_total_used_steps(self) -> None:
        print(f"total_used_steps: {self.total_used_steps}")

    def view_char_level(self) -> None:
        print(f"level: {self.level}")

    def update_level_char_characteristic(self) -> None:
        # Уровень синхронизируется через property setter — метод оставлен для совместимости вызовов.
        self._state.char_level.level = self.level

    def update_level_up_skills_char_characteristic(self, level_up_difference: int) -> None:
        """+ N очков навыков за каждый level-up."""
        self._state.char_level.up_skills += level_up_difference

    def calculate_level_from_total_used_steps(self) -> int:
        """Просчёт level персонажа на основе эффективного XP (см. `_effective_xp`)."""
        used_steps = self._effective_xp()
        new_level = 0
        for level, threshold in sorted(self.LEVEL_THRESHOLDS.items()):
            if used_steps >= threshold:
                new_level = level + 1
            else:
                break
        return new_level

    def update_level(self) -> None:
        """Update level, если мы переходим на следующий уровень."""
        new_level = self.calculate_level_from_total_used_steps()
        # 6.26 — уровень монотонен: понижение (например, load из legacy-сейва
        # без `steps_xp_bonus`) игнорируем, иначе up_skills уходит в минус.
        if new_level > self.level:
            level_up_difference = new_level - self.level
            old_level = self.level
            self.level = new_level
            self.update_level_up_skills_char_characteristic(level_up_difference)
            print(f"Персонаж повысил свой уровень до {self.level} уровня.")
            # 4.6 — log_event повышения уровня.
            from history import log_event
            log_event('level_up', from_level=old_level, to_level=new_level,
                      points_gained=level_up_difference)
            # 4.48.12 — web-уведомление о повышении уровня (с кнопкой
            # «Распределить» в баннере, points_gained → up_skills).
            self._state.push_session_event(
                'level_up', from_level=old_level, to_level=new_level,
                points_gained=level_up_difference)

    def progress_to_next_level(self) -> float:
        """Прогресс до следующего уровня в %, по эффективному XP (с учётом Inspiration).

        На максимальном уровне (порога следующего уровня нет) — всегда 100.0 (6.25).
        """
        if self.level >= self.MAX_LEVEL or self.level not in self.LEVEL_THRESHOLDS:
            return 100.0
        current_threshold = 0 if self.level == 0 else self.LEVEL_THRESHOLDS[self.level - 1]
        next_threshold = self.LEVEL_THRESHOLDS[self.level]

        steps_into_level = self._effective_xp() - current_threshold
        steps_needed = next_threshold - current_threshold
        if steps_needed <= 0:   # защита от дубля порога в таблице (расширение уровней, 4.64)
            return 100.0

        progress_percentage = (steps_into_level / steps_needed) * 100
        # Clamp 0..100: сохранённый уровень может расходиться с XP — выше
        # (понижение игнорируется, 6.26) или ниже (рендер до update_level).
        return max(0.0, min(100.0, progress_percentage))

    def progress_bar(self, length: int = 33) -> str:
        progress_percentage = self.progress_to_next_level()
        filled_length = int(length * progress_percentage // 100)
        bar = '#' * filled_length + '-' * (length - filled_length)
        return f"[{bar}] {Fore.GREEN}{progress_percentage:.2f}{Style.RESET_ALL} %"

    def progress_bar_lvl_up_message(self) -> str:
        if self._state.char_level.up_skills != 0:
            return f"[+ {self._state.char_level.up_skills} Skill points]"
        return ""

    def menu_skill_point_allocation(self) -> None:
        """Меню распределения очков навыков после lvl up.

        Since 0.2.4i (task 4.21): 5 опций вместо 4. Добавлена опция
        Energy Regen — отделена от Speed по той же причине что в Gym
        (см. bonus.energy_regen_interval / state.gym.energy_regen_skill).
        """
        cl = self._state.char_level
        if cl.up_skills > 0:
            print(f"\nВам доступно: + {cl.up_skills} очков навыков."
                  f" Текущие навыки от уровня персонажа:"
                  f"\n\t1. Stamina: + {cl.skill_stamina} Добавляет + 1 % к общему количеству шагов"
                  f"\n\t2. Energy: + {cl.skill_energy_max}  Добавляет + 1 ед. к общему запасу энергии"
                  f"\n\t3. Speed: + {cl.skill_speed}   Добавляет + 1 % к скорости выполнения активностей"
                  f"\n\t4. Energy Regen: + {cl.skill_energy_regen}  Добавляет + 1 % к скорости regen энергии"
                  f"\n\t5. Luck: + {cl.skill_luck}    Добавляет + 1 % к удаче."
                  f"\n\t0. Назад")
            try:
                ask = int(input(f"\nВведите навык, который хотите улучшить: \n>>> "))
                from history import log_event  # 4.6 — lazy import
                if ask == 1:
                    cl.skill_stamina += 1
                    cl.up_skills -= 1
                    print(f"\nНавык Stamina повышен до {cl.skill_stamina}.")
                    log_event('skill_alloc', skill='stamina', new_level=cl.skill_stamina)
                elif ask == 2:
                    cl.skill_energy_max += 1
                    cl.up_skills -= 1
                    print(f"\nНавык Energy повышен до {cl.skill_energy_max}.")
                    log_event('skill_alloc', skill='energy_max', new_level=cl.skill_energy_max)
                elif ask == 3:
                    cl.skill_speed += 1
                    cl.up_skills -= 1
                    print(f"\nНавык Speed Skill повышен до {cl.skill_speed}.")
                    log_event('skill_alloc', skill='speed', new_level=cl.skill_speed)
                elif ask == 4:
                    cl.skill_energy_regen += 1
                    cl.up_skills -= 1
                    print(f"\nНавык Energy Regen повышен до {cl.skill_energy_regen}.")
                    log_event('skill_alloc', skill='energy_regen', new_level=cl.skill_energy_regen)
                elif ask == 5:
                    cl.skill_luck += 1
                    cl.up_skills -= 1
                    print(f"\nНавык Luck повышен до {cl.skill_luck}.")
                    log_event('skill_alloc', skill='luck', new_level=cl.skill_luck)
                elif ask == 0:
                    return
                else:
                    print("\nНеверный ввод. Попробуйте снова.")
                    self.menu_skill_point_allocation()
            except ValueError:
                print("\nНеверный ввод. Пожалуйста, введите число.")
                self.menu_skill_point_allocation()
        else:
            print("\nУ вас нет очков навыков для распределения.")
            print(f"\nНавыки: "
                  f"\n\t1. Stamina: + {cl.skill_stamina} Добавляет + 1 % к общему количеству шагов"
                  f"\n\t2. Energy: + {cl.skill_energy_max}  Добавляет + 1 ед. к общему запасу энергии"
                  f"\n\t3. Speed: + {cl.skill_speed}   Добавляет + 1 % к скорости выполнения активностей"
                  f"\n\t4. Energy Regen: + {cl.skill_energy_regen}  Добавляет + 1 % к скорости regen энергии"
                  f"\n\t5. Luck: + {cl.skill_luck}    Добавляет + 1 % к удаче.")

    def level_status_bar(self) -> None:
        """Отображение информации об Level персонажа, Прогресс бар, lvl-up."""
        self.update_level()
        progress_bar = self.progress_bar()
        print(f"Уровень: {self.level} {progress_bar} {self.progress_bar_lvl_up_message()}")


if __name__ == "__main__":
    from characteristics import init_game_state
    print()
    state = init_game_state()
    char_level_view = CharLevel(state)
    char_level_view.view_total_used_steps()
    char_level_view.view_char_level()
    char_level_view.level_status_bar()
