"""4.53.1 — игрок и «текущий игрок»: состояние хранится по игроку."""

import asyncio

import pytest

from characteristics import game
import players
from players import (
    OWNER_ID, current_player_id, normalize_player_id, require_owner_storage,
    reset_current_player, set_current_player, use_player,
)
from state import GameState


@pytest.fixture(autouse=True)
def _clean_container():
    """Чистый контейнер и владелец как текущий игрок — даже если тест упал между
    `set_current_player` и `reset_current_player`."""
    saved = dict(game._states)
    game._states.clear()
    token = players._current_player.set(OWNER_ID)
    yield
    players._current_player.reset(token)
    game._states.clear()
    game._states.update(saved)


def test_default_player_is_owner():
    import config
    assert current_player_id() == OWNER_ID == config.DEFAULT_USER_ID
    assert game.state is None


def test_game_state_is_per_player():
    """`game.state` — состояние ТЕКУЩЕГО игрока; у другого игрока оно своё."""
    mine = GameState.default_new_game()
    mine.money = 100.0
    game.state = mine
    with use_player('misha'):
        assert current_player_id() == 'misha'
        assert game.state is None                     # сейв владельца не виден
        theirs = GameState.default_new_game()
        theirs.money = 5.0
        game.state = theirs
        assert game.state is theirs
    assert current_player_id() == OWNER_ID
    assert game.state is mine and game.state.money == 100.0
    assert game.loaded_player_ids() == sorted([OWNER_ID, 'misha'])


def test_assigning_none_unloads_only_current_player():
    game.state = GameState.default_new_game()
    with use_player('misha'):
        game.state = GameState.default_new_game()
        game.state = None
        assert game.state is None
    assert game.state is not None
    assert game.loaded_player_ids() == [OWNER_ID]


def test_use_player_restores_previous_even_on_error():
    with pytest.raises(RuntimeError):
        with use_player('misha'):
            raise RuntimeError('boom')
    assert current_player_id() == OWNER_ID
    with use_player('misha'):
        with use_player('olya'):
            assert current_player_id() == 'olya'
        assert current_player_id() == 'misha'


def test_set_and_reset_current_player():
    token = set_current_player('misha')
    assert current_player_id() == 'misha'
    reset_current_player(token)
    assert current_player_id() == OWNER_ID
    with pytest.raises(ValueError):
        set_current_player('')


def test_concurrent_requests_do_not_share_current_player():
    """Два одновременных «запроса» разных игроков: у каждого свой текущий игрок
    и своё состояние, даже когда они чередуются."""
    seen: dict[str, list] = {}

    async def request(player: str, money: float) -> None:
        with use_player(player):
            state = GameState.default_new_game()
            state.money = money
            game.state = state
            await asyncio.sleep(0)                    # уступаем другому запросу
            assert current_player_id() == player
            assert game.state is state
            await asyncio.sleep(0)
            seen[player] = [current_player_id(), game.state.money]

    async def main() -> None:
        await asyncio.gather(request('misha', 1.0), request('olya', 2.0), request(OWNER_ID, 3.0))

    asyncio.run(main())
    assert seen == {'misha': ['misha', 1.0], 'olya': ['olya', 2.0], OWNER_ID: [OWNER_ID, 3.0]}
    assert current_player_id() == OWNER_ID


def test_new_thread_starts_as_owner():
    """Поток, созданный вне запроса, начинает с владельца: игрока нужно назначать
    в задаче самого запроса (см. докстринг `players`)."""
    import threading
    seen = []
    with use_player('misha'):
        worker = threading.Thread(target=lambda: seen.append(current_player_id()))
        worker.start()
        worker.join()
        assert current_player_id() == 'misha'
    assert seen == [OWNER_ID]


@pytest.mark.parametrize('raw, expected', [
    ('misha', 'misha'), (' Misha ', 'misha'), ('ОЛЯ', 'оля'), ('player_2-x', 'player_2-x'),
])
def test_normalize_player_id_accepts(raw, expected):
    assert normalize_player_id(raw) == expected


@pytest.mark.parametrize('raw', ['', ' ', 'a', 'a b', '../x', 'x' * 21, 'имя!', None, 5])
def test_normalize_player_id_rejects(raw):
    with pytest.raises(ValueError):
        normalize_player_id(raw)


def test_same_player_in_any_spelling_shares_one_state():
    state = GameState.default_new_game()
    with use_player('Misha'):
        game.state = state
    with use_player(' misha '):
        assert game.state is state
    assert game.loaded_player_ids() == ['misha']
    assert normalize_player_id(OWNER_ID) == OWNER_ID         # владелец проходит своё же правило


def test_storage_is_refused_for_non_owner(monkeypatch):
    """До хранения по игроку (4.53.2) загрузка и сохранение за другого игрока
    отказывают: иначе он получил бы сейв владельца, а сохранение затёрло бы
    сейв владельца."""
    import characteristics
    import persistence
    from web import sync as web_sync

    require_owner_storage('проверка')                        # владелец — можно
    calls = []
    monkeypatch.setattr(persistence, 'load_data_from_google_sheet_or_csv', lambda: calls.append('load') or {})
    with use_player('misha'):
        with pytest.raises(RuntimeError, match='4.53.2'):
            require_owner_storage('проверка')
        with pytest.raises(RuntimeError, match='загрузка сейва'):
            characteristics.init_game_state()
        game.state = GameState.default_new_game()
        with pytest.raises(RuntimeError, match='сохранение сейва'):
            persistence.save_characteristic()
        with pytest.raises(RuntimeError, match='перезагрузка сейва'):
            web_sync.try_reload_state()
        with pytest.raises(RuntimeError, match='steps_log'):
            characteristics.apply_steps_log_max_merge(game.state)
        # Готовое состояние (тесты, будущий «новый игрок») принять можно.
        game.state = None
        injected = GameState.default_new_game()
        assert characteristics.init_game_state(injected) is injected
    assert calls == []


def test_monkeypatch_works_with_state_property():
    """`monkeypatch.setattr(game, 'state', ...)` работает со свойством и
    возвращает прежнее значение. `unittest.mock.patch.object` — нет: он падает
    на выходе (громко), прежнее состояние при этом остаётся на месте."""
    from unittest.mock import patch
    original = GameState.default_new_game()
    fake = GameState.default_new_game()
    game.state = original
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(game, 'state', fake)
        assert game.state is fake
    assert game.state is original
    with pytest.raises(AttributeError):
        with patch.object(game, 'state', fake):
            pass


def test_history_event_belongs_to_current_player():
    import history
    assert history._build_event('x', {})['user_id'] == OWNER_ID
    with use_player('misha'):
        assert history._build_event('x', {})['user_id'] == 'misha'

