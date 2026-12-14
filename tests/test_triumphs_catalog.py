"""Тесты Triumphs catalog (4.62.1.x — категории по одной).

Catalog entries — данные, не logic. Тесты проверяют:
- Структура каждого entry правильная (name / category / tiers / metric или event_hooks)
- Реальные unlocks работают на mock'нутом state
- Backwards-compat: removed entries не ломают persist (legacy state с unknown triumph_id)
"""

import pytest

from state import GameState
from triumphs import register_event, get_progress, total_score
from triumphs_data import TRIUMPHS


# ===========================================================================
# 4.62.1.1 — Marathoner (Steps)
# ===========================================================================

class TestMarathoner:
    """🏃 Marathoner — metric-based, state.steps.total_used."""

    def test_marathoner_in_catalog(self):
        assert 'marathoner' in TRIUMPHS
        spec = TRIUMPHS['marathoner']
        assert spec['name'] == 'Marathoner'
        assert spec['category'] == 'steps'
        assert spec['tiers'] == [100_000, 500_000, 1_000_000, 5_000_000, 10_000_000]
        assert 'metric' in spec  # metric-based, не event-based
        assert 'event_hooks' not in spec

    def test_marathoner_metric_reads_total_used(self):
        """Lambda metric читает state.steps.total_used."""
        state = GameState.default_new_game()
        state.steps.total_used = 123_456
        spec = TRIUMPHS['marathoner']
        assert spec['metric'](state) == 123_456

    def test_marathoner_no_unlock_below_first_tier(self):
        """state.steps.total_used = 50k → no unlock (tier 1 = 100k)."""
        state = GameState.default_new_game()
        state.steps.total_used = 50_000
        unlocked = register_event(state, 'work_done', hours=1)  # any event triggers metric recheck
        marathoner_unlocks = [u for u in unlocked if u['triumph_id'] == 'marathoner']
        assert marathoner_unlocks == []
        assert state.triumphs.get('marathoner', {}).get('tier', 0) == 0

    def test_marathoner_unlock_tier_1(self):
        """100k → tier 1 unlock."""
        state = GameState.default_new_game()
        state.steps.total_used = 100_000
        register_event(state, 'work_done', hours=1)
        assert state.triumphs['marathoner']['tier'] == 1

    def test_marathoner_unlock_multiple_tiers_at_once(self):
        """1.8M → tiers 1+2+3 unlock (user's actual state)."""
        state = GameState.default_new_game()
        state.steps.total_used = 1_800_000  # симулирует Oleksii's state
        unlocked = register_event(state, 'work_done', hours=1)
        marathoner_unlocks = [u for u in unlocked if u['triumph_id'] == 'marathoner']
        # 3 tier'а одновременно: 100k, 500k, 1M.
        assert len(marathoner_unlocks) == 3
        assert state.triumphs['marathoner']['tier'] == 3
        # Capstone (tier 5 = 10M) ещё не достигнут.
        assert not any(u['is_capstone'] for u in marathoner_unlocks)

    def test_marathoner_capstone_at_10m(self):
        """10M total_used → tier 5 (capstone) unlock."""
        state = GameState.default_new_game()
        state.steps.total_used = 10_000_000
        unlocked = register_event(state, 'work_done', hours=1)
        marathoner_unlocks = [u for u in unlocked if u['triumph_id'] == 'marathoner']
        assert len(marathoner_unlocks) == 5  # все 5 tier'ов unlocked
        assert state.triumphs['marathoner']['tier'] == 5
        # Capstone marker на последнем tier'е.
        assert marathoner_unlocks[-1]['is_capstone'] is True

    def test_marathoner_score_contribution(self):
        """Tier 3 unlocked → score = 3 × 10 = 30."""
        state = GameState.default_new_game()
        state.steps.total_used = 1_800_000
        register_event(state, 'work_done', hours=1)
        # Только marathoner в catalog'е → весь score от него.
        assert total_score(state) == 30

    def test_marathoner_progress_in_tier_4(self):
        """1.8M / 5M tier 4 → ~37% progress в текущем tier'е (1M to 5M)."""
        state = GameState.default_new_game()
        state.steps.total_used = 1_800_000
        register_event(state, 'work_done', hours=1)
        progress = get_progress(state, 'marathoner')
        assert progress['current_tier'] == 3  # tier 1+2+3 unlocked
        assert progress['next_threshold'] == 5_000_000
        assert progress['current_value'] == 1_800_000
        assert progress['is_capstone'] is False
        # Progress в текущем tier'е: (1.8M - 1M) / (5M - 1M) = 800k / 4M = 20%.
        assert 19.0 < progress['progress_pct'] < 21.0

    def test_marathoner_idempotent_recheck(self):
        """Повторный register_event при уже unlocked tier — no new unlock."""
        state = GameState.default_new_game()
        state.steps.total_used = 500_000
        register_event(state, 'work_done', hours=1)
        assert state.triumphs['marathoner']['tier'] == 2

        # Повторный — тот же tier, ничего нового.
        unlocked = register_event(state, 'work_done', hours=1)
        marathoner = [u for u in unlocked if u['triumph_id'] == 'marathoner']
        assert marathoner == []
        assert state.triumphs['marathoner']['tier'] == 2


# ===========================================================================
# 4.62.1.4 — Energy (Endurance + Workhorse + Disciplined + Pathfinder)
# ===========================================================================

