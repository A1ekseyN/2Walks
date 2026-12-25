"""Симулятор игры (4.71). Он держит свой ход времени, а цены и бонусы берёт из
кода игры – тесты сверяют то, что он считает сам, с настоящей игрой, и
проверяют, что он ничего не пишет и даёт повторяемый результат."""

from datetime import datetime

import pytest

import simulator as sm


def _sim(player=2, strategy='walk_save', seed=0, days=30):
    st = next(s for s in sm.STRATEGIES if s.key == strategy)
    return sm.Sim(sm.PLAYERS[player], st, seed=seed, max_days=days)


def _trained(sim):
    """Состояние с прокачкой и скидками – чтобы сверка цен была не на нулях."""
    g = sim.state.gym
    g.stamina, g.energy_max_skill, g.speed_skill = 7, 5, 12
    g.move_optimization_gym, g.energy_optimization_gym, g.money_saving = 9, 6, 11
    g.move_optimization_adventure, g.energy_optimization_adventure = 13, 8
    g.move_optimization_work, g.energy_optimization_work, g.earnings_boost = 4, 3, 10
    sim.state.char_level.skill_speed = 2
    sim.state.steps.today = 12000
    sim.state.energy = 200
    sim.state.money = 5000.0
    sim._recount_steps()
    return sim


def test_skill_prices_match_the_game_screen():
    """Цена и длительность тренировки – те же, что показывает экран «Спортзал»."""
    from gym import _apply_speed_bonus
    from skill_training_data import skill_training_table
    from web.main import _build_gym_skills
    sim = _trained(_sim())
    shown = {s['key']: s for s in _build_gym_skills(sim.state)}
    assert len(shown) >= 20
    for key, row in shown.items():
        cost = sim.skill_cost(key)
        assert cost is not None and row['cost'] is not None, key
        assert (cost['steps'], cost['energy'], cost['money']) == \
               (row['cost']['steps'], row['cost']['energy'], row['cost']['money']), key
        # Длительность – как у игры: секунды от целых минут таблицы, с бонусом скорости.
        raw = skill_training_table[getattr(sim.state.gym, key) + 1]
        assert cost['minutes'] * 60 == pytest.approx(_apply_speed_bonus(round(raw['time']) * 60, sim.state)), key
        assert 0 < cost['minutes'] < raw['time']                     # бонус скорости 14% действует
    setattr(sim.state.gym, 'stamina', 30)
    assert sim.skill_cost('stamina') is None                         # потолок навыка


def test_walk_prices_and_chain_match_the_game_screen():
    """Цена прогулки, её длительность и «открыта / закрыта» – как на экране «Приключение»."""
    from web.main import _build_adventure_view
    sim = _trained(_sim())
    sim.state.adventure.counters.update({'walk_easy': 3})
    shown = {a['name']: a for a in _build_adventure_view(sim.state)['adventures']}
    for name in sm.WALKS:
        cost = sim.walk_cost(name)
        assert (cost['steps'], cost['energy'], cost['minutes']) == \
               (shown[name]['cost_steps'], shown[name]['cost_energy'], shown[name]['cost_time_min']), name
    assert sim.next_walk() == 'walk_normal' and shown['walk_normal']['locked'] is False
    assert shown['walk_hard']['locked'] is True
    sim.state.adventure.counters['walk_normal'] = 1                  # с 0.3.0k – с первого прохождения
    assert sim.next_walk() == 'walk_hard'
    for name in sm.WALKS:
        sim.state.adventure.counters[name] = 3
    assert sim.next_walk() is None


def test_available_steps_match_the_game():
    """Доступные шаги – по формуле игры (пройдено − потрачено + бонусы)."""
    import functions
    sim = _trained(_sim())
    sim.state.steps.used = 2500
    sim.state.char_level.skill_stamina = 3
    sim.state.steps.daily_bonus = 4
    sim._recount_steps()
    mine = sim.state.steps.can_use
    sim.state.date_last_enter = str(datetime.now().date())           # тот же день – игра только пересчитывает
    assert functions.save_game_date_last_enter(sim.state) == mine
    assert mine > 12000 - 2500                                       # бонусы действительно учтены


def test_shift_costs_and_payout_match_the_game():
    """Смена: шаги и энергия – как у игры; выплата – ставка с надбавкой × часы."""
    from bonus import apply_earnings_boost
    from work import split_work_hours, work_energy_cost
    from work import Work, max_work_hours
    sim = _trained(_sim())
    s = sim.state
    reqs = Work(s).work_requirements
    before_steps, before_energy = s.steps.can_use, s.energy
    sim._work()
    kind, hours = sim.work['kind'], sim.work['hours']
    assert hours >= 1 and max_work_hours(s, reqs[kind]) == 0          # взял все часы, на которые хватало
    assert before_steps - s.steps.can_use == hours * reqs[kind]['steps']
    after_energy, s.energy = s.energy, before_energy        # разбивка считается от запаса ДО смены
    expected = work_energy_cost(s, reqs[kind]['energy'], *split_work_hours(s, reqs[kind]['energy'], hours))
    s.energy = after_energy
    assert before_energy - s.energy == expected
    # Смена с надбавкой 10% короче на бонус скорости (12 + 2 = 14%).
    assert sim.work['end'] - sim.now == pytest.approx(hours * 60 * 0.86)
    money = s.money
    sim.now = sim.work['end']
    sim._finish_sessions()
    assert s.money == pytest.approx(money + apply_earnings_boost(reqs[kind]['salary'], s) * hours)
    assert sim.work is None


