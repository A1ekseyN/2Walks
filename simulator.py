"""Симулятор игры (задача 4.71): игра без человека, день за днём.

Зачем: посмотреть, как идёт игра с нуля у игроков с разным числом шагов и при
разных стратегиях – за сколько дней игрок доходит до прогулки 30к и во что он
упирается по дороге.

Как устроен (решение владельца 09.12.2026 – «вариант В»): ход времени у
симулятора свой, а цены, бонусы и уровни он берёт из настоящего кода игры
(`bonus`, `skill_bonus`, `work`, `gym`, `adventure_data`, `skill_training_data`,
`level`, `actions.try_spend`, `functions.today_steps_to_yesterday_steps`).
Поэтому после правки баланса таблицы пересчитываются сами. Что симулятор
держит сам: расписание дня, «что можно запустить и когда закончится», выплату
за смену, прохождение прогулок. Эти правила сверяет с игрой `tests/test_simulator.py`.

День игрока: не спит с 8:00 до 23:59, заходит каждый час, последний заход – в
23:59. Шаги за день набираются неровно (случайными порциями по часам), сколько
их будет к вечеру, игрок не знает. В полночь шаги сгорают – как в игре.

Первый заход – БЕЗ находок и снаряжения: прогулки проходят цепочку и ничего не
приносят. Второй заход (`items=True`, ключ `--items`) – с находками,
снаряжением, продажей лишнего, кузницей и износом; цель – день, когда во всех
шести слотах надеты предметы S+ на Stamina. Находку, переодевание, продажу,
крафт и цены ремонта он берёт из игры (`drop`, `loadout`, `inventory`, `forge`).

Ничего не пишет ни в таблицу, ни в сейв: работает со своим `GameState` в памяти
и не зовёт сохранение. Функции игры из второго захода пишут журнал событий –
поэтому на время прогона включён пробный режим (`settings.dry_run`), в котором
журнал молчит; после прогона режим возвращается, каким был.

Запуск:  .venv/bin/python simulator.py            – первый заход: полный прогон и таблицы
         .venv/bin/python simulator.py --quick    – быстрый прогон (меньше повторов)
         .venv/bin/python simulator.py --items    – второй заход (считает и первый – для сравнения)
"""

from __future__ import annotations

import argparse
import contextlib
import io
import math
import random
import statistics
from dataclasses import dataclass, field
from typing import Callable, Optional

from actions import try_spend
from adventure_data import ADVENTURE_PREREQ, adventure_data_table, unlock_need
from bonus import (
    apply_earnings_boost, apply_energy_optimization_adventure, apply_energy_optimization_gym,
    apply_money_saving, apply_move_optimization_adventure,
    apply_move_optimization_gym, auto_collect_pending_drop, backpack_capacity, compute_energy_max,
    energy_regen_interval, forge_repair_multiplier, regen_points,
)
from drop import Drop_Item
from equipment_bonus import _is_broken
from forge import (
    GRADE_TIER, _recalc_item_price, craft_duration, craft_item, crafting_cost_effective,
    find_craftable_groups, repair_cost_effective, repair_duration,
)
from inventory import Wear_Equipped_Items, _resolve_pending_drop_sell_new, _sell_item_at_index
from item_fields import first
from loadout import _ITEM_TYPE_TO_SLOTS, _best_backpack, apply_loadout, preview_loadout_diff
from functions import today_steps_to_yesterday_steps, total_bonus_steps
from gym import _apply_speed_bonus
from level import CharLevel
from skill_bonus import speed_skill_equipment_and_level_bonus
from skill_training_data import MAX_GYM_SKILL_LEVEL, skill_training_table
from state import GameState
from work import Work, _speed_bonus_pct, max_work_hours, split_work_hours, work_energy_cost

MAX_SKILL_LEVEL = MAX_GYM_SKILL_LEVEL          # потолок навыка – из таблицы игры

# Второй заход: находки, снаряжение, кузница. Цель – во всех шести слотах надеты
# предметы S+ на Stamina (рюкзак и «Ноги» не считаются – решение владельца).
SET_SLOTS = tuple(slot for slots in _ITEM_TYPE_TO_SLOTS.values() for slot in slots)
SET_LADDER = (('A', 3), ('S', 4), ('S+', 5))   # ступень комплекта → грейд не ниже
FORGE_SKILLS = ('forge_steps_saving', 'forge_money_saving', 'forge_repair_quality', 'forge_speed')
REPAIR_BELOW = 15                               # чинить, когда качество ниже
REPAIR_STEP = 30                                # и не больше стольких пунктов за раз
REPAIR_FROM_TIER = 3                            # чинить только грейд A и выше: слабое дешевле найти заново
# Почему пара для крафта есть, а собрать её в этот заход не вышло.
CRAFT_BLOCKS = ('кузница занята', 'шаги', 'энергия', 'деньги')
# Что надевать, если на Stamina в слот ничего нет: запас энергии, затем скорость, затем удача.
_SPARE_ORDER = {'stamina': 3, 'energy_max': 2, 'speed_skill': 1, 'luck': 0}
def _walk_chain() -> tuple[str, ...]:
    """Цепочка прогулок – из данных игры: от той, у которой нет предыдущей, по
    `ADVENTURE_PREREQ` до последней."""
    after = {prev: name for name, prev in ADVENTURE_PREREQ.items()}
    name = next(n for n in adventure_data_table if n not in ADVENTURE_PREREQ)
    chain: list[str] = [str(name)]
    while chain[-1] in after:
        chain.append(str(after[chain[-1]]))
    return tuple(chain)


WALKS = _walk_chain()
GOAL = WALKS[-1]                                # последняя прогулка цепочки – 30к
WALK_LABELS = {'walk_easy': 'озеро', 'walk_normal': 'район', 'walk_hard': 'лес (10к)', 'walk_15k': '15к',
               'walk_20k': '20к', 'walk_25k': '25к', 'walk_30k': '30к'}

# Заходы в игру: каждый час с 8:00 до 23:00 и последний – в 23:59 (минуты от полуночи).
LOGINS = tuple(h * 60 for h in range(8, 24)) + (23 * 60 + 59,)
DAY_START, DAY_END = LOGINS[0], LOGINS[-1]
DAY_MIN = 24 * 60


# ----- Игроки -----

@dataclass(frozen=True)
class Player:
    key: str
    label: str
    median: int                  # шагов в обычный день
    sigma: float = 0.35          # разброс по дням (логнормальное распределение)

    def share_10k(self) -> float:
        """Доля дней с 10 000 шагов и больше."""
        z = (math.log(10000) - math.log(self.median)) / self.sigma
        return 0.5 * math.erfc(z / math.sqrt(2))


PLAYERS = (
    Player('p04', 'около 4 тыс.', 4000),
    Player('p07', 'около 7 тыс.', 7000),
    Player('p10', 'около 10 тыс.', 10000),
    Player('p13', 'около 13 тыс.', 13000),
    Player('p16', 'около 16 тыс.', 16000),
    Player('p20', 'около 20 тыс.', 20000),
)


# ----- Стратегии -----