class TestEnergyTriumphs:
    """🔋 Energy — event-based через cost_energy в payload."""

    # ----- Catalog structure -----

    def test_all_4_in_catalog(self):
        assert 'endurance' in TRIUMPHS
        assert 'workhorse' in TRIUMPHS
        assert 'disciplined' in TRIUMPHS
        assert 'pathfinder' in TRIUMPHS

    def test_all_4_have_same_tiers(self):
        """Tiers same as total per design choice 22.05.2026."""
        expected = [1_000, 5_000, 10_000, 50_000]
        for triumph_id in ('endurance', 'workhorse', 'disciplined', 'pathfinder'):
            assert TRIUMPHS[triumph_id]['tiers'] == expected
            assert TRIUMPHS[triumph_id]['category'] == 'energy'

    def test_endurance_hooks_all_6_event_types(self):
        """Endurance — total, должен hook'ать всё что spends energy."""
        hooks = TRIUMPHS['endurance']['event_hooks']
        assert 'work_start' in hooks
        assert 'work_extend' in hooks
        assert 'skill_train_start' in hooks
        assert 'adventure_start' in hooks
        assert 'item_repaired' in hooks
        assert 'item_crafted' in hooks

    def test_per_source_triumphs_only_their_events(self):
        """Per-source — только relevant events, не общие."""
        assert TRIUMPHS['workhorse']['event_hooks'] == ['work_start', 'work_extend']
        assert TRIUMPHS['disciplined']['event_hooks'] == ['skill_train_start']
        assert TRIUMPHS['pathfinder']['event_hooks'] == ['adventure_start']

    # ----- count_delta lambda reads cost_energy -----

    def test_count_delta_reads_cost_energy(self):
        """Lambda берёт payload['cost_energy']."""
        delta_fn = TRIUMPHS['endurance']['count_delta']
        assert delta_fn({'cost_energy': 50}) == 50
        assert delta_fn({'cost_energy': 0}) == 0
        assert delta_fn({}) == 0  # missing key → 0

    # ----- Event accumulation -----

    def test_endurance_accumulates_work_event(self):
        """Endurance counter растёт на cost_energy при work_start."""
        state = GameState.default_new_game()
        register_event(state, 'work_start', cost_energy=32, vacancy='watchman')
        assert state.triumphs['endurance']['count'] == 32
        # Workhorse тоже растёт (work_start hook).
        assert state.triumphs['workhorse']['count'] == 32
        # Disciplined / Pathfinder не растут (другие hooks).
        assert state.triumphs.get('disciplined', {}).get('count', 0) == 0
        assert state.triumphs.get('pathfinder', {}).get('count', 0) == 0

    def test_endurance_accumulates_training_event(self):
        """Skill training — Endurance + Disciplined растут."""
        state = GameState.default_new_game()
        register_event(state, 'skill_train_start', cost_energy=20, skill='stamina')
        assert state.triumphs['endurance']['count'] == 20
        assert state.triumphs['disciplined']['count'] == 20
        # Workhorse / Pathfinder не растут.
        assert state.triumphs.get('workhorse', {}).get('count', 0) == 0
        assert state.triumphs.get('pathfinder', {}).get('count', 0) == 0

    def test_endurance_accumulates_adventure_event(self):
        """Adventure — Endurance + Pathfinder растут."""
        state = GameState.default_new_game()
        register_event(state, 'adventure_start', cost_energy=150, name='walk_30k')
        assert state.triumphs['endurance']['count'] == 150
        assert state.triumphs['pathfinder']['count'] == 150

    def test_endurance_accumulates_forge_repair_event(self):
        """Forge repair тоже считается в total Endurance."""
        state = GameState.default_new_game()
        register_event(state, 'item_repaired', cost_energy=80, item_type='helmet')
        assert state.triumphs['endurance']['count'] == 80
        # Workhorse / Training / Adventure НЕ растут (forge — отдельная активность).
        assert state.triumphs.get('workhorse', {}).get('count', 0) == 0

    def test_endurance_tier_unlock(self):
        """1000 эн → Endurance tier 1 unlock."""
        state = GameState.default_new_game()
        # Накопим 1000 эн через несколько events.
        register_event(state, 'work_start', cost_energy=500, vacancy='watchman')
        register_event(state, 'adventure_start', cost_energy=500, name='walk_easy')
        assert state.triumphs['endurance']['count'] == 1000
        assert state.triumphs['endurance']['tier'] == 1

    def test_endurance_capstone_at_50k(self):
        """50k эн → Endurance tier 4 (capstone)."""
        state = GameState.default_new_game()
        unlocked = register_event(state, 'work_start', cost_energy=50_000, vacancy='watchman')
        assert state.triumphs['endurance']['tier'] == 4
        endurance_unlocks = [u for u in unlocked if u['triumph_id'] == 'endurance']
        assert any(u['is_capstone'] for u in endurance_unlocks)

    def test_missing_cost_energy_payload_no_increment(self):
        """Event без cost_energy (или 0) — counter не растёт."""
        state = GameState.default_new_game()
        register_event(state, 'work_start', vacancy='watchman')  # no cost_energy
        assert state.triumphs.get('endurance', {}).get('count', 0) == 0
        register_event(state, 'work_start', cost_energy=0, vacancy='watchman')  # 0 explicit
        assert state.triumphs.get('endurance', {}).get('count', 0) == 0


# ===========================================================================
# 4.62.1.2 + 4.62.1.3 — Adventures (Adventurer + 7 per-walk)
# ===========================================================================

class TestAdventureTriumphs:
    """🗺 Adventures — metric-based через state.adventure.counters."""

    PER_WALK = (
        ('stroller', 'walk_easy'),
        ('hiker', 'walk_normal'),
        ('trekker', 'walk_hard'),
        ('roamer', 'walk_15k'),
        ('voyager', 'walk_20k'),
        ('explorer', 'walk_25k'),
        ('conqueror', 'walk_30k'),
    )

    EXPECTED_TIERS = [10, 50, 100, 500, 1000]

    # ----- Catalog structure -----

    def test_all_8_in_catalog(self):
        assert 'adventurer' in TRIUMPHS
        for triumph_id, _ in self.PER_WALK:
            assert triumph_id in TRIUMPHS

    def test_all_8_same_tiers_and_category(self):
        """Все одинаковые [10/50/100/500/1000], category=adventures."""
        for triumph_id in ('adventurer', *(t for t, _ in self.PER_WALK)):
            spec = TRIUMPHS[triumph_id]
            assert spec['tiers'] == self.EXPECTED_TIERS
            assert spec['category'] == 'adventures'

    def test_all_8_are_metric_based(self):
        """Все 8 metric-based (event_hooks отсутствует)."""
        for triumph_id in ('adventurer', *(t for t, _ in self.PER_WALK)):
            spec = TRIUMPHS[triumph_id]
            assert 'metric' in spec
            assert 'event_hooks' not in spec

    # ----- Metric lambdas -----

    def test_adventurer_metric_sums_all_counters(self):
        """Adventurer = sum of all 7 per-walk counters."""
        state = GameState.default_new_game()
        state.adventure.counters = {
            'walk_easy': 10, 'walk_normal': 5, 'walk_hard': 3,
            'walk_15k': 2, 'walk_20k': 1, 'walk_25k': 0, 'walk_30k': 0,
        }
        assert TRIUMPHS['adventurer']['metric'](state) == 21

    def test_per_walk_metrics_read_correct_counter(self):
        """Каждый per-walk triumph читает свой counter."""
        state = GameState.default_new_game()
        state.adventure.counters = {
            'walk_easy': 11, 'walk_normal': 22, 'walk_hard': 33,
            'walk_15k': 44, 'walk_20k': 55, 'walk_25k': 66, 'walk_30k': 77,
        }
        expected = {
            'stroller': 11, 'hiker': 22, 'trekker': 33, 'roamer': 44,
            'voyager': 55, 'explorer': 66, 'conqueror': 77,
        }
        for triumph_id, walk_key in self.PER_WALK:
            assert TRIUMPHS[triumph_id]['metric'](state) == expected[triumph_id]

    # ----- Unlocks -----

    def test_adventurer_no_unlock_below_first_tier(self):
        """sum=5 → no unlock (tier 1 = 10)."""
        state = GameState.default_new_game()
        state.adventure.counters['walk_easy'] = 5
        register_event(state, 'work_done', hours=1)
        assert state.triumphs.get('adventurer', {}).get('tier', 0) == 0

    def test_adventurer_unlock_tier_1(self):
        """sum=10 → tier 1."""
        state = GameState.default_new_game()
        state.adventure.counters['walk_easy'] = 10
        register_event(state, 'work_done', hours=1)
        assert state.triumphs['adventurer']['tier'] == 1

    def test_adventurer_multiple_tiers_at_once(self):
        """sum=120 (10 + 50 + 100 thresholds reached, not 500) → tier 3."""
        state = GameState.default_new_game()
        state.adventure.counters = {
            'walk_easy': 50, 'walk_normal': 30, 'walk_hard': 20,
            'walk_15k': 10, 'walk_20k': 5, 'walk_25k': 3, 'walk_30k': 2,
        }  # sum=120
        unlocked = register_event(state, 'work_done', hours=1)
        adv_unlocks = [u for u in unlocked if u['triumph_id'] == 'adventurer']
        assert len(adv_unlocks) == 3
        assert state.triumphs['adventurer']['tier'] == 3
        assert not any(u['is_capstone'] for u in adv_unlocks)

    def test_adventurer_capstone_at_1000(self):
        """sum=1000 → tier 5 (capstone)."""
        state = GameState.default_new_game()
        state.adventure.counters['walk_easy'] = 1000
        unlocked = register_event(state, 'work_done', hours=1)
        adv_unlocks = [u for u in unlocked if u['triumph_id'] == 'adventurer']
        assert state.triumphs['adventurer']['tier'] == 5
        assert adv_unlocks[-1]['is_capstone'] is True

    def test_per_walk_unlock_isolated(self):
        """walk_30k=10 → conqueror tier 1 unlock, остальные per-walk не растут."""
        state = GameState.default_new_game()
        state.adventure.counters['walk_30k'] = 10
        register_event(state, 'work_done', hours=1)
        assert state.triumphs['conqueror']['tier'] == 1
        # Stroller etc — не unlocked (counters не задеты).
        for triumph_id, _ in self.PER_WALK:
            if triumph_id == 'conqueror':
                continue
            assert state.triumphs.get(triumph_id, {}).get('tier', 0) == 0

    def test_per_walk_capstone_at_1000(self):
        """walk_easy=1000 → stroller tier 5 (capstone)."""
        state = GameState.default_new_game()
        state.adventure.counters['walk_easy'] = 1000
        unlocked = register_event(state, 'work_done', hours=1)
        stroller_unlocks = [u for u in unlocked if u['triumph_id'] == 'stroller']
        assert state.triumphs['stroller']['tier'] == 5
        assert stroller_unlocks[-1]['is_capstone'] is True

    def test_init_metric_check_auto_unlocks_on_existing_state(self):
        """Симулирует existing player: counters накоплены → init_metric_check
        auto-unlock'ает соответствующие triumph'ы без любых events."""
        from triumphs import init_metric_check
        state = GameState.default_new_game()
        state.adventure.counters = {
            'walk_easy': 50, 'walk_normal': 12, 'walk_hard': 5,
            'walk_15k': 3, 'walk_20k': 2, 'walk_25k': 1, 'walk_30k': 0,
        }  # sum=73
        unlocked = init_metric_check(state)
        # Adventurer sum=73 → tier 2 (10, 50).
        assert state.triumphs['adventurer']['tier'] == 2
        # Stroller (walk_easy=50) → tier 2 (10, 50).
        assert state.triumphs['stroller']['tier'] == 2
        # Hiker (walk_normal=12) → tier 1 (10).
        assert state.triumphs['hiker']['tier'] == 1
        # Trekker (walk_hard=5) → tier 0 (no unlock).
        assert state.triumphs.get('trekker', {}).get('tier', 0) == 0
        # Sanity: на каждом unlocked triumph'е есть запись в unlocked list.
        triumph_ids = {u['triumph_id'] for u in unlocked}
        assert 'adventurer' in triumph_ids
        assert 'stroller' in triumph_ids
        assert 'hiker' in triumph_ids


