"""Equipment Auto-Optimizer (task 4.63.1).

Pure helpers — без UI и без зависимостей от Sheets. Решает chicken-and-egg
прогрессию (Stamina lvl 19+ требует 95 эн при energy_max=65 — без переодевания
в +energy_max equipment физически невозможно).

API:
- `find_optimal_loadout(state, characteristic)` — для каждого слота выбирает
  лучший item из пула (equipment + inventory) по указанной characteristic.
- `preview_loadout_diff(state, target)` — список изменений old → new.
- `apply_loadout(state, target)` — атомарно (unwear changed → wear target).

Ring-слоты (finger_01 / finger_02) — особый кейс: один item_type 'ring'
заполняет два слота. Top-2 rings из пула идут в finger_01 (best) и finger_02
(second). Если ring всего один — finger_02 остаётся пустым.

Slot 'legs' существует в Equipment dataclass, но ни один item_type его не
заполняет (legacy / reserved). Optimizer всегда возвращает None для legs.
"""

from typing import Optional

from bonus import backpack_capacity
from equipment import _SLOT_ATTR, _equip_from_inventory
from state import GameState


# 4 character'а на equipment items (см. equipment_bonus.equipment_bonus и
# drop.Drop_Item._random_characteristic). Asymmetria с Gym skill'ами:
# `luck` на equipment vs `luck_skill` в state.gym — это legacy naming.
OPTIMIZABLE_CHARACTERISTICS: tuple[str, ...] = (
    'stamina', 'energy_max', 'speed_skill', 'luck',
)

# Маппинг item_type → list of slot_attr (одиночные слоты + ring → 2 пальца).
_ITEM_TYPE_TO_SLOTS: dict[str, list[str]] = {
    'helmet':   ['head'],
    'necklace': ['neck'],
    't-shirt':  ['torso'],
    'ring':     ['finger_01', 'finger_02'],
    'shoes':    ['foots'],
    # 4.51 — рюкзак (слот 'back') не в этой таблице: вместимость не одна из
    # четырёх optimizable-характеристик. С 0.2.7y подбор при ЛЮБОЙ
    # характеристике дополнительно надевает лучший рюкзак (`_best_backpack`,
    # решение владельца 04.12.2026) — вместимость от этого только растёт.
    # Наборы (presets) слот по-прежнему не трогают.
}

# Reverse mapping: slot_attr → item_type. Используется для определения какой
# item_type фитится в слот при apply.
_SLOT_TO_ITEM_TYPE: dict[str, str] = {
    slot: item_type
    for item_type, slots in _ITEM_TYPE_TO_SLOTS.items()
    for slot in slots
}

_RING_SLOTS: tuple[str, ...] = ('finger_01', 'finger_02')


def _bonus_for(item: dict, characteristic: str) -> int:
    """Вытащить bonus value для конкретной characteristic из item-dict'а.

    Future-proof для multi-characteristic items: индексирует bonus[] по
    позиции characteristic[] (если match найден). Возвращает 0 если
    item не имеет этой characteristic.

    Сломанный предмет (quality 0, механика 4.61) = 0, как во всех
    `equipment_bonus`-функциях (с 0.2.7u): иначе подбор выбирал сломанный S+
    вместо целого A — по номиналу «лучше», а реальный бонус падал до нуля — и
    `total_bonus` расходился с тем, что действует в игре.
    """
    from equipment_bonus import _is_broken
    if _is_broken(item):
        return 0
    chars = item.get('characteristic') or []
    bonuses = item.get('bonus') or []
    try:
        idx = chars.index(characteristic)
        return int(bonuses[idx])
    except (ValueError, IndexError):
        return 0


def _backpack_slots(item: Optional[dict]) -> int:
    """Сколько слотов инвентаря даёт рюкзак: по грейду, сломанный — 0
    (то же правило, что `bonus.backpack_slots_bonus`)."""
    from bonus import BACKPACK_GRADE_SLOTS
    from equipment_bonus import _is_broken
    if item is None or _is_broken(item):
        return 0
    return BACKPACK_GRADE_SLOTS.get((item.get('grade') or [None])[0], 0)


def _best_backpack(state: GameState) -> Optional[dict]:
    """Рюкзак для подбора: лучший из инвентаря, если он даёт СТРОГО больше
    слотов, чем надетый; иначе надетый остаётся (keep-current). Среди равных в
    инвентаре — выше качество. Замена «ноль в ноль» по числу предметов и только
    увеличивает вместимость."""
    current = state.equipment.back
    candidates = [item for item in state.inventory
                  if (item.get('item_type') or [None])[0] == 'backpack']
    if not candidates:
        return current
    best = max(candidates, key=lambda item: (_backpack_slots(item),
                                             float((item.get('quality') or [0])[0] or 0)))
    return best if _backpack_slots(best) > _backpack_slots(current) else current


