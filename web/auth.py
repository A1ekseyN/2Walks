"""Вход в игру (4.53.5): приглашения, код из цифр, запомненные устройства.

Игрок и способ входа — два слоя: здесь только способ входа. Позже к игроку
добавится учётная запись Apple — игрок при этом не меняется.

Что где лежит:
- отпечаток кода игрока — лист `players` (колонка `pin_hash`);
- приглашения и ссылки для нового кода — лист `invites` (отпечатки ссылок);
- запомненные устройства — файл `auth_sessions.json` в папке проекта на
  сервере, НЕ в таблице: при сбое таблицы уже вошедшие продолжают играть.
  Пропадёт файл — все один раз введут код заново.

Ни сам код, ни ссылка, ни метка устройства нигде не хранятся в открытом виде.
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import time
from typing import Optional

from config import OWNER_LOGIN_NAME, OWNER_SECOND_SAVE_ID
from players import OWNER_ID, normalize_player_id

# Аварийный выключатель: `TWOWALKS_AUTH=off` в окружении сервера возвращает
# поведение без входа (все запросы — за владельца). Только на случай, когда
# вход сломан и нужно попасть в игру.
REQUIRED = os.getenv("TWOWALKS_AUTH", "on").strip().lower() != "off"

# Имя для входа и игрок — не одно и то же (два слоя). У друзей они совпадают;
# у владельца имя для входа своё (`config.OWNER_LOGIN_NAME`), а игрок —
# внутреннее обозначение `OWNER_ID`, под которым войти нельзя.
OWNER_LOGIN_ID = normalize_player_id(OWNER_LOGIN_NAME)


def player_for_login(login_id: str) -> Optional[str]:
    """Какого игрока означает имя для входа (в едином виде); None — никакого."""
    if login_id == OWNER_LOGIN_ID:
        return OWNER_ID
    if login_id in (OWNER_ID, OWNER_SECOND_SAVE_ID):
        return None
    return login_id


def login_id_of(player_id: str) -> str:
    """Имя для входа этого игрока (часть адреса `/play/<имя>`)."""
    return OWNER_LOGIN_ID if player_id == OWNER_ID else player_id


def display_name(player_id: str) -> str:
    """Имя игрока так, как он его ввёл. Таблицу ради этого не читает: берёт
    список из короткой памяти, а если его нет — показывает имя в едином виде."""
    if player_id == OWNER_ID:
        return OWNER_LOGIN_NAME
    hit = _cache.get("players")
    if hit is not None:
        for p in hit[1]:
            if p["id"] == player_id and p.get("name"):
                return str(p["name"])
    return player_id


SESSION_COOKIE = "2walks_session"
SESSION_MAX_AGE = 365 * 24 * 3600
# В папке проекта, а не «там, откуда запущен сервер»: иначе запуск из другой
# папки молча начал бы с пустого списка устройств.
SESSIONS_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "auth_sessions.json")

INVITE_TTL_SEC = 7 * 24 * 3600
MAX_FAILS = 5                 # неверных попыток за LOCK_SEC
LOCK_SEC = 15 * 60            # пауза после них
# И потолок за сутки. Без него «5 попыток каждые 15 минут» — это 480 кодов в
# день: четыре цифры перебираются за три недели. С ним — больше года.
MAX_FAILS_PER_DAY = 20
DAY_SEC = 24 * 3600
# Списки из таблицы держим в памяти недолго: вход и приглашения открыты без
# входа, и без этого любой посторонний каждым запросом заставлял бы сервер
# читать таблицу (а запросы идут по одному — ждали бы все игроки).
CACHE_SEC = 20

_PIN_RE = re.compile(r"[0-9]{4,6}")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{16,80}")
# Одинаковый ответ на «нет такого имени» и «неверный код»: по форме входа
# нельзя узнать, какие имена существуют.
BAD_LOGIN = "Неверное имя или код."
BAD_LINK = "Ссылка недействительна: она уже использована или устарела. Попроси новую."
NAME_RULE = "Имя — от 2 до 20 знаков: буквы, цифры, «_» и «-», без пробелов."
NO_TABLE = "Нет связи с таблицей. Попробуй ещё раз чуть позже."
DISABLED = "Доступ закрыт. Напиши тому, кто тебя пригласил."
# Сколько приглашений может выдать игрок (решение владельца 09.12.2026); у
# владельца лимита нет. Место занимают принятые и ещё действующие приглашения;
# просроченное неиспользованное место возвращает.
INVITES_PER_PLAYER = 3


def _dry_run() -> bool:
    """Пробный режим (DRY_RUN): запись в таблицу отключена."""
    import settings
    return bool(settings.dry_run)


# ----- код -----

def pin_error(pin: str) -> Optional[str]:
    if not _PIN_RE.fullmatch(pin or ""):
        return "Код — от 4 до 6 цифр."
    return None


# Цена одной проверки кода (нарочно медленно — против перебора украденных
# отпечатков). Записывается в сам отпечаток, поэтому её можно менять: старые
# отпечатки проверяются со своей ценой. Тесты ставят маленькую.
SCRYPT_N = 2 ** 14


def hash_pin(pin: str) -> str:
    """Необратимый отпечаток кода: `scrypt$<цена>$<соль>$<отпечаток>`."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(pin.encode(), salt=salt, n=SCRYPT_N, r=8, p=1, dklen=32)
    return f"scrypt${SCRYPT_N}${salt.hex()}${digest.hex()}"