def test_running_shift_is_extended_only_at_the_end_of_the_day():
    """Днём идущую смену игрок не продлевает (иначе зарплата не придёт никогда);
    в последний заход дня – продлевает, чтобы шаги не сгорели."""
    sim = _trained(_sim())
    sim._work()
    end, hours = sim.work['end'], sim.work['hours']
    sim.state.steps.today += 5000
    sim._regen(600)
    sim._recount_steps()
    sim._work()
    assert (sim.work['end'], sim.work['hours']) == (end, hours)
    sim._work(extend=True)
    assert sim.work['hours'] > hours and sim.work['end'] > end


def test_energy_grows_at_the_game_rate_and_stops_at_the_cap():
    from bonus import compute_energy_max
    sim = _sim()
    sim.state.energy = 10
    sim._regen(7)
    assert sim.state.energy == 17                                    # +1 в минуту у нового персонажа
    sim.state.gym.energy_regen_skill = 50
    sim._regen(7)
    assert sim.state.energy == 31                                    # интервал 30 секунд – вдвое быстрее
    sim._regen(100000)
    assert sim.state.energy == compute_energy_max(sim.state)


def test_midnight_burns_steps_and_keeps_the_streak_by_game_rules():
    walker = sm.Player('x', 'ходок', 40000, sigma=0.01)              # каждый день заведомо больше 10 тыс.
    sim = sm.Sim(walker, sm.STRATEGIES[1], seed=0, max_days=3)
    sim.run()
    assert sim.day == 3
    assert sim.state.steps.today == 0 and sim.state.steps.used == 0   # шаги сгорели
    assert sim.state.steps.daily_bonus == 3 and sim.state.days_played == 3
    assert 115000 < sim.result.walked < 125000
    assert sim.result.available >= sim.result.walked                 # доступно – с бонусами
    sofa = sm.Sim(sm.Player('y', 'домосед', 3000, sigma=0.01), sm.STRATEGIES[1], seed=0, max_days=3)
    sofa.run()
    assert sofa.state.steps.daily_bonus == 0


def test_same_seed_gives_the_same_game_and_different_seeds_differ():
    a, b, c = _sim(seed=1).run(), _sim(seed=1).run(), _sim(seed=2).run()
    assert (a.walk_day, a.level, a.money, a.walked) == (b.walk_day, b.level, b.money, b.walked)
    assert a.walked != c.walked


def test_active_player_finishes_the_chain_and_light_walker_does_not():
    """Проверка на здравый смысл: игрок с 20 тыс. шагов проходит 30к быстро,
    игрок с 4 тыс. за то же время не проходит даже лес."""
    fast = _sim(player=5, days=120).run()
    assert fast.done_day is not None and list(fast.walk_day) == list(sm.WALKS)
    assert sorted(fast.walk_day.values()) == list(fast.walk_day.values())      # цепочка идёт по порядку
    slow = _sim(player=0, days=120).run()
    assert slow.done_day is None and 'walk_hard' not in slow.walk_day


def test_simulator_does_not_save_or_log(monkeypatch):
    """Симулятор не зовёт ни сохранение, ни журнал событий, ни таблицу."""
    import history
    import persistence
    from google_sheets_db import GameStateRepo, StepsLogRepo

    def boom(*a, **k):
        raise AssertionError("симулятор не должен писать")

    import gym
    import work
    monkeypatch.setattr(persistence, 'save_characteristic', boom)
    monkeypatch.setattr(work, 'save_characteristic', boom)           # модули держат своё имя функции
    monkeypatch.setattr(gym, 'save_characteristic', boom)
    monkeypatch.setattr(history, 'log_event', boom)
    monkeypatch.setattr(GameStateRepo, 'save_safe', boom)
    monkeypatch.setattr(GameStateRepo, 'load', boom)
    monkeypatch.setattr(StepsLogRepo, 'append', boom)
    monkeypatch.setattr(StepsLogRepo, 'for_day', boom)
    result = _sim(player=4, days=20).run()
    assert result.days == 20 and result.walked > 0


def test_player_shares_of_days_above_ten_thousand():
    """Главный игрок – около 10 тыс. шагов: половина дней даёт серию."""
    shares = {p.key: p.share_10k() for p in sm.PLAYERS}
    assert shares['p10'] == pytest.approx(0.5)
    assert shares['p04'] < 0.02 and 0.1 < shares['p07'] < 0.2 and 0.7 < shares['p13'] < 0.85 and shares['p20'] > 0.95
    assert len(sm.PLAYERS) == 6


def test_summary_and_report_shape():
    runs = sm.run_many(sm.PLAYERS[5], sm.STRATEGIES[1], seeds=3, max_days=120)
    row = sm.summarize(runs)
    assert row['runs'] == 3 and row['done'] == 3 and row['best'] <= row['median'] <= row['worst']
    assert row['walk_30k'] == row['median'] and 0 <= row['wasted'] < 1 and row['reached'] == len(sm.WALKS)
    assert set(row['blocked_share']) == set(sm.BLOCK_REASONS) and sum(row['blocked_share'].values()) <= 1
    assert sum(row['blocked'].values()) == sum(sum(r.blocked.values()) for r in runs)
    assert row['money'] >= 0 and set(row['skills']) == {k for k, _ in sm.SHOWN_SKILLS}
    assert sm._fmt_day(None) == 'не дошёл' and sm._fmt_day(45) == '45 дн.' and 'мес.' in sm._fmt_day(400)


# ----- находки ревью 09.12.2026 -----

