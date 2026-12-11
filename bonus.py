"""Бонусы (шаги/энергия/скорость) — функции, читающие GameState."""

from equipment_bonus import equipment_energy_max_bonus, equipment_stamina_bonus
from state import GameState


# Базовый максимум энергии нового персонажа. Все бонусы добавляются поверх.
ENERGY_MAX_BASE = 50

# Дневной порог шагов для daily bonus (стрик 10k+ дней). Единая точка правды —
# rollover в functions.py и live-активация ниже используют эту константу.
DAILY_BONUS_THRESHOLD = 10000

# 6.10 (0.2.8) — за один ввод шагов можно добавить не больше этого (решение
# владельца 04.12.2026). Ввод — показание браслета за день (max-семантика),
# поэтому лимит — на ПРИРОСТ относительно уже введённого. Защищает от опечатки
# «лишний ноль»: из-за max-семантики завышенное значение потом не исправить
# (меньшее число игнорируется), а на смене дня оно навсегда уходит в
# «всего пройдено» и достижения. Реальные 25 000 вводятся в два захода.
MAX_STEPS_PER_UPDATE = 20000


def steps_increase_error(current: int, entered: int) -> "str | None":
    """Текст отказа, если ввод добавляет больше `MAX_STEPS_PER_UPDATE` шагов,
    иначе None. Общая проверка для CLI, веб-формы и `POST /api/steps`."""
    if entered - current <= MAX_STEPS_PER_UPDATE:
        return None
    limit = current + MAX_STEPS_PER_UPDATE
    def fmt(n: int) -> str:
        # Неразрывный пробел: в узкой форме на телефоне «23 000» не должно
        # разорваться на «23» и «000».
        return f"{n:,}".replace(",", "\u00a0")
    return (f"За один раз можно добавить не больше {fmt(MAX_STEPS_PER_UPDATE)} шагов. "
            f"Сейчас {fmt(current)} – введи сначала не больше {fmt(limit)}, "
            f"остальное – следующим вводом.")


def effective_daily_bonus(state: GameState) -> int:
    """Эффективный daily-стрик: завершённые дни + сегодняшний live-вклад.

    `state.steps.daily_bonus` хранит стрик ЗАВЕРШЁННЫХ дней (мутируется только
    на rollover). Сегодняшний день — derived: как только steps.today пересекает
    порог, бонус активируется сразу (тот же день), без хранимого флага — нечему
    рассинхронизироваться при STALE-роллбеках / нескольких каналах ввода шагов.
    На rollover live +1 «запекается» в хранимый стрик — значение непрерывно.
    Паттерн как compute_energy_max (pure computed, 4.48.4.1).
    """
    live = 1 if state.steps.today >= DAILY_BONUS_THRESHOLD else 0
    return state.steps.daily_bonus + live


def compute_energy_max(state: GameState) -> int:
    """Вычисляет актуальный максимум энергии из всех источников.

    `state.energy_max` (поле) НЕ читается — это derived value, всегда
    вычисляется на лету (вариант A — pure computed, см. задачу 4.48.4.1).
    Поле остаётся в dataclass для save-format совместимости (CSV/Sheets
    колонка `energy_max`), но в логике игры читается только эта функция.
    """
    return (
        ENERGY_MAX_BASE
        + state.gym.energy_max_skill
        + equipment_energy_max_bonus(state)
        + effective_daily_bonus(state)
        + state.char_level.skill_energy_max
    )


def equipment_bonus_stamina_steps(state: GameState) -> int:
    # Бонус шагов через бонус экипировки.
    return round((state.steps.today / 100) * equipment_stamina_bonus(state))


def daily_steps_bonus(state: GameState) -> int:
    # Бонус за пройденное кол-во шагов, более 10к (эффективный стрик — включая
    # сегодняшний день, если порог уже пройден).
    return round((state.steps.today / 100) * effective_daily_bonus(state))


def level_steps_bonus(state: GameState) -> int:
    """Бонус к кол-ву шагов в зависимости от уровня прокачки навыка."""
    return round((state.steps.today / 100) * state.char_level.skill_stamina)


def apply_move_optimization_adventure(steps: dict, state: GameState) -> dict:
    """Уменьшает требуемые шаги для Adventure на % прокачки соответствующего навыка.

    Принимает dict-запись из adventure_data_table (`{'steps': int, ...}`),
    мутирует поле `steps` и возвращает тот же dict (in-place + return).
    """
    steps['steps'] *= (1 - state.gym.move_optimization_adventure / 100)
    steps['steps'] = int(steps['steps'])
    return steps


def apply_move_optimization_gym(steps: int, state: GameState) -> int:
    """Уменьшает требуемые шаги для Gym на % прокачки соответствующего навыка."""
    adjusted = steps * (1 - state.gym.move_optimization_gym / 100)
    return int(adjusted)