@dataclass(frozen=True)
class Strategy:
    key: str
    label: str
    # Что покупать, по убыванию важности: 'walk' – следующая прогулка цепочки,
    # иначе имя навыка Спортзала. Кортеж имён в скобках – «качать поровну»:
    # берётся тот из них, у кого уровень ниже.
    priorities: tuple
    save: bool = True            # копить шаги до вечера ради главной покупки дня
    # Куда идут очки уровня: 'auto' – в запас энергии, если самое желанное стоит
    # больше энергии, чем вмещает запас, иначе в шаги; либо имя поля – всегда туда.
    points: str = 'auto'


_STEPS = ('stamina',)
_CORE = ('stamina', 'energy_max_skill', 'move_optimization_adventure')
_WIDE = ('stamina', 'energy_max_skill', 'move_optimization_adventure', 'move_optimization_gym',
         'inspiration', 'earnings_boost', 'money_saving', 'energy_regen_skill', 'speed_skill',
         'energy_optimization_adventure', 'energy_optimization_gym')
_MONEY = ('earnings_boost', 'money_saving', 'move_optimization_work')

STRATEGIES = (
    Strategy('walk_now', 'Прогулки вперёд, шаги тратит сразу', ('walk', 'stamina', 'energy_max_skill'), save=False),
    Strategy('walk_save', 'Прогулки вперёд, копит до вечера', ('walk', 'stamina', 'energy_max_skill')),
    Strategy('stamina', 'Сначала Stamina, потом прогулки', ('stamina', 'walk', 'energy_max_skill')),
    Strategy('core', 'Три главных навыка поровну', (_CORE, 'walk')),
    Strategy('wide', 'Всё понемногу (11 навыков поровну)', (_WIDE, 'walk')),
    Strategy('money', 'Сначала деньги, потом главные навыки', (_MONEY, _CORE, 'walk')),
    Strategy('wide_steps', 'Всё понемногу, очки уровня только в шаги', (_WIDE, 'walk'), points='skill_stamina'),
)


# ----- Сам симулятор -----

@dataclass
class Result:
    player: str
    strategy: str
    seed: int
    days: int                                   # сколько дней сыграно
    walk_day: dict = field(default_factory=dict)   # прогулка → день первого прохождения
    walk_count: dict = field(default_factory=dict) # прогулка → сколько раз пройдена
    level_day: dict = field(default_factory=dict)  # уровень персонажа → день
    skills: dict = field(default_factory=dict)     # навык → уровень в конце
    level: int = 0
    money: float = 0.0
    blocked: dict = field(default_factory=dict)    # чего не хватало на самое желанное → число дней
    wasted_steps: int = 0                          # шагов сгорело в полночь
    walked: int = 0                                # шагов пройдено всего
    available: int = 0                             # шагов было доступно всего (пройдено + бонусы)
    set_day: dict = field(default_factory=dict)    # ступень комплекта ('A', 'S', 'S+') → день
    found: int = 0                                 # предметов найдено
    crafted: int = 0                               # собрано в кузнице
    repaired: int = 0                              # ремонтов
    repair_points: float = 0.0                     # пунктов качества заказано в ремонт
    sold: float = 0.0                              # выручено за проданные предметы
    junk: int = 0                                  # заходов без экипировки с вещью на продажу (0.3.0k)
    junk_money: float = 0.0                        # выручено за такие вещи
    useful: int = 0                                # из найденного – на Stamina в незакрытый слот
    lost_space: int = 0                            # нужных предметов продано, потому что не было места
    craft_blocked: dict = field(default_factory=dict)  # причина → заходов, когда пару не дали собрать
    at_set: dict = field(default_factory=dict)     # те же счётчики на день, когда собран комплект S+

    @property
    def done_day(self) -> Optional[int]:
        day: Optional[int] = self.walk_day.get(GOAL)
        return day