def test_walk_chain_and_skill_cap_come_from_game_data():
    """Цепочка прогулок и потолок навыка берутся из данных игры: новая прогулка
    или поднятый потолок попадут в симулятор сами."""
    from adventure_data import ADVENTURE_PREREQ, adventure_data_table
    from skill_training_data import MAX_GYM_SKILL_LEVEL
    assert set(sm.WALKS) == set(adventure_data_table) and len(sm.WALKS) == len(adventure_data_table)
    for later, earlier in ADVENTURE_PREREQ.items():
        assert sm.WALKS.index(later) == sm.WALKS.index(earlier) + 1
    assert sm.GOAL == sm.WALKS[-1] == 'walk_30k' and sm.MAX_SKILL_LEVEL == MAX_GYM_SKILL_LEVEL
    assert set(sm.WALK_LABELS) == set(sm.WALKS)


def test_finished_training_raises_the_skill_and_frees_the_slot():
    sim = _trained(_sim())
    before = sim.state.gym.stamina
    cost = sim.skill_cost('stamina')
    sim._buy('skill', 'stamina', cost)
    assert sim.training and sim._wishes() == [w for w in sim._wishes() if w[0] == 'walk']   # вторую тренировку не начать
    sim.now = sim.training['end'] - 1
    sim._finish_sessions()
    assert sim.state.gym.stamina == before and sim.training is not None
    sim.now += 1
    sim._finish_sessions()
    assert sim.state.gym.stamina == before + 1 and sim.training is None


def test_finished_walk_is_counted_and_opens_the_next():
    sim = _trained(_sim())
    sim.day = 4
    sim._buy('walk', 'walk_easy', sim.walk_cost('walk_easy'))
    sim.now = sim.walk['end']
    sim._finish_sessions()
    assert sim.state.adventure.counters['walk_easy'] == 1 and sim.result.walk_day == {'walk_easy': 4}
    assert sim.walk is None and sim.next_walk() == 'walk_normal'     # с 0.3.0k район открыт сразу


def test_equal_groups_take_the_lowest_skill_and_skip_finished_ones():
    """«Поровну»: берётся навык с наименьшим уровнем; группа, где всё на потолке, пропускается."""
    sim = _trained(_sim(strategy='core'))
    g = sim.state.gym
    g.stamina, g.energy_max_skill, g.move_optimization_adventure = 3, 1, 2
    assert sim._wishes()[0][:2] == ('skill', 'energy_max_skill')
    g.energy_max_skill = 5
    assert sim._wishes()[0][1] == 'move_optimization_adventure'
    g.stamina = g.energy_max_skill = g.move_optimization_adventure = sm.MAX_SKILL_LEVEL
    assert [w[0] for w in sim._wishes()] == ['walk']


def test_level_points_go_where_the_strategy_says():
    """Очки уровня: «только в шаги» – всегда в шаги; «авто» – в запас энергии,
    когда желаемое стоит больше энергии, чем вмещает запас (даже если это
    желание сейчас занято идущей тренировкой)."""
    fixed = _sim(strategy='wide_steps')
    fixed.state.steps.total_used = 60000                             # три уровня
    fixed._level_up()
    assert fixed.state.char_level.level == 3 and fixed.state.char_level.up_skills == 0
    assert fixed.state.char_level.skill_stamina == 3 and fixed.result.level_day == {1: 0, 2: 0, 3: 0}

    auto = _sim(strategy='stamina')
    auto.state.steps.total_used = 60000
    auto._level_up()
    assert auto.state.char_level.skill_stamina == 3                  # энергии хватает – в шаги
    auto.state.gym.stamina = 14                                      # 15-й уровень стоит 75 энергии при запасе 50
    auto.training = {'skill': 'energy_max_skill', 'end': 10 ** 9}    # слот тренировки занят
    auto.state.steps.total_used = 300000
    auto._level_up()
    assert auto.state.char_level.skill_energy_max > 0


def test_block_reasons_are_classified():
    from bonus import compute_energy_max

    def reason(setup):
        sim = _trained(_sim(strategy='stamina'))
        sim.state.gym.stamina = 4                                    # следующий уровень: 5000 шагов, 25 энергии, 50 $
        setup(sim)
        sim._recount_steps()
        sim._note_block()
        return dict(sim.result.blocked)

    assert reason(lambda sim: None) == {}                            # по карману – ничего не записано
    assert reason(lambda sim: setattr(sim.state.steps, 'today', 2000)) == {'шаги': 1}
    assert reason(lambda sim: setattr(sim.state, 'money', 1.0)) == {'деньги': 1}
    assert reason(lambda sim: setattr(sim.state.steps, 'used', 12000)) == {'уже потрачено': 1}
    assert reason(lambda sim: setattr(sim, 'training', {'skill': 'speed_skill', 'end': 10 ** 9})) == {'занято': 1}

    def energy_wall(sim):
        sim.state.gym.stamina = 14                                   # 75 энергии
        sim.state.gym.energy_max_skill = 0
        sim.state.steps.today = 40000
        sim.state.energy = compute_energy_max(sim.state)
    assert reason(energy_wall) == {'энергия': 1}


def test_saver_does_not_hold_steps_for_something_it_cannot_buy():
    """Копилка не бережёт шаги на то, что всё равно не купить (цена выше запаса
    энергии): берёт следующее желание, а не ждёт до ночи."""
    sim = _trained(_sim(strategy='stamina'))
    s = sim.state
    s.gym.stamina, s.gym.energy_max_skill = 14, 0                    # Stamina 15: 75 энергии, запас меньше
    s.steps.today, s.energy = 40000, 60
    sim.day_shape = tuple(i / (len(sm.LOGINS) - 1) for i in range(len(sm.LOGINS)))
    sim.day, sim.now, sim.day_steps = 1, 12 * 60, 80000
    sim._recount_steps()
    sim._act(last=False)
    # Stamina не начата (не купить), зато взято следующее по списку: прогулка и запас энергии.
    assert sim.walk is not None and sim.training and sim.training['skill'] == 'energy_max_skill'
    assert s.gym.stamina == 14