def apply_move_optimization_work(steps: int, state: GameState) -> int:
    """Уменьшает требуемые шаги для Work на % прокачки соответствующего навыка."""
    adjusted = steps * (1 - state.gym.move_optimization_work / 100)
    return int(adjusted)


# ===== 4.22 (0.2.4j) — Energy Optimization per-activity =====
#
# Группа из трёх навыков, симметричных move_optimization_*, но для энергии.
# Линейная формула -1%/level, clamp `max(1, ...)` (никогда не бесплатно).
# Для Work применяется к TOTAL (per_hour × hours), не per-hour — это убирает
# плато в low-base активностях (watchman 4 эн/ч). Для Gym/Adventure base = total
# (одна транзакция, нет batching).

def apply_energy_optimization_adventure(adv_data: dict, state: GameState) -> dict:
    """Уменьшает энергозатраты Adventure на % прокачки. Мутирует `adv_data['energy']`
    in-place (как `apply_move_optimization_adventure` для `'steps'`). Clamp min=1.

    Вызывается в `Adventure.__init__` после `apply_move_optimization_adventure`.
    """
    adjusted = adv_data['energy'] * (1 - state.gym.energy_optimization_adventure / 100)
    adv_data['energy'] = max(1, int(adjusted))
    return adv_data


def apply_energy_optimization_gym(energy: int, state: GameState) -> int:
    """Уменьшает энергозатраты Gym training (одна транзакция = одно списание).
    Clamp min=1.
    """
    adjusted = energy * (1 - state.gym.energy_optimization_gym / 100)
    return max(1, int(adjusted))


def apply_energy_optimization_work(energy: int, state: GameState) -> int:
    """Уменьшает энергозатраты Work shift. **Применяется к TOTAL energy**
    (per_hour × hours), НЕ per-hour. Это даёт линейную экономию без плато,
    которое было бы при per-hour rounding на low-base активностях (watchman
    4 эн/ч). Clamp min=1.

    Caller (work.py) ДОЛЖЕН передавать уже умноженное `per_hour * hours` значение.
    """
    adjusted = energy * (1 - state.gym.energy_optimization_work / 100)
    return max(1, int(adjusted))


def apply_money_saving(cost: float, state: GameState) -> float:
    """4.20 — Скидка на денежные траты (Gym / Shop). Линейная: -1% за уровень
    `state.gym.money_saving`. Возвращает `round(..., 2)` чтобы цены имели
    максимум 2 знака после запятой и не плодили float-погрешности.

    Edge cases:
    - skill=0 → cost без изменений (round до 2 знаков для единообразия).
    - skill=100 → cost = 0 (бесплатно). Намеренный design choice — игрок выбрал
      линейную формулу несмотря на «риск 0».
    - skill > 100 → результат clamped до 0 (нет «отрицательной» цены).
    - НЕ применяется к: Work salary (доход), Bank deposit/withdraw, Bank loan.
    """
    discount = state.gym.money_saving / 100.0
    discounted = cost * (1.0 - discount)
    return round(max(0.0, discounted), 2)


# 4.50 — Базовая ёмкость инвентаря для нового персонажа.
# Прокачка: state.gym.backpack_skill (+1 слот за уровень).
BASE_BACKPACK_CAPACITY = 10

# 4.51 — Рюкзак (equipment-слот 'back'): +N слотов в зависимости от грейда.
# Capacity берём от ГРЕЙДА (не от поля bonus) — чтобы craft/drop апгрейд грейда
# проставляли вместимость сами. Сломанный рюкзак (quality 0) даёт 0 (см. 4.61).
BACKPACK_GRADE_SLOTS: dict[str, int] = {
    'c-grade': 2,
    'b-grade': 4,
    'a-grade': 6,
    's-grade': 8,
    's+grade': 10,
}


def backpack_slots_bonus(state: GameState) -> int:
    """4.51 — вклад надетого рюкзака (слот 'back') в ёмкость инвентаря.

    0 если рюкзак не надет ИЛИ сломан (quality 0, механика 4.61). Иначе —
    `BACKPACK_GRADE_SLOTS[grade]` по грейду надетого рюкзака."""
    from equipment_bonus import _is_broken
    item = state.equipment.back
    if item is None or _is_broken(item):
        return 0
    grade = (item.get('grade') or [None])[0]
    return BACKPACK_GRADE_SLOTS.get(grade, 0)