class Sim:
    """Одна игра одного игрока. Время – в минутах от начала первого дня."""

    def __init__(self, player: Player, strategy: Strategy, seed: int = 0, max_days: int = 1500,
                 items: bool = False):
        self.player, self.strategy = player, strategy
        # `items` – второй заход: прогулки приносят находки, игрок носит, продаёт,
        # чинит и собирает снаряжение, а игра идёт до полного комплекта S+ на Stamina.
        self.items = items
        self.forge: Optional[dict] = None      # {'end', 'item'} – крафт; с 'repair' – ремонт
        self._crafted: list[dict] = []         # предметы, собранные в кузнице (по ссылке)
        self.rng = random.Random(f'{player.key}:{seed}')
        # Находки игра бросает общим генератором случайных чисел – держим для них
        # своё состояние, чтобы прогон повторялся и не зависел от соседних.
        self._game_random = random.Random(f'drop:{player.key}:{seed}').getstate()
        self.max_days = max_days
        self.state = GameState.default_new_game()
        self.day = 0                 # номер дня с единицы
        self.now = 0                 # минуты от начала первого дня
        self.day_steps = 0           # сколько шагов игрок пройдёт сегодня (сам он этого не знает)
        self.day_shape: tuple = ()   # какая доля шагов дня набрана к каждому заходу
        self.energy_carry = 0.0      # секунды, накопленные к следующей единице энергии
        self.work: Optional[dict] = None       # {'kind', 'salary', 'hours', 'end'}
        self.training: Optional[dict] = None   # {'skill', 'end'}
        self.walk: Optional[dict] = None       # {'name', 'end'}
        self.result = Result(player.key, strategy.key, seed, 0)

    # --- цены: настоящие формулы игры ---

    def skill_cost(self, skill: str) -> Optional[dict]:
        """Цена следующего уровня навыка (шаги, энергия, деньги, минуты) или None на потолке."""
        raw = skill_training_table.get(getattr(self.state.gym, skill) + 1)
        if raw is None:
            return None
        s = self.state
        return {'steps': apply_move_optimization_gym(raw['steps'], s),
                'energy': apply_energy_optimization_gym(raw['energy'], s),
                'money': apply_money_saving(raw['money'], s),
                # Как в игре: длительность считается в секундах от целых минут таблицы.
                'minutes': _apply_speed_bonus(round(raw['time']) * 60, s) / 60}

    def walk_cost(self, name: str) -> dict:
        data: dict = dict(adventure_data_table[name])
        data = apply_move_optimization_adventure(data, self.state)
        data = apply_energy_optimization_adventure(data, self.state)
        return {'steps': data['steps'], 'energy': data['energy'], 'money': 0.0,
                'minutes': max(1, speed_skill_equipment_and_level_bonus(int(data['time']), self.state))}

    def next_walk(self) -> Optional[str]:
        """Следующая непройденная прогулка цепочки, если она уже открыта."""
        counters = self.state.adventure.counters
        for name in WALKS:
            if counters.get(name, 0) < unlock_need(name):
                prereq = ADVENTURE_PREREQ.get(name)
                if prereq and counters.get(prereq, 0) < unlock_need(prereq):
                    return None
                return name
        return None                                   # вся цепочка пройдена

    # --- ход времени ---

    def _regen(self, minutes: float) -> None:
        """Энергия копится по настоящему интервалу игры, не выше максимума. Если
        максимум упал (оборвалась серия дней), лишняя энергия срезается – как в игре."""
        s = self.state
        cap = compute_energy_max(s)
        if s.energy >= cap:
            s.energy = cap
            self.energy_carry = 0.0
            return
        interval = energy_regen_interval(60, s)
        self.energy_carry += minutes * 60
        gained = regen_points(self.energy_carry, interval)
        self.energy_carry = max(0.0, self.energy_carry - gained * interval)
        s.energy = min(cap, s.energy + gained)
        if s.energy >= cap:
            self.energy_carry = 0.0

    def _finish_sessions(self) -> None:
        s = self.state
        if self.work and self.work['end'] <= self.now:
            # Как в игре: ставка базовая, надбавка «Бонус к зарплате» – по уровню на момент выплаты.
            s.money = round(s.money + apply_earnings_boost(self.work['salary'], s) * self.work['hours'], 2)
            self.work = None
        if self.training and self.training['end'] <= self.now:
            skill = self.training['skill']
            setattr(s.gym, skill, getattr(s.gym, skill) + 1)
            self.training = None
        if self.walk and self.walk['end'] <= self.now:
            name = self.walk['name']
            s.adventure.counters[name] = s.adventure.counters.get(name, 0) + 1
            self.result.walk_day.setdefault(name, self.day)
            self.result.walk_count[name] = self.result.walk_count.get(name, 0) + 1
            self.walk = None
            if self.items:
                self._drop(name)
        if self.forge and self.forge['end'] <= self.now:
            job, self.forge = self.forge, None
            item = job['item']
            if 'repair' in job:
                # Как в игре: качество прибавляется, когда ремонт закончен.
                quality = float(first(item, 'quality', 0) or 0)
                item['quality'][0] = min(100.0, quality + job['repair'] * forge_repair_multiplier(s))
                _recalc_item_price(item)
                self.result.repaired += 1
            else:
                self.result.crafted += 1
                self._crafted.append(item)
            s.inventory.append(item)                 # из кузницы предмет возвращается в инвентарь
            self._gear()

    def _recount_steps(self) -> None:
        """Доступные шаги – по формуле игры: пройдено − потрачено + бонусы."""
        s = self.state
        s.steps.can_use = s.steps.today - s.steps.used + total_bonus_steps(s)

    def _level_up(self) -> None:
        s = self.state
        new_level = CharLevel(s).calculate_level_from_total_used_steps()
        if new_level > s.char_level.level:
            s.char_level.up_skills += new_level - s.char_level.level
            for lv in range(s.char_level.level + 1, new_level + 1):
                self.result.level_day.setdefault(lv, self.day)
            s.char_level.level = new_level
        while s.char_level.up_skills > 0:               # очки уровня тратит сразу
            field_name = self.strategy.points
            if field_name == 'auto':
                # Смотрим на все желания, включая те, что сейчас заняты идущей
                # тренировкой или прогулкой: следующий уровень всё равно упрётся в запас.
                short = any(cost['energy'] > compute_energy_max(s)
                            for _, _, cost in self._wishes(include_busy=True))
                field_name = 'skill_energy_max' if short else 'skill_stamina'
            setattr(s.char_level, field_name, getattr(s.char_level, field_name) + 1)
            s.char_level.up_skills -= 1

    def _login(self, minute: int) -> None:
        at = (self.day - 1) * DAY_MIN + minute
        elapsed = at - self.now
        self.now = at
        self._finish_sessions()
        s = self.state
        s.steps.today = round(self.day_steps * self.day_shape[LOGINS.index(minute)])
        self._regen(elapsed)                  # после шагов: запас энергии зависит от серии дней
        self._level_up()
        self._recount_steps()
        self._act(last=minute == DAY_END)
        self._level_up()
        self._recount_steps()

    # --- решения игрока ---

    def _pick(self, item: object) -> Optional[str]:
        """Развернуть «качать поровну»: навык с наименьшим уровнем из группы."""
        if isinstance(item, tuple):
            open_skills = [str(k) for k in item if getattr(self.state.gym, k) < MAX_SKILL_LEVEL]
            return min(open_skills, key=lambda k: int(getattr(self.state.gym, k))) if open_skills else None
        return str(item)

    def _wishes(self, include_busy: bool = False) -> list[tuple[str, str, dict]]:
        """Что игрок хочет купить, по убыванию важности: (вид, имя, цена).
        Тренировку нельзя начать, пока идёт другая, прогулку – пока идёт прогулка:
        такие желания пропускаются, если не попросить `include_busy`."""
        out = []
        if self.items and self._forge_locked() and any(self._forge_work()) \
                and (include_busy or self.training is None):
            # Есть что собрать или починить, а кузница закрыта – открыть её первым
            # уровнем любого кузнечного навыка.
            cost = self.skill_cost(FORGE_SKILLS[0])
            if cost:
                out.append(('skill', FORGE_SKILLS[0], cost))
        for item in self.strategy.priorities:
            name = self._pick(item)
            if name is None:
                continue
            if name == 'walk':
                walk = self.next_walk()
                if include_busy or self.walk is None:
                    if walk:
                        out.append(('walk', walk, self.walk_cost(walk)))
                    if self.items and SET_LADDER[-1][0] not in self.result.set_day:
                        # За находками (пока комплект не собран) – уже открытые прогулки,
                        # от дальней к ближней: возьмётся первая, на которую сегодня хватает.
                        opened = WALKS[:WALKS.index(walk)] if walk else WALKS
                        out.extend(('walk', w, self.walk_cost(w)) for w in reversed(opened))
            elif include_busy or self.training is None:
                cost = self.skill_cost(name)
                if cost:
                    out.append(('skill', name, cost))
        return out

    def _affordable(self, cost: dict) -> bool:
        s = self.state
        return bool(s.steps.can_use >= cost['steps'] and s.energy >= cost['energy'] and s.money >= cost['money'])

    def _buy(self, kind: str, name: str, cost: dict) -> None:
        if not try_spend(self.state, steps=cost['steps'], energy=cost['energy'], money=cost['money']):
            raise RuntimeError(f'симулятор купил недоступное: {kind} {name}')
        self._wear(cost['steps'])
        if kind == 'walk':
            self.walk = {'name': name, 'end': self.now + cost['minutes']}
        else:
            self.training = {'skill': name, 'end': self.now + cost['minutes']}

    def _projected_steps(self) -> int:
        """Сколько шагов, по ощущению игрока, у него будет к концу дня: он не
        знает будущего и продлевает сегодняшний темп (утром – свой обычный день)."""
        s = self.state
        minute = self.now % DAY_MIN
        share = (minute - DAY_START) / (DAY_END - DAY_START)
        today_end = s.steps.today / share if share >= 0.25 else self.player.median
        # Доля бонусных шагов – та же, что уже действует сегодня; утром, пока шагов
        # ноль, считаем её на своём обычном дне.
        base = s.steps.today
        if base <= 0:
            s.steps.today = self.player.median
            bonus = total_bonus_steps(s) / self.player.median
            s.steps.today = base
        else:
            bonus = total_bonus_steps(s) / base
        return int(today_end * (1 + bonus)) - s.steps.used

    def _work(self, budget: Optional[int] = None, extend: bool = False, keep_energy: int = 0) -> bool:
        """Шаги и энергия – в смену: ту, что принесёт больше денег за этот
        заход. `budget` – сколько шагов можно потратить (остальное игрок
        бережёт на главную покупку дня).

        Идущую смену игрок днём НЕ продлевает: зарплата приходит только в
        конце смены, и тот, кто добавляет часы при каждом заходе, не получит
        её никогда. Продлевает он только в последний заход дня (`extend`) –
        иначе шаги сгорят в полночь. `keep_energy` – сколько энергии оставить
        нетронутой (на главную покупку дня)."""
        s = self.state
        if self.work and not extend:
            return False
        reqs = Work(s).work_requirements

        minutes_per_hour = 60 * (1 - _speed_bonus_pct(s) / 100)
        # Смена должна закончиться до следующего вечернего захода: иначе игрок
        # продлевал бы её каждую ночь и не получил бы зарплату никогда.
        busy_until = max(self.work['end'], self.now) if self.work else self.now
        room = (self.now + DAY_MIN - 60) - busy_until

        def hours_for(k: str) -> int:
            h = max_work_hours(s, reqs[k])
            # Энергию под главную покупку смена не трогает.
            while h > 0 and s.energy - work_energy_cost(s, reqs[k]['energy'], *split_work_hours(s, reqs[k]['energy'], h)) < keep_energy:
                h -= 1
            if budget is not None and reqs[k]['steps'] > 0:
                h = min(h, budget // reqs[k]['steps'])
            if minutes_per_hour > 0:
                h = min(h, int(room // minutes_per_hour))
            return max(0, h)

        if self.work:
            kind = self.work['kind']
        else:
            kind = max(reqs, key=lambda k: (hours_for(k) * reqs[k]['salary'], reqs[k]['salary']))
        hours = hours_for(kind)
        if hours < 1:
            return False
        steps = hours * reqs[kind]['steps']
        energy = work_energy_cost(s, reqs[kind]['energy'], *split_work_hours(s, reqs[kind]['energy'], hours))
        if not try_spend(s, steps=steps, energy=energy):
            return False
        self._wear(steps)
        minutes = hours * minutes_per_hour
        if self.work:
            self.work['hours'] += hours
            self.work['end'] = max(self.work['end'], self.now) + minutes
        else:
            self.work = {'kind': kind, 'salary': reqs[kind]['salary'], 'hours': hours, 'end': self.now + minutes}
        return True

    def _act(self, last: bool) -> None:
        """Один заход в игру.

        Без копилки: покупает первое доступное по списку желаний, остаток
        сразу отдаёт в смену. С копилкой: выбирает главную покупку дня – первую
        из списка, на которую шагов к вечеру должно хватить, – и бережёт на неё
        ровно столько, сколько не доберёт за остаток дня; излишек отдаёт в
        смену сразу. Если сегодня ни на что не хватит – копить незачем, всё
        идёт в смену. В последний заход дня (23:59) покупает всё, что может, и
        отдаёт остаток в смену: в полночь шаги сгорают.
        """
        if self.items and self._forge_job(repairs=False):
            # Собрать готовую пару – первым делом: это дёшево, и ради этого игрок
            # и ходит за находками. Ремонт – ниже, после покупок по списку.
            self._recount_steps()
        reserve = 0                                         # сколько шагов придержать на главную покупку
        keep_energy = 0                                     # и сколько энергии
        for _ in range(8):                                  # за заход – не больше нескольких покупок
            wishes = self._wishes()
            if not wishes:
                break
            if self.strategy.save and not last:
                projected = self._projected_steps()
                cap = compute_energy_max(self.state)
                # Главная покупка дня – та, на которую хватит шагов к вечеру, запаса
                # энергии и денег. Копить весь день на то, что всё равно не купить,
                # игрок не станет.
                target = next((w for w in wishes if w[2]['steps'] <= projected
                               and w[2]['energy'] <= cap and w[2]['money'] <= self.state.money), None)
                if target is None:
                    break                                   # сегодня ни на что не хватит – не копим
                if not self._affordable(target[2]):
                    still_coming = max(0, projected - self.state.steps.can_use)
                    reserve = max(0, target[2]['steps'] - still_coming)
                    keep_energy = target[2]['energy']
                    break
                self._buy(*target)
            else:
                pick = next((w for w in wishes if self._affordable(w[2])), None)
                if pick is None:
                    break
                self._buy(*pick)
            self._recount_steps()
        if self.items:
            # Ремонт (и крафт, если раньше не хватило) – после покупок по списку и
            # только на то, что не отложено на главную покупку дня.
            if self._forge_job(reserve=0 if last else reserve, keep_energy=0 if last else keep_energy):
                self._recount_steps()
        if last:
            self._note_block()
            for _ in range(6):                              # одно нажатие – не больше 24 часов смены
                if not self._work(extend=True):
                    break
        else:
            self._work(budget=max(0, self.state.steps.can_use - reserve), keep_energy=keep_energy)

    def _note_block(self) -> None:
        """Почему самое желанное не куплено к концу дня. Причины по порядку:
        «занято» – идёт другая тренировка или прогулка; «шаги» – не хватило бы
        и всех шагов дня; «энергия» – цена выше всего запаса энергии; «деньги»;
        «уже потрачено» – ресурсов дня хватило бы, но они ушли на другое."""
        wishes = self._wishes(include_busy=True)
        if not wishes:
            return
        kind, _, cost = wishes[0]
        s = self.state
        busy = (self.walk is not None) if kind == 'walk' else (self.training is not None)
        if not busy and self._affordable(cost):
            return
        full = s.steps.today + total_bonus_steps(s)           # все шаги дня, не потрать игрок ничего
        reason = ('занято' if busy else
                  'шаги' if full < cost['steps'] else
                  'энергия' if compute_energy_max(s) < cost['energy'] else
                  'деньги' if s.money < cost['money'] else 'уже потрачено')
        self.result.blocked[reason] = self.result.blocked.get(reason, 0) + 1

    # --- второй заход: находки, снаряжение, кузница ---

    def _game(self, fn: Callable, *args: object) -> object:
        """Вызвать функцию игры: без её печати в консоль и со своим состоянием
        общего генератора случайных чисел."""
        outer = random.getstate()
        random.setstate(self._game_random)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                return fn(*args)
        finally:
            self._game_random = random.getstate()
            random.setstate(outer)
            self.state.session_events.clear()            # уведомления для экрана игры здесь не нужны

    def _wear(self, steps: int) -> None:
        """Износ надетого – как в игре: при каждой трате шагов на дело."""
        if self.items and steps > 0 and any(getattr(self.state.equipment, slot) for slot in SET_SLOTS + ('back',)):
            self._game(Wear_Equipped_Items(self.state).decrease_durability, steps)

    def _drop(self, walk: str) -> None:
        s = self.state
        size, pending, money = len(s.inventory), s.pending_drop, s.money
        events: list = []
        self._game(Drop_Item().item_collect, walk, s, events)
        new = s.inventory[-1] if len(s.inventory) > size else (
            s.pending_drop if s.pending_drop is not pending else None)
        if new is not None:
            self.result.found += 1
            if self._keep(new):
                self.result.useful += 1
        elif any(kind == 'junk_sold' for kind, _ in events):  # экипировки нет – вещь на продажу (0.3.0k)
            self.result.junk += 1
            self.result.junk_money += s.money - money
        elif s.money > money:                                # места нет вовсе – игра сама продала находку
            self.result.found += 1
            self.result.sold += s.money - money
        self._gear()

    def _is_set_item(self, item: Optional[dict], tier: int = 0) -> bool:
        return bool(item and first(item, 'characteristic', None) == 'stamina' and not _is_broken(item)
                    and GRADE_TIER.get(first(item, 'grade', None), 0) >= tier)

    def _check_set(self) -> None:
        eq, res = self.state.equipment, self.result
        for label, tier in SET_LADDER:
            if label not in res.set_day and all(
                    self._is_set_item(getattr(eq, slot), tier) for slot in SET_SLOTS):
                res.set_day[label] = self.day
                if label == SET_LADDER[-1][0]:
                    # Счётчики на день сбора комплекта: дальше игрок идёт к 30к, и
                    # итог за всю игру к цене комплекта отношения не имеет.
                    res.at_set = {
                        'found': res.found, 'useful': res.useful, 'crafted': res.crafted,
                        'repaired': res.repaired, 'repair_points': res.repair_points, 'sold': res.sold,
                        'lost_space': res.lost_space, 'craft_blocked': dict(res.craft_blocked),
                        'walk_count': dict(res.walk_count), 'money': self.state.money,
                        'level': self.state.char_level.level, 'stamina': self.state.gym.stamina,
                        'from_forge': sum(1 for slot in SET_SLOTS
                                          if any(getattr(eq, slot) is it for it in self._crafted)),
                    }

    def _score(self, item: dict) -> tuple:
        """Чем предмет лучше для игрока: сначала на Stamina, потом по грейду и качеству."""
        kind = _SPARE_ORDER.get(first(item, 'characteristic', None), -1)
        return (kind, GRADE_TIER.get(first(item, 'grade', None), 0), float(first(item, 'quality', 0) or 0))

    def _dress(self) -> bool:
        """Надеть лучшее: в каждый слот – лучший подходящий предмет из надетого и
        инвентаря; сломанное не носит. Само переодевание – функцией игры (с её
        проверкой места); False – игра отказала, ничего не изменилось."""
        s = self.state
        # Надетое – первым: при равенстве предмет остаётся на месте.
        pool = [getattr(s.equipment, slot) for slot in SET_SLOTS if getattr(s.equipment, slot) is not None]
        pool += list(s.inventory)
        target: dict[str, Optional[dict]] = {'legs': s.equipment.legs, 'back': _best_backpack(s)}
        used: list[dict] = []
        for item_type, slots in _ITEM_TYPE_TO_SLOTS.items():
            fits = sorted((it for it in pool if first(it, 'item_type', None) == item_type and not _is_broken(it)),
                          key=self._score, reverse=True)
            for slot in slots:
                pick = next((it for it in fits if not any(it is u for u in used)), None)
                target[slot] = pick
                if pick is not None:
                    used.append(pick)
        if not preview_loadout_diff(s, target):
            return True                                      # менять нечего
        answer: tuple = self._game(apply_loadout, s, target)  # type: ignore[assignment]
        return bool(answer[0])

    def _keep(self, item: dict) -> bool:
        """Стоит ли держать предмет в инвентаре: только на Stamina и только пока
        слоты этого типа не закрыты S+."""
        item_type = first(item, 'item_type', None)
        if first(item, 'characteristic', None) != 'stamina' or item_type not in _ITEM_TYPE_TO_SLOTS:
            return False
        return not all(self._is_set_item(getattr(self.state.equipment, slot), 5)
                       for slot in _ITEM_TYPE_TO_SLOTS[item_type])

    def _sell(self, index: int) -> None:
        before = self.state.money
        self._game(_sell_item_at_index, self.state, index)
        self.result.sold += self.state.money - before

    def _tidy(self) -> None:
        """Продать лишнее. Сначала всё, что не пригодится; если места всё равно
        нет – самые слабые из оставленных, у которых нет пары для крафта (пара
        может быть и надета)."""
        s = self.state

        def key(item: dict) -> tuple:
            return (first(item, 'item_type', None), first(item, 'grade', None))

        for index in range(len(s.inventory) - 1, -1, -1):
            if not self._keep(s.inventory[index]):
                self._sell(index)
        while s.inventory and len(s.inventory) >= backpack_capacity(s):
            keys = [key(it) for it in s.inventory]
            worn = [key(it) for it in (getattr(s.equipment, slot) for slot in SET_SLOTS)
                    if it is not None and first(it, 'characteristic', None) == 'stamina']
            singles = [i for i, k in enumerate(keys) if (keys + worn).count(k) == 1] or list(range(len(keys)))
            self._sell(min(singles, key=lambda i: self._score(s.inventory[i])))
            self.result.lost_space += 1

    def _gear(self) -> None:
        """Разобрать снаряжение после любого изменения: надеть лучшее, продать
        лишнее, забрать отложенную находку, отметить ступени комплекта."""
        if not self.items:
            return
        s = self.state
        for _ in range(3):
            dressed = self._dress()
            self._tidy()
            collected = s.pending_drop is not None and self._game(auto_collect_pending_drop, s) is not None
            if dressed and not collected:
                break                    # иначе – ещё круг: игра отказала из-за места или пришла находка
        # 0.3.0o – с ждущей находкой игра новую прогулку не начнёт. Обычно до
        # этого места находка уже подобрана: `_tidy` освобождает слот продажей
        # лишнего, и игра кладёт её в инвентарь. Ветка – страховка на случай,
        # когда подобрать не вышло (правило подбора в игре изменится): тогда
        # игрок находку продаёт, а не уходит на прогулку с ней в ожидании.
        if s.pending_drop is not None:
            money = s.money
            self._game(_resolve_pending_drop_sell_new, s)
            self.result.sold += s.money - money
            self.result.lost_space += 1          # как и продажа из-за места в `_tidy`
        self._check_set()

    def _forge_locked(self) -> bool:
        return not any(getattr(self.state.gym, skill) >= 1 for skill in FORGE_SKILLS)

    def _forge_work(self) -> tuple[list, list]:
        """Работа для кузницы: (что починить, какие пары собрать). Чинить стоит
        предмет комплекта грейда A и выше с качеством ниже порога (надетый или
        отложенный) и такой же рюкзак; собирать – пары одинаковых предметов на
        Stamina."""
        s = self.state

        def worth(item: Optional[dict]) -> bool:
            return bool(item is not None and GRADE_TIER.get(first(item, 'grade', None), 0) >= REPAIR_FROM_TIER
                        and float(first(item, 'quality', 100) or 0) < REPAIR_BELOW)

        tired: list[tuple[dict, Optional[str]]] = [
            (getattr(s.equipment, slot), slot) for slot in SET_SLOTS
            if worth(getattr(s.equipment, slot)) and first(getattr(s.equipment, slot), 'characteristic', None) == 'stamina']
        if worth(s.equipment.back):
            tired.append((s.equipment.back, 'back'))
        tired += [(it, None) for it in s.inventory if worth(it) and self._keep(it)]
        pairs = [g for g in find_craftable_groups(s)
                 if g['characteristic'] == 'stamina' and g['next_grade'] and g['item_type'] in _ITEM_TYPE_TO_SLOTS]
        return tired, pairs

    def _forge_job(self, reserve: int = 0, keep_energy: int = 0, repairs: bool = True) -> bool:
        """Занять кузницу: починить или собрать. Как в игре – ресурсы уходят сразу,
        предмет забирается (из слота тоже) и возвращается в инвентарь по таймеру;
        цены, длительность и результат крафта – функциями игры. `reserve` шагов и
        `keep_energy` энергии отложены на главную покупку дня – их кузница не берёт.
        `repairs=False` – только крафт."""
        s = self.state
        tired, pairs = self._forge_work()
        if not repairs:
            tired = []
        if not (tired or pairs) or self._forge_locked():
            return False
        if self.forge is not None:
            if pairs and repairs:                            # причину пишем раз за заход
                self.result.craft_blocked['кузница занята'] = self.result.craft_blocked.get('кузница занята', 0) + 1
            return False
        steps_free, energy_free = max(0, s.steps.can_use - reserve), max(0, s.energy - keep_energy)
        for item, slot in sorted(tired, key=lambda pair: float(first(pair[0], 'quality', 0) or 0)):
            one_steps, one_money, one_energy = repair_cost_effective(1, s)
            limits = [REPAIR_STEP, int(100 - float(first(item, 'quality', 0) or 0))]
            limits += [int(have // one) for have, one in
                       ((steps_free, one_steps), (s.money, one_money), (energy_free, one_energy)) if one > 0]
            percent = min(limits)
            if percent < 1:
                continue
            steps, money, energy = repair_cost_effective(percent, s)
            seconds = repair_duration(percent, s)
            if not try_spend(s, steps=steps, energy=energy, money=float(money)):
                continue
            if slot is not None:
                setattr(s.equipment, slot, None)
            else:
                s.inventory[:] = [it for it in s.inventory if it is not item]
            self.forge = {'end': self.now + seconds / 60, 'item': item, 'repair': percent}
            self.result.repair_points += percent
            self._gear()
            return True
        noted = False
        for group in sorted(pairs, key=lambda g: -GRADE_TIER.get(g['grade'], 0)):
            steps, money, energy = crafting_cost_effective(group['grade'], s)
            lack = ('шаги' if steps_free < steps else 'энергия' if energy_free < energy
                    else 'деньги' if s.money < money else None)
            if lack:
                if not noted and repairs:                    # один заход – одна причина, по старшей паре
                    self.result.craft_blocked[lack] = self.result.craft_blocked.get(lack, 0) + 1
                    noted = True
                continue
            # Сначала расходуем то, что лежит в инвентаре, надетое – в последнюю очередь.
            cands = sorted(group['candidates'], key=lambda c: c[2] is not None)
            seconds = craft_duration(group['grade'], s)
            new_item = self._game(craft_item, s, cands[0][0], cands[1][0])
            if new_item is not None:
                s.inventory[:] = [it for it in s.inventory if it is not new_item]
                self.forge = {'end': self.now + seconds / 60, 'item': new_item}
                self._gear()
                return True
        return False

    # --- прогон ---

    def _draw_day_shape(self) -> tuple:
        """Как шаги распределены по дню: неровно, как в жизни, – час у стола, час
        прогулки. Доля шагов, набранная к каждому заходу; к первому (8:00) – ноль,
        к последнему (23:59) – все. Ровный набор давал бы игроку знание будущего:
        по темпу до полудня он точно угадывал бы итог дня."""
        parts = [self.rng.expovariate(1.0) for _ in LOGINS[1:]]
        total = sum(parts) or 1.0
        shape, acc = [0.0], 0.0
        for part in parts:
            acc += part / total
            shape.append(min(1.0, acc))
        shape[-1] = 1.0
        return tuple(shape)

    def run(self) -> Result:
        s, res = self.state, self.result
        import settings
        was_dry = settings.dry_run
        settings.dry_run = True          # функции игры пишут журнал событий – не здесь
        try:
            self._run_days()
        finally:
            settings.dry_run = was_dry
        res.days = self.day
        res.level = s.char_level.level
        res.money = s.money
        res.skills = {k: v for k, v in vars(s.gym).items() if isinstance(v, int) and v > 0}
        return res

    def _finished(self) -> bool:
        """Цель прогона: в первом заходе – прогулка 30к; во втором – и она, и
        полный комплект S+ (игра идёт, пока не сделано и то и другое)."""
        if self.items and SET_LADDER[-1][0] not in self.result.set_day:
            return False
        return GOAL in self.result.walk_day

    def _run_days(self) -> None:
        s, res = self.state, self.result
        while self.day < self.max_days and not self._finished():
            self.day += 1
            self.day_steps = max(0, int(self.rng.lognormvariate(math.log(self.player.median), self.player.sigma)))
            self.day_shape = self._draw_day_shape()
            for minute in LOGINS:
                self._login(minute)
                if self._finished():
                    break
            res.walked += s.steps.today
            res.available += s.steps.today + total_bonus_steps(s)
            res.wasted_steps += max(0, s.steps.can_use)
            # Полночь – как в игре: серия, «вчера», шаги сгорают.
            today_steps_to_yesterday_steps(s)
            s.steps.today = 0
            s.steps.used = 0
        if GOAL not in res.walk_day and self.walk and self.walk['name'] == GOAL:
            # Прогулка 30к начата в последний день и закончится ночью – она засчитана.
            self.now = self.walk['end']
            self._finish_sessions()
        if self.forge and SET_LADDER[-1][0] not in res.set_day:
            # То же с кузницей: работа, начатая в последний день, засчитана.
            self.now = max(self.now, self.forge['end'])
            self._finish_sessions()


# ----- Сводка -----

def _run_one(job: tuple) -> Result:
    player, strategy, seed, max_days, items = job
    return Sim(player, strategy, seed, max_days, items=items).run()


def _worker_init() -> None:
    """Пробный режим – в каждом рабочем процессе: на macOS они стартуют с чистого листа."""
    import settings
    settings.dry_run = True


def run_many(player: Player, strategy: Strategy, seeds: int, max_days: int, items: bool = False) -> list[Result]:
    return [Sim(player, strategy, seed, max_days, items=items).run() for seed in range(seeds)]


def run_grid(seeds: int, max_days: int, parallel: bool = True, items: bool = False) -> dict:
    """Все игроки × все стратегии × повторы. `parallel` – на всех ядрах процессора."""
    jobs = [(p, s, seed, max_days, items) for p in PLAYERS for s in STRATEGIES for seed in range(seeds)]
    if parallel:
        import multiprocessing
        with multiprocessing.Pool(initializer=_worker_init) as pool:
            results = pool.map(_run_one, jobs, chunksize=4)
    else:
        results = [_run_one(job) for job in jobs]
    grouped: dict = {}
    for r in results:
        grouped.setdefault((r.player, r.strategy), []).append(r)
    return {key: summarize(group) for key, group in grouped.items()}


def _median(values: list) -> Optional[float]:
    return float(statistics.median(values)) if values else None


def _median_day(days: list, runs: int) -> Optional[float]:
    """Медиана дня по ВСЕМ прогонам: недошедший считается «позже любого дня».
    Если середина списка приходится на недошедших – None («не дошёл»). Считать
    медиану только по дошедшим нельзя: получилась бы середина самых быстрых."""
    if not days or runs <= 0:
        return None
    padded = sorted(days) + [math.inf] * (runs - len(days))
    middle = statistics.median(padded)
    return None if math.isinf(middle) else float(middle)


BLOCK_REASONS = ('шаги', 'энергия', 'деньги', 'занято', 'уже потрачено')
SHOWN_SKILLS = (('stamina', 'Stamina'), ('energy_max_skill', 'запас энергии'),
                ('move_optimization_adventure', 'экономия шагов в прогулках'))


def summarize(results: list[Result]) -> dict:
    """Итог по группе прогонов одного игрока и одной стратегии. Медиана дня
    считается, только если до вехи дошло больше половины прогонов."""
    done = sorted(r.done_day for r in results if r.done_day is not None)
    all_done = bool(results) and len(done) == len(results)
    out: dict = {'runs': len(results), 'done': len(done),
                 'median': _median_day(done, len(results)),
                 'best': done[0] if done else None, 'worst': done[-1] if all_done else None}
    reached = 0
    for index, walk in enumerate(WALKS):
        days = [r.walk_day[walk] for r in results if walk in r.walk_day]
        out[walk] = _median_day(days, len(results))
        if out[walk] is not None:
            reached = index + 1
    out['reached'] = reached                      # сколько прогулок цепочки пройдено (по медиане)
    blocked: dict = {}
    days_total = sum(r.days for r in results)
    for r in results:
        for reason, n in r.blocked.items():
            blocked[reason] = blocked.get(reason, 0) + n
    out['blocked'] = blocked
    # Доля от ВСЕХ сыгранных дней (в остальные дни самое желанное было куплено).
    out['blocked_share'] = {k: blocked.get(k, 0) / days_total for k in BLOCK_REASONS} if days_total else {}
    # Второй заход: ступени комплекта и что игрок делал со снаряжением.
    for label, _ in SET_LADDER:
        out['set_' + label] = _median_day([r.set_day[label] for r in results if label in r.set_day], len(results))
    set_done = sorted(r.set_day['S+'] for r in results if 'S+' in r.set_day)
    out['set_done'] = len(set_done)
    out['set_best'] = set_done[0] if set_done else None
    out['set_worst'] = set_done[-1] if results and len(set_done) == len(results) else None
    # Счётчики снаряжения – на день сбора комплекта (кто не собрал – за всю игру).
    def at(r: Result, key: str) -> object:
        if r.at_set:
            return r.at_set[key]
        if key in ('money', 'level'):
            return getattr(r, key)
        return r.skills.get('stamina', 0) if key == 'stamina' else getattr(r, key)

    for key in ('found', 'useful', 'crafted', 'repaired', 'repair_points', 'sold', 'lost_space'):
        out[key] = _median([at(r, key) for r in results])
    for key in ('money', 'level', 'stamina'):
        out['set_' + key] = _median([at(r, key) for r in results])
    runs = max(1, len(results))
    # Сколько раз пройдена каждая прогулка (в среднем) – видно, где игрок берёт находки.
    out['walk_count'] = {w: sum(at(r, 'walk_count').get(w, 0) for r in results) / runs for w in WALKS}  # type: ignore[attr-defined]
    out['craft_blocked'] = {b: sum(at(r, 'craft_blocked').get(b, 0) for r in results) / runs for b in CRAFT_BLOCKS}  # type: ignore[attr-defined]
    out['from_forge'] = _median([r.at_set['from_forge'] for r in results if r.at_set])
    out['level'] = _median([r.level for r in results])
    out['money'] = _median([r.money for r in results])
    out['skills'] = {key: _median([r.skills.get(key, 0) for r in results]) for key, _ in SHOWN_SKILLS}
    # Сгорело – от всех доступных шагов (пройденные + бонусные).
    out['wasted'] = sum(r.wasted_steps for r in results) / max(1, sum(r.available for r in results))
    return out


def _fmt_day(day: Optional[float]) -> str:
    if day is None:
        return 'не дошёл'
    day = int(round(day))
    if day < 60:
        return f'{day} дн.'
    if day < 730:
        return f'{day} дн. ({day / 30:.0f} мес.)'
    years = str(round(day / 365, 1)).replace('.', ',')
    return f'{day} дн. ({years} г.)'


def _fmt_cell(row: dict) -> str:
    """Клетка главной таблицы: медиана и разброс; не дошёл – сколько прогонов дошло."""
    if row['median'] is None:
        return 'не дошёл' + (f" ({row['done']} из {row['runs']})" if row['done'] else '')
    spread = f"{row['best']}–{row['worst']}" if row['worst'] else f"от {row['best']}"
    return f"{_fmt_day(row['median'])} [{spread}]"


def _best(table: dict, player: Player) -> Strategy:
    """Лучшая стратегия игрока: раньше всех до 30к; если не дошла ни одна –
    та, что прошла больше прогулок, а из равных – раньше до последней из них."""
    def rank(strategy: Strategy) -> tuple:
        row = table[(player.key, strategy.key)]
        if row['median'] is not None:
            return (0, row['median'], 0)
        last = WALKS[row['reached'] - 1] if row['reached'] else None
        return (1, -row['reached'], row[last] if last else 0)
    return min(STRATEGIES, key=rank)


def report(seeds: int, max_days: int, out: Callable[[str], None] = print, parallel: bool = True) -> dict:
    """Прогнать всех игроков и все стратегии, напечатать таблицы, вернуть итоги."""
    table = run_grid(seeds, max_days, parallel=parallel)

    out('# Симулятор: путь до первой прогулки 30к\n')
    years = str(round(max_days / 365, 1)).replace('.', ',')
    out(f'Повторов на клетку: {seeds}; предел – {max_days} дн. ({years} г.). Без находок и снаряжения.\n')
    out('## День первой пройденной прогулки 30к: медиана [разброс]\n')
    out('| Игрок (шагов в день) | дней с 10к+ | ' + ' | '.join(s.label for s in STRATEGIES) + ' |')
    out('|---|---|' + '---|' * len(STRATEGIES))
    for player in PLAYERS:
        cells = [_fmt_cell(table[(player.key, s.key)]) for s in STRATEGIES]
        out(f'| {player.label} | {player.share_10k():.0%} | ' + ' | '.join(cells) + ' |')

    best = {p.key: _best(table, p) for p in PLAYERS}
    out('\n## Вехи по дороге: стратегия, которая прошла дальше всех (медиана, дни)\n')
    out('| Игрок | Стратегия | ' + ' | '.join(WALK_LABELS[w] for w in WALKS) + ' |')
    out('|---|---|' + '---|' * len(WALKS))
    for player in PLAYERS:
        row = table[(player.key, best[player.key].key)]
        days = [('–' if row[w] is None else str(int(round(row[w])))) for w in WALKS]
        out(f'| {player.label} | {best[player.key].label} | ' + ' | '.join(days) + ' |')

    out('\n## Почему самое желанное не куплено к концу дня (доля всех дней, та же стратегия)\n')
    out('| Игрок | не хватило бы шагов всего дня | цена выше запаса энергии | нет денег | идёт другая тренировка или прогулка | ресурсы уже потрачены | шагов сгорело в полночь |')
    out('|---|---|---|---|---|---|---|')
    for player in PLAYERS:
        row = table[(player.key, best[player.key].key)]
        share = row['blocked_share']
        out(f'| {player.label} | ' + ' | '.join(f'{share.get(k, 0):.0%}' for k in BLOCK_REASONS)
            + f" | {row['wasted']:.0%} |")

    out('\n## С чем игрок приходит к концу (медиана, та же стратегия)\n')
    out('| Игрок | уровень персонажа | ' + ' | '.join(label for _, label in SHOWN_SKILLS) + ' | денег осталось |')
    out('|---|---|' + '---|' * (len(SHOWN_SKILLS) + 1))
    for player in PLAYERS:
        row = table[(player.key, best[player.key].key)]
        skills = [str(int(row['skills'][key] or 0)) for key, _ in SHOWN_SKILLS]
        out(f"| {player.label} | {int(row['level'] or 0)} | " + ' | '.join(skills) + f" | {row['money'] or 0:,.0f} $ |".replace(',', ' '))
    return table


def _best_set(table: dict, player: Player) -> Strategy:
    """Лучшая стратегия второго захода: раньше всех собрала комплект S+; если не
    собрала ни одна – та, что дальше по ступеням комплекта и раньше до последней."""
    def rank(strategy: Strategy) -> tuple:
        row = table[(player.key, strategy.key)]
        if row['set_S+'] is not None:
            return (0, 0, row['set_S+'])
        reached = [row['set_' + label] for label, _ in SET_LADDER if row['set_' + label] is not None]
        return (1, -len(reached), reached[-1] if reached else (row['median'] or 10 ** 9))
    return min(STRATEGIES, key=rank)


def _fmt_set_cell(row: dict) -> str:
    if row['set_S+'] is None:
        return 'не собрал' + (f" ({row['set_done']} из {row['runs']})" if row['set_done'] else '')
    spread = f"{row['set_best']}–{row['set_worst']}" if row['set_worst'] else f"от {row['set_best']}"
    return f"{_fmt_day(row['set_S+'])} [{spread}]"


def report_items(seeds: int, max_days: int, out: Callable[[str], None] = print, parallel: bool = True) -> dict:
    """Второй заход: с находками, снаряжением и кузницей – до полного комплекта S+ на Stamina."""
    bare = run_grid(seeds, max_days, parallel=parallel, items=False)
    table = run_grid(seeds, max_days, parallel=parallel, items=True)
    years = str(round(max_days / 365, 1)).replace('.', ',')

    out('# Симулятор, второй заход: находки, кузница и комплект S+ на Stamina\n')
    out(f'Повторов на клетку: {seeds}; предел – {max_days} дн. ({years} г.).\n')
    out('## День, когда во всех шести слотах надеты S+ на Stamina: медиана [разброс]\n')
    out('| Игрок (шагов в день) | ' + ' | '.join(s.label for s in STRATEGIES) + ' |')
    out('|---|' + '---|' * len(STRATEGIES))
    for player in PLAYERS:
        out(f'| {player.label} | ' + ' | '.join(_fmt_set_cell(table[(player.key, s.key)]) for s in STRATEGIES) + ' |')

    best = {p.key: _best_set(table, p) for p in PLAYERS}
    out('\n## Дорога к комплекту: стратегия, которая собрала его раньше всех (медиана, дни)\n')
    out('| Игрок | Стратегия | все слоты не ниже A | не ниже S | S+ | прогулка 30к при этой стратегии |')
    out('|---|---|---|---|---|---|')
    for player in PLAYERS:
        row = table[(player.key, best[player.key].key)]
        cells = [('не собрал' if row['set_' + label] is None else _fmt_day(row['set_' + label])) for label, _ in SET_LADDER]
        cells.append(_fmt_cell(row))
        out(f'| {player.label} | {best[player.key].label} | ' + ' | '.join(cells) + ' |')

    out('\n## Прогулка 30к без снаряжения и с ним: стратегия, лучшая по 30к без снаряжения (медиана, дни)\n')
    out('| Игрок | Стратегия | 30к без снаряжения | 30к со снаряжением | комплект S+ при этой стратегии |')
    out('|---|---|---|---|---|')
    for player in PLAYERS:
        strategy = _best(bare, player)
        key = (player.key, strategy.key)
        out(f"| {player.label} | {strategy.label} | {_fmt_cell(bare[key])} | {_fmt_cell(table[key])} | "
            f"{_fmt_set_cell(table[key])} |")

    note = 'на день, когда комплект собран; кто не собрал – за всю игру; та же стратегия, что в «Дороге к комплекту»'
    out(f'\n## Что тормозит комплект ({note})\n')
    out('Заходы, когда пара для крафта была, а собрать её не вышло, – в среднем за игру, по причинам.\n')
    out('| Игрок | найдено предметов | из них на Stamina в незакрытый слот | нужных продано из-за места | '
        + ' | '.join(f'не собрал: {b}' for b in CRAFT_BLOCKS) + ' | из шести S+ собрано в кузнице |')
    out('|---|---|---|---|' + '---|' * len(CRAFT_BLOCKS) + '---|')
    for player in PLAYERS:
        row = table[(player.key, best[player.key].key)]
        found, useful = int(row['found'] or 0), int(row['useful'] or 0)
        share = f' ({100 * useful / found:.0f}%)' if found else ''
        forge = '–' if row['from_forge'] is None else f"{row['from_forge']:.0f}"
        out(f"| {player.label} | {found} | {useful}{share} | {int(row['lost_space'] or 0)} | "
            + ' | '.join(f"{row['craft_blocked'][b]:.0f}" for b in CRAFT_BLOCKS) + f' | {forge} |')

    out(f'\n## Что игрок делал со снаряжением (медиана; {note})\n')
    out('| Игрок | собрано в кузнице | ремонтов | пунктов качества починено | выручено с продажи | денег на руках | уровень персонажа | Stamina |')
    out('|---|---|---|---|---|---|---|---|')
    for player in PLAYERS:
        row = table[(player.key, best[player.key].key)]
        money = lambda v: f'{v or 0:,.0f} $'.replace(',', ' ')      # noqa: E731
        out(f"| {player.label} | {int(row['crafted'] or 0)} | {int(row['repaired'] or 0)} | "
            f"{int(row['repair_points'] or 0)} | {money(row['sold'])} | {money(row['set_money'])} | "
            f"{int(row['set_level'] or 0)} | {int(row['set_stamina'] or 0)} |")

    out(f'\n## Где игрок брал находки: сколько раз пройдена каждая прогулка (в среднем; {note})\n')
    out('| Игрок | ' + ' | '.join(WALK_LABELS[w] for w in WALKS) + ' |')
    out('|---|' + '---|' * len(WALKS))
    for player in PLAYERS:
        row = table[(player.key, best[player.key].key)]
        out(f'| {player.label} | ' + ' | '.join(f"{row['walk_count'][w]:.0f}" for w in WALKS) + ' |')
    return table


def main() -> None:
    parser = argparse.ArgumentParser(description='Симулятор игры 2Walks: путь до прогулки 30к и до комплекта S+ на Stamina')
    parser.add_argument('--quick', action='store_true', help='быстрый прогон: 5 повторов вместо 20')
    parser.add_argument('--seeds', type=int, default=None, help='повторов на клетку (по умолчанию 20)')
    parser.add_argument('--days', type=int, default=1500, help='предел, дней')
    parser.add_argument('--items', action='store_true',
                        help='второй заход: находки, кузница, комплект S+ на Stamina')
    args = parser.parse_args()
    if (args.seeds is not None and args.seeds < 1) or args.days < 1:
        parser.error('--seeds и --days – целые от 1')
    _worker_init()                    # на случай, если что-то всё же попробует записать
    seeds = args.seeds if args.seeds is not None else (5 if args.quick else 20)
    (report_items if args.items else report)(seeds, args.days)


if __name__ == '__main__':
    main()