def test_saver_keeps_steps_and_energy_for_the_target_and_works_with_the_rest():
    sim = _trained(_sim(strategy='stamina'))
    s = sim.state
    s.gym.stamina = 9                                                # следующий уровень: 10 000 шагов и 50 энергии до скидок
    cost = sim.skill_cost('stamina')
    s.steps.today, s.energy = 6000, 80
    sim.day_shape = tuple(i / (len(sm.LOGINS) - 1) for i in range(len(sm.LOGINS)))
    sim.day, sim.now, sim.day_steps = 1, 14 * 60, 16000              # к вечеру шагов хватит с запасом
    sim._recount_steps()
    have = s.steps.can_use
    assert have < cost['steps']
    sim._act(last=False)
    assert sim.training is None                                      # ещё не по карману – ждёт
    assert s.energy >= cost['energy']                                # энергия под покупку цела
    spent = have - s.steps.can_use
    assert sim.work is not None and 0 < spent < have                 # излишек ушёл в смену
    projected_gain = sim._projected_steps() - s.steps.can_use
    assert s.steps.can_use + projected_gain >= cost['steps']         # на цель к вечеру хватает


def test_shift_always_ends_before_the_next_evening():
    """Продление в конце дня не делает смену бесконечной: она кончается до
    следующего вечернего захода, и зарплата приходит."""
    sim = _trained(_sim())
    s = sim.state
    s.gym.speed_skill, s.char_level.skill_speed = 0, 0
    s.steps.today, s.energy = 60000, 500
    sim.day, sim.now = 1, sm.DAY_END
    sim._recount_steps()
    for _ in range(6):
        if not sim._work(extend=True):
            break
    assert sim.work['end'] <= sim.now + sm.DAY_MIN - 60
    money = s.money
    sim.now += sm.DAY_MIN
    sim._finish_sessions()
    assert sim.work is None and s.money > money


def test_steps_arrive_unevenly_and_the_player_cannot_foresee_the_day():
    sim = _sim()
    sim.day_shape = sim._draw_day_shape()
    shape = sim.day_shape
    assert len(shape) == len(sm.LOGINS) and shape[0] == 0.0 and shape[-1] == 1.0
    assert list(shape) == sorted(shape)
    even = [i / (len(shape) - 1) for i in range(len(shape))]
    assert max(abs(a - b) for a, b in zip(shape, even)) > 0.02       # не ровная линия
    # Прогноз на конец дня в полдень заметно расходится с тем, что будет на самом деле.
    errors = []
    for seed in range(30):
        s2 = _sim(seed=seed)
        s2.day, s2.day_steps = 1, 10000
        s2.day_shape = s2._draw_day_shape()
        s2.now = 12 * 60
        s2.state.steps.today = round(10000 * s2.day_shape[sm.LOGINS.index(12 * 60)])
        errors.append(abs(s2._projected_steps() - 10000))
    assert sum(errors) / len(errors) > 1000


def test_energy_is_cut_when_the_cap_drops():
    from bonus import compute_energy_max
    sim = _sim()
    sim.state.energy = 500
    sim._regen(1)
    assert sim.state.energy == compute_energy_max(sim.state)


def test_median_counts_runs_that_never_finished():
    """Медиана – по всем прогонам: недошедший считается позже любого дня."""
    assert sm._median_day([10, 20, 30], 3) == 20
    assert sm._median_day([10, 20, 30], 5) == 30                     # двое не дошли – середина сдвигается
    assert sm._median_day([10, 20], 5) is None and sm._median_day([10, 20, 30], 6) is None
    assert sm._median_day([], 4) is None and sm.summarize([])['median'] is None
    row = sm.summarize([sm.Result('p', 's', i, 100, walk_day={'walk_easy': 3} if i < 3 else {}) for i in range(4)])
    assert row['median'] is None and row['done'] == 0 and row['worst'] is None
    assert row['walk_easy'] == 3 and row['reached'] == 1


def test_best_strategy_when_nobody_finishes_is_the_one_that_got_furthest():
    player = sm.PLAYERS[0]
    table = {}
    for strategy in sm.STRATEGIES:
        row = {w: None for w in sm.WALKS}
        row.update(median=None, reached=0)
        table[(player.key, strategy.key)] = row
    table[(player.key, 'core')].update(walk_easy=20, walk_normal=90, reached=2)
    table[(player.key, 'wide')].update(walk_easy=10, walk_normal=120, reached=2)
    table[(player.key, 'money')].update(walk_easy=5, reached=1)
    assert sm._best(table, player).key == 'core'                     # дальше всех и раньше до последней вехи
    table[(player.key, 'stamina')].update(median=900, reached=7)
    assert sm._best(table, player).key == 'stamina'                  # дошедшая до 30к – всегда лучше


def test_every_strategy_runs_and_report_prints_all_tables(monkeypatch):
    monkeypatch.setattr(sm, 'PLAYERS', (sm.PLAYERS[0], sm.PLAYERS[5]))
    lines: list[str] = []
    table = sm.report(seeds=1, max_days=40, out=lines.append, parallel=False)
    assert set(table) == {(p.key, s.key) for p in sm.PLAYERS for s in sm.STRATEGIES}
    text = '\n'.join(lines)
    for header in ('День первой пройденной прогулки 30к', 'Вехи по дороге', 'Почему самое желанное', 'С чем игрок приходит'):
        assert header in text
    assert text.count('| около 4 тыс.') == 4 and text.count('| около 20 тыс.') == 4
    assert 'не дошёл' in text and all(s.label in text for s in sm.STRATEGIES)
    assert sm._fmt_day(1038) == '1038 дн. (2,8 г.)'
    assert sm._fmt_cell({'median': None, 'done': 3, 'runs': 20}) == 'не дошёл (3 из 20)'
    assert sm._fmt_cell({'median': 50.0, 'best': 40, 'worst': None}) == '50 дн. [от 40]'