def backpack_capacity(state: GameState) -> int:
    """Текущая максимальная ёмкость инвентаря (4.50 + 4.51).

    `BASE_BACKPACK_CAPACITY + state.gym.backpack_skill + backpack_slots_bonus`.
    Pure helper, без мутаций. Используется в:
    - `shop.py:_buy_item` — блокировка покупки при full.
    - `equipment.py:_unequip` — блокировка снятия при full.
    - `drop.py:item_collect` (4.50.1 sell-and-keep flow).
    - UI display: `inventory_view` (CLI), `_status_fragment.html` (web).

    Backwards-compat: если у игрока на момент введения capacity > base+skill —
    существующие предметы остаются (см. `inventory_full`), но новые не добавятся
    пока не освободится слот через продажу или Adventure-flow (4.50.1).
    """
    return BASE_BACKPACK_CAPACITY + state.gym.backpack_skill + backpack_slots_bonus(state)


def inventory_full(state: GameState) -> bool:
    """True если инвентарь заполнен (или переполнен — для legacy сейвов).

    `>=` а не `==` — чтобы игроки с большим существующим inventory не могли
    добавлять новые предметы (хрустящая backwards-compat, вариант A из 4.50).
    """
    return len(state.inventory) >= backpack_capacity(state)


def auto_collect_pending_drop(state: GameState):
    """4.50.1 — Авто-перемещает `state.pending_drop` в инвентарь, если место
    освободилось (продал предмет / прокачал backpack_skill / снял экипировку
    куда-то ещё). Pure helper: возвращает item на момент перемещения (для
    логирования / печати), либо None — если нет pending или ещё нет места.

    Идемпотентен: повторный вызов после успешного auto-collect — no-op.

    Логирование `drop_auto_collected` event'а делается ВНУТРИ helper'а,
    чтобы все callsite (CLI tick / web render / unit-tests) единообразно
    оставляли след в history.
    """
    if state.pending_drop is None:
        return None
    if inventory_full(state):
        return None
    item = state.pending_drop
    state.inventory.append(item)
    state.pending_drop = None
    from history import log_event
    log_event('drop_auto_collected',
              item_type=(item.get('item_type') or [None])[0],
              grade=(item.get('grade') or [None])[0],
              characteristic=(item.get('characteristic') or [None])[0],
              bonus=(item.get('bonus') or [None])[0],
              quality=(item.get('quality') or [None])[0],
              price=(item.get('price') or [None])[0])
    # 4.48.12 — web-уведомление об авто-подборе находки при освобождении места.
    state.push_session_event(
        'drop_auto_collected',
        item_type=(item.get('item_type') or [None])[0],
        grade=(item.get('grade') or [None])[0],
        characteristic=(item.get('characteristic') or [None])[0],
        bonus=(item.get('bonus') or [None])[0])
    return item


def apply_earnings_boost(salary: float, state: GameState) -> float:
    """4.23 — Бонус к зарплате (только Work). Линейная: +1% за уровень
    `state.gym.earnings_boost`. Возвращает `round(..., 2)`. Симметричен
    `apply_money_saving` — обёрнут во ВСЕ display точки и при начислении
    в `work_check_done`, чтобы игрок видел итоговую зарплату с бонусом
    в preview меню работы.

    Edge cases:
    - skill=0 → salary без изменений (round до 2 знаков).
    - skill=100 → удвоение дохода. Без cap (намеренный design choice).
    - skill=200 → утроение и т.д. Линейно бесконечно.
    - state.work.salary остаётся **базовой** (без bonus) — все обёртки
      применяют bonus на лету. Это даёт recompute: прокачал во время
      смены → next render preview показывает новую сумму, при завершении
      применяется текущий уровень skill.
    """
    boost = state.gym.earnings_boost / 100.0
    return round(salary * (1.0 + boost), 2)


def apply_trader(price: float, state: GameState) -> float:
    """4.28 — Бонус к цене продажи (все предметы). Линейная: +1% за уровень
    `state.gym.trader`. Возвращает `round(..., 2)`. Третья нога
    экономической трилогии (4.20 money_saving / 4.23 earnings_boost /
    4.28 trader).

    Применяется во ВСЕХ 4 точках продажи (0.2.4h):
    - `inventory._sell_item_at_index` — обычная продажа из меню Inventory.
    - `inventory._resolve_pending_drop_sell_existing` — продажа предмета
      из инвентаря в pending-drop resolve (4.50.1).
    - `inventory._resolve_pending_drop_sell_new` — продажа самой находки
      (pending).
    - `drop.Drop_Item.item_collect` — forced sale новой находки когда
      full inventory + pending уже занят (4.50.1 ветка (3)).

    Edge cases:
    - skill=0 → price без изменений (round до 2 знаков).
    - skill=100 → удвоение цены продажи. Без cap (симметрично с earnings_boost).
    - skill=200 → утроение. Линейно бесконечно.
    - Применяется ко ВСЕМ предметам (включая еду / Shop-покупки): игрок изначально
      платит больше в Shop чем получает обратно — баланс остаётся положительным
      даже с большим trader. Не требует source-tracking item-формата.
    """
    boost = state.gym.trader / 100.0
    return round(price * (1.0 + boost), 2)