def _collect_pool(state: GameState) -> list[dict]:
    """Список всех equippable items: currently equipped + inventory.

    Включает только не-None слоты. Inventory копируется по ссылке — items
    остаются shared references (важно для identity-based замены в apply).
    """
    pool: list[dict] = []
    for slot in _SLOT_TO_ITEM_TYPE:
        item = getattr(state.equipment, slot)
        if item is not None:
            pool.append(item)
    pool.extend(state.inventory)
    return pool


def find_optimal_loadout(state: GameState, characteristic: str) -> dict[str, Optional[dict]]:
    """Для каждого слота выбрать item с max bonus по characteristic.

    Returns: dict slot_attr → item (или **current equipped item** если в пуле
    нет items этого slot_type с искомой characteristic — keep-current
    semantics чтобы случайно не снять stamina-helmet при optimize'е под
    energy_max). Включает все 7 слотов Equipment.

    Ring-слоты: top-2 ring'а с искомой characteristic из пула. finger_01 =
    best, finger_02 = second – кроме случая, когда одно из них уже надето на
    другом пальце: надетое кольцо остаётся на месте (0.3.0j). Если matching ring всего один — finger_01 =
    он, finger_02 = current item (keep). Если matching rings нет — оба
    finger остаются current. Если top-2 X-rings заменяют current non-X
    rings — это intentional aggressive trade-off (игрок видит в preview
    diff и подтверждает yes/no).

    Raises:
        ValueError: если characteristic не в OPTIMIZABLE_CHARACTERISTICS.
    """
    if characteristic not in OPTIMIZABLE_CHARACTERISTICS:
        raise ValueError(
            f'Unsupported characteristic: {characteristic!r}. '
            f'Expected one of: {OPTIMIZABLE_CHARACTERISTICS}'
        )

    pool = _collect_pool(state)
    matching = [item for item in pool if _bonus_for(item, characteristic) > 0]

    # Все 7 слотов — default None (заполним ниже либо matching, либо current).
    result: dict[str, Optional[dict]] = {
        slot: None for slot in ('head', 'neck', 'torso', 'finger_01',
                                 'finger_02', 'legs', 'foots')
    }

    # Non-ring slots: max by bonus для каждого item_type.
    for slot, item_type in _SLOT_TO_ITEM_TYPE.items():
        if item_type == 'ring':
            continue
        candidates = [i for i in matching if (i.get('item_type') or [None])[0] == item_type]
        if candidates:
            result[slot] = max(candidates, key=lambda i: _bonus_for(i, characteristic))

    # Ring slots: top-2 rings → finger_01 (best), finger_02 (second).
    rings = sorted(
        [i for i in matching if (i.get('item_type') or [None])[0] == 'ring'],
        key=lambda i: _bonus_for(i, characteristic),
        reverse=True,
    )
    # Кольцо, которое уже надето, остаётся на своём пальце (0.3.0j): раньше
    # лучшее всегда шло на первый палец. Единственное подходящее кольцо со
    # второго пальца оказывалось целью сразу для двух слотов – «Применить»
    # снимал кольцо с первого пальца и ничего не надевал взамен; а два надетых
    # кольца «не в том порядке» менялись местами без пользы.
    top = rings[:2]
    cur_1, cur_2 = state.equipment.finger_01, state.equipment.finger_02
    if top and (top[0] is cur_2 or (len(top) == 2 and top[1] is cur_1)):
        top = [top[1] if len(top) == 2 else None, top[0]]
    if top and top[0] is not None:
        result['finger_01'] = top[0]
    if len(top) >= 2 and top[1] is not None:
        result['finger_02'] = top[1]

    # Рюкзак: лучший по числу слотов (не зависит от выбранной характеристики).
    result['back'] = _best_backpack(state)

    # Keep-current post-process: слоты где optimizer не нашёл matching item'а —
    # оставляем current equipped (чтобы случайно не unwear'нуть stamina-helmet
    # при optimize'е под energy_max когда energy_max-helmet'ов нет).
    for slot in result:
        if result[slot] is None:
            current = getattr(state.equipment, slot)
            if current is not None:
                result[slot] = current

    return result


def preview_loadout_diff(
    state: GameState,
    target: dict[str, Optional[dict]],
) -> list[tuple[str, Optional[dict], Optional[dict]]]:
    """Diff текущей экипировки и target — для confirmation prompt.

    Returns: list of (slot_attr, old_item, new_item) только для слотов
    где меняется item (identity comparison `is`). Слоты без изменений
    (включая no-op «same item уже в слоте») в результат не попадают.
    """
    diff: list[tuple[str, Optional[dict], Optional[dict]]] = []
    for slot, new_item in target.items():
        old_item = getattr(state.equipment, slot)
        if old_item is new_item:
            continue
        diff.append((slot, old_item, new_item))
    return diff


