"""Work — рабочая смена. Выбор вакансии, расчёт часов, финализация по таймеру."""

from datetime import datetime, timedelta
from typing import Optional

from colorama import Fore, Style

from persistence import save_characteristic
from settings import debug_mode
from functions_02 import format_money, format_resource_shortfall, format_shift_hours, time
from equipment_bonus import equipment_speed_skill_bonus
from bonus import apply_earnings_boost, apply_energy_optimization_work, apply_move_optimization_work
from inventory import Wear_Equipped_Items
from actions import try_spend, start_work
from state import GameState


def _speed_bonus_pct(state: GameState) -> int:
    """Сумма speed-бонусов в процентах: skill + equipment + level."""
    return state.gym.speed_skill + equipment_speed_skill_bonus(state) + state.char_level.skill_speed


# Лимиты часов на ОДИН запуск / одно продление смены (общая длина смены не
# ограничена — часы складываются).
WORK_HOUR_BUTTONS = 8    # сколько почасовых кнопок 1..N показывает web
WORK_MAX_HOURS = 24      # потолок на одно нажатие, включая «Max» (web + CLI + API)


def _bulk_work_hours_by_energy(state: GameState, per_hour: int, cap: int = WORK_MAX_HOURS) -> int:
    """Сколько часов хватает энергии взять ОДНОЙ суммой (скидка
    `apply_energy_optimization_work` – на сумму за все часы, 4.22)."""
    for h in range(cap, 0, -1):
        if apply_energy_optimization_work(per_hour * h, state) <= state.energy:
            return h
    return 0


def work_energy_cost(state: GameState, per_hour: int, hours: int, extra_hours: int = 0) -> int:
    """Энергия за запуск: `hours` часов одной суммой и ещё `extra_hours` –
    каждый по цене одного часа (как отдельное нажатие «+1 ч»). От запаса
    энергии не зависит."""
    cost = apply_energy_optimization_work(per_hour * hours, state) if hours > 0 else 0
    return cost + extra_hours * apply_energy_optimization_work(per_hour, state)


def split_work_hours(state: GameState, per_hour: int, hours: int) -> tuple[int, int]:
    """Как запустить `hours` часов при текущей энергии: (одной суммой, «остаточных»).

    Скидка навыка считается от суммы за все часы, дробная часть отбрасывается,
    поэтому один час округляется выгоднее, чем несколько сразу: после запуска
    «на все» иногда оставалось энергии ещё на «+1 час». С 0.3.0q (решение
    владельца) игра делает эти два запуска сама: пока суммы за `hours` часов
    хватает – всё одной суммой (цена прежняя); не хватает – столько часов одной
    суммой, сколько хватает, а остальные – остаточные, по цене одного часа.
    Остаточный час на деле один: сумма за N часов больше, чем «сумма за N−1 +
    цена часа», не более чем на единицу. Не хватает энергии и так – (hours, 0).

    Разбивка зависит от запаса энергии, поэтому кнопка в вебе отправляет её
    вместе с числом часов («3+1»): энергия за время показа страницы успевает
    подрасти, а списаться должно то, что было на кнопке."""
    if hours < 1 or per_hour <= 0 or apply_energy_optimization_work(per_hour * hours, state) <= state.energy:
        return hours, 0
    base = _bulk_work_hours_by_energy(state, per_hour, hours)
    # Не хватает и с остаточными часами – разбивки нет (обычная сумма, для
    # текста «не хватает»); иначе получилось бы «5+3» по цене восьми нажатий.
    if base < 1 or work_energy_cost(state, per_hour, base, hours - base) > state.energy:
        return hours, 0
    return base, hours - base


