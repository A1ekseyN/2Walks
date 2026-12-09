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

Первый заход (этот файл) БЕЗ находок и снаряжения: прогулки проходят цепочку и
ничего не приносят. Значит, результаты – оценка сверху по времени: с
предметами на Stamina игрок дойдёт быстрее. Находки, кузница и комплект S+ –
второй заход.

Ничего не пишет ни в таблицу, ни в сейв: работает со своим `GameState` в памяти
и не зовёт ни сохранение, ни журнал событий; при запуске из командной строки
ещё и включает пробный режим (`settings.dry_run`).

Запуск:  .venv/bin/python simulator.py            – полный прогон и таблицы
         .venv/bin/python simulator.py --quick    – быстрый прогон (меньше повторов)
"""

from __future__ import annotations

import argparse
import math
import random
import statistics
from dataclasses import dataclass, field
from typing import Callable, Optional

from actions import try_spend
from adventure_data import ADVENTURE_PREREQ, adventure_data_table, unlock_need
from bonus import (
    apply_earnings_boost, apply_energy_optimization_adventure, apply_energy_optimization_gym,
    apply_energy_optimization_work, apply_money_saving, apply_move_optimization_adventure,
    apply_move_optimization_gym, compute_energy_max, energy_regen_interval,
)
from functions import today_steps_to_yesterday_steps, total_bonus_steps
from gym import _apply_speed_bonus
from level import CharLevel
from skill_bonus import speed_skill_equipment_and_level_bonus
from skill_training_data import MAX_GYM_SKILL_LEVEL, skill_training_table
from state import GameState
from work import Work, _speed_bonus_pct, max_work_hours

MAX_SKILL_LEVEL = MAX_GYM_SKILL_LEVEL          # потолок навыка – из таблицы игры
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
    level_day: dict = field(default_factory=dict)  # уровень персонажа → день
    skills: dict = field(default_factory=dict)     # навык → уровень в конце
    level: int = 0
    money: float = 0.0
    blocked: dict = field(default_factory=dict)    # чего не хватало на самое желанное → число дней
    wasted_steps: int = 0                          # шагов сгорело в полночь
    walked: int = 0                                # шагов пройдено всего
    available: int = 0                             # шагов было доступно всего (пройдено + бонусы)

    @property
    def done_day(self) -> Optional[int]:
        day: Optional[int] = self.walk_day.get(GOAL)
        return day


class Sim:
    """Одна игра одного игрока. Время – в минутах от начала первого дня."""

    def __init__(self, player: Player, strategy: Strategy, seed: int = 0, max_days: int = 1500):
        self.player, self.strategy = player, strategy
        self.rng = random.Random(f'{player.key}:{seed}')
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
        gained = int(self.energy_carry // interval)
        self.energy_carry -= gained * interval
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
            self.walk = None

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
        for item in self.strategy.priorities:
            name = self._pick(item)
            if name is None:
                continue
            if name == 'walk':
                walk = self.next_walk()
                if walk and (include_busy or self.walk is None):
                    out.append(('walk', walk, self.walk_cost(walk)))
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
            while h > 0 and s.energy - apply_energy_optimization_work(h * reqs[k]['energy'], s) < keep_energy:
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
        energy = apply_energy_optimization_work(hours * reqs[kind]['energy'], s)
        if not try_spend(s, steps=steps, energy=energy):
            return False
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
        while self.day < self.max_days and GOAL not in res.walk_day:
            self.day += 1
            self.day_steps = max(0, int(self.rng.lognormvariate(math.log(self.player.median), self.player.sigma)))
            self.day_shape = self._draw_day_shape()
            for minute in LOGINS:
                self._login(minute)
                if GOAL in res.walk_day:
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
        res.days = self.day
        res.level = s.char_level.level
        res.money = s.money
        res.skills = {k: v for k, v in vars(s.gym).items() if isinstance(v, int) and v > 0}
        return res


# ----- Сводка -----

def _run_one(job: tuple) -> Result:
    player, strategy, seed, max_days = job
    return Sim(player, strategy, seed, max_days).run()


def _worker_init() -> None:
    """Пробный режим – в каждом рабочем процессе: на macOS они стартуют с чистого листа."""
    import settings
    settings.dry_run = True


def run_many(player: Player, strategy: Strategy, seeds: int, max_days: int) -> list[Result]:
    return [Sim(player, strategy, seed, max_days).run() for seed in range(seeds)]


def run_grid(seeds: int, max_days: int, parallel: bool = True) -> dict:
    """Все игроки × все стратегии × повторы. `parallel` – на всех ядрах процессора."""
    jobs = [(p, s, seed, max_days) for p in PLAYERS for s in STRATEGIES for seed in range(seeds)]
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


def main() -> None:
    parser = argparse.ArgumentParser(description='Симулятор игры 2Walks: путь до прогулки 30к')
    parser.add_argument('--quick', action='store_true', help='быстрый прогон: 5 повторов вместо 20')
    parser.add_argument('--seeds', type=int, default=None, help='повторов на клетку (по умолчанию 20)')
    parser.add_argument('--days', type=int, default=1500, help='предел, дней')
    args = parser.parse_args()
    if (args.seeds is not None and args.seeds < 1) or args.days < 1:
        parser.error('--seeds и --days – целые от 1')
    _worker_init()                    # на случай, если что-то всё же попробует записать
    report(args.seeds if args.seeds is not None else (5 if args.quick else 20), args.days)


if __name__ == '__main__':
    main()