def verify_pin(pin: str, stored: str) -> bool:
    try:
        scheme, cost, salt_hex, digest_hex = stored.split("$")
        if scheme != "scrypt" or not 2 <= int(cost) <= 2 ** 20:
            return False
        digest = hashlib.scrypt(pin.encode(), salt=bytes.fromhex(salt_hex), n=int(cost), r=8, p=1, dklen=32)
        return hmac.compare_digest(digest.hex().encode(), digest_hex.encode())
    except (ValueError, AttributeError, TypeError):
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _same(a: str, b: str) -> bool:
    """Сравнение без утечки по времени; годится и для строк не из ASCII."""
    return hmac.compare_digest(a.encode(), b.encode())


# ----- защита от подбора -----

_fails: dict[str, list[float]] = {}


def locked_seconds(name: str) -> int:
    """Сколько секунд ещё нельзя пробовать войти этим именем (0 — можно)."""
    now = time.time()
    day = [t for t in _fails.get(name, []) if now - t < DAY_SEC]
    if day:
        _fails[name] = day
    else:
        _fails.pop(name, None)
    if len(day) >= MAX_FAILS_PER_DAY:
        return max(1, int(DAY_SEC - (now - day[-MAX_FAILS_PER_DAY])))
    recent = [t for t in day if now - t < LOCK_SEC]
    if len(recent) < MAX_FAILS:
        return 0
    return max(1, int(LOCK_SEC - (now - recent[-MAX_FAILS])))


def _note_fail(name: str) -> None:
    _fails.setdefault(name, []).append(time.time())
    if len(_fails) > 1000:
        # Чистим только истёкшие записи. Действующую паузу выбрасывать нельзя:
        # иначе её снимали бы тысячей попыток с выдуманными именами.
        now = time.time()
        for key in [k for k, times in _fails.items() if not times or now - times[-1] >= DAY_SEC]:
            _fails.pop(key, None)


# ----- запомненные устройства -----

# отпечаток метки устройства → (игрок, когда запомнено, имя для показа)
_sessions: Optional[dict[str, tuple[str, float, str]]] = None


def _valid_player(player_id: object) -> bool:
    try:
        return isinstance(player_id, str) and normalize_player_id(player_id) == player_id
    except ValueError:
        return False