def total_bonus(state: GameState, characteristic: str) -> int:
    """Сумма bonus по characteristic от всей текущей экипировки.

    Используется для display'а «было X → станет Y» в preview/после apply.
    """
    total = 0
    for slot in _SLOT_TO_ITEM_TYPE:
        item = getattr(state.equipment, slot)
        if item is not None:
            total += _bonus_for(item, characteristic)
    return total


# ---------------------------------------------------------------------------
# 4.63.2 — Equipment Presets (именованные loadout'ы)
# ---------------------------------------------------------------------------

def _snapshot_current_equipment(state: GameState) -> dict[str, Optional[dict]]:
    """Deep-copy текущих equipment слотов для сохранения в preset.

    Items хранятся как dict-копии (не reference) — preset переживает
    последующую продажу original item'а в инвентаре. На apply matching
    выполняется по полям, не по identity (см. `_match_preset_item`).
    """
    import copy
    snapshot: dict[str, Optional[dict]] = {}
    for slot in ('head', 'neck', 'torso', 'finger_01', 'finger_02', 'legs', 'foots'):
        item = getattr(state.equipment, slot)
        snapshot[slot] = copy.deepcopy(item) if item is not None else None
    return snapshot


def _match_preset_item(state: GameState, snapshot_item: dict) -> Optional[dict]:
    """Найти в текущем pool (equipment + inventory) item, который matches
    snapshot из preset'а.

    Identity-критерии (все должны совпасть): item_name, item_type, grade,
    characteristic[0], bonus[0]. Quality и price — НЕ учитываются (могут
    меняться от Repair / wear).

    Returns: matching item (current reference) или None если не найден
    (lost item — продан / crafted / etc.).
    """
    def _key(item: dict) -> tuple:
        name = (item.get('item_name') or [None])[0]
        itype = (item.get('item_type') or [None])[0]
        grade = (item.get('grade') or [None])[0]
        char = (item.get('characteristic') or [None])[0]
        bonus = (item.get('bonus') or [None])[0]
        return (name, itype, grade, char, bonus)

    target_key = _key(snapshot_item)
    for current in _collect_pool(state):
        if _key(current) == target_key:
            return current
    return None


def save_preset(state: GameState, name: str) -> tuple[bool, str]:
    """Сохранить текущую экипировку как preset с заданным именем.

    Перезаписывает существующий preset с тем же именем (caller-side
    должен решить про confirmation prompt).

    Returns: (success, message). Success=False — невалидное имя.
    """
    name = name.strip()
    if not name:
        return False, 'Имя preset не может быть пустым.'
    snapshot = _snapshot_current_equipment(state)
    state.equipment_presets[name] = snapshot
    return True, f'Preset "{name}" сохранён ({sum(1 for v in snapshot.values() if v is not None)} слотов).'


def delete_preset(state: GameState, name: str) -> tuple[bool, str]:
    """Удалить preset по имени.

    Returns: (success, message). Success=False — preset не найден.
    """
    if name not in state.equipment_presets:
        return False, f'Preset "{name}" не найден.'
    del state.equipment_presets[name]
    return True, f'Preset "{name}" удалён.'


def list_presets(state: GameState) -> list[tuple[str, dict[str, Optional[dict]]]]:
    """Список всех preset'ов как (name, snapshot) — отсортирован по name.

    UI слой решает как отображать (имя + summary bonuses + slot count и т.д.).
    """
    return sorted(state.equipment_presets.items(), key=lambda kv: kv[0].lower())


def resolve_preset_to_loadout(
    state: GameState, name: str,
) -> tuple[Optional[dict[str, Optional[dict]]], list[str]]:
    """Конвертировать preset (snapshot items) → target dict для apply_loadout
    (refs на текущие items в equipment+inventory).

    Каждый slot в preset'е резолвится через `_match_preset_item`:
    - found → target[slot] = current matching item (готов к apply_loadout)
    - not found → warning «slot: lost item», target[slot] = current equipped
      (keep-current semantics — не снимать на отсутствие preset item'а).
    - preset_item is None → target[slot] = None (preset явно указал «слот пуст»).

    Returns: (target | None, warnings). None target если preset не существует.
    """
    if name not in state.equipment_presets:
        return None, [f'Preset "{name}" не найден.']
    preset = state.equipment_presets[name]
    target: dict[str, Optional[dict]] = {}
    warnings: list[str] = []
    for slot, snapshot_item in preset.items():
        if snapshot_item is None:
            target[slot] = None
            continue
        matched = _match_preset_item(state, snapshot_item)
        if matched is None:
            item_desc = f'{(snapshot_item.get("item_type") or ["?"])[0]} ' \
                        f'{(snapshot_item.get("grade") or ["?"])[0]} ' \
                        f'(+{(snapshot_item.get("bonus") or [0])[0]} ' \
                        f'{(snapshot_item.get("characteristic") or ["?"])[0]})'
            warnings.append(
                f'Слот {slot}: предмет из preset не найден '
                f'({item_desc}) – оставляю current.'
            )
            target[slot] = getattr(state.equipment, slot)
        else:
            target[slot] = matched
    return target, warnings


