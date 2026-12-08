"""4.53.5 — вход: приглашение, имя и код, запомненное устройство, отказ без входа.

Таблица подставная: список игроков и приглашения живут в памяти теста
(`_Sheets`), сейвы — через те же подмены, что в `test_web_main.py`.
"""

import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from characteristics import game, init_game_state
from config import OWNER_SECOND_SAVE_ID
from google_sheets_db import GameStateRepo, InvitesRepo, PlayersRepo, StepsLogRepo
from players import OWNER_ID, use_player
from state import GameState
from web import auth
from web.main import app


class _Sheets:
    """Листы `players` и `invites` в памяти."""

    def __init__(self):
        self.players: list[dict] = []
        self.invites: list[dict] = []


@pytest.fixture
def sheets(monkeypatch, tmp_path):
    fake = _Sheets()

    def players_all(self):
        return [dict(p) for p in fake.players]

    def players_add(self, player_id, created_ts, pin_hash='', name=''):
        fake.players.append({'id': player_id, 'created_ts': created_ts, 'created': '',
                             'pin_hash': pin_hash, 'name': name})

    def players_set_pin(self, player_id, pin_hash, created_ts, name=''):
        for p in fake.players:
            if p['id'] == player_id:
                p['pin_hash'] = pin_hash
                if name:
                    p['name'] = name
                return
        players_add(self, player_id, created_ts, pin_hash, name)

    def invites_add(self, token_hash, kind, player_id, created_ts, expires_ts):
        fake.invites.append({'token_hash': token_hash, 'kind': kind, 'player_id': player_id,
                             'created_ts': created_ts, 'expires_ts': expires_ts, 'used_ts': 0.0})

    def invites_mark_used(self, token_hash, used_ts):
        for i in fake.invites:
            if i['token_hash'] == token_hash:
                i['used_ts'] = used_ts

    monkeypatch.setattr(PlayersRepo, 'all', players_all)
    monkeypatch.setattr(PlayersRepo, 'add', players_add)
    monkeypatch.setattr(PlayersRepo, 'set_pin', players_set_pin)
    monkeypatch.setattr(InvitesRepo, 'all', lambda self: [dict(i) for i in fake.invites])
    monkeypatch.setattr(InvitesRepo, 'add', invites_add)
    monkeypatch.setattr(InvitesRepo, 'mark_used', invites_mark_used)

    # Сейвы: у каждого листа своё содержимое в памяти; сохранение — без сети.
    saves: dict[str, dict] = {}
    monkeypatch.setattr(GameStateRepo, 'load', lambda self: dict(saves.get(self.sheet_name, {})))
    monkeypatch.setattr(GameStateRepo, 'load_meta',
                        lambda self: float(saves.get(self.sheet_name, {}).get('last_modified', 0.0)))

    def save_safe(self, state_dict, expected_last_modified):
        state_dict['last_modified'] = time.time()
        saves[self.sheet_name] = dict(state_dict)
        return "OK"

    monkeypatch.setattr(GameStateRepo, 'save_safe', save_safe)
    monkeypatch.setattr(StepsLogRepo, 'for_day', lambda self, d, user_id=None: [])
    # Локальная копия сейва владельца — во временную папку, не в рабочий state.json.
    import persistence
    monkeypatch.setattr(persistence, 'STATE_JSON_PATH', str(tmp_path / 'state.json'))

    monkeypatch.setattr(auth, 'REQUIRED', True)
    owner = GameState.default_new_game()
    owner.date_last_enter = str(datetime.now().date())
    owner.money = 1000.0
    game.state = None
    init_game_state(owner)
    fake.saves = saves
    return fake


def _join(client, token, name, pin, repeat=None):
    return client.post(f"/join/{token}", data={"name": name, "pin": pin,
                                                "pin_repeat": pin if repeat is None else repeat},
                       follow_redirects=False)


# ----- код -----