def _load_sessions() -> dict[str, tuple[str, float, str]]:
    global _sessions
    if _sessions is None:
        loaded: dict[str, tuple[str, float, str]] = {}
        try:
            with open(SESSIONS_FILE, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                for key, value in data.items():
                    # Испорченная запись не должна ронять запросы этого устройства.
                    if (isinstance(value, list) and len(value) in (2, 3) and _valid_player(value[0])
                            and isinstance(value[1], (int, float))):
                        shown = value[2] if len(value) == 3 and isinstance(value[2], str) else ""
                        loaded[str(key)] = (value[0], float(value[1]), shown)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as error:
            print(f"Не удалось прочитать {SESSIONS_FILE}: {error}. Устройства придётся запомнить заново.")
        _sessions = loaded
    return _sessions


def _save_sessions() -> None:
    import settings
    if settings.dry_run:             # smoke: на диск не пишем, устройства живут до перезапуска
        return
    tmp = SESSIONS_FILE + ".tmp"
    try:
        # Сразу с правами «только владелец»: в файле — доступ к чужим сейвам.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({key: list(value) for key, value in _load_sessions().items()}, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, SESSIONS_FILE)
    except OSError as error:
        print(f"Не удалось сохранить {SESSIONS_FILE}: {error}. Устройство запомнено до перезапуска сервера.")


def create_session(player_id: str, replaces: Optional[str] = None, shown: str = "") -> str:
    """Запомнить устройство; возвращает метку для cookie. `replaces` — прежняя
    метка этого же устройства: она забывается, а не остаётся действовать.
    `shown` — имя игрока для показа (чтобы не читать ради него таблицу)."""
    sessions = _load_sessions()
    if replaces:
        sessions.pop(_token_hash(replaces), None)
    token = secrets.token_urlsafe(32)
    sessions[_token_hash(token)] = (normalize_player_id(player_id), time.time(), shown)
    _save_sessions()
    return token


def player_for_token(token: Optional[str]) -> Optional[str]:
    if not token:
        return None
    sessions = _load_sessions()
    key = _token_hash(token)
    entry = sessions.get(key)
    if entry is None:
        return None
    if time.time() - entry[1] > SESSION_MAX_AGE:      # срок вышел и на сервере, не только в cookie
        del sessions[key]
        _save_sessions()
        return None
    return entry[0]


def shown_name_for_token(token: Optional[str]) -> str:
    """Имя для показа, запомненное вместе с устройством (пусто — не запомнено)."""
    entry = _load_sessions().get(_token_hash(token)) if token else None
    return entry[2] if entry else ""


def drop_session(token: Optional[str]) -> None:
    if token and _load_sessions().pop(_token_hash(token), None) is not None:
        _save_sessions()


def drop_sessions_of(player_id: str) -> None:
    """Забыть все устройства игрока (новый код — старые устройства выходят)."""
    sessions = _load_sessions()
    stale = [key for key, entry in sessions.items() if entry[0] == player_id]
    for key in stale:
        del sessions[key]
    if stale:
        _save_sessions()


# ----- списки из таблицы (с короткой памятью) -----

_cache: dict[str, tuple[float, list[dict]]] = {}


def _players() -> list[dict]:
    from google_sheets_db import PlayersRepo
    hit = _cache.get("players")
    if hit is None or time.time() - hit[0] > CACHE_SEC:
        hit = (time.time(), PlayersRepo().all())
        _cache["players"] = hit
    return hit[1]


def _invites() -> list[dict]:
    from google_sheets_db import InvitesRepo
    hit = _cache.get("invites")
    if hit is None or time.time() - hit[0] > CACHE_SEC:
        hit = (time.time(), InvitesRepo().all())
        _cache["invites"] = hit
    return hit[1]


def _reset_for_tests() -> None:
    global _sessions, _seen
    _sessions = None
    _seen = None
    _seen_saved_at.clear()
    _closed.clear()
    _fails.clear()
    _cache.clear()


# ----- вход -----

def login(name: str, pin: str) -> tuple[Optional[str], Optional[str]]:
    """Проверить имя и код. Возвращает (игрок, None) или (None, текст отказа)."""
    try:
        login_id = normalize_player_id(name)
    except ValueError:
        return None, BAD_LOGIN
    player_id = player_for_login(login_id)
    wait = locked_seconds(login_id)
    if wait:
        when = f"{wait // 3600 + 1} ч." if wait > 3600 else f"{wait // 60 + 1} мин."
        return None, f"Слишком много попыток. Попробуй через {when}"
    try:
        players = _players()
    except Exception as error:  # noqa: BLE001
        print(f"Вход: список игроков не прочитан: {error}")
        return None, NO_TABLE
    stored = next((p["pin_hash"] for p in players if p["id"] == player_id), "") if player_id else ""
    # Проверка выполняется и для несуществующего имени — иначе по времени ответа
    # было бы видно, какие имена есть.
    ok = verify_pin(pin or "", stored or _dummy_hash())
    if not player_id or not stored or not ok:
        _note_fail(login_id)
        return None, BAD_LOGIN
    _fails.pop(login_id, None)
    # Закрытый доступ называем прямо, но только после верного кода: по форме
    # входа по-прежнему нельзя узнать, какие имена существуют.
    # Владельца отметка не касается: поставленная по ошибке руками в таблице,
    # она заперла бы игру без способа снять её из интерфейса.
    if player_id != OWNER_ID and any(p["id"] == player_id and p.get("disabled") for p in players):
        return None, DISABLED
    return player_id, None


_dummy: dict[int, str] = {}


def _dummy_hash() -> str:
    if SCRYPT_N not in _dummy:
        _dummy[SCRYPT_N] = hash_pin(secrets.token_hex(8))
    return _dummy[SCRYPT_N]


# ----- приглашения -----

def new_invite(kind: str = "invite", player_id: str = "", created_by: str = OWNER_ID) -> str:
    """Создать одноразовую ссылку (вызывает `scripts/invite.py`). Возвращает её
    секретную часть — в таблицу уходит только отпечаток.

    Ссылка для нового кода (`pin`) выдаётся только владельцу или игроку из
    списка игроков, у которого уже есть код: опечатка в имени не должна молча
    завести нового игрока, а второй сейв владельца — стать отдельным входом.
    """
    from google_sheets_db import InvitesRepo, PlayersRepo
    if kind not in ("invite", "pin"):
        raise ValueError(f"неизвестный вид ссылки: {kind}")
    if kind == "pin":
        # Принимает и имя для входа («Allehandro»), и внутреннее обозначение владельца.
        asked = normalize_player_id(player_id)
        if asked == OWNER_SECOND_SAVE_ID:
            raise ValueError("второй сейв владельца — не отдельный вход, кода у него нет")
        player_id = OWNER_ID if asked == OWNER_ID else (player_for_login(asked) or "")
        if player_id != OWNER_ID and not any(
                p["id"] == player_id and p["pin_hash"] for p in PlayersRepo().all()):
            raise ValueError(f"игрока {player_id!r} нет в списке игроков — новому игроку нужно приглашение")
    token = secrets.token_urlsafe(24)
    now = time.time()
    InvitesRepo().add(_token_hash(token), kind, player_id if kind == "pin" else "", now,
                      now + INVITE_TTL_SEC, created_by)
    _cache.pop("invites", None)
    return token


def find_invite(token: str) -> Optional[dict]:
    """Действующая ссылка (не использована, не просрочена) или None. Сбой сети —
    исключение. Строка не похожая на ссылку до таблицы не доходит."""
    if not _TOKEN_RE.fullmatch(token or ""):
        return None
    wanted = _token_hash(token)
    for invite in _invites():
        if _same(invite["token_hash"], wanted):
            if invite["used_ts"] or invite["expires_ts"] < time.time():
                return None
            return invite
    return None


def _name_taken(player_id: str, players: list[dict]) -> bool:
    if (player_id in (OWNER_ID, OWNER_SECOND_SAVE_ID, OWNER_LOGIN_ID)
            or any(p["id"] == player_id for p in players)):
        return True
    # Игрок мог не попасть в список (запись в него справочная и может не пройти),
    # а сейв у него уже есть — такое имя тоже занято.
    import storage
    from google_sheets_db import GameStateRepo
    return GameStateRepo(sheet_name=storage.state_sheet_name(player_id), may_be_missing=True).load_meta() > 0


def accept_invite(token: str, name: str, pin: str, pin_repeat: str
                  ) -> tuple[Optional[str], Optional[str], Optional[dict]]:
    """Зарегистрироваться по приглашению или задать код по ссылке.

    Возвращает (игрок, None, ссылка) или (None, текст отказа, ссылка | None).

    Порядок: проверить ввод → пометить ссылку использованной → записать код.
    Ссылка гасится ДО записи кода: если наоборот, сбой на втором шаге оставил
    бы ссылку рабочей на неделю — по ней можно было бы ещё раз сменить код или
    завести второго игрока. Цена: если запись кода не прошла, нужна новая ссылка.
    """
    from google_sheets_db import InvitesRepo, PlayersRepo
    invite: Optional[dict] = None
    try:
        invite = find_invite(token)
        if invite is None:
            return None, BAD_LINK, None
        if invite["kind"] == "pin":
            try:
                player_id = normalize_player_id(invite["player_id"])
            except ValueError:
                return None, BAD_LINK, None
            if player_id == OWNER_SECOND_SAVE_ID:
                return None, BAD_LINK, None
            # Новый код доступ не возвращает: закрытому игроку его включает владелец.
            _cache.pop("players", None)
            if any(p["id"] == player_id and p.get("disabled") for p in _players()):
                return None, DISABLED, None
        error = pin_error(pin)
        if error:
            return None, error, invite
        if pin != pin_repeat:
            return None, "Коды не совпадают.", invite
        if invite["kind"] != "pin":
            try:
                player_id = normalize_player_id(name)
            except ValueError:
                return None, NAME_RULE, invite
            _cache.pop("players", None)              # занятость имени — по свежему списку
            fresh = _players()
            # Приглашения игрока, которому закрыли доступ, больше не действуют:
            # иначе он вернулся бы по своей же ссылке под новым именем.
            inviter = str(invite.get("created_by") or "")
            if inviter and inviter != OWNER_ID and any(p["id"] == inviter and p.get("disabled") for p in fresh):
                return None, BAD_LINK, None
            if _name_taken(player_id, fresh):
                return None, "Это имя уже занято. Выбери другое.", invite
        InvitesRepo().mark_used(invite["token_hash"], time.time())
        _cache.pop("invites", None)
    except Exception as error:  # noqa: BLE001
        print(f"Регистрация: сбой таблицы: {error}")
        return None, NO_TABLE, invite
    try:
        # Имя «как введено» пишется при регистрации; новый код его не меняет.
        typed = (name or "").strip() if invite["kind"] != "pin" else ""
        invited_by = str(invite.get("created_by") or "") if invite["kind"] != "pin" else ""
        PlayersRepo().set_pin(player_id, hash_pin(pin), time.time(), typed, invited_by)
    except Exception as error:  # noqa: BLE001
        print(f"Регистрация: код не записан, ссылка уже погашена: {error}")
        _cache.pop("players", None)
        # Код не записан – значит, никто не зарегистрировался: возвращаем ссылке
        # «не использована», иначе пригласивший потерял бы приглашение впустую.
        try:
            InvitesRepo().unmark_used(invite["token_hash"])
            _cache.pop("invites", None)
            return None, NO_TABLE, invite
        except Exception as second:  # noqa: BLE001
            print(f"Регистрация: вернуть ссылку не удалось: {second}")
            return None, "Код не сохранился, а ссылка уже использована. Попроси новую ссылку.", None
    finally:
        _cache.pop("players", None)
    if invite["kind"] == "pin":
        drop_sessions_of(player_id)          # новый код — прежние устройства выходят
    _fails.pop(login_id_of(player_id), None)
    return player_id, None, invite


# ----- приглашения от игроков и управление игроками (4.53.6) -----

def invites_left(player_id: str, fresh: bool = True) -> Optional[int]:
    """Сколько приглашений ещё может выдать игрок; None – без лимита (владелец).
    `fresh=False` – по списку из короткой памяти (для показа на экране, без
    лишнего чтения таблицы). Сбой сети – исключение."""
    if player_id == OWNER_ID:
        return None
    if fresh:
        _cache.pop("invites", None)
    now = time.time()
    taken = sum(1 for i in _invites()
                if i["kind"] == "invite" and i.get("created_by") == player_id
                and (i["used_ts"] or i["expires_ts"] >= now))
    return max(0, INVITES_PER_PLAYER - taken)


def invite_from(player_id: str) -> tuple[Optional[str], Optional[str], Optional[int]]:
    """Приглашение от имени игрока. Возвращает (секретная часть ссылки, None,
    сколько осталось) или (None, текст отказа, None). У владельца «осталось» – None."""
    if _dry_run():
        return None, "В пробном режиме приглашения не выдаются: запись в таблицу отключена.", None
    try:
        left = invites_left(player_id)
        if left is not None and left <= 0:
            return None, "Приглашения закончились: у каждого игрока их три.", None
        token = new_invite("invite", created_by=player_id)
        return token, None, (None if left is None else left - 1)
    except Exception as error:  # noqa: BLE001
        print(f"Приглашение: сбой таблицы: {error}")
        return None, NO_TABLE, None


# Когда игрок был в игре последний раз и его уровень – для списка игроков у
# владельца. Хранится на сервере: читать ради этого сейв каждого игрока из
# таблицы слишком дорого. Пишется на диск не чаще раза в минуту.
SEEN_FILE = os.path.join(os.path.dirname(SESSIONS_FILE), "auth_players_seen.json")
_seen: Optional[dict[str, dict]] = None
_seen_saved_at: dict[str, float] = {}          # когда запись игрока последний раз ушла на диск


def _load_seen() -> dict[str, dict]:
    global _seen
    if _seen is None:
        try:
            with open(SEEN_FILE, encoding="utf-8") as f:
                data = json.load(f)
            _seen = {str(k): v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}
        except (OSError, ValueError):
            _seen = {}
    return _seen


def note_seen(player_id: str, level: Optional[int] = None) -> None:
    """Отметить, что игрок сейчас в игре, и запомнить его уровень. `level=None` –
    уровень не менять (владелец во втором сейве: в списке показывается уровень
    его основного сейва, а не тот, которым он играл последним)."""
    seen = _load_seen()
    before = seen.get(player_id, {})
    new_level = before.get("level") if level is None else int(level)
    seen[player_id] = {"ts": time.time(), "level": new_level}
    if _dry_run():
        return
    # На диск – при смене уровня или не чаще раза в минуту (по каждому игроку отдельно).
    if before.get("level") != new_level or time.time() - _seen_saved_at.get(player_id, 0.0) > 60:
        tmp = SEEN_FILE + ".tmp"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(seen, f)
            os.replace(tmp, SEEN_FILE)
            _seen_saved_at[player_id] = time.time()
        except OSError as error:
            print(f"Не удалось сохранить {SEEN_FILE}: {error}")


def _as_float(value: object) -> float:
    try:
        return float(value or 0.0)            # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def players_overview() -> list[dict]:
    """Список игроков для владельца: имя, когда пришёл, кто пригласил, когда был
    в игре, уровень, закрыт ли доступ. Только те, кто может войти (у кого есть
    код); владелец – первым. Сбой сети – исключение."""
    _cache.pop("players", None)
    rows = _players()
    names = {p["id"]: (p.get("name") or p["id"]) for p in rows}
    names[OWNER_ID] = OWNER_LOGIN_NAME
    seen = _load_seen()
    result = []
    for p in rows:
        if not p["pin_hash"]:
            continue                        # второй сейв владельца – не игрок
        pid = p["id"]
        mark = seen.get(pid, {})
        result.append({
            "id": pid, "name": names[pid], "is_owner": pid == OWNER_ID,
            "created_ts": p["created_ts"],
            "invited_by": names.get(p.get("invited_by") or "", p.get("invited_by") or ""),
            "last_seen_ts": _as_float(mark.get("ts")),
            "level": mark.get("level"),
            "disabled": bool(p.get("disabled")),
        })
    # Второй сейв владельца («с нуля») – не игрок, а часть записи владельца.
    second_row = next((p for p in rows if p["id"] == OWNER_SECOND_SAVE_ID), None)
    second_mark = seen.get(OWNER_SECOND_SAVE_ID, {})
    if second_row is not None or second_mark:
        for r in result:
            if r["is_owner"]:
                r["second"] = {"created_ts": second_row["created_ts"] if second_row else 0.0,
                               "level": second_mark.get("level"),
                               "last_seen_ts": _as_float(second_mark.get("ts"))}
    result.sort(key=lambda r: (not r["is_owner"], r["created_ts"]))
    return result


def set_player_disabled(player_id: str, disabled: bool) -> Optional[str]:
    """Закрыть или вернуть доступ. Возвращает текст отказа или None.

    Закрытие сразу забывает устройства игрока – он выходит на следующем же
    запросе; войти снова не даёт отметка в списке игроков. Сейв не трогается.
    """
    from google_sheets_db import PlayersRepo
    try:
        player_id = normalize_player_id(player_id)
    except ValueError:
        return "Нет такого игрока."
    if player_id in (OWNER_ID, OWNER_SECOND_SAVE_ID):
        return "Владельцу доступ закрыть нельзя."
    if _dry_run():
        return "В пробном режиме доступ не меняется: запись в таблицу отключена."
    try:
        PlayersRepo().set_disabled(player_id, disabled)
    except LookupError:
        return "Нет такого игрока."
    except Exception as error:  # noqa: BLE001
        print(f"Список игроков: сбой таблицы: {error}")
        return NO_TABLE
    finally:
        _cache.pop("players", None)
    if disabled:
        # Устройства игрока забываются, но помечаются «закрыто»: на следующем
        # же запросе он увидит объяснение, а не форму входа без единого слова.
        for key, entry in _load_sessions().items():
            if entry[0] == player_id:
                _closed[key] = player_id
        drop_sessions_of(player_id)
    else:
        for key in [k for k, pid in _closed.items() if pid == player_id]:
            del _closed[key]
    return None


# Метки устройств, забытые из-за закрытия доступа (до перезапуска сервера).
_closed: dict[str, str] = {}


def known_disabled(player_id: str) -> bool:
    """Игроку закрыт доступ – по списку игроков из короткой памяти (без чтения
    таблицы: проверка стоит на каждом запросе). Ловит закрытие, сделанное с
    другого сервера или руками в таблице, – как только список здесь обновится
    (при любом входе, регистрации или открытии экрана «Игроки»)."""
    if player_id == OWNER_ID:
        return False
    hit = _cache.get("players")
    return hit is not None and any(p["id"] == player_id and p.get("disabled") for p in hit[1])


def close_session(token: Optional[str], player_id: str) -> None:
    """Забыть устройство игрока с закрытым доступом и пометить его «закрыто»."""
    if token:
        _closed[_token_hash(token)] = player_id
    drop_session(token)


def was_closed(token: Optional[str]) -> bool:
    """Это устройство только что вышло, потому что игроку закрыли доступ."""
    return bool(token) and _token_hash(token or "") in _closed


def pin_link_for(player_id: str) -> tuple[Optional[str], Optional[str]]:
    """Ссылка для нового кода игроку (выдаёт владелец из списка игроков)."""
    if _dry_run():
        return None, "В пробном режиме ссылки не выдаются: запись в таблицу отключена."
    try:
        target = normalize_player_id(player_id)
        if player_for_login(target) == OWNER_ID or target in (OWNER_ID, OWNER_SECOND_SAVE_ID):
            # Код владельца из игры не меняется: кто получил бы его сессию хоть на
            # минуту, забрал бы игру целиком. Только командой на компьютере.
            return None, "Свой код меняется командой make invite-owner на компьютере."
        _cache.pop("players", None)
        if any(p["id"] == target and p.get("disabled") for p in _players()):
            return None, "Сначала верни игроку доступ: новый код его не возвращает."
        return new_invite("pin", player_id), None
    except ValueError:
        return None, "Нет такого игрока."
    except Exception as error:  # noqa: BLE001
        print(f"Ссылка для кода: сбой таблицы: {error}")
        return None, NO_TABLE