def loadout_final_inventory_size(
    state: GameState,
    diff: list[tuple[str, Optional[dict], Optional[dict]]],
) -> int:
    """Сколько предметов окажется в инвентаре ПОСЛЕ переодевания по `diff`
    (результат `preview_loadout_diff`).

    Снятые предметы приходят в инвентарь, надеваемые — уходят из него. Обмен
    «снял один — надел другой» инвентарь не увеличивает. Надеваемый предмет
    считается, только если он достижим: лежит в инвентаре или сейчас надет в
    одном из меняющихся слотов (кольцо переезжает с пальца на палец). Потерянный
    предмет (продан) из инвентаря не уйдёт — его не вычитаем.

    Единый расчёт для `apply_loadout` и предпросмотра в web (`/v2/equipment`).
    """
    reachable = {id(item) for item in state.inventory}
    reachable.update(id(old) for _, old, _ in diff if old is not None)
    size = len(state.inventory)
    for _, old_item, new_item in diff:
        if old_item is not None:
            size += 1
        if new_item is not None and id(new_item) in reachable:
            size -= 1
    return size


def apply_loadout(
    state: GameState,
    target: dict[str, Optional[dict]],
) -> tuple[bool, list[str]]:
    """Атомарно применить target loadout. Two-phase: unwear changed → wear target.

    Capacity check ПЕРЕД началом — по ИТОГУ (с 0.2.7u): сколько предметов
    будет в инвентаре после переодевания (`loadout_final_inventory_size`).
    Раньше проверялся промежуточный момент (все снятые уже в инвентаре, новые
    ещё не надеты) — из-за этого при почти полном инвентаре отклонялся обычный
    обмен, после которого предметов столько же, сколько было. На промежуточной
    фазе инвентарь может временно превысить вместимость — это внутри одной
    функции, наружу не видно. Если итог > backpack_capacity → reject без
    мутаций (returns False + warning).

    Lost item handling (4.63 design Q3 — skip + warning): если target_item
    указан, но к моменту wear не найден в state.inventory (продали /
    crafted / etc.) — слот остаётся пустым, добавляется warning. Apply
    продолжается для остальных слотов.

    Returns: (success, warnings).
    - success=False — ничего не мутировано (capacity check fail или no-op).
    - success=True — мутации применены, warnings перечисляет пропущенные слоты.

    log_event('loadout_applied', ...) — НЕ вызывается здесь (вызывается из
    UI handler'а с дополнительным контекстом characteristic + slots_changed).
    """
    diff = preview_loadout_diff(state, target)
    if not diff:
        return False, ['Текущая экипировка уже оптимальна – изменения не нужны.']

    # Capacity check по итогу: снятые минус надетые. ВАЖНО: вместимость берём
    # ДО переодевания — рюкзак (слот back) в target не участвует.
    final_inventory_size = loadout_final_inventory_size(state, diff)
    cap = backpack_capacity(state)
    if final_inventory_size > cap:
        return False, [
            f'Невозможно применить: после переодевания инвентарь '
            f'переполнится ({final_inventory_size}/{cap}). Освободи место.'
        ]

    warnings: list[str] = []

    # Phase 1: unwear все changed слоты (текущие items уйдут в inventory).
    for slot, old_item, _new_item in diff:
        if old_item is not None:
            # Не через `_unequip`: тот отказывает при полном инвентаре, а здесь
            # временное превышение допустимо (итог проверен выше).
            setattr(state.equipment, slot, None)
            state.inventory.append(old_item)
            from history import log_event
            log_event('item_unequipped',
                      slot=slot,
                      item_type=(old_item.get('item_type') or [None])[0],
                      grade=(old_item.get('grade') or [None])[0])

    # Phase 2: wear target items (находим в inventory по identity).
    for slot, _old_item, new_item in diff:
        if new_item is None:
            continue  # слот оставляем пустым (target явно говорит None)
        # Find target_item in inventory by identity (`is`).
        idx: Optional[int] = None
        for i, inv_item in enumerate(state.inventory):
            if inv_item is new_item:
                idx = i
                break
        if idx is None:
            # Lost item: target_item не найден в inventory к моменту wear.
            # Может быть если apply вызвали с target из старого preset'а.
            warnings.append(
                f'Слот {slot}: предмет из target не найден в инвентаре '
                f'(возможно, продан или утерян).'
            )
            continue
        _equip_from_inventory(state, slot, idx)

    return True, warnings