# ===========================================================================
# 4.62.1.6 — Gym / Skill Mastery (20 per-skill + Skill Master aggregate)
# ===========================================================================

class TestGymTriumphs:
    """🏋 Gym — 20 metric-based per-skill triumphs + 1 aggregate Skill Master."""

    PER_SKILL_TIERS = [10, 15, 20, 25, 30]
    AGGREGATE_TIERS = [50, 100, 250, 500, 1000]

    def test_all_20_per_skill_in_catalog(self):
        from triumphs_data import _GYM_SKILL_FIELDS
        assert len(_GYM_SKILL_FIELDS) == 20
        for field in _GYM_SKILL_FIELDS:
            assert field in TRIUMPHS, f'Per-skill triumph {field!r} missing'

    def test_skill_master_in_catalog(self):
        assert 'skill_master' in TRIUMPHS
        spec = TRIUMPHS['skill_master']
        assert spec['name'] == 'Skill Master'
        assert spec['category'] == 'gym'
        assert spec['tiers'] == self.AGGREGATE_TIERS
        assert 'metric' in spec

    def test_all_21_share_category_and_are_metric_based(self):
        from triumphs_data import _GYM_SKILL_FIELDS
        for triumph_id in (*_GYM_SKILL_FIELDS, 'skill_master'):
            spec = TRIUMPHS[triumph_id]
            assert spec['category'] == 'gym'
            assert 'metric' in spec
            assert 'event_hooks' not in spec

    def test_per_skill_tiers_consistent(self):
        from triumphs_data import _GYM_SKILL_FIELDS
        for field in _GYM_SKILL_FIELDS:
            assert TRIUMPHS[field]['tiers'] == self.PER_SKILL_TIERS

    def test_per_skill_metric_reads_correct_field(self):
        """Каждый per-skill metric читает state.gym.<field>."""
        from triumphs_data import _GYM_SKILL_FIELDS
        state = GameState.default_new_game()
        # Уникальное значение для каждого field — поймаем wrong-getattr.
        for i, field in enumerate(_GYM_SKILL_FIELDS, start=1):
            setattr(state.gym, field, i)
        for i, field in enumerate(_GYM_SKILL_FIELDS, start=1):
            assert TRIUMPHS[field]['metric'](state) == i, f'{field} lambda читает не свой field'

    def test_per_skill_no_unlock_below_first_tier(self):
        """Stamina=5 → no unlock (tier 1=10)."""
        state = GameState.default_new_game()
        state.gym.stamina = 5
        register_event(state, 'work_done', hours=1)
        assert state.triumphs.get('stamina', {}).get('tier', 0) == 0

    def test_per_skill_unlock_tier_1(self):
        """Stamina=10 → tier 1."""
        state = GameState.default_new_game()
        state.gym.stamina = 10
        register_event(state, 'work_done', hours=1)
        assert state.triumphs['stamina']['tier'] == 1

    def test_per_skill_capstone_at_30(self):
        """Luck=30 → tier 5 (capstone)."""
        state = GameState.default_new_game()
        state.gym.luck_skill = 30
        unlocked = register_event(state, 'work_done', hours=1)
        luck_unlocks = [u for u in unlocked if u['triumph_id'] == 'luck_skill']
        assert state.triumphs['luck_skill']['tier'] == 5
        assert luck_unlocks[-1]['is_capstone'] is True

    def test_per_skill_multiple_tiers_at_once(self):
        """Stamina=18 → tiers 1+2 (10, 15)."""
        state = GameState.default_new_game()
        state.gym.stamina = 18
        unlocked = register_event(state, 'work_done', hours=1)
        stamina_unlocks = [u for u in unlocked if u['triumph_id'] == 'stamina']
        assert len(stamina_unlocks) == 2
        assert state.triumphs['stamina']['tier'] == 2

    # ----- Skill Master aggregate -----

    def test_skill_master_metric_sums_all_20(self):
        from triumphs_data import _GYM_SKILL_FIELDS
        state = GameState.default_new_game()
        # +1 в каждый skill → sum=20.
        for field in _GYM_SKILL_FIELDS:
            setattr(state.gym, field, 1)
        assert TRIUMPHS['skill_master']['metric'](state) == 20

    def test_skill_master_sums_correctly_with_varied_levels(self):
        state = GameState.default_new_game()
        state.gym.stamina = 18
        state.gym.energy_max_skill = 15
        state.gym.luck_skill = 12
        # Остальные = 0. Sum = 45.
        assert TRIUMPHS['skill_master']['metric'](state) == 45

    def test_skill_master_no_unlock_below_first_tier(self):
        """Sum=49 → no unlock (tier 1=50)."""
        state = GameState.default_new_game()
        state.gym.stamina = 30
        state.gym.luck_skill = 19  # 30+19=49
        register_event(state, 'work_done', hours=1)
        assert state.triumphs.get('skill_master', {}).get('tier', 0) == 0

    def test_skill_master_unlock_tier_2_at_player_snapshot(self):
        """Симуляция реального snapshot'а игрока (22.05.2026, sum=133): tier 2
        backfill'ится через init_metric_check без любых events."""
        from triumphs import init_metric_check
        state = GameState.default_new_game()
        state.gym.stamina = 18
        state.gym.energy_max_skill = 15
        state.gym.energy_regen_skill = 3
        state.gym.speed_skill = 14
        state.gym.luck_skill = 12
        state.gym.move_optimization_adventure = 9
        state.gym.move_optimization_gym = 13
        state.gym.move_optimization_work = 16
        state.gym.energy_optimization_gym = 5
        state.gym.neatness_in_using_things = 13
        state.gym.money_saving = 2
        state.gym.earnings_boost = 2
        state.gym.inspiration = 7
        state.gym.backpack_skill = 4
        # Sum=133.
        assert TRIUMPHS['skill_master']['metric'](state) == 133
        init_metric_check(state)
        # Tiers 50 + 100 unlocked, не 250.
        assert state.triumphs['skill_master']['tier'] == 2

    def test_skill_master_capstone_at_1000(self):
        from triumphs_data import _GYM_SKILL_FIELDS
        state = GameState.default_new_game()
        for field in _GYM_SKILL_FIELDS:
            setattr(state.gym, field, 50)  # sum=1000
        unlocked = register_event(state, 'work_done', hours=1)
        sm_unlocks = [u for u in unlocked if u['triumph_id'] == 'skill_master']
        assert state.triumphs['skill_master']['tier'] == 5
        assert sm_unlocks[-1]['is_capstone'] is True


