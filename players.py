"""Игрок и «текущий игрок» (задача 4.53.1, 0.2.9l).

Раньше игра знала одно состояние на процесс. Теперь состояние хранится по
игроку, а код по-прежнему пишет `game.state`: контейнер отдаёт состояние
ТЕКУЩЕГО игрока. Кто текущий — задаётся на время работы (запроса):

- по умолчанию это владелец (`OWNER_ID`) — CLI, тесты и сервер до появления
  входа работают как раньше, одним игроком;
- веб-сервер перед обработкой запроса назовёт игрока по сессии (задача 4.53.5)
  через `use_player(...)`.

`ContextVar` — значение своё у каждой asyncio-задачи, поэтому два одновременных
запроса разных игроков не видят состояние друг друга.

ГДЕ НАЗНАЧАТЬ ИГРОКА (важно для задачи 4.53.5). Только в задаче самого
запроса: чистый ASGI-middleware или `async def`-зависимость. Синхронная
зависимость FastAPI и `BaseHTTPMiddleware` выполняются в другом контексте
(поток из пула / отдельная задача): назначенный там игрок обработчику НЕ виден
— запрос молча пойдёт за владельца, а сброс метки упадёт с ValueError. Новый
поток (`threading.Thread`) и фоновая задача, созданная вне запроса, тоже
начинают с владельца.

ПОКА ХРАНЕНИЕ НЕ ПО ИГРОКУ (до задач 4.53.2–4.53.3) работать за другого игрока
нельзя: сейв, журнал шагов и локальные файлы общие — загрузка отдала бы ему
сейв владельца, а сохранение затёрло бы сейв владельца. Поэтому точки
загрузки и сохранения зовут `require_owner_storage()` и отказывают.
"""

import re
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Iterator

from config import DEFAULT_USER_ID

# Владелец — игрок по умолчанию; его сейв лежит в прежних листах и файлах.
OWNER_ID: str = DEFAULT_USER_ID

_current_player: ContextVar[str] = ContextVar("current_player", default=OWNER_ID)


def current_player_id() -> str:
    """Идентификатор игрока, от имени которого сейчас выполняется код."""
    return _current_player.get()


# Идентификатор игрока станет именем листа, файла и частью адреса
# `/play/<имя>` — поэтому один вид записи на всё: строчные буквы (латиница или
# кириллица), цифры, «_» и «-», от 2 до 20 знаков.
_PLAYER_ID_RE = re.compile(r"[a-zа-яё0-9_-]{2,20}")


def normalize_player_id(player_id: object) -> str:
    """Привести идентификатор к единому виду или отказать (ValueError).

    «Misha», « misha » и «misha» — один игрок: пробелы по краям срезаются,
    буквы приводятся к строчным. Всё, что не подходит под правило (пусто, не
    строка, пробел внутри, «../x»), — ошибка, а не новый пустой игрок.
    """
    if not isinstance(player_id, str):
        raise ValueError("идентификатор игрока должен быть строкой")
    normalized = player_id.strip().lower()
    if not _PLAYER_ID_RE.fullmatch(normalized):
        raise ValueError(f"недопустимый идентификатор игрока: {player_id!r}")
    return normalized


def set_current_player(player_id: str) -> Token:
    """Назначить текущего игрока; вернуть метку для `reset_current_player`."""
    return _current_player.set(normalize_player_id(player_id))


def require_owner_storage(what: str) -> None:
    """Отказать в загрузке / сохранении за игрока, который не владелец.

    Временная защита до задач 4.53.2–4.53.3: хранение ещё общее, и работа за
    другого игрока затёрла бы сейв владельца. Когда хранение станет «по
    игроку», вызовы этой функции убираются.
    """
    player = current_player_id()
    if player != OWNER_ID:
        raise RuntimeError(
            f"{what}: хранение по игроку ещё не сделано (4.53.2) — "
            f"игрок {player!r} не может загружать и сохранять состояние")


def reset_current_player(token: Token) -> None:
    """Вернуть прежнего текущего игрока."""
    _current_player.reset(token)


@contextmanager
def use_player(player_id: str) -> Iterator[str]:
    """Выполнить блок от имени игрока: `with use_player("misha"): ...`."""
    token = set_current_player(player_id)
    try:
        yield player_id
    finally:
        reset_current_player(token)
