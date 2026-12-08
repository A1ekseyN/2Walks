"""4.53.2 — хранилище игрока: сейв, шаги, история и файлы разделены по игрокам."""

import json
import os

import pytest

import characteristics
import history
import persistence
import storage
from characteristics import game
from google_sheets_db import GameStateRepo, HistoryLogRepo, StepsLogRepo
from players import OWNER_ID, use_player
from state import GameState


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    """Свой каталог (локальные файлы) и чистый контейнер состояний."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(storage, 'PLAYERS_DIR', 'players')      # относительная — внутри tmp_path
    saved = dict(game._states)
    game._states.clear()
    yield
    game._states.clear()
    game._states.update(saved)


def test_state_sheet_name_per_player():
    assert storage.state_sheet_name() == 'game_state'                 # владелец — прежний лист
    assert storage.state_sheet_name(OWNER_ID) == 'game_state'
    assert storage.state_sheet_name('misha') == 'game_state_misha'
    assert storage.state_sheet_name(' Misha ') == 'game_state_misha'  # имя приводится к единому виду
    with pytest.raises(ValueError):
        storage.state_sheet_name('')
    assert storage.state_repo().may_be_missing is False               # лист владельца обязан быть
    with use_player('misha'):
        assert storage.state_sheet_name() == 'game_state_misha'
        assert storage.state_repo().sheet_name == 'game_state_misha'
        assert storage.state_repo().may_be_missing is True            # у нового игрока листа может не быть
    assert storage.state_repo().sheet_name == 'game_state'


def test_local_path_per_player():
    assert storage.local_path('state.json') == 'state.json'           # владелец — прежние места
    with use_player('misha'):
        assert storage.local_path('state.json') == os.path.join('players', 'misha', 'state.json')
        assert not os.path.exists('players')                          # чтение папку не создаёт
        assert storage.local_path('history.jsonl', create_dir=True) == os.path.join('players', 'misha', 'history.jsonl')
        assert os.path.isdir(os.path.join('players', 'misha'))


def test_steps_are_written_and_read_for_current_player(monkeypatch):
    calls = []
    monkeypatch.setattr(StepsLogRepo, 'append', lambda self, **kw: calls.append(('append', kw)))
    monkeypatch.setattr(StepsLogRepo, 'for_day', lambda self, date_str, **kw: calls.append(('for_day', date_str, kw)) or [])
    storage.append_steps(ts=1.0, steps=500, source='web')
    storage.steps_for_day('2026-12-08')
    with use_player('misha'):
        storage.append_steps(ts=2.0, steps=700, source='web')
        storage.steps_for_day('2026-12-08')
    assert calls == [
        ('append', {'ts': 1.0, 'steps': 500, 'source': 'web'}),                      # владелец — как раньше
        ('for_day', '2026-12-08', {}),
        ('append', {'ts': 2.0, 'steps': 700, 'source': 'web', 'user_id': 'misha'}),
        ('for_day', '2026-12-08', {'user_id': 'misha'}),
    ]


def test_history_since_returns_only_current_players_events(monkeypatch):
    events = [
        {'ts': 1.0, 'user_id': OWNER_ID, 'event_type': 'work_done'},
        {'ts': 2.0, 'user_id': 'misha', 'event_type': 'drop'},
        {'ts': 3.0, 'event_type': 'legacy_without_player'},
    ]
    monkeypatch.setattr(HistoryLogRepo, 'since', lambda self, since_ts: list(events))
    # Событие без пометки игрока — только владельца: до 0.2.9m игрок был один.
    assert [e['ts'] for e in storage.history_since(0)] == [1.0, 3.0]
    assert storage.history_since_with_total(0)[1] == 3
    with use_player('misha'):
        assert [e['ts'] for e in storage.history_since(0)] == [2.0]
        assert storage.history_since_with_total(0)[1] == 3


def test_history_file_is_per_player(monkeypatch):
    """Событие пишется в файл своего игрока; файл владельца на прежнем месте."""
    monkeypatch.setattr(HistoryLogRepo, 'append', lambda self, event: None)
    monkeypatch.setattr(history, 'HISTORY_FILE', 'history.jsonl')
    history._write_local(history._build_event('work_done', {'hours': 1}))
    with use_player('misha'):
        history._write_local(history._build_event('drop', {}))
    mine = [json.loads(line) for line in open('history.jsonl', encoding='utf-8')]
    theirs = [json.loads(line) for line in open(os.path.join('players', 'misha', 'history.jsonl'), encoding='utf-8')]
    assert [(e['type'], e['user_id']) for e in mine] == [('work_done', OWNER_ID)]
    assert [(e['type'], e['user_id']) for e in theirs] == [('drop', 'misha')]


def test_two_players_load_and_save_their_own_saves(monkeypatch):
    """Сквозной сценарий: у владельца и у второго игрока свои листы и свои файлы;
    сохранение одного не трогает сейв другого."""
    sheets: dict[str, dict] = {}

    owner = GameState.default_new_game()
    owner.money = 1000.0
    owner.date_last_enter = __import__('datetime').date.today().isoformat()
    owner.timestamp_last_enter = 0.0
    owner.triumphs['__synth_done__'] = {'done': True}
    sheets['game_state'] = owner.to_dict()

    monkeypatch.setattr(GameStateRepo, 'load', lambda self: dict(sheets.get(self.sheet_name, {})))
    monkeypatch.setattr(GameStateRepo, 'load_meta',
                        lambda self: float(sheets.get(self.sheet_name, {}).get('last_modified', 0.0) or 0.0))

    def fake_save(self, state_dict):
        sheets[self.sheet_name] = json.loads(json.dumps(state_dict, default=str))

    monkeypatch.setattr(GameStateRepo, 'save', fake_save)
    monkeypatch.setattr(persistence, 'STATE_JSON_PATH', 'state.json')

    mine = characteristics.init_game_state()
    assert mine.money == 1000.0

    with use_player('misha'):
        # У второго игрока листа и файла нет — начинает с чистого сейва, не с чужого.
        theirs = characteristics.init_game_state()
        assert theirs is not mine and theirs.money != 1000.0
        theirs.money = 5.0
        assert persistence.save_characteristic() == "OK"

    assert set(sheets) == {'game_state', 'game_state_misha'}
    assert sheets['game_state_misha']['money'] == 5.0
    assert sheets['game_state']['money'] == 1000.0                     # сейв владельца не тронут
    assert os.path.exists(os.path.join('players', 'misha', 'state.json'))
    assert not os.path.exists('state.json')                            # владелец ещё не сохранялся

    mine.money = 1200.0
    assert persistence.save_characteristic() == "OK"
    assert sheets['game_state']['money'] == 1200.0
    assert sheets['game_state_misha']['money'] == 5.0
    assert json.load(open('state.json', encoding='utf-8'))['money'] == 1200.0
    assert json.load(open(os.path.join('players', 'misha', 'state.json'), encoding='utf-8'))['money'] == 5.0
    assert game.loaded_player_ids() == sorted([OWNER_ID, 'misha'])


def test_local_fallback_reads_only_own_file(monkeypatch):
    """Без связи с таблицей игрок читает СВОЙ локальный файл; старый CSV-сейв
    владельца второму игроку не достаётся."""
    monkeypatch.setattr(persistence, 'STATE_JSON_PATH', 'state.json')
    monkeypatch.setattr(persistence, 'CHARACTERISTIC_CSV_PATH', 'characteristic.csv')
    with open('state.json', 'w', encoding='utf-8') as f:
        json.dump({'money': 1000.0}, f)
    with open('characteristic.csv', 'w', encoding='utf-8') as f:
        f.write('money\n777\n')
    assert persistence._load_local_fallback()['money'] == 1000.0
    with use_player('misha'):
        assert persistence._load_local_fallback() == {}
        os.makedirs(os.path.join('players', 'misha'))
        with open(os.path.join('players', 'misha', 'state.json'), 'w', encoding='utf-8') as f:
            json.dump({'money': 5.0}, f)
        assert persistence._load_local_fallback()['money'] == 5.0


# ----- Потребители хранилища: за второго игрока они берут ЕГО данные (ревью) -----

def _steps_by_player(monkeypatch):
    rows = {OWNER_ID: [{'ts': 1.0, 'steps': 12000}], 'misha': [{'ts': 2.0, 'steps': 3000}]}
    monkeypatch.setattr(StepsLogRepo, 'for_day',
                        lambda self, date_str, user_id=OWNER_ID: list(rows.get(user_id, [])))


def test_steps_merge_uses_current_players_rows(monkeypatch):
    """Сверка шагов с журналом берёт строки ТЕКУЩЕГО игрока: шаги владельца
    (12 000) не попадают второму игроку — из-за max-семантики это было бы
    навсегда."""
    import functions
    _steps_by_player(monkeypatch)
    today = __import__('datetime').date.today().isoformat()
    mine, theirs = GameState.default_new_game(), GameState.default_new_game()
    mine.date_last_enter = theirs.date_last_enter = today
    characteristics.apply_steps_log_max_merge(mine)
    assert mine.steps.today == 12000
    with use_player('misha'):
        characteristics.apply_steps_log_max_merge(theirs)
        assert theirs.steps.today == 3000
        other = GameState.default_new_game()
        functions._max_merge_today_from_log(other, today)
        assert other.steps.today == 3000


def test_sheets_backfill_counts_only_current_players_events(monkeypatch):
    """Пересчёт достижений по истории из таблицы считает только свои события;
    у нового игрока без событий это «добавить нечего», а не «таблица недоступна»."""
    import triumphs
    owner_events = [{'ts': float(i), 'user_id': OWNER_ID, 'type': 'work_done',
                     'payload': {'hours': 8, 'vacancy': 'watchman'}} for i in range(1, 6)]
    monkeypatch.setattr(HistoryLogRepo, 'since', lambda self, since_ts: list(owner_events))
    seen = []
    monkeypatch.setattr(triumphs, '_replay_events_into_counters',
                        lambda state, events: seen.append([e['user_id'] for e in events]) or {'x': 1})
    assert triumphs.backfill_from_sheets_history(GameState.default_new_game()) == {'x': 1}
    with use_player('misha'):
        assert triumphs.backfill_from_sheets_history(GameState.default_new_game()) == {}
    assert seen == [[OWNER_ID] * 5]
    monkeypatch.setattr(HistoryLogRepo, 'since', lambda self, since_ts: [])
    assert triumphs.backfill_from_sheets_history(GameState.default_new_game()) is None   # не прочитали


def test_local_history_readers_ignore_other_players_file(monkeypatch):
    """Локальный файл истории владельца не читается за второго игрока: рекорд
    смены и пересчёт достижений берутся из своего файла."""
    import triumphs_menu
    monkeypatch.setattr('config.HISTORY_FILE', 'history.jsonl')
    monkeypatch.setattr(triumphs_menu, 'HISTORY_FILE', 'history.jsonl')
    with open('history.jsonl', 'w', encoding='utf-8') as f:
        f.write(json.dumps({'type': 'work_done', 'payload': {'hours': 100}}) + '\n')
    mine = GameState.default_new_game()
    characteristics._backfill_longest_shift_from_history(mine)
    assert mine.work.longest_shift_hours == 100
    assert triumphs_menu._history_file() == 'history.jsonl'
    with use_player('misha'):
        theirs = GameState.default_new_game()
        characteristics._backfill_longest_shift_from_history(theirs)
        assert theirs.work.longest_shift_hours == 0
        assert triumphs_menu._history_file() == os.path.join('players', 'misha', 'history.jsonl')


def test_force_save_writes_to_current_players_sheet(monkeypatch):
    """CLI: «Force» при конфликте перезаписывает лист ТЕКУЩЕГО игрока, не владельца."""
    used = []
    monkeypatch.setattr(GameStateRepo, 'load', lambda self: used.append(('load', self.sheet_name)) or {'money': 1})
    monkeypatch.setattr(GameStateRepo, 'save_safe',
                        lambda self, state_dict, expected_last_modified: used.append(('save', self.sheet_name, expected_last_modified)) or "OK")
    answers = iter(['f', 'yes'])
    monkeypatch.setattr('builtins.input', lambda *a: next(answers))
    with use_player('misha'):
        game.state = GameState.default_new_game()
        game.state.take_snapshot()
        assert persistence.handle_stale_prompt() == 'force'
    assert ('save', 'game_state_misha', None) in used
    assert all(name == 'game_state_misha' for _, name, *_ in used)


def test_failed_local_copy_does_not_fail_the_save(monkeypatch):
    """Папку игрока не создать — сохранение в таблицу всё равно считается
    выполненным (раньше ошибка локальной копии роняла уже записанный сейв)."""
    monkeypatch.setattr(GameStateRepo, 'load_meta', lambda self: 0.0)
    saved = []
    monkeypatch.setattr(GameStateRepo, 'save', lambda self, d: saved.append(self.sheet_name))
    monkeypatch.setattr(os, 'makedirs', lambda *a, **k: (_ for _ in ()).throw(NotADirectoryError('players')))
    with use_player('misha'):
        game.state = GameState.default_new_game()
        assert persistence.save_characteristic() == "OK"
    assert saved == ['game_state_misha']