# ===========================================================================
# 4.62.1.5 — Work / Hard Worker (1 aggregate + 4 per-vacancy)
# ===========================================================================

class TestWorkTriumphs:
    """🏭 Work — event-based через work_done payload (hours + vacancy)."""

    EXPECTED_TIERS = [100, 500, 1000, 5000, 10000]
    PER_VACANCY = (
        ('watchman', 'watchman'),
        ('factory', 'factory'),
        ('courier_foot', 'courier_foot'),
        ('forwarder', 'forwarder'),
    )

    def test_all_5_in_catalog(self):
        assert 'hard_worker' in TRIUMPHS
        for triumph_id, _ in self.PER_VACANCY:
            assert triumph_id in TRIUMPHS

    def test_all_5_share_category_tiers_and_hook(self):
        for triumph_id in ('hard_worker', *(t for t, _ in self.PER_VACANCY)):
            spec = TRIUMPHS[triumph_id]
            assert spec['category'] == 'work'
            assert spec['tiers'] == self.EXPECTED_TIERS
            assert spec['event_hooks'] == ['work_done']
            # All event-based, не metric-based.
            assert 'metric' not in spec

    def test_hard_worker_no_filter(self):
        """Aggregate без event_filter — считает все vacancy."""
        assert 'event_filter' not in TRIUMPHS['hard_worker']

    def test_per_vacancy_filters_correct(self):
        """Каждый per-vacancy имеет event_filter по своему vacancy key."""
        for triumph_id, vacancy_key in self.PER_VACANCY:
            spec = TRIUMPHS[triumph_id]
            assert 'event_filter' in spec
            # Filter accepts matching vacancy.
            assert spec['event_filter']({'vacancy': vacancy_key}) is True
            # Filter rejects other vacancies.
            other = 'forwarder' if vacancy_key != 'forwarder' else 'watchman'
            assert spec['event_filter']({'vacancy': other}) is False

    # ----- Counter accumulation -----

    def test_hard_worker_accumulates_all_vacancies(self):
        """Hard Worker считает hours по всем 4 vacancies."""
        state = GameState.default_new_game()
        register_event(state, 'work_done', hours=50, vacancy='watchman')
        register_event(state, 'work_done', hours=30, vacancy='factory')
        register_event(state, 'work_done', hours=20, vacancy='forwarder')
        assert state.triumphs['hard_worker']['count'] == 100

    def test_per_vacancy_isolated_count(self):
        """Per-vacancy considers только свои events."""
        state = GameState.default_new_game()
        register_event(state, 'work_done', hours=100, vacancy='watchman')
        register_event(state, 'work_done', hours=50, vacancy='factory')
        assert state.triumphs['watchman']['count'] == 100
        assert state.triumphs['factory']['count'] == 50
        # Courier / Forwarder не получили events.
        assert state.triumphs.get('courier_foot', {}).get('count', 0) == 0
        assert state.triumphs.get('forwarder', {}).get('count', 0) == 0

    # ----- Tier unlocks -----

    def test_hard_worker_no_unlock_below_first_tier(self):
        """99 ч → no unlock (tier 1=100)."""
        state = GameState.default_new_game()
        register_event(state, 'work_done', hours=99, vacancy='watchman')
        assert state.triumphs.get('hard_worker', {}).get('tier', 0) == 0

    def test_hard_worker_unlock_tier_1_at_100(self):
        state = GameState.default_new_game()
        register_event(state, 'work_done', hours=100, vacancy='watchman')
        assert state.triumphs['hard_worker']['tier'] == 1

    def test_hard_worker_player_snapshot_unlocks_tier_3(self):
        """Real-world симуляция 22.05.2026: 1109 ч watchman (637 завершённых +
        472 pending после finalize) → tier 3 (1000) unlock."""
        state = GameState.default_new_game()
        register_event(state, 'work_done', hours=637, vacancy='watchman')
        register_event(state, 'work_done', hours=472, vacancy='watchman')
        assert state.triumphs['hard_worker']['count'] == 1109
        assert state.triumphs['hard_worker']['tier'] == 3
        # Watchman per-vacancy тоже tier 3 (тот же threshold, всё watchman).
        assert state.triumphs['watchman']['tier'] == 3

    def test_per_vacancy_capstone_at_10k(self):
        state = GameState.default_new_game()
        unlocked = register_event(state, 'work_done', hours=10_000, vacancy='forwarder')
        forwarder_unlocks = [u for u in unlocked if u['triumph_id'] == 'forwarder']
        assert state.triumphs['forwarder']['tier'] == 5
        assert forwarder_unlocks[-1]['is_capstone'] is True

    def test_missing_hours_payload_no_increment(self):
        """Event без hours (или 0) — counter не растёт."""
        state = GameState.default_new_game()
        register_event(state, 'work_done', vacancy='watchman')  # no hours
        assert state.triumphs.get('hard_worker', {}).get('count', 0) == 0
        register_event(state, 'work_done', hours=0, vacancy='watchman')  # 0
        assert state.triumphs.get('hard_worker', {}).get('count', 0) == 0

    def test_aggregate_unlocks_when_split_across_vacancies(self):
        """Hard Worker capstone достигается даже если grind распределён."""
        state = GameState.default_new_game()
        register_event(state, 'work_done', hours=3000, vacancy='watchman')
        register_event(state, 'work_done', hours=3000, vacancy='factory')
        register_event(state, 'work_done', hours=2000, vacancy='courier_foot')
        register_event(state, 'work_done', hours=2000, vacancy='forwarder')
        # Sum = 10_000 → Hard Worker capstone.
        assert state.triumphs['hard_worker']['tier'] == 5
        # Но per-vacancy capstone не достигнут (no single vacancy hit 10k).
        for triumph_id, _ in self.PER_VACANCY:
            assert state.triumphs.get(triumph_id, {}).get('tier', 0) < 5


# ===========================================================================
# 4.62.1.5.1 — Iron Worker (longest single shift)
# ===========================================================================