def _max_work_hours_by_energy(state: GameState, per_hour: int, cap: int = WORK_MAX_HOURS) -> int:
    """Максимум часов по энергии: сколько хватает одной суммой плюс
    «остаточные» – пока остатка хватает на цену одного часа (0.3.0q)."""
    base = _bulk_work_hours_by_energy(state, per_hour, cap)
    if base < 1:
        return 0
    left = state.energy - apply_energy_optimization_work(per_hour * base, state)
    return int(min(cap, base + left // apply_energy_optimization_work(per_hour, state)))


def max_work_hours(state: GameState, requirements: dict, cap: int = WORK_MAX_HOURS) -> int:
    """Сколько часов работы покрывают текущие шаги и энергия (не больше `cap`).

    Единый расчёт для CLI (`Work.ask_hours`) и web (`_max_work_hours`):
    шаги — целочисленным делением, энергия — через
    `_max_work_hours_by_energy` (учитывает energy_optimization_work).
    """
    steps_per_hour = requirements['steps']
    # Нулевая цена шагов (move_optimization_work >= 100) не ограничивает часы.
    steps_cap = state.steps.can_use // steps_per_hour if steps_per_hour > 0 else cap
    per_hour_energy = requirements['energy']
    energy_cap = _max_work_hours_by_energy(state, per_hour_energy, cap) if per_hour_energy > 0 else cap
    return int(max(0, min(steps_cap, energy_cap, cap)))


class Work:
    """Класс для работы — UI выбора + старт сессии."""

    def __init__(self, state: GameState) -> None:
        self._state = state
        self.work_requirements = {
            'watchman': {'steps': apply_move_optimization_work(200, self._state), 'energy': 4, 'salary': 2},
            'factory': {'steps': apply_move_optimization_work(500, self._state), 'energy': 7, 'salary': 5},
            'courier_foot': {'steps': apply_move_optimization_work(1000, self._state), 'energy': 10, 'salary': 10},
            'forwarder': {'steps': apply_move_optimization_work(5000, self._state), 'energy': 30, 'salary': 50},
        }

    def work_choice(self) -> Optional[str]:
        state = self._state
        if state.work.active:
            self.add_working_hours(state.work.work_type)
            return None
        # Цикл retry на невалиде (1.5.1 — 0.2.1h, было: рекурсивный self-call).
        choices = {'1': 'watchman', '2': 'factory', '3': 'courier_foot', '4': 'forwarder'}
        while True:
            print('\n--- 🏭 Work Location 🏭 ---')
            print(f'\nSteps 🏃: {state.steps.can_use}; Energy 🔋: {state.energy}')
            hour_time = round(60 - ((60 / 100) * state.gym.speed_skill + equipment_speed_skill_bonus(state) + state.char_level.skill_speed))
            print(f'В этой локации можно устроится на работу. '
                  f'\nОплата почасовая 🕑: 1 час = {time(hour_time)}')
            # Цифры — из work_requirements (раньше энергия и зарплата были
            # литералами: у Экспедитора стояло «🔋: 50» при реальных 30).
            print('\nНа данный момент доступны вакансии:')
            for num, (key, label) in enumerate((
                    ('watchman', 'Сторож    '), ('factory', 'Завод     '),
                    ('courier_foot', 'Курьер    '), ('forwarder', 'Экспедитор')), start=1):
                req = self.work_requirements[key]
                print(f'\t{num}. {label} - 💰: {Fore.LIGHTYELLOW_EX}{req["salary"]}{Style.RESET_ALL} $ '
                      f'(🏃: {req["steps"]} + 🔋: {req["energy"]})')
            print('\t0. Вернуться назад.')
            working = input('\nВыберите вакансию, или вернитесь обратно:\n>>> ')
            if working in choices:
                self.ask_hours(choices[working])
                return working
            if working == '0':
                return working
            print('\nВы ввели не правильные данные. Попробуйте еще раз.')

    def ask_hours(self, work: str) -> None:
        state = self._state
        # Цикл retry на невалиде / ValueError (1.5.1 — 0.2.1h).
        while True:
            print(f'\nSteps 🏃: {state.steps.can_use}; Energy 🔋: {state.energy}')
            # 4.23 — apply_earnings_boost для display (state.work.salary остаётся базовой).
            base_salary = self.work_requirements[work]["salary"]
            effective_salary = apply_earnings_boost(base_salary, state)
            print(f'Вы выбрали вакансию: {Fore.GREEN}{work.title()}{Style.RESET_ALL} c зарплатой: {Fore.LIGHTYELLOW_EX}{format_money(effective_salary)}{Style.RESET_ALL} $ в час.')

            work_time_per_hour = round(60 - ((60 / 100) * state.gym.speed_skill + equipment_speed_skill_bonus(state) + state.char_level.skill_speed))
            print(f'Оплата почасовая 🕑: 1 час = {time(work_time_per_hour)}')

            # 4.22 (0.2.4j) — максимум учитывает energy_optimization_work (total
            # approach). Потолок на один запуск — WORK_MAX_HOURS (24).
            per_hour_energy = self.work_requirements[work]['energy']
            max_available_hours = max_work_hours(state, self.work_requirements[work])

            if max_available_hours < 1:
                # Не хватает даже на 1 ч — не предлагаем несуществующий диапазон и не
                # печатаем «Max work hours: 0 (…, 1 энергии)» (6.33.7).
                shortfall = format_resource_shortfall(
                    steps_need=self.work_requirements[work]['steps'], steps_have=state.steps.can_use,
                    energy_need=apply_energy_optimization_work(per_hour_energy, state),
                    energy_have=state.energy,
                )
                print(f'\n{Fore.RED}Не хватает ресурсов даже на 1 час:{Style.RESET_ALL} {shortfall}')
                return

            # 4.22 — отображение optimized total energy за max_available_hours.
            _base, _extra = split_work_hours(state, per_hour_energy, max_available_hours)
            max_total_energy = work_energy_cost(state, per_hour_energy, _base, _extra)
            print(f'Max work hours: {Fore.LIGHTBLUE_EX}{max_available_hours}{Style.RESET_ALL} '
                  f'({Fore.LIGHTCYAN_EX}{max_available_hours * self.work_requirements[work]["steps"]}{Style.RESET_ALL} шагов, '
                  f'{Fore.LIGHTGREEN_EX}{max_total_energy}{Style.RESET_ALL} энергии, '
                  f'{Fore.LIGHTYELLOW_EX}{format_money(max_available_hours * effective_salary)}{Style.RESET_ALL} $ заработка).')

            raw = input(f'\nВведите количество рабочих часов: 1 - {max_available_hours}.'
                        f'\nm. Max ({max_available_hours} ч).\n0. Выход.\n>>> ').strip().lower()
            if raw in ('m', 'ь', 'max'):   # 'ь' — RU-раскладка клавиши 'm'
                working_hours = max_available_hours
            else:
                try:
                    # Без abs(): «-12» — опечатка, а не смена на 12 ч.
                    working_hours = int(raw)
                except ValueError:
                    print('\nВы ввели неправильные данные. Попробуйте ещё раз.')
                    continue

            if 1 <= working_hours <= max_available_hours:
                # Износ экипировки — только если смена реально стартовала.
                if self.check_requirements(work, working_hours):
                    steps = working_hours * self.work_requirements[work]['steps']
                    Wear_Equipped_Items(state).decrease_durability(steps)
                return
            if working_hours == 0:
                self.work_choice()
                return
            print(f'\nНужно ввести число рабочих часов в диапазоне 1 - {max_available_hours}.')

    def add_working_hours(self, work: str) -> None:
        state = self._state
        # 4.23 — apply_earnings_boost для display активной смены.
        effective_salary = apply_earnings_boost(state.work.salary, state)
        print(f'\nПерсонаж на работе. Вы можете добавить несколько рабочих часов.'
              f'\nМесто работы: {Fore.GREEN}{state.work.work_type.title()}{Style.RESET_ALL}, '
              f'в час - {Fore.LIGHTYELLOW_EX}{format_money(effective_salary)}{Style.RESET_ALL} $ '
              f'(💰: + {Fore.LIGHTYELLOW_EX}{format_money(effective_salary * state.work.hours)}{Style.RESET_ALL} $).'
              '\n1. Добавить рабочие часы.'
              '\n0. Назад')
        ask = input('\nДобавить рабочие часы или вернуться обратно? \n>>> ')
        if ask == '1':
            self.ask_hours(work)
        elif ask == '0':
            pass
        else:
            self.work_choice()

    def check_requirements(self, work: str, working_hours: int,
                           extra_hours: Optional[int] = None) -> bool:
        """Атомарно проверяет ресурсы и стартует/продлевает рабочую сессию.

        `working_hours` – всего часов; `extra_hours` – сколько из них
        «остаточные», по цене одного часа (0.3.0q, см. `split_work_hours`).
        None – разбить сейчас, по текущей энергии (консоль, API без разбивки);
        число – разбивка с кнопки, берётся как есть."""
        state = self._state
        if working_hours < 1:
            return False
        per_hour_energy = self.work_requirements[work]['energy']
        if extra_hours is None:
            extra_hours = split_work_hours(state, per_hour_energy, working_hours)[1]
        if not 0 <= extra_hours < working_hours:
            return False

        steps_cost = working_hours * self.work_requirements[work]['steps']
        # Скидка навыка – от суммы за все часы (4.22: без плато у дешёвых
        # вакансий), с 0.3.0q – с «остаточным» часом: см. `work_energy_cost`.
        energy_cost = work_energy_cost(state, per_hour_energy, working_hours - extra_hours, extra_hours)

        if not try_spend(state, steps=steps_cost, energy=energy_cost):
            shortfall = format_resource_shortfall(
                steps_need=steps_cost, steps_have=state.steps.can_use,
                energy_need=energy_cost, energy_have=state.energy,
            )
            print(f'\n{Fore.RED}Не хватает ресурсов:{Style.RESET_ALL} {shortfall}')
            return False

        # Подсчёт нового времени окончания смены с учётом уже накопленного.
        now = datetime.now()
        current_end = state.work.end
        if current_end is not None:
            if isinstance(current_end, (int, float)):
                current_end = datetime.fromtimestamp(current_end)
            remaining = current_end - now
            if remaining < timedelta(0):
                remaining = timedelta(0)
        else:
            remaining = timedelta(0)

        raw_duration = timedelta(minutes=working_hours * 60)
        bonus_pct = _speed_bonus_pct(state)
        adjusted_duration = raw_duration - (raw_duration * bonus_pct / 100)
        new_end = now + remaining + adjusted_duration

        # state.work уже могла быть активна — сохраняем накопленные hours.
        prev_hours = state.work.hours if state.work.active else 0
        is_resume = state.work.active
        start_work(
            state,
            work_type=work,
            salary=self.work_requirements[work]['salary'],
            hours=prev_hours + working_hours,
            start=state.work.start if state.work.active else now,
            end=new_end,
        )
        # 4.6 — log_event старт смены / добавление часов.
        from history import log_event
        log_event(
            'work_extend' if is_resume else 'work_start',
            vacancy=work,
            added_hours=working_hours,
            total_hours=prev_hours + working_hours,
            salary_per_hour=self.work_requirements[work]['salary'],
            cost_steps=steps_cost,
            cost_energy=energy_cost,
        )

        print(f'\nИспользовано 🏃: {Fore.LIGHTCYAN_EX}{steps_cost}{Style.RESET_ALL} + '
              f'🔋: {Fore.GREEN}{energy_cost}{Style.RESET_ALL}.')
        print(f'Время работы 🕑: {time(working_hours * (round(60 - ((60 / 100) * state.gym.speed_skill + equipment_speed_skill_bonus(state)))))}')
        # 4.23 — preview зарплаты с earnings_boost.
        effective_salary = apply_earnings_boost(state.work.salary, state)
        print(f'Зарплата 💰: {Fore.LIGHTYELLOW_EX}{format_money(working_hours * effective_salary)}{Style.RESET_ALL} $.')
        return True


def work_check_done(state: GameState) -> GameState:
    """Финализатор работы по таймеру: атомарно начислить зарплату + save.

    4.48.5.1 (0.2.5a): atomic save-first pattern. Tentative mutate в RAM →
    save_characteristic → если STALE → rollback RAM (claim отменён, фрешный
    state придёт с Sheets через STALE response в web / handle_stale_prompt
    в CLI). Если save OK → claim подтверждён, log_event фаерится.

    Закрывает double-claim race: claim попадает в money ТОЛЬКО если Sheets
    save прошёл успешно. Web restart до сохранения = в Sheets state.work
    остаётся active → на reload web попробует финализировать заново, но это
    будет ПЕРВЫЙ commit (никакого double).

    Возвращает state (мутированный или нет) — для удобной chain-композиции.
    """
    if state.work.end is None:
        return state

    now = datetime.fromtimestamp(datetime.now().timestamp())
    if debug_mode and state.work.end >= now:
        print('\n--- Персонаж на работе ---.')

    if state.work.end <= now:
        # 4.23 — earnings_boost: state.work.salary базовая, итог считается через
        # apply_earnings_boost (recompute — учитывает текущий уровень skill,
        # даже если он был прокачан во время смены).
        base_salary = state.work.salary
        effective_salary = apply_earnings_boost(base_salary, state)
        earned = effective_salary * state.work.hours
        finished_vacancy = state.work.work_type
        finished_hours = state.work.hours

        # 4.48.5.1: snapshot для rollback при STALE.
        snap = (
            state.money,
            state.work.work_type,
            state.work.salary,
            state.work.active,
            state.work.hours,
            state.work.start,
            state.work.end,
            state.work.longest_shift_hours,
        )

        # Tentative mutate.
        # 6.4 — рекорд смены (Iron Worker, 4.62.1.5.1) пишем ДО save: иначе он
        # не попадал в записанный снапшот и терялся на следующем STALE + reload
        # (backfill из history его не восстанавливает при рекорде > 0).
        # register_event auto-hook (log_event ниже) видит уже свежее значение.
        if finished_hours > state.work.longest_shift_hours:
            state.work.longest_shift_hours = finished_hours
        state.money += earned
        state.work.work_type = None
        state.work.salary = 0
        state.work.active = False
        state.work.hours = 0
        state.work.start = None
        state.work.end = None

        # Commit в Sheets.
        status = save_characteristic()
        if status == "STALE":
            # Rollback — claim не подтверждён. На следующем reload (через
            # STALE response в web или handle_stale_prompt в CLI) фрешный
            # state с Sheets придёт с уже-финализированной сменой (если
            # CLI/другой web успел) — там money уже зачислен другим финализатором.
            (state.money, state.work.work_type, state.work.salary,
             state.work.active, state.work.hours, state.work.start,
             state.work.end, state.work.longest_shift_hours) = snap
            state.finalize_stale = True
            print('[work finalize] STALE – claim откатан, fresh reload подтянет state.')
            return state

        # Commit подтверждён — фаерим log_event + печатаем для CLI.
        print(f'\n🏭 Вы закончили работу и заработали: {Fore.LIGHTYELLOW_EX}{format_money(earned)}{Style.RESET_ALL} $ '
              f'за {Fore.LIGHTBLUE_EX}{format_shift_hours(finished_hours)}{Style.RESET_ALL}.')
        # 4.6 — log_event завершения смены. salary = итоговая (с bonus),
        # salary_base = базовая (без bonus) — для отладки.
        from history import log_event
        log_event('work_done', vacancy=finished_vacancy, hours=finished_hours,
                  salary=round(earned, 2), salary_base=base_salary,
                  earnings_boost_pct=state.gym.earnings_boost)
        # 4.48.12 — web-уведомление о завершении смены (после OK commit'а).
        state.push_session_event('work_done', vacancy=finished_vacancy,
                                 hours=finished_hours, earned=round(earned, 2))
    return state