# ----- второй заход: находки, снаряжение, кузница -----

def _item(item_type, grade='c-grade', char='stamina', quality=80.0, price=40):
    from forge import GRADE_BONUS_VALUE
    return {'item_name': [item_type], 'item_type': [item_type], 'grade': [grade], 'characteristic': [char],
            'bonus': [GRADE_BONUS_VALUE[grade]], 'quality': [quality], 'price': [price]}


def _isim(strategy='core', player=2, seed=0, days=30):
    st = next(s for s in sm.STRATEGIES if s.key == strategy)
    return _trained(sm.Sim(sm.PLAYERS[player], st, seed=seed, max_days=days, items=True))


def test_finished_walk_gives_a_drop_by_the_game_and_the_item_is_worn(monkeypatch):
    """Находку выдаёт настоящая функция игры; игрок сразу надевает подходящее."""
    from drop import Drop_Item
    calls = []

    def fake_collect(self, hard, state, deferred_events=None):
        calls.append((hard, deferred_events))
        state.inventory.append(_item('helmet', 'b-grade'))

    monkeypatch.setattr(Drop_Item, 'item_collect', fake_collect)
    sim = _isim()
    sim.day = 3
    sim._buy('walk', 'walk_easy', sim.walk_cost('walk_easy'))
    sim.now = sim.walk['end']
    sim._finish_sessions()
    assert calls == [('walk_easy', [])]                              # события игры в журнал не уходят
    assert sim.result.found == 1 and sim.state.inventory == []
    assert sim.state.equipment.head['grade'] == ['b-grade']
    # В первом заходе находок нет вовсе.
    bare = _trained(_sim())
    bare._buy('walk', 'walk_easy', bare.walk_cost('walk_easy'))
    bare.now = bare.walk['end']
    bare._finish_sessions()
    assert calls == [('walk_easy', [])] and bare.state.equipment.head is None


def test_waiting_find_is_resolved_before_the_next_walk(monkeypatch):
    """0.3.0o: с ждущей находкой игра новую прогулку не начнёт. Игрок-симулятор
    разбирает снаряжение после каждой находки: обычно освобождает слот, и игра
    подбирает находку сама; если подобрать не вышло – продаёт её."""
    from adventure_data import adventure_blocked_by_find
    from bonus import backpack_capacity
    sim = _isim()
    s = sim.state
    s.inventory = [_item('ring', 's+grade', quality=90.0) for _ in range(backpack_capacity(s))]
    s.pending_drop = _item('helmet', 'c-grade', char='luck')
    sim._gear()
    assert not adventure_blocked_by_find(s)
    assert len(s.inventory) <= backpack_capacity(s)
    # Страховка: игра находку не подобрала (как будто правило подбора другое) –
    # игрок её продаёт, деньги записаны в «продано».
    sim = _isim()
    s = sim.state
    find = _item('helmet', 'c-grade', char='luck', price=40)
    s.pending_drop = find
    monkeypatch.setattr(sm, 'auto_collect_pending_drop', lambda state: None)
    money, sold = s.money, sim.result.sold
    sim._gear()
    assert s.pending_drop is None and find not in s.inventory
    assert s.money > money and sim.result.sold - sold == pytest.approx(s.money - money)


def test_real_drops_fill_the_inventory_without_printing(capsys):
    sim = _isim()
    for _ in range(40):
        sim._drop('walk_hard')
    assert sim.result.found > 5
    assert capsys.readouterr().out == ''                             # печать игры заглушена
    from bonus import backpack_capacity
    assert len(sim.state.inventory) < backpack_capacity(sim.state)   # место не переполнено
    assert all(sim._keep(it) for it in sim.state.inventory)          # лишнее продано
    assert sim.result.sold > 0 and sim.state.session_events == []


def test_player_wears_stamina_first_then_better_grade_and_never_broken():
    sim = _isim()
    s = sim.state
    weak, strong = _item('helmet', 'c-grade'), _item('helmet', 'a-grade')
    other = _item('helmet', 's-grade', char='luck')
    broken = _item('helmet', 's+grade', quality=0.0)
    ring_a, ring_b, ring_c = _item('ring', 'b-grade'), _item('ring', 'c-grade'), _item('ring', 'a-grade', char='energy_max')
    s.inventory.extend([weak, other, broken, strong, ring_a, ring_b, ring_c])
    sim._dress()
    assert s.equipment.head is strong                                # Stamina важнее грейда, сломанное не носит
    assert s.equipment.finger_01 is ring_a and s.equipment.finger_02 is ring_b
    assert s.equipment.neck is None
    # Нет предмета на Stamina – в слот идёт запас энергии, а не пустота.
    necklace = _item('necklace', 'b-grade', char='energy_max')
    s.inventory.append(necklace)
    sim._dress()
    assert s.equipment.neck is necklace


def test_tidy_sells_what_is_not_needed_and_keeps_room():
    from bonus import backpack_capacity
    sim = _isim()
    s = sim.state
    keep = _item('shoes', 'b-grade')
    s.inventory.extend([keep, _item('shoes', 'a-grade', char='luck'), _item('backpack', 'c-grade', char='backpack_capacity')])
    money = s.money
    sim._tidy()
    assert s.inventory == [keep] and s.money > money
    # Инвентарь забит предметами на Stamina – уходят самые слабые одиночки, пары для крафта остаются.
    s.inventory[:] = [_item('helmet', 'c-grade'), _item('helmet', 'c-grade')] + \
                     [_item(t, g) for t in ('necklace', 't-shirt', 'shoes') for g in ('c-grade', 'b-grade', 'a-grade')]
    assert len(s.inventory) >= backpack_capacity(s)
    sim._tidy()
    assert len(s.inventory) < backpack_capacity(s)
    assert sum(1 for it in s.inventory if it['item_type'] == ['helmet']) == 2