class TestIronWorker:
    """🏭 Iron Worker — metric-based, state.work.longest_shift_hours."""

    EXPECTED_TIERS = [24, 72, 168, 336, 720]

    def test_in_catalog(self):
        assert 'iron_worker' in TRIUMPHS
        spec = TRIUMPHS['iron_worker']
        assert spec['name'] == 'Iron Worker'
        assert spec['category'] == 'work'
        assert spec['tiers'] == self.EXPECTED_TIERS
        assert 'metric' in spec
        assert 'event_hooks' not in spec

    def test_metric_reads_longest_shift_field(self):
        state = GameState.default_new_game()
        state.work.longest_shift_hours = 200
        assert TRIUMPHS['iron_worker']['metric'](state) == 200

    def test_no_unlock_below_first_tier(self):
        """23h → no unlock (tier 1 = 24h)."""
        state = GameState.default_new_game()
        state.work.longest_shift_hours = 23
        register_event(state, 'work_done', hours=1)
        assert state.triumphs.get('iron_worker', {}).get('tier', 0) == 0

    def test_unlock_tier_1_at_24h(self):
        state = GameState.default_new_game()
        state.work.longest_shift_hours = 24
        register_event(state, 'work_done', hours=1)
        assert state.triumphs['iron_worker']['tier'] == 1

    def test_player_snapshot_472h_unlocks_tier_4(self):
        """Real player scenario: 472h текущая активная watchman смена → после
        finalize state.work.longest_shift_hours = 472 → Iron Worker tier 4
        (336h passed, 720h not yet)."""
        state = GameState.default_new_game()
        state.work.longest_shift_hours = 472
        register_event(state, 'work_done', hours=1)
        assert state.triumphs['iron_worker']['tier'] == 4

    def test_capstone_at_720h(self):
        """720h (1 month) → tier 5 capstone."""
        state = GameState.default_new_game()
        state.work.longest_shift_hours = 720
        unlocked = register_event(state, 'work_done', hours=1)
        iw_unlocks = [u for u in unlocked if u['triumph_id'] == 'iron_worker']
        assert state.triumphs['iron_worker']['tier'] == 5
        assert iw_unlocks[-1]['is_capstone'] is True

    def test_metric_does_not_decrease(self):
        """max-tracking semantic — поле longest_shift_hours только растёт через
        work.py:work_check_done hook. Metric читает напрямую — если кто-то
        уменьшит поле (через testing/migration), triumph не «откатит» tier
        (engine не unlock'ает обратно, только проверяет вперёд)."""
        state = GameState.default_new_game()
        state.work.longest_shift_hours = 100  # tier 2
        register_event(state, 'work_done', hours=1)
        assert state.triumphs['iron_worker']['tier'] == 2
        # Кто-то снизил поле — tier не должен откатиться (idempotent forward).
        state.work.longest_shift_hours = 50
        register_event(state, 'work_done', hours=1)
        assert state.triumphs['iron_worker']['tier'] == 2  # remembered


# ===========================================================================
# 4.62.1.8 — Veteran (Progression / Level)
# ===========================================================================

class TestVeteran:
    """⭐ Veteran — metric-based, state.char_level.level. Tiers 5/10/15/20/25/30.
    С 0.2.7k level-кэп = 30 (CharLevel.MAX_LEVEL) — все тиры достижимы."""

    def test_veteran_in_catalog(self):
        assert 'veteran' in TRIUMPHS
        spec = TRIUMPHS['veteran']
        assert spec['name'] == 'Veteran'
        assert spec['category'] == 'progression'
        assert spec['tiers'] == [5, 10, 15, 20, 25, 30]
        assert 'metric' in spec
        assert 'event_hooks' not in spec

    def test_veteran_metric_reads_char_level(self):
        state = GameState.default_new_game()
        state.char_level.level = 7
        assert TRIUMPHS['veteran']['metric'](state) == 7

    def test_veteran_no_unlock_below_first_tier(self):
        """level 4 → no unlock (tier 1 = 5)."""
        state = GameState.default_new_game()
        state.char_level.level = 4
        register_event(state, 'level_up', from_level=3, to_level=4)
        assert state.triumphs.get('veteran', {}).get('tier', 0) == 0

    def test_veteran_unlock_tier_1_at_level_5(self):
        state = GameState.default_new_game()
        state.char_level.level = 5
        register_event(state, 'level_up', from_level=4, to_level=5)
        assert state.triumphs['veteran']['tier'] == 1

    def test_veteran_unlock_multiple_tiers_at_level_10(self):
        """level 10 → tiers 5 и 10 (2 tier'а), capstone (30) ещё нет."""
        state = GameState.default_new_game()
        state.char_level.level = 10
        unlocked = register_event(state, 'level_up', from_level=9, to_level=10)
        vet = [u for u in unlocked if u['triumph_id'] == 'veteran']
        assert len(vet) == 2
        assert state.triumphs['veteran']['tier'] == 2
        assert not any(u['is_capstone'] for u in vet)

    def test_veteran_capstone_at_level_30(self):
        """level 30 (кэп уровней, CharLevel.MAX_LEVEL) → все 6 tier'ов,
        последний — capstone. Тир и кэп не должны разъехаться."""
        from level import CharLevel
        assert TRIUMPHS['veteran']['tiers'][-1] == CharLevel.MAX_LEVEL
        state = GameState.default_new_game()
        state.char_level.level = CharLevel.MAX_LEVEL
        unlocked = register_event(state, 'level_up', from_level=29, to_level=30)
        vet = [u for u in unlocked if u['triumph_id'] == 'veteran']
        assert len(vet) == 6
        assert state.triumphs['veteran']['tier'] == 6
        assert vet[-1]['is_capstone'] is True

    def test_progression_category_and_seal_exist(self):
        from triumphs_data import CATEGORIES, SEALS
        assert 'progression' in CATEGORIES
        assert SEALS['progression']['name'] == 'Veteran'


# ===========================================================================
# 4.62.1.7 — Drops (Collector + per-grade)
# ===========================================================================

class TestDropTriumphs:
    """💎 Drops — event-based. Считаем drop / drop_pending / drop_force_sold
    (момент дропа). Collector — все грейды, 5 per-grade — фильтр по grade."""

    _IDS = ['collector', 'drops_c', 'drops_b', 'drops_a', 'drops_s', 'drops_s_plus']

    def test_all_6_in_catalog(self):
        for tid in self._IDS:
            assert tid in TRIUMPHS, tid
            spec = TRIUMPHS[tid]
            assert spec['category'] == 'drops'
            assert spec['tiers'] == [10, 50, 100, 250, 500, 1000]
            assert spec['event_hooks'] == ['drop', 'drop_pending', 'drop_force_sold']
            assert 'metric' not in spec

    def test_collector_counts_all_grades_and_all_events(self):
        state = GameState.default_new_game()
        register_event(state, 'drop', grade='c-grade')
        register_event(state, 'drop_pending', grade='s-grade')
        register_event(state, 'drop_force_sold', grade='a-grade')
        assert state.triumphs['collector']['count'] == 3

    def test_per_grade_filter(self):
        state = GameState.default_new_game()
        register_event(state, 'drop', grade='c-grade')
        register_event(state, 'drop', grade='c-grade')
        register_event(state, 'drop', grade='s+grade')
        assert state.triumphs['drops_c']['count'] == 2
        assert state.triumphs['drops_s_plus']['count'] == 1
        # b-grade не трогали — счётчик не создан / 0.
        assert state.triumphs.get('drops_b', {}).get('count', 0) == 0

    def test_grade_counts_across_three_events(self):
        """Один и тот же grade через pending / force_sold тоже считается."""
        state = GameState.default_new_game()
        for ev in ['drop', 'drop_pending', 'drop_force_sold']:
            register_event(state, ev, grade='b-grade')
        assert state.triumphs['drops_b']['count'] == 3
        assert state.triumphs['collector']['count'] == 3

    def test_resolved_events_not_counted(self):
        """drop_auto_collected / drop_resolved_* — разрешение уже посчитанного
        pending, НЕ должны инкрементить (иначе двойной счёт)."""
        state = GameState.default_new_game()
        register_event(state, 'drop_auto_collected', grade='c-grade')
        register_event(state, 'drop_resolved_sell_new', grade='c-grade')
        register_event(state, 'drop_resolved_sell_existing', grade='c-grade')
        assert state.triumphs.get('collector', {}).get('count', 0) == 0
        assert state.triumphs.get('drops_c', {}).get('count', 0) == 0

    def test_collector_tier_unlock_at_10(self):
        state = GameState.default_new_game()
        for _ in range(10):
            register_event(state, 'drop', grade='c-grade')
        assert state.triumphs['collector']['tier'] == 1
        assert state.triumphs['drops_c']['tier'] == 1

    def test_drops_seal_exists(self):
        from triumphs_data import SEALS, CATEGORIES
        assert 'drops' in CATEGORIES
        assert SEALS['drops']['name'] == 'Treasure Hunter'


