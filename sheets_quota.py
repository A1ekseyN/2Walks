"""Лимит запросов Google Sheets (0.3.0p): распознавание ошибки 429, пауза и счётчик.

Google считает запросы по минутам: 60 чтений и 60 записей в минуту на одну
учётную запись (у нас она одна — служебная, общая для сервера и консольной
игры), 300 на проект. Превышение — ответ 429 «Quota exceeded…»; через минуту
запросы снова проходят. Точного времени «когда отпустит» Google не сообщает
(заголовок `Retry-After` документацией не описан; если он придёт — берём его),
поэтому отсчёт — наша оценка: `COOLDOWN_SEC` от момента отказа.

Пока идёт пауза, запросы в таблицу не отправляются: каждый получил бы тот же
отказ. Вместо этого сразу поднимается `SheetsQuotaError` с числом секунд.

Состояние — на процесс, не на игрока: лимит у всех игроков общий. Счётчик видит
только запросы своего процесса (консольная игра на другой машине в него не
попадает) — это подсказка, а не точный остаток лимита.
"""
from __future__ import annotations

import math
import time
from collections import deque
from typing import Optional

QUOTA_PER_MINUTE = 60      # на учётную запись, отдельно чтение и запись
WINDOW_SEC = 60
COOLDOWN_SEC = 60          # «через минуту запросы снова проходят»
MAX_RETRY_AFTER_SEC = 600  # не верим ответу, который просит ждать дольше

_requests: deque = deque()          # (время, 'read' | 'write')
# Пауза — отдельно для чтения и записи: Google считает их порознь, и отказ на
# чтении не должен останавливать запись (сохранения, шаги, история).
_cooldown_until: dict[str, float] = {'read': 0.0, 'write': 0.0}


def _kind(kind: str) -> str:
    return 'write' if kind == 'write' else 'read'


class SheetsQuotaError(Exception):
    """Google ограничил запросы к таблице; `retry_after` — сколько секунд ждать."""

    def __init__(self, retry_after: float, kind: str = ''):
        self.retry_after = max(1, int(math.ceil(retry_after)))
        self.kind = kind
        super().__init__(quota_message(self.retry_after))


def quota_message(seconds: float) -> str:
    """Текст для игрока (короткое тире — правило текстов игры)."""
    return (f"Google временно ограничил запросы к таблице – "
            f"повтори через {max(1, int(math.ceil(seconds)))} с.")


def is_quota_error(exc: object) -> bool:
    """Это отказ по лимиту запросов? Понимает и нашу `SheetsQuotaError`, и
    исходную ошибку gspread (код 429 / RESOURCE_EXHAUSTED), и её текст."""
    if isinstance(exc, SheetsQuotaError):
        return True
    if getattr(exc, 'code', None) == 429:
        return True
    error = getattr(exc, 'error', None)
    if isinstance(error, dict) and error.get('status') == 'RESOURCE_EXHAUSTED':
        return True
    text = str(exc)
    return '[429]' in text or 'RESOURCE_EXHAUSTED' in text or 'Quota exceeded' in text


def _prune(now: float) -> None:
    while _requests and _requests[0][0] <= now - WINDOW_SEC:
        _requests.popleft()


def note_request(kind: str, now: Optional[float] = None) -> None:
    """Учесть отправленный запрос ('read' или 'write')."""
    now = time.time() if now is None else now
    _prune(now)
    _requests.append((now, kind))


def note_quota(kind: str = '', retry_after: Optional[float] = None,
               now: Optional[float] = None) -> float:
    """Google ответил 429 — начать (или продлить) паузу этого вида запросов.
    Возвращает её длину."""
    now = time.time() if now is None else now
    wait = float(COOLDOWN_SEC)
    try:
        if retry_after is not None and 0 < float(retry_after) <= MAX_RETRY_AFTER_SEC:
            wait = float(retry_after)
    except (TypeError, ValueError):
        pass
    key = _kind(kind)
    _cooldown_until[key] = max(_cooldown_until[key], now + wait)
    return _cooldown_until[key] - now


def cooldown_left(kind: Optional[str] = None, now: Optional[float] = None) -> float:
    """Сколько секунд паузы осталось (0 — паузы нет). Без `kind` — по большей
    из двух: так считает плашка с отсчётом."""
    now = time.time() if now is None else now
    until = max(_cooldown_until.values()) if kind is None else _cooldown_until[_kind(kind)]
    return max(0.0, until - now)


def check(kind: str = 'read', now: Optional[float] = None) -> None:
    """Перед запросом: идёт пауза этого вида — не отправлять, сразу `SheetsQuotaError`."""
    left = cooldown_left(kind, now)
    if left > 0:
        raise SheetsQuotaError(left, _kind(kind))


def usage(now: Optional[float] = None) -> dict:
    """Запросы этого процесса за последнюю минуту и состояние паузы."""
    now = time.time() if now is None else now
    _prune(now)
    reads = sum(1 for _, kind in _requests if kind == 'read')
    left = cooldown_left(None, now)
    return {'reads': reads, 'writes': len(_requests) - reads, 'limit': QUOTA_PER_MINUTE,
            'cooldown_left': int(math.ceil(left)),
            'cooldown_until': max(_cooldown_until.values()) if left > 0 else 0.0,
            # что именно на паузе: запись на паузе — сохранения пока не уходят
            'write_paused': cooldown_left('write', now) > 0}


def reset() -> None:
    """Сбросить счётчик и паузу (тесты)."""
    _requests.clear()
    _cooldown_until['read'] = 0.0
    _cooldown_until['write'] = 0.0
