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
    sim.state.adventure.counters.update({'walk_easy': 3, 'walk_normal': 2})
    shown = {a['name']: a for a in _build_adventure_view(sim.state)['adventures']}
    for name in sm.WALKS:
        cost = sim.walk_cost(name)
        assert (cost['steps'], cost['energy'], cost['minutes']) == \
               (shown[name]['cost_steps'], shown[name]['cost_energy'], shown[name]['cost_time_min']), name
    assert sim.next_walk() == 'walk_normal' and shown['walk_normal']['locked'] is False
    assert shown['walk_hard']['locked'] is True
    sim.state.adventure.counters['walk_normal'] = 3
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
    from bonus import apply_earnings_boost, apply_energy_optimization_work
    from work import Work, max_work_hours
    sim = _trained(_sim())
    s = sim.state
    reqs = Work(s).work_requirements
    before_steps, before_energy = s.steps.can_use, s.energy
    sim._work()
    kind, hours = sim.work['kind'], sim.work['hours']
    assert hours >= 1 and max_work_hours(s, reqs[kind]) == 0          # взял все часы, на которые хватало
    assert before_steps - s.steps.can_use == hours * reqs[kind]['steps']
    assert before_energy - s.energy == apply_energy_optimization_work(hours * reqs[kind]['energy'], s)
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
    assert sim.walk is None and sim.next_walk() == 'walk_easy'       # озеро нужно пройти трижды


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