# ===========================================================================
# 4.62.1.1.1 — Wayfarer (Steps: реально пройденные)
# ===========================================================================

class TestWayfarer:
    """🏃 Wayfarer — metric-based, state.steps.total_walked (реально пройденные,
    forward-only). Те же тиры что Marathoner, но другая метрика."""

    def test_wayfarer_in_catalog(self):
        spec = TRIUMPHS['wayfarer']
        assert spec['name'] == 'Wayfarer'
        assert spec['category'] == 'steps'
        assert spec['tiers'] == [100_000, 500_000, 1_000_000, 5_000_000, 10_000_000]
        assert 'metric' in spec
        assert 'event_hooks' not in spec

    def test_wayfarer_metric_reads_total_walked(self):
        state = GameState.default_new_game()
        state.steps.total_walked = 123_456
        assert TRIUMPHS['wayfarer']['metric'](state) == 123_456

    def test_wayfarer_independent_from_marathoner(self):
        """total_used (потрачено) и total_walked (пройдено) — разные метрики."""
        state = GameState.default_new_game()
        state.steps.total_used = 2_000_000   # потрачено много (бонусы)
        state.steps.total_walked = 600_000   # реально нашагал меньше
        register_event(state, 'new_day')
        assert state.triumphs['marathoner']['tier'] == 3  # 100k/500k/1M
        assert state.triumphs['wayfarer']['tier'] == 2     # 100k/500k

    def test_wayfarer_capstone_at_10m(self):
        state = GameState.default_new_game()
        state.steps.total_walked = 10_000_000
        unlocked = register_event(state, 'new_day')
        wf = [u for u in unlocked if u['triumph_id'] == 'wayfarer']
        assert state.triumphs['wayfarer']['tier'] == 5
        assert wf[-1]['is_capstone'] is True


# ===========================================================================
# 4.62.1.12 — Investor (Money spent on Gym)
# ===========================================================================

class TestInvestor:
    """💰 Investor — event-based accumulator: cost_money из skill_train_start."""

    def test_investor_in_catalog(self):
        spec = TRIUMPHS['investor']
        assert spec['name'] == 'Investor'
        assert spec['category'] == 'money'
        assert spec['tiers'] == [1_000, 10_000, 50_000, 250_000, 1_000_000]
        assert spec['event_hooks'] == ['skill_train_start']
        assert 'metric' not in spec

    def test_investor_count_delta_reads_cost_money(self):
        assert TRIUMPHS['investor']['count_delta']({'cost_money': 150}) == 150
        assert TRIUMPHS['investor']['count_delta']({}) == 0  # graceful

    def test_investor_accumulates_across_trainings(self):
        state = GameState.default_new_game()
        register_event(state, 'skill_train_start', skill='stamina', cost_money=300)
        register_event(state, 'skill_train_start', skill='luck_skill', cost_money=700)
        assert state.triumphs['investor']['count'] == 1000

    def test_investor_only_skill_train_start(self):
        """Другие события (work_start с cost_money) не считаются."""
        state = GameState.default_new_game()
        register_event(state, 'work_start', cost_money=500)
        assert state.triumphs.get('investor', {}).get('count', 0) == 0

    def test_investor_tier_unlock_at_1000(self):
        state = GameState.default_new_game()
        register_event(state, 'skill_train_start', skill='stamina', cost_money=1000)
        assert state.triumphs['investor']['tier'] == 1


# ===========================================================================
# 4.62.1.9 (part) — Dedicated (Total days played)
# ===========================================================================

class TestDedicated:
    """🔥 Dedicated — metric-based, state.days_played (уникальные активные дни)."""

    def test_dedicated_in_catalog(self):
        spec = TRIUMPHS['dedicated']
        assert spec['name'] == 'Dedicated'
        assert spec['category'] == 'streak'
        assert spec['tiers'] == [1, 7, 31, 184, 365]
        assert 'metric' in spec
        assert 'event_hooks' not in spec

    def test_dedicated_metric_reads_days_played(self):
        state = GameState.default_new_game()
        state.days_played = 42
        assert TRIUMPHS['dedicated']['metric'](state) == 42

    def test_dedicated_unlock_tier_1_at_one_day(self):
        state = GameState.default_new_game()
        state.days_played = 1
        register_event(state, 'new_day')
        assert state.triumphs['dedicated']['tier'] == 1

    def test_dedicated_capstone_at_365(self):
        state = GameState.default_new_game()
        state.days_played = 365
        unlocked = register_event(state, 'new_day')
        d = [u for u in unlocked if u['triumph_id'] == 'dedicated']
        assert state.triumphs['dedicated']['tier'] == 5
        assert d[-1]['is_capstone'] is True


# ===========================================================================
# 4.62.1.9 (part) — On Fire (Daily streak record)
# ===========================================================================

class TestOnFire:
    """🔥 On Fire — metric-based, state.steps.daily_streak_record (макс стрик 10k+)."""

    def test_on_fire_in_catalog(self):
        spec = TRIUMPHS['on_fire']
        assert spec['name'] == 'On Fire'
        assert spec['category'] == 'streak'
        assert spec['tiers'] == [3, 7, 14, 21, 31]
        assert 'metric' in spec

    def test_on_fire_metric_reads_streak_record(self):
        state = GameState.default_new_game()
        state.steps.daily_streak_record = 10
        assert TRIUMPHS['on_fire']['metric'](state) == 10

    def test_on_fire_unlock_tier_1_at_3(self):
        state = GameState.default_new_game()
        state.steps.daily_streak_record = 3
        register_event(state, 'new_day')
        assert state.triumphs['on_fire']['tier'] == 1

    def test_on_fire_capstone_at_31(self):
        state = GameState.default_new_game()
        state.steps.daily_streak_record = 31
        unlocked = register_event(state, 'new_day')
        f = [u for u in unlocked if u['triumph_id'] == 'on_fire']
        assert state.triumphs['on_fire']['tier'] == 5
        assert f[-1]['is_capstone'] is True


# ===========================================================================
# 4.62.1.11 (part) — Restorer (Forge: восстановленное quality)
# ===========================================================================