def test_forge_is_unlocked_first_then_crafts_a_pair_by_game_rules():
    """Кузница закрыта – первым желанием становится её открыть. Открыта – пара
    одинаковых предметов на Stamina собирается в следующий грейд по цене и за
    время из игры; результат приходит по таймеру и сразу надевается."""
    from forge import craft_duration, crafting_cost_effective
    sim = _isim()
    s = sim.state
    s.inventory.extend([_item('helmet', 'b-grade', quality=60.0), _item('helmet', 'b-grade', quality=80.0),
                        _item('shoes', 'c-grade', char='luck'), _item('shoes', 'c-grade', char='luck')])
    assert sim._forge_locked() and sim._wishes()[0][:2] == ('skill', 'forge_steps_saving')
    assert sim._forge_job() is False                                 # закрыта – ничего не делает
    s.gym.forge_steps_saving = 1
    assert not sim._forge_locked() and sim._wishes()[0][1] != 'forge_steps_saving'
    steps, money, energy = crafting_cost_effective('b-grade', s)
    before = (s.steps.can_use, s.money, s.energy)
    assert sim._forge_job() is True
    # Деньги: цена крафта минус выручка за пару на удачу, которую игрок заодно продал.
    assert (before[0] - s.steps.can_use, before[2] - s.energy) == (steps, energy)
    assert before[1] - s.money + sim.result.sold == pytest.approx(money) and sim.result.sold > 0
    assert sim.forge['end'] - sim.now == pytest.approx(craft_duration('b-grade', s) / 60)
    assert all(it['item_type'] != ['helmet'] for it in s.inventory) and s.equipment.head is None
    assert sim._forge_job() is False                                 # кузница занята
    sim.now = sim.forge['end']
    sim._finish_sessions()
    assert sim.forge is None and sim.result.crafted == 1
    assert s.equipment.head['grade'] == ['a-grade'] and s.equipment.head['quality'] == [70.0]
    assert sim._forge_job() is False                                 # больше собирать нечего


def test_worn_item_wears_down_on_every_real_spend():
    """Износ – как в игре: 100 000 шагов на дело снимают один пункт качества;
    изнашивают и прогулка, и смена. В первом заходе износа нет."""
    sim = _isim()
    helmet = _item('helmet', 'a-grade', quality=50.0)
    sim.state.equipment.head = helmet
    sim._wear(100000)
    assert helmet['quality'][0] == pytest.approx(49.0)
    cost = sim.walk_cost('walk_easy')
    sim._buy('walk', 'walk_easy', cost)
    assert helmet['quality'][0] == pytest.approx(49.0 - cost['steps'] / 100000)
    sim._recount_steps()
    before, steps = helmet['quality'][0], sim.state.steps.can_use
    assert sim._work() is True
    sim._recount_steps()
    assert helmet['quality'][0] == pytest.approx(before - (steps - sim.state.steps.can_use) / 100000)
    bare = _trained(_sim())
    other = _item('helmet', 'a-grade', quality=50.0)
    bare.state.equipment.head = other
    bare._buy('walk', 'walk_easy', bare.walk_cost('walk_easy'))
    assert bare._work() is True and other['quality'] == [50.0]


def test_repair_takes_the_item_out_of_the_slot_until_the_timer_ends():
    """Ремонт – как в игре: ресурсы уходят сразу, предмет на всё время ремонта
    забирается из слота (бонуса нет), качество прибавляется в конце. Слабое
    и чужое не чинится; отложенное на главную покупку кузница не трогает."""
    from forge import repair_cost_effective, repair_duration
    sim = _isim()
    s = sim.state
    s.gym.forge_steps_saving = 1
    helmet = _item('helmet', 'a-grade', quality=13.5)
    spare = _item('helmet', 'c-grade', char='luck', quality=5.0)
    s.equipment.head = helmet
    s.equipment.foots = _item('shoes', 'c-grade', quality=3.0)               # слабое – не чиним
    s.equipment.neck = _item('necklace', 's-grade', char='luck', quality=3.0)  # не Stamina – не чиним
    s.inventory.append(spare)
    s.steps.today, s.energy, s.money = 60000, 400, 5000.0
    sim._recount_steps()
    assert [it is helmet for it, _ in sim._forge_work()[0]] == [True]
    steps_all, energy_all = s.steps.can_use, s.energy
    assert sim._forge_job(reserve=steps_all, keep_energy=0) is False         # всё отложено – не чинит
    assert sim._forge_job(reserve=0, keep_energy=energy_all) is False
    one_energy = repair_cost_effective(1, s)[2]
    assert sim._forge_job(reserve=0, keep_energy=energy_all - 4 * one_energy) is True
    assert sim.forge['repair'] == 4 and sim.forge['item'] is helmet          # только на свободную энергию
    assert s.energy == energy_all - 4 * one_energy
    assert sim.forge['end'] - sim.now == pytest.approx(repair_duration(4, s) / 60)
    assert helmet['quality'] == [13.5] and sim.result.repaired == 0          # качество – в конце
    assert s.equipment.head is spare                                         # слот занят запасным
    assert sim._forge_job() is False                                         # кузница занята
    sim.now = sim.forge['end']
    sim._finish_sessions()
    assert helmet['quality'][0] == pytest.approx(17.5) and sim.result.repaired == 1
    assert sim.result.repair_points == 4 and s.equipment.head is helmet and sim.forge is None
    # Рюкзак тоже изнашивается и чинится.
    s.equipment.back = _item('backpack', 'a-grade', char='backpack_capacity', quality=2.0)
    s.steps.today, s.energy = 90000, 400
    sim._recount_steps()
    assert sim._forge_job() is True and s.equipment.back is None