def test_pin_hash_roundtrip_and_rules(monkeypatch):
    stored = auth.hash_pin("4821")
    assert stored.startswith("scrypt$") and "4821" not in stored
    assert auth.verify_pin("4821", stored) is True
    assert auth.verify_pin("4822", stored) is False
    assert auth.verify_pin("4821", "") is False and auth.verify_pin("4821", "мусор") is False
    assert auth.verify_pin("4821", "scrypt$0$aa$bb") is False       # испорченная цена — отказ, а не падение
    assert auth.verify_pin("4821", "scrypt$16$aa$ы") is False       # кириллица в отпечатке — тоже отказ
    # Отпечаток, сделанный с другой ценой, проверяется со своей.
    monkeypatch.setattr(auth, 'SCRYPT_N', 2 ** 6)
    other = auth.hash_pin("4821")
    monkeypatch.setattr(auth, 'SCRYPT_N', 2 ** 4)
    assert other.split("$")[1] == "64" and auth.verify_pin("4821", other) is True
    assert auth.hash_pin("4821") != stored                         # соль своя у каждого отпечатка
    assert auth.pin_error("1234") is None and auth.pin_error("123456") is None
    for bad in ("123", "1234567", "12a4", "", "12 34", "1234\n", "١٢٣٤"):
        assert auth.pin_error(bad)


# ----- без входа -----

