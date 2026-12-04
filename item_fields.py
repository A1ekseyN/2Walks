"""Безопасное чтение полей предмета (6.14, 0.2.9).

Все поля предмета — list-обёртки (`item['bonus'] = [4]`), а у расходников
магазина (`shop._empty_item`: еда, напитки) поля `grade` / `quality`
ПРИСУТСТВУЮТ, но ПУСТЫЕ (`[]`). Идиома `item.get('grade', ['?'])[0]` защищает
только от отсутствующего ключа — на пустом списке `IndexError`, и одна
купленная еда роняла веб-дашборд (500 на каждом запросе через
`forge.find_craftable_groups`) и часть CLI.

Единая точка: читать поле предмета только через `first(item, field, default)`
(или `first_value(values, default)` для уже извлечённого значения).
"""

from typing import Any, Optional


def first_value(values: Any, default: Any = None) -> Any:
    """Первый элемент list-обёртки; `default`, если список пуст или значения нет.

    Скаляр (не список) возвращается как есть — на случай предмета, где поле
    записано без обёртки."""
    if values is None:
        return default
    if isinstance(values, (list, tuple)):
        return values[0] if values else default
    if values == '':
        return default
    return values


def first(item: Optional[dict], field: str, default: Any = None) -> Any:
    """Поле предмета без list-обёртки: `first(item, 'grade', '?')`.

    `default` — если предмета нет, поля нет или оно пустое (`[]`)."""
    if not item:
        return default
    return first_value(item.get(field), default)