class TestRestorer:
    """🔨 Restorer — event-based accumulator: восстановленные очки quality
    (to_quality − from_quality) из item_repaired. НЕ число ремонтов."""

    def test_restorer_in_catalog(self):
        spec = TRIUMPHS['restorer']
        assert spec['name'] == 'Restorer'
        assert spec['category'] == 'forge'
        assert spec['tiers'] == [25, 50, 100, 500, 1000]
        assert spec['event_hooks'] == ['item_repaired']
        assert 'metric' not in spec

    def test_restorer_count_delta_is_quality_restored(self):
        # 4.60 — count_delta БЕЗ округления (forge_repair_quality даёт дробный
        # буск, точность важна для прогресса триумфа).
        cd = TRIUMPHS['restorer']['count_delta']
        assert cd({'from_quality': 0.0, 'to_quality': 100.0}) == 100.0  # полный
        assert cd({'from_quality': 50.5, 'to_quality': 80.3}) == pytest.approx(29.8)  # дробный
        assert cd({}) == 0                                             # graceful

    def test_restorer_accumulates_quality(self):
        state = GameState.default_new_game()
        register_event(state, 'item_repaired', from_quality=0.0, to_quality=100.0)
        register_event(state, 'item_repaired', from_quality=60.0, to_quality=100.0)
        assert state.triumphs['restorer']['count'] == 140  # 100 + 40

    def test_restorer_tier_unlock_at_25(self):
        state = GameState.default_new_game()
        register_event(state, 'item_repaired', from_quality=0.0, to_quality=25.0)
        assert state.triumphs['restorer']['tier'] == 1

    def test_restorer_capstone_at_1000(self):
        state = GameState.default_new_game()
        for _ in range(10):  # 10 полных ремонтов 0→100 = 1000 очков
            register_event(state, 'item_repaired', from_quality=0.0, to_quality=100.0)
        assert state.triumphs['restorer']['count'] == 1000
        assert state.triumphs['restorer']['tier'] == 5

    def test_restorer_forge_category_exists(self):
        from triumphs_data import CATEGORIES
        assert 'forge' in CATEGORIES


class TestCrafter:
    """🔨 Crafter — event-based счётчик скрафченных предметов (4.62.1.11).
    Каждый item_crafted = +1 (крафт даёт ровно 1 предмет). Без seal."""

    def test_crafter_in_catalog(self):
        spec = TRIUMPHS['crafter']
        assert spec['name'] == 'Crafter'
        assert spec['category'] == 'forge'
        assert spec['tiers'] == [5, 10, 25, 50, 100]
        assert spec['event_hooks'] == ['item_crafted']
        assert 'metric' not in spec

    def test_crafter_count_delta_is_one_per_craft(self):
        cd = TRIUMPHS['crafter']['count_delta']
        assert cd({'to_grade': 's-grade'}) == 1
        assert cd({}) == 1  # +1 независимо от payload

    def test_crafter_accumulates_per_craft(self):
        state = GameState.default_new_game()
        for _ in range(3):
            register_event(state, 'item_crafted', to_grade='b-grade')
        assert state.triumphs['crafter']['count'] == 3

    def test_crafter_tier_unlock_at_5(self):
        state = GameState.default_new_game()
        for _ in range(5):
            register_event(state, 'item_crafted', to_grade='b-grade')
        assert state.triumphs['crafter']['tier'] == 1

    def test_crafter_capstone_at_100(self):
        state = GameState.default_new_game()
        for _ in range(100):
            register_event(state, 'item_crafted', to_grade='a-grade')
        assert state.triumphs['crafter']['count'] == 100
        assert state.triumphs['crafter']['tier'] == 5

    def test_forge_category_has_no_seal(self):
        """Решение 28.05.2026 — у категории forge нет seal."""
        from triumphs_data import SEALS
        assert 'forge' not in SEALS


class TestCapitalist:
    """🏦 Capitalist — metric-based: всего заработано процентов по вкладу
    (bank.total_interest_earned, += в accrue_deposit). Forward-only, не
    сбрасывается на снятии. Tiers [100, 500, 1000, 5000, 10000]. Без seal."""

    def test_capitalist_in_catalog(self):
        spec = TRIUMPHS['capitalist']
        assert spec['name'] == 'Capitalist'
        assert spec['category'] == 'bank'
        assert spec['tiers'] == [100, 500, 1000, 5000, 10000]
        assert 'metric' in spec
        assert 'event_hooks' not in spec

    def test_capitalist_metric_reads_total_interest_earned(self):
        state = GameState.default_new_game()
        state.bank.total_interest_earned = 1234.56
        assert TRIUMPHS['capitalist']['metric'](state) == 1234  # int-cast

    def test_capitalist_accrue_deposit_accumulates(self):
        """accrue_deposit копит проценты в total_interest_earned (10000 @ 30% ≈ 3000/год)."""
        import time
        from bank import accrue_deposit, _SECONDS_PER_YEAR
        state = GameState.default_new_game()
        state.gym.banking_interest_rate = 30          # 30 % годовых
        state.bank.deposit_amount = 10000.0
        state.bank.deposit_last_interest_ts = time.time() - _SECONDS_PER_YEAR  # год назад
        accrue_deposit(state)
        assert state.bank.total_interest_earned == pytest.approx(3000.0, rel=1e-3)

    def test_capitalist_not_reset_on_withdraw(self):
        """Снятие всего депозита НЕ обнуляет total_interest_earned (forward-only)."""
        from bank import _withdraw_all
        state = GameState.default_new_game()
        state.gym.banking_interest_rate = 30
        state.bank.deposit_amount = 5000.0
        state.bank.total_interest_earned = 3000.0
        _withdraw_all(state)
        assert state.bank.deposit_amount == 0.0
        assert state.bank.total_interest_earned == 3000.0  # не тронут

    def test_capitalist_unlock_tier_1_at_100(self):
        state = GameState.default_new_game()
        state.bank.total_interest_earned = 100.0
        register_event(state, 'deposit', amount=1)  # любой event → recheck metric
        assert state.triumphs['capitalist']['tier'] == 1

    def test_capitalist_no_unlock_below_100(self):
        state = GameState.default_new_game()
        state.bank.total_interest_earned = 99.0
        register_event(state, 'deposit', amount=1)
        assert state.triumphs.get('capitalist', {}).get('tier', 0) == 0

    def test_capitalist_capstone_at_10000(self):
        state = GameState.default_new_game()
        state.bank.total_interest_earned = 10000.0
        register_event(state, 'deposit', amount=1)
        assert state.triumphs['capitalist']['tier'] == 5

    def test_bank_category_exists_no_seal(self):
        from triumphs_data import CATEGORIES, SEALS
        assert 'bank' in CATEGORIES
        assert 'bank' not in SEALS

    def test_capitalist_round_trip(self):
        state = GameState.default_new_game()
        state.bank.total_interest_earned = 4242.5
        restored = GameState.from_dict(state.to_dict())
        assert restored.bank.total_interest_earned == 4242.5