def test_forge_runs_from_a_login_after_the_wish_list():
    sim = _isim(strategy='walk_now')
    s = sim.state
    s.gym.forge_steps_saving = 1
    s.inventory.extend([_item('helmet', 'c-grade'), _item('helmet', 'c-grade')])
    s.steps.today, s.energy = 30000, 60
    sim._recount_steps()
    sim._act(last=False)
    assert sim.forge is not None and 'repair' not in sim.forge and sim.forge['item']['grade'] == ['b-grade']
    # Пара есть, а кузница занята – это записано как причина.
    s.inventory.extend([_item('shoes', 'c-grade'), _item('shoes', 'c-grade')])
    sim.walk = None
    sim._act(last=False)
    assert sim.result.craft_blocked == {'кузница занята': 1}
    sim.forge = None
    s.steps.today, s.energy, s.money = 90000, 60, 0.0
    sim._recount_steps()
    assert sim._forge_job() is False and sim.result.craft_blocked['деньги'] == 1


def test_broken_item_is_never_worn_and_worn_twin_protects_a_single():
    from bonus import backpack_capacity
    sim = _isim()
    s = sim.state
    s.inventory.append(_item('helmet', 's-grade', quality=0.0))
    assert sim._dress() is True and s.equipment.head is None         # единственный шлем сломан – слот пуст
    # Инвентарь полон: у шлема B пара надета – он остаётся, уходит одиночка слабее.
    s.inventory.clear()
    s.equipment.head = _item('helmet', 'b-grade')
    twin = _item('helmet', 'b-grade', quality=10.0)
    s.inventory.append(twin)
    s.inventory.extend(_item(t, g) for t in ('necklace', 't-shirt', 'shoes') for g in ('b-grade', 'a-grade', 's-grade'))
    assert len(s.inventory) >= backpack_capacity(s)
    sim._tidy()
    assert any(it is twin for it in s.inventory) and sim.result.lost_space >= 1


def test_farming_stops_when_the_set_is_done_and_the_run_goes_on_to_30k():
    sim = _isim(strategy='walk_save')
    sim.state.adventure.counters.update({'walk_easy': 3, 'walk_normal': 3})
    assert len([w for w in sim._wishes() if w[0] == 'walk']) == 3
    sim.result.set_day['S+'] = 5
    assert [w[1] for w in sim._wishes() if w[0] == 'walk'] == ['walk_hard']
    # Полный прогон: 30к пройдена, комплекта нет – игра идёт до предела дней.
    run = sm.Sim(sm.PLAYERS[5], next(s for s in sm.STRATEGIES if s.key == 'walk_save'),
                 seed=0, max_days=70, items=True).run()
    assert run.walk_day['walk_30k'] < 70 and 'S+' not in run.set_day and run.days == 70
    assert run.crafted > 0 and run.found > run.useful > 0


def test_summarize_counts_the_set_over_all_runs_and_takes_counters_at_the_set_day():
    def res(i, done):
        r = sm.Result('p', 's', i, 100, found=900, crafted=90, walk_count={'walk_easy': 500})
        if done:
            r.set_day = {'A': 5, 'S': 9, 'S+': 20 + i}
            r.at_set = {'found': 100 + i, 'useful': 10, 'crafted': 30, 'repaired': 1, 'repair_points': 4.0,
                        'sold': 50.0, 'lost_space': 2, 'craft_blocked': {'деньги': 4}, 'walk_count': {'walk_easy': 80},
                        'money': 7.0, 'level': 3, 'stamina': 2, 'from_forge': 6}
        return r

    row = sm.summarize([res(i, i < 3) for i in range(4)])
    assert row['set_S+'] == 21.5 and row['set_done'] == 3 and row['set_best'] == 20 and row['set_worst'] is None
    assert row['found'] == 101.5 and row['crafted'] == 30                 # на день комплекта, а не за игру
    assert row['walk_count']['walk_easy'] == (80 * 3 + 500) / 4
    assert row['craft_blocked']['деньги'] == 3 and row['from_forge'] == 6
    assert sm._fmt_set_cell(row) == '22 дн. [от 20]'
    lone = sm.summarize([res(i, i < 1) for i in range(4)])
    assert lone['set_S+'] is None and lone['set_done'] == 1 and lone['found'] == 900


def test_items_report_puts_each_grid_into_its_own_column(monkeypatch):
    monkeypatch.setattr(sm, 'PLAYERS', (sm.PLAYERS[5],))
    monkeypatch.setattr(sm, 'STRATEGIES', sm.STRATEGIES[1:2])
    key = (sm.PLAYERS[0].key, sm.STRATEGIES[0].key)

    def fake_grid(seeds, max_days, parallel=True, items=False):
        row = sm.summarize([sm.Result(key[0], key[1], 0, 300, walk_day={'walk_30k': 200 if items else 100})])
        return {key: row}

    monkeypatch.setattr(sm, 'run_grid', fake_grid)
    lines: list[str] = []
    sm.report_items(seeds=1, max_days=300, out=lines.append, parallel=False)
    line = next(ln for ln in lines if '100 дн.' in ln)
    assert line.index('100 дн.') < line.index('200 дн.')              # без снаряжения, затем с ним