def energy_regen_interval_for(total: float, base_seconds: float = 60) -> float:
    """Интервал регенерации при суммарном Energy Regen `total` (%): минус 1% базы
    за единицу, не меньше 1 сек. Дробный (0.3.0i): при базе 60 каждый уровень –
    ровно 0.6 сек. Отдельно от `energy_regen_interval`, чтобы экран мог показать
    «что даст следующий уровень» той же формулой."""
    return max(1.0, round(base_seconds - (base_seconds / 100) * total, 2))


def regen_points(elapsed: float, interval: float) -> int:
    """Сколько единиц энергии набежало за `elapsed` секунд при интервале
    `interval`. Единая точка для сервера и симулятора (0.3.0i).

    С дробным интервалом `elapsed // interval` ошибается ровно на границе:
    `546 // 54.6 == 9.0`, хотя прошло десять интервалов (54.6 не представимо
    точно). Поэтому делим и округляем до миллионных перед отбрасыванием дроби.
    Близнец в браузере – `tickEnergy` (`web/templates/_scripts.html`): та же
    поправка, править оба."""
    if interval <= 0 or elapsed <= 0:
        return 0
    return int(round(elapsed / interval, 6))


def energy_per_hour(interval: float) -> float:
    """Сколько энергии восстанавливается за час при таком интервале."""
    return 3600 / interval if interval > 0 else 0.0


def energy_regen_interval(base_seconds: float, state: GameState) -> float:
    """4.21 (0.2.4i) — Интервал regen энергии в секундах. Pure helper.

    Regen зависит ТОЛЬКО от energy_regen-источников:
    - `state.gym.energy_regen_skill` (Gym-скилл)
    - `state.char_level.skill_energy_regen` (CharLevel allocation)
    - Equipment **не учитывается** в V1 (V2 / задача 4.57 добавит characteristic='energy_regen').

    Формула: base - (base / 100) * (gym_regen + char_level_regen).

    **С 0.3.0i – дробный (решение владельца 11.12.2026).** Раньше дробная часть
    отбрасывалась (54.6 → 54): два уровня навыка из каждых пяти не давали ничего
    (55.2 и 55.8 – оба 55), а экран не мог честно показать «54.6 сек».
    `energy_time_charge`, счётчик энергии в браузере (`tickEnergy`) и время до
    полной энергии считали с дробями и раньше – менять их не пришлось. CLI и
    сервер обновлять вместе: старый код считает регенерацию по целому интервалу.

    Edge cases:
    - regen=0 (default) → interval = base (60 сек).
    - regen >= ~99 → interval зажат в 1 сек (0.2.7k): без clamp'а interval 0
      давал ZeroDivisionError в `energy_time_charge`, отрицательный — энергию
      в минус (6.24.8).
    """
    total = state.gym.energy_regen_skill + state.char_level.skill_energy_regen
    return energy_regen_interval_for(total, base_seconds)


# --- 4.60 — Forge skills (28.05.2026) ---

def apply_forge_steps_saving(cost: int, state: GameState) -> int:
    """-1%/level (state.gym.forge_steps_saving) к шагам forge-операций (repair/craft).
    Линейная, clamp min=0. int (шаги дискретны)."""
    skill = state.gym.forge_steps_saving
    if skill <= 0:
        return cost
    return max(0, int(round(cost * (1 - min(skill, 100) / 100))))


def apply_forge_money_saving(cost: float, state: GameState) -> float:
    """-1%/level (state.gym.forge_money_saving) к золоту forge-операций (repair/craft).
    Линейная, clamp min=0, round до 2 знаков."""
    skill = state.gym.forge_money_saving
    if skill <= 0:
        return round(float(cost), 2)
    return round(max(0.0, cost * (1 - min(skill, 100) / 100)), 2)


def forge_repair_multiplier(state: GameState) -> float:
    """Множитель восстановленного quality за ремонт: 1 + forge_repair_quality/100.
    Lvl 0 → ×1.0 (без изменений), lvl 10 → ×1.1, lvl 30 → ×1.3."""
    return 1.0 + state.gym.forge_repair_quality / 100.0


def apply_forge_speed(seconds: int, state: GameState) -> int:
    """4.59.4 — -1%/level (state.gym.forge_speed) к длительности forge-операций
    (repair + craft). Линейная, clamp min=60 сек (никогда не мгновенно).
    Отдельный навык от Speed (тот остаётся для Work/Gym/Adventure)."""
    skill = state.gym.forge_speed
    if skill <= 0:
        return max(60, int(seconds))
    reduced = int(seconds * (1 - min(skill, 100) / 100))
    return max(60, reduced)