class TestSaver:
    """🏦 Saver — metric-based: дней с депозитом >= 1000 (bank.days_with_deposit,
    +1 на rollover). Tiers [7, 30, 90, 180, 365]. Без seal. Backfill нет."""

    def test_saver_in_catalog(self):
        spec = TRIUMPHS['saver']
        assert spec['name'] == 'Saver'
        assert spec['category'] == 'bank'
        assert spec['tiers'] == [7, 30, 90, 180, 365]
        assert 'metric' in spec
        assert 'event_hooks' not in spec

    def test_saver_metric_reads_days_with_deposit(self):
        state = GameState.default_new_game()
        state.bank.days_with_deposit = 42
        assert TRIUMPHS['saver']['metric'](state) == 42

    def test_saver_rollover_increments_when_deposit_above_threshold(self):
        """rollover (today_steps_to_yesterday_steps) +1 при deposit >= 1000."""
        from functions import today_steps_to_yesterday_steps, DEPOSIT_DURATION_THRESHOLD
        state = GameState.default_new_game()
        state.bank.deposit_amount = float(DEPOSIT_DURATION_THRESHOLD)  # ровно порог
        state.steps.today = 5000
        today_steps_to_yesterday_steps(state)
        assert state.bank.days_with_deposit == 1

    def test_saver_rollover_no_increment_below_threshold(self):
        from functions import today_steps_to_yesterday_steps
        state = GameState.default_new_game()
        state.bank.deposit_amount = 999.0  # ниже порога 1000
        state.steps.today = 5000
        today_steps_to_yesterday_steps(state)
        assert state.bank.days_with_deposit == 0

    def test_saver_rollover_accumulates_over_days(self):
        from functions import today_steps_to_yesterday_steps
        state = GameState.default_new_game()
        state.bank.deposit_amount = 2000.0
        for _ in range(7):
            today_steps_to_yesterday_steps(state)
        assert state.bank.days_with_deposit == 7

    def test_saver_unlock_tier_1_at_7(self):
        state = GameState.default_new_game()
        state.bank.days_with_deposit = 7
        register_event(state, 'deposit', amount=1)  # любой event → recheck metric
        assert state.triumphs['saver']['tier'] == 1

    def test_saver_no_unlock_below_7(self):
        state = GameState.default_new_game()
        state.bank.days_with_deposit = 6
        register_event(state, 'deposit', amount=1)
        assert state.triumphs.get('saver', {}).get('tier', 0) == 0

    def test_saver_capstone_at_365(self):
        state = GameState.default_new_game()
        state.bank.days_with_deposit = 365
        register_event(state, 'deposit', amount=1)
        assert state.triumphs['saver']['tier'] == 5

    def test_saver_round_trip(self):
        state = GameState.default_new_game()
        state.bank.days_with_deposit = 123
        restored = GameState.from_dict(state.to_dict())
        assert restored.bank.days_with_deposit == 123


class TestCollection:
    """🎒 Collection — event-based per-type drop-счётчики + Connoisseur (90+).
    +1 на дропе (хуки drop/drop_pending/drop_force_sold). Tiers [5,10,25,50,100].
    Per-grade НЕ дублируем (он в категории drops). Без seal."""

    _PER_TYPE = {
        'ringbearer': 'ring',
        'jeweler': 'necklace',
        'headhunter': 'helmet',
        'tailor': 't-shirt',
        'cobbler': 'shoes',
    }

    def test_collection_per_type_in_catalog(self):
        for tid, itype in self._PER_TYPE.items():
            spec = TRIUMPHS[tid]
            assert spec['category'] == 'collection'
            assert spec['tiers'] == [5, 10, 25, 50, 100]
            assert spec['event_hooks'] == ['drop', 'drop_pending', 'drop_force_sold']
            assert 'metric' not in spec
            # фильтр пропускает свой тип и режет чужой
            assert spec['event_filter']({'item_type': itype}) is True
            assert spec['event_filter']({'item_type': 'other'}) is False

    def test_connoisseur_in_catalog_and_filter(self):
        spec = TRIUMPHS['connoisseur']
        assert spec['name'] == 'Connoisseur'
        assert spec['category'] == 'collection'
        assert spec['tiers'] == [5, 10, 25, 50, 100]
        assert spec['event_hooks'] == ['drop', 'drop_pending', 'drop_force_sold']
        f = spec['event_filter']
        assert f({'quality': 90}) is True
        assert f({'quality': 100}) is True
        assert f({'quality': 89}) is False
        assert f({}) is False  # нет quality → не считаем

    def test_ringbearer_counts_only_rings(self):
        state = GameState.default_new_game()
        register_event(state, 'drop', item_type='ring', quality=50)
        register_event(state, 'drop', item_type='helmet', quality=50)
        register_event(state, 'drop_pending', item_type='ring', quality=50)
        assert state.triumphs['ringbearer']['count'] == 2
        assert state.triumphs['headhunter']['count'] == 1

    def test_collection_counts_all_three_drop_hooks(self):
        state = GameState.default_new_game()
        register_event(state, 'drop', item_type='shoes', quality=10)
        register_event(state, 'drop_pending', item_type='shoes', quality=10)
        register_event(state, 'drop_force_sold', item_type='shoes', quality=10)
        assert state.triumphs['cobbler']['count'] == 3

    def test_connoisseur_counts_high_quality_any_type(self):
        state = GameState.default_new_game()
        register_event(state, 'drop', item_type='ring', quality=95)
        register_event(state, 'drop', item_type='helmet', quality=90)
        register_event(state, 'drop', item_type='shoes', quality=40)  # ниже порога
        assert state.triumphs['connoisseur']['count'] == 2

    def test_collection_tier_unlock_at_5_and_capstone_at_100(self):
        state = GameState.default_new_game()
        for _ in range(5):
            register_event(state, 'drop', item_type='ring', quality=10)
        assert state.triumphs['ringbearer']['tier'] == 1
        for _ in range(95):
            register_event(state, 'drop', item_type='ring', quality=10)
        assert state.triumphs['ringbearer']['count'] == 100
        assert state.triumphs['ringbearer']['tier'] == 5

    def test_collection_no_dup_with_drops_per_grade(self):
        """Collection — по типам, Drops — по грейдам. Не дублируют друг друга."""
        assert TRIUMPHS['ringbearer']['category'] == 'collection'
        assert TRIUMPHS['drops_s_plus']['category'] == 'drops'

    def test_collection_category_no_seal(self):
        from triumphs_data import CATEGORIES, SEALS
        assert 'collection' in CATEGORIES
        assert 'collection' not in SEALS


# --- Описания достижений (0.2.9a) ---

def test_every_triumph_has_a_short_description():
    from triumphs_data import TRIUMPH_DESCRIPTIONS, TRIUMPHS
    assert set(TRIUMPH_DESCRIPTIONS) == set(TRIUMPHS)          # ни пропусков, ни лишних ключей
    for tid, spec in TRIUMPHS.items():
        text = spec.get('description', '')
        assert text and text == TRIUMPH_DESCRIPTIONS[tid], tid
        assert len(text) <= 70 and not text.endswith('.'), (tid, text)


def test_section_order_parts_first_general_last():
    """0.2.9a: в разделе — сначала части от простого к сложному, общие в конце."""
    from triumphs_data import TRIUMPHS
    def section(cat):
        return [tid for tid, spec in TRIUMPHS.items() if spec['category'] == cat]
    assert section('work') == ['watchman', 'factory', 'courier_foot', 'forwarder', 'hard_worker', 'iron_worker']
    assert section('adventures') == ['stroller', 'hiker', 'trekker', 'roamer', 'voyager', 'explorer',
                                     'conqueror', 'adventurer']
    assert section('drops') == ['drops_c', 'drops_b', 'drops_a', 'drops_s', 'drops_s_plus', 'collector']
    assert section('energy') == ['workhorse', 'disciplined', 'pathfinder', 'endurance']


def test_junk_sold_does_not_touch_triumphs():
    """0.3.0k: вещь на продажу вместо пустого захода – не находка, достижения её не считают."""
    state = GameState.default_new_game()
    assert register_event(state, 'junk_sold', adventure='walk_30k', name='Старая монета', price=120.0) == []
    assert all(t['count'] == 0 and t['tier'] == 0 for t in state.triumphs.values())