def test_without_login_nothing_of_the_game_is_served(sheets):
    with TestClient(app) as client:
        r = client.get("/", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"
        for path in ("/work", "/classic", "/reload", "/status"):
            assert client.get(path, follow_redirects=False).status_code == 303, path
        r = client.post("/web/steps", data={"steps": "5000"}, headers={"HX-Request": "true"},
                        follow_redirects=False)
        assert r.status_code == 200 and r.headers.get("HX-Redirect") == "/login" and r.text == ""
        r = client.post("/api/steps", json={"steps": 5000})
        assert r.status_code == 401 and r.json()["ok"] is False
        assert client.post("/save/new", follow_redirects=False).status_code == 303   # на вход, cookie не ставится
        assert "2walks_save" not in client.cookies
        assert game.state.steps.today == 0
        assert client.get("/healthz").status_code == 200
        page = client.get("/login")
        assert page.status_code == 200 and 'name="pin"' in page.text and "1 000" not in page.text
        assert page.headers.get("cache-control") == "no-store"


def test_made_up_session_cookie_is_not_a_login(sheets):
    with TestClient(app) as client:
        client.cookies.set(auth.SESSION_COOKIE, "made-up-token")
        assert client.get("/", follow_redirects=False).status_code == 303
        client.cookies.set("2walks_save", OWNER_SECOND_SAVE_ID)
        assert client.get("/", follow_redirects=False).status_code == 303


# ----- приглашение -----

def test_invite_registers_new_player_with_own_save(sheets):
    token = auth.new_invite()
    assert sheets.invites[0]['token_hash'] != token                # в таблице — отпечаток
    with TestClient(app) as client:
        page = client.get(f"/join/{token}")
        assert page.status_code == 200 and 'name="name"' in page.text and 'name="pin_repeat"' in page.text
        r = _join(client, token, " Misha ", "4821")
        assert r.status_code == 303 and r.headers["location"] == "/"
        assert "HttpOnly" in r.headers["set-cookie"]
        assert [p['id'] for p in sheets.players] == ['misha']
        assert sheets.players[0]['pin_hash'].startswith('scrypt$')
        assert sheets.invites[0]['used_ts'] > 0
        home = client.get("/")
        assert home.status_code == 200 and '"X-2Walks-Save": "misha"' in home.text
        assert 'save-switch' not in home.text                      # переключатель сейвов — только у владельца
        with use_player('misha'):
            assert game.state is not None and game.state.money == 0
        client.post("/web/steps", data={"steps": "3000"},
                    headers={"X-2Walks-UI": "v2", "X-2Walks-Save": "misha"})
        with use_player('misha'):
            assert game.state.steps.today == 3000
        assert game.state.steps.today == 0 and game.state.money == 1000.0      # сейв владельца не тронут
        assert client.post("/save/new", follow_redirects=False).status_code == 404
        character = client.get("/status", headers={"X-2Walks-UI": "v2:character", "X-2Walks-Save": "misha"}).text
        # Имя показывается так, как его ввели; адрес — в едином виде.
        assert "Игрок: Misha" in character and "http://testserver/play/misha</p>" in character
        assert 'action="/logout"' in character
        assert sheets.players[0]['name'] == 'Misha'


def test_invite_works_once_and_expires(sheets):
    token = auth.new_invite()
    with TestClient(app) as client:
        assert _join(client, token, "misha", "4821").status_code == 303
    with TestClient(app) as other:
        assert other.get(f"/join/{token}").status_code == 404
        r = _join(other, token, "petya", "1111")
        assert r.status_code == 404 and "недействительна" in r.text
        assert [p['id'] for p in sheets.players] == ['misha']
    old = auth.new_invite()
    sheets.invites[-1]['expires_ts'] = time.time() - 1
    with TestClient(app) as late:
        assert late.get(f"/join/{old}").status_code == 404
        assert late.get("/join/нет-такой").status_code == 404


@pytest.mark.parametrize("name,pin,repeat,expected", [
    ("misha", "12", None, "от 4 до 6 цифр"),
    ("misha", "abcd", None, "от 4 до 6 цифр"),
    ("misha", "4821", "4822", "не совпадают"),
    ("m", "4821", None, "от 2 до 20"),
    ("mi sha", "4821", None, "от 2 до 20"),
    (OWNER_ID, "4821", None, "занято"),
    (OWNER_SECOND_SAVE_ID, "4821", None, "занято"),
    ("ALLEHANDRO", "4821", None, "занято"),
    ("vasya", "4821", None, "занято"),
])
def test_invite_rejects_bad_input_and_stays_usable(sheets, name, pin, repeat, expected):
    sheets.players.append({'id': 'vasya', 'created_ts': 1.0, 'created': '', 'pin_hash': auth.hash_pin("9999")})
    token = auth.new_invite()
    with TestClient(app) as client:
        r = _join(client, token, name, pin, repeat)
        assert r.status_code == 400 and expected in r.text
        assert auth.SESSION_COOKIE not in client.cookies
        assert sheets.invites[0]['used_ts'] == 0.0
        assert 'name="pin_repeat"' in r.text and 'name="name"' in r.text      # та же форма приглашения
        assert _join(client, token, "newbie", "4821").status_code == 303     # ссылка осталась рабочей


def test_name_with_existing_save_is_taken_even_if_not_listed(sheets):
    """Игрок мог не попасть в список игроков, а сейв у него есть — имя занято."""
    sheets.saves['game_state_ghost'] = {'last_modified': 5.0}
    token = auth.new_invite()
    with TestClient(app) as client:
        r = _join(client, token, "ghost", "4821")
        assert r.status_code == 400 and "занято" in r.text


# ----- владелец -----

def test_owner_sets_pin_by_link_and_keeps_both_saves(sheets):
    token = auth.new_invite("pin", OWNER_ID)
    with TestClient(app) as client:
        page = client.get(f"/join/{token}")
        assert page.status_code == 200 and 'name="name"' not in page.text
        assert f"Игрок: <b>{auth.OWNER_LOGIN_NAME}</b>" in page.text
        r = _join(client, token, "", "246813")
        assert r.status_code == 303
        assert [p['id'] for p in sheets.players] == [OWNER_ID]
        home = client.get("/").text
        assert f'"X-2Walks-Save": "{OWNER_ID}"' in home and 'action="/save/new"' in home
        assert "1 000" in client.get("/status", headers={"X-2Walks-UI": "v2", "X-2Walks-Save": OWNER_ID}).text
        assert client.post("/save/new", follow_redirects=False).status_code == 303
        home = client.get("/").text
        assert f'"X-2Walks-Save": "{OWNER_SECOND_SAVE_ID}"' in home and 'action="/save/main"' in home
        character = client.get("/status", headers={"X-2Walks-UI": "v2:character",
                                                   "X-2Walks-Save": OWNER_SECOND_SAVE_ID}).text
        assert f"Игрок: {auth.OWNER_LOGIN_NAME}" in character      # вошёл владелец, сейв — второй
        assert f"http://testserver/play/{auth.OWNER_LOGIN_ID}</p>" in character


def test_second_save_is_not_a_login(sheets):
    """Второй сейв владельца — не отдельный вход: кода у него нет."""
    sheets.players.append({'id': OWNER_SECOND_SAVE_ID, 'created_ts': 1.0, 'created': '', 'pin_hash': ''})
    with TestClient(app) as client:
        r = client.post("/login", data={"name": OWNER_SECOND_SAVE_ID, "pin": ""}, follow_redirects=False)
        assert r.status_code == 401 and auth.BAD_LOGIN in r.text


# ----- вход по имени и коду -----

def _registered(sheets, name="misha", pin="4821"):
    sheets.players.append({'id': name, 'created_ts': 1.0, 'created': '', 'pin_hash': auth.hash_pin(pin), 'name': ''})
    auth._cache.clear()          # список игроков сервер помнит 20 секунд


def test_login_on_new_device_and_logout(sheets):
    _registered(sheets)
    with TestClient(app) as client:
        page = client.get("/play/Misha")
        assert page.status_code == 200 and 'name="name" value="misha"' in page.text and "Игрок: <b>misha</b>" in page.text
        r = client.post("/login", data={"name": "misha", "pin": "4821", "fixed": "1"}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/"
        assert client.get("/", follow_redirects=False).status_code == 200
        assert client.get("/play/misha", follow_redirects=False).status_code == 303   # устройство запомнено
        assert client.get("/login", follow_redirects=False).status_code == 303
        # Адрес другого игрока на этом устройстве — снова код, а не чужая игра.
        assert client.get(f"/play/{OWNER_ID}", follow_redirects=False).status_code == 200
        r = client.post("/logout", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"
        assert client.get("/", follow_redirects=False).status_code == 303


def test_wrong_name_and_wrong_pin_answer_the_same(sheets):
    _registered(sheets)
    with TestClient(app) as client:
        wrong_pin = client.post("/login", data={"name": "misha", "pin": "0000"}, follow_redirects=False)
        no_name = client.post("/login", data={"name": "nobody", "pin": "0000"}, follow_redirects=False)
        bad_name = client.post("/login", data={"name": "!!", "pin": "0000"}, follow_redirects=False)
        for r in (wrong_pin, no_name, bad_name):
            assert r.status_code == 401 and auth.BAD_LOGIN in r.text
            assert "set-cookie" not in r.headers
        assert client.get("/play/nobody").status_code == 200       # страница не выдаёт, есть ли имя


def test_lock_after_five_wrong_pins(sheets, monkeypatch):
    _registered(sheets)
    with TestClient(app) as client:
        for _ in range(auth.MAX_FAILS):
            assert auth.BAD_LOGIN in client.post("/login", data={"name": "misha", "pin": "0000"}).text
        r = client.post("/login", data={"name": "misha", "pin": "4821"}, follow_redirects=False)
        assert r.status_code == 401 and "Слишком много попыток" in r.text      # даже верный код ждёт
        # Другое имя не заблокировано.
        _registered(sheets, "petya", "1357")
        assert client.post("/login", data={"name": "petya", "pin": "1357"},
                           follow_redirects=False).status_code == 303
        # Пауза прошла — верный код снова входит.
        real = time.time
        monkeypatch.setattr(auth.time, 'time', lambda: real() + auth.LOCK_SEC + 1)
        client.cookies.clear()
        assert client.post("/login", data={"name": "misha", "pin": "4821"},
                           follow_redirects=False).status_code == 303


def test_login_when_table_is_unreachable(sheets, monkeypatch):
    """Таблица недоступна: войти нельзя (и это не считается неверной попыткой),
    а уже запомненное устройство продолжает играть."""
    _registered(sheets)
    with TestClient(app) as remembered:
        assert remembered.post("/login", data={"name": "misha", "pin": "4821"},
                               follow_redirects=False).status_code == 303
        monkeypatch.setattr(PlayersRepo, 'all', lambda self: (_ for _ in ()).throw(RuntimeError("нет сети")))
        auth._cache.clear()
        with TestClient(app) as fresh:
            for _ in range(auth.MAX_FAILS + 1):
                r = fresh.post("/login", data={"name": "misha", "pin": "4821"}, follow_redirects=False)
                assert r.status_code == 401 and "Нет связи" in r.text
        assert auth.locked_seconds("misha") == 0
        assert remembered.get("/status", headers={"X-2Walks-UI": "v2", "X-2Walks-Save": "misha"}).status_code == 200


def test_new_pin_link_signs_out_old_devices(sheets):
    _registered(sheets)
    with TestClient(app) as old_device:
        old_device.post("/login", data={"name": "misha", "pin": "4821"})
        assert old_device.get("/", follow_redirects=False).status_code == 200
        token = auth.new_invite("pin", "Misha")
        with TestClient(app) as new_device:
            assert _join(new_device, token, "", "7777").status_code == 303
            assert new_device.get("/", follow_redirects=False).status_code == 200
        assert old_device.get("/", follow_redirects=False).status_code == 303
        with TestClient(app) as third:
            assert third.post("/login", data={"name": "misha", "pin": "4821"},
                              follow_redirects=False).status_code == 401
            assert third.post("/login", data={"name": "misha", "pin": "7777"},
                              follow_redirects=False).status_code == 303


def test_devices_survive_server_restart(sheets):
    """Запомненные устройства лежат в файле: перезапуск сервера их не сбрасывает."""
    _registered(sheets)
    with TestClient(app) as client:
        client.post("/login", data={"name": "misha", "pin": "4821"})
        auth._sessions = None                                      # «перезапуск»: память пуста, файл остался
        assert client.get("/", follow_redirects=False).status_code == 200
        import json
        with open(auth.SESSIONS_FILE, encoding="utf-8") as f:
            stored = json.load(f)
        assert [entry[0] for entry in stored.values()] == ["misha"]
        assert client.cookies[auth.SESSION_COOKIE] not in stored   # в файле — отпечаток метки


def test_two_players_do_not_see_each_other(sheets):
    _registered(sheets, "misha", "4821")
    _registered(sheets, "petya", "1357")
    with TestClient(app) as a, TestClient(app) as b:
        a.post("/login", data={"name": "misha", "pin": "4821"})
        b.post("/login", data={"name": "petya", "pin": "1357"})
        a.post("/web/steps", data={"steps": "7000"}, headers={"X-2Walks-UI": "v2", "X-2Walks-Save": "misha"})
        b.post("/web/steps", data={"steps": "2000"}, headers={"X-2Walks-UI": "v2", "X-2Walks-Save": "petya"})
        with use_player("misha"):
            assert game.state.steps.today == 7000
        with use_player("petya"):
            assert game.state.steps.today == 2000
        assert game.state.steps.today == 0
        # Страница одного игрока с запомненным устройством другого — не действует.
        r = b.post("/web/steps", data={"steps": "9000"}, headers={"X-2Walks-UI": "v2", "X-2Walks-Save": "misha"})
        assert r.headers.get("HX-Refresh") == "true"
        with use_player("misha"):
            assert game.state.steps.today == 7000


def test_switch_off_restores_old_behaviour(sheets, monkeypatch):
    """Аварийный выключатель: без входа сервер снова играет за владельца."""
    monkeypatch.setattr(auth, 'REQUIRED', False)
    with TestClient(app) as client:
        assert client.get("/", follow_redirects=False).status_code == 200
        assert client.get("/login", follow_redirects=False).status_code == 303
        character = client.get("/status", headers={"X-2Walks-UI": "v2:character"}).text
        assert 'action="/logout"' not in character


# ----- находки ревью 08.12.2026 -----

def test_logged_in_friend_cannot_reach_owner_second_save_by_cookie(sheets):
    """Cookie выбора сейва действует только у владельца: вошедший друг,
    подставивший её руками, остаётся в своём сейве."""
    _registered(sheets)
    with TestClient(app) as client:
        client.post("/login", data={"name": "misha", "pin": "4821"})
        client.cookies.set("2walks_save", OWNER_SECOND_SAVE_ID)
        assert '"X-2Walks-Save": "misha"' in client.get("/").text
        client.post("/web/steps", data={"steps": "3000"}, headers={"X-2Walks-UI": "v2", "X-2Walks-Save": "misha"})
        with use_player("misha"):
            assert game.state.steps.today == 3000
        with use_player(OWNER_SECOND_SAVE_ID):
            assert game.state is None


def test_cyrillic_name_plays_normally(sheets):
    """Имя кириллицей: заголовок страницы — латиницей (иначе браузер не
    отправит ни одного запроса), действия попадают в сейв игрока."""
    token = auth.new_invite()
    with TestClient(app) as client:
        assert _join(client, token, "Миша", "4821").status_code == 303
        assert [(p['id'], p['name']) for p in sheets.players] == [('миша', 'Миша')]
        home = client.get("/").text
        assert '"X-2Walks-Save": "%D0%BC%D0%B8%D1%88%D0%B0"' in home
        r = client.post("/web/steps", data={"steps": "3000"},
                        headers={"X-2Walks-UI": "v2", "X-2Walks-Save": "%D0%BC%D0%B8%D1%88%D0%B0"})
        assert r.status_code == 200 and r.headers.get("HX-Refresh") is None
        with use_player("миша"):
            assert game.state.steps.today == 3000
        assert client.get("/play/%D0%9C%D0%B8%D1%88%D0%B0", follow_redirects=False).status_code == 303


def test_new_pin_link_only_for_real_login(sheets):
    """Ссылка для нового кода — только владельцу или игроку с кодом: опечатка
    не заводит нового игрока, второй сейв не становится отдельным входом."""
    _registered(sheets)
    with pytest.raises(ValueError):
        auth.new_invite("pin", OWNER_SECOND_SAVE_ID)
    with pytest.raises(ValueError):
        auth.new_invite("pin", "mihsa")
    with pytest.raises(ValueError):
        auth.new_invite("pin", "")
    assert sheets.invites == []
    assert auth.new_invite("pin", "misha") and auth.new_invite("pin", OWNER_ID)
    assert auth.new_invite("pin", auth.OWNER_LOGIN_NAME)           # и по имени для входа
    assert [i['player_id'] for i in sheets.invites] == ['misha', OWNER_ID, OWNER_ID]
    del sheets.invites[:]
    # Строка, подложенная в таблицу руками, тоже не срабатывает.
    sheets.invites.append({'token_hash': auth._token_hash("x" * 32), 'kind': 'pin', 'player_id': OWNER_SECOND_SAVE_ID,
                           'created_ts': 1.0, 'expires_ts': time.time() + 100, 'used_ts': 0.0})
    auth._cache.clear()
    with TestClient(app) as client:
        r = _join(client, "x" * 32, "", "4821")
        assert r.status_code == 404
        assert all(p['id'] != OWNER_SECOND_SAVE_ID for p in sheets.players)


def test_link_is_spent_before_the_code_is_written(sheets, monkeypatch):
    """Ссылка гасится до записи кода. Не удалось погасить — ничего не меняется и
    ссылка остаётся рабочей; погасили, а код не записался — ссылка уже мертва."""
    token = auth.new_invite()
    real_mark = InvitesRepo.mark_used
    monkeypatch.setattr(InvitesRepo, 'mark_used', lambda self, *a: (_ for _ in ()).throw(RuntimeError("нет сети")))
    with TestClient(app) as client:
        r = _join(client, token, "misha", "4821")
        assert r.status_code == 503 and "Нет связи" in r.text
        assert sheets.players == [] and auth.SESSION_COOKIE not in client.cookies
        monkeypatch.setattr(InvitesRepo, 'mark_used', real_mark)
        monkeypatch.setattr(PlayersRepo, 'set_pin', lambda self, *a: (_ for _ in ()).throw(RuntimeError("нет сети")))
        r = _join(client, token, "misha", "4821")
        assert r.status_code == 503 and "Попроси новую ссылку" in r.text
        assert sheets.invites[0]['used_ts'] > 0 and auth.SESSION_COOKIE not in client.cookies
        assert client.get(f"/join/{token}").status_code == 404


def test_join_page_when_table_is_unreachable(sheets, monkeypatch):
    token = auth.new_invite()
    auth._cache.clear()
    monkeypatch.setattr(InvitesRepo, 'all', lambda self: (_ for _ in ()).throw(RuntimeError("нет сети")))
    with TestClient(app) as client:
        r = client.get(f"/join/{token}")
        assert r.status_code == 503 and "Нет связи" in r.text
        r = _join(client, token, "misha", "4821")
        assert r.status_code == 503 and sheets.players == []


def test_lock_cannot_be_flushed_and_has_a_daily_cap(sheets, monkeypatch):
    """Паузу нельзя снять тысячей попыток с выдуманными именами; за сутки —
    не больше MAX_FAILS_PER_DAY неверных кодов на имя."""
    _registered(sheets)
    with TestClient(app) as client:
        for _ in range(auth.MAX_FAILS):
            client.post("/login", data={"name": "misha", "pin": "0000"})
        for n in range(1100):
            auth._note_fail(f"junk{n}")
        assert auth.locked_seconds("misha") > 0
        r = client.post("/login", data={"name": "misha", "pin": "4821"}, follow_redirects=False)
        assert r.status_code == 401 and "Слишком много попыток" in r.text
    # Суточный потолок: попытки, растянутые во времени мимо 15-минутной паузы.
    auth._fails.clear()
    now = time.time()
    auth._fails["misha"] = [now - 3600 * 20 + i * 1800 for i in range(auth.MAX_FAILS_PER_DAY)]
    wait = auth.locked_seconds("misha")
    assert wait > 3600
    assert "ч." in auth.login("misha", "4821")[1]
    assert auth.locked_seconds("nobody") == 0 and "nobody" not in auth._fails     # запрос не заводит запись


def test_unknown_name_costs_the_same_check(sheets, monkeypatch):
    """Для несуществующего имени проверка кода тоже выполняется — по времени
    ответа нельзя узнать, какие имена есть."""
    _registered(sheets)
    calls = []
    real = auth.verify_pin
    monkeypatch.setattr(auth, 'verify_pin', lambda pin, stored: calls.append(stored) or real(pin, stored))
    assert auth.login("nobody", "0000") == (None, auth.BAD_LOGIN)
    assert auth.login("misha", "0000") == (None, auth.BAD_LOGIN)
    assert len(calls) == 2 and all(c.startswith("scrypt$") for c in calls)


def test_table_is_not_read_on_every_anonymous_request(sheets, monkeypatch):
    """Посторонний не может каждым запросом заставлять сервер читать таблицу:
    списки держатся в памяти, а строка, не похожая на ссылку, до таблицы не доходит."""
    reads = {"players": 0, "invites": 0}
    real_players, real_invites = PlayersRepo.all, InvitesRepo.all
    monkeypatch.setattr(PlayersRepo, 'all', lambda self: reads.__setitem__("players", reads["players"] + 1) or real_players(self))
    monkeypatch.setattr(InvitesRepo, 'all', lambda self: reads.__setitem__("invites", reads["invites"] + 1) or real_invites(self))
    with TestClient(app) as client:
        for n in range(10):
            client.post("/login", data={"name": f"junk{n}", "pin": "0000"})
            client.get(f"/join/{'a' * 30}{n}")
            client.get("/join/x")
            client.get("/join/%D1%8B%D1%8B%D1%8B%D1%8B%D1%8B%D1%8B%D1%8B%D1%8B%D1%8B%D1%8B%D1%8B%D1%8B%D1%8B%D1%8B%D1%8B%D1%8B")
    assert reads == {"players": 1, "invites": 1}


def test_remembered_device_expires_on_server_and_relogin_replaces_it(sheets):
    _registered(sheets)
    with TestClient(app) as client:
        client.post("/login", data={"name": "misha", "pin": "4821"})
        first = client.cookies[auth.SESSION_COOKIE]
        client.post("/login", data={"name": "misha", "pin": "4821"})
        second = client.cookies[auth.SESSION_COOKIE]
        assert first != second and auth.player_for_token(first) is None       # прежняя метка забыта
        assert len(auth._load_sessions()) == 1
        key = auth._token_hash(second)
        auth._sessions[key] = ("misha", time.time() - auth.SESSION_MAX_AGE - 10)
        assert client.get("/", follow_redirects=False).status_code == 303
        assert auth._load_sessions() == {}


def test_broken_sessions_file_does_not_break_requests(sheets):
    import json
    with open(auth.SESSIONS_FILE, "w", encoding="utf-8") as f:
        json.dump({"a": ["bad name!", 1.0], "b": "misha", "c": ["misha", "когда-то"], "d": ["misha", time.time()]}, f)
    auth._sessions = None
    assert list(auth._load_sessions()) == ["d"]
    with open(auth.SESSIONS_FILE, "w", encoding="utf-8") as f:
        f.write("не json")
    auth._sessions = None
    assert auth._load_sessions() == {}
    with TestClient(app) as client:
        assert client.get("/", follow_redirects=False).status_code == 303


def test_sessions_file_is_private_and_not_written_in_dry_run(sheets, monkeypatch):
    import os
    import settings
    import stat
    auth.create_session("misha")
    assert stat.S_IMODE(os.stat(auth.SESSIONS_FILE).st_mode) == 0o600
    os.remove(auth.SESSIONS_FILE)
    monkeypatch.setattr(settings, 'dry_run', True)
    token = auth.create_session("misha")
    assert not os.path.exists(auth.SESSIONS_FILE) and auth.player_for_token(token) == "misha"


def test_session_cookie_is_secure_only_under_https(sheets):
    _registered(sheets)
    with TestClient(app) as client:
        plain = client.post("/login", data={"name": "misha", "pin": "4821"}, follow_redirects=False)
        assert "Secure" not in plain.headers["set-cookie"]
        https = client.post("/login", data={"name": "misha", "pin": "4821"},
                            headers={"X-Forwarded-Proto": "https"}, follow_redirects=False)
        assert "Secure" in https.headers["set-cookie"]


def test_login_form_posted_from_another_site_is_rejected(sheets):
    _registered(sheets)
    with TestClient(app) as client:
        r = client.post("/login", data={"name": "misha", "pin": "4821"},
                        headers={"Sec-Fetch-Site": "cross-site"}, follow_redirects=False)
        assert r.status_code == 403 and "set-cookie" not in r.headers
        ok = client.post("/login", data={"name": "misha", "pin": "4821"},
                         headers={"Sec-Fetch-Site": "same-origin"}, follow_redirects=False)
        assert ok.status_code == 303


@pytest.mark.parametrize("path", ["/play/../reload", "/play/misha/extra", "/join/a/b", "/play/", "/join/",
                                  "/statistics", "/static", "/healthz/x", "/play/.."])
def test_gate_is_not_opened_by_lookalike_paths(sheets, path):
    """Без входа открыты только сами страницы входа: адрес, похожий на них, игру не отдаёт."""
    with TestClient(app) as client:
        r = client.get(path, follow_redirects=False)
        assert r.status_code in (303, 404)
        if r.status_code == 303:
            assert r.headers["location"] == "/login"


def test_every_game_route_is_behind_login(sheets):
    """Перебор всех адресов сервера: без входа ни один игровой не отвечает игрой."""
    from fastapi.routing import APIRoute
    open_paths = {"/healthz", "/login", "/logout", "/join/{token}", "/play/{name}"}
    with TestClient(app) as client:
        checked = 0
        for route in app.routes:
            if not isinstance(route, APIRoute) or route.path in open_paths:
                continue
            path = route.path.replace("{slot}", "new").replace("{screen}", "work")
            assert "{" not in path, route.path
            for method in route.methods - {"HEAD", "OPTIONS"}:
                r = client.request(method, path, follow_redirects=False)
                assert r.status_code in (303, 401), (method, path, r.status_code)
                checked += 1
        assert checked > 70
    assert game.state.steps.today == 0 and not game.state.work.active


# ----- имя владельца для входа -----

def test_owner_logs_in_under_login_name_not_internal_id(sheets):
    """Владелец входит под именем для входа (любым регистром); внутреннее
    обозначение его сейва именем для входа не служит."""
    sheets.players.append({'id': OWNER_ID, 'created_ts': 1.0, 'created': '',
                           'pin_hash': auth.hash_pin("246813"), 'name': ''})
    auth._cache.clear()
    assert auth.OWNER_LOGIN_ID != OWNER_ID
    with TestClient(app) as client:
        for wrong in (OWNER_ID, OWNER_SECOND_SAVE_ID):
            r = client.post("/login", data={"name": wrong, "pin": "246813"}, follow_redirects=False)
            assert r.status_code == 401 and auth.BAD_LOGIN in r.text
        # По личному адресу владельца — форма кода; по внутреннему обозначению — такая же, но войти не даст.
        page = client.get(f"/play/{auth.OWNER_LOGIN_NAME}")
        assert page.status_code == 200 and f'value="{auth.OWNER_LOGIN_ID}"' in page.text
        r = client.post("/login", data={"name": auth.OWNER_LOGIN_NAME.upper(), "pin": "246813", "fixed": "1"},
                        follow_redirects=False)
        assert r.status_code == 303
        home = client.get("/").text
        assert f'"X-2Walks-Save": "{OWNER_ID}"' in home and "1 000" in client.get(
            "/status", headers={"X-2Walks-UI": "v2", "X-2Walks-Save": OWNER_ID}).text
        assert client.get(f"/play/{auth.OWNER_LOGIN_ID}", follow_redirects=False).status_code == 303
        assert client.get(f"/play/{OWNER_ID}", follow_redirects=False).status_code == 200
        character = client.get("/status", headers={"X-2Walks-UI": "v2:character", "X-2Walks-Save": OWNER_ID}).text
        assert f"Игрок: {auth.OWNER_LOGIN_NAME}" in character


def test_friend_name_is_shown_as_typed_on_a_new_device(sheets):
    """Имя «как введено» берётся из списка игроков и при входе с нового устройства."""
    sheets.players.append({'id': 'misha', 'created_ts': 1.0, 'created': '',
                           'pin_hash': auth.hash_pin("4821"), 'name': 'MiSha'})
    auth._cache.clear()
    with TestClient(app) as client:
        client.post("/login", data={"name": "misha", "pin": "4821"})
        auth._cache.clear()                                        # имя запомнено вместе с устройством
        character = client.get("/status", headers={"X-2Walks-UI": "v2:character", "X-2Walks-Save": "misha"}).text
        assert "Игрок: MiSha" in character and "http://testserver/play/misha</p>" in character


def test_old_sessions_file_format_is_still_read(sheets):
    """Файл устройств, записанный до появления имени для показа, читается."""
    import json
    with open(auth.SESSIONS_FILE, "w", encoding="utf-8") as f:
        json.dump({"k": ["misha", time.time()]}, f)
    auth._sessions = None
    assert auth._load_sessions()["k"][0] == "misha" and auth._load_sessions()["k"][2] == ""