def test_set_ladder_is_recorded_and_finishes_the_game():
    sim = _isim()
    s = sim.state
    sim.day = 12

    def dress(grade, char='stamina', quality=80.0):
        types = {'head': 'helmet', 'neck': 'necklace', 'torso': 't-shirt', 'finger_01': 'ring',
                 'finger_02': 'ring', 'foots': 'shoes'}
        for slot in sm.SET_SLOTS:
            setattr(s.equipment, slot, _item(types[slot], grade, char=char, quality=quality))
        sim._check_set()

    assert set(sm.SET_SLOTS) == {'head', 'neck', 'torso', 'finger_01', 'finger_02', 'foots'}
    dress('s+grade', char='luck')
    assert sim.result.set_day == {}                                  # не та характеристика
    dress('s+grade', quality=0.0)
    assert sim.result.set_day == {}                                  # сломанное не считается
    dress('a-grade')
    assert sim.result.set_day == {'A': 12} and not sim._finished()
    s.equipment.neck = _item('necklace', 'b-grade')
    sim.day = 20
    dress('s-grade')
    assert sim.result.set_day == {'A': 12, 'S': 20}
    sim.day = 31
    dress('s+grade')
    assert sim.result.set_day == {'A': 12, 'S': 20, 'S+': 31}
    assert not sim._finished()                                       # комплект собран, но 30к ещё не пройдена
    sim.result.walk_day['walk_30k'] = 40
    assert sim._finished()


def test_farm_walks_are_offered_from_far_to_near():
    sim = _isim(strategy='walk_save')
    sim.state.adventure.counters.update({'walk_easy': 3, 'walk_normal': 3})
    walks = [w[1] for w in sim._wishes() if w[0] == 'walk']
    assert walks == ['walk_hard', 'walk_normal', 'walk_easy']        # следующая по цепочке, затем за находками
    for name in sm.WALKS:
        sim.state.adventure.counters[name] = 3
    assert [w[1] for w in sim._wishes() if w[0] == 'walk'] == list(reversed(sm.WALKS))
    bare = _trained(_sim())
    bare.state.adventure.counters.update({'walk_easy': 3, 'walk_normal': 3})
    assert [w[1] for w in bare._wishes() if w[0] == 'walk'] == ['walk_hard']


def test_items_run_is_repeatable_leaves_global_random_alone_and_stays_in_trial_mode(monkeypatch):
    import random

    import history
    import settings
    seen = []
    monkeypatch.setattr(history, 'log_event', lambda *a, **k: seen.append(settings.dry_run))
    monkeypatch.setattr(settings, 'dry_run', False)
    random.seed(12345)
    state = random.getstate()
    a = sm.Sim(sm.PLAYERS[5], sm.STRATEGIES[3], seed=1, max_days=60, items=True).run()
    assert random.getstate() == state                                # общий генератор не тронут
    b = sm.Sim(sm.PLAYERS[5], sm.STRATEGIES[3], seed=1, max_days=60, items=True).run()
    assert (a.walk_day, a.found, a.crafted, a.sold, a.money, a.set_day) == \
           (b.walk_day, b.found, b.crafted, b.sold, b.money, b.set_day)
    assert a.found > 10
    assert seen and all(seen)                                        # игра звала журнал – только в пробном режиме
    assert settings.dry_run is False                                 # и режим возвращён, как был


def test_items_report_prints_all_tables(monkeypatch):
    monkeypatch.setattr(sm, 'PLAYERS', (sm.PLAYERS[5],))
    monkeypatch.setattr(sm, 'STRATEGIES', sm.STRATEGIES[1:3])
    lines: list[str] = []
    table = sm.report_items(seeds=1, max_days=25, out=lines.append, parallel=False)
    text = '\n'.join(lines)
    for header in ('S+ на Stamina', 'Дорога к комплекту', 'Прогулка 30к без снаряжения и с ним',
                   'Что тормозит комплект', 'Что игрок делал со снаряжением', 'Где игрок брал находки'):
        assert header in text
    assert text.count('| около 20 тыс.') == 6 and 'не собрал' in text
    assert sum(table[(sm.PLAYERS[0].key, sm.STRATEGIES[0].key)]['walk_count'].values()) > 0
    row = table[(sm.PLAYERS[0].key, sm.STRATEGIES[0].key)]
    assert row['found'] > 0 and row['set_S+'] is None and row['set_done'] == 0
    assert sm._fmt_set_cell({'set_S+': None, 'set_done': 2, 'runs': 10}) == 'не собрал (2 из 10)'
    assert sm._fmt_set_cell({'set_S+': 400.0, 'set_best': 300, 'set_worst': 500}) == '400 дн. (13 мес.) [300–500]'


def test_best_set_strategy_prefers_finished_then_furthest():
    player = sm.PLAYERS[0]
    table = {(player.key, st.key): {'set_A': None, 'set_S': None, 'set_S+': None, 'median': None}
             for st in sm.STRATEGIES}
    table[(player.key, 'core')].update(set_A=200, set_S=600)
    table[(player.key, 'wide')].update(set_A=100)
    assert sm._best_set(table, player).key == 'core'
    table[(player.key, 'money')].update(set_A=300, set_S=700, **{'set_S+': 1200})
    assert sm._best_set(table, player).key == 'money'


def test_junk_is_not_counted_as_a_found_item(monkeypatch):
    """0.3.0k: заход без экипировки на дальней прогулке приносит деньги за вещь на
    продажу – это не находка и не продажа предмета."""
    from drop import Drop_Item
    sim = _trained(_sim())
    monkeypatch.setattr(Drop_Item, 'characteristic_type', lambda self, state: None)   # предмет не состоится
    money = sim.state.money
    sim._drop('walk_30k')
    assert sim.result.found == 0 and sim.result.sold == 0
    assert sim.result.junk == 1 and sim.result.junk_money == pytest.approx(sim.state.money - money) and sim.result.junk_money > 0
