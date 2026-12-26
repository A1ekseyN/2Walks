# TASKS

Живой список задач по проекту 2Walks. Создан на основе аудита кодовой базы.
Приоритеты выставлены по соотношению "эффект / стоимость". Чем выше в блоке — тем раньше стоит браться.

Легенда:
- **Impact**: L (низкий) / M (средний) / H (высокий) — насколько сильно задача улучшит проект
- **Effort**: S (часы) / M (1-2 дня) / L (неделя+) — оценка трудозатрат
- **Status**: `todo` / `in-progress` / `done` / `blocked`

---

## 1. Архитектура и рефакторинг

### 1.1. Обернуть `char_characteristic` в класс `GameState` `[H / L / done (30.04.2026)]`

Корневая архитектурная задача — заменили module-level dict `char_characteristic` на типизированный `GameState` dataclass с nested подклассами. После завершения геймплейные функции принимают `state: GameState` явным параметром, тесты возможны без HTTP-импортов, веб-интерфейс (4.48) разблокирован.

**Зафиксированные технические решения (на которые опирается актуальная архитектура):**
- **dataclass** (stdlib), не Pydantic. Конвертация в Pydantic — отдельной задачей позже для FastAPI.
- **Nested структура** — связанные поля сгруппированы в подклассы: `StepsState`, `CharLevel`, `GymSkills`, `TrainingSession`, `WorkSession`, `AdventureSession`, `Equipment`.
- **Переименование полей** — кривые имена (`lvl_up_skill_stamina`, `working_end`, `adventure_walk_15k_counter`) сделаны осмысленными в коде. На границе load/save — explicit mapping в legacy save format (`from_dict` / `to_dict`).
- **CSV / JSON / Sheets save format не менялся** — `to_dict()` возвращает тот же flat dict с прежними ключами; старые сейвы продолжают работать.
- **Items как dict пока** — задача 1.6 (Items as dataclass) делается отдельно.
- **Helper функции** для не-тривиальных мутаций — в `actions.py` (`try_spend`, `start_work`, `start_training`, `start_adventure`).
- **Имя файла** — `state.py` в корне.
- **Тесты** — pytest, 156 проходящих юнит-тестов покрывают все мигрированные модули + round-trip сейва.

**Реализация по фазам:** 6 фаз, см. changelog `0.2.0..0.2.0b` (29-30.04.2026). Версия игры после Phase 5: `0.2.0b`.

**Разблокировано:** 2.2.3 (синк стампа при тратах), 2.3 (Adventure не видит прокачку — закрыто неявно), 3.1 (pytest setup — закрыто), 3.2.1 (luck как параметр Drop_Item — закрыто неявно), 4.9 (мульти-сейв), 4.33 (Reincarnation), 4.46 (Story Mode), 4.48 (Web Interface — все подзадачи).

---

### 1.2. Убрать побочные эффекты из module-level кода `[H / M / done (01.05.2026)]`

**Сделано:**
- **drop.py:** module-level `luck_chr` (фиксировался при импорте, не учитывал прокачку удачи) → функция `current_luck(state)`, вызываемая в момент дропа. Сделано в Phase 4 commit 4 (1.1).
- **gym.py:** 8 stale module-level f-строк `lvl_up_*` / `description_*` → функции `format_lvl_up_info(state, skill)` и `display_skill_description(skill, state)`, вычисляемые в момент рендера меню. Сделано в Phase 4 commit 3 (1.1).
- **equipment_bonus.py:** module-level `equipment_list` (захватывал ссылки на dict экипировки при импорте) → функция `_equipment_slots(state)`. Сделано в Phase 3 (1.1).
- **skill_bonus.py:** module-level `stamina_skill_bonus = stamina_skill_bonus_def()` (считал бонус один раз при импорте на ещё не прогретом state) → удалён, был мёртвым импортом. Сделано в Phase 3 (1.1).
- **inventory.py:** module-level `Wear_Equipped_Items.equipped_items` (захватывал слоты при импорте) → метод `_slots(state)`, вызываемый при создании экземпляра. Сделано в Phase 4 commit 2 (1.1).
- **characteristics.py:** последний и самый большой источник — `import characteristics` ходил в Google Sheets при загрузке (`load_data_from_google_sheet_or_csv()` на module-level). Закрыто 01.05.2026:
  - Module-level `game_state = ...` заменён на container `game = _GameContainer()` с атрибутом `state: Optional[GameState] = None`.
  - Загрузка вынесена в `init_game_state()` функцию (idempotent), которую CLI вызывает в начале `__main__`. FastAPI (когда появится) — в startup hook.
  - Дубликат date-check (`date_check_steps_today_used()` через save.txt при импорте) удалён — единая точка проверки дня живёт в `functions.save_game_date_last_enter()` на первом тике main loop.
  - Все callers (`game.py`, `level.py:__main__`, `drop_test_montecarlo.py:__main__`, `save_characteristic`) переключены с `from characteristics import game_state` на `from characteristics import game; game.state.<field>`.
  - Полное удаление `save.txt` остаётся в задаче **2.1**.

**Эффект:**
- Импорт `characteristics` больше не делает сетевых вызовов. Тесты теперь стартуют ~1 сек вместо ~5 сек (×5 ускорение).
- FastAPI (4.48) разблокирован: uvicorn `--reload` не перезагружает Sheets каждый раз; startup hook чисто инициализирует state; можно сделать выбор сейва "при логине".
- Архитектурный путь к multi-user (4.53) — расширить container до `game.states[user_id]`.

**Тесты:** `tests/test_characteristics.py` — 7 тестов (контейнер, idempotent init, live reference через container, energy_max bonus helper).

---

### 1.3. Разделить `functions.py` и `characteristics.py` по смыслу (зонтичная) `[L / M / partial (21.05.2026 — 1.3.4 rejected; 4 из 7 подзадач сделано: 1.3.1/2/2.1/3 done; 1.3.5 отложен; 1.3.6 web/ split добавлен как новая L задача)]`

Обе изначально «помойки» — смешанная функциональность в одном файле. `functions.py` (~298 строк) содержит: timestamp helpers, energy regen, UI status_bar, day rollover, steps logic, formulas. `characteristics.py` (был ~509 строк, после 1.3.1+1.3.2 — ~215 строк): state container + save/load.

**Декомпозиция (07.05.2026, обсуждение):**
Разбито на 5 подзадач разного размера. Делать инкрементально, по необходимости — полный architectural reorganization откладываем.

**Текущий статус (21.05.2026):**
- ✅ 1.3.1 (мёртвый код удалён, 0.2.3d).
- ✅ 1.3.2 (skill_training_table вынесена, 0.2.3e).
- ✅ 1.3.2.1 (audit чист, 0.2.3f).
- ✅ 1.3.3 (save/load → persistence.py, 0.2.4y / 1.4.2 combined).
- ❌ 1.3.4 — **rejected** (21.05.2026 — пользы маргинально, нет реальных pain points, CLI-only функции).
- 🟡 1.3.5 — отложено (full package layout, нет critical pain points).
- 🆕 1.3.6 — **новая задача (21.05.2026)** разделить `web/main.py` (3071 строк) на routes/ + views/. Реальный pain point: web/main.py в 4× больше следующего файла.

Зонтичная задача считается **80%-выполненной по infrastructure**. Остаток — focused web/ split (1.3.6) + full package layout (1.3.5, deferred).

#### 1.3.1. Удалить мёртвый код `[L / XS / done (0.2.3d, 07.05.2026)]`

**Что было удалено:** module-level переменные в `characteristics.py:441-468` — 20 unused `energy`, `energy_max`, `stamina`, `mechanics`, `it_technologies`, и 13 *_walking + 2 resistance_* переменных. Все = 0 / 50 на module level, дубликаты с реальными полями `state.gym.*` или `state.energy*`. **Grep подтвердил:** ни одна не импортируется в проекте. Удалены 29 строк (467 → 438). 530 tests pass без изменений, mypy 0 issues. Функция `steps_today_update_manual_nocodeapi_old()` уже была удалена ранее (упоминание в исходной 1.3 устарело).

#### 1.3.2. Вынести `skill_training_table` в `skill_training_data.py` `[L / S / done (0.2.3e, 07.05.2026)]`

**Реализация (07.05.2026):**

1. Создан новый файл `skill_training_data.py` (~230 строк) с:
   - `skill_training_table` — dict 1..30 уровни (steps / energy / money / time).
   - `get_skill_training(level)` — экстраполяция по формуле для уровней > 30.
   - `get_energy_training_data(level)` — wrapper для Daily Bonus.
2. Удалён блок 165-390 из `characteristics.py` (~225 строк). characteristics.py: 438 → 215 строк.
3. Импортёры обновлены **hard break** (без backwards-compat shim'а):
   - `gym.py:8` — `from skill_training_data import skill_training_table, get_energy_training_data`.
   - `web/main.py:35` — `from skill_training_data import skill_training_table`.
4. Добавлен `tests/test_skill_training_data.py` — 10 новых тестов: структура таблицы (1..30 уровни / 4 ключа / level 1 baseline / level 30 baseline / монотонный рост steps), `get_skill_training` (table identity для 1..30, формула для > 30, конкретные значения для lvl 31, lvl 50), `get_energy_training_data` (table delegation, fallback на extrapolation).

**Тесты:** All 540 pass (530 + 10), mypy 0 issues.

#### 1.3.2.1. Audit follow-up: проверить отсутствие stale ссылок на skill_training_table из characteristics `[L / XS / done (0.2.3f, 07.05.2026)]`

**Реализация (07.05.2026):**

Прогон 3 grep-запросов по проекту:
1. `from characteristics import.*skill_training` — 0 результатов в коде (одна находка в `characteristics.py` — комментарий «больше не работает», намеренный).
2. `characteristics\.skill_training_table` (attribute access) — 0 результатов.
3. `skill_training_table.*characteristics` — 2 устаревших упоминания в `docs/game_console.md` (lines 137, 304). Оба исправлены: указание на `skill_training_data.py` вместо `characteristics.py`.

**Изменения:** только `docs/game_console.md` (2 fix'а). Код не трогался — он уже корректен после 1.3.2.

**Можно ли повторно запускать аудит:** да — простой grep, тривиальная routine task. Если в будущем при copy-paste из старого кода всплывёт stale import — снова сделать audit за минуту.

#### 1.3.3. Вынести save/load в `persistence.py` `[M / M / done (20.05.2026, 0.2.4y; combined с 1.4.2)]`

Move `save_characteristic`, `load_characteristic`, `load_data_from_google_sheet_or_csv` из characteristics.py в новый `persistence.py`. Связано с 1.4.x (унификация форматов) — лучше делать вместе либо после.

**Реализовано (20.05.2026, 0.2.4y, combined с 1.4.2):**
- Создан `persistence.py` (~330 строк) — 4 функции вынесены из characteristics.py + unified parser + `_DATETIME_FMT` / `_DATETIME_KEYS` constants.
- `characteristics.py` сокращён 366 → ~125 строк — оставлены только container (`_GameContainer` / `game`) + lifecycle (`init_game_state` + `apply_steps_log_max_merge`).
- Hard break — все импортёры переписаны: game.py / web/sync.py / gym.py / work.py / 3 test файла (`test_characteristics` / `test_sync_e2e` / `test_web_main` monkeypatch fixture).
- Удалён stale `DATE_KEYS` constant (6-keys list был неиспользуемым; реально работает только `_DATETIME_KEYS` 3-keys).
- Lazy imports внутри функций разрешают circular: characteristics.init_game_state → persistence.load_data_from_google_sheet_or_csv → google_sheets_db._rows_to_state_dict → persistence._parse_value (lazy внутри метода).
- 29 новых тестов для `_parse_value` (см. 1.4.2). 1020 passed total, mypy 0 issues (67 source files).

#### 1.3.4. Вынести UI helpers (status_bar, char_info, format_steps) `[L / S / rejected (21.05.2026 — обсудили, не нужно)]`

**Решение (21.05.2026):** **Rejected.** Тех-долг без реального impact'а.

**Обоснование отказа:**

1. **functions.py = 327 строк (07.05.2026 было 298)** — за 2 недели прирост всего +29 строк. **Под threshold'ом 500** для refactor'а.
2. **0 реальных pain points** — навигация работает через grep / IDE, циклических импортов нет, тестам всё равно где функции лежат.
3. **Реально UI-only — только 3 функции** (`status_bar`, `char_info`, `location_change_map`) на ~110 строк. Минимальный scope.
4. **CLI-only функции** (status_bar и т.д. печатают через `print`) — не переиспользуются web'ом (web использует Jinja templates). Отделять UI слой искусственно — нет второго consumer'а.
5. **Risk циклических импортов** — `status_bar` тянет CharLevel / equipment_bonus / skill_bonus / format_timedelta / compute_energy_max. После split может вылезти cycle.
6. **Pattern из сегодняшней grooming-сессии** — мы reject'ули 4 похожих refactor-only tasks (1.6 items dataclass, 4.24 split luck, 4.25 grade upgrade) с тем же reasoning: нет user-visible benefit'а + risk без gain'а.
7. **Реальная structural боль не здесь, а в `web/main.py` (3071 строк)** — выделена в новую задачу 1.3.6.

**Когда переоткрыть:**
- Если functions.py перевалит 500 строк.
- Если появится **реальная** боль навигации (потерянные функции, dependency loop'ы).
- Если когда-нибудь будет 2-й UI (TUI, Discord bot) который захочет переиспользовать status_bar logic.

**Что осталось как-есть:** functions.py 327 строк (15 функций — state logic + pure calcs + 3 UI helpers). Pattern: helpers по месту, не выделение «UI layer» искусственно.

#### 1.3.5. Полный package layout (game/persistence/ui/tables/api/) `[L / L / todo (отложено — CLI модули workable, нет critical pain points)]`

Архитектурный рефакторинг всего проекта с разделением на пакеты (`src/2walks/<category>/`). **Не делаем сейчас** — overhead > польза.

**Обновлённый статус (21.05.2026):** проект вырос до ~11,700 LoC (8500 CLI + 3200 web), но **все CLI модули workable** (200-700 LoC, comfortable single-purpose размер). Единственная реальная structural боль — `web/main.py` (3071 строк) — выделена в **focused задачу 1.3.6** (web/ split only). Full package layout остаётся deferred — нужен только если CLI модули начнут разрастаться или появится несколько контрибуторов.

#### 1.3.6. Разделить web/main.py на routes/ + views/ `[L / M / todo (21.05.2026 — focused web/ split)]`

**Контекст:** `web/main.py` сейчас **3071 строка** — в 4× больше следующего по размеру файла (forge.py 720). Содержит ВСЁ web-логику в одном файле: ~30 FastAPI endpoints + ~10 view builders + ~10 validate_and_apply helpers + ~15 Pydantic models + STALE handling + app init. Это классический FastAPI anti-pattern — лучшая практика разбивать по resource.

**Pain points** при текущей структуре:
- Найти Bank endpoint = scroll через 1500+ строк UI helpers
- Добавить новый endpoint = найти правильное место среди 3K строк
- Onboarding contributor'а = читать весь файл прежде чем понять architecture
- Когда буду делать 4.48.7 (Web Shop) — добавится ещё ~300 строк → 3400 LoC

**Target структура (Variant 1 per design discussion 21.05.2026):**

```
web/
├── __init__.py
├── main.py              # ~100 строк — только app init + lifespan + mount + register routers
├── sync.py              # ✓ already exists (try_reload_state / persist_state_to_cloud)
├── stale.py             # NEW — STALE handling (_stale_response, _stale_json_response,
│                        #   _persist_and_handle_stale, _render_dashboard_or_stale)
├── models.py            # NEW — все Pydantic Request classes (WorkStartRequest,
│                        #   InventorySellRequest, EquipmentWearRequest, BankAmountRequest, ...)
├── context.py           # NEW — _dashboard_context orchestrator (~200 строк)
├── views/               # NEW — pre-computed view builders для template'ов
│   ├── __init__.py
│   ├── inventory.py     # _build_inventory_view, _sort_inventory_view
│   ├── equipment.py     # _build_equipment_view
│   ├── adventure.py     # _build_adventure_view, _finalize_adventure_with_drop_capture
│   ├── bank.py          # _build_bank_view, _validate_and_apply_bank_op
│   ├── work.py          # _build_work_*, _max_work_hours, _build_hour_options,
│   │                    #   _validate_and_apply_work_start/_add_hours
│   ├── gym.py           # _build_gym_skills, _validate_and_apply_training
│   ├── loadout.py       # _build_loadout_view, _build_optimize_preview,
│   │                    #   _build_preset_preview, _validate_and_apply_{optimize,save_preset,...}
│   ├── report.py        # _build_away_report_view
│   └── stats.py         # _build_low_quality_warning, прочее для Stats area
├── routes/              # NEW — endpoint groupings по resource
│   ├── __init__.py      # register все APIRouter'ы в одном месте для main.py
│   ├── dashboard.py     # GET / + GET /status + GET /healthz
│   ├── steps.py         # POST /web/steps, POST /api/steps
│   ├── work.py          # POST /web/work/start, /add_hours + /api/work/*
│   ├── gym.py           # POST /web/gym/start, /api/gym/start, /web/level/allocate, /api/level/allocate
│   ├── inventory.py     # POST /web/inventory/sell, /api/inventory/sell
│   ├── equipment.py     # POST /web/equipment/wear, /unwear + /api equivalents
│   ├── bank.py          # POST /web/bank/{deposit, withdraw, take_loan, repay_loan, ...} + /api/bank/*
│   ├── adventure.py     # POST /web/adventure/start, /api/adventure/start
│   ├── loadout.py       # POST /web/loadout/{preview, optimize}, /web/preset/{save, load, delete, preview_load}
│   └── drop.py          # POST /web/drop/{sell_existing, sell_new, skip}, /api/drop/*
├── templates/           # ✓ already exists
└── static/              # ✓ already exists
```

**После split:**
- `web/main.py` → ~100 строк (только app init, регистрация routers'ов)
- Каждый concern в своём файле (200-400 строк) — workable size
- **Найти любой endpoint** → 1 hop через директорию `routes/`
- **Понять view** → одно место `views/<resource>.py`
- **Best practice FastAPI** — separate APIRouter per resource

**Effort:** **M** (~4-6 часов реального времени)

Шаги:
1. Создать `web/routes/`, `web/views/` директории + `__init__.py`
2. Извлечь `stale.py` (4 функции, ~80 строк) — простой move
3. Извлечь `models.py` (15 Pydantic классов, ~150 строк)
4. Извлечь `views/<resource>.py` по одному resource (test after each)
5. Извлечь `routes/<resource>.py` с APIRouter pattern — register в `routes/__init__.py`
6. `context.py` — _dashboard_context + _render_dashboard_or_stale
7. `main.py` рекомендую переписать с нуля (only ~100 lines)
8. Update imports в tests (`from web.main import X` → `from web.views.X import Y` etc.)

**Risks:**
- Circular imports — `routes/` импортит `views/` импортит `state` / `persistence`. Tests + careful import ordering.
- Tests — 1095 passed. После split нужно фиксить ~30-50 test imports.
- Live deploy — нужно проверить что Sheets read/write работает после refactor (нет hidden state side effects).

**Тесты:** все existing 1095 должны продолжать проходить (test logic не меняется, только imports updated). Опционально добавить 1-2 test'а для проверки router registration.

**Зависимости:** не блокирует ничего, не блокируется ничем. Но:
- Делать **до** 4.48.7 (Web Shop) — если Shop добавит endpoints в текущий monolithic main.py, разгребать сложнее.
- Делать **после** реализации крупных new web фич (если планируются) — refactor одновременно с feature work рискован.

**Приоритет:** **L** — реальный pain, но не блокирует gameplay. Optional improvement когда будет время + желание.

---

### 1.4. Единый формат сохранения (зонтичная) `[M / M / done — все 3 фазы (1.4.1 / 1.4.2 / 1.4.3) закрыты; 1.4.3.1 Legacy cleanup + 1.4.3.2 ISO-8601 — опциональные follow-up'ы]`

Сейчас параллельные форматы сохранения: `characteristic.csv` (ast.literal_eval), Google Sheets (гибридный парсинг), и был `characteristic.txt` (JSON, удалён в 1.4.1). Каждое новое поле требует поддержки в нескольких местах — отсюда баги с датами и типами (например 5.6.1 для adventure end_ts).

**Phasing (07.05.2026, обсуждение):** Разбито на три фазы по нарастающей сложности.

#### 1.4.1. Удалить `characteristic.txt` (write-only zombie) `[L / XS / done (0.2.3c, 07.05.2026)]`

**Проблема:** `characteristic.txt` — JSON-копия state, которая писалась на каждый `save_characteristic()`, но **никогда не читалась** нигде в проекте (ни load_characteristic, ни load_data_from_google_sheet_or_csv, ни тесты, ни web). Третий, дубликатный, никогда не используемый источник.

**Решение (07.05.2026):**
- Удалён блок `with open('characteristic.txt', ...) ... json.dump(...)` из `save_characteristic()` (~5 строк).
- Удалён helper `json_serial(obj)` — он использовался только для default-callback в `json.dump` для .txt; больше не нужен.
- Удалён файл `characteristic.txt` из git.
- `import json` оставлен — используется в CSV serialization для dict/list values.
- CLAUDE.md / changelog обновлены: «3 формата» → «2 формата».

**Не сломалось:**
- Sheets save/load — primary, без изменений.
- CSV save/load — offline fallback, без изменений.
- 530 tests pass, mypy 0 issues.

#### 1.4.2. Унификация парсеров CSV ↔ Sheets `[M / S / done (20.05.2026, 0.2.4y; combined с 1.3.3)]`

**Реализовано (20.05.2026, 0.2.4y, combined с 1.3.3):**
- Unified parser `persistence._parse_value(value, key=None) -> Any` — priority chain: non-string passthrough → empty→None → json.loads → ast.literal_eval → manual int/float/bool detection → datetime для DATE_KEYS → plain string fallback.
- `load_characteristic()` (в persistence.py) использует `_parse_value` для каждой CSV-ячейки. Раньше — inline ~15 строк type-detection.
- `google_sheets_db._rows_to_state_dict()` сократился с ~40 строк до 8 — делегирует в `_parse_value`. Раньше — дублированная hybrid-парсинг логика.
- Format сейвов 100% backwards-compat — никаких изменений в записи / структуре Sheets/CSV.
- 29 тестов для всех edge cases.

После 1.4.1 у нас 2 формата с РАЗНЫМ парсингом:
- CSV: `ast.literal_eval` для nested dict/list, плюс explicit conversion в `from_dict`.
- Sheets: hybrid `_rows_to_state_dict` пробует `json.loads` → `ast.literal_eval` → manual int/float/bool/None/datetime detection.

**Цель:** один общий helper `_parse_value(v) -> Any`, который принимает строку из любого источника и возвращает Python-значение по тому же набору правил. Удаляет дубликат логики между `characteristics.py:load_characteristic` и `google_sheets_db.py:_rows_to_state_dict`.

**Скоуп (~50 строк):**
1. Helper `_parse_value(v: str) -> Any` в `state.py` (или новый `serialization.py`).
2. `load_characteristic` использует его для каждой ячейки CSV.
3. `_rows_to_state_dict` использует его для Value-колонки Sheets.
4. Тесты на единый набор edge cases (datetime / dict / list / int / float / bool / None / empty).

**НЕ меняет формат сейвов** — backwards-compat 100%.

#### 1.4.3. JSON-blob в Sheets (single-cell) + state.json offline primary `[M / M / done (20.05.2026, 0.2.5)]`

**⚠️ Breaking change в формате сохранения — миграция через auto-detect.**

**Реализация (20.05.2026, 0.2.5, Variant B per design discussion):**

1. **Sheets layout** — `game_state` лист теперь хранит ОДНУ строку с 2 ячейками:
   - **A1** = `last_modified` (float) — для fast `load_meta` через `acell('A1')` без scan rows.
   - **B1** = JSON-blob всего state через `state.to_dict()` + `json.dumps(default=_json_blob_default)`.

2. **Auto-detect + auto-migration** (защищает pre-existing сейвы):
   - `GameStateRepo.load` сначала читает `ws.get_all_values()`; если first row = `['Key', 'Value']` → fallback на legacy `_rows_to_state_dict` с migration notice; иначе blob parser.
   - `GameStateRepo.load_meta` сначала пробует `acell('A1')` (fast-path 1 read), если cell не parsable как float (legacy header или error) → fallback на старый scan rows.
   - Первый save переписывает в новый формат — clean migration без отдельного script'а.

3. **Offline format** — `characteristic.csv` (плоский Key/Value) → `state.json` (полный JSON-blob, indent=2):
   - `save_characteristic` пишет state.json вместо CSV.
   - `load_state_json` (новый) — primary reader; конвертирует `_DATETIME_KEYS` обратно из str через strptime.
   - `_load_local_fallback` (новый orchestrator) — state.json первым, при отсутствии файла → legacy `load_characteristic` (CSV reader).

4. **Backup script** — `scripts/backup_sheets_before_migration.py` (one-shot) экспортит текущий game_state в `backup_before_1.4.3_YYYYMMDD_HHMMSS.json` ДО deploy. Safety net на случай если auto-migration сломается.

5. **Datetime serialization** — `_json_default` / `_json_blob_default` конвертируют datetime в legacy strftime формат (`_DATETIME_FMT = '%Y-%m-%d %H:%M:%S.%f'`). Round-trip через `_DATETIME_KEYS` → strptime. Переход на ISO-8601 намеренно отложен в 1.4.3.2.

6. **.gitignore** — добавлены `state.json` + `backup_before_*.json`. `characteristic.csv` оставлен (удалится в 1.4.3.1).

**Что НЕ делалось в этой задаче:**
- **Phase 3 (ISO-8601 datetime)** — вынесено в 1.4.3.2 для минимизации blast radius миграции.
- **Удаление legacy parser'ов** (Key/Value + CSV reader/writer) — вынесено в 1.4.3.1 после bake-test'а.
- **Deploy на production server (192.168.0.155)** — отдельный шаг.

**Тесты:** 23 новых (14 в test_sheets_repo + 9 в test_persistence), 7 existing обновлены под новый формат (mock'и `_mock_worksheet(meta=...)` для acell fast-path). 1045 passed total, mypy 0 issues (68 source files).

**Variant trade-off (зафиксировано):** выбран **B** (last_modified в A1 + blob в B1) — сохраняет 4.54.2 fast-path для optimistic concurrency. Альтернативы: A (single cell pure blob, теряет fast-path), C (dual-write transitional, 2× quota), D (auto-detect single-cell без отдельного last_modified). **CSV** удалён полностью — `Перевести на единый файл state.json` per user choice (вместо `Оставить плоский Key/Value`).

##### 1.4.3.1. Legacy cleanup — удалить Key/Value parser + CSV reader `[L / S / todo (запланировано через 1-2 недели после bake-test 1.4.3 / 0.2.5)]`

После того как все пользователи 2Walks (на момент 1.4.3 — один игрок) пожили на новой схеме 1-2 недели без рассинхронов / потерянных сейвов:

1. Удалить из `google_sheets_db.py`: `_state_dict_to_rows`, `_rows_to_state_dict`, `_is_legacy_kv_layout`, fallback ветку в `load`, legacy fallback scan в `load_meta`.
2. Удалить из `persistence.py`: `load_characteristic` (CSV reader), `CHARACTERISTIC_CSV_PATH` constant, fallback в `_load_local_fallback`.
3. Удалить из `.gitignore` строку `characteristic.csv`.
4. Локально удалить файл `characteristic.csv` (если ещё есть).
5. Тесты на legacy layout удалить (или оставить как regression «должно сломаться чтобы напомнить»).
6. Update CLAUDE.md и changelog.

**Не делать раньше времени** — auto-detect cost (~0 ms на новом формате) ничтожен; преимущество только в чистоте кода.

##### 1.4.3.2. Datetime → ISO-8601 в state.py `[L / S / todo (опциональная упрощалка)]`

Перевести `to_dict` / `from_dict` с legacy strftime (`_DATETIME_FMT = '%Y-%m-%d %H:%M:%S.%f'`) на нативный ISO-8601 (`datetime.isoformat()` / `datetime.fromisoformat()`).

Преимущества: убирает custom `_DATETIME_FMT` constant + custom default-функцию в `json.dumps`. Native `datetime.isoformat()` поддерживается без default-callback'а в json.dump (через объект proxy конвертера или вручную); fromisoformat принимает свой output.

**Зависимость:** делать **после** 1.4.3.1 (когда legacy CSV/Key-Value parser'ы удалены — иначе придётся поддерживать два datetime формата параллельно).

**Blast radius:** новые сейвы будут содержать ISO-формат, старые legacy сейвы (если пользователь восстанавливает из backup) перестанут парситься. Мелкая, но breaking change в формате сейва.

---

### 1.5. Заменить рекурсивные меню на циклы `[M / M / done (0.2.1h)]`

**Переоценка Effort с S на M** — первоначальная оценка опиралась на "везде одинаковый шаблон". Анализ (24.04.2026) показал ~15 реальных мест в 6 файлах, плюс решение по UX и длинные меню (`adventure_menu`, `gym_menu`) делают задачу больше, чем казалось.

#### Классификация рекурсивных вызовов

Анализ после закрытия 2.5 выделил три разные категории:

**Категория A — ретрай при ошибке** (то, что реально решает 1.5):
пользователь ввёл ерунду → функция меню вызывает саму себя → каждая попытка добавляет стек-фрейм. Теоретически — `RecursionError` после ~1000 невалидных вводов подряд. Практически — маловероятно, так что задача скорее про **идиоматичность и чистоту трейсбэков**, чем про реальный баг.

**Категория B — навигация между меню**: меню → подменю → возврат в родителя через прямой вызов функции. Не ошибка, но тоже строит стек. Убрать без структурной переработки (возврат кодов, стейт-машина) не получится — это уровень **1.1 GameState**. **Отложено до 1.1.**

**Категория C — `get_access_token()`** в `get_token_fitnes_api.py`: была рекурсия ограничена одной глубиной. Файл целиком удалён в задаче **4.16** (2026-04-27) — пункт более не актуален.

#### Ключевое UX-решение

Наивный `while True: ... continue` на невалиде покажет только `>>> ` без самого меню — регрессия относительно текущего поведения. Правильно: держать print-блок меню **внутри** цикла, чтобы каждый reprompt перерисовывал опции. Для длинных меню (`adventure_menu` ~45 строк, `gym_menu` ~30 строк) — вынести рендеринг в helper-функцию, чтобы while не раздувался.

#### Что НЕ входит в скоуп 1.5

- **Категория B (навигация).** Места: `equipment.py:54,152,157`, `adventure.py:115`, `shop.py:32,35,86,88`, `inventory.py:15,86,92`. Откладываются до 1.1.
- **`get_token_fitnes_api.py`** — файл удалён в 4.16 (2026-04-27), пункт не актуален.
- **Helper-функция `prompt_choice()` / `prompt_int()`.** Её место — в новом UI-модуле после 1.3 (раздел `functions.py`). Сейчас внутренняя кухня — инлайн `while True` в каждом меню.

#### Подзадачи (по файлам, в порядке возрастания сложности)

##### 1.5.1. `work.py` — work_choice, ask_hours `[L / S / done (0.2.1h)]`

Ретраи (3 места):
- `work.py:54` — `work_choice` else → self
- `work.py:96` — `ask_hours` часы вне 1..max_available_hours → self
- `work.py:99` — `ask_hours` `except ValueError` → self

Стратегия: `work_choice` обернуть в `while True`, print-блок меню внутрь, каждая валидная ветка — `break`. В `ask_hours` — два retry-места слить в один цикл с `try/except ValueError: continue` внутри.

Учесть: `work.py:113` (`add_working_hours` else → `self.work_choice()`) — это категория B (навигация), не трогаем.

##### 1.5.2. `equipment.py` — equipment_change, change_item_in_slot `[L / S / done (0.2.1h)]`

Ретраи (3 места):
- `equipment.py:97` — `equipment_change` else → self
- `equipment.py:166` — `change_item_in_slot` else → self (unused index)
- `equipment.py:169` — `change_item_in_slot` `except ValueError` → self

Стратегия: `equipment_change` — короткое меню на 6 пунктов, обернуть одним `while True`. `change_item_in_slot` — int-input с ValueError; два retry-места слить в один loop.

Учесть: `equipment.py:152,157` (после действия `Equipment.equipment_view(self=None)`) — категория B, не трогаем.

##### 1.5.3. `inventory.py` — inventory_menu, sold_item `[L / S / done (0.2.1h)]`

Ретраи (5 мест):
- `inventory.py:19` — `inventory_menu` else → self
- `inventory.py:88, 90, 94` — `sold_item` ветки "0"/else/за границей индекса → self
- `inventory.py:96` — `sold_item` `except ValueError` → self

Стратегия: `inventory_menu` — простой while. `sold_item` сложнее — два уровня input'а (выбор предмета + подтверждение продажи). Возможно стоит выделить подтверждение в отдельную функцию `_confirm_sale(item)`, чтобы не вкладывать циклы.

Учесть: `inventory.py:15,86,92` — переходы между `inventory_menu` ↔ `sold_item` — категория B, не трогаем.

##### 1.5.4. `shop.py` — shop_menu + подменю `[L / S / done (0.2.1h)]`

Ретраи:
- `shop.py:43` — `shop_menu` else → self
- плюс ~6 аналогичных мест в `shop_menu_food_and_water`, `clothes_head`, `clothes_jacket`, `clothes_pants`, `clothes_gloves`, `clothes_shoes`, `shop_menu_clothes` — каждая функция на else или после неудачной покупки вызывает себя.

Стратегия: основной `shop_menu` + `shop_menu_food_and_water` в while. Clothes-функции — заглушки, минимальная правка в том же стиле (пока Shop не переписан в 4.7, но при рерайте это перезапишется).

Учесть: `shop.py:32,35,86,88` — вызовы `Shop.shop_menu(self)` после действия — категория B, не трогаем.

##### 1.5.5. `adventure.py` — adventure_menu + adventure_choice + adventure_choice_confirmation `[M / S / done (0.2.1h)]`

Ретраи (2 места):
- `adventure.py:132` — `adventure_choice` else → `adventure_menu()`
- `adventure.py:151` — `adventure_choice_confirmation` else → self

Особенность: `adventure_menu` — 45 строк рендеринга, `adventure_choice` — маленький диспетчер. Сейчас на невалиде `adventure_choice` → `adventure_menu` → `adventure_choice` — это **ping-pong рекурсия через 2 функции**.

Два варианта реализации:
- **Вариант 1 (слияние):** объединить `adventure_menu` + `adventure_choice` в одну функцию с `while True` внутри. Просто, но функция становится большой.
- **Вариант 2 (helper):** вынести рендеринг в `_render_adventure_menu()`, `adventure_choice` превращается в `while True: _render_adventure_menu(); ask = input(); dispatch`. Сложнее правка, но чище.

Решение принимается при реализации. Склоняюсь к **варианту 2**.

Учесть: `adventure.py:147,149` (после `check_requirements` / `adventure_choice_confirmation` → `adventure_menu`) — категория B, не трогаем.

##### 1.5.6. `gym.py` — gym_menu `[M / S / done (0.2.1h)]`

Ретраи (4 места):
- `gym.py:142, 144, 146, 149` — различные else/except в `gym_menu` → self

Особенность: `gym_menu` ~60 строк, включая рендеринг таблицы скиллов + диспетчер + запуск тренировки. Нужен helper для рендеринга, иначе `while True` станет огромным.

Попутно: в 147 строке есть `except Exception as error:` — широкий перехват, который стоит сузить (формально это скоуп 2.5, но пропущен, т.к. 2.5 искала только голые `except:`, а здесь `Exception`). Можно закрыть этим же коммитом — отдельной правкой не стоит.

Учесть: есть ещё `gym.py:251` (`Skill_Training.check_requirements` → `gym_menu()` при нехватке ресурсов) — это категория B, не трогаем.

---

**Порядок выполнения:** 1.5.1 → 1.5.2 → 1.5.3 → 1.5.4 → 1.5.5 → 1.5.6. Каждая подзадача — самостоятельное изменение, свой мини-смоук-тест (меню открыть, ввести ерунду, Ctrl+C). Коммитить можно либо после каждой, либо пакетом по 2-3.

**Сделано (04.05.2026, версия 0.2.1h):** все 6 подзадач закрыты одним batch-коммитом. Pattern: каждая функция-меню обёрнута в `while True`, с `continue` на ошибке/невалиде и `return` на успехе. Длинные меню (gym, adventure) получили helper-функции `_render_<menu>` для рендеринга, чтобы тело loop'а не раздувалось. В gym.py попутно: (1) узкий `except ValueError` вместо `except Exception` (раньше маскировал баги); (2) удалён рекурсивный вызов `gym_menu(self._state)` из `Skill_Training.check_requirements` — внешний loop сам перерисует через `continue`. В shop.py 4 stub-функции для одежды слиты в общий `_clothes_stub(label, header)` (DRY). Добавлены 2 regression-теста: `test_gym_menu_recovers_from_invalid_input_without_recursion`, `test_work_choice_recovers_from_invalid_input_without_recursion`. All 357 tests pass. Существующие тесты не сломаны (использовали monkeypatch input — продолжают работать с while-loop'ами).

---

### 1.6. Items как dataclass, не как dict со списками-обёртками `[M / M / rejected (21.05.2026 — обсудили, не нужно)]`

**Решение (21.05.2026):** **Rejected.** Оставляем текущий dict-with-list-wrappers формат.

**Обоснование отказа:**

1. **0 реальных bugs за 2 месяца.** С момента «отложено» (08.05.2026) не было ни одного incident'а связанного с забытой `[0]` или опечаткой в item-key. Текущий формат стабильно работает в production.
2. **Большой refactor scope.** 62 ссылки `item['key']` в 6 файлах + ~30 тестов + state serialization + save format migration + web template fragments. **300+ строк изменений** в 9-10 файлах — один из самых больших refactor'ов в проекте.
3. **Player не увидит ни одного visible улучшения** — pure tech-debt.
4. **Save format migration на live production** — серьёзный risk. Урок 4.48.5.4 (UNFORMATTED_VALUE сюрприз) показал что даже маленькие изменения format'а могут скрыто сломать.
5. **Helpers pattern работает лучше.** За последние месяцы появились точечные helper'ы которые решают «awkward access» по месту: `equipment_bonus._is_broken(item)` (4.61), `shop._first(values)` (Shop), `report._extract_field(item, key)` (4.2). Composition over rewriting — более pythonic.
6. **Original blocker отпал.** В записи 08.05.2026 рекомендовалось «делать вместе с 4.7 Shop». 4.7 теперь L (нужен design прежде кодить) — обоснование «делать вместе» больше не актуально.
7. **TypedDict альтернатива тоже отклонена.** Обсудили: TypedDict дал бы catch опечаток + IDE help (~30 мин), но и тут реальных bugs нет → «решение в поисках проблемы».

**Когда переоткрыть (re-open triggers):**
- Появится **реальный** bug из-за забытой `[0]` или опечатки в item-key — тогда взвесить TypedDict vs полный refactor.
- Понадобятся items с **разными полями** (мульти-effect items, бустеры с durations и т.п.) где dict-with-lists станет mismatch'ем для structure'ы.
- Crucial: если refactor станет естественной частью большой фичи (например полная переработка drop/inventory), включить как часть scope'a.

**Что осталось как-есть:** item-dict с list-обёртками (`item['grade'][0]`, `item['bonus'][0]`) во всех 6 production-файлах. Type hints на parameters — plain `dict` (как в комментарии 5.1 type hints coverage в CLAUDE.md). Точечные helper'ы добавляются по необходимости.

---

### 1.7. Единый словарь команд вместо `if x == 's' or x == 'ы'` `[L / S / done]`

**Сделано:** 60-строчный if-elif в `game.py` заменён на `COMMANDS.get(temp_number, unknown_command)()`. Внутри `location_selection()`:
- `COMMANDS` — единый dict с Latin-ключами.
- `LAYOUT_RU_TO_EN` — авто-маппинг русских дублей (одна точка правды для раскладки).
- Helper `enter_location(loc, enter_fn, can_reopen=False, call_map_on_switch=True)` — инкапсулирует все варианты смены локации (с/без `location_change_map`, с возможностью повторного захода).
- Вспомогательные функции: `save_game_local_and_cloud`, `save_and_exit`, `load_from_cloud`, `unknown_command`.

**Попутно:** исправлен скрытый баг в команде `l` (Load from Cloud). Было: `char_characteristic = load_...()` — локальное присваивание, другие модули видели старый dict. Стало: `char_characteristic.update(load_...())` — мутация существующего объекта, все импортёры видят новые данные.

**Добавлено:** сообщение "Неизвестная команда. Попробуй ещё раз." вместо молчаливого fallthrough при невалидном вводе.

---

## 2. Баги (из `bugs.txt` + аудит)

### 2.1. "Новый день — можно использовать вчерашние шаги, если не сохранить" `[H / S / done (02.05.2026)]`

**Сделано в 0.2.0k:**
- Запись в `save.txt` удалена из `functions.save_game_date_last_enter()` — единственный источник правды для day rollover теперь `state.date_last_enter` (сравнение с `datetime.now().date()`).
- Файл `save.txt` удалён из репозитория (`git rm`).
- Добавлен в `.gitignore` — защита от случайного коммита, если кто-то запустит старую версию кода.
- Тесты: `test_save_game_date_last_enter_new_day_resets` обновлён (assert'ы про save_file удалены), добавлен `test_save_game_date_last_enter_does_not_create_save_txt`.
- Документация (CLAUDE.md, docs/game_console.md) обновлена.

**Эффект:** day rollover работает идентично, артефакт legacy полностью убран. У игроков, у кого save.txt уже лежит — файл становится осиротевшим (не читается, не пишется), не мешает.

**Историческая справка:**
- Было: `save.txt` писался в `save_game_date_last_enter()` и читался в `api.steps_today_update()` (модуль `api.py` удалён в 4.16). Гонка через `save.txt` ушла после удаления Fitness API.
- В 1.2 (0.2.0c): дубликат проверки даты при импорте `characteristics.py` (через `date_check_steps_today_used()`) удалён.
- В 2.1 (0.2.0k): убрана последняя запись в `save.txt`, файл удалён.

---

### 2.2. Регенерация энергии — накопленные проблемы в `energy_time_charge` `[M / S / done (02.05.2026)]`

Все три подзадачи закрыты: 2.2.1 (косметика + строгое `>=`) и 2.2.2 (sync стампа при `energy >= energy_max` в `energy_time_charge`) — в 0.2.0a; 2.2.3 (sync стампа при тратах через `actions.try_spend` если перед тратой был на max) — в 0.2.0l (02.05.2026).


Функция `energy_time_charge()` в `functions.py:18-39` тикается на каждом возврате в главное меню и регенерирует энергию по формуле "1 единица каждые `interval = speed_skill_equipment_and_level_bonus(60)` секунд". В ней накопилось 5 разных по природе проблем, которые удобно править подзадачами — большинство мелкие и изолированные, одна требует изменений в других файлах.

#### Разобранные проблемы

1. **`round()` поверх `//` — мёртвый код.** `(a - b) // c` — это floor-деление, уже возвращает целое. `round()` здесь ничего не делает. Исторический комментарий в коде "Ошибка в округлении 1.6" ссылается на поведение `round(1.6) = 2`, но 1.6 в этой формуле никогда не появляется (floor уже усекает дробную часть). Убираем для читаемости.

2. **Строгое `>` вместо `>=`.** `functions.py:24`: `if elapsed > interval`. Ровно на 60-й секунде энергия не начисляется. Аналог фикса 2.7 в `level.py`.

3. **Неатомарные вызовы `timestamp_now()`.** В одном блоке функция вызывается 3-4 раза с микросекундными разрывами. Как следствие, debug-print в `functions.py:32-33` печатает значения **уже после** обновления стампа и показывает "Добавлено energy: 0" вместо реального прироста. Фикс — снапшотить `now = timestamp_now()` в локальную переменную и использовать её везде.

4. **"Бесплатная энергия после максимума" (баг из `bugs.txt`).** Сценарий: энергия достигла максимума в `t=0` (стамп остался где-то в прошлом). Игрок не в меню 10 минут. В `t=50` тратит 10 энергии через Gym (места трат не двигают стамп). В `t=600` заходит в меню — функция видит `elapsed = 630` и начисляет 10 единиц. Игрок получает обратно всё, что потратил.

   Разделяется на два фикса:
   - **4a (частичный):** при тике с `energy >= energy_max` форсированно двигать стамп к `now`. Решает частый кейс, когда игрок периодически возвращается в меню при полной энергии. Правка только внутри `energy_time_charge()`.
   - **4b (полный):** при трате энергии в Gym/Work/Adventure синкать стамп. Требует правок в `gym.py`, `work.py`, `adventure.py` — везде, где стоит `char_characteristic['energy'] -= ...`. Это расширение скоупа.

5. **Пост-клин `if energy > energy_max` после сложения.** Страховка в `functions.py:35-36` на случай, если в строке 28 переплюнули максимум. Не баг, но читаемее через `min(energy + points, energy_max)` в одном месте.

#### Подзадачи

##### 2.2.1. Косметическая чистка `energy_time_charge` `[L / S / done]`

**Сделано:** функция переписана целиком (`functions.py:18-52`). Убран мёртвый `round()`, добавлен снапшот `now`, `>` заменено на `>=`, клэмп сведён в `min(...)`. Debug-принт теперь показывает реальный прирост и "До следующей +1: N sec." вместо misleading выводов. Старые `# Bug:` комментарии удалены.

##### 2.2.2. Частичный фикс "бесплатной энергии" — sync стампа при максимуме `[M / S / done]`

**Сделано:** в начале `energy_time_charge()` добавлена ветка `if energy >= energy_max: char_characteristic['energy_time_stamp'] = now; return`. Также закрыт кейс излишка (если `energy > energy_max` — клэмпим вниз; раньше это делалось пост-фактум, теперь в одном месте с sync стампа).

Для полного закрытия бага из `bugs.txt` нужна 2.2.3 (sync стампа в местах трат).

##### 2.2.3. Полный фикс "бесплатной энергии" — sync стампа при тратах `[M / S / done (02.05.2026)]`

**Сделано в 0.2.0l** (Variant B — sync только если был на max):

```python
# actions.py:try_spend
if energy:
    was_full = state.energy >= state.energy_max
    state.energy -= energy
    if was_full:
        state.energy_time_stamp = datetime.now().timestamp()
```

**Семантика:** если перед тратой энергия была на максимуме → стамп обновляется к `now` (закрывает эксплоит "копил время на full → потратил → следующий тик начислил накопленное"). Если перед тратой энергия НЕ была на максимуме → стамп не двигается (не штрафуем за частичный прогресс к +1, регенерация продолжается с прежней точки).

**Тесты:**
- `tests/test_actions.py` — 4 unit-теста (was-full → reset; not-full → keep; zero-energy → no-op; failed-spend → no mutation).
- `tests/test_functions.py:test_no_free_energy_after_spend_from_max` — conformance-тест на сам баг из `bugs.txt`: full energy за 1000 сек назад → try_spend(10) → energy_time_charge → energy=40 (не 50, как был бы баг).

**Минор edge case:** игрок может частично прокачать до +1 (например, 49/50 → ждёт 60 сек → +1 → опять 50/50 → тратит 1) и теоретически "поймать" момент, когда стамп не сбросится. На практике маловероятно и значимый эксплоит не дает.

---

### 2.3. Adventure-класс не видит прокачку во время сессии `[M / S / done (30.04.2026)]`

**Сделано в рамках 1.1 (Phase 4 commit 3):**
- `Adventure.__init__` теперь принимает `state: GameState` и пересоздаётся в каждой итерации главного цикла (`game.py`) — так что `self.adventures` строится с актуальной прокачкой.
- Заодно зафиксирован сопутствующий bug: `apply_move_optimization_adventure` мутировал словарь `adventure_data_table` in-place при каждом конструировании Adventure — значения сходились к 0 со временем. Теперь `Adventure.__init__` копирует записи через `dict(...)` перед применением.
- Drop-сторона: `drop.py:luck_chr` (тоже фиксировался при импорте) заменён на `current_luck(state)` — Luck из Gym видна на следующем дропе без рестарта.

---

### 2.4. При прокачке Daily-бонуса обнуляется, если шаги < 10k `[M / S / done (02.05.2026)]`

**Сделано в 0.2.0m:** в `save_game_date_last_enter()` перед вызовом `today_steps_to_yesterday_steps()` добавлен `_max_merge_today_from_log(state, last_date)` — поднимает `state.steps.today` до максимума записей в `steps_log` за уходящий день. Это закрывает кейс "stale state.steps.today на момент rollover": если игрок ввёл шаги через web/API (записалось в `steps_log`), но `game_state` snapshot в Sheets не успел обновиться (CLI не сохранялся), при следующем запуске rollover не сбросит бонус незаслуженно.

**Семантика:**
- В логе за вчера ≥10k → `state.steps.today` поднимается → `yesterday >= 10k` → `daily_bonus += 1`.
- В логе за вчера <10k или лога нет → `state.steps.today` не меняется → `yesterday < 10k` → `daily_bonus = 0` (корректное наказание за непройденный день).
- Sheets недоступен → silent-fail, max-merge пропускается.

**Тесты в `test_functions.py`:** 4 новых — daily_bonus_increments_when_log_has_10k_yesterday, _resets_when_yesterday_no_log, _resets_when_log_yesterday_under_10k, _max_merge_silent_fail_on_sheets_error.

**Историческая справка:** в эпоху Fitness API баг возникал из-за гонки "API не успел ответить — yesterday получил 0". После 4.16 (удаление Fitness API) и 4.14/4.15 (steps_log) сценарий сместился: теперь это защита от "ввод через web без сохранения CLI". Streak Freeze (4.36) — отдельная feature, эта задача только базовое корректное поведение rollover'а.

---

### 2.5. Голые `except:` глотают `KeyboardInterrupt` и ошибки программиста `[M / S / done]`

**Сделано (24.04.2026):** закрыты 19 из 20 мест (20-е — `functions.py:282` — оставлено для задачи 5.3, т.к. вся функция `steps_today_update_manual_nocodeapi_old()` помечена к удалению).

Разбивка по паттернам:
- **14 мест** с `input()` + только строковым сравнением — `try/except` удалён целиком. `input()` на валидной строке не падает, а `else:`-ветка уже обрабатывает невалидный ввод. Файлы: `work.py:56,119`, `equipment.py:99,159`, `adventure.py:134`, `shop.py` (7 мест: `shop_menu`, `shop_menu_food_and_water`, `clothes_head`, `clothes_jacket`, `clothes_pants`, `clothes_gloves`, `clothes_shoes`, `shop_menu_clothes`), `inventory.py:92`.
- **3 места** с `int(input(...))` — сужено до `except ValueError:`. Файлы: `work.py:101`, `equipment.py:174`, `inventory.py:98`.
- **1 место** с доступом к полю словаря — сужено до `except (KeyError, IndexError, TypeError):`. `inventory.py:84`.
- **1 место** в `game.py:124` (главное меню) — `try/except` удалён; `COMMANDS.get(..., unknown_command)` уже обрабатывает любую строку.

**Бонус:** в `game.py:157-161` добавлена обёртка `try/except (KeyboardInterrupt, EOFError):` вокруг `game()` на верхнем уровне — `Ctrl+C`/`Ctrl+D` теперь выходят с сообщением "Выход без сохранения. Пока!" без трейсбэка. Версия на экране обновлена с `0.1.0` до `0.1.1a`.

**Побочный эффект:** рекурсия в меню никуда не делась (задача 1.5 её решит). Но Ctrl+C больше не уходит в бесконечный цикл перезапроса.

---

### 2.6. При входе в меню работы (когда уже работаешь) обнуляется ЗП `[L / S / done (косвенно через 0.2.0a, подтверждено в 0.2.1h)]`

**Не воспроизводится в текущей версии.** Запись в `bugs.txt` актуальна для версий до 0.2.0a (Phase 4 GameState rollout, апрель 2026). Тогда хранение salary было через словарь `char_characteristic`, и при загрузке из CSV/Sheets с неполным форматом `salary` мог остаться как 0. После миграции на `state.gym` / `state.work` dataclass и через `state.from_dict` (с явным `int(d.get('work_salary', 0))`) — поле корректно парсится, а `Work.check_requirements` всегда задаёт `salary` из `work_requirements[work_type]['salary']` при старте/продлении смены.

**Воспроизведение 04.05.2026 показало:** при стартe смены Watchman 1 час → state.work.salary=2, state.work.hours=1. Меню `add_working_hours` корректно показывает `Место работы: Watchman, в час - 2 $ (💰: + 2 $)` — это `salary × hours = 2 × 1 = 2 $`, как и должно быть. То что игроку показалось "обнулением" — на самом деле произведение `salary × hours` где hours=1.

**Закрыто без code changes.** bugs.txt отмечен `[FIXED 0.2.0a, task 2.6]`.

---

### 2.7. Расчёт уровня использует строгое `>` вместо `>=` `[L / S / done]`

**Сделано:** `level.py:54` — `>` заменён на `>=`. Теперь ровно 10 000 потраченных шагов даёт уровень 1, 20 000 — уровень 2 и т.д. Попутно синхронизирована `docs/levels.md` (кодовый блок и формулировка "не меньше" вместо "строго больше").

---

### 2.8. `walk_20k` всегда дропает `None` `[H / S / done]`

**Сделано (24.04.2026):** в `drop.py:76-92` добавлена ветка `elif hard == 'walk_20k':` по аналогии с walk_15k/walk_25k. Пул дропа — `a-grade / s-grade / s+grade` (соответствует описанию меню в `adventure.py:100`). Структура rolls идентична соседним веткам: `luck_chr`-модифицированный global gate → три grade-roll'а → возврат минимального, прошедшего свой порог. Ручное тестирование перенесено на момент после 3.2.1, т.к. механика дропа всё равно подвергается рефакторингу.

---

### 2.9. `steps_can_use` показывает вчерашнее значение в первый момент нового дня `[M / S / done]`

**Найдено 2026-04-27** при первом запуске игры после удаления Fitness API (задача 4.16). Symptom: на новый день, до первого ввода шагов через `+`, в `status_bar` отображалось `Steps 🏃: 0 / 11,476` — где 11,476 это **вчерашний** `steps_can_use`, не имеющий отношения к сегодняшним фактическим шагам.

**Диагноз:** `save_game_date_last_enter()` в `functions.py:96+` имел две ветки:
- "новый день": сбрасывал `steps_today=0`, `steps_today_used=0`, обновлял `date_last_enter` и `steps_yesterday`. **Не пересчитывал `steps_can_use`** — он оставался равен значению, загруженному из сейва (вчерашнему).
- "тот же день": пересчитывал `steps_can_use = steps_today - steps_today_used + bonuses`.

После сброса `steps_today=0` следующий тик уже попадал в ветку "тот же день" и пересчитывал корректно. Но **первый кадр** статус-бара после смены дня показывал stale-значение.

Это был **pre-existing bug**: при наличии Fitness API он маскировался тем, что `steps_today_update()` после сброса всё равно подтягивал актуальные шаги от API → `steps_can_use` хоть и не пересчитывался, но `steps_today` был ближе к правде. После 4.16 (только ручной ввод) баг стал виден явно: `steps_today` всегда 0 на старте дня, а stale `steps_can_use` бросался в глаза.

**Сделано (2026-04-27):** в `functions.py:save_game_date_last_enter()` расчёт `steps_can_use` вынесен за пределы `if/elif` — теперь выполняется один раз в конце функции, для обеих веток. Убрана мёртвая `else: print('Error...')` (любая строка либо равна, либо не равна — третьего не дано). Заодно убраны устаревшие комментарии про "API" в шапке функции.

**Данные не были повреждены:** `steps_today`, `steps_yesterday`, `steps_today_used` обновлялись корректно — проблема была только в кэше `steps_can_use`. Реальных шагов баг не съедал.

---

### 2.10. Функция `time()` не сворачивает часы в дни `[L / S / done (0.2.1t)]`

**Найдено 2026-04-27.** `functions_02.py:4-11` — функция форматирования времени, принимает `x` в минутах. При `x > 60` возвращает `"H час M мин"` без проверки порога 24h.

**Связанная задача (закрыта в 0.2.1i, 2026-05-05):** в `functions_02.py` добавлен новый helper `format_timedelta(td)` — он решает аналогичную проблему **для таймеров обратного отсчёта** (work shift / training / adventure countdown). Раньше CLI использовал `str(timedelta).split('.')[0]` (показывало `"1 day, 17:25:22"` после 24h в нечитаемом английском формате), web JS — Math.floor(seconds/3600) без учёта дней (показывало `"25:30:42"`). Теперь оба используют единый формат `Yг Mмес Wнед Dд H:MM:SS` (краткие русские суффиксы). Сама `time(x)` для отображения стоимости активности **не изменена** — её замена остаётся скоупом 2.10/2.11.

**Воспроизведение:** Gym → меню скиллов → Stamina lvl 19 показывает `🕑: 48 час 10 мин.` вместо ожидаемого `2 дн 0 час 10 мин.`.

**Места использования** (14 вызовов в 3 файлах, все принимают минуты):
- `gym.py` — 9 мест: меню всех 8 скиллов в `gym_menu()`, `get_lvl_up_info()`, два вызова в `start_skill_training()` (`gym.py:198, 274`).
- `work.py` — 3 места: почасовая ставка в `work_choice()` и `ask_hours()` (`work.py:29, 71`), общее время работы в `check_requirements()` (`work.py:153`).
- `adventure.py` — 2 места: меню приключений (`adventure.py:30`), подтверждение выбора (`adventure.py:203`).

**Фикс:** добавить в `time(x)` ветку для `x >= 1440` (24 часа в минутах). Логика отображения — обрезаем ведущие нулевые компоненты, сохраняя младшие:
- `x < 60` → `"X мин."`
- `60 <= x < 1440` → `"H час M мин."`
- `x >= 1440` → `"D дн H час M мин."` (всегда все три компонента, даже если `H == 0` или `M == 0`)

То есть **скрываем только ведущие нули** (если дней нет — не показываем "0 дн"), но **не скрываем средние/конечные** (внутри блока с днями всегда есть и часы, и минуты).

**Вне скоупа:** грамматика числительных — выделено в задачу **2.11**.

**Сделано (05.05.2026, 0.2.1t):** реализован вариант D (расширение `time(x)` с днями + цветами) с дополнительным расширением до месяцев и годов "на будущее" (на случай экстремальных значений). Полный набор уровней:
- `x ≤ 60` → `"X мин."`
- `60 < x < 1440` → `"H ч. M мин."` (как было до 0.2.1t)
- `1440 ≤ x < 43200` → `"D дн. H ч. M мин."` (новое — закрывает баг "48 час 10 мин." → "2 дн. 0 ч. 10 мин.")
- `43200 ≤ x < 525600` → `"MO мес. D дн. H ч. M мин."` (новое — для гипотетических уровней навыков)
- `x ≥ 525600` → `"Y г. MO мес. D дн. H ч. M мин."` (новое — экстремальные кейсы)

Логика "ведущие нули": если значение не превышает порог следующей единицы, она не показывается. Если есть — все младшие компоненты выводятся даже с нулями (например ровно 3 дня → `"3 дн. 0 ч. 0 мин."`). Новые константы `_MIN_PER_HOUR/DAY/MONTH/YEAR` в functions_02.py. Helper `_color(n)` для DRY обёртки числа в colorama LIGHTBLUE. Месяц = 30 дней, год = 365 дней (упрощённо, синхронизировано с `format_timedelta`). 12 новых тестов в test_functions_02.py: minutes only, hours+mins (включая граничные 60/1439), days exact + partial (включая пример skill_lvl 19 из TASKS), skill_lvl 30, just under month, months exact + partial, just under year, year exact, full year+months+days+hours+mins, проверка наличия colorama-кодов. Все 393 теста проходят (381 + 12).

---

### 2.11. Корректные формы числительных в `time()` `[L / M / done (минимальная правка, 0.2.1s)]`

Сейчас `time()` всегда выводит "час" / "мин." / (после 2.10) "дн", независимо от числа. По русской грамматике должно быть:
- 1 → "1 час", "1 минута", "1 день"
- 2-4 → "2 часа", "3 минуты", "4 дня"
- 5-20 → "5 часов", "6 минут", "7 дней"
- 21 → "21 час" (как 1)
- 22-24 → "22 часа" (как 2-4)
- и т.д. — паттерн повторяется на единицах десятка, кроме 11-14 (всегда множественное).

**Implementation:** helper `pluralize_ru(n, forms: tuple[str, str, str])` — стандартный pyшный паттерн:
```python
def pluralize_ru(n, forms):
    n = abs(n) % 100
    if 11 <= n <= 14:
        return forms[2]
    n %= 10
    if n == 1:
        return forms[0]
    if 2 <= n <= 4:
        return forms[1]
    return forms[2]
```

В `time()` использовать:
```python
hours_form = pluralize_ru(hours, ('час', 'часа', 'часов'))
min_form = pluralize_ru(min, ('минута', 'минуты', 'минут'))  # или сократить до 'мин.'
days_form = pluralize_ru(days, ('день', 'дня', 'дней'))
```

**Impact:** косметический. Фундаментально не ломает игровой опыт, просто корявые формы режут глаз.

**Effort:** S-M. Сама функция — 5 строк, но нужно подумать про сокращения (короткие "ч / мин." vs полные "часа / минуты"), про то, использовать ли pluralize в других местах (например, `working_hours` отображения), и проверить отсутствие регрессий.

**Сделано минимальным фиксом (05.05.2026, 0.2.1s):** выбран **вариант B** (сокращения, без pluralize). В `time(x)` несклоняемое полное слово `"час"` заменено на сокращение `"ч."` — теперь вывод единообразен для всех чисел: `"1 ч. 0 мин."`, `"2 ч. 30 мин."`, `"5 ч. 15 мин."`, `"21 ч. 45 мин."`. Точки сохранены (как у `"мин."` — единый стиль сокращений). Полный pluralize_ru с тремя формами (час/часа/часов) **не вводился** — добавляет сложность ради косметической задачи; если позже потребуется (например при подключении i18n) — отдельная задача. `format_timedelta` (countdown timers) уже был с краткими формами `г/мес/нед/д` без точек (как в варианте B), не трогался. Web JS `formatRemaining` (dashboard.html) использует те же сокращения — синхронизация с Python. Code changes: 1 строка в `functions_02.time()`. Existing 381 tests pass — никаких регрессий (тесты не проверяли точный текст "час" / "ч.", только формат "X N M N").

**Зависимость:** делать **после 2.10**, чтобы не правил `time()` дважды.

---

### 2.12. `status_bar()` показывает stale max_steps / total_bonus при смене дня `[M / S / done]`

**Найдено 2026-04-28.** Symptom: в первый запуск нового дня `status_bar` выводит некогерентный микс:

```
Steps 🏃: 0 / 2,296 (Bonus: Stamina + 0 / Equipment + 0 / Daily 0 / Level: 0. [🏃: 828, 56.40 %])
```

— `steps() = 0` (правильно после reset), но `max_steps = 2,296` и `total_bonus = 828` посчитаны с вчерашним `steps_today`.

**Диагноз:** `status_bar()` (`functions.py:54`) сначала пре-вычислял `total_bonus = total_bonus_steps()` и `max_steps = steps_today + total_bonus` на старом state, а потом в f-string первым слотом вызывал `steps()`, внутри которого `save_game_date_last_enter()` детектил новый день и сбрасывал `steps_today=0`. Из-за порядка evaluation Python (left-to-right в f-string), снапшоты `total_bonus` / `max_steps` остаются "до-reset", а индивидуальные `stamina_skill_bonus_def()`, `equipment_bonus_stamina_steps()` и т.д. вызываются после reset → возвращают 0. Результат — несогласованный вывод: max_steps из вчерашнего мира, бонусы по-нулям.

**Фикс 2.9** (steps_can_use в обеих ветках) этот случай не закрывал, потому что проблема не в логике `save_game_date_last_enter()`, а в том, что **`status_bar()` читает state до её вызова**.

**Сделано (2026-04-28):** в начало `status_bar()` добавлен явный вызов `save_game_date_last_enter()`. Теперь все последующие чтения (`total_bonus_steps()`, `steps_today`, individual bonus functions, `steps()`) работают с уже актуализированным состоянием. Вывод когерентен: `Steps 🏃: 0 / 0` после смены дня, до ввода `+`.

Корневая причина — module-level side effects + неявная зависимость функций от мутирующего глобального состояния. Полное решение придёт с задачами **1.1** (GameState) и **1.2** (убрать побочные эффекты импорта). Точечный фикс — defensive ordering.

### 2.13. Sheets locale corruption на float-полях `[H / S / done (0.2.3g, 07.05.2026)]`

**Найдено 2026-05-07.** Symptom: после прокачки Money_Saving (state.money стал дробным `2018.10`), web показывал `⚠️ Cloud sync failed at 14:03:13 — showing cached data` с ошибкой `float() argument must be a string or a real number, not 'tuple'`.

**Цепочка бага:**
1. С 0.2.2 `state.money: int → float` (для копеек после Bank operations).
2. После 4.20 (Money Saving, 0.2.3a) появились дробные значения (например `2018.10`).
3. `GameStateRepo.save` использовал `ws.update(rows)` без явного `value_input_option`. gspread default — `USER_ENTERED`, что заставляет Sheets интерпретировать значения по системной локали.
4. На локали с `,` как десятичным разделителем (ru-RU и т.п.) Sheets сохранял `2018.10` как `'2018,1'`.
5. На чтении `_rows_to_state_dict` пытался `json.loads('2018,1')` → fail → переходил к `ast.literal_eval('2018,1')` → возвращал **tuple `(2018, 1)`** (валидный Python literal!).
6. `from_dict` делал `float(d.get('money'))` → `float((2018, 1))` → `TypeError`.
7. Web падал на `try_reload_state`, показывал cached data + error message.

**Затронутые поля:** все float в `to_dict` — `money`, `bank_deposit_amount`, `bank_deposit_last_interest_ts`, `bank_loan_amount`, `bank_loan_last_interest_ts`, `steps_xp_bonus`, `timestamp_last_enter`, `energy_time_stamp` + `ts: float` в `steps_log`.

**Фикс (3 точки в `google_sheets_db.py`):**
1. `_state_dict_to_rows` — float-значения теперь конвертируются в строку через `repr()` (`'2018.1'` с точкой) перед отправкой gspread. Sheets хранит как text, без интерпретации.
2. `GameStateRepo.save` — добавлен `value_input_option=ValueInputOption.raw` (защита от парсинга по локали даже при будущих типах).
3. `StepsLogRepo.append` — переключён с `USER_ENTERED` на `RAW` (защита для `ts: float` в steps_log).

**Recovery текущей corrupted ячейки:** одна-shot скрипт прочитал `characteristic.csv` (где `money: 2018.1` сохранилось корректно, CSV не подвержен этой локали) и пересохранил state в Sheets с новым кодом. Sheets ячейка восстановлена.

**Тесты:** 1 тест в `test_sheets_repo.py` обновлён (`USER_ENTERED` → `RAW`). All 540 tests pass, mypy 0 issues.

**Урок:** при работе с external API (Sheets, любая БД с локалями) — НИКОГДА не полагаться на дефолтное поведение для числовых типов. Всегда сериализовать вручную в локалe-независимый формат (text с `.` или JSON) + явный input mode. Документация про это добавлена в CLAUDE.md (раздел Persistence layers).

---

## 3. Тесты

### 3.1. Настроить pytest + первые тесты `[H / M / done (30.04.2026)]`

**Сделано в рамках 1.1:**
- Pytest установлен (`requirements.txt`), сконфигурирован (`pytest.ini`).
- `tests/` содержит 14 файлов, **156 проходящих юнит-тестов** — покрывают все мигрированные модули.
- Закрыты пункты из исходного "минимального набора":
  - **save_roundtrip** — `tests/test_state.py` (11 тестов: round-trip default, with-data, datetime-fields, partial-dict, inventory, equipment).
  - **energy_charge_cap** — `tests/test_functions.py:test_energy_time_charge_clamps_to_max` + ещё 3 теста про регенерацию.
  - **level_up_allocates_skill_points** — `tests/test_level.py:test_update_level_grants_skill_points`.
- Не закрыто (мелкий полишинг):
  - `test_adventure_unlock` — counter unlocks (3+ counter открывает следующий walk). Сейчас проверяется через UI smoke в `test_adventure.py`, но прямой ассерт на разблокировку не написан.
  - `test_drop_deterministic` — детерминированный дроп с `random.seed(42)`. Сейчас в `test_drop.py` используется `monkeypatch.setattr('drop.randint', lambda a, b: ...)`, что эквивалентно по эффекту.

Импорт тестов всё ещё триггерит Google Sheets через `characteristics.py` (~2 сек). Это закроется задачей **1.2** (lazy initialization).

---

### 3.2. Починить `test_drop.py` + унифицировать симулятор с реальным `Drop_Item` (зонтичная) `[M / M / done (0.2.1f)]`

Первоначальная оценка "обернуть в `__main__`-guard, 10 минут" оказалась неполной. Анализ (24.04.2026) показал: симулятор — **старый fork** `drop.py` (другие проценты, другой набор типов предметов, другая структура rolls). Измерения им бесполезны для актуального баланса.

TASKS.md также писал про "`drop.py:167`" — **неточность**: функции `test_item_generation()` в `drop.py` нет, она только в `test_drop.py`.

Плюс параллельная проблема — **`drop_simulator.py`** (691 строка, не упоминалась в TASKS.md): тоже вызывает `random_thee_items_characteristics_item_stat()` на module-level (1 000 000 итераций). Никем не импортируется, по коду старая копия drop-логики без S/S+ грейдов — кандидат на удаление.

Плюс фундаментальная архитектурная проблема: `drop.py:14` вычисляет `luck_chr` при импорте → прокачка удачи в сессии не применяется до рестарта (перекрывается с задачами **2.3** и **1.2**) + невозможно параметризовать luck в симуляторе.

Разбивка на подзадачи ниже.

#### 3.2. Безопасность импортов + удаление dead-кода `[M / S / done]`

**Сделано (24.04.2026):**
- `test_drop.py` переименован в `drop_test_montecarlo.py` через `git mv` (история сохранена). Новое имя не попадает под pytest'овский паттерн `test_*.py` / `*_test.py`.
- Module-level вызовы в файле (`test_item_generation()` + `print(f"Luck: {luck_chr}")`, строки 167-168) обёрнуты в `if __name__ == "__main__":` — импорт файла больше не триггерит 60 000 итераций.
- `drop_simulator.py` удалён (691 строка старой копии drop-логики без S/S+ грейдов, никем не импортировался).
- `CLAUDE.md` обновлён: команда запуска симулятора, описание, module map (убрано упоминание `drop_simulator.py`).

Эффект: импорты безопасны, кодобаза чище на ~860 строк. Внутренняя копия `Drop_Item` в симуляторе пока сохраняется — это чинится в 3.2.2 после рефакторинга drop.py (3.2.1).

#### 3.2.1. `luck` как параметр `Drop_Item` (refactor drop.py) `[M / S / done (30.04.2026)]`

**Сделано в рамках 1.1 (Phase 4 commit 4):**
- Module-level `luck_chr = ...` в `drop.py` удалён.
- Вместо него — функция `current_luck(state)` (читает `state.gym.luck_skill + equipment_luck_bonus(state) + state.char_level.skill_luck`).
- Все методы `Drop_Item` принимают `state: GameState` и зовут `current_luck(state)` в момент дропа.
- Прокачка Luck в Gym теперь применяется на следующем дропе без рестарта.
- Закрыто часть задачи **2.3** (Adventure не видит прокачку), часть **1.2** (module-level side-effects).

**Тесты:** `tests/test_drop.py:12` (`current_luck` formula); ещё 11 тестов покрывают отдельные методы Drop_Item с явным state.

Подзадача **3.2.2** (симулятор на реальном Drop_Item) — теперь разблокирована и стала проще: `drop_test_montecarlo.py` уже использует ту же сигнатуру `state: GameState`, осталось только импортировать `Drop_Item` вместо локальной копии.

#### 3.2.2. Симулятор использует реальный `Drop_Item` `[L / S / done (0.2.1f)]`

**Сделано (04.05.2026):** `drop_test_montecarlo.py` переписан с использованием реального `Drop_Item` из `drop.py`:
- Удалена локальная fork-копия `Drop_Item` + `current_luck` + `drop_percent_*` constants (~110 строк).
- Импорт `from drop import Drop_Item`.
- Используется только `Drop_Item.one_item_random_grade(hard, state)` — без полного `item_collect` (вариант B). Это значит симулятор не печатает per-item и не аппендит в `state.inventory`.
- Добавлен `walk_20k` в список difficulties (было пропущено в старой fork-копии).
- Внешний цикл по `LUCK_VALUES = [0, 5, 10, 20, 30]` — `state.gym.luck_skill = luck_value` перед каждым прогоном.
- Прогон 5 luck × 7 difficulties × 10 000 итераций = 350 000 вызовов, время ~1.1 секунды на M1.
- Вывод — таблица `difficulty × grade` с процентами для каждого luck-значения.

**Эффект:** симулятор меряет **реальный** баланс игры. Данные пригодны для тюнинга `drop_percent_*` констант. Видна разница: walk_easy с luck=0 даёт 60% c-grade / 40% none; с luck=30 — 100% c-grade (никаких none). walk_30k остаётся самым тяжёлым (даже luck=30 даёт только 21.5% s+grade, 78.5% none).

**Примечание про inventory.append:** проблема не возникла — мы используем `one_item_random_grade` напрямую, не `item_collect`, поэтому `state.inventory` не мутируется в принципе.

---

## 4. Новые фичи (по убыванию "эффект / сложность")

### 4.1. Ручной ввод шагов из главного меню `[H / S / done]`

**Сделано:** команда `+` в главном меню запускает `steps_today_manual_entry()` из `functions.py:221`. Логика `max(текущее, введённое)` — случайный ввод меньшего значения не сбрасывает данные. Невалидный ввод (буквы, отрицательные числа) — тихая отмена без рекурсии. Файлы: `functions.py` (+ функция), `game.py` (+ импорт, пункт меню, обработчик).

После появления `steps_log` (4.14) функцию надо будет переписать на запись строки в Sheet с `source='manual'`.

---

### 4.2. Отчёт "пока тебя не было" при входе в игру `[H / S / done (21.05.2026, 0.2.5e)]`

**Реализация (21.05.2026, 0.2.5e, Variant B per design discussion — read Sheets `history`):**

1. **Новый модуль `report.py`** — pure helpers:
   - `INTERESTING_EVENT_TYPES` (frozenset) — 7 passive event types (work_done / skill_upgraded / adventure_done / drop / drop_auto_collected / drop_force_sold / level_up / new_day). Player actions (skill_alloc / bank_*) НЕ включены.
   - `build_away_report(since_ts)` — читает Sheets history через `HistoryLogRepo.since`, фильтрует interesting. Silent-fail если Sheets unavailable.
   - `format_report_cli(events, since_ts)` — colorama CLI block с рамкой.
   - `build_report_view(events, since_ts)` — pre-computed dict для web template.

2. **`HistoryLogRepo.since(ts)`** в `google_sheets_db.py` — full read через `get_values(value_render_option=UNFORMATTED)` (UNFORMATTED критично для precision — те же грабли что в 4.48.5.4 с last_modified).

3. **Runtime-only поля** в `state.GameState`: `startup_report: list[dict]` + `startup_report_since_ts: float` (НЕ сериализуются).

4. **`characteristics.py:init_game_state`** — capture `prior_ts = s.timestamp_last_enter` ДО перезаписи на `now`, потом после load + max-merge → `build_away_report(prior_ts)` → store в `s.startup_report`. Try/except — report не критичен.

5. **CLI** (`game.py:play()`) — перед main loop tick'ом если startup_report non-empty → print → clear.

6. **Web** (`_dashboard_context`) — context-key `away_report` через `_build_away_report_view(state)` (вызывает build_report_view + clear startup_report). Banner template в `_status_fragment.html` с azure border-left, header «🕒 Пока тебя не было», elapsed_label, items list.

**Тесты:** 38 новых — `test_report.py` (30: types coverage + format + helpers + build), `test_sheets_repo.py` (5: HistoryLogRepo.since edge cases), `test_web_main.py` (3: banner render / absent / cleared). 1095 passed total, mypy 0 issues (70 source files).

**Cost:** +1 Sheets API call (~500-700 ms) на init_game_state — для web one-time на uvicorn startup, для CLI один раз per session.

**Display trigger:** только если есть хотя бы 1 interesting event между prior_ts и now (per user choice). Пустой report не показывается — не загромождает UI при быстрых перезапусках.

---

### 4.3. Стрик-счётчик дней подряд `[H / S / rejected (13.05.2026 — daily_bonus уже выполняет роль streak-счётчика)]`

**Отклонено 13.05.2026** — функционал уже работает:

`state.steps.daily_bonus` инкрементируется в `functions.today_steps_to_yesterday_steps()` каждый день когда `yesterday >= 10000`, сбрасывается в 0 при пропуске. Это математически идентично streak-counter'у. Значение видно в `status_bar` строкой `Energy 🔋: ... (Bonus: ... / Daily 🔋: + N / ...)` — игрок может узнать свой стрик косвенно через это число.

**Что НЕ хватает (не критично):** семантической явности — игрок может не понимать что «Daily 🔋: +7» это именно «7 дней подряд». При желании можно мини-улучшить лейбл (добавить 🔥 emoji-маркер) — это 5 минут полировки, не отдельная задача.

**Если в будущем понадобится переоткрыть:**
- Реальный use case — 4.36 (Streak Freeze) или ачивки требующие decoupled-counter от daily_bonus (например если daily_bonus capнем для баланса).
- Longest streak record — фича для мотивации бить рекорд.
- Threat warning «до конца дня осталось 2,500 для стрика».

При этом нужна будет новая task: separate `state.streak` поле + migration из daily_bonus.

---

#### Legacy plan (для истории, не выполняется)

Счётчик "N дней подряд >= 10k шагов" (`state.steps.streak_days` — новое поле). В `status_bar` показать `🔥 7 дней подряд`. Это то, что реально мотивирует ходить каждый день.

**Без экспоненциальных бонусов** — задача 4.35 (Exponential Daily Bonus) отклонена 01.05.2026 как ломающая баланс. Стрик остаётся как чистый визуальный мотиватор. Если позже потребуется привязать к нему награду — мелкая (achievement / открытие предмета в Shop), точно не множитель к `steps_daily_bonus`.

**Связана с:** 4.36 (Streak Freeze — защита от случайного сброса).

---

### 4.4. Достижения (базовый список) `[merged into 4.62 — 15.05.2026]`

**Объединена с 4.44** в новую зонтичную **4.62 Triumphs / Достижения** (концепция Destiny 2 Triumphs). MVP-trophy-список из этой задачи (первый S+ drop, streaks 10k+, 100 приключений, 1М шагов, all adventures unlocked) переезжает в подзадачу **4.62.1 MVP catalog**. Хранение `achievements: list[str]` пересмотрено в **4.62.0 Infra** в пользу `state.triumphs: dict[str, dict]` (id → tier + unlocked_at). Номер 4.4 оставлен для traceability ссылок.

#### Legacy plan (для истории)

Счётчики уже есть в `char_characteristic` (adventure counters, steps_total_used). Добавить:
- первый S+ drop
- 5/10/30 дней подряд 10k+
- 100 приключений
- 1kk steps total
- все приключения разблокированы

Хранить в `achievements: list[str]` внутри GameState. Отдельное меню "Achievements".

---

### 4.5. Daily / weekly / monthly quests `[M / M / todo]`

Процедурно генерируемые задания на разных временных шкалах с фиксированным расписанием обновления:

| Тип | Период | Обновление |
|---|---|---|
| Daily | 1 день | каждый день в 00:00 |
| Weekly | 7 дней | каждый понедельник в 00:00 |
| Monthly | месяц | 1-го числа каждого месяца в 00:00 |

**Примеры:**
- Daily: "Пройди 2 walk_normal + одну тренировку Gym" → +50 $
- Weekly: "Пройди 50k шагов за неделю" → +500 $ или 1 предмет A-grade
- Monthly: "Прокачай 3 любых навыка" → 1 предмет S-grade или Streak Freeze

**Реализация:**
1. Поля `daily_quests: list[Quest]`, `weekly_quests: list[Quest]`, `monthly_quests: list[Quest]` в `char_characteristic`.
2. При старте каждого тика проверять, не прошло ли время обновления → если прошло, регенерить новые quests.
3. Quests генерируются процедурно из шаблонов с подбором сложности по уровню игрока.
4. Reward выдаётся при выполнении (счётчик за период), оставшиеся незавершённые quests **не переносятся**.
5. UI: пункт "Quests" в главном меню или отдельная локация.
6. Save в трёх форматах.

**Зависимость:** не блокирующая. Связана с 4.44 (Achievements / Goals — quests могут быть частью системы).

---

### 4.6. История действий (зонтичная: JSONL + Sheets sync) `[M / S / done (0.2.4, 08.05.2026)]`

Append-only лог значимых игровых событий. Даёт:
- Отладку багов («что было вечером»).
- Фундамент для 4.2 (Отчёт «пока тебя не было»), 4.3 (Стрик-счётчик), 4.4 (Достижения).
- Источник данных для графиков в Sheets (4.10).

**Дизайн (08.05.2026, обсуждение):**

#### События для логирования (вариант B — значимые)

| Категория | Типы событий |
|---|---|
| Сейв | `save`, `new_day` |
| Шаги | `steps_set` (с источника manual / web / api) |
| Работа | `work_start`, `work_done` |
| Спортзал | `skill_train_start`, `skill_upgraded` |
| Приключения | `adventure_start`, `adventure_done`, `drop` (если был) |
| Банк | `deposit`, `withdraw`, `take_loan`, `repay_loan` |
| Уровень | `level_up`, `skill_alloc` |
| Инвентарь | `item_bought`, `item_sold`, `item_equipped`, `item_unequipped` |

#### Архитектура хранения — local + Sheets sync

- **Local**: `history.jsonl` (рядом с `characteristic.csv`). Sync-on-event, append, никогда не fails.
- **Sheets**: отдельный лист `history`. Sync-on-event через `HistoryLogRepo.append()`. **Best-effort, fail-silent** — если Sheets недоступен, лог только локально, событие не теряется.
- Multi-device / dashboard / multi-user — через Sheets-копию.

#### Схема события (JSONL line)

```json
{
  "v": 1,
  "ts": 1746124425.5,
  "date": "2026-05-08",
  "time": "14:30:25",
  "user_id": "default",
  "game_version": "0.2.3g",
  "type": "work_done",
  "payload": {"salary": 40, "hours": 4, "vacancy": "watchman"}
}
```

- `v` — версия схемы события (защита на будущее, пока `1`).
- `ts` — Unix timestamp (float).
- `date` / `time` — для человеко-читаемой фильтрации (опционально, можно удалить если `ts` достаточно).
- `user_id` — для multi-user (4.53), пока `"default"`.
- `game_version` — текущая версия игры (`web/main.py:VERSION`). Полезно при отладке: понять, какие фичи были на момент события.
- `type` — discrete enum (`work_done`, `skill_upgraded`, etc.).
- `payload` — type-specific dict с произвольными полями.

#### Sheets layout (лист `history`)

| Column | Type | Note |
|---|---|---|
| `ts` | float | Unix timestamp |
| `datetime` | str | `"2026-05-08 14:30:25"` для UI |
| `user_id` | str | `"default"` пока single-user |
| `game_version` | str | `"0.2.3g"` |
| `event_type` | str | `"work_done"` |
| `payload_json` | str | `json.dumps(payload)` |

По аналогии с уже существующим `steps_log`. Создание листа — миграция через `migrate_sheets.py` (расширить).

#### Стиль вызова — explicit `log_event(...)`

В каждом mutation-сайте (work_check_done, skill_training_check_done, _take_loan, _repay_loan, etc.) явный вызов `history.log_event(type, **payload)`. Проще найти grep'ом, чем декораторы / event bus.

#### Реализация

1. Новый `history.py` с:
   - `log_event(event_type: str, **payload) -> None` — единая точка записи.
   - `_write_local(event_dict)` — append в `history.jsonl`.
   - `_write_sheets(event_dict)` — append через `HistoryLogRepo`. Try/except, log warning.
2. `google_sheets_db.HistoryLogRepo` (по аналогии с `StepsLogRepo`):
   - `append(event_dict)` → `ws.append_row([ts, datetime, user_id, game_version, event_type, payload_json], value_input_option=RAW)`.
   - `_ensure_sheet()` defensive (auto-create при отсутствии).
3. `migrate_sheets.py` расширить — добавить создание листа `history` если нет.
4. `.gitignore` — добавить `history.jsonl` (личные данные игрока).
5. Вызовы `log_event(...)` в ~15 mutation-сайтах.
6. Тесты — формат события, структура schema, sync mechanism (mock Sheets), fail-silent поведение.

#### Не делается в MVP (отдельные подзадачи ниже)

- Pruning / rotation лога (4.6.1).
- CLI команда «История» для просмотра последних N событий (4.6.2).
- Re-sync missed events на восстановление Sheets (4.6.3).

#### 4.6.1. Pruning / rotation `history.jsonl` `[L / S / todo (deferred — Low priority, 26.05.2026)]`

**Статус (26.05.2026):** отложено, низкий приоритет. Реальной потребности нет — файл сейчас **368 строк / 75 КБ**. Вернуться, когда станет десятки тысяч строк (медленный full-scan, заметное место). Решается аналогично `4.14.1` (pruning steps_log) — по факту боли.

**Суть.** `history.jsonl` — append-only лог, по записи на каждое значимое событие (24+ типов: work_done, drop, skill_upgraded, level_up, deposit, …). Растёт неограниченно. Нужна стратегия ограничения размера, **не теряя данных, от которых зависят другие системы**.

**⚠️ КРИТИЧЕСКИЙ НЮАНС (появился ПОСЛЕ написания задачи — из-за Triumphs 4.62).** Полную историю реплеят несколько читателей, и часть из них опасна при наивном прунинге:

| Читатель | Что делает | Риск прунинга |
|---|---|---|
| `triumphs._replay_events_into_counters` (через `backfill_from_history` / `backfill_from_sheets_history`) | **Сбрасывает event-based счётчики в 0** и считает заново по реплею | **Высокий** — under-count |
| Web-кнопка «🌐 Backfill из Sheets» (`_validate_and_apply_backfill_sheets`) | user-triggerable → реплей Sheets-истории | **Критично** — клик после обрезки Sheets-истории СБРОСИТ triumph-прогресс |
| Iron Worker max-scan (`characteristics._scan…longest_shift`) | `max(current, replayed)`, seed из state | ✅ защищён (не уходит вниз) |
| `report.py` «Пока тебя не было» | только `HistoryLogRepo.since(recent)` | ✅ прунингу не мешает |

Live-счётчики triumphs живут в `state.triumphs[id]['count']` (persisted, forward-increment) — сам прунинг их НЕ уменьшает; опасен только **повторный backfill после обрезки**. Поэтому любая стратегия прунинга ДОЛЖНА либо сохранять агрегаты для backfill, либо сделать реплей clamped, либо не трогать backfill-источник. Из-за этой связки реальный effort выше изначального `L/S`.

**Варианты реализации:**
- **A. Rolling window** (последние N дней / N строк) — перечитать, оставить хвост, переписать. Тривиально (~20 строк), но **ломает backfill** (under-count).
- **B. Compaction с summary** — удаляемые события сворачиваются в агрегат-record (`{type:'__pruned_summary__', counts:{work_done:480,…}, max_shift_hours:14}`); backfill seed'ит из summary + реплеит хвост. Точный backfill + малый файл, но сложнее (~60-80 строк + тесты).
- **C. Архив hot+cold** — `history.jsonl` обрезается до hot-окна, обрезанное → `history_archive.jsonl` (или Sheets `history_archive`). Zero data loss; частые readers/viewer быстрые; backfill читает оба (не ускоряется, но без потерь).
- **D. Logrotate по размеру** (`history.1.jsonl` …) — классика, аналог C.
- **E. Защита backfill (ортогонально к A-D)** — реплей сделать **clamped** (`max(existing_count, replayed)` вместо reset-to-0). Тогда прунинг перестаёт быть опасным для счётчиков. Можно как отдельное усиление перед/вместе с A.

**Рекомендация при возврате:** C (архив) или B (compaction) — не ломают backfill. Вариант A — только в связке с E-clamp, иначе риск потери triumph-прогресса. Также рассмотреть прунинг Sheets-копии `history` (растёт в облаке, влияет на quota и стоимость `.since(0)`).

#### 4.6.2. CLI команда отображения истории `[L / S / done (26.05.2026, 0.2.6)]`

**Реализовано (26.05.2026, 0.2.6).** Команда `h` (RU `р`) в главном меню → `report.open_history_viewer(state)`. **Интерактивный просмотр с пагинацией:** события newest-first в рамке `[YYYY-MM-DD HH:MM] <emoji> <текст>` с per-category цветом; заголовок «страница X/Y · N событий · по K на стр.».
- **Управление:** `m`/Enter — следующая страница (более старые); `1`-`9` — размер страницы ×10 (10..90, сброс на стр.1); `0` — выход. Все события грузятся один раз (`read_recent_history(None)`), пагинация в памяти. Хелпер `_print_history_page` (печать страницы, без input — тестируемо) + `_event_timestamp_label`.
- **Источник (выбран C):** `read_recent_history(limit=None→все)` — Sheets `history` (`HistoryLogRepo.since(0)`, полная кросс-девайс картина) primary; при сетевой ошибке fallback на локальный `history.jsonl`. Оба silent-fail → «история пуста».
- **Форматтер (выбран A):** единое ядро `report._event_emoji_text(event) -> (emoji, text)` покрывает все ~30 типов (вкл. `work_extend`); CLI (`_format_event_cli` + colorama) и web (`_format_event_web`) — тонкие обёртки над ним.
- **Фикс `[? ?]`:** Sheets-`since` отдаёт `ts` + `datetime` (без отдельных `date`/`time`, в отличие от jsonl) → дата теперь форматируется из `ts` через `_event_timestamp_label`.
- **Попутный фикс:** drop-события читаются из **плоского** payload (как реально пишет `log_event`), а не из nested `p.get('item')` — раньше away-report рендерил их как «🎁 Дроп: None ?». Заодно починен away-report.

**Файлы:** `report.py` (ядро форматтера + reader + paginated viewer), `game.py` (команда `h` + RU-маппинг + help-строка). **Тесты:** 9 новых (reader Sheets/fallback/empty, viewer empty/render, пагинация next-page/page-size/last-page, extended formatter) + 2 обновлены (drop flat payload). 1315 passed, mypy 0 issues.

#### 4.6.3. Re-sync missed events после восстановления Sheets `[L / M / todo]`

Если Sheets был недоступен какое-то время — события записывались только локально. После восстановления — нужен механизм, который читает локальный лог и догоняет упущенные записи в Sheets. Можно реализовать через flag `synced_to_sheets: bool` в локальной записи или через отметку «last_synced_ts» где-то отдельно. Не блокирующее, делается когда станет реальной проблемой.

---

### 4.7. Shop (зонтичная — framework + каталог items) `[L / M / todo (M → L 21.05.2026 — нужен balance design прежде чем кодить)]`

**Объединена с 4.40** 14.05.2026 — Shop framework + расширенный каталог items под одну зонтичную, симметрично с 4.48 / 4.49 / 4.50. Раньше 4.7 была про инфру (заглушки в `shop.py`), 4.40 — про контент (каталог расходников/бустеров/etc). Концептуально это одна Shop-фича разбитая на этапы.

**Контекст:** `shop.py:280` (`shop_menu_equipment`) — заглушка. `shop.py:284` (`shop_menu_sell_items`) — тоже. Экономика сейчас однонаправленная: деньги идут только на Gym и шмотки из дропа. Магазин это сбалансировал бы.

**Связанные задачи (зависимости):**
- **4.58** Active buffs system — pre-requisite для 4.7.2 (бустеры). Вынесена в отдельную задачу 14.05.2026 как big-фича (state + display + tick + integration), независимая от Shop.
- 4.36 Streak Freeze, 4.26 Repair Kit, 4.37 Pets — связанные item-типы для 4.7.3 / 4.7.4.
- 1.6 Items as dataclass — желательная инфра-зависимость, но не блокер.

#### Подзадачи

##### 4.7.0. Framework: sell_items + equipment menu `[M / M / todo]`

Доделать заглушки в `shop.py`:
- `shop_menu_equipment` — выбор экипировки на покупку (помимо текущего clothes-стаба), preview / buy.
- `shop_menu_sell_items` — продажа предметов из инвентаря через Shop (альтернатива текущей `inventory.sold_item`).
- UI patterns (browse / preview / buy / sell) консистентно с inventory_menu и существующим shop UI.
- Тесты на новые UI flow.

##### 4.7.1. Каталог расходников (instant) `[M / S / todo (blocked by 4.7.0)]`

Простые items с мгновенным эффектом (не требуют active_buffs):
- Energy Drink (+50 эн).
- Vitamins (+10% к шагам сегодня — модификатор `state.steps.daily_bonus`).
- Energy Pack (+5 эн × 5 применений в инвентаре).

##### 4.7.2. Каталог бустеров (temporary buffs) `[M / M / todo (blocked by 4.7.0 + 4.58)]`

Items с временным эффектом (требуют active_buffs system из 4.58):
- Speed Boost (+50% Speed на 30 мин).
- Lucky Charm (+30% Luck на 1 час).
- Money Fever (×2 деньги на работе на 2 часа).
- XP Surge (+50% XP для Inspiration на 1 час).

##### 4.7.3. Стратегические items `[M / M / todo (blocked by 4.7.0)]`

- Streak Freeze (см. 4.36).
- Repair Kit (см. 4.26).
- Insurance — защита от потери дорогого предмета (требует обсуждения механики).

##### 4.7.4. Pet items `[L / S / todo (blocked by 4.7.0 + 4.37)]`

- Pet Egg, Pet Food. Зависят от 4.37 (Pets / Companion).

##### 4.7.5. Косметика (опционально) `[L / M / todo (blocked by 4.7.0)]`

Скины / визуалы. Опциональная фича для late-game.

**Реализация (общие принципы для всех подзадач):**
- Каждый item — структура: `name, category, price, effect, duration, description`.
- Save в трёх форматах (CSV / JSON / Sheets).
- Бустеры используют `active_buffs` из 4.58 — не дублировать timestamp / tick логику.

**Effort:** **M** — инкрементально по подзадачам. Каждая 4.7.X — отдельный коммит, можно делать по одной за итерацию.

---

### 4.8. Webhook-уведомления о крутых дропах `[L / S / rejected (01.06.2026 — функционал не планируется; при добавлении Telegram-бота заводить отдельную задачу)]`

**Отменена 01.06.2026.** Уведомления во внешние каналы пока не предполагаются. Если в будущем появится Telegram-бот — это будет отдельная задача под него (включая саму интеграцию webhook'а).

Изначальная идея (для истории): функция `notify(event)` шлёт POST в Telegram/Discord webhook на S+ дроп / level up / новое достижение, URL в `.env`. Технический эскиз был — Variant A (hook в `history.log_event`), threading.Thread fire-and-forget, поддержка Discord + Telegram + Generic, env vars `WEBHOOK_*`.

---

### 4.9. Мульти-сейв `[L / M / todo (M → L 21.05.2026)]`

Несколько персонажей в папке `saves/char_<name>.json`. Меню выбора при старте. После 1.1 это вопрос: добавить выбор имени сейва в `characteristics.py:load_data_from_google_sheet_or_csv()` и в `save_characteristic()`, плюс CLI-меню при старте перед загрузкой `game_state`.

---

### 4.10. Dashboard в Google Sheets `[L / M / rejected (01.06.2026 — не нужна, замещена web-дашбордом 4.48.1)]`

**Отменена 01.06.2026.** web Dashboard (4.48.1) уже даёт нужную визуализацию прогресса в реальном времени; отдельный Sheets-дашборд избыточен.

Изначальная идея (для истории): отдельный лист `daily_stats` со snapshot'ом раз в день (шаги, энергия, уровень, деньги) + нативный график Sheets, ноль нового UI-кода.

---

### 4.11. Negative events / "налог на бездействие" `[L / S / rejected (01.06.2026 — риск демотивации)]`

**Отменена 01.06.2026.** Штраф за простой демотивирует: игрок, вернувшись после паузы и увидев потерю денег / сброс стрика (в пределе — 0 золота), может бросить игру совсем вместо того чтобы продолжить. Награды-only подход безопаснее для habit-трекера.

Изначальная идея (для истории): если игрок не ходил 3 дня — маленькая потеря денег "за еду" + сброс стрика, чтобы выбор "пройти 10k сегодня" имел больший вес.

---

### 4.12. Сезонные события `[L / L / todo]`

Временный бонус к дропу в течение 2 недель, уникальное приключение с эксклюзивной наградой. Требует инфраструктуру для активных модификаторов (1.1 + 4.5).

---

### 4.13. Google Apps Script + iOS Shortcut для автоматической отправки шагов `[L / M / todo (отложено 13.05.2026 — приоритет понижен H→L)]`

**Обсуждение 15.12.2026 (владелец решил пока не делать).** Игра на iPhone открыта значком на экране «Домой», но это сайт: «Здоровье» ему недоступно. Варианты «по запросу» вместо часового конвейера ниже: (а) кнопка в шапке игры запускает команду из «Команд» – перекидывает в другое приложение, возвращаться вручную (владельцу это не понравилось); (б) команда запускается снаружи – значок, виджет, касание задней крышки, кнопка действия – без переключения, а в игре только кнопка «Обновить» (перечитать данные с сервера, задача 4.54.0.1). На стороне игры в обоих случаях нужны: ключ доступа для `POST /api/steps` (с 0.3.0 без входа API отвечает 401; ключ выдавать на «Настройках», показывать один раз), снять лимит 20 000 за ввод для шагов из «Здоровья» (он от опечаток), отправка в открытый сейв. Правило «берётся большее значение» уже есть (меньшее сервер отклоняет) – браслет владельца считает больше телефона. Не выяснено: пишет ли приложение браслета шаги в «Здоровье» (тогда ручной ввод не нужен); запускается ли команда из сайта-значка и выполняется ли она снаружи без открытия «Команд» – проверить на телефоне до кода.

**⏸ Отложено (01.05.2026):** в текущей дорожной карте отказались от iPhone Shortcut в пользу прямого ввода через CLI / Web / API (4.48.2 `POST /api/steps`). Apps Script и Shortcut могут вернуться позже как альтернативный канал, если потребуется автономный фоновой синк без открытия игры.

Конвейер, который раз в час отправляет шаги с iPhone в Google Sheet без участия игры.

**Компоненты:**
1. Web App на Google Apps Script, привязанный к существующей таблице. Принимает POST `{user_id, steps, ts}`, пишет строку в лист `steps_log`. Выдаёт публичный URL (`anyone with the link`, но логику защиты от чужих запросов добавить проверкой `user_id` + секретного токена в POST).
2. iOS Shortcut на iPhone:
   - Читает `Health -> Steps -> Today`.
   - POST на URL Apps Script с JSON.
   - В начале — блок "если час между 02 и 08 — выход", чтобы не писать ночью.
3. iOS Automations:
   - Часовые триггеры 08:00–23:00 на запуск Shortcut'а (16 автоматизаций, "Run Immediately" = on).
   - Плюс иконка на Home Screen для ручного запуска (когда хочешь подтвердить свежие шаги немедленно).

**Блокируется 4.14** — endpoint должен писать в отдельный лист `steps_log`, а не в `game_state`.

**⚠️ Deprecated by 4.48.2 (2026-04-29):** после реализации FastAPI backend (4.48) iOS Shortcut будет POST'ить шаги напрямую в свой `/api/steps`, минуя Apps Script. Apps Script остаётся как **fallback** — если решим не реализовывать, или если 4.48 откладывается.

---

### 4.14. Разделить Google Sheets: `game_state` + `steps_log` `[H / S / done (01.05.2026)]`

**Сделано:** один лист Key/Value заменён на два специализированных листа.

**Структура (финальная):**
- `game_state` — переименован из `Sheet1`. Snapshot текущего GameState через flat-dict от `state.to_dict()`.
- `steps_log` — append-only лог замеров. Колонки: `ts` (Unix timestamp `float`) | `user_id` (string, дефолт `'alex'` из `config.DEFAULT_USER_ID`) | `steps` (int) | `source` (`'manual'` / `'auto'` / `'web'`).

**Технические решения (01.05.2026):**
- **`ts` как Unix timestamp**, не ISO-8601 — компактнее в Sheets, парсинг через `datetime.fromtimestamp()` тривиален. Форматирование в человекочитаемую дату — на UI-слое, не в логе.
- **API через классы**: `GameStateRepo` (save/load) и `StepsLogRepo` (append/for_day) в `google_sheets_db.py`.
- **Lazy singleton client** (`_get_client()`) — одна авторизация на весь процесс вместо ~0.5 сек на каждый save/load.
- **Auto-create `steps_log` листа** в `StepsLogRepo._ensure_sheet()` — защитный fallback если миграция не прошла. Удаление в задаче **4.14.2**.
- **Запись в `steps_log` — только при явном `s` (Save) или `q` (Save & Exit)**, не при каждом вводе `+N`. Промежуточные изменения теряются — для max-merge (4.15) важен только максимум за день. Это даёт offline-mode: ввёл шаги → сменил решение → выход без save → данные не уехали в Sheets.
- **Локальный CSV/JSON save идёт первым**, потом Sheets. Если Sheets падает — игра продолжается оффлайн с актуальными local saves.
- **iPhone Shortcut (4.13)** отложен — ввод теперь через CLI / Web / API (4.48.2 `POST /api/steps`).

**Новый файл:** `migrate_sheets.py` (idempotent миграционный скрипт):
- Переименовывает `Sheet1` → `game_state` если нужно.
- Создаёт `steps_log` с заголовком если нет.
- Запускается **вручную один раз**: `python migrate_sheets.py`.

**Изменения в коде:**
- `google_sheets_db.py` полностью переписан: классы `GameStateRepo` + `StepsLogRepo` + lazy `_get_client()` + pure helpers `_state_dict_to_rows` / `_rows_to_state_dict` / `_format_steps_entry`. Старые функции `save_char_characteristic_to_google_sheet` / `load_char_characteristic_from_google_sheet` удалены.
- `characteristics.py` — `init_game_state()` использует `GameStateRepo().load()` вместо удалённой функции.
- `game.py` — `_sync_to_cloud()` хелпер: local save (CSV/JSON) → `GameStateRepo().save(state.to_dict())` → `StepsLogRepo().append(...)`. `load_from_cloud` через `GameStateRepo().load()`.
- `config.py` — `GAME_STATE_SHEET_NAME = "game_state"`, `STEPS_LOG_SHEET_NAME = "steps_log"`, `DEFAULT_USER_ID = "alex"`.

**Тесты:** `tests/test_sheets_repo.py` — 21 тест (round-trip rows ↔ dict, format_steps_entry, GameStateRepo save/load с моком gspread, StepsLogRepo append/for_day с фильтрацией по user/date и malformed rows).

**Разблокирует:** 4.15 (max-merge стратегия), 4.48.2 (POST /api/steps).

#### 4.14.1. Pruning steps_log `[L / S / todo (отложено — реализовать при реальной потребности)]`

Лог append-only — за год набирается ~16 000 строк (один игрок, ввод раз в час 16 ч/день). Лимит Sheets — 10M ячеек, поэтому не критично, но в перспективе пригодится стратегия:
- Rolling window: оставить только последние N дней (e.g. 90).
- Архивный лист: `steps_log_archive` с старыми записями.
- Compaction: один-агрегат-в-день вместо per-измерение (теряем источник, но компактно).

Реализуется при первой реальной потребности (e.g. лог стал тормозить на чтении или приближается к лимиту).

**Статус (07.05.2026):** отложено. Сейчас лог небольшой (несколько сотен строк), чтение мгновенное, max-merge работает быстро. Возобновить когда:
- старт игры начнёт ощутимо тормозить из-за чтения `steps_log` (subjective: > 1 секунды на load), ИЛИ
- лог приблизится к 10k строк, ИЛИ
- появится multi-user support (4.53) — тогда лог раздуется быстрее × N игроков.

#### 4.14.2. Удалить auto-check `_ensure_sheet()` после миграции `[L / XS / todo (отложено — выполнить после миграции на втором ноутбуке)]`

Сейчас `StepsLogRepo._ensure_sheet()` создаёт лист если его нет — защитный fallback на случай, если кто-то клонирует код без запуска `migrate_sheets.py`. После того как миграция точно прошла на всех окружениях (laptop + VPS, когда появится), можно удалить эту ветку — `_worksheet()` будет просто бросать `WorksheetNotFound` и заставлять явно запустить миграцию.

**Статус (07.05.2026):** отложено. Сейчас актуальное окружение только один лэптоп. Удалять auto-check имеет смысл когда `python migrate_sheets.py` будет запущен на **всех** окружениях, где может быть запущена игра — в первую очередь на втором ноутбуке (когда появится / будет настроен). До тех пор `_ensure_sheet()` остаётся как страховка для свежего клона.

#### 4.14.3. Offline queue для steps_log `[L / S / todo (20.05.2026 — пересмотрен приоритет M → L; стабильный интернет, реальной потребности нет)]`

Сейчас при сетевом сбое во время `Save & Exit` — Sheets-вызов кидает ошибку наверх. CSV/JSON уже сохранены, но запись в `steps_log` потеряна. Для надёжности при offline-сценариях:
- Локальный JSON-файл `pending_steps_log.jsonl` с очередью записей.
- При неудаче `StepsLogRepo.append()` — добавить в очередь.
- При следующем успешном save — слить очередь в Sheets.

Не критично для single-player MVP. Делается, если оффлайн станет регулярным.

---

### 4.15. Merge-стратегия шагов: `max(все записи за сегодня)` `[H / S / done (01.05.2026)]`

**Сделано:** `apply_steps_log_max_merge(state)` в `characteristics.py` поднимает `state.steps.today` до максимума по записям лога за сегодня + пересчитывает `state.steps.can_use` если today изменился. Silent-fail при сетевой ошибке (steps_log недоступен — оставляем как есть). Вызывается:
- В `init_game_state()` после load — для CLI start.
- В `web.sync.try_reload_state()` после load — для web F5 / pull-to-refresh.

**Контекст:** до этого фикса 4.48.2 имела смущающий баг — web ввёл шаги 1500, переоткрыл страницу или CLI — и видел старое значение из `game_state` листа. Причина: `_apply_new_steps` пишет только в `steps_log`, не обновляя `game_state` snapshot. Без max-merge при load — никто не читал `steps_log`. Теперь любой канал ввода (CLI / Web / iPhone Shortcut) применяется немедленно при следующем старте/F5.

**Тесты:** `tests/test_steps_max_merge.py` — 6 тестов (raises today, doesn't lower, picks max from multiple, empty log no-op, silent fail on Sheets error, recomputes can_use with bonuses).

**Версия:** `0.2.0i`.

Когда игра спрашивает "сколько шагов сегодня", читает все строки `steps_log` с `date(ts) == today` и `user_id == self` и возвращает **максимум** по полю `steps`.

**Почему max:** Mi Fitness может отстать или дать 0 в момент синка. Ручной ввод всегда актуален (игрок смотрит на браслет прямо сейчас). Максимум = "самое свежее реальное значение, которое кто-либо видел".

**Нюанс:** поле `steps` в логе — это **абсолютное значение за день**, а не инкремент. Не суммируем, а берём max.

---

### 4.16. Удалить Fitness API `[H / S / done]`

**Сделано (2026-04-27).** Изначально задача была "deprecate после недели работы нового pipeline". Решено вырезать сейчас, поскольку Fitness API фактически не работал у пользователя (нет валидных credentials, при старте выводил шумные сообщения "Файл token.json не найден"), а ручной ввод (`+`, задача 4.1) уже работает.

**Удалено:**
- `api.py` (122 строки) — модуль Fitness API.
- `get_token_fitnes_api.py` (92 строки) — OAuth-flow для Google Fit.
- Функции `steps_today_update_manual()` (~80 строк) и `steps_today_update_manual_nocodeapi_old()` (~25 строк) из `functions.py`.
- Закомментированный `#print(steps_today_update_manual())` (`functions.py:399`).
- Импорты `from api import ...` и `from get_token_fitnes_api import ...` в `characteristics.py`, `functions.py`.
- Пункт меню `0` "Обновить кол-во шагов через API" в `game.py` (диспатч + текст).
- Зависимости из `requirements.txt`: `requests`, `google-auth`, `google-auth-oauthlib` (gspread не зависит от google-auth, использует oauth2client).
- Строки `.gitignore`: `token.json`, `fitness_api_credential.txt/.json`, `/fitness_api_credential_.txt`.

**Изменено:**
- `characteristics.py:steps_today()` — теперь возвращает `loaded_data_char_characteristic.get('steps_today', 0)` вместо вызова `api.steps_today_update()`. Сетевых запросов при импорте больше нет.
- `functions.py:save_game_date_last_enter()` — на смену даты теперь сбрасывает `char_characteristic['steps_today'] = 0` (раньше делал HTTP-запрос). Игрок вводит фактическое значение через `+`.
- `CLAUDE.md` — секции "Step-count integration (Google Fit)" заменена на "Step-count input"; убраны упоминания `api.py`, `get_token_fitnes_api.py`, `token.json`, `fitness_api_credential.json`; `requirements.txt` команды без `get_token_fitnes_api.py`.
- `docs/game_console.md` — раздел 5 переписан (одна секция 5.1 "Источник: ручной ввод" вместо двух Google Fit / manual); таблица команд главного меню без пункта `0`; раздел 1.2 без OAuth-credentials; раздел 6.1 без упоминания `api.py`; раздел 8 без строки про Fitness API.

**Будущее:** конвейер iPhone → Google Sheets через iOS Shortcut запланирован в задачах **4.13** + **4.14** + **4.15**. После их реализации `steps_today()` сможет читать из `steps_log` (отдельного листа Sheets); потребуется переписать функцию ещё раз.

---

### 4.17. PyInstaller: сборка `.app` для личного использования на Mac `[M / S / todo]`

Собрать консольную версию в `2Walks.app` для запуска двойным кликом из `/Applications`.

**Команда:** `pyinstaller --onefile --windowed --icon=icons/2walks.ico --name=2Walks game.py`

**Нюансы:**
- Credentials (`credentials/2walks_service_account.json`) включать в бандл через `--add-data`.
- Gatekeeper на Mac попросит "Open Anyway" при первом запуске — это ок для личного использования.
- На Apple Silicon: собирать на Apple Silicon Mac, чтобы не было Rosetta.
- Проверить, что относительные пути до `characteristic.csv`/`.txt`/`save.txt` не ломаются при запуске из `.app` (PyInstaller меняет CWD).

---

### 4.18. Offline/lite-сборка для раздачи друзьям `[L / M / todo]`

Стриппнутая версия без Google Sheets и Fitness API: локальный JSON-сейв, ручной ввод шагов, ничего в облако.

**Делать только когда:** появится реальный второй игрок, который сказал "хочу поиграть". Не на спекуляцию.

**Что вырезается:**
- `google_sheets_db.py` — убрать или заменить на no-op.
- `credentials/` — не бандлить.

Сборка: `pyinstaller --onefile --name=2Walks-Lite game.py` с `config.py`-флагом `OFFLINE_MODE=True`.

---

### 4.19. Pity system для дропа `[M / M / done (0.2.7a, 17.06.2026)]`

Механика "подкручивания" шанса дропа после серии неудач. Известна как *pity system* / *bad luck protection* / *mercy mechanic* (термин из Genshin Impact и подобных).

**Идея:** если игрок несколько раз подряд прошёл walk и ничего не выпало — шанс получить предмет растёт. При успешном дропе счётчик сбрасывается.

> 📄 **Полный дизайн + статистика (вероятности дропа по всем walk × luck, MC-симуляции) — [`docs/drop_mechanics.md`](../docs/drop_mechanics.md) §7.** Ниже — краткая выжимка.

**Финализированный дизайн (17.06.2026): RE-ROLL (вариант 2), без cap.**

- Счётчики **per-walk** (7 штук): `c` = число приключений **подряд**, завершившихся полностью пустыми.
- На заходе делаем **`1 + c` независимых вызовов** `one_item_random_grade`, останавливаемся на первом дропе.
- Заход полностью пустой (все попытки miss) → `c += 1`. Любой дроп → `c = 0`.

**Почему именно re-roll, а не «+5% к шансу за промах» (отвергнуто):**
- Дроп двухстадийный (гейт + конкуренция тиеров грейда, см. docs §2). Буст гейта упирается в «пол» вероятности из-за 2-й стадии — на endgame почти не работает (walk_30k 34→37% максимум, серии до 27 остаются). Saturation на pity≈2–4.
- Re-roll = свежий двухстадийный ролл → **пробивает пол** (`P = 1−(1−p)^(1+c) → 1`) и **сохраняет grade-иерархию** (walk_30k всегда только S+, walk_easy от re-roll'ов S+ не родит).

**Подтверждено симулятором** (`scratch_pity_sim.py`, MC 200k приключений/клетку, luck 1..30):
- Worst-case серия пустых заходов подрезана с 27–31 → **5–7** даже при luck=1, встречается ~1–10 раз на 200k (≈0.0005–0.005%).
- Стоимость механики — ср. **1.0–1.55** попытки на поход (включается редко, только при невезении).
- DROP-RATE endgame (luck=10): walk_30k 34→49%, walk_25k 42→55%; иерархия walk сохранена.

**Cap не нужен** — серии не выходят за ~8, `cap=10` в MC давал идентичные числа. Решено не вводить ради простоты.

**Реализация (0.2.7a):**
- `state.py`: `AdventureSession.pity: dict[str,int]` (7 walk-ключей, зеркально `counters`) + round-trip через flat-ключи `pity_walk_*`. Legacy сейвы → старт с 0.
- `drop.py`: цикл `1 + c` грейд-роллов + инкремент/reset в `Drop_Item.item_collect` (там есть `hard` и `state`); на STALE откатывается со state. Реролл касается ТОЛЬКО грейд-ролла; тип/качество/цена — один раз для выпавшего грейда.
- Отображение %: `compute_grade_probabilities_with_pity` (CLI `adventure._format_reward` + web `_build_adventure_view`) поверх `apply_pity_to_probabilities` (rescale `(1−q^m)/(1−q)`, `nothing=q^m`). Базовая `compute_grade_probabilities` осталась single-attempt (MC-parity).
- UX: pity невидим (счётчик не показывается), но % в меню Adventure растут с серией.

**Тесты:** +14 в `tests/test_drop.py` (математика rescale: pity=0/nothing=q^m/сумма=1/скаляр/границы q=0,q=1; `with_pity` читает счётчик; item_collect инкремент/reset/реролл-до-дропа/ровно 1+c попыток; round-trip + legacy defaults) + pity-ключи в test_state expected_keys. 1503 passed, mypy 0 issues.

**Разблокировано:** 3.2.1 (luck в сигнатуре) давно сделана — блокер снят. Анализ + реализация — сессия 17.06.2026. Полный дизайн + статистика — [`docs/drop_mechanics.md`](../docs/drop_mechanics.md) §7.

---

### 4.20. Новый навык: Экономия денег / Money Saving (-1% к тратам) `[M / S / done (0.2.3a, 07.05.2026)]`

Навык для экономии денег. Каждый уровень снижает стоимость денежных трат на 1%. Применяется к Gym training + Shop purchases. НЕ применяется к Work salary (доход), Bank deposit/withdraw, Bank loan repay.

**Дизайн (07.05.2026):**
- Title: «Экономия денег», icon 🏷, internal field `money_saving: int = 0`.
- Формула — **линейная** `cost * (1 - skill/100)` (выбрана пользователем, несмотря на «риск 0»). На skill=100 цена = 0$ (бесплатно). При skill > 100 — clamp до 0 (нет «отрицательной цены»). diminishing returns / cap альтернативы отвергнуты ради простоты.
- Возвращаемый тип — `float`, всегда `round(..., 2)` (макс 2 знака после запятой).
- `state.money: float` (с 0.2.2) — копейки сохраняются и текут корректно.

**Реализация (07.05.2026):**

1. `state.GymSkills.money_saving: int = 0` — поле с round-trip.
2. `bonus.py:apply_money_saving(cost: float, state) -> float` — `round(max(0.0, cost * (1 - skill/100)), 2)`. Pure helper.
3. `actions.try_spend(...)` — сигнатура `money: float = 0.0` (поднята с int). state.money: float уже принимает.
4. `gym.py` — все 4 точки `cost['money']` обёрнуты в `apply_money_saving`:
   - `format_lvl_up_info` (display) — формат `:,.2f`.
   - `get_lvl_up_info` (display) — формат `:,.2f`.
   - `Skill_Training.check_requirements` — сравнение и сообщение о нехватке.
   - `Skill_Training.start_skill_training` — передача в `try_spend`.
5. `shop.py` — все 4 точки покупок (cheeseburger / coffee / 3 кед):
   - `_buy_item` сигнатура `cost: float`.
   - Display цен через `apply_money_saving(base, state)`, формат `:,.2f`.
   - Сообщения «Не хватает» с float-разницей.
6. `web/main.py:_build_gym_skills` и `_validate_and_apply_training` — передают через `apply_money_saving`. Сообщение о нехватке формат `:,.2f`.
7. `gym.py:_SKILL_DESCRIPTIONS['money_saving']` — title «Экономия денег».
8. `gym_menu skill_options` — пункт `'13'`.
9. `web._GYM_SKILL_DISPLAY['money_saving']` — icon 🏷, available=True.

**Тесты:** 8 в test_bonus.py (no skill / linear / fractional / round to 2 / skill 100 → 0 / skill 150 clamp / cost 0 / тип float), 4 в test_bank.py (skill в _SKILL_DESCRIPTIONS / _GYM_SKILL_DISPLAY, try_spend принимает float, _buy_item с дисконтом). 2 теста в test_state.py (expected_keys + 1 ключ). 2 теста в test_web_main.py (13 skills, 14 details). All 522 tests pass (510 + 12), mypy 0 issues.

**Версия:** `0.2.3a` (мини-фича в рамках 0.2.3).

**Что НЕ делалось:** применение к Bank operations (отвергнуто как exploit-prone), применение к Adventure money cost (там нет money cost).

#### 4.20.1. Аудит округления цен / денег по всему коду `[M / S / done (0.2.3b, 07.05.2026)]`

**Решение (07.05.2026):** Стратегия A — унифицировать **всё** на `:,.2f` через единый helper. Это гарантирует точность отображения копеек везде где они могут появиться.

**Реализация:**

1. Новый helper `functions_02.format_money(amount: float, decimals: int = 2) -> str` — plain text без `$` / colorama, единая точка форматирования. Default `:,.2f`.
2. `bank.py:_format_money` (раньше приватный) — заменён на alias `format_money` из `functions_02`. Семантика та же.
3. **Все display-точки** money / wallet / cost обёрнуты через `format_money(...)`:
   - `functions.py:status_bar` — Money line.
   - `gym.py` — header Money + 4 точки cost (format_lvl_up_info, get_lvl_up_info, check_requirements not enough message).
   - `shop.py` — `_money_line` (wallet) + 4 cost displays (cheeseburger / coffee / 3 кед) + покупка-success + «не хватает».
   - `adventure.py` — header Money.
   - `web/main.py` — сообщение о нехватке в `_validate_and_apply_training`.
   - `web/templates/_status_fragment.html` — Stats Money через Jinja-global `format_money` (зарегистрирован как `format_hours` ранее).
4. `bank.py` — продолжает использовать helper через alias (без regression).

**Перешли с `:,.0f` на `:,.2f`** — везде. Wallet displays теперь показывают `2,038.00 $` вместо `2,038 $` (единообразие важнее компактности; копейки могут появиться в любой момент после Bank-операций).

**Тесты:** 8 новых в `test_functions_02.py` (default 2 decimals / thousand separator / round / decimals=0 / negative / no-$ / int-input / typical game values). 1 существующий в `test_actions.py` обновлён под float-точность. All 530 tests pass (522 + 8), mypy 0 issues.

**Версия:** `0.2.3b` (follow-up к 0.2.3a / 4.20).

**Что НЕ делалось:** smart formatter с drop `.00` для целых (опция C из обсуждения) — отвергнуто ради консистентности; переход на разные locale separators (например `1 234,56` вместо `1,234.56`) — пока не нужно, делается через параметр в format_money если понадобится.

---

### 4.21. Разделить Speed на два навыка: Speed + Energy Regen `[M / M / done in 0.2.4i (13.05.2026)]`

Сейчас `speed_skill` влияет на:
1. Длительность активностей (Gym training, Work shifts, Adventure walks) — `speed_skill_equipment_and_level_bonus()` в `skill_bonus.py`.
2. Скорость регенерации энергии — тот же helper вызывается в `energy_time_charge()` (`functions.py`) для интервала 60 сек.

Это **связывает несвязанные механики**: игрок прокачал Speed для быстрых тренировок и невольно получил быстрый regen энергии. Хочется разделить на два независимых выбора.

**Целевая модель:**
- `speed_skill` — только длительность активностей (как сейчас, минус regen). Equipment с `characteristic='speed_skill'` И `state.char_level.skill_speed` продолжают работать тут (бонусы остаются).
- Новый `energy_regen_skill` — только скорость регенерации энергии. Берёт бонус **только** из Gym-скилла + новой CharLevel-allocation `skill_energy_regen`. Equipment **не влияет** в V1 (V2-задача).

#### Решения по дизайну (13.05.2026)

| Вопрос | Решение |
|---|---|
| Equipment `characteristic='speed_skill'` после разделения | Влияет ТОЛЬКО на длительность активностей (как и было). Не влияет на regen. |
| CharLevel `skill_speed` после разделения | Остаётся ТОЛЬКО для длительности. Прокачка не сбрасывается. |
| CharLevel `skill_energy_regen` (новый) | Включаем в эту задачу. Allocation menu расширяется 4 → 5 опций. |
| Migration Gym `energy_regen_skill` для existing saves | **β — start at 0**. Не копируем speed_skill. Игрок видит новый скилл с 0, прокачивает с нуля. Regen становится медленнее (interval 60 → ~52 сек для текущих игроков с Speed 14) пока не докачает. |
| Migration CharLevel `skill_energy_regen` | **β — start at 0**, не копируем skill_speed. Тоже прокачивается с нуля. |
| Position в Gym menu | Slot 3 (сразу после Energy Max). Все остальные сдвигаются +1 (4-16 → 5-17). 17 скиллов total. |
| Icon в web `_GYM_SKILL_DISPLAY` | 🔋⚡ (батарея + молния) — комбо для regen. |
| Equipment `characteristic='energy_regen'` тип дропа | **V2 — отдельная задача 4.57**, не делаем в этой. |
| Версия | **0.2.4i** |

#### Список изменений по файлам

**Code:**

1. **`state.py`**
   - `GymSkills.energy_regen_skill: int = 0` (новое поле).
   - `CharLevel.skill_energy_regen: int = 0` (новое поле).
   - `to_dict`: + `'energy_regen_skill'` + `'lvl_up_skill_energy_regen'`.
   - `from_dict`: `int(d.get('energy_regen_skill', 0))` + `int(d.get('lvl_up_skill_energy_regen', 0))`.
   - Legacy сейвы без полей → default 0 (β).

2. **`bonus.py`**
   - Новый helper: `energy_regen_interval(base_seconds: int, state: GameState) -> int`
     - Формула: `base - (base / 100) * (state.gym.energy_regen_skill + state.char_level.skill_energy_regen)`.
     - Pure. Equipment не учитывается (V2).

3. **`functions.py`**
   - `energy_time_charge()`: заменить `interval = speed_skill_equipment_and_level_bonus(60, state)` → `interval = energy_regen_interval(60, state)`.
   - `char_info` display: добавить строку «- Регенерация энергии: +N%».
   - Print с countdown (+ 1 эн. через: ...) → тоже использует `energy_regen_interval`.

4. **`web/main.py`**
   - `_dashboard_context`: `energy_interval_sec = energy_regen_interval(60, state)`.
   - `_GYM_SKILL_DISPLAY['energy_regen_skill']` — entry с иконкой 🔋⚡, position сразу после `energy_max_skill`.
   - `_SKILL_DISPLAY` (CharLevel allocation): добавить `'energy_regen'` entry для 5-й кнопки.

5. **`gym.py`**
   - `_SKILL_DESCRIPTIONS['energy_regen_skill']` — entry.
   - `gym_menu skill_options`: вставить `'3': ('energy_regen_skill', ...)`, сдвинуть существующие 3-16 на 4-17.

6. **`level.py`**
   - `CharLevel.menu_skill_point_allocation`: добавить 5-ю опцию «5. Регенерация энергии».
   - `lvl_up_skill_energy_regen` поле в распределении.

7. **`skill_training_data.py`** — НЕ требуется изменений (общая таблица `skill_training_table` подходит для нового скилла).

**Tests:**

| Файл | Изменения |
|---|---|
| `tests/test_state.py` | expected_keys: 61 → 63 (+ `energy_regen_skill` + `lvl_up_skill_energy_regen`). Round-trip тест. Legacy default тест. |
| `tests/test_bonus.py` | +5 тестов для `energy_regen_interval` (sanity, linear, edge cases). |
| `tests/test_functions.py` | `energy_time_charge` использует новый helper, не зависит от speed_skill. |
| `tests/test_web_main.py` | gym_skills order 16 → 17. CharLevel allocation skill_options 4 → 5. |
| `tests/test_level.py` (если есть) | menu_skill_point_allocation добавляет skill_energy_regen. |

**Docs:**

- `CLAUDE.md` — skill count 16 → 17. Описание разделения в bonus.py секции.
- `docs/game_console.md` — раздел 7 (energy regen): новая формула. Раздел про CharLevel allocation: 4 → 5 опций.
- `changelog.txt` — entry 0.2.4i.

#### Выпуск-нотис для игрока (в changelog)

> **Внимание:** в 0.2.4i `Speed` skill разделён на два: `Speed` (длительность активностей) и `Energy Regen` (скорость regen). Существующие сейвы получают `energy_regen_skill = 0` (нужно прокачать с нуля). Regen энергии становится медленнее пока новый скилл не прокачается. Скилл `Speed` остаётся как был — длительность тренировок / работ / приключений не изменилась.

---

---

### 4.22. Новые навыки: Energy Optimization per-activity (-1% к энергозатратам) `[M / M / done in 0.2.4j (13.05.2026)]`

Группа из **трёх навыков**, симметрично существующим `move_optimization_adventure / gym / work`. Каждый снижает стоимость энергии для своей категории активностей на 1% за уровень.

**Цель разбиения** — увеличить количество прокачиваемых навыков (стимул больше ходить), а не давать один универсальный мульти-эффект.

**Глобальная цель скиллов** — не просто «сэкономить энергию», а **разблокировать прогрессию**: дать игроку возможность прокачивать навыки в Спортзале / делать high-tier Adventures / запускать длинные Work shifts, когда базовая стоимость превышает текущий `energy_max`. Конкретный кейс: Stamina lvl 19 стоит 95 эн, а `energy_max` = 65. Без energy_optimization это полная блокировка.

#### Новые навыки

- `energy_optimization_adventure` — экономия энергии в Adventure (`adventure.py`).
- `energy_optimization_gym` — экономия энергии в Gym training (`gym.py`).
- `energy_optimization_work` — экономия энергии в Work shifts (`work.py`).

#### Дизайн-решения (13.05.2026, обсуждение)

| Вопрос | Решение |
|---|---|
| Формула | Линейная `-1% за уровень`, **clamp `max(1, int(adjusted))`** — никогда не бесплатно. |
| Сравнение с другими reduction-скиллами | Match с `move_optimization_*` / `money_saving` / `trader` — все используют `int(base × (1 − skill/100))`. Никаких diminishing/cap для consistency. |
| **Round behaviour** | `int()` truncate финальной стоимости = savings округляются ВВЕРХ. Например base=10, skill=1: cost=int(9.9)=9, saving=1 (0.1 округлено до 1). |
| **Application scope для Work** | На **TOTAL** (per_hour × hours), НЕ per-hour. Это убирает плато в low-base активностях (watchman 4 эн/ч: per-hour rounding давал бы saving=1 на skill 1-25, total approach даёт линейный saving). |
| Application scope для Gym / Adventure | На single transaction (base = total, нет batching). |
| **Min cost = 1** | `max(1, int(adjusted))` — игрок никогда не платит 0 энергии. Защита от skill=100 эксплоита. |
| Migration legacy сейвов | β-вариант — все 3 новых скилла начинают с 0. |
| Position в Gym menu | Сразу после `move_optimization_*` (поз. 9-11). 17 → **20 опций**. neatness/money trilogy/bank/inspiration/backpack сдвигаются 9-17 → 12-20. |
| Title (CLI + web) | «Экономия энергии в Adventure / Gym / Work». |
| Icon (web) | 🗺️⚡ / 🏋⚡ / 🏭⚡ — match с move_opt icons + молния. |
| Adventure architecture | **Отдельный helper** `apply_energy_optimization_adventure(adv_data, state)` мутирует `adv_data['energy']`. Вызывается в `Adventure.__init__` после `apply_move_optimization_adventure`. |
| Equipment characteristic | НЕТ. Match `move_optimization_*` pattern. |
| CharLevel allocation | НЕТ. Match `move_optimization_*` (CharLevel skill allocation остаётся 5 опций после 4.21). |
| Skill training cost | Общая `skill_training_table` (без отдельной таблицы для energy_opt). |
| Версия | **0.2.4j**. |

#### Implementation plan

**Code:**

1. **`state.py`** — 3 новых поля `GymSkills.energy_optimization_{adventure,gym,work}: int = 0` + round-trip flat-keys.

2. **`bonus.py`** — 3 helper'а:
   ```python
   def apply_energy_optimization_adventure(adv_data: dict, state) -> dict:
       adjusted = adv_data['energy'] * (1 - state.gym.energy_optimization_adventure / 100)
       adv_data['energy'] = max(1, int(adjusted))
       return adv_data

   def apply_energy_optimization_gym(energy: int, state) -> int:
       adjusted = energy * (1 - state.gym.energy_optimization_gym / 100)
       return max(1, int(adjusted))

   def apply_energy_optimization_work(energy: int, state) -> int:
       """Применяется к TOTAL energy (per_hour × hours), не per-hour."""
       adjusted = energy * (1 - state.gym.energy_optimization_work / 100)
       return max(1, int(adjusted))
   ```

3. **`adventure.py`** — в `Adventure.__init__` для каждого приключения после `apply_move_optimization_adventure`:
   ```python
   data = dict(adventure_data_table[name])
   data = apply_move_optimization_adventure(data, state)
   data = apply_energy_optimization_adventure(data, state)
   ```

4. **`gym.py`** — wrap `cost['energy']` в `apply_energy_optimization_gym(cost['energy'], state)`:
   - В `start_skill_training` перед `try_spend`.
   - В cost preview меню (display).

5. **`work.py`** — wrap `energy_per_hour × hours` через helper:
   - В `check_requirements`: `energy_cost = apply_energy_optimization_work(per_hour × hours, state)` перед `try_spend`.
   - В UI / hour_options: каждая опция показывает optimized total.
   - `max_hours_by_energy` — новый helper с loop (max 8 итераций) находит максимальное h, где optimized total ≤ state.energy. Без этого игрок видит конс ервативный cap и не понимает что может больше.

6. **`gym.py`** — `_SKILL_DESCRIPTIONS` + skill_options menu (положение 9-11, сдвиг 12-20 для остальных).

7. **`web/main.py`** — `_GYM_SKILL_DISPLAY` с тремя entries и иконками 🗺️⚡ / 🏋⚡ / 🏭⚡. `_build_hour_options` / `_build_work_vacancies` показывают optimized total.

**Tests:**

| Файл | Изменения |
|---|---|
| `tests/test_state.py` | expected_keys 63 → 66 (3 новых поля). |
| `tests/test_bonus.py` | +9 тестов (sanity / linear / clamp_min_1 / clamp_at_zero / Work total approach). |
| `tests/test_functions.py` | n/a (helpers не в functions.py). |
| `tests/test_work.py` | max_hours_by_energy с optimization (forwarder 65 эн, skill=50 → 4h вместо 2h). |
| `tests/test_adventure.py` | walk_30k base 70 → 56 при skill=20. |
| `tests/test_gym.py` | Gym training cost reduces with skill. |
| `tests/test_web_main.py` | gym order 17 → 20 keys, +3 details (18 → 21 total). |

**Docs:**

- `CLAUDE.md` — skill count 17 → 20. Описание apply_energy_optimization_* в bonus.py секции. Объяснение total-vs-per-hour для Work.
- `docs/game_console.md` — Gym menu 17 → 20 опций. Energy regen formula уже отдельно (4.21), добавить энергозатраты с energy_optimization.
- `changelog.txt` — entry 0.2.4j.

#### Analysis при практической прокачке (skill 0-20)

Для понимания UX в реальной игре. Все 4 работы в практическом диапазоне skill 0-20 показывают линейную экономию ~ nominal %:

| Работа | base/h | 8h @ skill=20 | Real saving |
|---|---|---|---|
| Watchman | 4 | 25 (vs 32 base) | 22% |
| Factory | 7 | 44 (vs 56) | 21% |
| Courier | 10 | 64 (vs 80) | 20% |
| Forwarder | 30 | 192 (vs 240) | 20% |

Adventure walk_30k base 70 эн → 56 эн при skill=20 (20% saving) — открывает доступ для игроков с energy_max < 70.

Gym training (top-tier base 95 эн) → 76 эн при skill=20.

#### Известное ограничение — chicken-and-egg

Прокачка `energy_optimization_gym` сама требует энергии из общего `skill_training_table`. При `energy_max=65` skill упирается в потолок ~lvl 15 (cost=int(80×0.85)=68 > 65 для lvl 16). Дальнейший progress требует параллельных каналов:

- `steps.daily_bonus` (+1 эн за каждые 10k+ шагов в день).
- Equipment с `characteristic='energy_max'` (random drop).
- `char_level.skill_energy_max` allocation (требует unallocated CharLevel points).

**Это намеренный design** — late-game требует grinding по нескольким направлениям, а не одной кнопки. Сам `energy_optimization` даёт значительный partial progress (открывает ~5-10 уровней прокачки) и стимулирует прокачивать его.

Дополнительные balance changes (cheaper progression для energy_optimization / base ENERGY_MAX 50 → 60 / buff CharLevel allocation +5 вместо +1) — **не делаем в этой задаче**. Если в будущем chicken-and-egg окажется блокирующим — обсудим отдельной задачей.

#### Effort

| Phase | Сложность |
|---|---|
| state.py — 3 поля + round-trip | S |
| bonus.py — 3 helper'а | S |
| adventure.py — extend init | S |
| gym.py — wrap cost + display | S |
| work.py — wrap total cost + max_hours helper + 4 UI places | M |
| gym.py — menu shift (17 → 20 опций) | M |
| Tests — ~12 новых | M |
| Docs — CLAUDE.md / docs / changelog | S |

**Total: M** — широкий объём, но мелкие изменения.

#### Зависимости

Не блокируется ничем. После 4.21 (Speed split в 0.2.4i) — отдельная задача без overlap.

---

### 4.23. Новый навык: Earnings Boost / Бонус к зарплате `[M / S / done (0.2.4a, 08.05.2026)]`

Симметричен Money Saving (4.20). Каждый уровень увеличивает зарплату на работе на 1%.

**Где применять:** `work.py:work_check_done()` при начислении `money += salary * hours`. Только Work — другие источники денег (продажа items в Shop) сюда не входят.

**Реализация:**
1. Ключ `earnings_boost_skill` в `char_characteristic`.
2. Запись в `skill_training_table` (или общая таблица).
3. Пункт в меню Gym.
4. Helper `earnings_boost_bonus(base_salary) -> int` в `bonus.py`.
5. Вызов в `work_check_done()`.
6. Save в трёх форматах.

**Баланс:** менее критичный, чем reduction-скиллы — линейный `+1%` за уровень даёт в худшем случае удвоение дохода на lvl=100. Можно оставить линейное без cap. Финальное решение — при реализации, после симуляции экономики.

**Зависимость:** не блокирующая. Логически делать вместе с 4.20 (Money Saving) или сразу после — они образуют пару экономических навыков.

---

### 4.24. Разделить Luck на Drop Chance + Item Quality `[M / M / rejected (21.05.2026 — обсудили, не нужно)]`

**Решение (21.05.2026):** **Rejected.** Оставляем единый `luck_skill` влияющий на все 3 механики (drop chance / grade / quality).

**Обоснование отказа:**

1. **Quality сам по себе слаб как gameplay lever.** Quality влияет на:
   - Price (sell) — но у нас уже есть Trader (4.28) который удваивает sell. Дублирование economy lever.
   - Износ — quality 100 vs 50 не катастрофическая разница, особенно с Repair (4.59.1).
   - Bonus — **НЕ влияет** (после 4.61 binary cliff: только quality=0 vs >0 matter).
   Отдельный skill для quality = 21-й навык без значимого нового outcome.

2. **Урок Diablo 3 / PoE.** Blizzard признал что 2 loot stat'а путают игроков и **убрал** Magic Find Quantity в Reaper of Souls. PoE с 2 stat'ами считается «advanced» (новички путаются). 2Walks — cozy single-player, не competitive. Тренд RPG — упрощение loot stats, не разделение.

3. **Симметрия со Speed split (4.21) не работает 1:1.** Speed split решал реальную chicken-and-egg проблему: нельзя было прокачать energy regen без ускорения активностей. У Luck такой проблемы НЕТ — все 3 эффекта работают одинаково (luck up → больше / лучше / качественнее).

4. **Есть более impactful альтернативы** (уже в TASKS, не блокируются 4.24):
   - **4.25 Grade Upgrade Chance** (M/S/todo) — реальный gameplay impact: chance bump grade up в момент дропа (C→B, B→A, ...). Добавляет новый gameplay вместо разделения существующего.
   - **4.19 Pity system** (M/M/todo) — гарантирует rare drops после N неудачных attempt'ов. Решает frustration без новых stats.

**Когда переоткрыть:**
- Если quality станет реально значимым (через 4.61.1 tiered partial bonus где quality напрямую влияет на bonus, или новая mechanic где quality — gateway к next grade).
- Если появится много item types и игрок захочет distinct builds (далеко).

**Что осталось как-есть:** единый `luck_skill` (gym) + `equipment_luck_bonus` + `state.char_level.skill_luck` через `current_luck(state)`. Все 3 механики (gate / grade / quality) используют этот единый показатель.

---

### 4.25. Новый навык: Grade Upgrade Chance (бонус к грейду дропа) `[M / S / rejected (21.05.2026 — обсудили, не нужно)]`

**Решение (21.05.2026):** **Rejected.** Оставляем текущую систему walk-tier drops без post-roll upgrade chance.

**Обоснование отказа:**

1. **Размывает walk progression — core gameplay loop.** Walks намеренно тиерированы: walk_easy (только C, entry) → walk_30k (endgame S+, ~35% chance после 0.2.4g balance). Если skill позволяет получить S+ из walk_easy, **зачем идти на walk_30k**? Подрывает основную мотивацию прогрессии.
2. **Conceptual overlap с Luck — тот же урок что reject 4.24.** Игрок спросит «в чём разница между Luck и Grade Upgrade?». Оба дают «лучше дропы». Reject 4.24 (Split Luck) был ровно по этой причине — multiple loot stats путают (урок Diablo 3 убирания MF Quantity).
3. **Балансировка тяжёлая, no good answer.** Линейный +1%/lvl на lvl 50 = 50% upgrade → broken. Cap (30-40%) — лучше, но S+ из walk_easy перестаёт быть jackpot'ом. Diminishing returns — добавляет complexity.
4. **Текущая система работает.** walk_25k ~20% S+, walk_30k ~35% S+ — это уже high chances. Нет «не могу получить S+» проблемы.
5. **Нестандартный паттерн в RPG.** Diablo 3 / PoE / Borderlands / WoW — все используют zone-based drop tables или rarity multipliers. **Нет** примеров где skill «promote dropped item one tier up». В Slay the Spire это active mechanic (cards/relics), не passive skill.
6. **«Решение в поисках проблемы».** Нет user-facing frustration которую 4.25 решает. Есть теоретическая «больше hype» — но это можно дать через другие механики.

**Альтернативы (уже в TASKS, более targeted):**

- **4.19 Pity system** (M / M / todo) — гарантированный rare drop после N неудачных attempt'ов. Решает frustration более точно без размывания walk hierarchy.
- **4.45 Weekend Bonus / Quests** (M / S / todo) — temporal hype через +X% drop rates по выходным или quest rewards.

**Когда переоткрыть:**
- Если появится **конкретная** user frustration о «застрял на C-grade из walk_easy, хочу хайп без апгрейда walks».
- Если 4.19 Pity system после реализации окажется недостаточной для hype-моментов.
- Если walk progression перестанет быть meaningful (например, все walks unlocked и игрок не ходит на низкие) — тогда upgrade chance может стать способом дать ценность low-walks. Сейчас walks тиерированы и progression имеет смысл.

**Что осталось как-есть:** текущая walk-tier system с luck_skill влияющим на gate / grade / quality. Никаких новых post-roll upgrade chances.

---

### 4.26. Repair Skill — навык ремонта экипировки `[merged into 4.59.1 — 14.05.2026]`

**Объединена с 4.59** (Кузница / Blacksmith) 14.05.2026 — Repair стал подзадачей 4.59.1, реализуется через локацию «🔨 Кузница». Cost формула зафиксирована (1% = 1000 шагов + 100 $ + 10 эн), skill'ы экономии (steps/money/energy saving) — TBD при реализации. Номер 4.26 оставлен для traceability ссылок.

---

#### Legacy plan (для истории)

Игрок прокачивает навык, который позволяет восстанавливать прочность (`quality`) надетой экипировки за пройденные шаги. Полезно для S/S+ предметов — они дороги и редки, замена занимает много адвентюр.

**Идея механики (черновик):**
- Прокачка навыка на 10 уровней (например) даёт возможность восстановить +10% прочности **одного** предмета за ~10 000 пройденных шагов. Привязка к шагам, а не к энергии — отдельная "цена" в реальных шагах.
- На lvl=20 — +20% за 10к шагов. На lvl=50 — +50%. И т.д.
- Игрок выбирает в меню "Ремонт" → выбирает предмет → видит требование (X шагов) → подтверждает → шаги списываются с `steps_today`, `quality` предмета растёт.
- Альтернатива: ремонт идёт автоматически в фоне при каждой пройденной активности (как сейчас идёт wear).

**Где жить в коде:**
- Возможно отдельный модуль `repair.py` или метод в `inventory.py:Wear_Equipped_Items` (там уже есть логика wear — добавить inverse-операцию).
- Меню — либо в Inventory, либо отдельный пункт в главном меню.

**Открытые design-вопросы:**
1. Можно ли ремонтировать только надетое или вещи в инвентаре тоже?
2. Что происходит, если steps_today < требуемых шагов на ремонт? Накапливать прогресс или блокировать?
3. Сколько ремонтов одной вещи можно сделать? Бесконечно или есть cap "вещь может потерять max 100% и восстановить max 100% за всю жизнь"?
4. Нужна ли стоимость в деньгах (для Shop "запчасти")? Или только шаги?
5. Если предмет уже на 100% — ремонт ничего не делает / не доступен.
6. Прокачка только на S/S+ или работает на любые предметы? (Если на любые — игрок может ремонтировать дешёвый C-grade за те же 10к шагов, что неинтересно — нужен ограничитель типа "только grade A+".)

**Зависимости:**
- Не блокирующая, но связана с 1.6 (Items as dataclass) — repair-логика проще, если у предмета есть метод `repair(amount)`.
- Связана с 4.7 (Доделать Shop) — если будут "запчасти" как покупаемый ресурс.

---

### 4.27. Новый навык: Обучение / Inspiration (+1% XP) `[M / S / done (0.2.3, 07.05.2026)]`

Ускоряет рост уровня персонажа (`char_level`), не затрагивая шаги, доступные для активностей. Каждый уровень навыка даёт +1% к получаемому XP за каждый потраченный шаг (forward-only multiplier — применяется только к будущим тратам, не пересчитывает накопленные).

**Дизайн (07.05.2026, обсуждение перед реализацией):**
- Title в UI — «Обучение» (русский, не «Inspiration»). Internal field name — `inspiration` (без `_skill` суффикса для краткости).
- Без cap — линейный +1%/level бесконечно.
- **Forward-only**, не retroactive: накопленные `total_used` не пересчитываются при апгрейде. Reasoning — даёт игроку чистый стратегический выбор (вкладывать сейчас в Inspiration или нет, без post-hoc эксплоитов).
- Иконка 📚.

**Реализация (07.05.2026):**

1. `state.StepsState.xp_bonus: float = 0.0` — accumulator для накопленного бонуса. Round-trip flat-key `steps_xp_bonus`. Старые сейвы → 0.0 (back-compat, поведение неизменно при `inspiration=0`).
2. `state.GymSkills.inspiration: int = 0` — новый skill. Round-trip + дефолты.
3. `actions.py:try_spend()` — после `state.steps.total_used += steps`: `if state.gym.inspiration > 0: state.steps.xp_bonus += steps * inspiration / 100.0`. Хранится как float чтобы не терять копейки на маленьких тратах. Не добавляется при failed spend.
4. `level.py:CharLevel`:
   - Новый `_effective_xp() -> int` = `total_used + int(xp_bonus)`.
   - `calculate_level_from_total_used_steps` и `progress_to_next_level` теперь используют `_effective_xp()`.
   - `total_used_steps` (property) НЕ изменён — используется для отображения «total used» в status_bar (показывает реальные шаги, не виртуальный XP).
5. `gym.py:_SKILL_DESCRIPTIONS['inspiration']` — title «Обучение», описание упоминает forward-only.
6. `gym.py:gym_menu skill_options` — пункт `'12'`. Стоимость прокачки шарится из общей `skill_training_table`.
7. `web/main.py:_GYM_SKILL_DISPLAY['inspiration']` — icon 📚, available=True.

**Тесты:** 5 в `test_actions.py` (try_spend без bonus / с bonus / accumulate / fractional / not on failure), 4 в `test_level.py` (effective_xp без bonus / +int(bonus) / level использует bonus / progress использует bonus), 2 в `test_bank.py` (skill в _SKILL_DESCRIPTIONS / _GYM_SKILL_DISPLAY). `test_state.py` обновлён: expected_keys + 2 (`steps_xp_bonus`, `inspiration`). `test_web_main.py` обновлён: 12 навыков, 13 details. All 510 tests pass (499 + 11), mypy 0 issues.

**Версия:** `0.2.3` (новая mini-feature вне зонтичной 4.49).

**Что НЕ делалось:** cap (если поздно станет имба — затюним), retroactive multiplier (намеренно forward-only), display xp_bonus в UI отдельно (кумулятивная цифра не показывается, только эффект через level).

---

### 4.28. Новый навык: Trader / Торговец (+1% к цене продажи) `[M / S / done in 0.2.4h (12.05.2026)]`

Третья нога экономической трилогии: 4.20 (Money Saving — на тратах), 4.23 (Earnings Boost — на работе), 4.28 (Trader — на продаже инвентаря). Каждый уровень даёт +1% к цене продажи всех предметов (включая еду / экипировку из Adventure / Shop-покупки).

**Реализовано в 0.2.4h** (см. changelog). Применяется во всех 4 точках продажи через единый helper `bonus.apply_trader(price, state) -> float`. Линейная без cap (x2 на skill=100). Position 11 в Gym menu (money trilogy: money_saving / earnings_boost / trader).

---

### 4.29. Новый навык: Insight — видимость информации о дропе `[M / M / rejected (12.05.2026)]`

**Отменено 12.05.2026:** не вписывается в концепцию (gated information за skill — слишком RPG-механика для walk-driven игры). Вместо этого — показ %-вероятностей дропа сразу в Adventure menu с учётом Luck (см. **новую задачу ниже**).

---

### 4.29 (legacy description, для истории)

Сохраняю старое описание для контекста:

В отличие от других навыков, Insight открывает **информацию**, а не даёт количественный бонус. Сейчас в меню Adventure написано просто "Награда: A-Grade, S-Grade, S+Grade" — без точных процентов выпадения.

**Идея:** на старте игрок видит только базовое описание ("что может выпасть"). По мере прокачки Insight — раскрываются всё более детальные параметры:
- lvl 1-3: видны проценты по грейдам
- lvl 4-6: видны проценты по типам предметов (ring/necklace/...)
- lvl 7-9: виден диапазон quality (например "20-100")
- lvl 10+: показывается влияние Luck на текущие шансы

Похоже на "perception" / "appraisal" в классических RPG.

**Где применять:**
- `adventure.py:adventure_menu()` — расширить рендеринг описания.
- `drop.py:Drop_Item.item_collect()` — после дропа можно показывать дополнительный спойлер: "Этот предмет был на грани S+, повезло на B".
- `inventory.py` / `equipment.py` — детальная статистика на надетых предметах (при высоком lvl).

**Реализация:**
1. Ключ `insight_skill` в `char_characteristic`.
2. Запись в skill table.
3. Пункт в меню Gym.
4. Helper `insight_level()` для проверки доступности информации в каждом блоке UI.
5. Save в трёх форматах.

**Сложность:** не в коде самой механики (тривиальная), а в **UI-дизайне** — продумать, какие куски информации показывать на каком уровне. Нужно сначала задать таблицу `INSIGHT_TIERS = {1: ['grade_percents'], 4: ['type_percents'], 7: ['quality_range'], 10: ['luck_breakdown']}` или подобную.

**Зависимость:** не блокирующая.

---

### 4.30. Идея: Adventure Mastery — бонус от количества прохождений `[M / M / todo (нужно обсудить)]`

**⚠️ Нужно обсудить детали баланса и формулу.**

Не классический навык (через Gym), а **динамический бонус**, который зависит от количества раз, которое игрок прошёл данную прогулку. Чем больше пройдено walk_easy — тем эффективнее последующие прохождения (повышение шанса дропа / снижение требований / etc.).

**Идея механики:**
- Базовая формула: `+0.1%` к шансу дропа за каждое прохождение, capped (например, +20% макс).
- Привязка к существующим счётчикам `adventure_walk_*_counter` — данные уже есть.
- Mastery считается отдельно для каждой прогулки: walk_easy mastery влияет только на walk_easy.

**Зачем:** поощряет повторное прохождение уже разблокированных приключений, а не только переход к более высоким. Сейчас игрок проходит walk_easy 3 раза → переключается на walk_normal → walk_easy забыт. С mastery — есть смысл возвращаться (или специально гриндить).

**Открытые вопросы:**
1. **Что именно даёт mastery?** Шанс дропа / качество / quantity / больше/меньше шагов на прогулку / комбинация?
2. **Формула:** линейная с cap, log, диминишинг? Cap-значение?
3. **Прогулка вычерпывает себя?** Например, 100 прохождений walk_easy = mastery_max — после этого новые прохождения ничего не добавляют. Пушит игрока к walk_normal.
4. **Видимость:** игрок должен видеть свой mastery-уровень для каждой прогулки в Adventure меню?
5. **Сбрасывается ли при reincarnation (4.33)** или сохраняется?

**Похоже на:** "expertise" / "weapon mastery" из World of Warcraft, "skill ranks" из Disco Elysium.

**Зависимость:** не блокирующая, но решения по балансу должны быть согласованы с 4.19 (Pity) — обе механики "делают повторение интереснее".

---

### 4.31. Идея: Collector — бонус за разнообразие инвентаря `[M / L / todo (нужно обсудить, концепция нравится)]`

**⚠️ Нужно обсудить и проработать концепцию.**

Пассивный бонус за обладание уникальными предметами в инвентаре или экипировке. Чем разнообразнее коллекция — тем выше бонусы. Поощряет НЕ продавать всё подряд, а собирать.

**Базовая идея (минимум):**
- За каждый тип предмета (helmet/necklace/ring/t-shirt/shoes), которым обладает игрок хотя бы в одном экземпляре → +1% к одной из характеристик (например, Stamina).
- Прокачивая `collector_skill` — увеличивается бонус за каждый тип (lvl 1: +1% за тип, lvl 5: +5% за тип).

**Расширенная идея (нужно обсудить):**
Ввести **локации** для приключений — несколько географических зон, в каждой свой пул предметов с уникальными именами/визуалом:
- Лесная зона: предметы "Лесной венок", "Дубовый кулон", "Шишечный амулет".
- Горная зона: "Каменный шлем", "Кристалл", "Плащ альпиниста".
- Городская зона: "Кепка", "Цепь", "Кроссовки".
- (или другие тематики — пустыня, побережье и т.п.)

В каждой зоне свои walk_easy/normal/hard/15k/.../30k. Уникальные имена с одинаковыми механиками.

Если игрок собирает **полную коллекцию из одной зоны** (по одному предмету каждого типа) — получает значимый бонус (например, +20% к Stamina и +10% Speed). Это даёт **долгосрочную цель** и чёткий путь развития.

**Открытые вопросы:**
1. **Сколько зон?** 3 / 5 / 10? Каждая требует контента.
2. **Как игрок переключается между зонами?** Меню локаций? Привязка к шагам? Случайный выбор?
3. **Бонус за полный сет** — фиксированный или зависит от грейда предметов в коллекции?
4. **Что с дублями?** Если 2 ring из лесной зоны — бонус один или два?
5. **Кросс-зонные комбинации** — есть ли мета-бонус "собрал по 1 предмету из всех зон"?
6. **Совместимость с Equipment:** надетый предмет считается в коллекции, или нужно держать "заначку" дополнительных?

**Технически:** требует добавить в `Drop_Item` поле `region`, переписать `adventure_data.py` под зоны, добавить новое меню "Регионы" перед выбором walk'а.

**Effort: L** — это не одна задача, это новая большая фича (возможно несколько связанных задач).

**Зависимость:** связана с **1.6** (Items as dataclass — нужны расширяемые поля типа `region`) и **4.4** (Achievements — коллекция = ачивка).

---

### 4.32. Идея: Tavern Rest / Patience — бонусная энергия за idle-время в Home `[L / M / rejected (02.06.2026 — не вписывается в текущую концепцию)]`

**Отменена 02.06.2026.** Накопление энергии за бездействие / оффлайн не вписывается в текущую концепцию игры (прогресс должен идти от реальных шагов, а не от простоя). При желании вернуться к теме отдыха/восстановления — рассматривать заново в связке с общей rest-системой.

---

#### 4.32 (исходное описание, для истории)


**Обсуждение 14.05.2026:** концепция нравится, но реализация пока не нужна. Рекомендованный paths при возврате к задаче — **объединить с 4.39 Meditation** в единую rest-систему (pool+spend pattern): Tavern копит `state.rest_buffer` пассивно, Meditation тратит буфер с выбором эффекта. Это убирает exploit-cycle Meditation и даёт целостную фичу. Variant 5 — расширить до полной Recovery-системы в Home location (наполняет также stub-локацию из 4.42). При возврате — см. полное обсуждение V1-V5 в conversation history 14.05.2026.

**⚠️ Нужно обсудить детали.** Пользователю нравится концепция, проблема — текущая дороговизна энергии для high-lvl скиллов (например, Stamina lvl 19 требует 95 энергии, восстановление с lvl=0 ≈ 1.5 часа).

**Аналог из других игр:** WoW Rested XP — персонаж в таверне накапливает бонусный XP, который применяется при следующем выполнении активностей. Здесь — то же самое, но для энергии.

**Базовая идея:**
- Когда персонаж находится в локации **Home** (`char_characteristic['loc'] == 'home'`) и **ничего не делает** (нет активной тренировки, работы, приключения) — копится бонус.
- Бонус применяется как мгновенное пополнение энергии при следующем входе в активность ИЛИ как накопленный множитель к regen.
- Прокачка `patience_skill` увеличивает скорость накопления и/или максимальный потолок.

**Альтернативная идея:**
- Игрок не появляется в игре N часов → при заходе видит "За время отсутствия накоплено 50 энергии".
- Привязка к `timestamp_last_enter` (есть в `char_characteristic`).
- Прокачка увеличивает rate накопления (например, lvl 0: 0.5 эн/час offline, lvl 10: 1.5 эн/час, lvl 50: 5 эн/час).
- Cap (например, max 200 накопленных), чтобы не было "вернулся через месяц = бесконечная энергия".

**Зачем нужно:** на текущем этапе игры энергия — главный bottleneck. Stamina lvl 19 стоит 95 энергии — это 1.5+ часа базового regen. Этот навык отчасти решает проблему "long sessions".

**Открытые вопросы:**
1. **Idle vs Offline:** копится только когда игра запущена в Home, или работает и оффлайн (через timestamp)?
2. **Что копится — энергия напрямую или "буфер"** (например, накопленный буфер расходуется при тратах вместо обычной энергии)?
3. **Может ли превышать `energy_max`?** Если да — насколько?
4. **Cap по времени** (макс 24 часа idle учитываются) или абсолютный (макс 100 эн в буфере)?
5. **Visual:** должен быть отдельный индикатор в `status_bar` ("Rest: 47 эн").

**Зависимость:** не блокирующая. Связана с 2.2.3 (sync energy stamp при тратах — отложено по 1.1).

---

### 4.33. Идея: Reincarnation / Prestige — сброс прогресса с бонусом `[L / L / todo (нужно обсудить)]`

**⚠️ Нужно обсудить — большая фича, требует тщательного дизайна.**

Стандартный паттерн idle-RPG: после достижения определённого порога игрок может **сбросить весь прогресс**, чтобы получить **постоянный мета-бонус**, который применяется во всех будущих "жизнях". Цикл повторяется.

**Базовая идея:**
- При достижении, например, `char_level >= 30` или `steps_total_used >= 10kk` — открывается возможность реинкарнации.
- При нажатии — сброс всего: `steps_today = 0`, `money = 0`, инвентарь очищен, все skill_* = 0, char_level = 0.
- Сохраняется только: `prestige_level += 1` + накопленные мета-бонусы.

**Какой мета-бонус давать (центральный design-вопрос):**
- **Variant A — multiplier:** "+10% ко всему" за каждую реинкарнацию. Простой, понятный, экспоненциально ломает баланс на 10-й итерации.
- **Variant B — очки престижа:** реинкарнация даёт N очков → игрок тратит их в "Зале Славы" на постоянные бонусы (увеличить energy_max, ускорить Adventure, открыть новый skill, etc.). Гибче, требует UI.
- **Variant C — открытие контента:** каждая реинкарнация открывает новую локацию / приключение / тип предмета, которые недоступны в первой жизни. Создаёт ощущение "новая глава".
- **Variant D — комбинация B+C.**

**Открытые вопросы:**
1. **Когда становится доступной?** Уровень / сумма шагов / время игры / комбинация?
2. **Что именно сохраняется?** Обычно — Achievements, possibly best records.
3. **Сколько реинкарнаций возможно?** Бесконечно или cap?
4. **UI:** отдельная локация "Алтарь" / меню в Home / спец-команда?
5. **Можно ли отменить?** (Безусловно нет — иначе бессмысленно.)
6. **Как это согласуется с Google Sheets save?** Backup перед prestige?

**Зачем игроку:** даёт долгосрочную горизонтальную прогрессию ("я реинкарнировал 5 раз!") поверх вертикальной (уровень внутри одной жизни). Стандарт жанра — Antimatter Dimensions, Trimps, Crusaders of the Lost Idols.

**Effort: L** — большая фича. Нужен UI, новая логика сохранения, тестирование баланса.

**Зависимость:** разблокировано после 1.1. Реализация: `actions.py:reincarnate(state)` — вызывает `GameState.default_new_game()` для тех полей, что сбрасываются, и сохраняет `prestige_level` + `meta_bonuses`. Чистый перезапуск GameState с whitelist'ом сохраняемых полей.

---

### 4.34. Прогресс-бар разблокировки приключений (вместо порога) `[L / S / done (26.05.2026, 0.2.6)]`

Сейчас walk_15k разблокируется после 3 прохождений walk_hard — резкий threshold. **Идея:** показывать прогресс к разблокировке.

**Реализовано (26.05.2026, 0.2.6):** глиф-бар прогресса (как в Triumphs, `▰▱`) вместо «осталось N раз».
- **Формат (выбран пользователем):** глиф-бар везде (CLI + web), переиспользован `triumphs._format_progress_bar(width=3)`. CLI: `🔒 Прогулка по району: ▰▰▱ 2/3 (67%) — пройдите «Прогулка вокруг озера»`; web — тот же бар + текст в Adventure-секции (`adv.unlock_bar` + `adv.unlock_hint`).
- **Охват:** бар только у **первой запертой** прогулки (реально прокачиваемой); более глубокие — «🔒 заблокировано» (цепочка из 0% шумна).
- **Рефактор (выбран пользователем):** порог `3` + цепочка вынесены в `adventure_data.py` — `ADVENTURE_UNLOCK_THRESHOLD` / `ADVENTURE_PREREQ` / `ADVENTURE_RU_LABELS`, единый источник для CLI и web. Раньше дублировались: литерал `3` в 7 местах `adventure.py` + dict `_ADVENTURE_UNLOCK` в `web/main.py` (удалён). `_render_adventure_menu` переписан с 7 if/else на data-driven loop.
- **UI-only** — логика разблокировки не менялась. NB: CLI-выбор пункта меню исторически не enforce'ит locked (косметика), web — enforce через `_validate_and_apply_adventure`.

**Файлы:** `adventure_data.py` (константы), `adventure.py` (loop + бар), `web/main.py` (`_build_adventure_view` + `_validate_and_apply_adventure`, удалён `_ADVENTURE_UNLOCK`), `_status_fragment.html` (рендер бара). **Тесты:** 1 обновлён + 1 новый. 1303 passed, mypy 0 issues.

---

### 4.35. Exponential Daily Bonus + Streak Counter `[H / M / rejected (01.05.2026)]`

**Отклонено.** Идея была в экспоненциальном множителе к Daily Bonus за длинный стрик (тиры 1/7/30/100/365 дней → +5%/+25%/+100%/+500%/+2000%).

**Причина отказа:** ломает баланс игры. На длинном стрике (100+ дней) множитель `+500%` к и без того накопленному `steps_daily_bonus` (растёт +1 за каждый 10k+ день) даёт каскадный эффект — `steps_can_use` начинает превышать реальные шаги в разы, тренировки/работа становятся бесплатными. Игра превращается в idle-награду за факт удержания стрика, а не за реальную ходьбу.

Текущая линейная логика (`steps_daily_bonus += 1` за каждый 10k+ день) сохраняется как есть.

**Что сохраняется отдельно:**
- **4.3 (Streak Counter)** — остаётся живой задачей. Стрик как чистый счётчик без экспоненциальных бонусов: показывать "🔥 12 дней подряд" в status_bar, использовать как мотивационный визуальный элемент. Возможные неэкспоненциальные бонусы — отдельным дизайн-вопросом (например, achievement за 30 дней, открытие предмета в Shop за 100 дней).
- **4.36 (Streak Freeze)** — остаётся в обсуждении, имеет смысл и без 4.35.

---

### 4.36. Идея: Streak Freeze — заморозка стрика через Shop `[M / S / todo (нужно обсудить)]`

**⚠️ Идея, требует обсуждения.** Пользователь подтвердил: после потери стрика мотивация ходить пропадает. Streak Freeze — экономический способ защиты.

**Базовая идея:**
- Расходник в Shop. Стоимость: дорогая (например, 500 $).
- В инвентаре до использования.
- При смене дня, если `steps_yesterday < 10000` И есть Streak Freeze → стрик сохраняется, 1 Freeze тратится.

**Открытые вопросы:**
1. **Auto vs Manual** — автоматически списывать или предлагать выбор? Я бы делал manual.
2. **Cap на количество** в инвентаре / в месяц — чтобы не сделать стрик неуязвимым.
3. **Цена** — статика или динамическая (растёт после каждой покупки в стрике)?
4. **Ограниченность по времени** — Freeze "истекает" через N дней или хранится вечно?
5. **Уведомление при срабатывании** — "Streak Freeze потрачен. Стрик сохранён: 47 дней".
6. **Несколько уровней** (Bronze / Silver / Gold для разных длительностей)?

**Зависимость:** **blocked by 4.35** (Streak Counter). Связана с 4.7 (Shop), 4.40 (Shop catalog).

---

### 4.37. Идея: Pets / Companion — питомцы для Adventure `[L / L / todo (нужно обсудить; приоритет понижен H→L 13.05.2026)]`

**⚠️ Идея, требует обсуждения.**

Питомец сопровождает в Adventure. Эмоциональная привязка → больше мотивации играть. Получает свой опыт, прокачивается.

**Базовая идея:**
- Несколько типов с разными бонусами:
  - 🐕 Собака — +10% Stamina
  - 🐈 Кот — +5% Luck
  - 🦅 Сокол — +1 предмет за прогулку (раз в день)
  - 🐢 Черепаха — −20% энергозатрат на adventure
- Получение: Shop / random drop / quest reward.
- Прокачка: кормить шагами / энергией.
- Один активный, остальные в "питомнике".

**Открытые вопросы:**
1. **Сколько типов** в первой версии? (3-5)
2. **Способы получения** — баланс между Shop / drop / quest.
3. **Прокачка** за шаги (стимул ходить) vs за время (idle-friendly).
4. **Смена активного питомца** — когда доступна?
5. **Кормление** — расходный ресурс или просто tap?
6. **Эмоциональная механика** — голод / грусть, если не кормить (или это too much guilt)?

**Effort: L** — новая система, UI (питомник), новые предметы в Shop.

**Зависимость:** связана с 1.1, 1.6, 4.7 (Shop), 4.40, 4.46 (питомец как компаньон в Story Mode).

---

### 4.38. Crafting / Forging — крафт предметов из дублей `[merged into 4.59.2 — 14.05.2026]`

**Объединена с 4.59** (Кузница / Blacksmith) 14.05.2026 — Crafting стал подзадачей 4.59.2, реализуется через локацию «🔨 Кузница». Recipe зафиксирован (Variant A — строгая идентичность 2 одинаковых grade → 1 next grade, 100% success rate, quality = avg). Номер 4.38 оставлен для traceability ссылок.

---

#### Legacy plan (для истории)

Открывает gameplay loop "не продаю, копию для крафта". Из 2-3 одинаковых предметов одного грейда → один предмет следующего грейда. Шанс успеха зависит от навыка `crafting_skill`.

**Открытые вопросы:**
1. **Формат рецепта** — 2 одинаковых = +1 grade? 3? Разные → новый случайный?
2. **Шанс успеха** — стартовый, рост от прокачки, кап.
3. **При неудаче** — потеря всех материалов / частичный возврат / "осколки" как новый ресурс.
4. **Cap грейда** — A → S разрешено? S → S+?
5. **Стоимость** — кроме материалов, нужны деньги/шаги/энергия?
6. **Quality новых предметов** — усреднение или random?
7. **UI** — где интерфейс (Inventory / отдельная локация "Кузница")?
8. **Связь с Luck** — влияет ли удача на шанс успеха?

**Эффект:** C-grade перестаёт быть мусором, экономика смещается к "копить-крафтить".

**Effort: L** — новая большая система. UI, статы, навык, риск/реворд механика.

**Зависимость:** связана с 1.6 (Items dataclass), 4.7 (Shop / Forge UI).

---

### 4.39. Новый навык: Meditation — отдых с бонусом на выбор `[L / M / todo (отложено 14.05.2026 — хорошая идея, реализация позже)]`

**Обсуждение 14.05.2026:** концепция нравится, но реализация пока не нужна. **Сильно связана с 4.32 Tavern Rest** — рекомендуется реализовывать их **вместе** как единую rest-систему (pool+spend pattern): Tavern копит buffer пассивно, Meditation тратит его с выбором эффекта (+эн / +% к шагам / +% к деньгам). Это убирает exploit-cycle Meditation (тратится накопленный буфер, не текущие ресурсы). При возврате — см. полное обсуждение V1-V5 в conversation history 14.05.2026.

**⚠️ Идея, требует обсуждения баланса. Возможен exploit-цикл.**

Активность "Медитация" — альтернатива продуктивным действиям. Длится ~1 час реального времени, тратит шаги и энергию, **в конце игрок выбирает бонус:**
- +1% к получаемым шагам (сегодня или завтра?)
- +1% к энергии (макс или мгновенный пополнитель?)
- +1% к деньгам

Каждый уровень `meditation_skill` усиливает на 1%.

**Главный вопрос баланса:** если медитация тратит шаги, а даёт +% к шагам сегодня → на высоком уровне игрок может получить больше, чем потратил → бесконечный фарм. **Возможные решения:**
- Бонус на **завтра**, не на сегодня (нет цикла).
- Бонус не "к шагам" (например, +% к энергии не возвращает потраченные шаги).
- Жёсткий cap на скиллы.

**Открытые вопросы:**
1. **Длительность** — 1 час реалистично или скучно? 30 мин для базовой / 1 час для усиленной?
2. **Меню выбора бонуса** — после медитации (как RPG levelup) или перед стартом?
3. **Stacking** — несколько раз в день? Бонусы складываются или cap?
4. **UI** — новая локация / активность из Home?
5. **Связь с 4.32 (Tavern Rest)** — Tavern пассивный idle-bonus, Meditation активный choice. Совместимы или дублируют?

**Effort: M** — новая активность, выбор бонуса, accumulation logic.

**Зависимость:** не блокирующая, но логически после 4.32 (Tavern Rest).

---

### 4.40. Расширение Shop: бустеры, расходники, специальные предметы `[merged into 4.7.X — 14.05.2026]`

**Объединена с 4.7** (Shop зонтичная) 14.05.2026 — концептуально это одна Shop-фича разбитая на этапы. Все категории каталога переехали в подзадачи 4.7:
- 4.7.1 — расходники (Energy Drink, Vitamins, Energy Pack)
- 4.7.2 — бустеры (Speed Boost, Lucky Charm, Money Fever, XP Surge)
- 4.7.3 — стратегические (Streak Freeze, Repair Kit, Insurance)
- 4.7.4 — pet items (Pet Egg, Pet Food)
- 4.7.5 — косметика

Active buffs system (используется бустерами 4.7.2) вынесена в отдельную задачу **4.58** как big-фича независимая от Shop. Номер 4.40 оставлен в TASKS.md для traceability ссылок из других задач / коммитов.

---

### 4.41. Идея: Skill Tree Milestones — бонусы каждые 5-10 уровней навыка `[M / M / todo (нужно обсудить)]`

**⚠️ Идея, требует обсуждения. Без конкретного списка бонусов — нужно отдельно проработать.**

Сейчас прокачка линейная. Идея — **дополнительный бонус на круглых уровнях** (5, 10, 15, ...). Может быть:
- Постоянный (Stamina lvl 10 → +10% к max энергии).
- Активный (Stamina lvl 20 → раз в день мгновенно +50 эн).
- Открытие контента (Speed lvl 30 → доступен walk_50k).
- Косметический титул.

**Что обсудить:**
1. Какие именно уровни (5, 10... vs 10, 25, 50...).
2. Конкретные бонусы для каждого навыка — большая работа.
3. Все навыки получают milestones или часть.
4. Trade-off (выбор между двумя путями).

Аналог: PoE keystones, WoW talent trees.

**Effort: M** — реализация простая (`lvl % 5 == 0`), сложность в дизайне.

**Зависимость:** не блокирующая. Логически после 4.20-4.28.

---

### 4.42. Идея: Locations с уникальной механикой `[M / L / todo (нужно обсудить)]`

**⚠️ Идея, требует обсуждения и проработки контента.**

Расширение 4.31 (Collector). Каждая локация имеет уникальные правила.

**Предварительный список (для обсуждения):**

| Локация | Бонус | Минус |
|---|---|---|
| 🌲 Лес | +25% drop | +50% длительность |
| 🏙 Город | +50% к цене продажи | -25% drop |
| ⛰ Гора | S+ доступны раньше | x2 расход энергии |
| 🌊 Побережье | Бесплатные ремонты раз в день | x0.5 regen энергии |
| 🏜 Пустыня | x2 XP | x2 расход шагов |
| 🌃 Ночной город | Шанс x3 денег или ограбление | Случайный негатив |
| ❄ Снежные горы | Уникальный сет | -30% Speed |

**Что обсудить:**
1. Сколько локаций в первой версии (3 / 5 / 7).
2. Способ переключения (меню в Home / по шагам / последовательно).
3. Уникальные предметы в каждой (синхронно с 4.31 Collector).

**Связь:** **4.31** Collector фактически зависит от этой задачи.

**Effort: L** — большая контентная фича.

**Зависимость:** связана с 1.6, 4.31, 4.46 (Story Mode — главы).

---

### 4.43. Daily Reflection — статистика прогресса при старте дня `[L / S / todo (отложено 13.05.2026 — низкая ценность на текущем этапе)]`

В начале каждого нового дня — короткое meta-сообщение с трекингом. Поощрение через данные.

**Отложено** до момента когда engagement-фичи (4.3 Streak, 4.4 Achievements) станут актуальны — Daily Reflection лучше всего работает в связке с ними (цели на день, streak status). Сейчас reflection без этих контекстов даёт меньше ценности. Технически — задача простая (S, derived from history.jsonl, новый module daily_reflection.py + state.last_reflection_date flag). Когда возьмёмся — см. обсуждение 13.05.2026: Variant A (derive from history.jsonl), Trigger B (last_reflection_date flag), 7 базовых метрик (steps vs avg, drops, earnings, skills, level progress, streak).

**Пример:**
```
=== Утро 27 апреля ===
Вчера ты прошёл 12,500 шагов и получил 3 предмета.
Это на 2,500 больше, чем в среднем за неделю — отличная работа!

Стрик 10k+: 12 дней (+30% к шагам).
Уровень: 9 (89% до уровня 10).

Цель на сегодня: 10k шагов для сохранения стрика.
```

**Метрики:**
- Шаги вчера vs средние за 7 / 30 дней.
- Дропы вчера / общее.
- Прогресс к open goals (4.44).

**Реализация:**
1. Поле `daily_history: list[DayStat]` (последние 30 дней) в `char_characteristic`.
2. При смене дня — добавить запись о вчера, обрезать старше 30 дней.
3. Helper `format_daily_reflection()` в `functions.py`.
4. Вывод при первом тике status_bar нового дня.
5. Save в трёх форматах.

**Effort: S-M** — формирование текста простое, продумать какие метрики.

**Зависимость:** связана с 4.6 (History JSONL — может жить полная история).

---

### 4.44. Goals & Achievements — расширенная система достижений `[merged into 4.62 — 15.05.2026]`

**Объединена с 4.4** в новую зонтичную **4.62 Triumphs / Достижения** (концепция Destiny 2 Triumphs). Goals как «player-defined custom targets» **переосмыслены** как Pinned/Tracked triumphs (выбор 1-3 из системного каталога для приоритетного показа) — это убрало необходимость в отдельной механике custom goals. Категории + бонусы + 4 открытых вопроса переехали в 4.62 как зафиксированные дизайн-решения / open questions. Номер 4.44 оставлен для traceability ссылок.

#### Legacy plan (для истории)

**Два уровня:**
1. **Achievements** — статичные триггеры с бонусами (постоянные / временные / косметика / открытие контента).
2. **Goals** — игрок задаёт сам ("500к шагов до конца месяца"), трекает прогресс.

**Категории achievements (для обсуждения):**

| Категория | Примеры |
|---|---|
| Шаги | 10k / 100k / 1M / 10M total |
| Стрики | 7 / 30 / 100 / 365 дней |
| Дропы | Первый B/A/S/S+, 100/1000 предметов |
| Уровень | char_level 5 / 10 / 25 / 50 |
| Adventures | 100/500 walk_easy, все unlocked |
| Коллекции | Полный сет из локации (4.31) |
| Экономика | 1k / 10k / 100k earned/spent |
| Питомцы | 3 / 5 / все типы (4.37) |

**Бонусы за достижение (для обсуждения):**
- Постоянные (+1% к Stamina навсегда).
- Временные (+10% к шагам на неделю).
- Косметика (титул, badge).
- Открытие контента (новая локация / питомец / активность).

**Что обсудить:**
1. Сколько achievements в первой версии (20 / 50 / 100).
2. Бонус обязательно для каждого или часть — просто trophies.
3. Locked видимость — показывать всё или скрыть до прогресса.
4. Goals vs Achievements — отдельные системы или одна.

**Effort: L** — большая система с UI, контентным дизайном.

**Зависимость:** расширяет 4.4. Связана почти со всем (4.35, 4.31, 4.37).

---

### 4.45. Weekend Bonus / Quests — особое расписание выходных `[M / S / todo]`

В пятницу/субботу/воскресенье — особое расписание игры. Поощряет длинные пешие прогулки.

**Варианты (комбинируемые):**

**1. Глобальные множители:**
- Пятница: +25% drop chance.
- Суббота: +50% drop + x2 XP.
- Воскресенье: +30% Luck + x1.5 деньги.

**2. Уникальные quests:**
- "Weekend Adventure" — длинное приключение (50k шагов), только сб-вс. Гарантированный S-grade.
- "Long Walk" — 25k за день → уникальный предмет.

**3. Achievements за выходные стрики:**
- "10 выходных подряд с 10k+ в субботу" — отдельная награда.

**Реализация:**
1. Helper `is_weekend()` (Fri-Sun).
2. В local helper'ах (luck, drop, money) — weekend modifier.
3. Status_bar показывает "🎉 Weekend +50% drop".
4. Особые quests — пункт в меню Adventure только в выходные.

**Effort: S** — модификаторы простые, основная работа — дизайн набора фич.

**Зависимость:** связана с 4.5 (weekly quest на выходные).

**Связь с 4.59.3 (Gems):** weekend Adventures — натуральный источник rare gems как наградa. Когда дойдём до gems implementation — добавить здесь chance gem drop в weekend-only adventures (например 5-10% при luck=0 vs 1-2% в будни).

---

### 4.46. Story Mode: Путь к Эвересту — нарративная арка игры `[H / L / todo (большая фича)]`

**⚠️ Большая фича, нужна детальная проработка нарратива.** Изначальный замысел игры — трекер реальной ходьбы через путешествие в горы. Финальная цель — **восхождение на Эверест**. Путь — постепенное усложнение реальных маршрутов.

**Структура нарратива:**

| Глава | Локация | Ключевая механика |
|---|---|---|
| 1 | 🌳 Парк у дома | Туториал. Walk_easy / walk_normal. Базовые механики. |
| 2 | 🌲 Лес | Walk_hard. Сет "Лесной". Расширение Shop (спортивная одежда). |
| 3 | 🏞 Холмы / ближние горы | Walk_15k / 20k. **Введение рельефа** (см. ниже). |
| 4 | 🏔 Карпаты — Говерла | **Multi-day expedition** (см. ниже). |
| 5 | 🏔 Альпы / Анды | Холодная погода, **акклиматизация** (новый параметр), уникальные сеты. |
| 6 | 🗻 Эверест | Финальный квест. Самая сложная экспедиция (5-7 дней). Завершение нарратива. |

**Новые механики Story Mode:**

1. **Surface coefficient** — у каждого типа поверхности свой множитель `real_steps × coef → game_steps`:
   - Ровная тропа: ×1.0
   - Подъём: ×0.6 (медленнее, +вес)
   - Спуск: ×1.2 (быстрее, но устаёшь)
   - Лесная тропинка: ×0.85
   - Снег / лёд: ×0.5
2. **Multi-day expeditions:**
   - Игрок выбирает длительность (2-7 дней).
   - Распределяет километраж по дням (день 1: подъём 18 км; день 2: спуск 25 км).
   - В конце игрового дня — обязательная активность "Лагерь" (тратит ресурсы, отдых).
   - Если не выполнен план дня — экспедиция проваливается.
3. **Weather system** — каждый день expedition'а случайная погода:
   - Дождь: -30% Speed.
   - Ветер: +20% энергозатраты.
   - Солнечно: +10% drop.
   - Можно купить "прогноз погоды" в Shop.
4. **Acclimatization** — на больших высотах энергозатраты постепенно растут. Новый навык `adaptation_skill` смягчает.
5. **Equipment requirements** — высокие маршруты требуют exclusive снаряжение (тёплая одежда для Альп, кислородный баллон для Эвереста).
6. **Story beats** — текстовые сценки между главами: описания, диалоги с NPC (тренер, гид), мотивационные сообщения.

**План реализации (фазы):**
- **Phase 0:** Зафиксировать дизайн в `docs/story_mode.md`.
- **Phase 1:** Surface coefficient в существующих adventures (быстрая выгода).
- **Phase 2:** Простые expeditions (1 день, без weather).
- **Phase 3:** Multi-day expeditions с camp.
- **Phase 4:** Weather system.
- **Phase 5:** Acclimatization, equipment requirements.
- **Phase 6:** Story beats, narrative integration.

**Связь с 4.59.3 (Gems):** multi-day expeditions (Phase 3 Холмы / Phase 4 Карпаты-Говерла / Phase 5 Альпы / Phase 6 Эверест) — натуральный источник **гарантированных** gems как reward за длинные маршруты. Чем сложнее экспедиция — тем выше grade gem (small / medium / large). Это даёт content для gems system без spam-droppa из обычных Adventure'ов.

**Преимущества:** игра обретает смысл и направление за пределами цифр. "Хочу подняться на Эверест" — мощнее "хочу +1 stamina". Привязка к реальным горам — долгосрочное вовлечение.

**Риски:**
- Большой объём работы.
- Контентный дизайн (тексты, истории) — отдельный навык.
- Возможный конфликт с sandbox-механикой: Story Mode заменяет sandbox или существует параллельно?

**Effort: L+** — это roadmap на месяцы.

**Зависимость:** разблокировано после 1.1. Story progress / current chapter / expedition state хранятся как новые nested-поля в `GameState` (например, `state.story.chapter`, `state.story.expedition` — отдельный dataclass). Связана с 4.42 (Locations), 4.40 (Equipment), 4.37 (Pets — собака как компаньон).

---

### 4.47. Inline ввод шагов: `+1232` / `+ 1312` сразу из главного меню `[L / S / done]`

QoL-улучшение: чтобы ввести шаги, не нужно делать два шага (`+` → подменю → число). Можно сразу написать команду с числом: `+1232` или `+ 1312` — шаги применяются мгновенно.

**Сделано (2026-04-28):**
- Новый helper `steps_today_set(entered: int)` в `functions.py` — инкапсулирует общую логику `max(old, entered) → steps_today` + проверку отрицательного. Старый `steps_today_manual_entry()` рефакторен под него.
- В `game.py:location_selection()` — диспатчер расширен: при `temp_number.startswith('+') and temp_number != '+'` парсится `int(temp_number[1:].strip())` и вызывается `steps_today_set()`. Простой `+` (включая `"+ "` с одним пробелом) идёт по старому пути через `steps_today_manual_entry()`.

**Edge cases:**
| Ввод | Результат |
|---|---|
| `+1232` | sets steps_today |
| `+ 1312` | strip → sets |
| `+   500` | strip всех пробелов |
| `+` | старое подменю (interactive) |
| `+ ` | как `+` |
| `+abc` / `+1.5` | "Неверный формат..." |
| `+-100` | парсится `-100` → отказ из-за отрицательного |
| `+0` | существующее поведение `max(old, 0)` |
| `++100` | `int("+100") = 100` ✓ |

---

### 4.48. Web Interface + FastAPI backend (зонтичная) `[H / L+ / partial — 14/15 substasks done (08.06.2026, 0.2.6m); остался Shop (4.48.7, blocked by 4.7)]`

**Цель:** добавить веб-интерфейс игры как параллельный путь играть. Открываешь на iPhone после прогулки — управляешь через браузер. CLI остаётся **primary** (содержит больше функциональности), web нарастает incrementally.

**Принципы:**
- CLI первичный, web — дополнение. CLI всегда поддерживается.
- Sheets как **single source of truth** (вариант A, без БД).
- "Last writer wins" — игрок не использует CLI и web одновременно.
- Mobile-first UI (после прогулки открываешь с iPhone).
- В MVP — **без авторизации** (публичный URL по IP:PORT). Auth — отдельная задача 4.55.

**Зафиксированные технические решения (29.04.2026):**
- Backend: **FastAPI** (Python).
- Frontend: HTML + **HTMX** + ванильный JS, минимум зависимостей. Стилизация через Pico.css или Tailwind CDN (mobile-first).
- Templates: Jinja2 (стандарт FastAPI).
- Real-time: **polling каждые 15 секунд** + локальный countdown timer на frontend (плавное убывание между обновлениями).
- Source code reuse с CLI: через **1.1 GameState** — выделение pure mutation functions (`start_work`, `start_training`, `start_adventure`, `set_steps_today`) из CLI меню. Они не печатают в stdout и не вызывают `input()`, поэтому пригодны и для CLI-обёрток, и для FastAPI handler'ов.
- Backup: только Google Sheets (без отдельного JSON-экспорта на VPS).
- Версионирование: **единая** для CLI+web (например, `0.2.0` на major bump после web release).
- Доступ: **IP:PORT** в первой версии. Доменное имя — позже, по необходимости.
- Конфигурация: добавляется в `config.py` через переменные окружения:
  ```python
  import os
  WEB_HOST = os.getenv("WEB_HOST", "127.0.0.1")
  WEB_PORT = int(os.getenv("WEB_PORT", "8008"))
  ```
  - На ноуте при разработке — дефолт `127.0.0.1:8008` (только локально).
  - На VPS — `WEB_HOST=0.0.0.0` через systemd `Environment=` (слушает на публичном IP).
  - Так же можно унести SPREADSHEET_ID и прочее в env, чтобы laptop и VPS не конфликтовали.

**Зависимости:**
- **1.1 GameState** — ✅ **сделано (30.04.2026, версия 0.2.0b)**. Action endpoints могут вызывать `actions.try_spend / start_work / start_training / start_adventure` напрямую — у них нет print/input, они работают с `state: GameState`.
- **4.14 Sheets split** — желательно ДО 4.48 для разделения `game_state` и `steps_log` в источнике.

**Замены / устаревания:**
- **4.13 (Apps Script + iOS Shortcut)** — **deprecated by 4.48.2**. После работоспособности `/api/steps` — заменяет Apps Script, iOS Shortcut шлёт прямо в FastAPI.
- **4.10 (Dashboard в Sheets)** — частично замещается 4.48.1.

#### 4.48.0. Setup: FastAPI скелет + локальный запуск `[H / M / done (01.05.2026)]`

**Сделано:** FastAPI приложение готово к локальной разработке. VPS deploy — отдельная задача 4.48.0.1 (создана), делается когда понадобится publish.

**Реализовано:**
- Папка `web/` с `__init__.py` + `main.py`. `app = FastAPI(title='2Walks Web', version='0.2.0e', lifespan=lifespan)`.
- `lifespan` async context manager → `init_game_state()` синхронно при startup. Idempotent — повторный вызов в тестах no-op.
- Endpoint `GET /healthz` → JSON `{"status": "ok", "state_loaded": bool, "version": str}`.
- Endpoint `GET /` → HTMLResponse-заглушка с версией и индикатором state_loaded. Полноценный dashboard будет в 4.48.1.
- `config.py`: `WEB_HOST` / `WEB_PORT` через env vars (defaults `127.0.0.1` / `8008`). На VPS — `WEB_HOST=0.0.0.0`.
- `requirements.txt`: добавлены `fastapi>=0.110`, `uvicorn[standard]>=0.27`, `jinja2>=3.1`, `httpx>=0.27` (httpx нужен для FastAPI TestClient).
- `tests/test_web_main.py` — 5 тестов через `fastapi.testclient.TestClient` (healthz, root HTML, lifespan idempotency, 404 на unknown route).
- Smoke test: `uvicorn web.main:app` стартует, `curl /healthz` возвращает корректный JSON, `curl /` отдаёт HTML.
- `CLAUDE.md` обновлён с командой запуска web.

**Запуск локально:**
```bash
uvicorn web.main:app --reload --host 127.0.0.1 --port 8008
```

**Note:** CLI (`python game.py`) и web (`uvicorn web.main:app`) — отдельные процессы, у каждого свой `game.state`. В MVP запускаем что-то одно. Sync — задача 4.54.

#### 4.48.0.1. Deploy FastAPI на сервер `[H / S / done (18.05.2026)]`

**Цель (15.05.2026):** локальный Ubuntu-сервер крутит web 24/7. Доступ только из домашней сети (`http://server-ip:8008`), без публичного интернета / без TLS / без auth. Игрок открывает вкладку с iPhone / MacBook / любого устройства и играет (вводит шаги, стартует смены, прокачивает скиллы). CLI на ноутбуке остаётся как secondary debug-инструмент — concurrent usage защищён через 4.54 optimistic concurrency (STALE prompt в CLI / auto-reload toast в web).

**Реализовано (18.05.2026):**

- **Сервер:** Ubuntu 24.04 на домашнем PC (Gigabyte H61M-DS2H, hostname `aleksey-H61M-DS2H`, пользователь `aleksey`). Уже был использован для проекта convertme (gunicorn на :8000 + cloudflared tunnel) — 2Walks занял непересекающийся порт :8008.
- **IP:** 192.168.0.155 (по факту deploy'а), доступ также через mDNS `aleksey-H61M-DS2H.local:8008` (avahi-daemon на Ubuntu даёт Bonjour-resolution из коробки, работает с MacBook/iPhone).
- **Путь:** `/home/aleksey/2Walks/` (clone из GitHub), `.venv/` рядом, credentials в `~/2Walks/credentials/` (scp с MacBook'а, gitignored).
- **systemd:** `/etc/systemd/system/2walks.service` с `Restart=on-failure`, `RestartSec=5`, `User=aleksey`, `WorkingDirectory=/home/aleksey/2Walks`, `ExecStart=.venv/bin/uvicorn web.main:app --host 0.0.0.0 --port 8008`. Enable + start — Active: running. Auto-start на reboot настроен.
- **Firewall:** `sudo ufw allow 8008/tcp` (ufw был active с :22/:8000/Nginx Full уже разрешёнными — :8008 пришлось добавить отдельно).
- **Smoke-test (live verification, 15:01-15:02 EEST):** MacBook (192.168.0.218) GET / → 200 OK; iPhone (192.168.0.132) GET / → 200 OK; iPhone POST /web/steps → 200 OK (полный mutation цикл через сервер работает, persist в Sheets подтверждён).
- **Updates workflow:** `ssh aleksey@192.168.0.155 "cd ~/2Walks && git pull && .venv/bin/pip install -r requirements.txt && sudo systemctl restart 2walks && sudo systemctl status 2walks"` — одна команда с MacBook'а.
- **Логи:** `sudo journalctl -u 2walks -f` (реал-тайм) или `-n 50 --no-pager` (последние 50 строк). Видны GET / POST с client IP, Sheets timings, ошибки.
- **Документация:** добавлен раздел «Production: web 24/7 на Ubuntu-сервере» в `docs/local_setup.md`. CLAUDE.md обновлён — «Secondary (planned)» → «Secondary (deployed on home Ubuntu server, 0.2.4p / 18.05.2026)».

**Pending follow-up (не блокер):**
- **DHCP reservation** в роутере для 192.168.0.155 — иначе IP может переназначиться через несколько дней. Делается в админке роутера, не через терминал. (mDNS URL `aleksey-H61M-DS2H.local` будет работать даже если IP сменится — fallback).
- **Bake-test 1-2 дня** — играть обычно через web на сервере + occasional CLI на MacBook. По итогам `ssh ... "grep '\"sync_conflict\"' ~/2Walks/history.jsonl | wc -l"` — если редко, всё ОК. Если часто (>5/день) — повод вернуть auto-retry в save_safe (см. follow-up в 4.54.8).
- **Convenience aliases на MacBook** (`2walks-deploy`, `2walks-logs`, `2walks-status`) — опционально, добавлять по запросу.

**Блокер снят (15.05.2026):** 4.54 завершена, optimistic concurrency защищает данные при одновременной работе CLI ↔ web. Старого риска тихого overwrite'а больше нет.

---

##### Pre-flight checklist (что нужно знать до начала)

Перед запуском любого `ssh` собрать заранее:

- **IP сервера в локальной сети** — `ipconfig getifaddr en0` на самом сервере (если Mac mini / лэптоп) или `ip addr show | grep inet` (Ubuntu). Этот IP нужно **зарезервировать в роутере** (DHCP reservation) чтобы не менялся.
- **SSH доступ** — `ssh user@<server-ip>` должен работать без пароля (key-based auth). Если нет — `ssh-copy-id user@<server-ip>`.
- **Python 3.11+ на сервере** — `python3 --version`. Если нет: `sudo apt install python3.11 python3.11-venv` (Ubuntu 22.04+) или из deadsnakes PPA для старых.
- **Git installed** — `git --version`. Если нет: `sudo apt install git`.
- **Файл `credentials/2walks_service_account.json`** на ноутбуке — копия service account для Google Sheets (gitignored). На сервере его не будет после `git clone`, нужно перенести вручную.
- **Снимок текущего state** — Sheets уже primary source of truth, поэтому ничего seed'ить не нужно. Сервер при первом запуске прочитает Sheets и заведёт локальный `characteristic.csv` как фолбэк автоматически.

**Critical nuance: `characteristic.csv` НЕ в репо** (с 0.2.4p, после .gitignore cleanup'а 15.05.2026). Раньше был отслеживаемым — теперь нет. На свежем clone файл отсутствует, но это **не блокер**: при наличии валидных credentials `init_game_state()` загружает state из Sheets и при первом save локальный CSV создаётся автоматически. Если же credentials невалидны / Sheets недоступен И CSV нет — `init_game_state()` упадёт с ошибкой, web не стартанёт. Поэтому критично: **переносим credentials до первого запуска**.

---

##### Пошаговая процедура deploy

**Шаг 1 — Подготовка сервера (один раз).**

```bash
# На сервере (через SSH с ноутбука).
ssh user@<server-ip>

# Проверить базовое окружение.
python3 --version    # ожидаем 3.11+
git --version

# Установить недостающее (Ubuntu).
sudo apt update
sudo apt install -y python3.11 python3.11-venv git

# Создать директорию для проекта (опционально — можно в $HOME).
mkdir -p ~/projects && cd ~/projects
```

**Шаг 2 — Clone репо + venv.**

```bash
# Всё ещё на сервере, в ~/projects.
git clone https://github.com/A1ekseyN/2Walks.git
cd 2Walks

# Создать venv и поставить runtime-зависимости (НЕ requirements-dev).
python3 -m venv .venv
source .venv/bin/activate
pip install -U pip
pip install -r requirements.txt
```

**Шаг 3 — Перенос credentials (CRITICAL).**

```bash
# С ноутбука (НЕ с сервера — credentials живут только локально на ноуте).
scp credentials/2walks_service_account.json user@<server-ip>:~/projects/2Walks/credentials/

# Если на сервере нет директории credentials/ — создать сначала:
ssh user@<server-ip> "mkdir -p ~/projects/2Walks/credentials"

# Проверить что файл на месте.
ssh user@<server-ip> "ls -la ~/projects/2Walks/credentials/"
```

**Шаг 4 — Smoke-test ручным запуском.**

```bash
# На сервере.
cd ~/projects/2Walks
source .venv/bin/activate

# Запустить web вручную с привязкой ко всем интерфейсам.
.venv/bin/uvicorn web.main:app --host 0.0.0.0 --port 8008
```

В выводе должно быть:
- `Loading...` → `Data Loaded from Google Sheets. [N sec]` — Sheets подключился, state загружен.
- `Application startup complete.` — uvicorn готов принимать соединения.

С ноутбука / iPhone открыть `http://<server-ip>:8008/` — должен показать dashboard. Submit'нуть форму steps (например +1) — проверить что обновляется + новая запись в `history.jsonl` на сервере.

Если всё ОК — `Ctrl+C` в терминале сервера, переходим к systemd. Если нет — см. раздел Troubleshooting ниже.

**Шаг 5 — Systemd unit для production.**

Создать `/etc/systemd/system/2walks.service`:

```ini
[Unit]
Description=2Walks web (FastAPI)
After=network.target

[Service]
Type=simple
User=<your-username>
WorkingDirectory=/home/<your-username>/projects/2Walks
Environment="PATH=/home/<your-username>/projects/2Walks/.venv/bin"
ExecStart=/home/<your-username>/projects/2Walks/.venv/bin/uvicorn web.main:app --host 0.0.0.0 --port 8008
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

**Заменить `<your-username>` на реального пользователя** (обычно совпадает с тем, под кем `ssh`'ился). Проверить через `whoami`.

```bash
# Включить и запустить.
sudo systemctl daemon-reload
sudo systemctl enable 2walks
sudo systemctl start 2walks

# Проверить статус.
sudo systemctl status 2walks
# Ожидаем: Active: active (running)

# Логи (через journald — default backend).
sudo journalctl -u 2walks -f
```

Закрыть SSH — uvicorn продолжит работать. Перезагрузка сервера — auto-restart.

**Шаг 6 — Updates workflow (после изменений в репо).**

```bash
# С ноутбука.
ssh user@<server-ip>
cd ~/projects/2Walks
git pull
sudo systemctl restart 2walks
sudo systemctl status 2walks    # verify
```

Если в обновлении новые зависимости (изменился `requirements.txt`) — добавить `source .venv/bin/activate && pip install -r requirements.txt` между `git pull` и `restart`.

**Шаг 7 — Bake-test 1-2 дня.**

- Игра через iPhone / MacBook без рестартов.
- Параллельно периодически запускать CLI на ноутбуке (`python game.py`) — проверять что STALE prompt появляется естественно при concurrent действиях.
- Мониторить `journalctl -u 2walks -f` на ошибки.
- В конце дня: `ssh user@<server-ip> "grep '\"sync_conflict\"' ~/projects/2Walks/history.jsonl | wc -l"` — счётчик STALE-конфликтов. Если стабильно >5/день — повод вернуть auto-retry в save_safe (см. follow-up watch в 4.54.8).

---

##### Troubleshooting

| Симптом | Вероятная причина / решение |
|---|---|
| `ModuleNotFoundError: No module named 'fastapi'` | venv не активирован или пустой. `source .venv/bin/activate && pip install -r requirements.txt`. |
| `init_game_state()` крашится с Sheets-ошибкой | credentials не на месте или невалидные. Проверить `ls credentials/2walks_service_account.json`, что в Sheets открыт share для service account email (см. CLAUDE.md). |
| 404 при заходе с iPhone (а с самого сервера всё ОК) | uvicorn запущен с `--host 127.0.0.1` (default). Должно быть `--host 0.0.0.0`. Проверить `ExecStart` в systemd unit. |
| iPhone не может зайти даже с правильным IP | Firewall на сервере: `sudo ufw allow 8008/tcp`. Или iPhone не в той же Wi-Fi сети. |
| `systemctl status` показывает `failed` | `sudo journalctl -u 2walks -n 50` — посмотреть последние строки логов. Чаще всего: неправильный путь в WorkingDirectory / User / Environment. |
| После git pull web не подхватил изменения | Забыли `systemctl restart 2walks`. systemd не auto-reload'ит на изменение файлов (это не uvicorn `--reload` mode). |

---

##### Не входит в скоуп MVP

- **Reverse proxy** (nginx / caddy) — нужен только если будет несколько сервисов на одном порту или TLS.
- **Domain / DNS** — local-only, по IP достаточно. Опционально mDNS (`<hostname>.local`) если хочется не запоминать IP.
- **HTTPS / Let's Encrypt** — local-only, нет смысла.
- **Auth** (см. 4.55) — отдельная задача, не блокирует local deploy.
- **Multi-user** (4.53) — single-user game, нет нужды.
- **Backups** Sheets — Sheets сами по себе хранят историю изменений. CSV-фолбэк на сервере как secondary safety. Этого достаточно для MVP.

---

##### Эффорт + зависимости

**Эффорт:** **S** (1-2 часа на сервере с Python 3.11+, всё по checklist'у).

**Зависимости:**
- **4.54** (sync resolution) ✓ done (15.05.2026, 0.2.4p) — разблокировал.
- **4.48.1** (dashboard) ✓ done — основа для deploy.
- **4.55** (auth) — НЕ блокирует (local-only deploy).

**Связь с другими задачами:**
- После deploy документация `docs/local_setup.md` дополняется новым разделом «Production: web на сервере» (текущий focus раздела — local dev на ноуте).
- `history.jsonl` будет жить на сервере. Для чтения с ноутбука — `scp user@<server-ip>:~/projects/2Walks/history.jsonl ./` или ждём 4.6.2 (CLI viewer истории) для удобного access'а.
- На сервере credentials живут локально — это **single point of failure**. При переустановке сервера / диск-краше credentials придётся переносить вручную с ноутбука. Backup-копию credentials рекомендую держать в защищённом месте (1Password / encrypted backup).

#### 4.48.1. Dashboard (read-only HTML) `[H / M / done (01.05.2026)]`

**Сделано:** read-only веб-dashboard с автообновлением. Открываешь URL на iPhone после прогулки — видишь свой статус-бар, активные таймеры, инвентарь и экипировку без ввода.

**Реализация:**
- `web/templates/dashboard.html` — главная страница (Pico.css + HTMX через CDN). Wrapper `<div id="status-bar" hx-get="/status" hx-trigger="every 15s" hx-swap="innerHTML">{% include "_status_fragment.html" %}</div>`.
- `web/templates/_status_fragment.html` — общий фрагмент (Stats / Active sessions / Inventory / Equipment), ре-используется и в полной странице (через `include`), и в HTMX-полинге.
- `web/main.py:_dashboard_context()` — собирает все данные для шаблонов в один dict (state + bonuses + char_level + active session timestamps как Unix float для JS-таймеров).
- `GET /` — рендерит `dashboard.html`.
- `GET /status` — рендерит `_status_fragment.html` (без `<html>` обёртки, для HTMX swap'а).
- JS-таймер в dashboard.html — раз в секунду пересчитывает `data-end-ts="<unix_ts>"` элементы, плавно убывает время. После HTMX swap (`htmx:afterSwap`) — refresh.
- Adventure после истечения end_ts: показываем "Adventure finished — return to game (CLI) to claim drop" — read-only слой не финализирует mutations. Финализация через web — задача 4.48.3.
- Mobile-first via Pico.css defaults; точечные правки в `<style>` (крупные элементы, минимум скролла).

**Технические нюансы:**
- Starlette 1.0+ изменил сигнатуру `TemplateResponse(request, name, context)` — старый порядок `TemplateResponse(name, context)` ломается с криптической ошибкой "unhashable type: 'dict'" в LRUCache. Используем новую сигнатуру.
- HTMX через CDN (`unpkg.com/htmx.org@1.9.10`), Pico.css через CDN (`@picocss/pico@2`). Локальные копии — на VPS-deploy если нужен offline.
- `state.steps.can_use` НЕ пересчитывается на каждый polling (read-only). Live-recalc при day rollover — задача на будущее.

**Версия:** `0.2.0e` → `0.2.0f`.

**Тесты (`tests/test_web_main.py`):** 19 тестов всего — расширены с 5 (4.48.0). Покрывают: dashboard HTML + secret/HTMX/CDN markers; status fragment без `<html>` обёртки; active session rendering (training / work / adventure with `data-end-ts`); finished adventure shows warning not timer; empty inventory placeholder; filled inventory rendering; empty equipment slots; filled equipment slot details; location icon + name; no-active-sessions section omitted. Все 203 теста pass.

**Smoke verified:** `uvicorn web.main:app` на ноуте; открытие в браузере iPhone через локальную сеть рендерит весь dashboard корректно.

**Прогресс-бары активных сессий (доделано 01.05.2026):** для Work / Training / Adventure добавлены `<progress>` элементы (формат: 🕑 timer + bar + `XX.XX %` + `✓ Завершено` если pct≥100). Гибрид server-side initial render + client-side JS update раз в секунду через `data-progress-start-ts` / `data-progress-end-ts` атрибуты. Адвенчура с `end_ts < now` показывает progress=100 + ✓ Завершено + сохранённый warning "Adventure finished — return to game (CLI) to claim drop". 6 новых тестов в test_web_main.py.

**UI tweak (01.05.2026):** секция Экипировки перемещена выше Инвентаря. Экипировка короче (7 слотов фиксировано) и меняется реже — "что надето сейчас" видно выше fold'а. Новый тест `test_equipment_section_appears_before_inventory` фиксирует порядок. Всего 210 тестов pass.

**Что НЕ сделано в 4.48.1 (отложено в подзадачи):**
- Action endpoints (start training / work / adventure / sell / equip) — задачи 4.48.3–4.48.8.
- Live recalc `steps.can_use` при day rollover — отдельной задачей при необходимости.
- Auth — задача 4.55.

#### 4.48.2. POST /api/steps + web-форма ввода `[H / S / done (01.05.2026)]`

**Цель:** ввод реальных шагов с браслета через любой канал — web-форма на dashboard, `curl`/iPhone Shortcut через API. Применяется `max(old, new)` к `state.steps.today` (max-merge) и пишется в `steps_log` Sheet.

**Реализация (01.05.2026):**
- **Два endpoint'а с общим helper:**
  - `POST /api/steps` — JSON `{"steps": int, "ts"?: float, "source"?: str}`. Возвращает JSON `{ok, applied, steps_today, steps_can_use, logged}`. Универсально для curl / Shortcut.
  - `POST /web/steps` — form-data `steps=N`. Возвращает HTML-фрагмент `_status_fragment.html` (HTMX swap `#status-bar`). Используется кликабельным блоком на dashboard.
- **Применение к state (Variant ii):** `state.steps.today = N` + `state.steps.can_use = today - used + total_bonus_steps(state)` + `StepsLogRepo().append(ts, N, source)`. Instant memory update.
- **Валидация:** `N > state.steps.today` (строго больше). Меньшее → 422 + сообщение. Client-side `<input min="today+1">` + server-side проверка для curl/Shortcut.
- **Ошибка Sheets:** state НЕ обновляется, log не пишется, 503 + `{"ok": false, "error": "Sheets unavailable"}`. Без retry, без cache.
- **UX (web):** клик на блок `🏃 Steps` (вся строка с цифрами + bonuses) → ниже expand inline-форма (input + Применить + Отмена). Pre-fill input пустой. Loading state — disabled + "Сохраняем..." на кнопке. После успеха форма закрывается (HTMX swap фрагмента, который рендерится без открытой формы).

**Версия:** `0.2.0h`.

**Тесты:**
- `POST /api/steps` valid > today → 200 + applied=true + steps_log.append вызван.
- `POST /api/steps` <= today → 422 + applied=false + state не изменён.
- `POST /api/steps` non-int / negative → 422 от Pydantic.
- `POST /api/steps` Sheets error → 503 + state не изменён.
- `POST /web/steps` valid → 200 + HTML fragment с обновлёнными числами.
- `POST /web/steps` invalid → 200 + HTML fragment с error message + form open.
- HTML form с `<input min="N+1">` присутствует в dashboard.
- Форма скрыта по умолчанию (CSS), показывается через JS toggle на клик.

**Что НЕ делается в этой задаче:**
- Авто-сохранение `game_state` в Sheets после применения шагов — задача на будущее (web Save button).
- Силовой пересчёт day rollover — отдельный канал через `save_game_date_last_enter` остаётся для CLI.
- iPhone Shortcut canonical интеграция — задача отложена (4.13). Endpoint работает с любым клиентом, но воспринимается как "ручной".
- Авторизация — задача 4.55.

#### 4.48.2.1. UX: placeholder поля шагов показывает текущее значение `[L / XS / done (0.2.1w)]`

**Проблема:** placeholder в форме ввода шагов был статичным текстом "введи число с браслета". Игрок не видел, какое значение он вводил в прошлый раз, поэтому не мог легко решить — нужно ли обновлять или текущее уже актуально (особенно при возврате к web после длительного перерыва).

**Решение (06.05.2026):** placeholder сделан динамическим — показывает `state.steps.today` с разделителями тысяч: `"Введите число пройденных шагов. Сегодня пройдено: 1,234"`. Если значение ещё не введено сегодня (новый день / новая игра) — отобразится `"Сегодня пройдено: 0"`, что тоже информативный сигнал.

**Версия:** `0.2.1w`.

#### 4.48.2.2. UX: весь блок Stats кликабельный для ввода шагов `[L / XS / done (27.05.2026, 0.2.6)]`

User feedback 27.05.2026: раньше форму ввода шагов открывал клик только по строке «🏃 Steps». Хочется кликать по всему блоку Stats (Steps / Energy / Money / Level).

**Реализация (client-side):** `data-toggle-steps` + `cursor: pointer` + title-подсказка перенесены со строки `.steps-clickable` на весь `<article>` блока Stats. JS-обработчик (`dashboard.html`) переработан: «Отмена» обрабатывается первой; клики внутри `.steps-form-container` исключаются (чтобы input/submit работали и не закрывали форму); иначе клик по блоку тогглит `#steps-section.form-visible`. Серверная логика не менялась.

**Файлы:** `_status_fragment.html` (toggle на article), `dashboard.html` (JS). **Тесты:** 1 (`test_stats_block_whole_clickable_opens_steps_form`). 1321 passed.

**Изменения:**
- `web/templates/_status_fragment.html` (1 строка): `placeholder="Введите число пройденных шагов. Сегодня пройдено: {{ '{:,}'.format(state.steps.today) }}"`.

**Что НЕ делалось:**
- Тесты на конкретный placeholder text — фрагильно, при i18n / переформулировках сразу ломается, ценности мало.
- `<small>` подсказку рядом с формой — placeholder достаточно. Если на узких мобильных текст обрежется и станет проблемой UX — отдельная задача.

#### 4.48.3. Web: Adventure `[H / M / done (19.05.2026, 0.2.4s)]`

- `GET /adventure` — список доступных прогулок + прогресс разблокировки (синергия с 4.34).
- `POST /api/adventure/start` — старт прогулки + списание ресурсов.
- Локальный countdown до завершения, прогресс-бар.
- Auto-finalize при истечении таймера (детектится в polling, дроп показывается).

**Реализовано (19.05.2026, 0.2.4s):**
- Меню старта = новая `<section id="adventure">` в `_status_fragment.html` (между Work и Gym). 7 прогулок с прогрессивной разблокировкой (3 прохождения предыдущего тира); locked — greyed-out + 🔒 + unlock hint, unlocked — cost + probabilities (`compute_grade_probabilities` с current luck) + Start button (`hx-confirm`) или disabled c «не хватает». Active state — informational summary без кнопок.
- Endpoints: `POST /web/adventure/start` (Form, fragment swap) + `POST /api/adventure/start` (JSON, `AdventureStartRequest`). STALE 409 на concurrent save.
- `_validate_and_apply_adventure`: already-active / unknown / locked / insufficient checks → try_spend → actions.start_adventure → decrease_durability → log_event → persist.
- Auto-finalize через `_finalize_adventure_with_drop_capture(state)` в `_dashboard_context` рядом с work_check_done.
- **Drop notification mechanism**: новое runtime-only `state.last_adventure_drop` (НЕ сериализуется, как `last_loaded_snapshot`). Finalize wrapper детектит transition через delta inventory/pending_drop и пишет item. Banner («🎁 Из приключения выпало», зелёный) переживает F5, очищается на любом успешном mutation (через `_persist_and_handle_stale` и явный clear в `_apply_new_steps`).
- Тесты: 28 новых в `tests/test_web_main.py` (view helper 7, validate 5, web POST 2, api POST 4, finalize 4, banner 4, section render 3) + 2 существующих обновлены (старое «claim drop in CLI» поведение убрано). 859 passed total, mypy 0 issues.
- **Polish после feedback'а игрока (тот же день, 0.2.4s):** (1) cost time из сырых минут переведён на human-readable формат через новый `functions_02.format_minutes(x)` — plain-text близнец `time(x)` без colorama (Jinja global). «🕑 ~103 мин» → «🕑 ~1 ч. 43 мин.», то же в hx-confirm. 6 новых тестов. (2) Grade labels раскрыты с одиночных букв на полные формы через `_GRADE_LABELS` constant (`c-grade → C-Grade`, ..., `s+grade → S+ Grade` с пробелом, consistent с CLI). «B [28.86%]» → «B-Grade [28.86%]». 2 новых теста. После polish — 867 passed, mypy 0 issues.
- **Web feature parity с CLI достигнута** для геймплейных активностей. Остались только Inventory/Equipment mutations (4.48.6) и Shop (4.48.7 — blocked by 4.7) + Банк (4.48.9 — готов к работе).

#### 4.48.4. Web: Gym `[H / M / done (0.2.1e)]`

- Старт прокачки навыков (8 пунктов) через web. Новая `<section id="gym">` после Work, свёрнута по умолчанию.
- Когда `state.training.active=True` → блок показывает подсказку "Идёт прокачка X. Прогресс в Active sessions"; меню стартов скрыто (одна тренировка за раз, как в CLI).
- Когда тренировки нет — 8 карточек навыков с pre-computed cost (`🏃 -N · 🔋 -M · 💰 -K · 🕑 ~Xm`). Если ресурсов не хватает — кнопка `disabled` + строка `Не хватает: 🏃 N · 🔋 M`. `hx-confirm` перед стартом ("Прокачать Stamina (4 → 5)? Спишется ...").
- 2 endpoint'а: `POST /web/gym/start` (Form) и `POST /api/gym/start` (JSON через `GymStartRequest`). Общий helper `_validate_and_apply_training(state, skill_name)` делает pre-flight проверку ресурсов, дёргает CLI helper `Skill_Training(state, name).start_skill_training()` (`try_spend` + `actions.start_training` + `Wear_Equipped_Items.decrease_durability`), затем `persist_state_to_cloud()`.
- Auto-finalize: `skill_training_check_done(state)` теперь вызывается в `_dashboard_context` (рядом с `work_check_done`). Каждый GET / POST после истечения таймера повышает уровень навыка на +1 и обнуляет training. CLI остаётся primary path для main loop.
- `energy_max` в меню отображается, но помечен `available=False` — не запускается через web с понятной ошибкой "Особая логика — см. задачу 4.48.4.1". CLI flow для energy_max тоже сломан (`getattr(state.gym, 'energy_max')` → AttributeError, поле в dataclass называется `energy_max_skill`).

#### 4.48.4.1. Review: логика energy_max_skill `[M / S / done (0.2.1g)]`

**Контекст (04.05.2026, обнаружено при реализации 4.48.4):** прокачка навыка `energy_max` сломана и в CLI, и в web. Симптомы:

1. `state.gym.energy_max_skill` существует как поле в dataclass `GymSkills`, но **никогда не записывается** — в коде нет `setattr(state.gym, 'energy_max_skill', ...)`.
2. CLI `gym_menu` использует ключ `'energy_max'` (без `_skill`) для skill_options, передаёт его в `Skill_Training(state, name='energy_max')`.
3. `Skill_Training.check_requirements()` / `start_skill_training()` делают `getattr(state._state.gym, self.name)` → `getattr(state.gym, 'energy_max')` → **AttributeError** (поля с таким именем нет, есть только `energy_max_skill`).
4. `skill_training_check_done(state)` тоже сделает `getattr(state.gym, 'energy_max') + 1` → `setattr(state.gym, 'energy_max', ...)` — создаст лишнее поле, не относящееся к dataclass-схеме.

**Логика которая работает:** `_energy_max_skill_level(state) = state.energy_max - 49 - equipment_energy_max_bonus(state) - state.steps.daily_bonus`. Этот reverse-calc правильно показывает уровень в меню (для default state.energy_max=50 → level=1).

**Что нужно решить:**

1. **Привести имя в соответствие.** Либо переименовать `_skill` суффикс везде на `state.gym.energy_max_skill` (как в `speed_skill`, `luck_skill`), либо хранить уровень в `state.energy_max_skill_level` отдельно от `state.energy_max`.
2. **Решить, где хранить накопленный уровень навыка.** Текущая логика "уровень = state.energy_max - 49 - bonuses" работает только если каждый level-up инкрементит `state.energy_max`. Но bonuses тоже бьют по этой же переменной — путаница. Лучше: завести отдельное `state.gym.energy_max_skill` (целевое имя), и `state.energy_max` вычислять как `50 + state.gym.energy_max_skill + bonuses` на лету.
3. **`skill_training_check_done` для energy_max:** должен инкрементить `state.gym.energy_max_skill` (или альтернативную переменную) и пересчитать `state.energy_max`.
4. **Тесты:** `tests/test_gym.py` — добавить test_energy_max_training_increments_correctly + round-trip через `state.from_dict / to_dict`.

**Effort:** S (понятный refactor, ~30-50 строк + миграция существующих save'ов).

**Зависимость:** не блокирующая. Текущий web-флоу 4.48.4 показывает energy_max в UI с пометкой "недоступно", остальные 7 навыков работают. CLI тоже не использует energy_max нормально (упадёт при попытке).

**Сделано (04.05.2026, версия 0.2.1g):**
- Pure variant A: добавлен helper `bonus.compute_energy_max(state)` — сумма из 5 источников (50 + gym.energy_max_skill + equipment + daily_bonus + char_level.skill_energy_max). Все читатели (`actions.try_spend`, `functions.energy_time_charge`, `functions.status_bar`, `functions.char_info`, `web/main.py:_dashboard_context`) теперь используют эту функцию вместо `state.energy_max` (поле осталось в dataclass для save-format совместимости — обновляется при load через `compute_energy_max`).
- Удалён off-by-one helper `_energy_max_skill_level` (формула `state.energy_max - 49 - bonuses` могла давать отрицательные значения при рассинхроне между runtime energy_max и источниками).
- Унификация ключа: `'energy_max'` → `'energy_max_skill'` в `gym.py:_SKILL_DESCRIPTIONS`, `gym_menu skill_options`, `gym._next_skill_level`, `gym._training_cost`, `web/main.py:_GYM_SKILL_DISPLAY` (флаг `available=False` снят, energy_max_skill теперь обычный навык).
- Защитная миграция в `state.from_dict`: если `skill_training_name == 'energy_max'` (старый сейв) — автоконвертация в `'energy_max_skill'`.
- Удалена мёртвая функция `bonus.skill_bonus_energy_max` + соответствующий тест.
- Удалён дубликат `_equipment_energy_max_bonus` в characteristics.py — все используют `equipment_bonus.equipment_energy_max_bonus`.
- 4 новых теста в `test_bonus.py` (compute_energy_max default / gym_skill / all_sources / ignores_state_field).
- Существующие тесты обновлены: `test_gym.py` (удалены `_energy_max_skill_level` тесты, добавлен `test_next_skill_level_for_energy_max_skill`), `test_characteristics.py` (импорт обновлён на `equipment_bonus.equipment_energy_max_bonus`), `test_web_main.py` (energy_max_skill теперь работает + старый ключ `'energy_max'` возвращает "Неизвестный навык").
- Smoke verify (read-only, без записи в Sheets): загруженный state имеет `gym.energy_max_skill = 15`, `compute_energy_max(state) = 65`, `state.energy_max (cache) = 65` — всё консистентно. Прокачка с уровня 15 теперь работает (раньше падала на AttributeError).
- All 355 tests pass.

- `GET /gym` — таблица скиллов с ценами/требованиями.
- `POST /api/gym/train` — старт обучения.
- Локальный countdown до завершения тренировки.

#### 4.48.5. Web: Work `[H / M / done (0.2.1a)]`

- `GET /work` — выбор вакансии и часов. **Реализовано как блок `id="work"` в `_status_fragment.html`**, без отдельного route'а — UI работы интегрирован в основной dashboard через `<details>`. Свёрнут по умолчанию в обоих состояниях (и когда работаешь, и когда нет) — чтобы Stats оставалась primary view, а игрок сам раскрывает Work при необходимости.
- `POST /web/work/start` (Form) — старт смены, возвращает HTML-фрагмент.
- `POST /web/work/add_hours` (Form) — добавить часы к активной смене (берёт `state.work.work_type` из state — UI не даёт сменить вакансию посреди смены, как в CLI).
- `POST /api/work/start` (JSON) + `POST /api/work/add_hours` (JSON) — для curl / future iPhone Shortcut.
- 4 вакансии (`watchman / factory / courier_foot / forwarder`) с кнопками часов 1..N (не больше 8) + кнопка «Max» (с 0.2.7l — весь доступный максимум одним кликом, потолок 24 ч на одно нажатие; показывается только при максимуме 9+ ч). N считает `work.max_work_hours` (единый для CLI и web; до 0.2.7l было `min(steps/req, energy/req, 8)`).
- Auto-finalize смены: `work_check_done(state)` вызывается на каждый рендер `_dashboard_context()` — F5 / любой POST автоматически закроет смену, начислит зарплату и обнулит `state.work`. CLI не нужен для claim'а.
- Известное ограничение: если игрок никогда не зайдёт на web после `state.work.end`, смена не финализируется до следующего захода (или CLI tick'а). Не критично, но см. 4.48.5.1 ниже.

#### 4.48.5.1. Web: double-claim race в финализаторах (Work + Training + Adventure) `[L / S / done (20.05.2026, 0.2.5a)]`

**Контекст:** auto-finalize Work / Training / Adventure через `_dashboard_context()` мутировал RAM ПЕРЕД save_characteristic. Если save fail (network / quota) → mutation в RAM, но Sheets stale (state.work.active=True). На web restart → reload из Sheets → финализатор срабатывает снова → **двойной claim**. До 0.2.5a в коде висел warning «retry on next user save» которая не закрывала race.

**Реализация (20.05.2026, 0.2.5a, Variant A per design discussion):** Atomic save-first pattern с rollback при STALE.

1. **Новое runtime-only поле** `state.GameState.finalize_stale: bool = field(default=False, repr=False, compare=False)` — НЕ сериализуется, сбрасывается caller'ом после обработки.

2. **3 финализатора рефакторены** одинаковым паттерном:
   - **`work.work_check_done`** — snapshot (money + 6 work fields) → tentative mutate → save → rollback при STALE. log_event('work_done') + «заработали» print фаерятся только после OK commit.
   - **`gym.skill_training_check_done`** — snapshot (skill level + 4 training fields) → tentative mutate (+ `stamina_skill_bonus_def` recompute) → save → rollback (+ re-call recompute с старым уровнем). log_event('skill_upgraded') + «улучшен до» print только после OK.
   - **`web/main.py:_finalize_adventure_with_drop_capture`** — snapshot 6 полей (inventory list + pending_drop + adventure tuple + counters dict + money + last_adventure_drop) → call adventure_check_done → capture drop → save → rollback при STALE.

3. **Web STALE response для финализаторов:**
   - Новый helper `_stale_response_full_page()` — полный HTML doc с warning toast + JS `window.location.reload()` через 2 сек. Для GET / navigation (в отличие от существующего `_stale_response()` который returns fragment для HTMX swap).
   - Новая обёртка `_render_dashboard_or_stale(request, template_name, context)` проверяет `state.finalize_stale` после `_dashboard_context` и возвращает либо STALE response, либо обычный template. 20 callers `templates.TemplateResponse` заменены на helper через replace_all.

4. **CLI остаётся прежним UX** — print warning «[X finalize] STALE — claim откатан». На следующем `s`/`q` сработает `handle_stale_prompt` (3-option r/f/c) и подтянет fresh state. Асимметрия web/CLI оправдана: web пассивны (вкладка в браузере), CLI активны (видят каждую stdout строку).

**Closes race:** claim попадает в state ТОЛЬКО если save в Sheets прошёл успешно. Web restart до сохранения = в Sheets state.work остаётся active → reload web попробует финализировать снова, но это будет ПЕРВЫЙ commit (никакого double).

**Known minor issue → ✅ закрыто в 4.48.5.1.1 (26.05.2026):** `Adventure.adventure_check_done` фаерил `log_event` ВНУТРИ себя ДО save → phantom-записи при STALE rollback'е. Решено через `history.emit_or_defer` буфер — события логируются ПОСЛЕ OK commit, на STALE выбрасываются. См. 4.48.5.1.1.

**Тесты:** 6 новых (3 STALE rollback + 1 OK happy-path для adventure + 2 endpoint tests для full-page и fragment STALE). 1 existing test обновлён (mock возвращает "OK" явно). 1051 passed total, mypy 0 issues (68 source files).

#### 4.48.5.4. Critical: `load_meta` UNFORMATTED_VALUE — fix false-positive STALE `[H / XS / done (20.05.2026, 0.2.5d)]`

**Регрессия из 1.4.3 (0.2.5):** новый JSON-blob layout пишет `last_modified` (float) в ячейку A1. Sheets применяет дефолтное "Number" форматирование (без decimals), display value округляется до integer. `load_meta` использовала `ws.acell('A1').value` который возвращает **FORMATTED** display string — `'1779300151'` вместо реального `1779300150.71383`. Потеря ~0.3 сек > 0.01 epsilon → **ложный STALE на каждом save после паузы 200+ мс**.

**Симптом:** игрок видит STALE prompt `(diff пустой — race condition без явных изменений)` при любом save через несколько секунд после успешного `s`. Воспроизводилось стабильно (заметил Oleksii, инцидент 20.05.2026).

**Диагноз через direct Sheets query:**
```
A1 FORMATTED:   '1779300151'           ← display, rounded
A1 UNFORMATTED: 1779300150.71383       ← raw
B1 blob last_modified: 1779300150.71383 ← правильно
```

**Fix:** `ws.acell('A1', value_render_option=ValueRenderOption.unformatted).value` — возвращает float напрямую (без формат-округления). 1 тест обновлён, 1 regression test добавлен. 1057 passed.

**Альтернативы рассмотрены:** убрать форматирование с A1 в Sheets вручную (не reproducible, хрупко); хранить last_modified только в blob (теряем fast-path load_meta — раз; нарушает 4.54.2 архитектуру — два).

**Note:** в `load()` той же проблемы НЕТ — он читает blob B1 через JSON parsing с full precision.

#### 4.48.5.3. Защита от регрессии state.steps.today при save `[H / XS / done (20.05.2026, 0.2.5c)]`

**Реальный инцидент 20.05.2026:** игрок в CLI увидел STALE diff `steps.today: 2,878 → 2,171 (-707)` — Sheets откатился на меньшее значение чем CLI знал из max-merge'а steps_log.

**Root cause:** web RAM содержал устаревший state.steps.today=2,171 (web load был ДО появления entry 2,878 в steps_log). `apply_steps_log_max_merge` запускается ТОЛЬКО в `try_reload_state` на GET /, не на каждом mutation endpoint. Когда web mutation запустила `persist_state_to_cloud` → save_safe записала stale value поверх свежего в Sheets. Optimistic concurrency (4.54) не помогла — web корректно прошёл pre-check, просто записал stale value со свежим last_modified.

**Fix A (Variant A per design discussion):** в `save_characteristic` ПЕРЕД формированием state_dict вызывается `apply_steps_log_max_merge(game.state)` — гарантия что любой save пишет в Sheets текущий максимум по log'у. Реализация ~5 строк (импорт + вызов). Silent-fail если steps_log недоступен (offline-tolerance).

**Тесты:** 3 новых в `tests/test_characteristics.py` (max-merge before save / no regression when RAM higher / silent fail). 1056 passed. **Стоимость:** +1 Sheets API call (~500ms) на save.

**Альтернативы рассмотрены:** B (max-merge на каждом render — too expensive), C (helper в `_state_dict_to_blob_rows` — глубоко в репозитории), D (не сохранять steps_today в Sheets — большой refactor), E (auto-resolve STALE регрессии — прячет проблему).

#### 4.48.5.2. Navigation overlay при F5 / pull-to-refresh `[L / XS / done (20.05.2026, 0.2.5b)]`

**Контекст:** игрок жаловался: «при заходе на web в новый день страница как будто зависает на 3-5 секунд». Объективно — `try_reload_state` делает 4 Sheets round-trip'а при rollover (load game_state + read steps_log + load_meta + save_safe write), total 3.5-5 сек. Native browser spinner на iPhone Safari еле виден.

**Реализация (20.05.2026, 0.2.5b, Variant B per design discussion):** Client-side overlay с day-specific сообщением.

1. Переиспользован существующий `#save-overlay` (был только для HTMX requests) — новое CSS правило `body.navigating #save-overlay { opacity: 1; transition: none; }` для instant показа (без 150ms delay).
2. `<span>` в overlay получил `id="save-overlay-text"` чтобы JS мог менять текст контекстуально.
3. `beforeunload` handler — устанавливает текст: «🌅 Новый день — обновляем счётчики...» если `localStorage.lastSeenDate !== today`, иначе «Загрузка...». Затем `body.classList.add("navigating")`.
4. `DOMContentLoaded` handler — обновляет `localStorage.lastSeenDate` на сегодня для следующего сравнения.
5. **Без backend изменений** — чисто UX-fix.

**Tradeoff:** в обычный день F5 теперь тоже показывает overlay с «Загрузка...» (~2 сек) — небольшая регрессия для нормальных дней, но компенсация в день смены значительно перевешивает.

**Тесты:** 2 новых (`test_dashboard_has_navigation_overlay_handler` + `test_dashboard_has_navigating_overlay_css_rule`). 1053 passed.

#### 4.48.5.5. Web async-reload: устранение «зависания» на смене дня `[M / M / done (26.05.2026, 0.2.6)]`

**Контекст:** 4.48.5.2 (client-side overlay) не убрал проблему до конца — overlay живёт на *выгружаемой* странице, его CSS-анимация замораживается во время full-page navigation, и при долгом new-day reload (5 Sheets round-trip'ов) пользователь видит пустой экран с нативным браузерным индикатором. Корень: `GET /` синхронно блокировался на `try_reload_state()` до отдачи HTML.

**Решение (Variant A — async-reload, выбран пользователем 26.05.2026):** декомпозиция «мгновенный рендер + асинхронный sync».

1. **`GET /` — лёгкий shell, мгновенно.** Рендерит контент из in-memory state через новый флаг `_dashboard_context(defer_sync=True)` — БЕЗ Sheets / rollover / persist / finalizers (read-only). `pending_rollover` вычисляется чистой in-memory сверкой `date_last_enter` с `datetime.now().date()` (источник правды — сервер, без Sheets).
2. **Новый `GET /reload`** — делает тяжёлый sync (`try_reload_state`: Sheets load + max-merge + day rollover detect/persist + snapshot) + полный `_dashboard_context` (energy regen / level-up / auto-finalize) → возвращает `_status_fragment.html`. Страница дёргает его через невидимый `<div hx-get="/reload" hx-trigger="load" hx-target="#status-bar">`.
3. **Overlay-спиннер** (`#save-overlay`) — показывается мгновенно при первом рендере (`body.reloading`, ставится сервером при `auto_reload`), серверный текст: «🌅 Начался новый день — обновляю счётчики…» если `pending_rollover`, иначе «Синхронизирую данные…» (без эмодзи). Снимается в `htmx:afterSwap`. Спиннер реально анимируется — живёт на УЖЕ загруженной странице. `htmx:beforeRequest` не затирает текст для `/reload` (мутации показывают «Сохраняем...»).
4. **`defer_sync`** гейтит non-идемпотентный rollover (иначе двойной `new_day` лог: GET / без persist → /reload перечитывает yesterday из Sheets → второй rollover), auto-finalize сессий и все persist-вызовы. View-билдеры + away-report строятся в обоих режимах (чистый display).
5. **Cloud sync badge** переехал из shell (`dashboard.html`) во `_status_fragment.html` — при сбое Sheets в `/reload` приходит вместе со swap'ом (shell уже отрендерен без него).

**Файлы:** `web/main.py` (GET / shell + `/reload` + `defer_sync`), `dashboard.html` (overlay-on-load CSS + reload-триггер + JS), `_status_fragment.html` (badge).

**Тесты:** 5 обновлены (reload/rollover/badge-поведение перенесено с GET / на GET /reload) + 3 новых (`test_dashboard_shell_has_async_reload_trigger`, `test_dashboard_overlay_text_new_day`, `test_dashboard_overlay_text_same_day`) + 1 (`test_get_root_does_not_trigger_sheets_reload`). 1302 passed, mypy 0 issues.

**Заменяет** client-side подход 4.48.5.2 (beforeunload-overlay оставлен как доп. feedback на краткий navigation-gap, который теперь почти мгновенный).

##### 4.48.5.1.1. Deferred log_event в Adventure финализаторе `[L / S / done (26.05.2026, 0.2.6)]`

**Реализовано (26.05.2026, 0.2.6).** Введён буфер отложенных событий: helper `history.emit_or_defer(deferred_events, type, **payload)` — при `deferred_events is None` логирует сразу (CLI, поведение не меняется), при переданном списке копит `(type, payload)`. Проброшен через `Drop_Item.item_collect(..., deferred_events=None)` (3 drop-ветки) и `Adventure.adventure_check_done(..., deferred_events=None)` (adventure_done). Web-wrapper `_finalize_adventure_with_drop_capture` передаёт буфер → save → **OK**: `log_event` для каждого события (history + triumph `register_event`); **STALE**: буфер выбрасывается. Фиксит и phantom-историю, и phantom triumph-инкремент на STALE (раньше `state.triumphs` не откатывался). CLI не тронут (asymmetry как в 4.48.5.1). **Файлы:** `history.py`, `drop.py`, `adventure.py`, `web/main.py`. **Тесты:** 3 новых (OK→лог, STALE→no-log, emit_or_defer unit) + 5 моков обновлены под новую сигнатуру. 1306 passed, mypy 0 issues.

---

**Контекст (исторический):** `Adventure.adventure_check_done` (`adventure.py`) фаерил `log_event('adventure_done')` и `log_event('drop')` ВНУТРИ себя, ДО save. При STALE rollback'е в `_finalize_adventure_with_drop_capture` (4.48.5.1) эти entries остаются в `history.jsonl` / Sheets `history` лист — phantom события которые не отражают реального state. Это нарушает паттерн 4.48.5.1 «log_event только ПОСЛЕ OK commit», который Work / Gym финализаторы соблюдают.

**⚠️ Связь с Triumphs backfill (4.62 — добавлено 26.05.2026, повышает актуальность).** Раньше phantom-записи считались чисто косметическим шумом (макс — будущие дашборды 4.10). Но Triumphs реплеят историю для реконструкции event-based счётчиков: `triumphs.backfill_from_history` (local jsonl), `backfill_from_sheets_history` (Sheets), и **user-triggerable web-кнопка «🌐 Backfill из Sheets»**. Phantom `adventure_done` / `drop` entries → **завышенный счёт** при backfill: Adventurer / per-walk триумфы и Drops-триумфы (4.62.1.7) насчитают прохождения/дропы, которых не было. То есть задача больше НЕ чисто косметическая — это потенциальная порча triumph-прогресса при backfill. (Симметрично нюансу в 4.6.1 — оба про реплей истории.)

**Минорно (почему всё ещё low-приоритет):** history fail-resistant by design; STALE-rollback при финализации приключения возможен только при конкуренции CLI↔web ровно в момент завершения прогулки — для одиночного игрока редкость. Backfill — разовая/ручная операция. Так что частота phantom-записей низкая, но эффект (искажение счётчиков) теперь не нулевой.

**Решение:**
1. Refactor `Adventure.adventure_check_done` — возвращать `(adv_done_payload, drop_payload)` вместо internal log_event. Caller вызывает `log_event('adventure_done', **adv_done_payload)` + `log_event('drop', **drop_payload)` ПОСЛЕ save commit.
2. CLI caller (`functions.py:status_bar`) и web wrapper (`_finalize_adventure_with_drop_capture`) обновить под новый return shape.
3. Тесты — assertion «log_event не фаерится при STALE rollback».

**⚠️ Эффорт пересмотрен XS → S.** `log_event('drop')` фаерится не прямо в `adventure_check_done`, а глубже — внутри `Drop_Item.item_collect`, в **3+ ветках** (`drop` / `drop_pending` / `drop_force_sold`, + `drop_auto_collected`). Чтобы отложить drop-лог до commit, придётся либо `item_collect` тоже возвращать payload'ы, либо ввести «deferred log buffer». Затрагивает несколько вызывателей (`adventure_check_done` зовётся из CLI main loop, web-wrapper'а и legacy `self=None` сигнатуры). `adventure_done` отложить легко, `drop` — основная работа.

**Trigger:** реальные следствия phantom entries — например игрок заметит расхождение Adventure/Drop триумфов после backfill, либо появятся дашборды 4.10 с неверным drop rate.

#### 4.48.6. Web: Inventory + Equipment `[M / M / done (19.05.2026, 0.2.4u)]`

- Просмотр инвентаря, продажа (`POST /api/inventory/sell`).
- Equipment слоты, надевание/снятие (`POST /api/equipment/wear`, `/unwear`).

**Реализовано (19.05.2026, 0.2.4u):**
- 6 endpoints (3 Form + 3 JSON pair): `/web|api/inventory/sell` + `/web|api/equipment/wear` + `/web|api/equipment/unwear`. Все через `_persist_and_handle_stale` (STALE 409 на concurrent save).
- Pydantic models: `InventorySellRequest(index)`, `EquipmentWearRequest(inventory_index, slot_attr?)`, `EquipmentUnwearRequest(slot_attr)`. Для ring `slot_attr` обязателен (explicit «finger_01» / «finger_02»), для non-ring опционален (auto-determined из `_ITEM_TYPE_TO_SLOTS`).
- Pre-computed views: `_build_inventory_view(state, sort_key)` (items + sort_options dropdown + trader-applied sell_price + eligible_slots), `_build_equipment_view(state)` (slots с can_unequip + block_reason для tooltip).
- `_sort_inventory_view(inventory, sort_key)` — 4 опции (default/grade/price/bonus), возвращает `[(orig_index, item)]` чтобы wear/sell оперировали на оригинальном state.inventory.
- UI: inline always-visible buttons на каждой строке (pattern из 4.50.2 sell-existing). Ring → 2 кнопки «На палец 1» / «На палец 2». Non-ring → 1 «🧥 Надеть». Все с `hx-confirm`. Auto-swap при занятом слоте (как в CLI).
- Sort dropdown в Inventory секции — server-side `<select onchange="this.form.submit()">`. Hidden `sort` input в mutation формах preserves выбор через HTMX swap. GET / принимает `?sort=key` query param.
- Capacity check для unwear: если `inventory_full` → кнопка disabled + warning «⚠ Рюкзак полон» в конце Equipment блока.
- Trader skill (4.28) применяется к sell price display через `bonus.apply_trader`.
- 42 новых теста (`tests/test_web_main.py`). 909 passed, mypy 0 issues.
- **Разблокирует 4.63.3** Web для optimizer + presets — все wear/unwear endpoints доступны.

#### 4.48.6.1. Web: «Надеть»/«Заменить» прямо из секции Экипировки `[S / S / done (17.07.2026, 0.2.7g)]`

**Проблема (UX-дыра, найдена игроком 16.07.2026):** секция Экипировки умела только «Снять» — пустой слот показывал «— пусто —» без действий, надевание жило исключительно в секции Инвентаря. Сценарий-ловушка: снял предмет → слот пуст → тупик → игрок идёт в другое окно искать «как надеть» → реальный инцидент закончился **случайной продажей** ожерелья S-Grade +4 energy_max (восстановлено вручную по Sheets history: качество/цена вычислены точным обратным расчётом refund 67.84 ÷ 1.06 Торговец = 64 $ → quality 32.0; audit-событие `item_restored`).

**Реализовано (17.07.2026, 0.2.7g) — вариант A (inline select) + swap в занятых (выбран из 3 вариантов: A inline / B two-step ➕ / C ссылка в Инвентарь):**
- Каждый слот с подходящими предметами в инвентаре рендерит компактный `<select>` кандидатов + кнопку: пустой слот — «🧥 Надеть», занятый — «🔄» (замена через существующий auto-swap `_equip_from_inventory`, net-zero по вместимости — работает и при полном рюкзаке).
- Кандидаты отфильтрованы по типу слота (реверс-карта `_SLOT_TO_ITEM_TYPES` из `_ITEM_TYPE_TO_SLOTS`; кольца → оба пальца; слот «Ноги» — типа нет в игре, всегда «— пусто —»), сортировка bonus desc → quality desc, label через `_equipment_candidate_label` («Necklace S +4 Energy_Max · Q 32.0»; рюкзак «+N слотов»; broken префикс 🔨).
- Ноль новых endpoints — формы постят в существующий `/web/equipment/wear` (inventory_index + slot_attr + sort). Поле `candidates` добавлено в `_build_equipment_view`.
- «— пусто —» остаётся только у слотов без кандидатов.
- 8 новых тестов в `tests/test_web_main.py` (фильтрация, сортировка, label формат + backpack/broken, рендер пустого/занятого/без кандидатов, полный endpoint flow). 1544 passed, mypy 0 issues.

#### 4.48.7. Web: Shop `[L / M / todo (21.05.2026 — M → L; blocked by 4.7 которая также L)]`

- После доделывания Shop в CLI (4.7).
- Food / Clothes / Equipment / Sell — те же категории, что и в CLI.

#### 4.48.8. Web: Level + skill point allocation `[M / S / done (0.2.1d)]`

- Меню распределения `state.char_level.up_skills` между 4 навыками (Stamina / Energy Max / Speed / Luck) реализовано как новая `<section id="skills">` в `_status_fragment.html`, видимая только когда `up_skills > 0`. Свёрнута по умолчанию. Каждый клик = +1 к навыку, подтверждение через `hx-confirm` (нативный browser confirm). Без возможности отмены — соответствует CLI (`level.menu_skill_point_allocation`).
- 2 endpoint'а: `POST /web/level/allocate` (Form → HTML fragment) и `POST /api/level/allocate` (JSON через Pydantic `SkillAllocateRequest`). Общий helper `_validate_and_apply_skill_allocation(state, skill)` валидирует skill name + наличие очков, мутирует state, зовёт `persist_state_to_cloud`.
- **Prerequisite-фикс:** `_dashboard_context` теперь зовёт `CharLevel(state).update_level()` на каждом рендере. До 0.2.1d web-игрок никогда не апал level и не получал очков навыков (метод вызывался только из CLI `level_status_bar`). Persist делается только при фактическом level-up.

#### 4.48.9. Web: Банк (депозиты + кредиты) `[M / M / done (19.05.2026, 0.2.4w)]`

Web-зеркало CLI Bank меню (4.49). Сейчас локация Банка работает **только в CLI** — игрок не может управлять депозитами / кредитами через web. Эта задача восполняет gap, переиспользуя готовую pure-логику из `bank.py`.

**Контекст готовности:**
- ✅ `bank.py` (4.49) содержит полный набор pure mutation helpers: `_deposit`, `_deposit_all`, `_withdraw`, `_withdraw_all`, `_take_loan`, `_repay_loan`, `_repay_loan_all`, `accrue_deposit`, `accrue_loan`, gate helpers (`can_open_deposit`, `can_withdraw`, `can_take_loan`, `can_repay_loan`).
- ✅ Все 3 банк-навыка зарегистрированы в `_GYM_SKILL_DISPLAY` (banking_interest_rate / loan_capacity / loan_interest_reduction).
- ✅ Round-trip persist через flat-keys в state.

**Что нужно сделать:**

1. **Display layer** — новая секция `<section id="bank">` в `_status_fragment.html`:
   - Collapsed `<details>` по умолчанию.
   - Summary: `🏦 Банк (12,345.67 $ deposit / 5,000 $ loan)` или `🔒 Заблокирован — прокачай навыки` при skill=0.
   - Внутри 2 sub-блока (Депозит / Кредит), аналогичные CLI шапке.
   - Pre-computed данные через helper `_build_bank_view(state)`.

2. **Mutation endpoints** (7 Form + 7 API):
   - `POST /web/bank/deposit` (Form: amount) + `POST /api/bank/deposit` (JSON)
   - `POST /web/bank/deposit_all` + `POST /api/bank/deposit_all`
   - `POST /web/bank/withdraw` (Form: amount) + `POST /api/bank/withdraw`
   - `POST /web/bank/withdraw_all` + `POST /api/bank/withdraw_all`
   - `POST /web/bank/take_loan` (Form: amount) + `POST /api/bank/take_loan`
   - `POST /web/bank/repay_loan` (Form: amount) + `POST /api/bank/repay_loan`
   - `POST /web/bank/repay_all` + `POST /api/bank/repay_all`

3. **Pydantic models:**
   - `BankAmountRequest(amount: float, gt=0)` — для операций с суммой.
   - Endpoints без amount (`*_all`, `repay_all`) — без request body.

4. **Helpers в `web/main.py`:**
   - `_validate_and_apply_bank_op(state, op_name, amount=None) -> Optional[str]` — единая точка валидации + delegation в `bank.py` helpers + `persist_state_to_cloud()`. Возвращает текст ошибки или None.
   - `_build_bank_view(state) -> dict` — pre-compute для шаблона: `{deposit, deposit_accrued_preview, loan, loan_accrued_preview, rate_deposit, rate_loan, max_loan, can_open_deposit, can_withdraw, can_take_loan, can_repay_loan, locked_reason}`.

5. **UI patterns (следуя 4.48.5 Work):**
   - `hx-confirm` на critical операциях: take_loan («Взять X $ под Y% годовых?»), withdraw_all («Снять всё (X $)?»), repay_all («Погасить весь долг (Y $)?»).
   - Disabled buttons при gate-блокировке — visual indication (как в Gym для locked navykov).
   - `bank_error` прокидывается через `_dashboard_context(bank_error=...)` для отображения сообщений.

6. **Auto-finalize на каждом render:**
   - `accrue_deposit(state)` + `accrue_loan(state)` в `_dashboard_context` (как `work_check_done`). Синхронизирует preview значения.
   - Persist **не делается** на render (как `energy_time_charge`) — следующая mutation подтянет snapshot.

7. **Тесты (по pattern 4.48.5 Work + 4.50.2 Drop UI):**
   - Render: bank section visible, summary форматирование, locked/unlocked states.
   - 7 web endpoints + 7 api endpoints — happy path + validation errors (insufficient funds, locked, zero amount).
   - `_validate_and_apply_bank_op` — все 7 ops × all error paths.
   - `_build_bank_view` — pre-compute correctness в разных states.
   - hx-confirm presence на critical операциях.

**Architecture pattern:** следует 4.48.5 (Work) — Form-data возвращают `_status_fragment.html` для HTMX swap, JSON endpoints возвращают snapshot dict. Reuse существующих helpers — никакой бизнес-логики в web layer.

**Effort:** **M** — основная логика в `bank.py` готова. Скоуп: ~14 endpoints + 2 helpers в web/main.py + 1 section в template + ~20-25 тестов. По объёму близко к 4.48.5 (Work) или 4.50.2 (Drop UI).

**Зависимости:**
- ✅ 4.49 (Bank CLI) — done.
- ✅ 4.48.1 (Dashboard) — done.
- ⚠ 4.49.2.2 (Auto-repay) — НЕ блокирует, может быть реализован позже как Web-toggle отдельно.

**Реализовано (19.05.2026, 0.2.4w):**
- 14 endpoints (7 web Form + 7 API JSON) для 7 ops: deposit / deposit_all / withdraw / withdraw_all / take_loan / repay_loan / repay_all.
- Single dispatcher `_validate_and_apply_bank_op(state, op_name, amount?)` с explicit pre-checks в каждой ветке для понятных error messages (skill gate / insufficient money / over-limit / no debt).
- Single Pydantic `BankAmountRequest(amount: int, gt=0)` для 4 amount-based API; `*_all` без body.
- `_build_bank_view(state)` pre-compute: deposit/loan + preview_amount (capitalized), rates, max_loan, loan_available, 4 can_* gate flags, locked_reason.
- **Auto-accrue в `_dashboard_context`** на каждом render (accrue_deposit + accrue_loan) — symmetric с CLI capitalize-on-change pattern.
- UI section между Gym и Бонусы (зафиксировано в дизайне). Summary inline показывает active deposit/loan суммы или 🔒 при locked. Депозит + Кредит sub-blocks с inline формами. Withdraw/Repay скрыты когда нет депозита/долга.
- Critical ops с `hx-confirm`: **take_loan с rate-инфо** в тексте, withdraw_all/repay_all с суммой.
- Locked-state messaging: при skill=0 показывается hint про прокачку Banking Interest Rate / Loan Capacity.
- 34 новых теста. 972 passed total, mypy 0 issues.
- **Web feature parity почти полная** — остался только Shop (4.48.7, blocked by 4.7).

---

### 4.49. Локация "Банк" — депозиты, кредиты (зонтичная) `[H / M / done in 0.2.2 (06.05.2026, 8 подзадач)]`

**Зонтичная завершена 13.05.2026** — основная функциональность Банка (депозиты + кредиты + 3 банк-навыка) реализована в версии 0.2.2 в течение 06.05.2026.

**Follow-up'ы (НЕ блокируют closure, вынесены в отдельные задачи):**
- **4.49.2.2** Auto-repay toggle — низкий приоритет, оставлен под номером 4.49.2.2 для traceability с зонтичной.
- **4.48.9** Web UI Банка — формальная подзадача в зонтичной 4.48 (Web Interface), не часть 4.49.

**Контекст:** в коде уже есть `locations.py:bank_location` — печатает "В разработке". Эта зонтичная наполняет локацию реальной экономикой: депозиты с пассивным доходом + кредиты с долговой нагрузкой. CLI-only на старте, web — отдельная задача 4.48.9 после стабилизации CLI.

**Дизайн (06.05.2026, обсуждение перед реализацией):**

- **Один депозит** (не множественные «вклады»). Top-up прибавляет к существующему телу.
- **Один кредит** (не множественные займы). Погашение — частичное / полное.
- **Recompute с capitalize-on-change**, НЕ lock-rate-at-open. Подробности — в каждой подзадаче.
- **Точность:** `state.bank.deposit_amount` хранится как `float`, отображается с двумя знаками в Bank меню. `state.money` остаётся `int`. Снятие: `floor(deposit_amount)` идёт в `state.money`, копейки остаются на депозите.
- **Ставки:** годовые. Депозит default = 0%, +1%/level навыка `banking_interest_rate`. Кредит default = 100%, -1%/level навыка `loan_interest_reduction`. Cap'ов нет.
- **Capitalize-on-change** — формула: перед любым событием, меняющим тело или ставку, начисляются накопленные проценты по ТЕКУЩЕЙ ставке за `elapsed = now - last_accrual_ts`. Триггеры: top-up, withdraw, апгрейд `banking_interest_rate` (хук в `skill_training_check_done`). Это даёт compound-interest эффект с капитализацией на событиях.
- **Кредитный gate:** новый навык `loan_capacity` (default = 0$, +100$/level). При skill=0 кредит недоступен. Cap = «лимит непогашенного долга», не lifetime.
- **Penalty:** только daily interest (растущий долг). Auto-repay из зарплаты — опциональный toggle, добавляется отдельной подзадачей. Никакого принудительного списания.

**Phasing (по запросу пользователя — депозиты сначала):**

```
Phase 0 (инфра)        → 4.49.0.0
Phase 1 (депозиты)     → 4.49.0.1, 4.49.0.2
Phase 2 (deposit skill)→ 4.49.1.0, 4.49.1.1
Phase 3 (loan capacity)→ 4.49.2.0
Phase 4 (кредиты)      → 4.49.2.1
Phase 5 (auto-repay)   → 4.49.2.2
Phase 6 (loan skill)   → 4.49.3
```

#### 4.48.10. Web: модалка деталей активной сессии `[L / S / done (27.05.2026, 0.2.6)]`

User feedback 27.05.2026: хочется кликнуть по блоку активной сессии (Work / Gym / Adventure) и увидеть детальную инфо — в т.ч. сколько времени прошло с момента запуска (мес/дни/ч/мин/сек).

**Реализация (client-side, Pico `<dialog>`):** блоки в `#active-sessions` стали кликабельными (`data-open-session-modal`), под секцией рендерятся 3 `<dialog>` (по одному на активную сессию). JS (delegation): клик → `dialog.showModal()`; закрытие — кнопка `[data-close-modal]` / клик по backdrop. Live-таймеры: `[data-elapsed-start-ts]` («Прошло», растёт через `formatRemaining(now-start)`) + `[data-end-ts]` («Осталось», существующий tick) + `[data-abs-ts]` («Начато»/«Завершится» через `toLocaleString('ru-RU')`) — добавлены в `tickTimers`.

**Поля (выбраны пользователем):** общие — Прошло (live) · Осталось (live) · Длительность (`format_minutes`) · Прогресс % (live) · Начато / Завершится. Work — ставка/час (effective с earnings_boost) · итог за смену · часов. Gym — навык current→target. Adventure — пройдено раз (counter) · вероятности дропа (из `adventure_view`, с учётом luck).

**Файлы:** `_status_fragment.html` (триггеры + 3 dialog'а), `dashboard.html` (JS open/close + elapsed/abs-ts тики + `.session-row` CSS). Серверная логика не менялась (все данные уже в context). **Тесты:** 2 (модалка Work + JS-наличие). 1320 passed.

#### 4.48.11. Web: Кузница (Repair + Crafting) `[M / M / done (28.05.2026, 0.2.6c)]`

**✅ Реализовано (28.05.2026, 0.2.6c).** Repair = поле % + «Макс»; Crafting = two-step preview; locked-state если нет forge-навыка. Все pure-хелперы из `forge.py` переиспользованы как есть; операции instant (таймеры — 4.59.4). Идентификация предметов по HTTP — ключи `slot:<attr>` / `inv:<index>`. Файлы: `web/main.py` (`_build_forge_view` / `_resolve_forge_item` / `_forge_item_key` / `_build_craft_preview` / `_validate_and_apply_repair` / `_validate_and_apply_craft` + 5 endpoints + 2 Pydantic), `_status_fragment.html` (`<section id="forge">` после Инвентаря), `_dashboard_context` (forge_view / forge_error / forge_craft_preview). **Тесты:** +11. 1394 passed, mypy 0 issues.



**Последний непокрытый игровой блок в web** (Shop 4.48.7 не в счёт — blocked by 4.7). Forge MVP (4.59.1 Repair + 4.59.2 Crafting) — пока CLI-only. Все pure-хелперы из `forge.py` переиспользуются как есть (`repair_candidates` / `max_repair_percent` / `repair_item`, `find_craftable_groups` / `craft_item`, `repair_cost_effective` / `crafting_cost_effective` с forge-скидками 4.60). Операции **instant** (таймеры — отдельная задача 4.59.4).

**Дизайн (зафиксировано 28.05.2026, AskUserQuestion):**

| Решение | Выбор |
|---|---|
| Repair UX | **Поле % + кнопка «Макс»** на каждой строке предмета (number-input предзаполнен max-affordable) + «Отремонтировать». Показываем цену за 1% и max%. Один сабмит. |
| Crafting UX | **Two-step preview** (как loadout/drop): выбор группы → баннер с результатом (грейд/quality/бонус/цена + ⚠ если предмет надет) → «Скрафтить». При 3+ предметах в группе — явный выбор двух. |
| Locked-state | Если ни один forge-навык не ≥1 → summary со ссылкой на Спортзал (зеркало `locations.forge_location` gate). |
| Идентификация предметов | Стабильные ключи `slot:<attr>` / `inv:<orig_index>` (как 4.48.6 inventory), резолв в живой item на apply. |
| Размещение секции | `<section id="forge">` после Инвентаря, перед Triumphs. |

**Реализация:** `_build_forge_view(state)` (locked / repair_items / craft_groups), `_resolve_forge_item(state, key)`, `_validate_and_apply_repair` / `_build_craft_preview` (без мутации) / `_validate_and_apply_craft`. Endpoints (Form HTMX + JSON Pydantic): `/web|api/forge/repair`, `/web/forge/craft/preview` (preview banner), `/web|api/forge/craft`. STALE через `_persist_and_handle_stale`. Шаблон — новая секция в `_status_fragment.html`.

**Тесты:** view builder (locked / repair list / craft groups), repair apply (ok / insufficient / bad key / over-max), craft preview + apply (ok / equipped auto-unequip / overflow / s+ cap), endpoints (Form+JSON, STALE).

**Зависимость:** разблокирует 4.59.4 (таймеры надстраиваются на готовый web-UI).

#### 4.48.12. Web: уведомления о завершении активностей `[M / M / done (08.06.2026, 0.2.6m)]`

**✅ Реализовано (08.06.2026, 0.2.6m).** Runtime-only `state.session_events` + `push_session_event(kind, **payload)` (стабильные id для dismiss; не сериализуется). Финализаторы (`work_check_done` / `skill_training_check_done` / `forge_check_done` / `update_level` / `auto_collect_pending_drop` / adventure-wrapper) аппендят событие после OK commit'а (на STALE — нет). Web: `_build_session_events_view` рендерит стопку баннеров над Stats (висят до явного × / «Закрыть все»), `_build_drop_notification_view` добавил Надеть/Продать к дроп-баннеру (дроп остался отдельным). Endpoints `/web/notifications/dismiss[_all]` + `/api/notifications/dismiss`. CLI чистит буфер в `init_game_state`. Файлы: `state.py`, `work.py`, `gym.py`, `forge.py`, `level.py`, `bonus.py`, `characteristics.py`, `web/main.py`, `_status_fragment.html`. **Тесты:** +20. 1502 passed, mypy 0 issues.

**Проблема.** На web таймерные активности (работа, обучение, приключение, кузница) и системные события (повышение уровня, авто-подбор находки) финализируются **молча** — единственный визуальный сигнал, что что-то завершилось, это исчезновение блока активной сессии из «⏱ Активные сессии». Если игрок не помнит, что именно запускал, он легко пропускает результат: сколько заработал, какой навык и до какого уровня прокачался, что выпало в приключении. В CLR это решено `print`-ами в финализаторах (`work.py:274` «🏭 Вы закончили работу и заработали: N $», `gym.py:392` «🏋 Навык X улучшен до N», `level.py:87` «Персонаж повысил свой уровень до N», `forge.py:777-781`), но на web stdout уходит в логи uvicorn и игроку не виден.

**Что УЖЕ есть на web (не переделывать):** баннер дропа из приключения (`🎁 Из приключения выпало`, runtime-поле `state.last_adventure_drop`), баннер pending-drop (с кнопками «Продать/Отложить»), баннер несобранных триумфов (с `×`-dismiss + «Собрать все»), away-report (`🕒 Пока тебя не было`). Новая система — для активностей, которые сейчас завершаются без следа.

**Цель.** Показывать на web баннер о каждом завершении (по аналогии со стилем баннера триумфов/away-report), с информацией о результате и, где осмысленно, с кнопкой действия. Висят до явного dismiss, чтобы игрок гарантированно не пропустил.

**Дизайн (зафиксировано 08.06.2026, AskUserQuestion):**

| Решение | Выбор |
|---|---|
| Поведение dismiss | **До явного `×`** (точечный dismiss каждого + «Закрыть все»). Переживают F5 и HTMX-свапы (runtime-поле в RAM uvicorn'а, как `last_adventure_drop`). НЕ стираются на пассивных `/reload`-свапах и НЕ стираются в `_persist_and_handle_stale` (в отличие от `last_adventure_drop`). |
| Scope | Работа, Обучение (честный `from → to` из payload `skill_upgraded`), Приключение + дроп, Кузница (ремонт/крафт), Повышение уровня, Авто-подбор pending-drop. |
| Действия в баннере | Дроп → кнопки «Надеть» / «Продать»; Уровень → кнопка-якорь «Распределить» (на секцию уровня). Остальные баннеры информационные (только текст + `×`). |

**Архитектура (зеркалит проверенный паттерн `last_adventure_drop` / `startup_report`):**

1. **`state.py`** — runtime-only поля: `session_events: list[dict] = field(default_factory=list, repr=False, compare=False)` + счётчик `_session_event_seq: int` (для стабильных id, нужных точечному dismiss). НЕ сериализуются (не в `to_dict`/`from_dict`, как `last_adventure_drop`). Хелпер `push_session_event(kind, **payload)` присваивает `id` и аппендит. Каждое событие: `{id, kind, ...payload}` (например `{'id': 3, 'kind': 'skill_upgraded', 'skill': 'stamina', 'from': 5, 'to': 6}`).

2. **Финализаторы** добавляют событие **после успешного commit'а** (НЕ на STALE-rollback'е — тот же принцип, что `deferred_events` в Adventure, чтобы не было phantom-уведомлений):
   - `work.py work_check_done` → `work_done` (salary, hours)
   - `gym.py skill_training_check_done` → `skill_upgraded` (skill, from, to)
   - `forge.py forge_check_done` → `forge_repaired` / `forge_crafted`
   - `level.py update_level` → `level_up` (from, to, points)
   - `bonus.py auto_collect_pending_drop` → `drop_auto_collected` (item)
   - Adventure: переиспользовать существующий `state.last_adventure_drop` для дропа + добавить `adventure_done`. **Открытый под-вопрос:** объединять «🗺 Приключение пройдено» + «🎁 выпало X» в один баннер или оставить дроп отдельным (как сейчас) и рядом короткий «пройдено». Решить при реализации (дефолт — оставить дроп-баннер как есть, добавить отдельный краткий «пройдено»).

3. **CLI** не трогаем — печатает как раньше. Буфер чистим на старте CLI-сессии (`init_game_state` / начало `play()`), чтобы не копился.

4. **Web** (`web/main.py` + `_status_fragment.html`):
   - `_build_session_events_view(state)` — pre-compute список баннеров (emoji, заголовок, текст, действия) из `state.session_events`.
   - Рендер стопки баннеров над Stats (стиль триумф-баннера: цветной border-left, заголовок + текст, `×` в углу).
   - Кнопки действий переиспользуют существующие хелперы: дроп → `_equip_from_inventory` / `_sell_item_at_index`; уровень → якорь на `#level`.
   - Endpoints: `POST /web/notifications/dismiss` (по `id`, Form HTMX) + `/web/notifications/dismiss_all`; API-зеркала по необходимости. STALE через `_persist_and_handle_stale`, но **без** очистки `session_events` в нём.

**Тесты:** `push_session_event` + seq id; каждый финализатор аппендит правильное событие на OK / НЕ аппендит на STALE; `_build_session_events_view` маппинг kind→баннер; dismiss по id + dismiss_all; round-trip `to_dict` НЕ содержит `session_events` (runtime-only). Web: endpoint'ы (Form, STALE).

**Зависимость:** строится поверх готового web-стека финализаторов (4.48.3/4/5/11) и паттерна runtime-баннеров (`last_adventure_drop`, триумфы 4.62.7).

##### 4.48.12.1. Web: итог дропа в баннере «Приключение пройдено» `[M / S / done (15.06.2026, 0.2.6n)]`

**✅ Реализовано (15.06.2026, 0.2.6n).** Закрывает «открытый под-вопрос» из п.2 выше (объединять ли «🗺 Приключение пройдено» + «🎁 выпало X»). **Решение (AskUserQuestion 15.06.2026): объединить.** Раньше было два баннера — «Приключение пройдено» (только имя прогулки) и отдельный зелёный `adventure-drop-notification` (item + кнопки, ТОЛЬКО при дропе); при отсутствии находки результат не показывался вовсе. Теперь один баннер: имя прогулки + строка `🎁 Нашли: Ring (B) · +5 Luck · качество 87.0 · 120 $` (с кнопками **🧥 Надеть / 💰 Продать**, кольцо → «На палец 1/2») либо `🔍 Находок нет`.

**Механика:** финализатор `_finalize_adventure_with_drop_capture` извлекает итог из буфера `deferred` (`drop` / `drop_pending` / `drop_force_sold` от `item_collect`) → статичный снапшот находки + `drop_ref` (object-ref на dict в инвентаре, безопасно т.к. `session_events` runtime-only) в payload `push_session_event('adventure_done', ...)`. Кнопки в `_build_session_events_view` резолвят индекс по identity (`is`) per-event (а не по глобальному `last_adventure_drop` — корректно при нескольких adventure_done подряд) — пока находка в инвентаре; после mutation предмет уходит → кнопки исчезают, текст «Нашли…» остаётся как лог. Грейд через `grade_short` («S+»). Удалены: зелёная секция `adventure-drop-notification`, helper `_build_drop_notification_view`, context-ключи `drop_notification` / `drop_notification_view`. Тип предмета — английский `|title` (русификация типов = отдельная сквозная задача). Файлы: `web/main.py`, `_status_fragment.html`.

**Тесты:** 4 теста бывшего зелёного баннера переписаны на новую модель (через `adventure_done` session-event, scoped к секции `session-events`) + новый тест «Находок нет». 1503 passed, mypy 0 issues.

#### 4.49.0. Депозиты (зонтичная) `[H / M / done (0.2.2, 06.05.2026 — все подзадачи 4.49.0.0/0.1/0.2 done)]`

Базовая инфра + UI ввести/снять + live preview накопленных процентов. Без скиллов — все ставки = 0% (default).

##### 4.49.0.0. Bank infra: `BankState` dataclass + save/load `[H / S / done (0.2.2, 06.05.2026)]`

**Скоуп:**
1. Новый nested `BankState` в `state.py`: поля `deposit_amount: float = 0.0`, `deposit_last_accrual_ts: Optional[float] = None`. **Loan-поля не добавляются** — придут в Phase 4 (4.49.2.1).
2. `GameState` получает `bank: BankState = field(default_factory=BankState)`.
3. `default_new_game()` инициализирует `bank=BankState()`.
4. `to_dict()` сериализует `bank_deposit_amount` (float) и `bank_deposit_last_accrual_ts` (float | None) — flat-keys чтобы не ломать CSV-формат.
5. `from_dict()` восстанавливает `BankState` из flat-keys, дефолтит к `BankState()` при отсутствии (старые сейвы).

**Что НЕ делается:** `bank.py`, изменения в `locations.py`, какое-либо UI. Только state-слой.

**Тесты:**
- `tests/test_state.py` — расширить existing round-trip: `BankState()` со значениями (1234.56, 1700000000.0) → to_dict → from_dict → assert equal.
- Test «старый сейв без bank-keys» → BankState defaults применяются.

##### 4.49.0.1. Депозиты: внести / снять / preview (CLI меню) `[H / S / done (0.2.2, 06.05.2026)]`

**Реализация (06.05.2026):**

1. `state.py`:
   - `state.money: int → float` — чтобы копейки могли течь между кошельком и депозитом без потерь (`Снять всё` забирает дробную часть). Display везде кроме Bank — `f"{state.money:,.0f}"`.
   - `GymSkills.banking_interest_rate: int = 0` — добавлено сейчас (Phase 2 потом только подключит к Gym training-table + меню). +1 ключ в `to_dict` / `from_dict`.

2. Новый `bank.py`:
   - `accrue_deposit(state)` — pure mutation. Идемпотентна. No-op при amount=0 или ts=None. Защита от clock-skew (now < last_ts → обновить ts до now без отрицательных процентов).
   - `current_deposit_rate_pct(state)` — `state.gym.banking_interest_rate * 1.0`.
   - `preview_deposit_amount(state)` — pure, без мутации. Используется в шапке меню для показа «виртуального» остатка.
   - `_deposit(state, amount: int)` — accrue first, deduct from money, add to deposit. Overdraft / amount<=0 → False.
   - `_deposit_all(state)` — переносит ВЕСЬ кошелёк (включая копейки) на депозит. Симметричен `_withdraw_all`.
   - `_withdraw(state, amount: int)` — strict floor. Auto-promote отключён — если игрок ввёл `100` при остатке `100.42`, копейки остаются на депозите (для полного снятия — отдельная опция «Снять всё»).
   - `_withdraw_all(state)` — `state.money += deposit_amount` (включая копейки), `deposit_amount = 0.0`, `last_interest_ts = None`.
   - `bank_menu(state)` — UI loop с шапкой: кошелёк / депозит / ставка / накоплено-с-прошлой-капитализации (если > 0). 5 опций: «Внести / Внести всё / Снять / Снять всё / Назад». При ставке 0% — приписка «(прокачай навык в Спортзале)».

3. `locations.py:bank_location()` — заменён stub-print на `bank_menu(state)`.

4. Display rules: Bank меню — 2 знака; status_bar / shop / gym / adventure / web — `:,.0f` (целое + разделители тысяч). Обновлено в `adventure.py`, `gym.py`, `shop.py`, `web/main.py`, `web/templates/_status_fragment.html`.

**Тесты (`tests/test_bank.py`):** 31 новый тест — `current_deposit_rate_pct` (default / skill 5), `accrue_deposit` (no-op / 0% / 10%/1day / idempotent / clock-skew), `preview_deposit_amount` (no mutation / empty), `_deposit` (normal / overdraft / zero / top-up капитализирует first), `_deposit_all` (cents / empty), `_withdraw` (strict floor / partial / over / zero), `_withdraw_all` (cents / empty / clears ts), `bank_menu` UI flow (exit / deposit flow / invalid choice / zero-rate hint / nonzero-rate hint / invalid amount / overdraft message / withdraw_all flow / deposit_all flow). Один существующий тест в `test_locations.py` обновлён (bank_location теперь интерактивное меню — monkeypatch input='0'). 443 tests total pass.

**Что НЕ делалось:** интеграция с Gym training-table (Phase 2 / 4.49.1.0); хук accrue в `skill_training_check_done` (Phase 2 / 4.49.1.1); web UI Банка (4.48.9 потом).

##### 4.49.0.2. Gate: открытие и снятие депозита требуют skill ≥ 1 `[L / XS / done (0.2.2, 06.05.2026)]`

**Проблема:** до этой задачи игрок мог открыть депозит даже при `banking_interest_rate=0` — но при этом проценты не капали (0% годовых), и smysla во вложении не было. UX подсказывал лишь «прокачай навык в Спортзале», но не блокировал бессмысленную операцию.

**Решение (06.05.2026):** скилл стал полным геймплейным gate'ом для всех операций Bank. **Внести / Внести всё** заблокированы при `skill < 1`; **Снять / Снять всё** заблокированы при `skill < 1` ИЛИ `deposit_amount == 0` (запрос пользователя — консистентность UX и блокировка операций без смысла). Если skill упал до 0 (legacy / future prestige) — снятие тоже блокируется, игрок должен снова прокачать навык; жёсткий gate приоритетнее «спасения средств». В нормальном игровом flow игрок не теряет деньги — депозит можно открыть только после прокачки, а downgrade пока невозможен.

**Реализация:**
- Pure helper `bank.can_open_deposit(state) -> bool` = `state.gym.banking_interest_rate >= 1`.
- Pure helper `bank.can_withdraw(state) -> bool` = `can_open_deposit(state) and state.bank.deposit_amount > 0`.
- `_deposit` / `_deposit_all` — проверяют `can_open_deposit` первой строкой; при False возвращают False / 0.0 без мутаций.
- `_withdraw` / `_withdraw_all` — проверяют `can_withdraw` первой строкой; при False возвращают False / 0.0 без мутаций.
- UI:
  - Шапка `bank_menu` при skill=0 — строка `🔒 Банк заблокирован — прокачай навык до 1 уровня в Спортзале.`
  - Пункты меню префиксуются `🔒` независимо: `1. Внести` / `2. Внести всё` — при `not can_open_deposit`; `3. Снять` / `4. Снять всё` — при `not can_withdraw`.
  - Handler'ы `_do_*` — при skill=0 печатают `🔒 Банк заблокирован. Прокачай навык...` и возвращаются без prompt'а. При skill≥1 но `deposit=0` для withdraw'а — печатают `Депозит пуст — нечего снимать.` (без 🔒, это не gate а пустой остаток).

**Тесты:** 12 новых (can_open_deposit и can_withdraw по разным комбинациям skill / deposit, _deposit / _deposit_all blocked at skill=0, _withdraw / _withdraw_all blocked at skill=0, _withdraw blocked when deposit=0, UI shows lock at skill=0, no lock at skill=1, deposit attempt at skill=0 shows message). 9 существующих deposit/withdraw-тестов обновлены: добавлен `s.gym.banking_interest_rate = 1` для разблокировки + `monkeypatch.setattr(bank.time, 'time', lambda: 1000.0)` чтобы accrue_deposit не насчитал многолетние проценты по timestamp=1000.0 при skill=1 (раньше при skill=0 это работало без mock'а — accrue был no-op). All 458 tests pass, mypy 0 issues.

**Что НЕ делалось:** ослабление gate (например, разрешить вывести при skill=0 как «defensive recovery») — пользователь явно попросил полную консистентность gate'а.

#### 4.49.1. Skill `banking_interest_rate` (зонтичная) `[M / S / done (0.2.2 + 0.2.4z — все подзадачи 4.49.1.0/1.1/1.2 done)]`

##### 4.49.1.0. Gym-инфра нового навыка `[M / S / done (0.2.2, 06.05.2026)]`

**Реализация (06.05.2026):**
- Поле `banking_interest_rate: int = 0` уже добавлено в `GymSkills` ещё в Phase 0.1 (4.49.0.1). Здесь только подключение к UI.
- `_SKILL_DESCRIPTIONS` (gym.py): запись с title «Банковская ставка», body «Каждый уровень добавляет +1% к годовой ставке депозита в Банке.».
- `gym_menu skill_options`: пункт `'9'` (Банковская ставка). Стоимость шарится из общей `skill_training_table` — отдельная цена не нужна.
- `_GYM_SKILL_DISPLAY` (web/main.py): запись с иконкой 🏦, effect «+1 % к годовой ставке депозита», available=True. Web Gym 4.48.4 universal — 9-й навык подхватился без изменений шаблонов.

##### 4.49.1.1. Capitalize-on-skill-up + recompute интеграция `[M / S / done (0.2.2, 06.05.2026), затем undone — см. 4.49.1.2 ниже]`

**Реализация (06.05.2026):**
- Хук в `gym.skill_training_check_done(state)` — при `skill_name=='banking_interest_rate'` ПЕРЕД `setattr(state.gym, ...)` вызывается `accrue_deposit(state)` через lazy import (избегает циклов). Накопленные проценты идут по СТАРОЙ ставке за прошедший период, новая применяется только к будущим — compound interest с капитализацией на событиях, exploit «качнуть навык → бесплатные старые проценты» закрыт.
- 4 новых теста в test_bank.py: end-to-end сценарий 30+30 дней с upgrade посередине; хук НЕ срабатывает для других навыков; banking_interest_rate в _SKILL_DESCRIPTIONS и _GYM_SKILL_DISPLAY.
- 2 существующих теста в test_web_main.py обновлены под 9-й навык. All 447 tests pass, mypy 0 issues.

##### 4.49.1.2. Retro-bonus exploit ОТКРЫТ намеренно (откат 4.49.1.1) `[M / XS / done (0.2.4z, 20.05.2026)]`

**Полное обоснование design choice + numerical examples + maintainer warning** — см. `docs/bank_retro_bonus.md`.

**Контекст и мотивация:** игрок попросил намеренно открыть retro-bonus exploit для banking_interest_rate — стимул прокачивать скилл («открыл депозит → прокачал → собрал retro-проценты»). Симметрично уже существующему механизму в work / earnings_boost (4.23 — `state.work.salary` базовая, `apply_earnings_boost` применяется при финализации с текущим уровнем скилла; прокачал во время смены → ретроактивный бонус ко всем часам). До 0.2.4z Bank работал противоположно — closed exploit через capitalize-on-change. Теперь Bank и Work consistent: оба recompute с текущим уровнем.

**Реализация (20.05.2026):**
- Удалён 10-строчный if-блок в `gym.py:skill_training_check_done` (lines 315-324 в 0.2.4y) — больше нет специальной обработки `banking_interest_rate`. accrue срабатывает только на mutation (top-up / withdraw / take_loan / repay), при следующем accrue новая ставка применяется ретроактивно к накопленному с `last_interest_ts` периоду.
- Тест `test_skill_up_hook_capitalizes_at_old_rate_first` инвертирован → `test_skill_up_no_accrue_retro_bonus_applies` (проверяет что timestamp НЕ сдвигается на skill-up и retro-bonus реально применяется).
- Тест `test_skill_up_hook_does_not_fire_for_other_skills` оставлен без изменений (становится избыточным но служит regression защитой).
- 1020 passed total (без изменения количества тестов).

#### 4.49.2. Кредиты (зонтичная) `[M / M / done (0.2.2 + 0.2.4z — 4.49.2.0/2.1/2.3 done; 4.49.2.2 auto-repay вынесен как deferred follow-up)]`

##### 4.49.2.0. Skills `loan_capacity` + `loan_interest_reduction` — Gym registration `[M / S / done (0.2.2, 06.05.2026)]`

Объединили два кредитных скилла (бывшая 4.49.3 — `loan_interest_reduction` — сюда влилась) в один шаг. Оба skills регистрируются в Gym ДО реализации кредитов (4.49.2.1) — это даёт игроку возможность начать прокачку заранее.

**Реализация (06.05.2026):**

1. `state.py:GymSkills`:
   - `loan_capacity: int = 0` — каждый уровень = +100 $ к максимальной сумме кредита (`max_loan = loan_capacity * 100`). Default 0 → кредит вообще недоступен (gate-механика).
   - `loan_interest_reduction: int = 0` — каждый уровень снижает годовую ставку кредита на 1% (от базовых 100%).
   - Round-trip: оба добавлены в `from_dict` (с default=0 для legacy) и `to_dict`.

2. `gym.py:_SKILL_DESCRIPTIONS`:
   - `loan_capacity`: title «Кредитный лимит», description «Каждый уровень добавляет +100 $ к максимальной сумме кредита.»
   - `loan_interest_reduction`: title «Снижение ставки по кредиту», description «Каждый уровень снижает годовую ставку кредита на 1% (от базовых 100%).»

3. `gym.py:gym_menu` skill_options: пункты `'10'` (loan_capacity) и `'11'` (loan_interest_reduction). Стоимость прокачки шарится из общей `skill_training_table`.

4. `web/main.py:_GYM_SKILL_DISPLAY`:
   - `loan_capacity`: icon 💳, effect «+100 $ к максимальной сумме кредита», available=True.
   - `loan_interest_reduction`: icon 📉, effect «−1 % к годовой ставке кредита», available=True.

5. **БЕЗ хука capitalize-on-skill-up для `loan_interest_reduction`** — это будет добавлено в 4.49.2.1 одновременно с `accrue_loan` (сейчас функции просто нет).

**Тесты:** 6 новых в test_bank.py — `loan_capacity` / `loan_interest_reduction` defaults, round-trip обоих, наличие в `_SKILL_DESCRIPTIONS` (с правильным текстом), наличие в `gym_menu` (pre-rendering меню), наличие в `_GYM_SKILL_DISPLAY` (icon / available). 2 существующих теста в test_web_main.py обновлены: `_returns_all_entries` (теперь 11 навыков), `nested_details` (1 внешний + 11 nested = 12). 2 теста в test_state.py обновлены (expected_keys включает 2 новых). All 464 tests pass, mypy 0 issues.

**Что НЕ делалось в этом шаге:** UI кредитов / mutation helpers / accrue_loan / хук capitalize-on-skill-up для loan_interest_reduction — всё в 4.49.2.1. Сейчас оба скилла прокачиваются через стандартный flow Gym, но не имеют игрового эффекта (loan-механики ещё нет).

##### 4.49.2.1. Кредиты: взять / погасить / ежедневные проценты `[M / M / done (0.2.2, 06.05.2026)]`

**Реализация (06.05.2026):**

1. `state.BankState` расширен: `loan_amount: float = 0.0`, `loan_last_interest_ts: Optional[float] = None`. Round-trip через flat-keys `bank_loan_amount` / `bank_loan_last_interest_ts`. Старые сейвы → defaults (0.0 / None).

2. `bank.py` — pure helpers:
   - `current_loan_rate_pct(state)` = `max(0.0, 100.0 - state.gym.loan_interest_reduction)` — default 100% годовых, clamp на 0 для skill > 100.
   - `max_loan(state)` = `state.gym.loan_capacity * 100`.
   - `can_take_loan(state)` = `max_loan > 0 AND loan_amount < max_loan`.
   - `can_repay_loan(state)` = `loan_amount > 0` (НЕ требует skill — игрок не должен застрять с долгом).
   - `accrue_loan(state)` — симметричен `accrue_deposit`. Идемпотентен. No-op при `loan_amount=0` или ts=None. Защита от clock-skew.
   - `preview_loan_amount(state)` — pure, без мутации.
   - `_take_loan(state, amount)` — accrue first; проверка cap (`loan_amount + amount <= max_loan`); `state.money += amount`, `loan_amount += amount`, set ts.
   - `_repay_loan(state, amount)` — accrue first; auto-promote: при `amount == ceil(loan_amount)` списываем точную float-сумму (`state.money -= loan_amount`), кредит закрывается. Иначе — strict integer (копейки на долге остаются). Reject при amount<=0 / нет долга / amount > ceil(loan) / state.money < amount.
   - `_repay_loan_all(state)` — accrue first; точное float-списание (`state.money -= loan_amount`), `loan_amount = 0`, ts = None. Reject при insufficient money.

3. UI (`_print_bank_header` + `bank_menu`):
   - Шапка имеет два блока — «Депозит» (как было) и «Кредит» (новый, всегда виден). Кредит показывает `💳 Кредит: X.XX / Y.YY $ (лимит)`, `📉 Ставка кред.: N% годовых`, `💢 Начислено: +X.XX $` (если accrued > 0). При `max_loan=0` — строка `🔒 Кредит заблокирован — прокачай "Кредитный лимит"...`.
   - Меню — две секции с разделителями `═══ Депозит ═══` и `═══ Кредит ═══`. 7 действий + `0. Назад`. `🔒` префиксы независимо для каждого блока (1+2 при !can_open_deposit, 3+4 при !can_withdraw, 5 при !can_take_loan, 6+7 при !can_repay_loan).
   - Handler `_do_take_loan` — confirmation prompt `"Взять {amount} $ под {rate}% годовых? (y/n)"` (двойное подтверждение для дорогой операции).
   - Handler `_do_repay_loan` — auto-promote message: `Кредит закрыт. Спасибо за пользование банком.` при X == ceil(loan); иначе остаток.
   - Handler `_do_repay_loan_all` — точное float-списание + сообщение «Кредит закрыт. Спасибо за пользование банком.»

4. Хук в `gym.skill_training_check_done`: при `skill_name=='loan_interest_reduction'` ПЕРЕД инкрементом вызывается `accrue_loan` (через lazy import). Симметрично хуку для `banking_interest_rate` — закрывает exploit «качнуть навык → накопленные проценты пересчитаются по новой ставке». **(Снят в 4.49.2.2 ниже, 20.05.2026.)**

**Тесты:** 35 новых в test_bank.py (current_loan_rate / max_loan / can_take/repay matrix, accrue_loan idempotent / 100% / no-op, preview no-mutation, _take_loan blocked at skill=0 / normal / cap respect / zero, _repay_loan partial / auto-promote at ceil / over reject / insufficient / no debt / zero, _repay_loan_all exact float / insufficient / no debt, hook capitalize on skill-up для loan_interest_reduction / not on other skills, UI shows credit section / unlocked / take confirmation flow / cancel / repay full message). 1 тест в test_state.py обновлён (expected_keys: +2 ключа). All 499 tests pass (464 + 35), mypy 0 issues.

##### 4.49.2.3. Retro-discount exploit ОТКРЫТ намеренно (откат хука loan_interest_reduction) `[M / XS / done (0.2.4z, 20.05.2026)]`

**Контекст:** парный к 4.49.1.2 (deposit retro-bonus). Игрок попросил намеренно открыть retro-DISCOUNT для кредита — стимул прокачивать `loan_interest_reduction` («взял кредит → прокачал → отдал меньше процентов»). Симметрично earnings_boost в work (4.23). До 0.2.4z hook закрывал exploit — capitalize по СТАРОЙ ставке перед инкрементом.

**Нумерация:** 4.49.2.2 уже занят (Auto-repay toggle, вынесен 13.05.2026 как deferred follow-up). Этой подзадаче присвоен 4.49.2.3 — следующий свободный номер в зонтичной.

**Реализация (20.05.2026):**
- В 4.49.1.2 удалён весь if-блок в `gym.skill_training_check_done` целиком — обе ветки (`banking_interest_rate` и `loan_interest_reduction`) одновременно. То есть фикс единый.
- Тест `test_skill_up_hook_for_loan_interest_reduction` инвертирован → `test_skill_up_no_accrue_for_loan_retro_discount` (проверяет что timestamp НЕ сдвигается на skill-up и retro-discount реально применяется при следующем accrue).
- Тест `test_skill_up_hook_does_not_affect_loan_for_other_skills` оставлен без изменений (regression защита).

##### 4.49.2.2. Auto-repay toggle: %-отчисление с зарплаты `[L / S / deferred follow-up (вынесена 13.05.2026 из зонтичной 4.49 для closure, номер сохранён для traceability)]`

**Не блокирует зонтичную 4.49** — вынесена как самостоятельный low-priority follow-up. Реализуется когда понадобится QoL-улучшение для игроков с активным кредитом.

Опциональный toggle в Bank меню. Игрок включает «отчислять X% с каждой зарплаты на погашение кредита». При выплате зарплаты в `work_check_done` — если toggle ON и `loan_amount > 0` — забрать `salary * X / 100`, отдать в `_repay_loan` (с `accrue_loan` под капотом). Принудительной блокировки зарплаты НЕТ — это user-controlled опция.

**Скоуп:**
1. `BankState`: `auto_repay_enabled: bool = False`, `auto_repay_pct: int = 20` (или TBD).
2. `bank_menu` — toggle опция и установка %.
3. Хук в `work.py:work_check_done(state)` — после крединга salary в state.money, если auto_repay включён — вызвать `_repay_loan(state, floor(salary * pct / 100))`.

#### 4.49.3. Skill `loan_interest_reduction` `[merged into 4.49.2.0 + 4.49.2.1 — done]`

**Объединено:** регистрация скилла в Gym переехала в **4.49.2.0** (вместе с `loan_capacity`). Хук capitalize-on-skill-up уйдёт в **4.49.2.1** одновременно с `accrue_loan`. Эта подзадача больше не самостоятельная.

---

### 4.50. Новый навык: Размер инвентаря / Backpack Skill (зонтичная) `[M / S / done in 0.2.4d (08.05.2026, all 3 phases)]`

Сейчас `state.inventory: list[dict]` без ограничений — эксплоит, игрок копит сотни предметов. Добавляем capacity + новый навык, расширяющий его.

**Дизайн (08.05.2026, обсуждение):**

#### Базовая концепция (зафиксировано)

- **Базовый размер:** 10 слотов для нового персонажа (`BASE_BACKPACK_CAPACITY = 10`).
- **Skill:** `backpack_skill` в `state.gym` (тематическое имя — про рюкзак). +1 слот за уровень.
- **Title в UI:** «Размер инвентаря».
- **Иконка:** 🎒 (рюкзак — symmetric с 🎒 Инвентарь в UI; путаница допустима — игрок ассоциирует skill с инвентарём).
- **Helper:** `bonus.backpack_capacity(state) -> int = BASE_BACKPACK_CAPACITY + state.gym.backpack_skill`. Pure, в `bonus.py` (рядом с другими helpers).
- **Прокачка:** общая `skill_training_table` (как все остальные навыки).
- **CLI пункт меню Gym:** `'15'` (после Обучения = 14).
- **Backwards-compat:** **Вариант A (хрустящая трактовка)** — если у игрока на момент введения capacity > base+skill → существующие items остаются, но новые НЕ добавляются. Игрок должен прокачать `backpack_skill` или продать что-то перед Adventure.

#### Поведение при полном рюкзаке — 3 точки

**(1) Adventure drop — interactive sell-and-keep flow** (выбор пользователя 08.05.2026)

При выпадении предмета, если рюкзак полон:
1. Печатается описание выпавшего предмета (как сейчас): grade / type / characteristic / bonus / quality / price.
2. Печатается **полный инвентарь** игрока с нумерацией и текущими ценами продажи.
3. Prompt: «Ваш рюкзак полон. Хотите сохранить новый предмет?» Пункты:
   - `1..N` — продать item с этим индексом за его price (refund в state.money), новый item занимает освободившийся слот.
   - `0` — отказаться от нового предмета (drop потерян).

При продаже старого предмета — money credit + log_event('item_sold', source='auto_make_room', refund=...) для трассировки.

**Edge case (web):** auto-finalize adventure через `_dashboard_context` → drop happens без интерактива. Возможные стратегии:
- **(A) Web: drop потерян автоматом** при full inventory + сообщение в last_reload / toast.
- (B) Web: defer auto-finalize если drop pending → adventure остаётся active, игрок должен зайти через CLI / явно нажать "Claim" в web.
- (C) Сохранить drop в `state.pending_drop` поле, CLI / web показывает на следующем заходе, игрок решает.

→ Решается при реализации web-части (sub-task 4.50.2). MVP CLI без web (см. подзадачи ниже).

**(2) Shop purchase — блокировка**

Если рюкзак полон → блокировка покупки с сообщением: «Рюкзак полон. Продайте что-то перед покупкой.» В web — кнопка disabled.

**(3) Equipment unwear — блокировка**

При снятии предмета: если рюкзак полон → блокировка: «Освободите слот в рюкзаке перед снятием экипировки.» Это **дополнительное правило**, обсужденное 08.05.2026 — игрок не может снять всё, если рюкзак полон.

**Edge case `_equip_from_inventory` (swap):** при замене экипировки `del inventory[index]` ОСВОБОЖДАЕТ слот, потом `append(prev_item)` ЗАНИМАЕТ его. **Net effect: 0**. Capacity-check НЕ должен блокировать swap — иначе игрок не сможет менять экипировку при full inventory. Реализовать через временный inventory-decrement перед проверкой, ИЛИ вообще пропускать capacity-check в swap (он уже balanced).

#### Sheets / Save round-trip

- Поле `backpack_skill: int = 0` в `GymSkills` dataclass.
- `from_dict` / `to_dict` flat-key `backpack_skill`. Старые сейвы → 0 (ничего не теряется).

#### Декомпозиция на подзадачи

**4.50.0. Base capacity + skill registration + Shop/Unequip blocking** `[M / S / done in 0.2.4b (08.05.2026)]`
- `state.GymSkills.backpack_skill` + round-trip.
- `bonus.backpack_capacity(state)` helper.
- `gym.py:_SKILL_DESCRIPTIONS` + меню '15'.
- `web/main.py:_GYM_SKILL_DISPLAY` + icon 🎒.
- Capacity-check в `shop.py:_buy_item` (блокировка, return False).
- Capacity-check в `equipment.py:_unequip` (блокировка, return None + сообщение).
- Capacity-check в `equipment.py:_equip_from_inventory` (NET-zero swap — пропускаем check).
- CLI display: `inventory_view` header «Инвентарь (12/15)».
- Web display: `_status_fragment.html` — `🎒 Инвентарь (N/cap)`.
- Тесты — 8-10 новых.

**4.50.1. Drop interactive sell-and-keep flow (CLI)** `[M / M / done in 0.2.4c (08.05.2026)]`

При выпадении предмета в полный рюкзак — interactive prompt с **3 опциями**:
1. **Продать один из существующих предметов** (выбор по индексу) → existing item продаётся за price, освобождается слот, новый drop кладётся в этот слот.
2. **Продать сам найденный предмет** → новый item продаётся за свою price, существующий инвентарь не меняется.
3. **(Опционально skip)** — отказаться от обеих сделок (drop потерян). Edge case на случай если оба варианта неинтересны.

**Скоуп:**
- В `drop.py:item_collect` / `Adventure.adventure_check_done` — при `len(inventory) >= cap` НЕ append, а запустить interactive prompt.
- Helper `_handle_drop_full_inventory(state, new_item)` в drop.py: печать описания нового предмета + полный inventory с ценами + prompt с 2-3 опциями.
- Sell-existing → log_event с `source='auto_make_room'`. Sell-new → log_event с `source='auto_drop_sold'`.
- 5-7 тестов (full + sell existing / sell new / skip / pick worst item / pick best item).

**Архитектура для повторного использования в web (4.50.2):**

Logика «при full inventory не append, а сохранить в `state.pending_drop`» — общая. Adventure auto-finalize в `_dashboard_context` (web) и в CLI при следующем тике делают одно и то же:
- Если `len(inventory) < cap` → нормальный append (текущее поведение).
- Если `len(inventory) >= cap` → set `state.pending_drop = new_item` (вместо append), НЕ append.
- При следующем рендере (CLI status_bar / web dashboard) — показать «У вас есть pending drop, выберите что продать».
- CLI: prompt в Adventure menu / при заходе в инвентарь.
- Web: spec в 4.50.2.

Это потребует **новое поле `state.pending_drop: Optional[dict] = None`** + round-trip + UI в обоих интерфейсах.

**4.50.2. Drop при full inventory в Web** `[M / M / done in 0.2.4d (08.05.2026)]`

Тот же flow что в CLI (4.50.1) — UI в web для resolve pending drop:
- Dashboard показывает баннер «🎁 Pending drop: [grade item]. Выберите что продать.»
- При клике — раскрывается секция с тремя возможными действиями:
  1. Список inventory items с кнопкой «Продать за {price}» — выбор освобождает слот и добавляет drop.
  2. Кнопка «Продать новый предмет за {price}» — credit + clear pending_drop.
  3. (Опционально skip — выбросить новый предмет без денег.)
- POST endpoints: `/web/drop/sell_existing` (с inventory index), `/web/drop/sell_new`, `/web/drop/skip`.
- При успехе: state.pending_drop=None, persist_state_to_cloud, HTMX swap.
- 5-7 тестов на web flow + integration с auto-finalize.

**✅ Follow-up fix (19.06.2026, 0.2.7c) — кнопка «Отложить» работала как no-op.** `/web/drop/skip` просто ре-рендерил фрагмент, а баннер показывался всегда при `pending_drop != None` → после клика возвращался, выглядел мёртвым. Фикс: runtime-only флаг `state.pending_drop_banner_dismissed` (НЕ сериализуется, как `session_events`; переживает F5/swap, сброс на рестарте). `_build_pending_drop_view` отдаёт `active` (находка есть → sell-existing кнопки в инвентаре) + `banner` = `active AND not dismissed` (большой баннер + auto-expand инвентаря). `/web/drop/skip` ставит флаг без мутации pending и без persist — находка остаётся и авто-подберётся через `auto_collect_pending_drop`. Web-финализатор приключения сбрасывает флаг при появлении НОВОЙ находки (`pending_before is None and now not None`, OK-commit only). Файлы: `state.py`, `web/main.py`, `_status_fragment.html`. **Тесты:** +1 (banner hidden after dismiss), обновлены skip- и inactive-тесты. 1525 passed, mypy 0 issues.

**`state.pending_drop`** — общее поле для CLI и web, добавляется в 4.50.1.

#### Связь с другими

- **4.51** (Backpack item) — может стакаться с `backpack_skill`. Сейчас отложено.
- **4.7** (Дописать Shop) — capacity-check в Shop работает уже сейчас, но если Shop будет добавлять новые типы предметов — capacity-check уже на месте.

#### Версия

`0.2.4b` — мини-фича в рамках 0.2.4 (после earnings_boost / 4.23).

#### Effort

- 4.50.0 — **S** (базовая инфра + блокировки).
- 4.50.1 — **M** (interactive prompt + UX, нужно тестировать).
- 4.50.2 — **M** (web auto-finalize стратегия, может потребовать pending_drop поле).

**Зонтичная M/S — оставляем, основная нагрузка на 4.50.0 (S).**

---

### 4.51. Рюкзак — equipment-предмет на вместимость (drop) `[M / M / done (29.05.2026, 0.2.6j)]`

**✅ Реализовано (29.05.2026, 0.2.6j) — V1 (только вместимость).** item_type `backpack` + слот `back` («Спина»), дроп флэт 5% (`BACKPACK_DROP_CHANCE`, пре-гейт в `item_type`), грейды C/B/A/S/S+ → +2/4/6/8/10 слотов (`BACKPACK_GRADE_SLOTS` от грейда). `bonus.backpack_capacity` = base + skill + `backpack_slots_bonus` (gated by `_is_broken`). Сломан → 0. characteristic `backpack_capacity` (не optimizable → loadout не трогает). Износ/ремонт/craft — как все. Display «+N слотов» (CLI слот 7 + opt/preset 8/9; web). Слоты добавлены в: state.Equipment+round-trip, equipment_bonus, inventory durability, forge, equipment.py, sync_diff, web. **Тесты:** +17 (`test_backpack.py` 14 + web 3). 1462 passed, mypy 0. Усиление — 4.65 (drop-modifier) + 4.66 (мульти-параметр).



**Концепция переосмыслена (29.05.2026):** рюкзак — НЕ квестовый flag, а **обычный equipment-предмет**, который **дропается в Adventure** (редко) и занимает **новый слот «Спина»**. Даёт **+N слотов инвентаря** в зависимости от грейда. Имеет quality / износ / ремонт (как вся экипировка). Дополняет навык 4.50 (`backpack_skill`) аддитивно.

**Финализированный дизайн (V1 — только вместимость):**

| Решение | Выбор |
|---|---|
| Тип / слот | Новый `item_type = 'backpack'`, новый equipment-слот **`back`** («Спина»). Чистый новый слот — `legs` не трогаем (зарезервирован под будущее). |
| Грейды → слоты | C +2 · B +4 · A +6 · S +8 · S+ +10. **Берём от ГРЕЙДА** (`BACKPACK_GRADE_SLOTS` lookup), НЕ от поля `bonus` — чтобы craft/drop апгрейд грейда проставляли capacity сами. |
| characteristic | `'backpack_capacity'` (только вместимость, V1). НЕ входит в `OPTIMIZABLE_CHARACTERISTICS` → loadout-оптимизатор слот не трогает (нет footgun'а «потерять capacity ради статы»). Stat-рюкзак — позже через 4.66 (мульти-параметр). |
| capacity-формула | `bonus.backpack_capacity(state) = BASE(10) + skill + (BACKPACK_GRADE_SLOTS[worn.grade] если рюкзак надет И не сломан)`. Единственная точка — разойдётся по всей игре (inventory_full / shop / drop / UI). |
| Сломан (quality 0) | **0 слотов** (как все broken, механика 4.61 → стимул чинить). Инвентарь может стать over-capacity — без краша (`inventory_full` использует `>=`, нельзя класть новое пока не починишь). |
| Дроп | Флэт **5%** среди *выпавших* предметов. Двухстадийно в `drop.item_type()`: пре-гейт `if random() < BACKPACK_DROP_CHANCE(0.05): return 'backpack'`, иначе существующий max-ролл из 5 типов. **Grade-гейт (выпадет ли что-то) НЕ трогаем** → общий шанс дропа не меняется; рюкзак рідкий относительно других типов. tunable-константа. |
| Quality / ремонт | Как все: дроп даёт quality `randint(20+luck,100)`, износ через `decrease_durability`, ремонт через forge Repair (подхватит сам). |
| Crafting | Разрешён — 2 одинаковых C-рюкзака → 1 B (работает сам через forge: все рюкзаки одного грейда идентичны по `item_type+characteristic+grade`). Capacity апгрейдится с грейдом. |
| Display | «+N слотов» (спец-формат для `item_type=='backpack'` в инвентаре/экипировке), не generic `bonus`. |

**Реализация (места):**
1. `state.Equipment` — новый слот `back` + round-trip (`equipment_back`) + `update_from_dict`.
2. `drop.py` — `item_type()` пре-гейт 5%; `item_collect` ветка для backpack (characteristic='backpack_capacity', bonus/grade); `BACKPACK_DROP_CHANCE` + `BACKPACK_GRADE_SLOTS`.
3. `bonus.backpack_capacity` — + вклад надетого рюкзака (от грейда, gated by `_is_broken`).
4. Перечисление слотов: `forge._EQUIPMENT_SLOTS`, web `_EQUIPMENT_SLOT_LABELS` + `_ITEM_TYPE_TO_SLOTS` (`backpack→['back']`), loadout (slot list), equipment_bonus (slot scan — backpack characteristic не стата, в агрегатор не попадёт).
5. UI: CLI Equipment menu + web Экипировка/Инвентарь — display «+N слотов» + надеть/снять в слот «Спина».
6. Тесты: round-trip слота; capacity от грейда; broken→0; drop 5% (mock random); craft 2C→1B; UI.

**Зависимость:** **4.50** (базовая capacity-механика — done). Усиливается опциональными **4.65** (drop-modifier: нет рюкзака → +luck к шансу) и **4.66** (мульти-параметр: рюкзак + stata). Обе — отдельные задачи, не блокируют V1.

---

### 4.53. Multi-user support `[H / L+ / in progress (08.12.2026 — владелец выбрал путь «другие игроки»; план по шагам ниже)]`

**План по шагам (08.12.2026).** Цель — дать поиграть 2–5 знакомым и самому пройти игру с нуля; дальняя цель — App Store. Хранение на этом этапе — Google Sheets (лист сейва на игрока), но за одним слоем, чтобы позже заменить на базу данных. Замер кода на 08.12.2026: `game.state` читается в 85 местах `web/main.py`, 16 — `web/sync.py`, 15 — `persistence.py`; 73 маршрута; репозитории Sheets уже принимают имя листа и `user_id`, в `steps_log` и `history` колонка `user_id` есть (`DEFAULT_USER_ID = "alex"`).

| № | Задача | Размер | Что меняется для игрока |
|---|---|---|---|
| 4.53.1 ✅ 0.2.9l | **Игрок как понятие.** Идентификатор игрока и «текущий игрок»; `game.state` отдаёт состояние текущего игрока (остальной код не трогаем); по умолчанию один игрок — владелец. Запись об игроке с именем — в 4.53.4, привязка к запросу — в 4.53.5 | средний | ничего |
| 4.53.2 ✅ 0.2.9m | **Слой хранения по игроку.** Одна точка «загрузи / сохрани сейв, журнал шагов, историю игрока»; лист сейва на игрока; локальные `state.json` / `history.jsonl` — по игроку; сюда же остаток бага 6.3 (запись в один шаг) | средний | ничего |
| 4.53.3 ✅ 0.2.9n | **Всё состояние сервера — по игроку.** Статус последней синхронизации — у каждого свой; новый игрок, который ещё не сохранялся, не считается «сбоем чтения». Блокировка от одновременных запросов НЕ делалась — решение владельца: запросы идут по одному. Метка интерфейса в истории (`history.CLIENT`: «cli» / «web») оставлена общей — она называет интерфейс процесса, а не игрока | средний | ничего |
| 4.53.4 ✅ 0.2.9o | **Новый игрок.** Запись об игроке (идентификатор, имя, дата) и список игроков; создание с чистым сейвом; загрузка состояния игрока при первом запросе (сейчас на старте загружается только владелец); проверка, что первый день проходится (стартовые ресурсы, пустые экраны, подсказки «с чего начать») | средний | можно начать с нуля |
| 4.53.5 ✅ 0.3.0 | **Вход.** Регистрация по приглашению, личный адрес `/play/<имя>`, код из цифр; куки сессии; все страницы и `/api/*` требуют входа; выход. Игрока назначать ТОЛЬКО в задаче запроса (чистый ASGI-middleware или `async def`-зависимость) и без входа отказывать, а не играть за владельца | средний | страница входа |
| 4.53.6 ✅ 0.3.0c | **Управление игроками для владельца.** Создать, выключить, посмотреть список — командой или простой страницей | маленький | — |
| 4.53.7 | **Доступ снаружи.** Адрес с шифрованием для друзей без Tailscale, либо приглашение в tailnet | маленький–средний | адрес для друзей |
| 4.53.8 | **Проверка на двоих.** Два игрока одновременно: изоляция сейвов, шагов, истории, достижений; тесты; ревью | средний | — |

Порядок: 1 → 2 → 3 (игра не меняется, каждый шаг выкладывается отдельно) → 4 (владелец играет с нуля) → 5–7 → 8 → друзья.

**Решения владельца (08.12.2026):**
- **Регистрация по приглашению.** Владелец создаёт приглашение и отправляет ссылку; игрок сам вводит имя и придумывает код из цифр — создаётся игрок с чистым сейвом. Открытой регистрации и паролей с восстановлением по почте нет (в App Store вход будет другим).
- **Личный адрес — `адрес/play/<имя>`** (приставка `/play/` выбрана из десяти вариантов; экраны занимают адреса верхнего уровня, поэтому без приставки нельзя). Это вход, а не приставка ко всем страницам: сервер узнаёт игрока и переводит на `/`, экраны остаются на прежних адресах, игрока сервер помнит по устройству.
- **Вход: адрес + код из 4–6 цифр** (вариант В). Запомненное устройство код не спрашивает; код хранится в зашифрованном виде, число попыток ограничено.
- **Игрок и способ входа — два слоя:** позже к игроку добавляется пароль или учётная запись Apple, сам игрок не меняется.
- **Версии:** подготовительные шаги 4.53.2–4.53.4 идут как 0.2.9m, 0.2.9n, 0.2.9o (после каждого игра прежняя); **0.3.0 — первая версия, в которую второй игрок может войти и играть** (после 4.53.5). По номеру в истории событий видно, где проходит граница «один игрок / несколько».
- Сейв владельца не переносится: он первый игрок, листы и файлы под прежними именами. CLI по умолчанию играет за владельца. Шаги — ручной ввод на доверии.

- **Код (PIN) игрок придумывает и вводит сам** при первой регистрации. **Доступ для друзей — по открытому адресу** (не через Tailscale). **Игроки друг друга пока не видят**; общая таблица — возможно позже.
- **Раскладка в таблице — лист на игрока:** `game_state` у владельца, `game_state_<игрок>` у остальных. Журнал шагов и история остаются общими листами с колонкой «кто игрок».

**Сделано — 4.53.2 (0.2.9m):** модуль `storage.py` — единая точка хранения текущего игрока (`state_repo`, `append_steps`, `steps_for_day`, `history_since`, `local_path`); все обращения игры к таблице и локальным файлам идут через него. `GameStateRepo`: листа нет — пустой сейв и 0 вместо ошибки, первое сохранение создаёт лист. Локальные файлы не-владельца — `players/<игрок>/`. **Запись сейва — одним запросом, без очистки листа (остаток 6.3 закрыт).** Временная защита снята с загрузки, сохранения и сверки шагов; осталась только на `web.sync.try_reload_state` — до 4.53.3. По ревью: лист владельца обязан существовать (его отсутствие — ошибка, как раньше; «листа нет = сейва нет» и создание листа — только для не-владельца, `may_be_missing`); событие истории без пометки игрока считается событием владельца; сбой локальной копии не роняет уже записанное сохранение; сетевая ошибка при чтении метки времени больше не превращается в «конфликта нет». Резервная копия таблицы снята 08.12.2026 (`scripts/backup_sheets.py`, все листы в один файл).

**Сделано — 4.53.3 (0.2.9n):** статус веб-синхронизации — по игроку (`web.sync._last_reload_by_player`; свежесть, плашка «Cloud sync failed» и сброс после конфликта у каждого свои). Перезагрузка для нового игрока без листа — не сбой: `_load_non_empty` отдаёт `None` («сейва ещё нет»), состояние в памяти остаётся, смена дня и сверка шагов идут дальше; «сейва нет» определяется по тому, сохранялся ли игрок раньше (`last_modified` состояния в памяти равен нулю), а не по наличию листа: так покрыт и лист, созданный без первой записи, а пропавший лист у давнего игрока остаётся сбоем. Первая перезагрузка только что созданного игрока ставит сегодняшний день и сохраняет — так появляется его лист. Последняя временная защита (`require_owner_storage`) удалена. Правило «запросы по одному» закреплено тестом `test_all_routes_are_serialized` (все маршруты — `async def` без `await` и без зависимостей). Замер: кроме статуса синхронизации общего состояния на сервере не оставалось.

**Решения владельца по шагу 3 (08.12.2026):**
- **Запросы обрабатываются по одному — оставить как есть.** Обработчики идут в одном потоке и не уступают управление посреди работы, поэтому два запроса не могут испортить данные друг другу и блокировка «на игрока» не нужна. Цена: пока сервер читает таблицу для одного игрока (секунды), остальные ждут; на пяти активных игроках действие может занимать 5–10 секунд. Переводить обработчики в потоки нельзя без блокировок и проверки всех действий.
- **Состояния игроков из памяти не выгружаются** (на пяти игроках это сотни килобайт).
- **После теста на друзьях — переход на PostgreSQL**, решать вместе с хостингом. Довод за PostgreSQL, а не SQLite: таблица сейчас служит общей точкой для двух машин (CLI на Mac и веб-сервер), файл базы на сервере этого не умеет; если цель — App Store, делать SQLite и переезжать второй раз — двойная работа. Переход уберёт и очередь запросов.

**Сделано — 4.53.4 (0.2.9o):** второй сейв владельца «с нуля» (`config.OWNER_SECOND_SAVE_ID`) и переключатель в шапке главного экрана (`POST /save/main|new` ставит cookie `2walks_save`). Игрока запросу назначает чистый ASGI-middleware `_PlayerMiddleware` по cookie; допустимое значение одно, любое другое — владелец. Состояние не-владельца загружается при первом обращении (`characteristics.ensure_player_loaded`): нет сейва — игра с нуля, сбой чтения — отказ 503, а не игра с нуля поверх сейва. Список игроков — лист `players` (`PlayersRepo`, `storage.register_current_player`). Страница (оба интерфейса) называет своего игрока в заголовке `X-2Walks-Save`; при расхождении с cookie действие не выполняется, страница перезагружается. На экранах, кроме главного, второй сейв помечен плашкой «С нуля». Сброс второго сейва — удалить его лист и перезапустить сервер. Первый день с нуля (шаги → смена → тренировка → прогулка) закреплён тестом.

**Решения владельца по шагу 4 (08.12.2026):**
- Переключатель — тумблер справа в шапке главного экрана, только для владельца (после входа, 4.53.5, показывать только ему).
- Новый игрок начинает с нулей, без стартового набора. Закрыты Банк и Кузница (до прокачки навыков), остальные локации открыты.
- Подсказки новичку — отложены до первого прохождения владельцем.

**Сделано — 4.53.5 (0.3.0):** вход. Модуль `web/auth.py`: отпечаток кода (scrypt, цена записана в отпечатке) — колонка `pin_hash` листа `players`; приглашения и ссылки для нового кода — лист `invites` (`InvitesRepo`, в таблице отпечатки ссылок); запомненные устройства — файл `auth_sessions.json` на сервере (не в таблице: при сбое таблицы вошедшие продолжают играть). `_PlayerMiddleware` без запомненного устройства отдаёт только страницы входа (`/login`, `/play/<имя>`, `/join/<ссылка>`, `/logout`): страница → переход на `/login`, запрос страницы (htmx) → `HX-Redirect`, `/api` → 401. Команда `scripts/invite.py` (`make invite`, `make invite-owner`). Защита от подбора — 5 попыток, пауза 15 минут, счётчик в памяти сервера. Аварийный выключатель — `TWOWALKS_AUTH=off`.

**Решения владельца по шагу 5 (08.12.2026):**
- Владелец тоже входит по коду.
- Приглашения в этом шаге создаёт команда на Mac; кнопка в игре — шаг 6.
- Адресами `/api/…` владелец не пользуется — закрыты тем же входом.
- Принято без возражений из предложенного: приглашение одноразовое на 7 дней; код 4–6 цифр; устройство запоминается на год, есть «Выйти»; забытый код — ссылка от владельца; переключатель сейвов только у владельца, второй сейв — не отдельный вход.
- **Имя владельца для входа — «Allehandro»** (решение владельца 08.12.2026). Внутреннее обозначение `alex` не менялось: на нём журнал шагов, история и листы. Имена показываются так, как введены (прежнее «только строчными» отменено).
- **Без ответа владельца, сделано по предложению исполнителя:** человек без входа на главном адресе видит форму «имя и код» с одинаковым ответом «Неверное имя или код»; запомненные устройства хранятся на сервере, а не в таблице.

**Сделано – 4.53.6 (0.3.0c):** кнопка «Пригласить друга» на экране «Персонаж» у всех игроков (`POST /web/invite`, `auth.invite_from`; ссылка показывается один раз, кнопка «Поделиться» – `data-share-url` в `app.js`); лимит `auth.INVITES_PER_PLAYER = 3`, место занимают принятые и действующие приглашения, просроченное возвращает (`auth.invites_left`); у владельца лимита нет. Экран «Игроки» `/players` – только владелец (`_V2_OWNER_SCREENS`: другим 404, а запрос с заголовком этого экрана получает главный); `auth.players_overview`. Закрыть / вернуть доступ – `auth.set_player_disabled` (колонка `disabled` листа `players`; закрытие забывает устройства игрока), новый код – `auth.pin_link_for`. Кто пригласил – колонка `created_by` листа `invites` → `invited_by` листа `players`. «Был в игре» и уровень – файл `auth_players_seen.json` на сервере (`auth.note_seen`, пишется не чаще раза в минуту). После ревью: в аварийном режиме без входа (`TWOWALKS_AUTH=off`) управления игроками нет вовсе (`_is_owner_request`); приглашение создаётся, только когда ссылку точно будет где показать; приглашения закрытого игрока не действуют; несостоявшаяся регистрация возвращает ссылку; запрос на изменение с чужого сайта отклоняется для ВСЕХ действий; закрытый игрок на следующем же запросе видит объяснение; свой код владелец из игры не меняет.

**Решения владельца по шагу 6 (09.12.2026):**
- Приглашать могут все игроки, не только владелец: у каждого три приглашения.
- Общего потолка числа игроков пока нет (предлагалось десять – отклонено).
- Пригласивший НЕ видит, зарегистрировался ли друг и под каким именем – поэтому у игрока только «осталось N из 3», без списка приглашений.
- В списке игроков у владельца – служебное (имя, дата, кто пригласил, последний вход) и уровень; остальной прогресс не показывается.
- Игроку с закрытым доступом – прямо: «Доступ закрыт. Напиши тому, кто тебя пригласил»; сейв не удаляется.
- **Без ответа владельца, сделано по предложению исполнителя:** новый код игроку выдаёт только владелец; общего выключателя «приглашать могут все / только я» нет (предлагался – владелец не ответил, не делалось).

**Шаг 7 (открытый адрес) – отложен владельцем 09.12.2026, только обсуждение.** Рассмотрены варианты: (1) Tailscale Funnel – бесплатно, Tailscale уже стоит, адрес `имя.сеть.ts.net`, шифрование до самого сервера, роутер не трогается; (2) свой домен + туннель Cloudflare – домен ≈ 10 $ в год, адрес остаётся при переезде на хостинг; (3) проброс порта на роутере – не рекомендован (открывает домашнюю сеть и адрес); (4) переезд на арендованный сервер – ≈ 5 $ в месяц, имеет смысл вместе с переходом на PostgreSQL; (5) друзья ставят Tailscale – запасной. Предварительно: для теста на двух-трёх друзьях – (1) или (2). **До открытия адреса при любом варианте:** код из 6 цифр, ограничение попыток по адресу устройства, адрес для ссылок (`TWOWALKS_BASE_URL`), игра слушает только свой компьютер, аварийный выключатель входа убрать или привязать к домашней сети. Владелец думает над вопросами: бюджет, нужен ли свой адрес сейчас, сколько друзей, когда App Store.

**Не сделано из предложенного (владелец не подтверждал):** предупреждение о размере сейва (предел ячейки Google — 50 000 знаков; сейв владельца на 08.12.2026 — 17 449).

**Сделано — 4.53.1 (0.2.9l):** модуль `players.py` (`OWNER_ID`, `current_player_id`, `use_player`, `set_current_player` / `reset_current_player` на `ContextVar`; `normalize_player_id` — единое правило имени: строчные буквы, цифры, `_`, `-`, 2–20 знаков); `characteristics._GameContainer` хранит состояние по игроку, `game.state` — состояние текущего; событие истории записывается за текущего игрока. Текущий игрок пока всегда владелец. **Временная защита:** загрузка, сохранение, перезагрузка и сверка со steps_log за другого игрока отказывают (`players.require_owner_storage`) — хранение ещё общее, иначе чужой игрок получил бы и затёр сейв владельца. Снять в 4.53.2–4.53.3.

**Прежнее описание (до 08.12.2026):**

**Архитектурная подсказка после 1.2 (01.05.2026):** в `characteristics.py` уже есть container `game = _GameContainer()` с атрибутом `state`. Расширение до multi-user — заменить `state` на `states: dict[str, GameState]`, добавить `init_game_state(user_id, state=None)`, в FastAPI handlers резолвить `user_id` из session/JWT.

User accounts, регистрация, логин. Per-user state в Sheets (отдельные листы или columns) или миграция на БД (SQLite/Postgres).

**Что нужно:**
- Auth: JWT или session cookies.
- Регистрация / логин.
- Per-user изоляция данных.
- Возможно — лидерборды (если несколько игроков).

**Blocker — переразметка хранения (15.05.2026):**

Текущая структура `game_state` в Sheets хранит **один state в одной таблице** (Key/Value layout без `user_id`). Это baked-in single-user assumption. Перед реализацией auth/login **обязательно** провести storage-restructure:

| Сейчас | Должно стать |
|---|---|
| `game_state` лист — один state, фиксированные ключи | `game_state_<user_id>` per-user (отдельный лист на пользователя) ИЛИ единый лист с колонкой `user_id` как partition key ИЛИ миграция на SQLite/Postgres |
| `steps_log` — уже имеет `user_id` колонку (с 4.14) ✅ | Без изменений — фильтрация при load_for_day |
| `history` лист — уже имеет `user_id` (с 4.6) ✅ | Без изменений — фильтрация на чтении |
| `history.jsonl` локальный — одного общий файл | Per-user: `history_<user_id>.jsonl` ИЛИ единый файл с фильтрацией на чтении |
| `characteristic.csv` — один файл, не имеет user_id | Per-user: `characteristic_<user_id>.csv` ИЛИ переход на БД и удаление CSV legacy fallback |

**Sync layer (4.54) остаётся valid per-user.** Optimistic timestamp variant A (которая будет реализована в 4.54) масштабируется автоматически — `last_modified` становится per-user полем в каждой строке user state'а. **Стратегия sync не переписывается** при переходе к multi-user, только scope становится per-user.

**Не нужны для multi-user (НЕ блокеры):**
- B (per-field merge) — нужно только если один user играет с 2+ девайсов синхронно.
- C (event sourcing) — нужно только при shared world / trade / marketplace, чего у нас не планируется.

**На данный момент (15.05.2026):** single-user assumption полностью valid. Достаточно sync через 4.54 (вариант A) + deploy через 4.48.0.1. Multi-user — это **отдельная архитектурная инициатива** (фактически переписывание persistence layer), запускается **только при появлении реального запроса** (друзья хотят играть, нужно несколько пользователей в одной инсталляции).

**Заблокировано:**
- 1.1 (GameState — должен поддерживать множественные инстансы) ✅ done.
- 4.48.0-4.48.5 базовые (single-user web должен работать первым).
- **NEW (15.05.2026): storage-restructure** — обязательно ДО auth/login. Это самостоятельная sub-задача (фактически 4.53.0 если будем разбивать).

**Дата:** не раньше, чем web для single-user стабилен и **только если возникнет реальный multi-user сценарий**. Большая фича, отдельная сессия / месяцы работы.

**Учитывать при реализации (08.05.2026):**
- **История действий (4.6)** — лог `history.jsonl` + Sheets `history` уже содержат поле `user_id` (сейчас всегда `"default"`). При переходе на multi-user: фильтровать события по `user_id` для отображения в CLI / web / dashboard. Sheets `history` лист содержит mixed события всех пользователей — нужна фильтрация на чтении. Local `history.jsonl` — каждый пользователь имеет свой файл (`history_<user_id>.jsonl`), либо один общий с фильтрацией.
- Аналогично для `steps_log` — поле `user_id` уже там (с задачи 4.14).

---

### 4.54. Sync resolution: CLI ↔ Web `[H / M / done (15.05.2026, 0.2.4p) → разблокирует 4.48.0.1]`

Решение конфликтов между CLI и web при одновременной игре.

**Текущая стратегия (в 4.48):** "last writer wins" + предположение, что игрок не использует одновременно. Достаточно для single-user, single-session.

**Эскалация (15.05.2026):** при попытке deploy web на постоянно работающий сервер (4.48.0.1) — становится реальным блокером. Сервер крутит web 24/7, любой запуск CLI на ноутбуке создаёт окно тихого overwrite'а (CLI с stale RAM-snapshot → `s`/`q` затирает прогресс с сервера). До решения 4.54 deploy невозможен без жёсткого правила «CLI больше не запускаем».

#### Зафиксированная стратегия (15.05.2026): Optimistic timestamp + snapshot-based diff

**Variant A — Optimistic concurrency.** Одно дополнительное поле `last_modified: float` (Unix timestamp) в Sheets. Перед каждым save — облегчённый pre-check: `Sheets.last_modified > state.last_loaded_at` → отказ (STALE) + human-readable diff'ом причин + 3 опции (Reload / Force-with-confirm / Cancel).

**Almost zero merge logic** — конфликты разрешает игрок вручную (через Reload + Redo). Это «fail loud, not silent» — приоритет safety над UX-удобством.

**Diff-семантика (Snapshot approach):** при `init_game_state()` снимаем deep-copy текущего state'а в runtime-only поле `state.last_loaded_snapshot: Optional[dict]` (не сериализуется, только в RAM). При STALE — load fresh Sheets, diff vs `last_loaded_snapshot` (а не vs current RAM!) — это показывает чистые «изменения на сервере с момента моего load'а», без mixing с моими незасейвленными правками. Snapshot обновляется при каждом успешном save.

#### Зафиксированные дизайн-решения (15.05.2026)

| # | Вопрос | Решение |
|---|---|---|
| 1 | Где живёт `last_modified` в Sheets | **A.** Новая Key/Value строка в существующей `game_state` таблице (`last_modified`), не отдельный sheet |
| 2 | Force-save в CLI | Давать, но с **двойным подтверждением** («Точно? Потеряешь N изменений с сервера. yes/no») |
| 3 | STALE в web UI | **Auto-reload через 2 сек с toast**, без модала, без выбора |
| 4 | Финализаторы web bump'ят `last_modified`? | **Да, обязательно** — финализаторы реально мутируют state (work_done +600$, skill upgrade и т.д.). CLI будет чаще ловить STALE «просто потому что время прошло» — это правильное поведение, diff покажет причину |
| 5 | Steps_log writes bump'ят `last_modified`? | **Нет** — steps_log append-only, max-merge на load сам разрешает. Не делаем лишних Sheets-запросов |
| 6 | Migration legacy saves | **Не нужна** — load возвращает `0.0` (epoch) для отсутствующего поля, первый save запишет реальный timestamp |
| 7 | Race window между `load_meta()` и `save()` | **Retry 1-2 раза** перед STALE, на повторном конфликте → STALE. Для single-player practically не возникает, но retry дёшев |
| 8 | Logging STALE events | **Да** — `log_event('sync_conflict', source='cli'/'web', diff_summary='...')` в history.jsonl для диагностики |
| 9 | Force-save в web UI | **Нет** — web только auto-reload без выбора (легко нажать случайно) |
| 10 | Web flash-toast verbosity | **Brief** — иконки и числа: `💰 +600 / 🏋 +1 skill / 🏭 смена окончена`. CLI prompt — detailed (полный список изменений с пояснениями) |
| 11 | Multi-tab в одном браузере | Не конфликт (общий uvicorn process, общий state в RAM). Фиксируем как факт. |

#### Архитектурный план

1. **Schema layer:**
   - `state.last_loaded_snapshot: Optional[dict] = None` (runtime-only, не в `to_dict()`).
   - Sheets `game_state`: новая строка `last_modified: float`.
   - `GameState.from_dict()` обновляется чтобы читать `last_modified` (default `0.0`).
   - `GameState.to_dict()` записывает `last_modified` (выставляется в `save_safe` перед write).

2. **Repo layer (`google_sheets_db.py`):**
   - `GameStateRepo.load_meta() -> float` — облегчённый запрос только `last_modified` ячейки. ~10x дешевле полного load'а.
   - `GameStateRepo.save_safe(state_dict, expected_last_modified) -> Literal["OK", "STALE"]` — pre-check + write новым timestamp'ом + retry на race.

3. **Diff helper (`sync_diff.py` новый файл):**
   - `diff_states(snapshot: dict, current: dict) -> dict[str, list[str]]` — возвращает структурированный diff по 11 категориям: money / steps / energy / gym (20 скиллов) / char_level / work / training / adventure / inventory / equipment / bank / date_last_enter.
   - `format_diff_cli(diff) -> str` — multi-line подробный для CLI prompt.
   - `format_diff_brief(diff) -> str` — single-line иконками для web toast.

4. **Persistence wrappers:**
   - `characteristics.save_characteristic()` — оборачивает `save_safe`, возвращает status. Старая сигнатура `() -> None` ломается → callers вверх по стеку обновляются.
   - `web/sync.persist_state_to_cloud()` — то же.
   - На `OK` обновляется `state.last_loaded_snapshot` (deep-copy текущего to_dict()).

5. **CLI integration (`game.py`):**
   - В main loop при `s`/`q` если save вернул STALE → `_show_stale_prompt(state, diff)`:
     - Печатает detailed diff (иконки + значения + объяснения per категория).
     - 3 опции: `[r] Reload`, `[f] Force` (требует второго подтверждения), `[c] Cancel`.
     - Reload → `init_game_state()` пере-инициализирует state из Sheets, обновляет snapshot.
     - Force → save_safe с `expected=None` (bypass check) + double confirm.
     - Cancel → продолжить без save, prompt появится при следующем save attempt.
   - log_event('sync_conflict', ...) после каждого STALE.

6. **Web integration (`web/main.py` + `_status_fragment.html`):**
   - Каждый mutation endpoint оборачивается: если `persist_state_to_cloud()` вернул STALE → возвращаем специальный response: HTML fragment с toast'ом + `HX-Refresh: true` (auto-reload через HTMX) ИЛИ `setTimeout(() => window.location.reload(), 2000)` на JS-стороне.
   - Toast template: «⚠️ Внешнее обновление: {brief_diff}. Перезагружаю...».
   - log_event('sync_conflict', source='web', ...) после каждого STALE.

7. **Тесты:**
   - `tests/test_sync_diff.py` (new) — unit-tests для diff_states по каждой категории (money/steps/gym/inventory/equipment/bank/date) + format_diff_cli / format_diff_brief.
   - `tests/test_save_safe.py` (new) — mock'нутый repo: OK на match, STALE на mismatch, retry на race-симуляции.
   - `tests/test_state.py` extend — round-trip `last_modified`, snapshot mechanism.
   - `tests/test_web_main.py` extend — endpoint возвращает STALE response при mock'нутом конфликте.

8. **Bake test:**
   - 1-2 дня реальной игры через web + occasional CLI на ноуте.
   - Проверить: STALE prompts появляются естественно, diff читается понятно, нет регрессий обычного flow.

**Effort:** **M** (~7-8 часов реальной работы, 8 коммитов).

**Зависимость:** ничем не блокирована, начинаем сразу. **Разблокирует 4.48.0.1 Deploy.**

**Дата:** **High приоритет** — перед 4.48.0.1 deploy на сервер.

#### 4.54.0. Минимальный sync CLI ↔ Web (read-only) `[H / S / done (01.05.2026)]`

**Контекст:** после 4.48.1 web-dashboard read-only показывает свой `game.state` в памяти uvicorn, инициализированный один раз в lifespan на старте процесса. Если в фоне поиграл в CLI и сохранился (`s`) — web не видит изменений до рестарта uvicorn. Это поверхностный фикс для read-only сценария; полная двусторонняя синхронизация — задача 4.54.

**Реализация (Вариант D):**
- **`GET /`** перед рендером дёргает `game.state.update_from_dict(GameStateRepo().load())`. Каждый F5 / pull-to-refresh / заход на главную → свежие данные из Sheets.
- **HTMX polling interval**: `every 15s` → `every 60s`. Активный фон не нагружает Sheets каждые 15 сек.
- **Update 0.2.0j (02.05.2026):** HTMX polling полностью отключён. Цифры обновляются только при F5 / pull-to-refresh / submit формы. JS-таймер активных сессий продолжает тикать раз в секунду на клиенте (без серверных запросов). Endpoint `GET /status` оставлен в коде для будущего использования (Refresh button — 4.54.0.1, action endpoints — 4.48.3+). Причина: данные на странице меняются редко (только при действиях игрока), таймеров на JS достаточно для UX.
- **`GET /status`** (HTMX-фрагмент) **НЕ** делает reload — обновляется из памяти.
- При сетевой ошибке во время reload — graceful degradation: оставляем кэшированный `game.state`, показываем badge "⚠️ Cloud sync failed at HH:MM:SS, showing cached" в шапке dashboard.
- Reload-логика — отдельный модуль `web/sync.py` с функцией `try_reload_state()` и dataclass'ом `ReloadStatus(ok, at, error)`.

**Без кнопки Refresh в этой задаче** — pull-to-refresh на iPhone и F5 на ноутбуке покрывают основной кейс. Кнопка — отдельная задача **4.54.0.1**.

**Тесты:**
- `GET /` дёргает `GameStateRepo.load()` (mocked).
- `GET /status` НЕ дёргает `GameStateRepo.load()`.
- Сетевая ошибка при reload → возврат 200 с предупреждением, не 500.
- HTMX `hx-trigger="every 60s"` присутствует в template.

**Версия:** `0.2.0g`.

#### 4.54.0.2. Day rollover detection в web `[M / S / done (0.2.1b)]`

**Контекст (02.05.2026, обнаружено при обсуждении 2.4; реализовано 03.05.2026 после симптома "новый день начался — web блокирует ввод свежих шагов"):** в CLI day rollover (смена даты, перенос `today → yesterday`, обновление `daily_bonus`) детектится в `save_game_date_last_enter(state)` на каждом тике main loop. До 0.2.1b в web этой проверки не было. Симптом: вчера CLI закрылся с `today=2478`, утром игрок открывает web → видит вчерашние 2478 → пытается ввести свежие 800 шагов с браслета → валидация `steps > today` отклоняет ("должно быть больше 2478"). Игрок вынужден запускать CLI чтобы тот сделал rollover, и только потом web заработает.

**Реализация (0.2.1b):**
- `_persist_state_to_cloud()` перенесён из `web/main.py` в `web/sync.py` (как `persist_state_to_cloud`) — чтобы `try_reload_state` мог звать его без циркулярного импорта.
- `web/sync.py:try_reload_state()` после успешного `update_from_dict` + `apply_steps_log_max_merge`: запоминает `old_date = state.date_last_enter`, зовёт `save_game_date_last_enter(state)`, и если дата изменилась — `persist_state_to_cloud()` (свежий день в Sheets+CSV+JSON).
- `web/main.py:_dashboard_context()` — defense-in-depth: тоже зовёт `save_game_date_last_enter(state)` (без persist — основной триггер в `try_reload_state`). Покрывает кейс когда GET /status / POST /web/work/* вызываются без F5 (через границу midnight на одной открытой вкладке).
- `web/main.py:_apply_new_steps()` — guard перед валидацией: вкладка не обязана была проходить через GET / (например POST /api/steps от iPhone Shortcut). Если фактический rollover произошёл — persist.
- Активные сессии (`state.work` / `state.training` / `state.adventure`) при rollover **не трогаем** — таймер просто едет через midnight, как в CLI. Реальная смена 23:30 + 2 часа должна корректно завершиться в 01:30, а не обрываться на полночи.

**Тесты (8 новых в test_web_main.py):** rollover-trigger в try_reload_state (со stale датой), no-rollover-no-persist (с актуальной датой), daily_bonus при rollover'е с 12k вчера, _apply_new_steps на свежий день со stale state (примет 800 после today=8000), persist после rollover в _apply_new_steps, _dashboard_context-guard (rollover на GET /status), форма после rollover показывает min="1", активная смена через midnight остаётся.

**Effort:** S (factual: helper move + ~6 строк rollover-кода + 8 тестов). Все 293 теста проходят. Smoke verified live.

#### 4.54.0.1. Кнопка "🔄 Refresh" на web dashboard `[L / S / todo]`

После 4.54.0 reload триггерится только при F5 / pull-to-refresh. Кнопка дополнила бы UX:
- В шапке dashboard (правый угол).
- При клике — full page reload (`<a href="/" role="button">`) или HTMX swap.
- Опциональный visual feedback (disabled state + spinner / "Refreshing..." текст).

Не критично — мобильный pull-to-refresh покрывает основной кейс. Делается, если решим что нажимать F5 на ноутбуке менее удобно.

#### 4.54.0.3. Smoke-test isolation: dry-run или test user_id для live API проверок `[M / S / done (29.05.2026, 0.2.6k — Вариант A: DRY_RUN)]`

**✅ Реализовано (29.05.2026, 0.2.6k) — Вариант A (dry-run).** Флаг `settings.dry_run` (env `DRY_RUN=1`). Гейт на persistence-слое (защищает web-смок И `python -c`-смок): no-op в `GameStateRepo.save`/`save_safe`, `StepsLogRepo.append`, `HistoryLogRepo.append`, `persistence.save_characteristic` (early "OK", skip state.json), `history.log_event` (skip jsonl/Sheets/register_event). Reads работают → смокаем поверх RAM-копии реального state. Предупреждение на старте в `init_game_state`. Доку — в `docs/local_setup.md`. Вариант B (отдельный smoke-spreadsheet для реального round-trip) — отложен до появления CI. **Тесты:** +6. 1468 passed, mypy 0.



**Контекст (03.05.2026, обнаружено наутро после 0.2.1a/0.2.1b):** smoke-проверки live uvicorn'а через реальные `POST /api/work/start`, `POST /api/steps` и т.п. оставляют production-следы — записи попадают в `steps_log` и `game_state` Sheets под реальным `DEFAULT_USER_ID = 'alex'`. После двух раундов smoke-тестов (0.2.1a Work, 0.2.1b rollover) в `steps_log` за 03.05.2026 накопились артефакты: 5000, 500, 500, 5500, 500. Утром игрок открыл web — max-merge подтянул `today=5500`, `can_use ≈ 8580` (с бонусами), хотя реально за день пройдено только 280 шагов. Чтобы починить — пришлось вручную удалять строки через gspread + перезаписывать `game_state`. Это не баг кода, это прокол процесса smoke-тестирования.

**Опции:**
1. **`SMOKE_USER_ID` env var.** Smoke-скрипты выставляют `WEB_SMOKE_USER_ID=smoke_test`, и `_apply_new_steps` / `_validate_and_apply_work` / `StepsLogRepo.append` подхватывают этот override. Production остаётся под `'alex'`, smoke артефакты не пересекаются. Самый простой вариант, не ломает API.
2. **`X-Smoke-Test: true` HTTP header.** Endpoint смотрит на header'ы и переключается на in-memory state без записи в Sheets/log. Хорошо для CI, но требует ловли header'а в каждом mutation endpoint.
3. **Dry-run режим uvicorn'а.** Запуск через `WEB_DRY_RUN=1 uvicorn ...` — стартует с in-memory state без `try_reload_state` / без `persist_state_to_cloud` / без `StepsLogRepo.append`. Все mutation endpoint'ы возвращают честный ответ, но ничего не пишут в облако. Самый изолированный, но требует if-ов в нескольких местах.
4. **Отдельный smoke-spreadsheet.** `SPREADSHEET_ID` тоже env var; smoke-скрипты используют другой ID. Чистый namespace, но нужно поддерживать второй Sheet и migrate его при изменениях схемы.

**Предварительный выбор:** комбинация (1) + (4) — отдельный user_id для smoke, опционально + отдельный spreadsheet когда смок становится регулярным CI-шагом. Реализовать на момент начала работы над **4.48.6** или **4.48.3** (следующий мутирующий endpoint), чтобы сразу запускать новый код в безопасной песочнице.

**Effort:** S (~10 строк env-override + документация в docs/local_setup.md как запускать smoke).

**Не критично сейчас** — рукотворные smoke бывают редко (раз в релиз), но cost очистки реальный (мне пришлось удалять 5 строк gspread + перезаписать snapshot). Делается перед следующим большим mutation-фичей.

#### 4.54.0.4. Fix: rollover persist в init (двойной «New Day» web↔cli) `[M / S / done (27.05.2026, 0.2.6)]`

**Баг (замечен Oleksii 27.05.2026):** играешь в web (или cli), потом запускаешь другой процесс (cli/web) в тот же новый день — и снова видишь «New Day: ...». Причина: CLI rollover делался на первом тике main loop (`functions.status_bar → save_game_date_last_enter`) **без немедленного persist**. На старте порядок был: skill-finalize save (persist с ещё **вчерашней** датой) → потом rollover в status_bar (меняет дату только в RAM). Sheets оставался со вчерашней датой до следующего user-save → другой процесс при load перечитывал yesterday и re-fire'ил rollover.

**Fix (proposal A):** rollover перенесён в `characteristics.init_game_state` (после `apply_steps_log_max_merge`, до triumph-блока) для ОБЕИХ платформ — симметрично web `try_reload_state`. При **реальной** смене дня (непустой `_old_date != today`) сразу вызывается `save_characteristic()` → дата фиксируется в Sheets немедленно, повтор не возникает. Пустая дата (новая игра / fresh state) НЕ триггерит persist (нет предыдущего дня — не сценарий double-rollover; защищает тесты на `default_new_game` + e2e reload). `status_bar` / `_dashboard_context` продолжают звать `save_game_date_last_enter` как defense-in-depth (same-day no-op).

**Файлы:** `characteristics.py` (init rollover + conditional persist). **Тесты:** 2 новых (`test_init_persists_rollover_on_real_day_change`, `test_init_no_persist_same_day`). 1317 passed, mypy 0 issues.

**Не закрыто (отдельно):** batch-чтение 3 листов одним `values_batch_get` (proposal C) — оптимизация латентности старта, см. ниже 4.54.0.5.

#### 4.54.0.5. Startup latency: batch-чтение Sheets (game_state + steps_log + history) `[L / M / todo (27.05.2026)]`

**Контекст:** на старте init делает 3 отдельных Sheets-READ (game_state load + steps_log max-merge + history away-report) + ещё reads/writes на первом тике (finalizers). Идея — объединить 3 init-чтения в один `spreadsheet.values_batch_get(['game_state!A1:B1', 'steps_log!A:D', 'history!A:F'])`, пропарсить секции, скормить существующим парсерам.

**Реалистичная оценка выгоды:** видимые «2.63 сек» Data Loaded — это в основном one-time gspread client auth + первый round-trip, НЕ 3× чтения. Батч сэкономит ~0.6–1 сек (2-й и 3-й round-trip'ы). Умеренно.

**Риск:** затрагивает repo-слой (`google_sheets_db` layout auto-detect JSON-blob vs legacy Key/Value, `_ensure_sheet` auto-create, CSV/local fallback) + persistence + characteristics + report. Нужен аккуратный fallback на текущий per-call путь при любой ошибке batch'а (worst case — не медленнее сегодняшнего). Делать focused-задачей.

#### 4.54.1. Schema + last_modified + snapshot mechanism `[H / S / done (0.2.4p, 15.05.2026 — реализовано в рамках 4.54)]`

- `GameState`: добавить `last_modified: float = 0.0` (сериализуется) и `last_loaded_snapshot: Optional[dict] = None` (runtime-only, `field(default=None, repr=False)` — НЕ в `to_dict`).
- `from_dict`: читать `last_modified`, default `0.0`.
- `to_dict`: писать `last_modified` (значение выставляется в save_safe перед serialize).
- Sheets `game_state`: добавить Key/Value строку `last_modified`. Migration: автоматически при первом save после deploy 4.54 — старые saves читаются с `last_modified=0.0`, новый save запишет реальный.
- `init_game_state()` (после успешного load) — обновляет `state.last_loaded_snapshot` через deep-copy `state.to_dict()`.

**Тесты:** round-trip с `last_modified`, snapshot создаётся при init, snapshot НЕ сериализуется в `to_dict()`.

#### 4.54.2. Core repo helpers: load_meta + save_safe `[H / S / done (0.2.4p, 15.05.2026)]`

- `GameStateRepo.load_meta() -> float` — gspread call читает только ячейку `last_modified` (по координатам, без полного load). Default `0.0` если ключ отсутствует.
- `GameStateRepo.save_safe(state_dict, expected_last_modified) -> Literal["OK", "STALE"]`:
  1. `current = load_meta()`.
  2. Если `current > expected_last_modified` (with epsilon ~0.01 sec для float comparison) → return `"STALE"`.
  3. Иначе: `state_dict['last_modified'] = time.time()`, full save, return `"OK"`.
  4. **Retry 1 раз** при STALE если `current - expected < 5 sec` (предположительно race с другим save'ом в ту же микросекунду, retry с обновлённым `expected`).
- Test через mock'нутый gspread: OK на match / STALE на newer-version / retry на race.

#### 4.54.3. diff_states helper + format functions `[H / M / done (0.2.4p, 15.05.2026 — sync_diff.py)]`

- Новый модуль `sync_diff.py`:
  - `diff_states(snapshot: dict, current: dict) -> dict[str, list[DiffEntry]]` — структурированный diff по 11 категориям (money/steps/energy/gym/char_level/work/training/adventure/inventory/equipment/bank/date_last_enter).
  - `DiffEntry` — dataclass или TypedDict: `{field, old, new, delta?, hint?}`.
  - `format_diff_cli(diff) -> str` — multi-line для CLI prompt. Пример: `\n  💰 Wallet: 1,133.20 → 1,733.20 (+600.00, зарплата от смены)\n  🏋 Energy_Optimization_Gym: 3 → 4\n  📅 Day rollover: 2026-05-14 → 2026-05-15`.
  - `format_diff_brief(diff) -> str` — one-line для web toast. Пример: `💰 +600 / 🏋 +1 skill / 🏭 смена окончена / 📅 day rollover`.

**Тесты (`tests/test_sync_diff.py`):**
- Каждая из 11 категорий — happy diff + no-change.
- Edge cases: equipment swap (head: A → B), inventory remove (item не найден), bank deposit accrual.
- format_diff_cli / format_diff_brief — assert на ключевые иконки и числа.

#### 4.54.4. save_characteristic + persist_state_to_cloud wrappers `[H / S / done (0.2.4p, 15.05.2026)]`

- `characteristics.save_characteristic()` — сигнатура `() -> Literal["OK", "STALE"]`:
  - Вызывает `GameStateRepo().save_safe(game.state.to_dict(), expected=game.state.last_modified)`.
  - На `OK`: обновляет `game.state.last_modified` и `game.state.last_loaded_snapshot`. Сейв в CSV.
  - На `STALE`: НЕ обновляет, возвращает `"STALE"` callerу.
- `web/sync.persist_state_to_cloud()` — аналогично.
- Все callers вверх по стеку обновляются для обработки нового return (где critical — `game.py` main loop, `web/main.py` mutation endpoints).

#### 4.54.5. CLI STALE prompt `[H / M / done (0.2.4p, 15.05.2026 — handle_stale_prompt)]`

- В `game.py` main loop при `s`/`q` если save вернул `"STALE"`:
  - Загрузить fresh state из Sheets (но не применить к `game.state`).
  - `diff = diff_states(game.state.last_loaded_snapshot, fresh_dict)`.
  - Print: `format_diff_cli(diff)`.
  - Prompt: `\n[r] Reload (потерять свои несохранённые изменения)\n[f] Force overwrite (потерять серверные изменения выше)\n[c] Cancel (продолжить без save, prompt появится снова)\n>>> `.
  - Reload → `init_game_state()` (re-init из Sheets + новый snapshot).
  - Force → confirmation prompt («Точно перезаписать N изменений с сервера? yes/no»), на yes → save_safe с `expected=None` (bypass).
  - Cancel → return без mutation.
- `log_event('sync_conflict', source='cli', summary=format_diff_brief(diff), choice='reload'/'force'/'cancel')`.

#### 4.54.6. Web UI STALE flash + auto-reload `[H / M / done (0.2.4p, 15.05.2026)]`

- Web mutation endpoints (`_apply_new_steps`, `_validate_and_apply_work`, `_validate_and_apply_training`, и т.д.) — после `persist_state_to_cloud()`:
  - Если status `"STALE"` → load fresh, compute diff, return специальный fragment:
    ```html
    <div id="stale-toast">⚠️ Внешнее обновление: {brief_diff}. Перезагружаю...</div>
    <script>setTimeout(() => window.location.reload(), 2000);</script>
    ```
  - HX-swap на `body` или separate target.
- `log_event('sync_conflict', source='web', summary=format_diff_brief(diff), endpoint=path)`.

#### 4.54.7. Tests `[H / S / done (15.05.2026)]`

- 3 scenarios end-to-end (mocked gspread):
  1. **CLI победил**: CLI save → OK. Web load → видит изменения.
  2. **Web победил**: web save → OK. CLI save → STALE. CLI reload → видит изменения, redo save → OK.
  3. **Параллельные saves**: 2 process'а с одинаковым `expected` → один OK, второй STALE. (Тестим логику, не реальный thread race).
- Migration: legacy save без `last_modified` → load возвращает 0.0 → первый save = OK + ставит реальный timestamp.
- log_event sync_conflict записывается с правильным payload.

**Реализовано (15.05.2026):** новый `tests/test_sync_e2e.py` — 5 сценариев (последний параметризован 3× по choice → 7 test cases). Использует `FakeSheetsBackend` (in-memory dict, общий между «процессами») чтобы реальная логика `save_safe` / `load_meta` / `handle_stale_prompt` гонялась end-to-end без сети. Все unit-тесты низкого уровня (save_safe / load_meta / diff_states / handle_stale_prompt по отдельности) уже жили в `test_sheets_repo.py` / `test_sync_diff.py` / `test_characteristics.py` — здесь только composition.

**Побочно (та же дата):** в `tests/conftest.py` добавлен autouse fixture `_stub_steps_log_for_day` — мокает `StepsLogRepo.for_day` → `[]` для всех тестов кроме `test_sheets_repo.py` (тестирует сам repo) и `test_history.py`. До этого `test_handle_stale_prompt_reload` тратил 2.22 сек на реальный Sheets API call (Reload re-init'ил state → `init_game_state()` зовёт `apply_steps_log_max_merge()` → `StepsLogRepo().for_day()` — silent-fail catches all, поэтому не было видно). Тесты, которым нужно специфическое поведение for_day (`test_steps_max_merge`), переопределяют через свои `monkeypatch.setattr`. Suite ускорился с ~12.7 → ~6.3 сек.

#### 4.54.8. Bake test + docs `[H / XS / done (15.05.2026, 0.2.4p)]`

- 1-2 дня реальной игры через web + CLI.
- Проверить: STALE prompts появляются естественно, diff читается понятно, нет регрессий обычного flow.
- Обновить CLAUDE.md: заменить текущее предупреждение про CLI overwrite на новое поведение (теперь safe + STALE prompt).
- Обновить `docs/local_setup.md`: добавить раздел «Concurrent CLI ↔ web — sync через optimistic timestamp».
- log_event sync_conflict count за bake test → решение по будущим оптимизациям (если STALE слишком часто — может потребоваться доп. UX).

**Реализовано (15.05.2026, 0.2.4p):**
- CLAUDE.md абзац «CLI и web — отдельные процессы…» полностью переписан под optimistic concurrency: новое поведение + STALE prompt + log_event sync_conflict + объяснение почему старый «безопасный паттерн закрывать CLI без сохранения» больше не нужен.
- docs/local_setup.md — старая фраза «В MVP запускаем что-то одно за раз» убрана. Добавлен новый раздел «Concurrent CLI ↔ web — sync через optimistic timestamp» (~50 строк): механика last_modified + snapshot, пример CLI prompt'а с реальным diff'ом, описание web behaviour (auto-reload через 2 сек), формат log_event sync_conflict, edge cases (steps_log не bumpит / multi-tab не конфликт / разные машины с теми же credentials), рекомендации (F5 в web после CLI / `r` в CLI после web — экономит цикл «STALE → Reload → редо»).
- version.py 0.2.4o → 0.2.4p, changelog.txt — единая запись по всему 4.54 epic'у (включая краткий summary всех 8 substep'ов и побочный fix утечки тестов на StepsLogRepo).

**Bake test закрыт (15.05.2026):**
- Live verification: ноут (CLI) + iPhone (web) одновременно. Web сделал `+1ч` к смене Watchman → CLI на `s` показал ровно ожидаемый diff блок: `🏭 Work hours: 325 → 326`, `🏃 Доступно: -168`, `🏃 Использовано: +168`, `🏃 Total used: +168` (XP), `🏃 XP bonus: 2,204 → 2,212` (Inspiration accumulator), `🔋 Energy: -2`. Все 6 строк осмысленные — игрок сразу понимает причину (web сделал +1h) и все её последствия. UX подтверждён.
- Обратное направление (web toast после CLI save) запланировано к проверке в следующих живых сессиях — но архитектурно симметрично уже проверенному CLI prompt'у (тот же `format_diff_brief`, та же `_persist_and_handle_stale` логика, покрыты unit + e2e тестами в test_web_main и test_sync_e2e).
- Steps-only мутации через web корректно НЕ триггерят STALE (по дизайну — Q5 в фикс. решениях): write только в steps_log без бампа `last_modified`, max-merge на следующем load CLI/web подтянет до актуального. Подтверждено в более раннем прогоне: web +N → CLI `s` молча проходит → CLI restart показывает свежий steps. Данные не теряются.

**Follow-up watch (не блокер):**
- `grep '"sync_conflict"' history.jsonl | wc -l` за день — если >5/день стабильно, добавить auto-retry на quick race в save_safe (1-2 раза перед STALE при `current - expected < 5 sec`, было в исходном дизайне 4.54.2 retry-логики, в текущей реализации опущено для простоты).
- Минор UX: в `format_diff_cli` строка `🏃 XP bonus: 2,204 → 2,212` без явной дельты `(+8)`. Все остальные строки показывают delta. Можно унифицировать в follow-up'е, не блокер.

---

### 4.55. Auth для web `[L / S / todo (M → L 21.05.2026; blocked by 4.48.1)]`

В MVP (4.48.x) URL публичный по IP:PORT. Auth добавляется отдельно — после стабилизации web.

**Варианты:**
- **HTTP Basic** — логин/пароль через браузерный диалог. Простой, без logout UX.
- **Session cookie + login form** — стандартная UX, чуть больше кода.
- **JWT** — обязательно для multi-user (4.53).

Для single-user (после 4.48 MVP) — **HTTP Basic** достаточен. Учётка хранится в env vars (`WEB_USER`, `WEB_PASS_HASH`).

---

### 4.56. Визуальная стилистика web: фоны локаций `[L / M / todo (M → L 21.05.2026; обсуждение 12.05.2026)]`

Добавить «атмосферу» web-интерфейсу: общий фон дашборда + per-location фон, меняющийся при переходе в Gym / Adventure / Shop / Work / Bank / Home. Чисто эстетика, на геймплей не влияет, но повышает «погружение» когда играешь с телефона.

#### Обсуждение (12.05.2026)

**Главный вопрос — нужен ли Django.** Ответ: **нет**. FastAPI + Starlette уже отдают static файлы production-grade через `StaticFiles`. Картинки-фоны — это чисто CSS-задача, бэкенда менять почти не надо (~5 строк). Переход на Django был бы переписыванием всего (ORM, routing, templating) ради нулевого выигрыша.

**Сложность кода: низкая. Сложность ассетов: высокая.** Главная работа — нарисовать 6+ картинок в согласованном стиле. Это недели работы дизайнера или итерации генерации через Midjourney / SDXL / Sora с подбором промптов. Стилевая консистентность критична — иначе Gym будет в pixelart, Adventure в фотореализме, и игра «рассыплется».

#### План реализации

1. **Backend (5 минут):**
   ```python
   # web/main.py
   from fastapi.staticfiles import StaticFiles
   app.mount("/static", StaticFiles(directory="web/static"), name="static")
   ```
   Создать директорию `web/static/bg/` для ассетов.

2. **Body class по локации** в `web/templates/dashboard.html`:
   ```html
   <body class="loc-{{ state.loc }}">
   ```
   `state.loc` уже принимает `home / gym / shop / work / adventure / bank / garage / auto_dialer` — готовый дискриминатор без новых полей в state.

3. **Per-location CSS** (новый файл `web/static/styles.css`):
   ```css
   body { background-attachment: fixed; background-size: cover; background-position: center; }
   body.loc-home { background-image: url(/static/bg/home.webp); }
   body.loc-gym { background-image: url(/static/bg/gym.webp); }
   body.loc-adventure { background-image: url(/static/bg/adventure.webp); }
   body.loc-shop { background-image: url(/static/bg/shop.webp); }
   body.loc-work { background-image: url(/static/bg/work.webp); }
   body.loc-bank { background-image: url(/static/bg/bank.webp); }
   /* Overlay на article (Pico cards) для читабельности текста: */
   article { background: rgba(20, 20, 30, 0.85); backdrop-filter: blur(2px); }
   ```

4. **Подключить CSS в `dashboard.html`** — один тег `<link rel="stylesheet" href="/static/styles.css">` в `<head>`.

5. **Ассеты** — генерация через Midjourney / SDXL / Sora с единым промптом-стилем. Варианты стиля: cozy pixel-art, watercolor, dark fantasy, low-poly 3D render. Подобрать 1 раз — затем 6+ картинок в одинаковом стиле.

#### Подзадачи

**4.56.0. MVP без ассетов (CSS-градиенты)** `[L / S / todo]`
Дёшево проверить нужен ли вообще per-location фон. Backend mount + body class + 6 CSS-градиентов под локации (`linear-gradient(135deg, #1a2e3a, #0e1822)` под home, тёплые тона под Adventure, и т.д.). Без растровых картинок. Эффект сразу — атмосфера меняется при переходах. Если понравится — переходим к 4.56.1.

**4.56.1. Раcтровые фоны (artwork)** `[M / M / blocked by 4.56.0]`
Сгенерировать 6 BG-картинок в одном стиле, оптимизировать (WebP, ~300-500 KB каждая), подключить через CSS. Тестировать на iPhone (на 4G сеть).

**4.56.2. Responsive backgrounds + reduced-data** `[L / S / blocked by 4.56.1]`
Подключить `<picture>` с медиа-условиями для мобайла (отдельные узкие версии картинок) и `@media (prefers-reduced-data: reduce)` фоллбек на градиенты. Чтобы тяжёлые фоны не жрали трафик / батарею.

**4.56.3. Динамические эффекты (опционально)** `[L / M / todo]`
Идея: time-of-day (день / вечер / ночь по реальному времени), сезонность (зима / лето), погода. Расширяет ассет-бюджет ×2-4. Скорее «когда-нибудь», чем «next sprint».

#### Подводные камни

- **Mobile-first:** ты играешь с iPhone. Большие BG-картинки = трафик + батарея + RAM. Решение в 4.56.2 (WebP + responsive + `prefers-reduced-data`).
- **Контраст текста:** Pico-серый текст на пёстром фоне пропадает. Article-overlay `rgba(0,0,0,0.4-0.85) + backdrop-filter: blur` решает.
- **HTMX-swaps:** POST на `#status-bar` — body class не дёргается, фон стабилен, всё ок.
- **«Локации в web»:** сейчас web-UI «локация-агностичен» — статистика + действия независимо от `state.loc`. `state.loc` фактически всегда `home` в web-сценарии (или то что было перед закрытием CLI). Если хочешь чтобы фон менялся ПРИ переходе в Gym / Adventure — нужно ещё ввести «локации» в web (есть в task **4.48** как часть expand'а, либо отдельный sub-task для loc-switcher в UI). Сейчас можно начать с общего фона (один на всех) — это уже эстетика.

#### Связь с другими задачами

- **4.42 Locations с уникальной механикой** — там идея давать локациям не только визуал, но и геймплейные особенности (например, в Tavern регенерация быстрее). Если планируется 4.42 — фон станет естественной частью оттуда.
- **4.48 Web Interface** — текущая зонтичная. Сейчас web показывает всё на одной странице. Per-location переключение нужно сначала сделать тут.

#### Что НЕ делать

- **Django** — не нужен, не даст ничего полезного. FastAPI + Starlette закрывают static-serving.
- **Three.js / Canvas / WebGL** — другой жанр игры, преждевременно для текущей.
- **Parallax / heavy animations** — преждевременная оптимизация эстетики; сначала статика.

#### Effort и приоритет

- **Код**: S (1 час максимум для базового слоя).
- **Ассеты**: M-L в зависимости от качества (часы итерации с AI-генерацией → дни-недели если рисовать с дизайнером).
- **Total**: M если использовать AI-генерацию, L при ручном дизайне.

**Приоритет M** — не критично для игры, но даёт большой UX-уплифт когда web становится primary интерфейсом (после 4.48). Имеет смысл браться после стабилизации основной web-функциональности.

---

### 4.57. Equipment characteristic `'energy_regen'` (V2 для 4.21) `[L / M / todo (M → L 21.05.2026; blocked by 4.21)]`

После задачи 4.21 (Speed split) Equipment не влияет на скорость regen — `energy_regen_skill` берёт бонус только из Gym + CharLevel. Эта задача добавляет поддержку Equipment-бонуса для regen через новый тип характеристики предметов.

**Что нужно сделать:**

1. **`drop.py:Drop_Item.characteristic_type`** — сейчас сэмплит 4 типа (stamina / energy_max / speed_skill / luck). Добавить 5-й: `'energy_regen'`. С равной вероятностью все 5 (или подкорректировать веса).

2. **`equipment_bonus.py`** — новая функция `equipment_energy_regen_bonus(state)` — суммирует bonus всех надетых предметов с `characteristic='energy_regen'`.

3. **`bonus.py:energy_regen_interval`** — добавить `equipment_energy_regen_bonus(state)` в сумму:
   ```python
   total = (state.gym.energy_regen_skill 
            + equipment_energy_regen_bonus(state)
            + state.char_level.skill_energy_regen)
   ```

4. **Web dashboard equipment bonuses display** — добавить отображение energy_regen бонуса от экипировки (рядом с stamina / energy_max / speed / luck).

5. **CLI char_info equipment display** — то же.

6. **Tests** — drop type sampling включает `'energy_regen'`, equipment_energy_regen_bonus работает, energy_regen_interval учитывает equipment.

**Зависимость:** blocked by 4.21 (нужен `energy_regen_skill` сначала).

**Backwards-compat:** существующие предметы с другими characteristic-типами не трогаем. Новые типы появляются только в новых drop'ах после релиза.

**Эффект:** игрок может найти предмет с `'energy_regen'` бонусом, надеть его → regen ускоряется. Симметрично с тем, как сейчас работает Speed bonus на длительность активностей.

**Effort:** M — нужно тронуть drop.py, equipment_bonus.py, bonus.py, web/main.py, CLI display, тесты.

---

### 4.58. Active buffs system (state + display + tick + integration) `[L / M / todo (M → L 21.05.2026 — текущий дизайн игры не подразумевает active skills; нужно решить нужны ли; pre-requisite для 4.7.2)]`

**⚠️ Design discussion (21.05.2026):** Текущая механика игры — **cozy passive system**: все skills (Gym + char_level + equipment) — пассивные multipliers, начисляются автоматически. **Active skills с коротким cooldown** (например +50% Speed на 30 мин, cooldown 4 часа) — **противоречат cozy nature**: cooldown management = work, не fun; iPhone-unfriendly (нужны notifications); ломает async-flow «открыл когда удобно».

**Решение по дизайну active skills:**

1. **Когда добавлять — только long-cooldown (23+ часа).** На коротких cooldown'ах появляется давление «не забыть активировать» → cozy ломается. На длинных (daily / weekly) воспринимается как «daily reward», не как ability management.
2. **Бонус должен быть нужен прямо сейчас.** Active skill даёт не abstract multiplier, а конкретное действие в текущей ситуации (восполнить ресурс, разблокировать что-то, спасти streak). Игрок принимает решение «сейчас или подождать».
3. **Триггер через achievement.** Active skills открываются за достижение через Triumphs (4.62), а не доступны с начала игры. Это feels как награда, не как obligation.

**Идея active skill (для 4.62 / Triumphs intergration):**

- **🔥 Streak Saver** — «Продолжить дневной streak». Если игрок пропустил **один** день (e.g. yesterday — 0 шагов или <10k для daily_bonus), активация скилла восстанавливает streak (заполняет вчера как «качественный»). Cooldown — **7 дней**.
- **Unlock:** триумф за 1,000,000 потраченных шагов (точное значение — на дизайн в 4.62).
- **Почему 7 дней:** достаточно длинный чтобы не использовать каждый «случайный» пропуск, достаточно короткий чтобы быть полезным real life (отпуск / болезнь / forgotten phone).
- **Применение:** один тап в CLI / web — confirm prompt «Восстановить streak за {yesterday_date}?» → daily_bonus сохраняется → log_event('streak_saved').

**Pre-requisite для 4.7.2** (бустеры в Shop) — там shop boosters это **item-based active mechanic** (купил → выпил когда нужно), что лучше cozy fit'ит чем skill-based active. Implementation infra (state.active_buffs / expire_old_buffs / tick) общая.

**Контекст:** в игре есть permanent скиллы (Gym), bonuses от equipment, daily_bonus (за 10k+ шагов в день). НЕ хватает: **временных эффектов** — «Speed Boost на 30 минут», «×2 деньги на 2 часа», и т.д. Это база для бустеров из Shop (4.7.2) и потенциально других фич (achievements rewards, story events, и т.д.).

**Что нужно сделать:**

1. **`state.py`:**
   - Новый dataclass `Buff(type: str, value: float, end_ts: float)` или просто `dict[str, Any]`.
   - Поле `state.active_buffs: list[Buff] = field(default_factory=list)`.
   - Round-trip в save (CSV / JSON / Sheets через flat-key serialization).

2. **`bonus.py` — helpers:**
   - `get_active_buff(state, buff_type: str) -> Optional[Buff]` — возвращает активный buff заданного типа (если есть и не expired).
   - `expire_old_buffs(state) -> list[Buff]` — удаляет expired buffs, возвращает список удалённых (для логирования / уведомлений).
   - `apply_buff_multiplier(base, state, buff_type) -> float` — применяет multiplier от active buff к base value (для использования в skill calculations).

3. **Tick / expiration:**
   - `expire_old_buffs(state)` вызывается в `game.py` main loop tick (рядом с `auto_collect_pending_drop` и `energy_time_charge`).
   - Web — в `_dashboard_context()` (рядом с `work_check_done`).
   - Опционально: print «Buff expired: Speed Boost» при transition.

4. **Integration с existing systems** (где buff применяется):
   - **Speed Boost** → в `skill_bonus.speed_skill_equipment_and_level_bonus()` — добавить buff multiplier к total.
   - **Lucky Charm** → в `drop.current_luck()` — добавить временный luck bonus.
   - **Money Fever** → в `bonus.apply_earnings_boost()` или новый wrapper — ×2 к salary.
   - **XP Surge** → в `_effective_xp()` в `level.py` — multiplier к inspiration-bonus.

5. **Display:**
   - CLI `status_bar` — отдельная строка `🧪 Active buffs:` с list of active с countdown timer'ами.
   - Web — секция `<section id="buffs">` в `_status_fragment.html` (collapsed details).

6. **Tests:**
   - `Buff` round-trip.
   - `get_active_buff` — returns active / None for expired.
   - `expire_old_buffs` — removes expired, leaves active.
   - Integration: Speed Boost ускоряет активности; Lucky Charm повышает current_luck; Money Fever удваивает salary.
   - Edge: пустой active_buffs, дублирующие buffs (один тип несколько раз), buff с истёкшим end_ts.

**Зависимости:** не блокируется ничем. Сам блокирует 4.7.2 (бустеры Shop).

**Effort:** **M** — изолированный модуль, но интеграция в 3-4 разные точки calculation pipeline'а.

---

### 4.59. Кузница / Blacksmith (зонтичная — Repair + Crafting + Gems) `[M / L / partial — всё закрыто КРОМЕ 4.59.3 Gems (deferred low-priority): 4.59.0 infra + 4.59.1 Repair + 4.59.2 Crafting (0.2.4o) + 4.60 навыки/gate (0.2.6a) + 4.48.11 web (0.2.6c) + 4.59.4 таймеры CLI+web (0.2.6e)]`

**Объединяет 4.26 (Repair Skill) + 4.38 (Crafting / Forging) + Gems system** в одну новую локацию. Концептуально это «обработка предметов» — естественная RPG-локация blacksmith из классических игр (Skyrim, D&D, Diablo). Симметрично с 4.49 / 4.50 — зонтичная с поэтапной реализацией.

**Дизайн (14.05.2026, обсуждение):**

| Решение | Выбор |
|---|---|
| Локация | **Новая отдельная** `forge_location` в `locations.py`. Garage остаётся garage'м. |
| Иконка локации | 🔨 (молот — тематически blacksmith) |
| Resources | Стандартные: шаги + энергия + деньги. Никаких новых ресурсов в V1 (gems — отдельная подзадача 4.59.3). |
| Skill count | **TBD** — обсудим в процессе. Возможные skill'ы экономии: шаги / золото / энергия в Кузнице (3 skill'а). Реализуем по частям. |
| UI | CLI первым, web — потом (по pattern 4.49 → 4.48.9). Меню Кузницы — 5 пунктов (3 для gems как stub'ы «В разработке»). |
| Версия | TBD при реализации каждой подзадачи. |

#### UI меню «🔨 Кузница» (для всех подзадач)

```
--- 🔨 Кузница 🔨 ---
Steps 🏃: N, Energy 🔋: M, Money 💰: K $

В кузнице можно:
    1. Отремонтировать предмет
    2. Улучшить Grade предмета
    3. Сделать дырку в предмете для камня (В разработке)
    4. Вставить камень в предмет (В разработке)
    5. Объединить камни (В разработке)
    0. Назад
```

Пункты 3-5 показывают «В разработке» до реализации 4.59.3 (gems).

#### Подзадачи

##### 4.59.0. Локация Forge: infra + меню `[M / S / done in 0.2.4m (14.05.2026)]`

- Новый `forge_location` в `locations.py` (аналогично `bank_location`).
- Иконка `🔨` в `icon_loc(state)`.
- Пункт меню в `game.py:location_selection` (например `9. 🔨 Кузница`).
- Каркас меню — 5 пунктов (3 как stub'ы «В разработке»).
- Новый модуль `forge.py` с `forge_menu(state)`.
- Skill регистрация в Gym menu — **отложена** до решения по skill count (TBD).

**Тесты:** новая локация резолвится, меню рендерится, stub-пункты не падают.

##### 4.59.1. Repair: восстановление quality `[M / M / done in 0.2.4n (14.05.2026)]`

**Объединяет старую задачу 4.26 (Repair Skill).** Восстанавливает `quality` предмета через траты шаги + золото + энергия.

**Cost формула (1 percentage point ремонта):**
```
1% quality = 1,000 шагов + 100 $ + 10 энергии
```

**Балансовая мотивация (зафиксировано 14.05.2026):** cost намеренно **дорогой для low-grade предметов** (C / B-grade) — игроку **выгоднее заменить** их дропом из Adventure, чем ремонтировать. Repair imeет смысл в основном для **S / S+ предметов**, которые редкие и дорого получить заново. **Никакого scale by grade в V1 не делаем** — пусть низкие grades экономически невыгодны для repair, это естественный gating механизм без дополнительной сложности кода.

**UX flow:**
1. Игрок выбирает в меню Кузницы `1. Отремонтировать предмет`.
2. Видит список **всех** equipment-предметов (надетые + в инвентаре), отсортированных по `100 - quality` desc (самые повреждённые сверху).
3. Выбирает предмет → видит preview:
   ```
   Helmet a-grade (quality: 67.5 / 100, repair cap: +32%)
   На полное восстановление нужно: 32,000 шагов + 3,200 $ + 320 энергии.
   Можешь восстановить: до 32% (хватает ресурсов на 32%).
   ```
4. Вводит сколько процентов восстановить (1..max_по_ресурсам).
5. Списываются ресурсы пропорционально, `quality += chosen_percent`.

**Ограничения:**
- `max_quality = 100` (нельзя превысить).
- Если `quality == 100` — пункт меню в списке disabled / hidden.
- Расчёт `max_по_ресурсам = min(100 - current_quality, steps/1000, money/100, energy/10)`.
- Применимо ко **всем** equipment-предметам (надетые + в инвентаре) — игрок может выбрать любой.

**Архитектура:**
- Pure helper `forge.repair_cost(percent_to_repair) -> (steps, money, energy)`.
- Pure helper `forge.max_repair_percent(state, item) -> int` — min(100-quality, ресурсы//cost).
- Mutation `forge.repair_item(state, item_ref, percent)` — `try_spend` + `item['quality'][0] += percent` + `recalc_item_prices` (через существующий `Wear_Equipped_Items.recalc_item_prices`).
- Log_event `item_repaired` — payload: `item_type, grade, from_quality, to_quality, cost_steps, cost_money, cost_energy`.

**Skill экономии (опциональные, TBD при реализации):**
- 3 потенциальных skill'а — `forge_steps_saving`, `forge_money_saving`, `forge_energy_saving`. Аналогично money_saving / energy_optimization pattern (линейный -1%/level, clamp min=1).
- Эти же skill'ы будут применяться и к Crafting (4.59.2), и к Gem combining (4.59.3) — universal Forge resource savings.
- Решение по skill — после реализации базовой repair-механики. Сейчас MVP без skill'ов.

##### 4.59.2. Crafting: upgrade Grade (2 → 1) `[M / M / done in 0.2.4o (14.05.2026)]`

**Объединяет старую задачу 4.38 (Crafting / Forging).** Из двух **идентичных** предметов одного grade → один предмет следующего grade.

**Recipe (Variant A — строгая идентичность):**

Два source-предмета должны иметь:
- Тот же `item_type` (ring / necklace / helmet / shoes / t-shirt).
- Тот же `characteristic` (luck / stamina / speed_skill / energy_max).
- Тот же `grade` (c-grade / b-grade / a-grade / s-grade — не s+grade т.к. cap).

**Результат:**
- `grade` нового = next grade (c→b, b→a, a→s, s→s+).
- `bonus` = автоматически `Drop_Item.item_bonus_value(new_grade)` (т.е. c→1, b→2, a→3, s→4, s+→5).
- `quality` нового = `(quality_1 + quality_2) / 2` (среднее арифметическое).
- `price` пересчитан через `Drop_Item.item_price(new_grade, new_quality)`.
- `item_type` и `characteristic` наследуются (одинаковые у source).

**Cap:** s+grade → нельзя улучшить (уже max). UI блокирует.

**Success rate:** **100%** в V1 — не наказываем игрока. Failure mechanic (potential loss / partial refund / "осколки") — отложено в V2 если понадобится баланс.

**UX flow (зафиксировано 14.05.2026):**

1. Игрок выбирает `2. Улучшить Grade предмета` в меню Кузницы.

2. **Автоматическое сканирование** equipment + inventory — находим все группы `(item_type, characteristic, grade)` где count ≥ 2. Показываем список:
   ```
   --- 🔨 Улучшение предметов ---
   Доступно для улучшения:
   
   1. Ring b-grade luck (3 шт.) → Ring a-grade luck (+3)
      Cost: 2,000 шагов + 200 $ + 20 энергии
   
   2. Helmet b-grade stamina (5 шт.) → Helmet a-grade stamina (+3)
      Cost: 2,000 шагов + 200 $ + 20 энергии
   
   0. Назад
   ```

3. Игрок выбирает группу → переход к **выбору конкретных 2 предметов**:
   ```
   --- Выбери 2 предмета для крафта ---
   Cost: 2,000 шагов + 200 $ + 20 энергии (хватает: ✓)
   
   #  Quality  Sell price  Status
   1   95       190 $       🟢 finger_01 (надет)
   2   80       160 $       🟢 finger_02 (надет)
   3   60       120 $       инвентарь
   4   45        90 $       инвентарь
   5   30        60 $       инвентарь
   
   Введи 2 номера через запятую (например: 4,5)
   0. Назад
   > 
   ```
   - **Status колонка** показывает где предмет (надет / инвентарь). Если надет — указан слот (finger_01 / head / etc.) для ясности.
   - **Sell price** учитывает **`trader` skill** (4.28) — цена с применённым +%/level бонусом. Это даёт игроку контекст «сколько денег я мог бы получить если бы продал вместо крафта».
   - **Quality** оригинальное (не округлённое).

4. После выбора (например `4,5`) — preview:
   ```
   Ты выбрал:
   - #4 Helmet b-grade stamina (qual 45, inventory)
   - #5 Helmet b-grade stamina (qual 30, inventory)
   
   Результат: Helmet a-grade stamina +3
     quality = (45 + 30) / 2 = 37.5
     price ≈ 56 $ (с учётом trader skill)
   
   Cost: 2,000 шагов + 200 $ + 20 энергии
   
   ⚠️ Внимание: 0 из 2 предметов сейчас надеты.
   
   Подтвердить улучшение? Введи 'yes' для подтверждения:
   > 
   ```
   
   **Если выбраны equipped предметы — explicit warning:**
   ```
   ⚠️ ВНИМАНИЕ: 2 предмета сейчас надеты:
      - #1 finger_01 (Ring b-grade luck, qual 95)
      - #2 finger_02 (Ring b-grade luck, qual 80)
   
   После крафта оба слота (finger_01, finger_02) останутся пустыми
   — ты потеряешь бонус от обоих колец.
   
   Подтвердить улучшение? Введи 'yes' для подтверждения:
   > 
   ```
   
   **Mixed case (1 equipped + 1 inventory):**
   ```
   ⚠️ ВНИМАНИЕ: 1 предмет сейчас надет:
      - #1 head (Helmet b-grade stamina, qual 95)
   
   После крафта слот head останется пустым — ты потеряешь бонус.
   
   Подтвердить улучшение? Введи 'yes' для подтверждения:
   > 
   ```

5. **Explicit confirmation:** игрок должен ввести **`yes`** или `y` целиком (не просто Enter). Это защита от случайного `y` нажатия. Любой другой ввод → отмена операции.

6. После подтверждения:
   - `try_spend(state, steps, energy, money)` — атомарное списание ресурсов.
   - Snyatii equipped предметов (если есть) — `state.equipment.<slot> = None`.
   - Удаление source items из `state.inventory`.
   - Создание нового item (grade+1, quality avg, bonus from item_bonus_value, price from item_price).
   - Кладётся в `state.inventory` (НЕ auto-equip — игрок сам решает).
   - Log_event `item_crafted` — payload: `item_type, characteristic, from_grade, to_grade, qual_1, qual_2, new_quality, new_price, was_equipped: bool`.

**Тонкости:**
- **Inventory full check:** 2 in → 1 out → net inventory -1, всегда безопасно (никогда не overflow).
- **Equipped indicator visible на каждом этапе** — игрок не должен случайно крафтить надетые.
- **Sell price показан** для контекста — игрок может решить продать вместо крафта если price > value of upgrade.
- **Текстовое `yes` подтверждение** — защита от случайного `y` (особенно важно при autocomplete / muscle memory).

**Архитектура:**
- Pure helper `forge.find_craftable_pairs(state) -> list[dict]` — группирует, возвращает groups with count ≥ 2.
- Pure helper `forge.craft_item(state, group_key) -> dict` — выбирает 2 worst, удаляет, создаёт new, append в inventory. Mutation.
- Log_event `item_crafted` — payload: `item_type, characteristic, from_grade, to_grade, qual_1, qual_2, new_quality, new_price`.

**Cost (зафиксирован 14.05.2026):** линейный по grade tier — `cost = tier × (1000 шагов, 100 $, 10 эн)`, где tier(C)=1, tier(B)=2, tier(A)=3, tier(S)=4.

| Source grade → Result | Cost (шаги / $ / эн) |
|---|---|
| C → B | 1,000 / 100 / 10 |
| B → A | 2,000 / 200 / 20 |
| A → S | 3,000 / 300 / 30 |
| S → S+ | 4,000 / 400 / 40 |

**Расчёт «полного крафта» (от 16 C до 1 S+):**

| Стадия | Кол-во крафтов | Cost per craft | Subtotal |
|---|---|---|---|
| C → B | 8 | 1k/100/10 | 8,000 / 800 / 80 |
| B → A | 4 | 2k/200/20 | 8,000 / 800 / 80 |
| A → S | 2 | 3k/300/30 | 6,000 / 600 / 60 |
| S → S+ | 1 | 4k/400/40 | 4,000 / 400 / 40 |
| **Total** |   |   | **26,000 / $2,600 / 260** |

Это ~1 walk_30k worth of steps + значимые деньги/энергия. Плюс нужно иметь 16 идентичных C-grade items — это сам по себе grind через Adventure. **Баланс хороший** — крафт S+ это осмысленная цель, не free upgrade.

**Архитектура cost:**
- Helper `forge.crafting_cost(source_grade: str) -> tuple[int, int, int]` — pure, возвращает `(steps, money, energy)`.
- Использует константу `GRADE_TIER = {'c-grade': 1, 'b-grade': 2, 'a-grade': 3, 's-grade': 4, 's+grade': 5}` (s+grade нужен для cap-check).
- Тратится через `actions.try_spend(state, steps, energy, money)` перед merge.
- Skill'ы экономии (forge_*_saving — TBD) будут единообразно применяться через `apply_*` обёртки, симметрично с money_saving / energy_optimization pattern.

##### 4.59.3. Gems system `[L / L / todo (deferred — large sub-feature, blocked by 4.59.0)]`

**⚠️ Большая sub-фича, deferred с низким приоритетом.** Концепция inspired by Diablo 2 — камни как редкий ресурс, вставляются в предметы через сокеты для постоянного bonus'а.

**Дизайн (черновик):**

**Drop механика:**
- Gems — редкий drop из Adventure. **Не каждое приключение** — низкий probability (TBD, например 1-5%).
- Какие adventures дают gems — TBD. Возможные варианты:
  - Только walk_20k+ (high-tier).
  - Связано с luck — высокий luck открывает шанс gem.
  - Только в weekend (4.45 Weekend Quests).
  - Только из multi-day expeditions (4.46 Story Mode Phase 4 — Карпаты / Говерла).

**Grade камней (3 уровня):**
- 💎 **Small Gem** — базовый, выпадает из adventure.
- 💎💎 **Medium Gem** — создаётся combining (3 small → 1 medium).
- 💎💎💎 **Large Gem** — создаётся combining (3 medium → 1 large).

**Типы бонуса (3 вида):**
- 🔋 Energy gem — +N max energy при вставке.
- 🏃 Stamina gem — +N% к шагам при вставке.
- ⚡ Speed gem — +N% к скорости активностей при вставке.

(Можно расширить — luck, regen, money — но V1 ограничен 3 типами.)

**Combining (3→1):**
- 3 одинаковых gem'а (один type + один grade) → 1 gem уровнем выше того же type.
- 100% success rate.
- Cost — TBD (шаги/энергия/деньги через Forge resource savings skills).
- Cap = Large gem.

**Sockets механика:**
- Новое поле `item['sockets']: list[Optional[gem]]` — список сокетов с opt-gem'ом.
- Изначально предметы без сокетов (`sockets = []`).
- В Кузнице операция «Сделать дырку» — добавляет пустой socket к предмету. Cost — TBD (шаги/энергия/деньги, дорого).
- Cap по сокетам: максимум 3 на предмет? TBD.
- Операция «Вставить камень» — переносит gem из инвентаря в пустой socket.
- Извлечение gem'а из socket'а — TBD (обратимо или нет?).

**Integration с bonus calculations:**
- При надевании предмета с gem'ами — gem'ы добавляют bonus к equipment_*_bonus helpers.
- Например: ring с small energy gem → +1 energy_max в `equipment_energy_max_bonus`.

**Связи с другими задачами:**
- **4.45 Weekend Quests** — gems как rare reward за weekend Adventures.
- **4.46 Story Mode (Phase 3-4 — Карпаты / Говерла)** — gems как гарантированная награда за multi-day expeditions.
- **4.7.5 Косметика** — концептуально близка, но gems = mechanical, косметика = visual.
- **1.6 Items as dataclass** — желательно сделать ДО gems (поле `sockets`, `gems` лучше как typed dataclass поля).

**Подзадачи (когда возьмёмся):**
- 4.59.3.0 — Drop из Adventure (state поле `state.inventory_gems: list[Gem]`).
- 4.59.3.1 — Combining 3→1 UI.
- 4.59.3.2 — Sockets infra (`item['sockets']`) + UI «Сделать дырку».
- 4.59.3.3 — Insertion / extraction UI.
- 4.59.3.4 — Integration в equipment_*_bonus calculations.

**Effort всей gems sub-feature:** L (новая система с UI, state, bonus integration).

**Сложность баланса:** gems должны быть **очень редкими** (по запросу пользователя). На luck=0 — drop rate ≤ 1% за adventure. Combining требует 9 small → 1 large (3×3). На полный комплект экипировки с large gems нужно много grinding.

**TODO при реализации (open question):** подобрать конкретный drop rate gems из Adventure. Текущая оценка ≤ 1% при luck=0 — но это эвристика. Нужны **Monte-Carlo проходы** аналогично 4.29-replacement (compute_grade_probabilities) для тонкой настройки баланса: чтобы за 1 неделю игры собрать ~3-5 small gems (для combine в 1 medium), за месяц — 1 large gem. Учитывать влияние luck (повышает chance), weekend / multi-day expedition multipliers (4.45 / 4.46) — там drop rate выше. Это **критическое** balance decision — при правильной редкости gems становятся «event», при неправильной — либо мусор (слишком часто), либо недостижимы (слишком редко).

#### Effort всей зонтичной 4.59

**L** — три большие подзадачи (Repair M, Crafting M, Gems L) + infra (S). Реализация поэтапная, каждая подзадача — отдельный коммит. Без gems можно закрыть как M-effort (только repair + crafting + infra).

#### Архитектурные размышления

**Принципы реализации (для всех подзадач):**

1. **Pure helpers + thin UI.** По pattern Bank (4.49) и Shop (4.7) — бизнес-логика в `forge.py` pure-функциях, UI loop в `forge_menu(state)`. Это даёт легкую тестируемость и web-зеркало (когда дойдём до 4.48.X).

2. **Log_event для всех мутаций.** Каждая операция (repair / craft / combine / insert) — отдельный event_type. Это даёт history.jsonl track всех Forge-действий.

3. **Reuse existing helpers.**
   - `actions.try_spend` для списания шаги+энергия+деньги.
   - `Drop_Item.item_bonus_value` / `Drop_Item.item_price` для пересчёта при crafting.
   - `Wear_Equipped_Items.recalc_item_prices` после repair.
   - `bonus.inventory_full` check (хотя для crafting net negative, не нужно).

4. **Web mirror — отдельная задача (4.48.X).** Сейчас CLI-only. Когда CLI стабилизируется — добавим web версию по pattern 4.48.9 (Bank).

5. **Skills вынесем в конце.** Сначала MVP без skill'ов экономии. Потом, когда поймём как baseline баланс работает, добавим 3 skill'а (steps/money/energy saving) которые единообразно применяются ко всем операциям Forge.

#### Risks / Открытые вопросы

1. ~~**Repair баланс.** 1k шагов / 1% — это много для C-grade.~~ **Решено 14.05.2026:** оставляем как есть. Это намеренный gating — игроку выгоднее **заменить** low-grade предметы дропом, чем ремонтировать. Repair имеет смысл только для S/S+ (дорогие, редкие).

2. ~~**Crafting cost.** В V1 нет cost.~~ **Решено 14.05.2026:** линейный по grade tier — `tier × (1000 шагов / 100 $ / 10 эн)`. C→B 1k/100/10, B→A 2k/200/20, A→S 3k/300/30, S→S+ 4k/400/40. См. таблицу выше в 4.59.2. Полный крафт C→S+ ≈ 26k шагов / $2,600 / 260 эн + 16 идентичных C-grade items.

3. ~~**Crafting equipment auto-unequip.**~~ **Решено 14.05.2026:** auto-unequip с warning + explicit `yes` confirmation. Status equipped/inventory виден на каждом этапе UI. Полная UX-механика в 4.59.2 (см. UX flow).

4. ~~**Choice какие 2 из N.**~~ **Решено 14.05.2026:** **manual selection** (игрок сам выбирает 2 из всех кандидатов). Показывается quality + sell price (с учётом trader skill 4.28) для каждого. См. UX flow в 4.59.2.

5. ~~**Skills как они work**.~~ **Решено 14.05.2026:** в V1 **без skill'ов** — MVP базовой механики Forge без экономии. Skill'ы экономии (3 раздельных по pattern energy_optimization_*) — вынесены в **отдельную задачу 4.60** с low priority. Реализуем по мере необходимости после оценки баланса.

6. **Gem rarity tuning** ⚠ **TODO на момент реализации 4.59.3.** Drop rate gems из Adventure — нужно подобрать через Monte-Carlo проходы (аналогично 4.29-replacement / `compute_grade_probabilities`). Целевая «редкость»: ~3-5 small gems за неделю, ~1 large за месяц. Учитывать luck multiplier + weekend / multi-day expedition boost. **Критическое balance decision** — при правильной редкости gems становятся «event», при неправильной — мусор или недостижимы.

##### 4.59.4. Forge: таймеры на Repair + Crafting + навык ускорения (зонтичная) `[H / M / done (28.05.2026, 0.2.6e — 4.59.4.1 CLI+ядро 0.2.6d + 4.59.4.2 web 0.2.6e)]`

**Контекст.** Сейчас (4.59.1 / 4.59.2 / 4.48.11) Repair и Crafting — **мгновенные** (try_spend → результат сразу). Это выбивается из основной game-loop механики 2Walks, где значимые действия занимают время (Work / Gym / Adventure — таймерные сессии, финализируются на тике). Forge станет таймерным по тому же паттерну.

**Финализированный дизайн (28.05.2026, AskUserQuestion):**

| Решение | Выбор |
|---|---|
| Таймер Repair | **1 час на 1% quality.** Ремонт +35% → 35 ч. (намеренный тайм-синк; с `forge_speed` сжимается, игрок чинит порциями) |
| Таймер Crafting | **По грейду источника:** 2×C→B = 1ч · 2×B→A = 4ч · 2×A→S = 8ч · 2×S→S+ = 12ч. (S+ нельзя крафтить — строка «S+ 24ч» из черновика отброшена) |
| Навык `forge_speed` | **Один** новый Gym-навык, ускоряет И Repair, И Crafting. Линейный **−1%/lvl**, СВОЙ хелпер `apply_forge_speed(seconds, state) = max(60, int(seconds × (1 − forge_speed/100)))` (clamp 60 сек — никогда не мгновенно). НЕ через `speed_skill_equipment_and_level_bonus` (Speed остаётся для Work/Gym/Adventure). |
| **Предмет во время работы** | **Уходит в кузницу** (capture-into-session): на старте предмет(ы) убираются из инвентаря/экипировки в `state.forge_session.payload` (снапшот, round-trip). Пока идёт работа — недоступны (их нет в инвентаре → нельзя продать/надеть/скрафтить, никаких guard'ов в mutation-сайтах). На финише возвращаются в инвентарь. Robust: переживает save/load (identity dict'а не нужна), нет orphan-результатов, **попутно нет overflow** (на старте место освобождается, на финише возвращается ≤ столько же: repair 1→1, craft 2→1). Надетый предмет на ремонт снимается (теряет бонус на время). |
| Одна операция за раз | Да — одна `ForgeSession`, новая блокируется пока идёт текущая (как Work locked to vacancy). |
| Отмена | **Нет** (ресурсы списаны на старте, как Work — no refund). |
| Финиш | Результат → в инвентарь (надетый после ремонта НЕ авто-возвращается в слот — игрок переодевает). |

**Session model:**
```python
@dataclass
class ForgeSession:
    active: bool = False
    op_type: Optional[str] = None     # 'repair' | 'craft'
    end_ts: Optional[float] = None    # float (НЕ datetime — грабли 5.6.1)
    timestamp: Optional[float] = None
    payload: dict = field(default_factory=dict)
    # repair: {'item': <снапшот>, 'percent': int} (результат = quality + percent×forge_repair_multiplier)
    # craft:  {'sources': [<снапшот>, <снапшот>], 'result': {grade/quality/bonus/price}}
```

###### 4.59.4.1. CLI + общее ядро `[H / M / done (28.05.2026, 0.2.6d)]`

**✅ Реализовано (28.05.2026, 0.2.6d).** `state.ForgeSession` (op_type/`end_ts: float`/payload, round-trip flat-key `forge_session`) + навык `forge_speed` (gym 23→24, gate расширен). `bonus.apply_forge_speed` (−1%/lvl, clamp 60с). `forge.repair_duration` (1ч/1%) / `craft_duration` (C/B/A/S=1/4/8/12ч). `start_repair_session` / `start_craft_session` (списание + **capture предмета в сессию** + таймер); `forge_check_done` финализатор (save-first atomic + STALE-rollback; `log_event` на финише → Restorer/Investor там же); `repair_item`/`craft_item` остались instant-apply (финализатор + interim web). CLI `forge_menu` блокирует новую операцию при active + показывает таймер (`_print_active_forge_session`); `_repair_preview_and_apply`/`_craft_preview_and_confirm` зовут `start_*`. Хук в `game.py` main loop. **Тесты:** +21. 1410 passed, mypy 0 issues.

Общая инфраструктура (нужна и CLI, и web) + CLI UI.
1. `state.py` — `ForgeSession` dataclass + round-trip (flat-key `forge_session`, {} для legacy); навык `forge_speed: int = 0` в `GymSkills` + round-trip.
2. `bonus.py` — `apply_forge_speed(seconds, state) -> int` (линейный −1%/lvl, clamp 60).
3. `forge.py` — хелперы длительности `repair_duration(percent, state)` / `craft_duration(source_grade, state)` (база×3600 сек, через `apply_forge_speed`); `start_repair_session(state, item, percent)` / `start_craft_session(state, a, b)` — try_spend ресурсов СРАЗУ + capture предмет(ы) в сессию + `end_ts = now + duration`; текущие `repair_item`/`craft_item` остаются как «применить результат» (зовёт финализатор + interim-web). `forge_check_done(state)` — финализатор save-first atomic (rollback на STALE, как `work_check_done`): по таймеру применяет результат (repair — quality boost через `forge_repair_multiplier`; craft — новый item), `log_event('item_repaired'/'item_crafted')` (Restorer/Investor триумфы учтутся на финише, не старте), возвращает предмет(ы) в инвентарь, чистит сессию.
4. `gym.py` (`skill_options` + `_SKILL_DESCRIPTIONS`) + web `_GYM_SKILL_DISPLAY` — +1 навык `forge_speed` (gym 23→24; gym shared CLI/web — правится здесь).
5. CLI `forge.py` UI — `forge_menu` показывает активную сессию + countdown (как gym_menu при active training) и блокирует новую операцию; `_do_repair`/`_do_craft` зовут `start_*`. Хук `forge_check_done` в `game.py` main loop (между `skill_training_check_done` и `status_bar`).
6. **Тесты:** round-trip ForgeSession; duration helpers + forge_speed clamp; start (списание + capture); finalizer (apply on time / save-first rollback / Restorer log на финише); CLI UI (active session render + block).

###### 4.59.4.2. Web `[H / S / done (28.05.2026, 0.2.6e)]`

**✅ Реализовано (28.05.2026, 0.2.6e).** `forge_check_done` в `_dashboard_context` (save-first сам). Endpoints `/web|api/forge/repair` + `/web/forge/craft` → `start_*` (вместо instant). `_build_forge_view` при active → `active`/`active_session` (формы скрыты, рендерит «Идёт» + countdown). Forge-сессия в «⏱ Активные сессии» + `modal-forge-session` (переиспользует JS-тики 4.48.10) + timer-context (`forge_start_ts`/`forge_end_ts`/`forge_progress`). `_validate_and_apply_repair/craft` pre-чек «занята». Web lock-check синхронизирован (+`forge_speed`). **Тесты:** +3 новых + 4 обновлены (instant→timed). 1413 passed, mypy 0 issues.

UI-надстройка (ядро уже готово). До этой задачи web-endpoints продолжают звать instant `repair_item`/`craft_item` (web остаётся мгновенным — no breakage).
1. `_dashboard_context` — добавить `forge_check_done(state)` (рядом с work/skill финализаторами) + persist при transition.
2. `_build_forge_view` — показывать активную forge-сессию (op_type / предмет / countdown) + блокировать формы repair/craft пока active.
3. Web-endpoints `/web|api/forge/repair` + `/web/forge/craft` — переключить на `start_*` (вместо instant apply).
4. Forge-сессия в «⏱ Активные сессии» + session-modal (4.48.10) — детали (Прошло/Осталось/Длительность/op-специфика).
5. **Тесты:** endpoint стартует сессию (не применяет сразу); active session в view блокирует новую; финализатор в dashboard_context.

**Зависимость:** Restorer (4.62.1.11) / Investor (4.62.1.12) — `log_event` на финише (текущий payload не меняется). gym count 23→24 — обновить доку (`docs/game_console.md`, CLAUDE.md) при 4.59.4.1.

---

### 4.60. Forge resource saving skills + gate разблокировки `[L / S / done (28.05.2026, 0.2.6a)]`

**✅ Реализовано (28.05.2026, 0.2.6a) — скоуп уточнён vs первоначального плана:**
- 3 навыка вместо «3 экономии»: `forge_steps_saving` (−1%/lvl шаги), `forge_money_saving` (−1%/lvl золото), **`forge_repair_quality`** (множитель ×(1+lvl/100) к восстановленному quality за ремонт — на 10 lvl 1% ремонта даёт +1.1%).
- **Energy-навык НЕ вводим** (решение 28.05.2026) — энергия в forge-операциях без скидки. `forge_energy_saving` из первоначального плана отменён.
- Экономия применяется к **Repair И Crafting** (gem-combining — когда/если будет 4.59.3).
- **Gate разблокировки локации:** Кузница заблокирована, пока любой из 3 навыков не прокачан до ≥1 (симметрично Банку с `banking_interest_rate`). `locations.forge_location` печатает 🔒-сообщение и `return` без открытия меню.
- **Restorer (4.62.1.11) учитывает дробный буст без округления** → движок triumphs перестал int-кастить `count_delta` (`register_event` + `_replay_events_into_counters`); count хранится float, tier-сравнение/дисплей через `_read_current_value` остаётся int. `Investor.count_delta` обёрнут `int()`.
- Формула экономии: `max(0, int(round(cost × (1 − min(skill,100)/100))))` для шагов (clamp 0, не min=1 как у energy_optimization — ремонт МОЖЕТ быть бесплатным при skill=100); money — `round(..., 2)` float.
- Файлы: `state.py` (+3 поля round-trip), `bonus.py` (3 helper'а), `forge.py` (`repair_cost_effective` / `crafting_cost_effective` + `repair_item` множитель + `max_repair_percent` учёт скидок), `locations.py` (gate), `gym.py` (skill_options 21-23 + `_SKILL_DESCRIPTIONS`), `web/main.py` (`_GYM_SKILL_DISPLAY` 3 entries 🔨).
- **Тесты:** +21 (bonus helpers / effective cost / quality boost / savings / max_repair_percent / unlock gate / Restorer float-precision; обновлены gym-count 20→23 + state legacy keys 67→70). 1383 passed, mypy 0 issues.

---

**Исходный план (для истории — частично изменён при реализации):**

**Низкоприоритетный follow-up для 4.59.** В MVP Кузницы (4.59.0 / 4.59.1 / 4.59.2) — операции Repair и Crafting используют фиксированные cost'ы без skill'ов экономии. Эта задача добавляет 3 раздельных skill'а в pattern существующих `energy_optimization_*` / `move_optimization_*`.

**Решение реализовывать после MVP** — нужно сначала увидеть как baseline баланс Forge играется, потом подобрать формулу skill'ов чтобы не сломать экономику.

**Новые скиллы:**

- `forge_steps_saving` — `-1%/level` к **шагам** во всех Forge операциях (repair / crafting / gem combining / gem sockets).
- `forge_money_saving` — `-1%/level` к **золоту** во всех Forge операциях.
- `forge_energy_saving` — `-1%/level` к **энергии** во всех Forge операциях.

Все три по pattern `energy_optimization_*` (4.22):
- Линейная формула: `max(1, int(base × (1 − skill/100)))`.
- Clamp `min=1` (никогда не бесплатно).
- Match с existing reduction-skills (move_optimization / money_saving / energy_optimization).

**Реализация:**

1. **`state.GymSkills`** — 3 новых поля `forge_steps_saving / forge_money_saving / forge_energy_saving: int = 0` + round-trip.
2. **`bonus.py`** — 3 helper'а `apply_forge_steps_saving / apply_forge_money_saving / apply_forge_energy_saving(value, state) -> int`. Структурно идентичны `apply_energy_optimization_*`.
3. **`forge.py`** (из 4.59) — обернуть все cost-расчёты:
   - Repair: `repair_cost(percent)` → `(apply_forge_steps_saving(steps), apply_forge_money_saving(money), apply_forge_energy_saving(energy))`.
   - Crafting: то же на `crafting_cost(source_grade)`.
   - Gem combining (если 4.59.3 реализован): то же.
4. **Gym menu** — добавить 3 skill'а в `_SKILL_DESCRIPTIONS` + `gym_menu skill_options`. Position TBD (логично рядом с другими reduction skills — после `energy_optimization_*`).
5. **Web `_GYM_SKILL_DISPLAY`** — 3 entries с иконками 🔨🏃 / 🔨💰 / 🔨⚡ (или другие).

**Тесты:** sanity / linear / clamp min=1 / integration с Forge cost calculations. Аналогично test_bonus.py для energy_optimization_*.

**Effort:** **S** — паттерн знакомый, повторение existing pattern. Скоуп: 3 поля в state + 3 helper'а + 3 entries в Gym + tests.

**Зависимость:** blocked by 4.59.0 + 4.59.1 + 4.59.2 (нужны базовые Forge cost-расчёты которые потом обёртываются helper'ами). 4.59.3 (Gems) — не обязательное условие, можно подключить позже.

---

### 4.61. Поломка предметов: реальный эффект quality на gameplay `[L / M / done MVP (20.05.2026, 0.2.4x)]`

**Реализован MVP (20.05.2026, 0.2.4x) — binary cliff вместо ранее обсуждавшихся вариантов A-E:**
- **Quality > 0** → полный bonus (как раньше). **Quality == 0** → 0 bonus, предмет «сломан».
- Wear formula без изменений (100k шагов = -1% quality, neatness_in_using_things замедляет).
- Auto-unequip НЕ делается — broken остаётся в слоте, игрок решает.
- Migration: respect current quality (без free reset).
- Crafted items: avg(qualities) (4.59.2 без изменений).
- Visual feedback: status_bar warning при equipped < 20% quality (broken красный, low amber); «🔨 СЛОМАН» marker в Equipment menu/web с «+0» bonus.
- 19 новых тестов. 991 passed total, mypy 0 issues.

Решение MVP было «максимально упростить логику» (вместо обсуждавшихся ранее A/B/D/E variants). Tiered partial bonus вынесен в follow-up 4.61.1.

---

### 4.61 (ОРИГИНАЛЬНЫЙ ANALYSIS, для истории — оставлен ниже)

**Идея.** Сейчас quality предмета — почти косметика: визуальный индикатор + цена при продаже. На бонус характеристик и работоспособность экипировки quality **не влияет вообще**. Это значит, что Repair (4.59.1) экономически имеет смысл только если игрок планирует продавать предметы — для активной игры нет давления ремонтировать. Добавить «настоящую» механику поломки чтобы:

1. Дать смысл существующему скиллу `neatness_in_using_things` (сейчас он замедляет деградацию, которая ни на что не влияет).
2. Создать экономический pressure на Repair / Crafting в Кузнице.
3. Добавить новую механику игрового напряжения «следить за состоянием экипировки».

**Анализ текущего состояния (14.05.2026, что обнаружено при review 4.59):**

**Triggers износа** (списывается СРАЗУ при старте активности, не на завершении):
- `gym.py:298` — после `start_skill_training()`, передаёт `apply_move_optimization_gym(steps)`.
- `work.py:113` + `web/main.py:187` — после `check_requirements`, передаёт `hours × steps_per_hour` (**без** move_optimization!).
- `adventure.py:228` — после `_enter_adventure`, передаёт `adv_steps` (с move_optimization применённой в `Adventure.__init__`).
- `web/main.py:464` — Gym training через web (с оптимизацией).

**Формула износа** (`inventory.py:299-323`, класс `Wear_Equipped_Items`):
```
max_durability = 10_000_000  (константа)
neatness_factor = 1 - state.gym.neatness_in_using_things / 100
adjusted_steps = steps × neatness_factor

для каждого занятого слота equipment (7 слотов):
    item_durability = max_durability × (current_quality / 100)
    item_durability -= adjusted_steps
    if item_durability < 0: item_durability = 0   # clamp
    new_quality = (item_durability / max_durability) × 100
```

**Калибровка:** при `neatness = 0` каждые **100,000 шагов активности = −1% quality**. Полный износ 100→0% = **10М шагов активности**. На `neatness = 50` урон делится пополам; на `neatness = 100` экипировка не теряет quality вообще.

**Что quality реально влияет на (сейчас):**

| Влияет | НЕ влияет |
|---|---|
| `item['price']` после каждой активности (через `recalc_item_prices`) | `equipment_bonus`, `equipment_stamina_bonus`, `equipment_energy_max_bonus`, `equipment_speed_skill_bonus`, `equipment_luck_bonus` — все эти функции в `equipment_bonus.py` берут `item['bonus'][0]` НАПРЯМУЮ, **без чтения quality** |
| Sort key в `forge.repair_candidates` | Любые игровые расчёты (drop chance, energy regen, и т.д.) |
| Display: Inventory / Equipment / Forge menu | Auto-unequip / поломка / штраф — **отсутствует как класс** |

**Главный вывод анализа:** на `quality = 0` предмет **НЕ ломается, НЕ исчезает, НЕ снимается со слота** и **продолжает давать ПОЛНЫЙ бонус** к статам как новый. Сломанный `s+grade stamina-helmet` (qual=0, price=0) даёт те же `+5 stamina` что и новый. То есть никакой «поломки» в игре сейчас не существует.

**Варианты реализации поломки (для будущего обсуждения):**

| Вариант | Описание | Pros | Cons |
|---|---|---|---|
| **A — Linear penalty** | Бонус = `base_bonus × (quality / 100)`. На qual=0 → 0 эффективного бонуса. | Простая формула, плавная кривая | Серьёзно меняет баланс: игрок постоянно теряет бонус, нужно реремонтировать. |
| **B — Threshold cliff** | Бонус 100% пока `quality > threshold` (например 25), потом резко 0% / 50%. | Более прощающий — поломка только когда совсем плохо | Резкий перепад, игрок может «застрять» с broken-предметом неожиданно. |
| **C — Auto-unequip at 0** | Предмет работает на 100% до qual=0, потом **автоматически снимается** в инвентарь (или пропадает). | Чёткий event, ясный trigger | Сложно: что если инвентарь полон? Disrupt active session? |
| **D — Tiered penalty** | 100-75% → бонус 100%, 75-50% → 90%, 50-25% → 75%, 25-0% → 50%. | Компромисс A+B | Магические числа, нужно балансировать таблицу |
| **E — Smooth + soft floor** | `bonus × max(0.5, quality/100)` — даже сломанный даёт минимум 50% | Никогда не «бесполезный», но penalty виден | Может быть слишком мягко (broken = всё ещё OK) |

**Связи с другими задачами:**
- **4.59.1 Repair** — становится осмысленным: ремонт не «для перепродажи», а «для функциональности». Resource pressure растёт.
- **4.59.2 Crafting** — новый crafted предмет начинает с avg quality, что при variant A может быть болезненно (получил a-grade с qual 37 → 37% эффективности). Возможно нужен «полировка» (≈ Repair after Craft) или Crafting сразу даёт qual 100.
- **`neatness_in_using_things`** — наконец становится критически важным skill'ом.
- **1.6 Items as dataclass** — желательно сделать ДО этой задачи (рассчёт effective_bonus(item) cleaner на typed Item, чем на legacy dict).

**Открытые вопросы (для дизайн-сессии):**

1. Какой из вариантов A-E? **Не решено.**
2. Грэйс-период / migration: старые сейвы с qual=50 предметами — сразу теряют 50% бонуса (variant A) или есть grace? **Не решено.**
3. Adventure session-in-progress: если предмет «сломался» во время приключения, что происходит с финальной наградой? (износ списывается на старте — может стать sub-zero к концу). **Не решено.**
4. Visual feedback: warning в status_bar когда любой слот opasно низкий? **Не решено.**
5. Crafted предметы: avg quality (текущая логика) vs auto-100 quality после Crafting? **Не решено.**

**Эффорт:** **M** — формула в `equipment_bonus.py` + thread через все callers + миграция баланса (Stamina-калибровка может сдвинуться). Не тривиальная задача, нужна осторожная балансировка и тесты на economy regression.

**Зависимость:** **blocked by 4.59.1 Repair** (уже done в 0.2.4n — игрок должен иметь способ ремонтировать ДО введения поломки). Желательно после **1.6 Items as dataclass**.

---

#### 4.61.1. Tiered partial bonus для quality (post-MVP) `[L / S / cancelled (26.05.2026)]`

**Отменено (26.05.2026)** по решению пользователя. Binary cliff из 4.61 MVP (quality > 0 → полный bonus, quality == 0 → broken) остаётся как финальный дизайн — tiered градация (75/50%) не вводится. Тело ниже сохранено для traceability на случай, если решение пересмотрят.

**Контекст (исторический).** 4.61 MVP (0.2.4x) ввёл **binary cliff**: quality > 0 → полный bonus, quality == 0 → 0 bonus. Изначально предполагалось собрать данные о feel binary cliff после bake-test'а 4.61, потом ввести tiered penalty.

**Предлагаемая шкала (зафиксировано в дизайн-сессии 20.05.2026):**

| Quality | Бонус (% от full) | Психология |
|---|---|---|
| 75-100% | 100% | «Новый / в хорошем состоянии» — никакого штрафа |
| 25-75% | 75% | «Подношен» — заметный, но не критичный штраф |
| 0-25% (>0) | 50% | «Сильно повреждён» — игрок видит motivation к ремонту |
| 0% | 0% (broken) | «Сломан» (как MVP сейчас) |

**Implementation:** заменить `if _is_broken(item): continue` в 5 функциях `equipment_bonus.py` на `effective_bonus(item, base)` helper:

```python
def _quality_multiplier(item) -> float:
    qual_list = item.get('quality')
    if not qual_list:
        return 1.0  # legacy без quality = full bonus
    q = qual_list[0]
    if q == 0:
        return 0.0
    if q < 25:
        return 0.5
    if q < 75:
        return 0.75
    return 1.0

def effective_bonus(item, base_bonus) -> int:
    return round(base_bonus * _quality_multiplier(item))
```

Display: «🔨 СЛОМАН» marker остаётся для quality=0; для tier'ов 25/75 — мягче маркер («📉 Подношен 75%», «📉 Повреждён 50%»). Status_bar warning остаётся для < 20%, но добавится counter «изношено: N» для items в 25-75% диапазоне.

**Зависимость:** **blocked by 4.61 MVP done (✓)**. Также bake-test 4.61 (1-2 недели) — посмотреть реакцию игрока на binary cliff.

**Тесты:** symmetric к 4.61 — для каждого tier проверить multiplier × bonus. Edge cases: 24.99% (50%), 25% (75%), 74.99% (75%), 75% (100%).

**Effort:** **S** (~1-2 часа) — изменения локализованы в `equipment_bonus.py` + display tweaks. Pure-helper changes, тесты адаптируются легко.

---

### 4.62. Triumphs / Достижения (зонтичная — объединяет 4.4 + 4.44) `[H / L+ / partial — core done (0.2.5j..0.2.6): Phase 1 foundation + Phase 2 catalog 5 категорий (40 triumph'ов) + Phase 3 meta (seals/titles/pinned/claim) + Phase 5 web. Остаток: Phase 2 extended catalog (4.62.1.7-14), Phase 4 bonuses (deferred), Phase 6 hidden (deferred)]`

**Объединяет 4.4 (базовый список) + 4.44 (расширенная система с бонусами + Goals)** в одну механику, концептуально вдохновлённую **Destiny 2 Triumphs**. Достижения = система-наградитель за milestones игрока с tiered структурой, категориями, score-метрикой, опциональными бонусами на части триумфов и pin/tracked-механикой (заменяет custom Goals из 4.44).

**Концепция (зафиксировано 15.05.2026):**

| Элемент Destiny 2 | Применение в 2Walks |
|---|---|
| **Tiered triumphs** | Один триумф = несколько ступеней (10/50/100/500/1000 приключений). Прогресс к next tier виден всегда. |
| **Categories** | Шаги / Adventures / Дропы / Gym / Work / Bank / Forge / Энергия / Уровень — каждая категория = группа триумфов |
| **Triumph Score** | Каждый unlock даёт N points. Total = «уровень коллекционера», простая статус-метрика |
| **Bonus только на части триумфов** | ~80% — trophy + score. ~20% — реальный gameplay-эффект (постоянный bonus.py или временный через 4.58 Active buffs). |
| **Seal / Title** | Полная категория unlock → титул в `state.title` (косметика, отображается в status_bar / web). Названия: «Marathoner» / «Treasure Hunter» / «Banker» / «Blacksmith» / etc. |
| **Pinned / Tracked** | Игрок может «закрепить» 1-3 триумфа для приоритетного показа (status_bar / меню Home). **Заменяет custom Goals из 4.44** — нет нужды в free-form input. |

**Что НЕ переносим из Destiny 2:**
- **Lore triumphs** — у нас нет lore-pages (может появиться вместе с 4.46 Story Mode).
- **PvP / Crucible** — у нас нет PvP.
- **Time-limited / seasonal** — отложено до 4.12 (Сезонные события).
- **Hidden / secret** — в MVP не делаем (added complexity, отложено в 4.62.5).

**Связь с другими задачами:**
- **4.6 History** (done) — `log_event` с 24 типами events = естественный hook source для триггеринга триумфов.
- **4.58 Active buffs** (todo) — нужна для временных bonus-эффектов на части триумфов. Блокирует 4.62.2 для **временных** бонусов, но не для постоянных. **Активные skills как rewards триумфов** — см. design discussion в 4.58 (21.05.2026): long-cooldown skills (23+ часа) которые открываются achievement'ами, дают «бонус нужный прямо сейчас» (не abstract multiplier). Пример: **Streak Saver** (cooldown 7 дней) разблокируется за 1,000,000 потраченных шагов, восстанавливает daily_bonus streak при пропуске одного дня.
- **4.31 Collector** (todo, обсудить) — natural fit для категории «Коллекции».
- **4.37 Pets** (todo) — natural fit для категории «Питомцы».
- **4.5 Daily / weekly quests** (todo) — overlap минимальный: quests = time-limited tasks, triumphs = permanent milestones. Не дублирует.

#### Visual design — progress bars (зафиксировано 22.05.2026)

**CLI display style:** Unicode **parallelograms** `▰` (U+25B0 BLACK PARALLELOGRAM) + `▱` (U+25B1 WHITE PARALLELOGRAM) — symbol set из Claude Code compacting mode. Distinct, modern, не industrial.

**Tier separators (`│`) видны в bar** для multi-tier triumphs — игрок сразу видит «осталось до next tier'а X».

Примеры:
```
Marathoner: ▰▰▰▰▱▱▱▱▱▱ 400k/1M (40%)            ← single-progress (within current tier)
Adventurer: ▰▰▰│▱▱│▱▱│▱▱│▱▱ 30/500 (Tier 1/5)   ← multi-tier с separators
Worker:     ▰▰▱▱▱▱▱▱▱▱ 25h/100h (25%)
```

**Применение:** CLI Triumph menu (полный список + detail view) + status_bar (pinned triumphs ≤ 3).

**Web:** при реализации web-секции Triumphs (4.62.x) — решить между HTML `<progress>` (consistency с Level progress bar) или тех же unicode символов (visual consistency с CLI). Решить отдельно при реализации web slice.

**Helper:** при implementation создать `triumphs._format_progress_bar(current, target, tier_thresholds=None, width=10)` — pure function в triumphs.py module.

#### Backfill existing progress (зафиксировано 22.05.2026)

**Игра имеет 6+ месяцев накопленного state** (state.steps.total_used ≈ 1.8M, char_level ≈ 10, заполненный inventory). При добавлении Triumphs system важно как обработать existing progress.

**Выбран Variant C — Hybrid (auto metrics + optional history backfill):**

1. **Metric-based триумфы** (Marathoner, Veteran, Athlete) — **auto-unlock сразу** при добавлении в catalog. Engine читает `state.steps.total_used` / `state.char_level.level` / `state.gym.*` на каждом `register_event` (любом event'е) и unlock'ает соответствующие tier'ы. Игрок при включении Triumphs **видит сразу Marathoner tier 3/4 (1M unlocked)**, Veteran tier 2/5 (level 10) и т.д.

2. **Event-based counters** (Adventurer total / Drops / Hard Worker hours / Forge repairs) — **по умолчанию start with 0**. Прошлая история не teryяется, но не auto-imported.

3. **Optional backfill prompt** (one-time на первом launch'е после adding triumph engine):
   ```
   ✨ Найдена существующая история (history.jsonl, N events).
   Backfill triumph event counters из истории? (Может занять ~30 сек)
   [Y Да] [N Позже] [S Не показывать снова]
   ```
   - **Y** → engine сканит `history.jsonl` + Sheets `history` (если доступен), accumulate'ит event counters retroactively.
   - **N** → counters остаются 0, prompt появится на следующем launch'е.
   - **S** → `state.triumphs_backfill_dismissed = True`, prompt больше не появляется.

4. **Manual sync** доступен в Triumph menu: «🔄 Sync from history» — игрок может trigger backfill вручную в любой момент (после dismiss / при добавлении новой category / etc).

**Implementation:**
- Engine (4.62.0.2) — auto metric check включён по умолчанию (любой `register_event` → recheck metrics).
- Engine (4.62.0.2) — helper `triumphs.backfill_from_history(state, history_jsonl_path=None) -> dict[id→int]` для event counter rebuild. Pure: читает file, аккумулирует counters в memory dict.
- Menu (4.62.0.3) — first-launch prompt + dismiss flag.
- **Новое state поле:** `state.triumphs_backfill_dismissed: bool = False` (runtime persisted — round-trip).

**Per-category override:** при реализации каждой 4.62.1.x категории можно решить, использует ли она backfill (default — да) или просто start fresh (некоторые triumphs возможно лучше начать с 0 — например «first S+» as milestone не имеет смысла backfill'ить).

#### Event hook architecture (зафиксировано 22.05.2026)

**Выбран Option 1: Auto hook в `history.log_event`.** После того как `log_event(type, **payload)` запишет event в `jsonl` + Sheets, она вызывает `triumphs.register_event(game.state, type, **payload)`. **Все 15-20 existing call sites НЕ меняются** — log_event уже передаёт payload, engine получит всё необходимое.

```python
# history.py:log_event — модифицируется ОДИН раз
def log_event(event_type, **payload):
    _write_to_jsonl(event)
    _write_to_sheets_async(event)
    # NEW: auto-hook в triumphs engine
    from triumphs import register_event
    from characteristics import game
    if game.state:
        register_event(game.state, event_type, **payload)
```

**Engine `register_event` делает 2 вещи на каждом вызове:**
1. **Event-based триумфы** — инкрементирует counter для triumph'ов которые подписаны на этот event_type
2. **Metric-based триумфы** — пересчитывает все metric-based triumphs против current state (любой event = perfect moment recheck)

**Поддерживает оба типа:**
| Triumph | Тип | Источник |
|---|---|---|
| Marathoner (1M шагов) | metric | `state.steps.total_used` |
| Athlete (skill 30) | metric | `state.gym.<skill>` |
| Veteran (level 25) | metric | `state.char_level.level` |
| Adventurer (1000 walks) | event | Count `log_event('adventure_done')` |
| Treasure Hunter (10 S-grade) | event | Count `log_event('drop', grade='s-grade')` |
| Hard Worker (1000h) | mixed | Accumulate `log_event('work_done', hours=N)` |

**Альтернативы (отвергнуты):**
- Explicit calls в каждом модуле — duplication + easy забыть подключить новый event
- Metric-poll в `_dashboard_context` — работает только для metric-based, пропускает event-based + быстрые multi-event прогрессы

#### Подзадачи

**Структура (refactored 22.05.2026 — granular breakdown для incremental implementation):**

- **Phase 1 — Foundation:** 4.62.0.1 / 4.62.0.2 / 4.62.0.3 (state schema + engine + menu). Должны идти строго по порядку.
- **Phase 2 — Catalog categories** (по одной за раз, в любом порядке, балансируется локально): 4.62.1.1 … 4.62.1.14.
- **Phase 3 — Meta features:** 4.62.3 Seals + Titles, 4.62.4 Pinned/Tracked.
- **Phase 4 — Bonuses:** 4.62.2.1 постоянные, 4.62.2.2 active skill rewards (blocked by 4.58). **Идеи наград, обсуждённые с владельцем 05.12.2026 (деньги за ступень, подарки за общий счёт, предметы на выбор, постоянные бонусы, ремкомплекты, +1 к рюкзаку, симулятор) — `docs/triumph_rewards_ideas.md`; только обсуждение, решений по числам нет.**
- **Phase 5 — Web UI:** 4.62.7.
- **Phase 6 — Optional:** 4.62.5 Hidden / Secret.

---

### Phase 1 — Foundation

##### 4.62.0.1. State schema + persistence `[L / S / done (22.05.2026, 0.2.5j)]`

Добавляет triumph-related поля в `GameState` и обеспечивает round-trip через все persist layers. Catalog пустой — это просто schema.

**Реализовано (22.05.2026, 0.2.5j):**
- `state.triumphs: dict[str, dict]` — `id → {tier: int, unlocked_at: dict[tier→str-datetime], count: int}`. Default `{}`.
- `state.pinned_triumphs: list[str]` — IDs (≤3), cap enforced в pin operation (не в schema). Default `[]`.
- `state.title: Optional[str]` — selected title. Default `None`.
- `to_dict()` добавляет flat-keys 'triumphs' / 'pinned_triumphs' / 'title'.
- `from_dict()` парсит с defaults для legacy сейвов (`{} / [] / None`).
- `update_from_dict()` обновляет три поля in-place (для Load from Cloud flow).

**Тесты:** 10 новых в `tests/test_state.py` — defaults / round-trip / legacy compat / in-place update / round-trip через state.json (persistence layer). `test_default_state_to_dict_has_all_legacy_keys` обновлён. 1109 passed, mypy 0 issues.

**Следующий шаг:** 4.62.0.2 Engine (register_event + check_unlock + format_progress_bar + hook в log_event).

##### 4.62.0.2. Engine: register_event + check_unlock + helpers `[L / M / done (22.05.2026, 0.2.5k)]`

Новый модуль `triumphs.py` — pure logic без UI.

- `INTERESTING_EVENT_TYPES`-like константа (или dynamic из TRIUMPHS catalog).
- `register_event(state, event_type, **payload) -> list[dict]` — главный entry point. Вызывается из `history.log_event` после write. Делает 2 вещи: (1) event-based counter increment для всех триумфов с `event_hooks` matching event_type, (2) recheck metric-based триумфов (read `state.steps.total_used` / `state.char_level.level` / etc). Возвращает list of newly unlocked tiers (для notifications).
- `check_unlock(state, triumph_id, current_value) -> Optional[int]` — internal helper. Идемпотентный: повторный вызов с same value возвращает None если tier уже unlocked.
- `get_progress(state, triumph_id) -> dict` — `{current_tier, next_tier_threshold, current_value, progress_pct, is_capstone}`.
- `total_score(state) -> int` — sum points по unlocked tiers (POINTS_PER_TIER constant).
- `_format_progress_bar(current, target, tier_thresholds=None, width=10) -> str` — pure helper, parallelogram `▰▱` + tier separators `│`. См. visual design выше.
- `backfill_from_history(state, history_jsonl_path=None) -> dict[id, int]` — pure helper. Сканит `history.jsonl` + optionally Sheets `history`, аккумулирует event counters retroactively. Returns dict «triumph_id → backfilled_count» для UI feedback («backfill добавил +X к Adventurer / +Y к Hard Worker»). См. Backfill design block выше.
- Hook в `history.py:log_event` — добавить `triumphs.register_event(game.state, event_type, **payload)` после write. ~3 строки, единственное изменение в existing code.

**Pytest fixture:** triumphs.register_event no-op для tests (как уже сделано для history.log_event) — чтобы не загрязнять реальный state.

**Тесты:** event-based counter increment, idempotency (повторный event не двигает tier), metric-based recheck, multi-tier unlock (один event пересекает несколько tier'ов сразу), score calc, format_progress_bar (parallelograms + separators), backfill_from_history (parse jsonl + accumulate per event_type, idempotent при повторном вызове).

##### 4.62.0.3. Menu skeleton + display `[L / S / done (22.05.2026, 0.2.5l)]`

CLI shell для будущих категорий. Empty state когда catalog пустой.

- Новый пункт `🏆 Triumphs` в main menu (`game.py:COMMANDS`).
- Новый module `triumphs_menu.py` (или внутри triumphs.py — UI отдельно от engine, как `locations.py` vs `actions.py`).
- Display: list of categories (empty until catalog filled in 4.62.1.x). Каждая категория collapsible — see triumphs внутри.
- Progress bar отображается через `_format_progress_bar` helper.
- Status_bar — добавить секцию `🏆 Pinned:` (если есть pinned, иначе skip).
- Empty state message: «🏆 Triumphs появятся когда вы начнёте играть — следите за прогрессом тут».
- **First-launch backfill prompt** (см. Backfill design выше): при первом входе в Triumph menu (когда `state.triumphs == {}` и `state.triumphs_backfill_dismissed == False`) — prompt «✨ Найдена существующая история — backfill counters?» с опциями Y/N/S (Skip навсегда). На Y вызывается `triumphs.backfill_from_history(state)` + show feedback.
- **Manual sync** в menu: всегда доступная команда «🔄 Sync from history» для re-trigger backfill (например после adding new category).
- Web: skip пока (отдельная задача 4.62.7).

**Зависимость:** требует state поле `triumphs_backfill_dismissed: bool = False` — добавить либо в 4.62.0.1 (если ещё не закрыто) либо в этой задаче.

**Тесты:** menu opens, empty catalog не падает, navigation назад работает, prompt появляется при first-launch если history.jsonl существует, dismiss persists через flag, manual sync команда работает. Pin/unpin tested в 4.62.4.

---

### Phase 2 — Catalog categories (по одной за раз)

Каждая категория — независимая задача. Можно делать в любом порядке. **Recommended start order:** 4.62.1.1 Steps → 4.62.1.8 Level → 4.62.1.2 Adventures (от simplest metric к event-based).

##### 4.62.1.1. Steps triumphs (Marathoner) `[L / XS / done (22.05.2026, 0.2.5m)]`

**Категория `steps`. Metric-based** (`state.steps.total_used`).

- **Marathoner** — tiers `[100_000, 500_000, 1_000_000, 5_000_000, 10_000_000]` (5 tier'ов, обсуждено 22.05.2026 — лучший pacing чем initial 4-tier 10k/100k/1M/10M).
- Hook: metric-based (read on any register_event).
- **Tier rationale:** 100k = первый meaningful milestone (1-2 недели casual vs 10k за 1 день). 500k разбивает middle gap. 5M = late-game gate перед 10M capstone (старый 1M→10M 10x jump был too sparse).
- Capstone (10M): title «Marathoner».

**Реализовано:** 9 тестов в новом `tests/test_triumphs_catalog.py` (структура / metric / no-unlock / single + multi-tier unlock / capstone / score / progress в текущем tier'е / idempotency). У игрока с `total_used=1.8M` — мгновенно unlock'аются tiers 1+2+3 при первом register_event (score +30). Backfill не нужен (metric-based). 1161 passed, mypy 0 issues.

##### 4.62.1.1.1. Steps: Wayfarer (реально пройденные) `[L / S / done (27.05.2026, 0.2.6a)]`

User insight 27.05.2026: Marathoner считает **потраченные** шаги (`total_used`), а они раздуты бонусами (stamina/equipment/daily/level/inspiration добавляют в `can_use` → тратишь больше, чем реально нашагал). Нужен параллельный триумф за **реально пройденные** шаги — честная фитнес-метрика.

**Реализовано:**
- Новое поле `StepsState.total_walked: int` (round-trip flat-key `steps_total_walked`). Forward-only accumulator: `today_steps_to_yesterday_steps` на rollover'е делает `total_walked += yesterday` (показание завершившегося дня) — единственная точка, без двойного счёта.
- Триумф **Wayfarer** (`triumphs_data`), metric `state.steps.total_walked`, категория `steps`, тиры **как Marathoner** `[100k, 500k, 1M, 5M, 10M]` (по запросу).
- **Backfill: с нуля** — реально-пройденные исторически не трекались, восстановить неоткуда (steps_log = max-merge, не суммарный накопитель + прунится). `total_walked` стартует 0, растёт вперёд. Текущий current-day попадёт в счётчик на следующем rollover'е.
- **Категория steps → seal «Marathoner» теперь требует capstone обоих** (Marathoner + Wayfarer). Намеренно — «настоящий марафонец» = и потратил, и нашагал 10M.

**Файлы:** `state.py` (поле + round-trip), `functions.py` (accumulate на rollover), `triumphs_data.py` (Wayfarer). **Тесты:** 5 (TestWayfarer 4 + accumulation 1) + обновлён legacy-keys set. Каталог 47→48 триумфов. 1342 passed, mypy 0 issues.

##### 4.62.1.2. Adventures triumphs (Adventurer general) `[L / XS / done (22.05.2026, 0.2.5q)]`

**Категория `adventures`. Metric-based** через `state.adventure.counters` (Approach pivot 22.05.2026 — counters уже накапливаются с самого начала проекта в `Adventure.adventure_check_done`, event-based не нужен).

- **Adventurer** — `metric=lambda s: sum(s.adventure.counters.values())`. Tiers `[10, 50, 100, 500, 1000]`.
- Capstone: title «Adventurer» (отложено до 4.62.3 Seals).
- Auto-unlock через `init_metric_check` на старте — existing players мгновенно получают credit за 6+ месяцев игры.

##### 4.62.1.3. Adventures per-walk triumphs `[L / S / done (22.05.2026, 0.2.5q — закрыт вместе с 4.62.1.2)]`

**Категория `adventures`. Metric-based** через индивидуальные `state.adventure.counters.get('walk_X', 0)`.

- 7 триумфов с тематической прогрессией: **Stroller** (walk_easy) → **Hiker** (walk_normal) → **Trekker** (walk_hard) → **Roamer** (walk_15k) → **Voyager** (walk_20k) → **Explorer** (walk_25k) → **Conqueror** (walk_30k endgame).
- Tiers `[10, 50, 100, 500, 1000]` для всех 7 (унифицировано с Adventurer general — choice 22.05.2026 simplicity over realism). Capstone walk_30k=1000 прохождений = ~30M шагов = very-long-term endgame goal.
- Без event_filter — каждый metric читает свой `counters` key напрямую.

##### 4.62.1.4. Energy triumphs (total + split) `[L / M / done (22.05.2026, 0.2.5p)]`

**Категория `energy`. Mixed (event-based + accumulators).**

- **Total energy spent** — tiers `[10_000, 50_000, 200_000, 1_000_000]`. Capstone: **+5 max energy** или **+2 regen** (балансировать).
- **Energy per Adventure** / **per Training** / **per Work** — tiers `[5_000, 25_000, 100_000]`.
- **Tracking:** новые counters `state.energy_spent_total / state.energy_spent_adventure / state.energy_spent_training / state.energy_spent_work`. Hook в `actions.try_spend` (mutation) — increment counter. Persist через round-trip.
- *Balance TBD:* +5 max energy = ~8% от 65 — meaningful но не game-breaking. +2 regen = noticeable speed-up. Choose one (или вынести в bonus integration 4.62.2.1).

**Тесты:** counter increment в actions.try_spend, split correctness (energy за work не дает прогресс per-adventure triumph), persist.

##### 4.62.1.5. Work triumphs (general + per-vacancy) `[L / M / done (22.05.2026, 0.2.5t)]`

**Категория `work`. Event-based** через `work_done` payload (vacancy + hours). Engine `event_filter` (из 4.62.0.2) переиспользован — никаких изменений в engine.

Финальный дизайн (choice 22.05.2026):

- **Hard Worker** (aggregate) — event_hooks=['work_done'] без filter, `count_delta=lambda p: int(p.get('hours', 0))`. Tiers `[100, 500, 1000, 5000, 10000]`.
- **4 per-vacancy** — id = vacancy key, name по-русски (симметрично UI Work menu):
  - **Сторож** (watchman) / **Заводчанин** (factory) / **Курьер** (courier_foot) / **Экспедитор** (forwarder)
  - event_filter `lambda p: p.get('vacancy') == X`, тiers одинаковые `[100, 500, 1000, 5000, 10000]`.

**Rejected** (на момент 4.62.1.5): per-vacancy скейлинг tiers по difficulty (Forwarder 30 эн/ч vs Watchman 4 эн/ч) — отклонено, simplicity over realism (capstone 10k для всех = endgame goal); per-vacancy capstone bonuses → перенесено в 4.62.2.1 Bonus integration phase. 12 новых тестов в TestWorkTriumphs. Backfill работает автоматически из Sheets history (payload format стабилен с 0.2.4).

##### 4.62.1.5.1. Iron Worker — самая длинная одиночная смена `[L / XS / done (25.05.2026, 0.2.5w)]`

**Категория `work`. Metric-based** через новое поле `state.work.longest_shift_hours: int`. Unique в catalog'е — единственный triumph с **max-tracking semantic** (не sum/count, а maximum за всю историю).

- Tiers `[24, 72, 168, 336, 720]` — 1 сутки / 3 дня / 1 неделя / 2 недели / **1 месяц** (capstone = 720ч).
- Hook в `work.py:work_check_done` обновляет field ПЕРЕД log_event (чтобы register_event auto-hook сразу видел fresh value).
- One-shot backfill `characteristics._backfill_longest_shift_from_history` — scan local `history.jsonl` для `max(payload['hours'])` из work_done events. Запускается только если `longest_shift_hours == 0`. Cross-device limitation решится в 4.62.6.
- 7 новых тестов в TestIronWorker.

##### 4.62.1.6. Gym / Skill triumphs `[L / M / done (22.05.2026, 0.2.5s)]`

**Категория `gym`. Metric-based** через `state.gym.<field>` напрямую (без backfill, auto-unlock через `init_metric_check`).

Финальный дизайн (choice 22.05.2026 — пользователь предпочёл **simplicity** over more triumph types):

- **20 per-skill triumphs** — id = field name из `state.GymSkills` (stamina / energy_max_skill / speed_skill / luck_skill / etc.), name = title из `_GYM_SKILL_DISPLAY` (web/main.py — единый источник UI). Tiers `[10, 15, 20, 25, 30]` для всех 20 (tight pacing +5 levels per tier).
- **Skill Master** (aggregate) — `metric=lambda s: sum(getattr(s.gym, f) for f in _GYM_SKILL_FIELDS)`, tiers `[50, 100, 250, 500, 1000]`. Capstone 1000 = avg 50/skill = deep endgame goal.

**Rejected** (на момент 4.62.1.6, потенциально вернутся): Skill Diversity (все ≥ N) — отклонено, aggregate sum уже косвенно поощряет diversity; Athlete (max single skill) — отклонено как излишнее. Helper `_GYM_SKILL_FIELDS: tuple[str, ...]` в `triumphs_data.py` — единый источник правды для aggregate metric + тестов. Legacy fields `mechanics` / `it_technologies` из `GymSkills` исключены (не trainable). 14 новых тестов в TestGymTriumphs.

##### 4.62.1.7. Drops triumphs `[L / S / done (27.05.2026, 0.2.6)]`

**Категория `drops`. Event-based с payload filter.**

**Реализовано (27.05.2026)** — переработано по запросу в **cumulative-счётчики** (общий + по грейдам), вместо исходных milestone/Connoisseur/Lucky:
- **6 триумфов**, все tiers `[10, 50, 100, 250, 500, 1000]`: `collector` (Collector, общий) + `drops_c/_b/_a/_s/_s_plus` (per-grade).
- **Хук:** `event_hooks=['drop', 'drop_pending', 'drop_force_sold']` (три взаимоисключающих generation-события — момент дропа в приключении; `drop_auto_collected` / `drop_resolved_*` НЕ считаются — разрешение уже посчитанного pending). Per-grade — тот же хук + `event_filter: lambda p: p.get('grade')=='<grade>'`. Один дроп → Collector +1 и matching grade +1.
- **⚠️ Плоский payload:** фильтр читает `p.get('grade')` (НЕ nested `payload['item']['grade'][0]` из исходной формулировки — payload плоский, см. 4.6.2).
- **Seal `drops` = Treasure Hunter** 💎 (capstone всех 6 на 1000 → title «Treasure Hunter», endgame).
- Backfill из history (drop-события в payload) реконструирует счётчики автоматически; phantom-дропов на STALE нет (4.48.5.1.1).

**Файлы:** `triumphs_data.py` (6 triumphs + drops seal). **Тесты:** 7 (`TestDropTriumphs`). 1335 passed, mypy 0 issues.

##### 4.62.1.8. Level / progression triumphs `[L / XS / done (27.05.2026, 0.2.6)]`

**Категория `progression`. Metric-based** (`state.char_level.level`).

**Реализовано (27.05.2026):** триумф **Veteran** (`triumphs_data.TRIUMPHS['veteran']`), metric `state.char_level.level`, tiers `[5, 10, 15, 20, 25, 30]`. Seal **Veteran** ⭐ для категории `progression` (capstone L30) → title «Veteran».

**⚠️ Тиры с заделом на будущее (закрыто 0.2.7k):** на момент добавления level-кэп был 12, тиры 15-30 и seal были недостижимы; **4.64** расширила кэп до 30 — теперь достижимы. Тиры 5/10 для игрока на L10 анлокаются сразу (init_metric_check). Исходно задача предлагала `[5,10,25,50,100]` — пересмотрено на `[5,10,15,20,25,30]` по запросу (равный шаг 5, реалистичнее под будущий кэп 30).

**Файлы:** `triumphs_data.py` (Veteran triumph + progression seal). **Тесты:** 7 (`TestVeteran` в test_triumphs_catalog.py). 1328 passed, mypy 0 issues.

##### 4.62.1.9. Streak / consistency triumphs `[L / M / done (27.05.2026, 0.2.6a — обе метрики)]`

**Категория `streak`. Mixed (counter + streak tracker).** Оба триумфа done.

- ✅ **Daily streak record → триумф «On Fire»** (done 27.05.2026). Metric-based на новом `state.steps.daily_streak_record` — **макс стрик ПОДРЯД дней с 10k+ шагов** за всё время. `daily_bonus` (существующий) = текущий стрик; на rollover `record = max(record, daily_bonus)` (monotonic → tier не откатывается при обрыве). Тиры `[3, 7, 14, 21, 31]` (выбраны 27.05). **Freeze-item ready (4.36):** триумф downstream от `daily_bonus`; freeze правит только сброс `else: daily_bonus = 0` → рекорд/триумф учтут продление автоматически. Seed: rollover-max подхватывает текущий daily_bonus (у игрока сейчас 0 — ходит <10k). Без seal. **Файлы:** `state.py` (`daily_streak_record` + round-trip), `functions.py` (rollover-max), `triumphs_data.py` (On Fire). **Тесты:** 5 (TestOnFire 4 + accumulation 1). Каталог 50→51. 1357 passed, mypy 0 issues.
- ✅ **Total days played → триумф «Dedicated»** (done 27.05.2026). Metric-based на новом поле `state.days_played` (top-level GameState, round-trip). **Уникальные** дни с активностью (НЕ подряд). **Trigger:** `today_steps_to_yesterday_steps` (rollover) — `if yesterday >= 1: days_played += 1` (день имел ≥1 шаг; пустой день не считается; естественный дедуп раз-в-день). Тиры `[1, 7, 31, 184, 365]` (1 день / неделя / месяц / полгода / год — выбраны 27.05, вместо исходных `[7..3650]`). **Backfill с нуля** (история не трекалась). Без seal (streak-категория ещё получит consecutive-триумф). Capstone-бонус отложен в 4.62.2.1.

**Файлы (Total days played):** `state.py` (`days_played` + round-trip), `functions.py` (accumulate на rollover), `triumphs_data.py` (Dedicated). **Тесты:** 5 (TestDedicated 4 + accumulation 1) + legacy-keys. Каталог 49→50. 1352 passed, mypy 0 issues.

##### 4.62.1.10. Bank triumphs `[L / M / done (28.05.2026 — Capitalist 0.2.6g + Saver 0.2.6h)]`

**Категория `bank`. Оба metric-based на новых аккумуляторах в `BankState`. Без seal. Только депозиты (кредиты — отдельно потом). Каталог 53→55.**

**Статус:** ✅ **Capitalist** (0.2.6g) — `BankState.total_interest_earned` + `+=` в accrue_deposit + metric [100/500/1000/5000/10000]. ✅ **Saver** (0.2.6h) — `BankState.days_with_deposit` + `+1` на rollover (порог `DEPOSIT_DURATION_THRESHOLD=1000`) + metric [7/30/90/180/365]. Тесты: 18 (TestCapitalist 9 + TestSaver 9). Кредитный триумф («всего погашено») — отложенный потенциальный третий.

**Финализированный дизайн (28.05.2026, обсуждение):**

| Триумф | Метрика | Tiers | Реализация |
|---|---|---|---|
| **Capitalist** | заработанные проценты по вкладу (всего за всё время) | [100, 500, 1000, 5000, 10000] | новое поле `BankState.total_interest_earned: float = 0.0` (round-trip flat-key `bank_total_interest_earned`); `+= interest` в `bank.accrue_deposit` (там же где капитализация). Forward-only, **непрерывный** (растёт по мере капитализации, НЕ сбрасывается на снятии). metric = `int(state.bank.total_interest_earned)`. |
| **Saver** | дней подряд/всего с депозитом ≥ 1000 | [7, 30, 90, 180, 365] | новое поле `BankState.days_with_deposit: int = 0` (round-trip flat-key `bank_days_with_deposit`); `+= 1` на rollover в `functions.today_steps_to_yesterday_steps` (рядом с `days_played`/`daily_streak_record`) если `deposit_amount >= 1000`. metric = `state.bank.days_with_deposit`. |

**Решения:**
- **«В процессе, не при снятии»** — Capitalist копит в accrue (непрерывно). Достижение = «всего заработано», снятие не уменьшает.
- **Порог Saver = 1000** (константа). Намеренно простой: проверка в момент rollover → игрок может снять днём и вернуть до начала дня, засчитается (ок by design).
- **Ставка депозита = `banking_interest_rate`%/год** (1%/lvl). 30% = навык 30. 10000 @ 30% ≈ 3000/год.
- **Без seal** (как Money/Streak/Forge).
- **Backfill нет** — оба поля forward-only с 0 (исторические проценты/дни не трекались; как Wayfarer/Dedicated). Existing player начинает копить с этого момента.
- **Multi-day gap:** rollover засчитывает +1 за пропуск из N дней (consistency с Dedicated) — известное упрощение.
- Оба metric-based → unlock через `init_metric_check` + на следующем `register_event` (хуков/событий не нужно).

**Имена:** `Investor` занят (Money/gym-траты) → bank-проценты = **Capitalist**, длительность = **Saver**.

**Кредиты (отложено):** «всего погашено по кредитам» (accumulator на repay_loan/repay_all) — отдельный третий триумф, обсудим позже.

**Тесты:** TestBankTriumphs (catalog / accumulator в accrue / rollover-инкремент / tier-unlock / capstone). Категория bank перестаёт быть пустой.

##### 4.62.1.11. Forge triumphs `[L / S / done (28.05.2026 — Restorer 0.2.6a + Crafter 0.2.6f; First S+ отменён)]`

**Категория `forge`. Event-based.**

- ✅ **Restorer (Repair)** — done 28.05.2026. **Метрика пересмотрена** (обсуждение 28.05): не «число ремонтов», а **сумма восстановленного quality** (`count_delta = to_quality − from_quality`), т.к. клик зависит от ресурсов (можно чинить порциями). Tiers **[25, 50, 100, 500, 1000]** (1000 = 10 полных ремонтов 0→100). `event_hooks=['item_repaired']`. Один общий счётчик (per-type отклонён — тип предмета не ось сложности). `item_repaired` уже несёт from/to_quality → backfill автоматический. Capstone-бонус отложен в 4.62.2.1.
- ✅ **Crafter (Total items crafted)** — done 28.05.2026 (0.2.6f). Counter, hook `item_crafted`, `count_delta=+1` (крафт даёт 1 предмет). Tiers **[5, 10, 25, 50, 100]**. Backfill авто (item_crafted уже в history). **Без seal** у категории forge (решено 28.05.2026). Каталог 52→53. Тесты: 6 (`TestCrafter`).
- ❌ **First S+ item crafted** — **ОТМЕНЕНО (28.05.2026)**. Решили не делать: one-shot мало ценности + потенциальный нахлёст с 4.62.1.14 Collection «Max grade — first S+ owned» (любой источник). Если понадобится — там и учтём.

**Файлы (Restorer):** `triumphs_data.py`. **Тесты:** 6 (TestRestorer). Каталог 51→52, категория `forge` теперь не пустая. 1364 passed, mypy 0 issues.

##### 4.62.1.12. Money spent on Gym `[L / XS / done (27.05.2026, 0.2.6a)]`

**Категория `money`. Event-based accumulator.**

**Реализовано (27.05.2026):**
- **Investor** — total $ на gym skill training, tiers `[1_000, 10_000, 50_000, 250_000, 1_000_000]` (5 тиров; в задаче было 4 — добавлены 50k/250k для pacing'а).
- **Hook:** новый event НЕ понадобился — `skill_train_start` (`gym.py`) **уже** пишет `cost_money` в payload. `event_hooks=['skill_train_start']`, `count_delta=lambda p: p.get('cost_money', 0)`. `cost_money` = реально уплаченная сумма (после money_saving скидки). Backfill из history автоматический.
- **Один агрегатный триумф** (не per-skill — обсуждено 27.05.2026): per-skill дублировал бы 20 существующих gym-level триумфов + раздул бы seal. Игроку интересно «сколько всего вложил в прокачку».
- **Без seal** для категории `money` (может расшириться позже). Capstone-бонус «+5% money_saving» из задачи — отложен в 4.62.2.1 (как все capstone-бонусы).

**Файлы:** `triumphs_data.py` (Investor). **Тесты:** 5 (`TestInvestor`). Каталог 48→49 триумфов. 1347 passed, mypy 0 issues.

##### 4.62.1.13. Lifestyle triumphs (optional) `[L / S / rejected (29.05.2026 — time-of-day = время логирования, не ходьбы)]`

**ОТМЕНЕНО (29.05.2026).** Time-of-day триумфы (Early/Evening walker) семантически слабые: игра знает только **кумулятивное показание + время ВВОДА** (`steps_log.ts`), а не время физической ходьбы. «10k до полудня» технически = «залогировал ≥10k до полудня» → меряет дисциплину логирования, а не ходьбу (недосчёт при позднем вводе). Weekend Warrior был бы чистым (выходной = свойство даты), но в отрыве от Early/Evening категория `lifestyle` теряет смысл как «образ жизни». Решили не делать всю категорию. Если когда-нибудь включим iPhone-автосинк (4.13, отложен) — показания будут логироваться по интервалам, time-of-day станет честным, и можно вернуться.

**Исходный замысел (для истории):**
- **Early walker** — 10k+ шагов до noon в N дней.
- **Evening walker** — same для evening (18:00+).
- **Weekend warrior** — 50k+ шагов за выходные.
- Hook: `steps_log` time-of-day analysis.

##### 4.62.1.14. Collection triumphs `[L / M / done (29.05.2026, 0.2.6i)]`

**✅ Реализовано (29.05.2026, 0.2.6i) — дизайн переосмыслен 29.05.2026.** Категория 🎒 `collection` (была пустой) — **6 event-based триумфов**, `+1` в момент дропа (hook-подход; хуки `drop` / `drop_pending` / `drop_force_sold`, drop-only). Все tiers **[5, 10, 25, 50, 100]**, без seal, backfill из history авто.

| Триумф | Фильтр | Что считает |
|---|---|---|
| Ringbearer | `item_type == 'ring'` | колец выпало |
| Jeweler | `'necklace'` | ожерелий |
| Headhunter | `'helmet'` | шлемов |
| Tailor | `'t-shirt'` | футболок |
| Cobbler | `'shoes'` | обуви |
| Connoisseur | `quality >= 90` | дропов с качеством 90+ |

**Зеркально к Drops** (там per-grade, тут per-type). **per-grade НЕ дублируем** — он уже есть в категории drops (`drops_c/b/a/s/s_plus`); S+ milestone закрыт `drops_s_plus`. Источник — только дропы (payload уже несёт `item_type`/`quality`, новых полей/событий не добавляли). Каталог 55→61.

**Исходный замысел (переосмыслен):** Unique combos / Max quality / Max grade — отклонены в пользу per-type counts (per-grade живёт в Drops; Max grade S+ = `drops_s_plus`; Max quality → Connoisseur как счётчик 90+ дропов, а не max-ever). **Тесты:** 8 (`TestCollection`).

---

### Phase 3 — Meta features

##### 4.62.3. Seals + Titles (мета-триумфы) `[L / S / done (25.05.2026, 0.2.5v)]`

**Закрыл все capstones категории → получил Seal → можешь надеть Title** (косметика).

- `state.title: Optional[str]` — выбранный титул (из unlocked seals).
- `SEALS` catalog в `triumphs_data.py` — 5 seals для текущих категорий: Marathoner (steps), Indefatigable (energy), Globetrotter (adventures), Polymath (gym), Workaholic (work). Один seal per category, `name` + `icon`.
- Engine: `is_seal_unlocked`, `available_seals`, `available_titles`, `set_title`, `check_seal_unlocks` (idempotent через `state.triumphs['__seal__']['acknowledged']` marker).
- Auto-hook: `history.log_event` + `init_game_state` recheck'ают seals; newly unlocked entries попадают в `unclaimed_unlocks` с `kind='seal'` → status_bar banner показывает «Marathoner (Seal)» симметрично с triumph entries.
- CLI: `[s] 🏅 Seals & Titles` в Triumphs main menu → Seals view (текущий title + список 5 seals с UNLOCKED/LOCKED + действия Носить/Снять).
- Status_bar: новая строка `👑 <title>` над «Вы находитесь в локации» если `state.title` non-None.

**Schema extension:** `unclaimed_unlocks` entries получили поле `kind: 'triumph' | 'seal'` (default 'triumph'). Dedupe-key = `(triumph_id, tier, kind)`. `claim_triumph` получил kwarg `kind`.

15 новых тестов (12 engine + 3 для seal entries в claim queue).

##### 4.62.4. Pinned / Tracked + Claim mechanic `[L / S / done (25.05.2026, 0.2.5u — расширена claim queue)]`

**Заменяет custom Goals из 4.44.** Объединена с **Destiny-2 Claim mechanic** (изначально не была частью task'а, добавлено в обсуждении 25.05.2026).

**Pinned (как изначально планировалось):**
- `state.pinned_triumphs: list[str]` (cap = 3).
- Pin/Unpin toggle в Detail view через `[1]` (CLI на цифрах).
- Smart replace prompt при попытке pin 4-го: «У тебя уже 3 закреплено. Какой заменить?»
- Auto-unpin на capstone = НЕТ (capstone остаётся как trophy в pinned).
- Display: pinned section в начале menu + в status_bar (через `render_pinned_status_bar`).

**Claim mechanic (добавлено 25.05.2026):**
- `state.unclaimed_unlocks: list[dict]` — queue tier'ов которые unlocked но не acknowledged.
- Engine API в `triumphs.py`: `append_unclaimed` (dedupe), `get_unclaimed_for`, `claim_triumph`, `claim_all`, `backfill_unclaimed_from_existing`.
- Auto-hook в `history.log_event`: каждый unlock → push в queue.
- One-shot backfill в `init_game_state` для existing players — synth entries для уже-unlocked tier'ов в state.triumphs (option b).
- UI: `[c] ✓ Собрать (N)` в Detail view + `[a] ✓ Собрать все (N)` в Main menu.
- Visual markers: ✨ на triumph line / на category в Main menu / на pinned line.
- Status bar banner: «🎁 N закрыто: имя1, имя2, имя3 (и ещё X) — открой [t]».

**CLI 3-level navigation rewrite:** main menu → category view → detail view. До 4.62.4 было flat list всех triumph'ов без drill-down.

**Тесты:** 25 новых (17 engine + 8 UI). Pin/Unpin, cap=3 + smart replace, claim single/all, backfill_from_existing, round-trip unclaimed, status bar markers.

---

### Phase 4 — Bonus integration

##### 4.62.2.1. Постоянные bonuses на capstones `[L / M / deferred (25.05.2026 — отложено до balance design)]`

**На capstones категорий вешаем постоянные gameplay-эффекты.** Strategy — бонус только на максимальный tier категории.

**⏸️ Status (25.05.2026): отложено.** Infrastructure ready (5 категорий с capstones + Iron Worker), но пользователь хочет сначала придумать **balance design** прежде чем кодить. Сейчас triumph'ы дают только score points (cosmetic). Возобновить когда balance plan готов.

- Каждый capstone bonus — функция `bonus_<name>(state) -> int` в `triumphs.py`. Читает `state.triumphs[id]['tier']` и возвращает `+N` если capstone unlocked.
- Интегрируется в existing helper'ы (например `total_bonus_steps(state)` суммирует triumph-bonus alongside stamina/equipment/daily/level).
- Реализуется после того как 5+ категорий из 4.62.1.x ready (нечего bonus'ить без unlocked capstones).

**Примеры (для обсуждения при implementation — НЕ финализированы):**
- Marathoner капстоун (10M) → +5% к Stamina permanent
- Adventurer (1000) → +1 max inventory capacity
- Treasure Hunter (10 S-grade) → +1% to luck permanent
- Veteran Worker (1000h) → +5% к зарплате (stack с earnings_boost)
- Iron Worker (720h одиночная смена) → ??? (например +X% к salary при длинных сменах, или energy_regen bonus)

**Balance вопросы:**
- Bonus power уровень — должен быть meaningful но не game-breaking. +5% Stamina = заметно но не overpower'ит equipment.
- Stack semantics — bonus сверху earnings_boost / Stamina skill? Multiplicative или additive?
- Hard Worker bonus на ЗП vs earnings_boost — двойной выгоды нет? balance discussion.
- Iron Worker — реально redundant с Hard Worker если оба про ЗП. Нужен distinct bonus.

**Тесты (после implementation):** unlock триггерит bonus, бонус виден в status_bar / character info, save/load preserves.

##### 4.62.2.2. Active skill rewards `[L / M / todo (blocked by 4.58 Active buffs + 4-5 категорий)]`

**Через 4.58 Active buffs** — некоторые triumph capstones unlock'ают active skills. Long-cooldown (23+ часов), бонус нужный прямо сейчас (см. design discussion в 4.58).

**Примеры:**
- **🔥 Streak Saver** (cooldown 7 дней) — за 1M потраченных шагов. Восстанавливает daily_bonus streak.
- **🎁 Lucky Day** (cooldown 24h) — за 10 S-grade дропов. +50% Luck на следующее приключение.
- **💸 Premium Shift** (cooldown 24h) — за 1000 рабочих часов. +50% ЗП на следующую смену.

---

### Phase 5 — Web UI

##### 4.62.7. Web section для Triumphs `[L / M / done (25.05.2026, 0.2.5y)]`

Web parity с CLI. До 0.2.5y triumph'ы были visible ТОЛЬКО в CLI (команда `t`).

**Реализация:**
- 3 слоя UI: top banners (unclaimed + pinned) над Stats, title badge в Stats header (float-right), main section `<section id="triumphs">` после Gym с sub-collapsibles per category + Seals sub-collapsible + Backfill button.
- Pre-computed view: `web/main.py:_build_triumphs_view(state)` — nested dict с pinned_rows, unclaimed, categories (с triumph rows + pin/claim flags), seals, score/title.
- Progress bars: HTML5 `<progress>` (consistency с Level — а не unicode ▰▱ как CLI).
- 10 endpoints (5 web Form HTMX + 5 API JSON Pydantic): pin / claim (kind='triumph'|'seal') / claim_all / seal_toggle / backfill_sheets. STALE handling через `_persist_and_handle_stale`.
- Pin cap UX в web: disabled button + tooltip (smart-replace prompt только в CLI).
- 13 новых тестов в TestClient.

**Отложено в 1.3.6 web/main.py split:** при выделении web/routes/ + web/views/ — `web/routes/triumphs.py` + `web/views/triumphs.py`.

##### 4.62.7.1. Web UX polish: per-tier claim + section move `[L / XS / done (25.05.2026, 0.2.5z)]`

После live testing 0.2.5y user feedback: (1) `[✓ Собрать (N)]` clear'ил все N tier'ов одним batch — не давал emotional payoff per-tier; (2) Triumphs section была между Gym и Bank, занимала прайм-real-estate выше gameplay-блоков.

**Изменения:**
- **Per-tier claim**: новый engine `claim_one_tier(state, id, kind) -> Optional[dict]` — удаляет ONE oldest entry (sort `unlocked_ts ASC, tier ASC`). Web и CLI button label: `[✓ Собрать tier N (M ост.)]`. Старый `claim_triumph` остался batch для `[a] Собрать всё` в banner. Helper `next_unclaimed_tier(state, id, kind)` для UI label.
- **Section position**: Triumphs section перенесена в **самый конец** dashboard'а после Inventory. Pinned + Unclaimed banners остаются над Stats (priority UI). Gameplay-блоки (Работа/Приключение/Спортзал/Bank/Equipment/Inventory) теперь приоритетнее visible сверху.

**Тесты:** 8 новых в `tests/test_triumphs.py` (TestClaimOneTier 5 + TestNextUnclaimedTier 3) + updates: `test_dashboard_renders_triumphs_section_at_bottom` (was after_gym), `test_gym_skills_use_nested_details` (next after Gym теперь Bank), `test_web_claim_form_one_tier`, `test_api_claim_json_one_tier`.

##### 4.62.7.2 / 4.62.7.3. Category labels: tier counts → claimed counts `[L / XS / done (25.05.2026, 0.2.6)]`

После live testing 0.2.5z user feedback: «`🏃 Шаги · 1/1` misleading — Marathoner на Tier 3/5, а label показывает «всё done»». Эволюция в 2 шага:

- **4.62.7.2:** category sub-collapsible label сменён с `unlocked_count/total_triumphs` на **`unlocked_tiers/total_tiers`** (sum tiers по triumph'ам). `🏃 Шаги · 1/1` → `3/5`. Top header `N/5 категорий` → `X/Y tiers · 0/5 seals`.
- **4.62.7.3 (refinement):** второй user feedback — «логичнее показывать 0/5 пока не собрал, а потом 1/5..3/5 по мере claim'ов». Counter теперь = **claimed** tiers (= `current_tier - unclaimed_count` per triumph, summed). Marathoner с 3 unclaimed → `🏃 Шаги · 0/5 ✨`; после `claim_all` → `3/5`. Match с UX — number растёт по мере acknowledge через `[✓ Собрать tier N]` или `[✓ Собрать все]`.

**Изменения:**
- `web/main.py:_build_triumphs_view` — per-triumph `claimed_for_triumph = max(0, current_tier - unclaimed_count)` + top-level `total_tier_unlocks` / `total_tier_slots`.
- `web/templates/_status_fragment.html` — category label + top header использует tier counts.
- `triumphs_menu.py:_category_counts` — CLI symmetrично переключён на claimed semantic.

##### 4.62.4.1. Synth-backfill fix: persist after init + anti-loop flag `[H / S / done (25.05.2026, 0.2.6)]`

**Critical real-world incident 25.05.2026:** у Oleksii `state.triumphs` содержит 17 unlocked tier'ов (score 170 ✓), но `unclaimed_unlocks: []` → banner «🎁 N закрытых не собрано» никогда не появлялся.

**Root cause:** race в `init_game_state` ↔ `web/sync.try_reload_state`:
1. Server startup → `init_game_state` → `backfill_unclaimed_from_existing(s)` синтезирует 17 entries **в RAM**.
2. Первый GET / → `try_reload_state` → `game.state.update_from_dict(GameStateRepo().load())` — overrides RAM значением из Sheets (где queue ещё []).
3. Backfilled 17 entries silently потеряны на каждом restart'е.

**Fix (двойной):**
- **Persist after init backfill** в `characteristics.init_game_state` — если `synth_added > 0` → immediate `save_characteristic()` (silent-fail). Закрывает race до того как `try_reload_state` сможет override.
- **Anti-loop flag** `state.triumphs['__synth_done__']['done']` в `backfill_unclaimed_from_existing`. Backfill runs только если flag NOT set. Без него после user `claim_all` следующий restart re-populates queue (infinite loop, queue не очистить). С flag — true one-shot.
- Bonus: skip pseudo-entries (`__seal__`, `__synth_done__`) в synthesis.

**Cost:** +1 Sheets save на startup для existing players (only-once через flag). **Тесты:** 3 новых в `tests/test_triumphs.py::TestBackfillUnclaimedFromExisting` (flag set after run, skipped after claim_all, skip pseudo-entries).

##### 4.62.7.4. Score consistency: total_score → claimed tiers `[M / XS / done (26.05.2026, 0.2.6)]`

User feedback 26.05.2026: «`Score: 210 · 0/196 tiers` — score начисляется хотя триумфы не собраны». Root cause — рассинхрон семантики, появившийся в 4.62.7.3: лейблы категорий + `X/Y tiers` counter перевели на **claimed** tiers (`unlocked − unclaimed`), а `total_score` остался на **unlocked**. Очки капали на unlock, а должны на claim (Destiny-2 паттерн).

**Fix:** `triumphs.py:total_score` теперь считает claimed tiers той же формулой: `Σ max(0, tier − len(get_unclaimed_for(state, id))) × points_per`. Общий helper → фикс автоматически в CLI (status_bar / menu) и web (top header). Seals в score не входят (без изменений). После фикса у Oleksii (17→21 unlocked, 0 claimed) header показывает `Score: 0 · 0/196 tiers`; очки растут синхронно со счётчиком по мере claim'ов.

**Тесты:** `test_total_score_counts_only_claimed_tiers` (бывший `test_total_score_with_unlocked_tiers`) — unlock → score 0 → claim_all → score 30; воспроизводит реальный поток `register_event` → `append_unclaimed`.

##### 4.62.7.5. Web: крестик «скрыть на сегодня» (client-side) `[L / XS / superseded by 4.62.7.6 (27.05.2026)]`

⚠️ **Заменено серверным dismiss'ом (4.62.7.6).** Изначальная реализация была client-side (`localStorage.triumphsUnclaimedDismissed` + JS `applyTriumphsBannerDismiss`). На практике оказалась ненадёжной на **iPhone Safari**: ITP вычищает localStorage у сайтов без «достаточного» взаимодействия + приватный режим его не хранит → dismiss терялся при refresh (incident 27.05.2026). Per-device, без синка. localStorage-логика удалена в 4.62.7.6.

##### 4.62.7.6. Web: серверный dismiss unclaimed-баннера (Sheets) `[L / S / done (27.05.2026, 0.2.6a)]`

User feedback 27.05.2026: client-side dismiss (4.62.7.5) не переживал refresh на iPhone. Нужно сохранять статус «скрыт на сегодня» серверно.

**Реализация (server-side):**
- Новое поле `state.unclaimed_banner_dismissed_date: str` (round-trip в to_dict/from_dict/update_from_dict) — игровой день, на который баннер скрыт.
- `_build_triumphs_view`: `has_unclaimed = есть unclaimed AND dismissed_date != state.date_last_enter`. Скрыто → баннер **не рендерится** серверно (без мелькания).
- Endpoint `POST /web/triumphs/dismiss_unclaimed` (`_validate_and_apply_dismiss_unclaimed`): ставит `dismissed_date = date_last_enter` → `persist_state_to_cloud()` (с STALE handling) → fragment. × в баннере — HTMX-форма на этот endpoint.
- **Reset на новый день автоматический:** rollover меняет `date_last_enter` → `dismissed_date` (вчера) != сегодня → баннер возвращается. День привязан к игровому `date_last_enter` (server-authoritative), не к календарю браузера.
- localStorage-JS (4.62.7.5) удалён.

**Цена:** +1 Sheets-запись на dismiss (раз в день). **Файлы:** `state.py` (поле + round-trip), `web/main.py` (gating + endpoint + helper), `_status_fragment.html` (× → HTMX form), `dashboard.html` (удалён JS). **Тесты:** 4 (dismiss скрывает + persist, reappear на новый день, round-trip, банер-маркер) + обновлён 1. 1337 passed, mypy 0 issues.

---

### Phase 6 — Optional / deferred

##### 4.62.5. Hidden / Secret triumphs `[L / S / todo (defer)]`

**Triumphs которые видны только после unlock'а** — для surprise discovery. Defer до конца основной реализации.

- `TRIUMPHS[id]['hidden'] = True` — в меню показывается как `???` с count `0/?`.
- При unlock — visible с full name.

##### 4.62.6. Backfill UX — Sheets `history` source (cross-device) `[L / XS / done (25.05.2026, 0.2.5x)]`

**Проблема:** до 0.2.5x backfill читал только LOCAL `history.jsonl` (CLI machine). Web events с сервера терялись — existing игрок (CLI с MacBook + phone web на server) получал partial credit. Это особенно ломало Hard Worker / per-vacancy counters (hours отрабатывались на сервере, не появлялись в local).

**Реализация:**
- Refactor — выделен `_replay_events_into_counters(state, events)` helper. Shared между local-jsonl и Sheets backfill paths.
- Новый `backfill_from_sheets_history(state)` — pulls all events через `HistoryLogRepo.since(0)` → call shared helper.
- Iron Worker max-tracker (`state.work.longest_shift_hours`) тоже обновляется в shared helper'е → автоматически refresh'ится при Sheets backfill (cross-device max).
- Menu: `[b] 🌐 Backfill из Sheets (cross-device, recommended)` — Sheets-first с auto-fallback на local jsonl если Sheets недоступен. Старый `[r] 🔄 Re-sync local jsonl (offline fallback)` сохранён.

**Tests:** 6 новых в `tests/test_triumphs.py::TestSheetsBackfill` + `TestReplayEventsIntoCountersShared` (unavailable, empty, accumulator equivalence, Iron Worker cross-device update, monotonic max defense, local + Sheets identical для same events).

##### 4.62.X. Extended catalog candidates (brainstorm reference) `[reference — мигрировано в 4.62.1.x granular tasks (22.05.2026)]`

**⚠️ Это reference brainstorm от 21.05.2026.** Идеи перенесены в granular задачи 4.62.1.4 (energy split) / 4.62.1.5 (work per-vacancy) / 4.62.1.9 (streak/days played) / 4.62.1.10 (bank) / 4.62.1.11 (forge) / 4.62.1.13 (lifestyle) / 4.62.1.14 (collection) — см. Phase 2 Catalog categories выше. Этот блок оставлен как **дизайн-source** для контекста и balance discussion при implementation конкретных задач.

**Brainstorm дополнительных триумфов** для каталога beyond MVP. Идеи зафиксированы 21.05.2026 для расширения после 4.62.1 (initial catalog). **Баланс bonus-эффектов — обсуждать при реализации каждого** (currently — rough proposals, subject to design discussion).

**🔋 Energy (split by source / total):**
- **Total energy spent** — 10k / 50k / 200k / 1M потраченной энергии (всех типов). Bonus capstone: **+5 / +10 max energy** или **+2 / +5 к скорости регенерации** (`bonus.energy_regen_interval`). **Баланс TBD:** +5 = ~8% от current 65, +10 = ~15% — заметно но не game-breaking; помогает chicken-and-egg progression к Stamina lvl 19+ (cost 95 эн).
- **Energy per Adventure** — отдельный триумф за энергию потраченную на приключения (использует existing `apply_energy_optimization_adventure` chain). Тиерированный.
- **Energy per Training** — то же для gym training.
- **Energy per Work** — то же для work shifts.
- *Why split:* мотивирует diverse play. Игрок-«работяга» получит свой триумф, игрок-«авантюрист» — свой.

**🏭 Work (general + per-vacancy):**
- **Total work hours** — 10 / 100 / 1000 / 10000 часов (любая работа). Bonus: **+5% к ЗП** (постоянный, stack с earnings_boost 4.23) или **-2% к времени смены** (постоянный, stack со speed_skill).
- **Per-vacancy hours** — отдельные триумфы для каждой работы: Watchman / Factory / Courier_foot / Forwarder. Тиеры 10/50/100/500. Bonus capstone — vacancy-specific: например Watchman → +1 к stamina, Factory → +1 к energy_max, Courier → +1 к speed, Forwarder → +1 к luck (характеристики связаны со steps spent on this vacancy).
- *Why split:* поощряет разнообразие — игрок попробует все вакансии, не зацикливаясь на одной.

**🗺 Adventure (general + per-adventure):**
- **Total adventures** — уже есть в MVP (10/50/100/500/1000).
- **Per-adventure completions** — отдельные триумфы для каждой прогулки (walk_easy / normal / hard / 15k / 20k / 25k / 30k). Тиеры 10/50/200/1000. Bonus capstone: +N% drop rate (только для этой adventure) или unlock special drop variant.
- *Why split:* поощряет ходить разные walks, не только endgame (walk_30k).

**💰 Money spent on skills:**
- **Total money spent on Gym** — 1k / 10k / 100k / 1M $. Bonus capstone: **+5% к money_saving** (постоянный stack с 4.20).
- *Idea:* recognizes деньги-invest в long-term progression.

**🔥 Streak / consistency:**
- **Daily streak record** — longest consecutive days с 10k+ шагов (daily_bonus earned). Тиеры 7 / 30 / 100 / 365 дней. Bonus capstone: +N% к daily_bonus.
- **Total days played** — 7 / 30 / 100 / 365 / 1000 / 3650 (10 лет!) уникальных дней (НЕ обязательно подряд). **Tracking:** счётчик на каждый день в котором было хотя бы одно ввод шагов (>0 entries в `steps_log` за этот день) — наиболее надёжный сигнал «игрок активен». Альтернатива: дата в `state.date_last_enter` каждый раз когда меняется → инкремент counter. Bonus capstone (например 1000 дней): постоянный +5% к чему-то значимому, либо unlock эксклюзивного title «Loyal» / «Veteran». Trophy-feel для long-term engagement.

**🏦 Bank:**
- **Total deposit interest earned** — общая сумма capitalized процентов. Bonus: +N% к banking_interest_rate.
- **Total loans repaid** — за количество закрытых кредитов. Trophy.
- **Max single deposit** — биггест deposit amount в один момент. Trophy.

**🔨 Forge:**
- **Total repairs done** — счётчик ремонтов. Bonus: +N% к neatness_in_using_things.
- **Total items crafted** — счётчик crafts. Trophy.
- **First S+ item crafted** — milestone.

**🎒 Inventory / Collection:**
- **Unique item_type × characteristic combinations collected** — за разнообразие inventory. Trophy.
- **Max item quality reached** — first item quality 90+ / 100. Trophy.
- **Max grade collected** — first S+ item ever found. Trophy.

**⭐ Level / progression:**
- **Char_level milestones** — 5 / 10 / 25 / 50 / 100 (уже в MVP).
- **Skill mastery (per-skill)** — отдельный триумф за прокачку каждого Gym-навыка до 30 / 50 / 100. Bonus capstone: per-skill (specific to skill).
- **Total skills levels** — общий счётчик `sum(state.gym.*)` по всем Gym-навыкам (20 skills × N levels). Тиеры: 50 / 200 / 500 / 1000 / 5000 total levels. Bonus capstone: например +1 ко всем passive bonuses или unlock title «Master of All Trades». Trophy-feel за **широкое** развитие vs «вылить всё в один skill».
- **Skill diversity** — bonus за прокачку **всех** 20 Gym-навыков хотя бы до уровня N (5 / 10). Поощряет балансированную прокачку, не «only-stamina» билд.

**🕒 Time-of-day / lifestyle:**
- **Early walker** — 10k+ шагов до noon в N дней.
- **Evening walker** — same для evening.
- **Weekend warrior** — 50k+ шагов за выходные.
- Mostly trophy, не gameplay bonus (lifestyle stats).

**Active skill rewards (через 4.58 — см. 4.58 design discussion):**
- **🔥 Streak Saver** — за 1M потраченных шагов. Cooldown 7 дней. Восстанавливает daily_bonus streak.
- **🎁 Lucky Day** — за 10 S-grade дропов. Активный, cooldown 24h. +50% Luck на следующее приключение.
- **💸 Premium Shift** — за 1000 рабочих часов. Cooldown 24h. +50% ЗП на следующую смену.
- *Все active skills — long cooldown (24h+) и дают «бонус нужный прямо сейчас», не abstract multiplier* (см. дизайн в 4.58).

**Balance discussion items** (TBD при реализации):
1. **Max energy +5/+10** — не overpowered? Считаем: +10 = ~15% от current 65 → meaningful, но не game-breaking. Дополнительный stat boost к existing energy_max_skill / equipment / level.
2. **Per-vacancy stat bonuses** — может cause «обязательная прокачка всех вакансий» если каждая даёт уникальный stat. Балансировать через capstones tier (только за 500+ часов).
3. **Не дублировать с Gym skills** — например триумф «+5% money_saving» дублирует Gym skill. Должны давать НОВЫЙ stat / unlock, не stack с тем что качается в Gym? Или explicit stack? Дизайн при реализации.
4. **Total counts** — за 10k энергии триумф S-tier (+10 max energy) — может стать слишком easy unlock'ом для long-time игрока. Адаптировать тиеры под скорость игры (currently ~1.8M total used steps за 6 месяцев → 200k energy spent очень mid-game).

**Что я добавил от себя (вне user's brainstorm):**
- Streak / consistency category (longest streak, days played — long-term loyalty triumph до 10 лет)
- Bank category (interest earned, loans repaid)
- Forge category (repairs, crafts)
- Collection / Inventory category (unique combos, max quality)
- Skill mastery per-skill (для каждого Gym skill до 30/50/100)
- Time-of-day lifestyle triumphs
- Active skill rewards (Lucky Day, Premium Shift) для дополнения Streak Saver

**Что пользователь предложил:**
- Energy spent total + split (adventure/training/work)
- Energy regen bonus как capstone
- Work hours general + per-vacancy
- Adventure general + per-adventure
- Money spent on skill leveling
- **Total days played** (21.05.2026) — не обязательно подряд, tracking через steps_log entries за день
- **Total skills levels** (21.05.2026) — общий sum по всем Gym-skills, поощряет широкое развитие

#### Открытые вопросы (для дизайн-сессии при реализации)

1. **Triggering**: event-driven через `log_event` (естественно, 24 типа events уже есть) **vs** polling каждый тик. **Рекомендация:** event-driven, polling fallback только для счётчиков-агрегатов где нет events (например `state.steps.total_used`).

2. **Persistence schema**: `dict[str, dict]` с `tier + unlocked_at[tier→datetime]` (rich) **vs** просто `dict[str, int]` (id → max_tier). **Рекомендация:** rich — нужен timestamp для display «unlocked: 15.05.2026», для history-интеграции и для future stats.

3. **Visibility в MVP**: все триумфы видны со счётчиком прогресса (Destiny default) **vs** mix с hidden (surprise) **vs** все hidden до первого tier'а. **Рекомендация:** все видны в MVP, hidden — отдельная 4.62.5.

4. **Уведомления при unlock**: только toast в CLI / persistent badge в status_bar «🏆 New triumph unlocked!» если есть unclaimed / только в меню. **Рекомендация:** toast + badge (badge clears после захода в меню).

5. **Score points**: фиксированный (10 за tier 1 / 25 / 50 / 100 / 250 для 5 ступеней) **vs** scale by category (Boss-категории дают больше) **vs** scale by difficulty triumph'а. **Рекомендация:** фиксированный в MVP, scale в V2 после получения feedback.

6. **Catalog size в MVP**: 20 / 30 / 50 триумфов в первой версии? И **точный список**. **Рекомендация:** 25-30 (5 на категорию × 6 категорий), чтобы было достаточно контента и не перегружено.

7. **Bonus стратегия**: бонус только на капстоуне категории / на каждом tier'е / на отдельных fancy-триумфах. **Рекомендация:** капстоуны (закрыл всю категорию = power-up).

8. **Title display**: всегда видимый в status_bar (показывает активный титул) **vs** только в меню Profile **vs** опционально (игрок включает в settings). **Рекомендация:** всегда видимый — даёт ценность косметике, мотивирует закрывать категории.

9. **Связь Titles ↔ Seal completeness**: что если в будущем добавим триумф в категорию которая у игрока уже Seal'нута — отзывать титул до закрытия нового? **Рекомендация:** **не отзывать** (locked-in эффект, fair) — иначе игрок будет демотивирован.

10. **Web mirror**: нужно ли сразу для MVP? **Рекомендация:** **CLI-only для MVP** (как Кузница 4.59), web — follow-up задача после стабилизации каталога. Pin / Title display проще делать когда формат финален.

**Effort всей зонтичной 4.62: L** — большая система с UI, контентным дизайном (каталог 25+ триумфов), интеграцией в существующие event hooks, опциональной integration с 4.58. Реализация поэтапная — каждая подзадача — отдельный коммит.

**Зависимость:**
- `4.62.0 Infra` — blocked by nothing, начинать можно с этого.
- `4.62.1 MVP catalog` — blocked by 4.62.0.
- `4.62.2 Bonus integration` — blocked by 4.62.1; **временные бонусы** блокируются также 4.58.
- `4.62.3 Seals + Titles` — blocked by 4.62.1.
- `4.62.4 Pinned` — blocked by 4.62.1.
- `4.62.5 Hidden` — defer, опционально.

**Приоритет Low** — система мотивирующая, но не критичная для core gameplay. Реализация — когда появится свободный bandwidth между основными механиками.

---

### 4.63. Equipment Auto-Optimizer + Presets (зонтичная) `[M / M / done — Phase 1+2 (18.05.2026, 0.2.4q-r) + Phase 3 (19.05.2026, 0.2.4v) ✓ полностью закрыта]`

**Контекст / проблема:** некоторые операции требуют resource'ов выше того, что игрок может выдать в текущем loadout'е. Пример: Stamina lvl 19 = 95 эн / Stamina lvl 23 = 115 эн при energy_max=65. Игрок физически не может тренировать дальше пока не наденет equipment с +energy_max бонусом. Сейчас это требует ~7 ручных команд (unwear × 3-4 + wear × 3-4), даже если все нужные предметы есть в инвентаре. Аналогичная ситуация перед Adventure'ом (хочется max luck для дропа) и перед Work (хочется max stamina для большего числа часов).

**Решение:** две связанные фичи поверх существующих `equipment._equip_from_inventory` / `_unequip`:

1. **Auto-Optimizer** — single command «оптимизируй под X», сканирует equipment + inventory, выбирает лучшие предметы по слотам, применяет swap. Reactive, под текущую цель.
2. **Equipment Presets** — игрок сохраняет именованные loadout'ы вручную, переключается одной командой. Manual, под долгосрочные стратегии.

Эти фичи не конкурируют — оптимизатор для quick fixes, presets для повторяющихся стратегий.

#### Зафиксированные дизайн-решения (18.05.2026)

| # | Вопрос | Решение |
|---|---|---|
| 1 | Optimizer: одна characteristic или весовая комбинация | **Одна characteristic за раз** (stamina / energy_max / speed_skill / luck_skill). Простота и явность выбора. Balanced setup — через presets. |
| 2 | Порядок реализации | **Optimizer → Presets → Web.** Phase 1 решает заявленную проблему быстро; Phase 2 — когда у игрока появятся осознанные стратегии; Phase 3 — web mirror. |
| 3 | Lost item в preset (продан / сломан / улучшен в Кузнице) | **Skip missing slot + warning.** На apply: если предмет из preset больше не найден в equip+inventory — слот остаётся пустым, в конце print `⚠ N слотов пропущено: <slot1, slot2> (предметы отсутствуют)`. Не ломается, не пытается подобрать замену. |
| 4 | Characteristic base для optimizer | **4 базовых экип-бонуса: `stamina`, `energy_max`, `speed_skill`, `luck_skill`.** Те что реально встречаются на equipment items. Без `energy_regen` (V2 после 4.57) / `sell value` / `avg quality` (out of scope). |
| 5 | Identity для preset items | По reference / position в inventory snapshot'е на момент save (через `is`-comparison или index). На apply сравнивается по `(item_name, item_type, grade, bonus value)` — если найден идентичный → match. |
| 6 | Inventory full при apply optimizer | Net-zero для swap'ов внутри одного слота, но при reshuffle между слотами может быть transient overflow. Решение: apply делает all unwear → all wear, на промежуточной фазе все 7 слотов в инвентаре. Capacity check **перед началом**: если `len(inventory) + currently_equipped_count > capacity` → reject с понятным сообщением. |
| 7 | Сравнение quality vs bonus | Optimizer выбирает по **bonus** (характеристика), не quality. Quality влияет только на price (текущий 0.2.4o); если в 4.61 появится реальный quality effect — пересмотреть. |
| 8 | Сохранение pending_drop при apply | Auto-optimizer **не трогает** state.pending_drop. Resolve pending — отдельный flow (inventory_menu prompt). |

#### Архитектурный план

**Pure helpers (новый файл `loadout.py` или extend `equipment.py`):**

```python
def find_optimal_loadout(state, characteristic: str) -> dict[str, dict | None]:
    """Для каждого слота — лучший item по characteristic из equipped + inventory.

    Returns: dict slot_name → item (or None если для этого слота нет ни одного
    предмета с этой characteristic во всём pool'е).
    """

def preview_loadout_diff(state, target: dict[str, dict | None]) -> list[tuple[str, dict | None, dict | None]]:
    """Diff текущего и target — для confirmation prompt.

    Returns: list of (slot_name, old_item, new_item) только для изменившихся слотов.
    """

def apply_loadout(state, target: dict[str, dict | None]) -> tuple[bool, list[str]]:
    """Атомарно: unwear все changed slots → wear target.

    Returns: (success, warnings). Warnings — список пропущенных слотов
    (для presets с lost items). Capacity-check перед началом.
    """
```

**State extension (только для Phase 2 Presets):**

```python
# state.py
equipment_presets: dict[str, dict[str, dict]] = field(default_factory=dict)
# Key: preset name (e.g., "training", "adventure").
# Value: dict slot_name → item snapshot (на момент save).
```

Round-trip через flat-key `'equipment_presets'` в Sheets (JSON-сериализация как для inventory).

#### 4.63.1. Auto-Optimizer для CLI `[H / S / done (18.05.2026, 0.2.4q)]`

**Объём:**
- Pure helpers `find_optimal_loadout` / `preview_loadout_diff` / `apply_loadout` в `loadout.py` (новый файл) или extend `equipment.py`.
- CLI integration: Equipment menu → новый пункт «Оптимизировать loadout» → выбор characteristic (1-4) → preview + confirm → apply.
- log_event'ы: `'loadout_optimized'` с payload `{characteristic, slots_changed, total_bonus_before, total_bonus_after}`.
- Тесты: pure helpers (corner cases: пустой инвентарь, не для всех слотов есть items, swap внутри слота не меняется), UI flow (cancel / apply / capacity check).

**Эффорт:** **S** (~2-3 часа, ~5 коммитов).

**Прецеденты:** pattern apply (atomic mutation + log_event + persist) как в `equipment._equip_from_inventory`.

**Реализовано (18.05.2026, 0.2.4q):**
- Новый файл `loadout.py` — все pure helpers: `find_optimal_loadout` / `preview_loadout_diff` / `total_bonus` / `apply_loadout` + helper `_bonus_for` (future-proof для multi-char items через `characteristic[].index()` → `bonus[idx]`).
- **Keep-current semantics** — критичный нюанс не описанный изначально в плане: optimizer для X не снимает existing items с другими characteristic'ами если в pool нет matching X-item для слота. Без этого optimizer был бы destructive (target[slot]=None → apply делает unwear → потеря бонусов без причины). Test: `test_find_optimal_loadout_no_candidates_keeps_current_items` + `test_find_optimal_loadout_keeps_non_matching_ring_when_only_one_matching`.
- Ring-слоты: top-2 X-rings → finger_01 (best) / finger_02 (second). Если matching ring только один — finger_01 = он, finger_02 = current keep.
- Capacity check ПЕРЕД apply: peak_inventory_size = current + items_to_unequip > cap → reject без мутаций + warning. Pre-check защищает от частично-применённого state на середине unwear фазы.
- CLI integration в `equipment.py`: пункт `7. 🎯 Оптимизировать loadout (auto-equip)` в Equipment menu → submenu выбора characteristic (1-4 с иконками 🏃 🔋 ⚡ 🍀) → preview с before/after total → `yes`/`no` confirm → apply.
- log_event payload (5 fields): `characteristic`, `slots_changed`, `bonus_before`, `bonus_after`, `warnings_count`.
- Persist НЕ делается — следует существующему equipment pattern (wear/unwear тоже не зовут save_characteristic, игрок жмёт `s`).
- Тесты: 34 новых (27 pure + 7 UI), 803 passed total, mypy 0 issues.

**Открытое для Phase 2 / 3:**
- "Aggressive trade-off" edge case: если 2 X-rings в pool + current finger_02 = non-X ring → optimizer replace'ит non-X на second X-ring (потеря non-X bonus). Это by design ("одна characteristic за раз" из Q1), но может удивить. Mitigation — игрок видит в preview diff и подтверждает yes/no. Если потребуется more conservative behavior — добавить флаг "не трогать слоты с другими characteristic'ами" в Phase 2/3.

#### 4.63.2. Equipment Presets для CLI `[M / M / done (18.05.2026, 0.2.4r)]`

**Объём:**
- State: `state.equipment_presets: dict` + round-trip flat-key.
- Pure helpers `save_preset(state, name)` / `load_preset(state, name)` / `delete_preset(state, name)` / `list_presets(state)`.
- CLI integration: Equipment menu → «Управление пресетами» → submenu (1. Save current / 2. Load / 3. Delete / 4. List).
- Apply переиспользует `apply_loadout` из 4.63.1 (с warnings для lost items).
- log_event'ы: `'preset_saved'`, `'preset_applied'`, `'preset_deleted'`.
- Тесты: round-trip persist, save/load consistency, lost item handling (skip + warning), apply переиспользует тестовое покрытие из 4.63.1.

**Эффорт:** **M** (~3-4 часа, ~5 коммитов). Больше нового state + CRUD UI.

**Открытое:** именование (фиксированные `training`/`adventure`/`default` или user-defined). Решение откладывается до начала работы — может быть user-defined проще (одно поле input vs hardcoded list).

**Реализовано (18.05.2026, 0.2.4r):**
- **Именование:** user-defined (string input). Решение — простой UX, одно поле input vs hardcoded list. Игрок сам решает naming convention.
- **state.equipment_presets** добавлен: `dict[preset_name, dict[slot_attr, item_snapshot|None]] = field(default_factory=dict)`. Round-trip через flat-key 'equipment_presets'. Snapshots — deep-copy items (preset переживает продажу original).
- **Identity matching** в _match_preset_item: item_name + item_type + grade + characteristic[0] + bonus[0]. Quality/price НЕ учитываются (могут меняться от Repair/wear). Точное matching — не пытается подобрать «похожий» item.
- **Lost item handling (Q3)**: skip + warning + keep current equipped в этом слоте (не unwear). Игрок видит warning ДО apply confirm.
- **CLI submenu в Equipment** (пункт 8 «💼 Управление preset'ами»): list (с summary по 4 chars) + save (с overwrite confirm) + load (preview diff + apply confirm) + delete (с confirm).
- log_event: preset_saved (name, slots_filled), preset_applied (name, slots_changed, lost_items_count, apply_warnings_count), preset_deleted (name).
- 27 новых тестов (16 pure + 10 UI + 1 round-trip). 830 passed total, mypy 0 issues.

**Открытое для Phase 3:**
- Naming validation: сейчас только strip + non-empty. Можно добавить max length / special chars validation если станет issue.
- Preset migration на Item dataclass (1.6): когда items станут dataclass'ом — preset snapshots тоже придётся мигрировать. Пока legacy dict-format.

#### 4.63.3. Web UI для optimizer + presets `[M / S / done (19.05.2026, 0.2.4v)]`

**Объём:**
- В Equipment блоке `_status_fragment.html` — новая sub-секция «🎯 Loadout»:
  - Optimizer: dropdown с 4 characteristics + кнопка «Оптимизировать» (`hx-confirm` с preview diff).
  - Presets: список с кнопками «Apply» / «Delete» + кнопка «Save current as…» (form input для имени).
- Endpoints (mirror CLI):
  - `POST /web/loadout/optimize` (Form: characteristic) + `POST /api/loadout/optimize` (JSON).
  - `POST /web/preset/save` + `/load` + `/delete` + `POST /api/preset/*` (mirror).
- Blocked by **4.48.6** — нужны базовые wear/unwear endpoints как фундамент (atomic apply через них).

**Эффорт:** **S** (~1-2 часа после 4.63.1 + 4.63.2 + 4.48.6).

**Реализовано (19.05.2026, 0.2.4v):**
- **Двухэтапный preview UX** (зафиксировано в дизайне): сначала preview-endpoint (`/web/loadout/preview` / `/web/preset/preview_load`) возвращает fragment с banner показывающим diff slot-by-slot + bonus before/after + lost-item warnings. Затем «✅ Применить» → apply-endpoint (`/optimize` / `/preset/load`) re-вычисляет (idempotent) + применяет. «❌ Отмена» — простой `hx-get /status`. Apply re-compute защищает от stale preview (если между preview и apply state изменился).
- **6 web endpoints + 4 API endpoints** (без preview для API — JSON клиенты сами рассчитывают diff). Все через `_persist_and_handle_stale`.
- Helpers: `_build_loadout_view(state)`, `_build_optimize_preview/preset_preview(state, ...)`, `_validate_and_apply_{optimize, save_preset, load_preset, delete_preset}`. Pure helpers из `loadout.py` (4.63.1+4.63.2) переиспользованы как есть.
- **UI** в `_status_fragment.html`: новая `<section id="loadout">` после Equipment с Auto-Optimizer block (select 4 chars + Preview button) и Presets block (list saved с Load/Delete + Save form всегда видимая). Preview banner — таблица diff + bonus before/after / slots_changed_count + warnings блок.
- 4 Pydantic models: `LoadoutOptimizeRequest`, `PresetSaveRequest`, `PresetLoadRequest`, `PresetDeleteRequest`.
- 29 новых тестов. 938 passed total, mypy 0 issues.
- **Зонтичная 4.63 closed полностью.**

#### Связи с другими задачами

- **4.48.6** Web: Inventory + Equipment — фундамент для 4.63.3. Phase 1 + 2 (CLI) не зависят.
- **4.61** Поломка предметов — если quality начнёт влиять на bonus, optimizer должен учитывать quality. Пересмотр когда 4.61 будет реализован.
- **4.57** Equipment energy_regen V2 — добавит 5-ю characteristic, optimizer тривиально расширится.
- **history.jsonl** — `loadout_optimized` / `preset_applied` events могут стать ценным data point для будущей балансировки (показывает, как часто игрок переодевается).

#### Watch / Risks

- **Sort stability при equal bonus.** Если два предмета дают одинаковый bonus в одном слоте — что выбрать? Решение: сохранить текущий equipped если он среди optimal (no-op swap), иначе первый из inventory по item_name. Документировать.
- **Ring slots ambiguity.** `ring` item-type может занять `ring_1` или `ring_2`. Optimizer должен корректно мэппить два кольца в два слота (не дублировать одно).
- **State.last_modified bump.** Apply optimizer = mutation → bump → может вызвать STALE в параллельных CLI/web. Это OK, по дизайну 4.54.

---

Ниже — идеи без официальных номеров. Если решим брать — выделим в формальные task'и.

1. **Bulk Action** — открывает возможность запускать несколько активностей подряд одной командой (например, "5 раз walk_easy за раз"). Сложнее в реализации, требует UI-поддержки. Не навык в строгом смысле — скорее QoL-фича.

4. **Bulk Action** — открывает возможность запускать несколько активностей подряд одной командой (например, "5 раз walk_easy за раз"). Сложнее в реализации, требует UI-поддержки.

---

## 5. Гигиена кода

### 5.1. Type hints на новый код и постепенно на старый (зонтичная) `[L / L / done (0.2.1j-r, 05.05.2026)]`

**Цель:** добавить аннотации типов параметров и возврата ко всем функциям и методам кодобазы. Покрытие 100%, постепенно по файлам.

**Польза:**
1. **IDE autocomplete / inline-warnings** — `state.<dot>` сразу выдаёт поля без чтения `state.py`.
2. **Документация в сигнатуре** — `def f(work: str, hours: int) -> bool` понятнее чем `def f(work, hours)`.
3. **Защита при рефакторинге** — статанализатор (если подключим mypy позже) ловит забытые места при переименованиях.
4. **Ловля опечаток** — `state.energy_mx` вместо `state.energy_max` — IDE подчеркнёт.

**Что НЕ делается в скоупе 5.1:**
- **mypy не подключаем** — hint-only режим. Аннотации пишутся для IDE и читателя, статанализ не enforced. Подключение mypy + конфиг — отдельная задача 5.4 на будущее.
- **TypedDict для item-словарей** не вводим — структура `{'item_name': [str], 'bonus': [int], ...}` (списки в полях) выглядит уродливо в TypedDict. Ждём задачу **1.6** (Items as dataclass), там и аннотируем как нормальный dataclass.
- **Generic legacy-методы вроде `Adventure.adventure_check_done(self=None, state)`** — оставляем со странной сигнатурой как есть; нормализуется в рамках 1.1 follow-up.

**Текущее покрытие** (return-types для функций модуля):

| Файл | Coverage | Заметки |
|---|---|---|
| `web/sync.py` | 4/4 (100%) | ✓ |
| `web/main.py` | 13/16 (81%) | Хорошо |
| `google_sheets_db.py` | 11/14 (79%) | Хорошо |
| `gym.py` | 6/12 (50%) | Helpers — да, методы класса — нет |
| `actions.py` | 1/4 (25%) | params хинты есть, return-types нет |
| `state.py` | 1/5 (20%) | Dataclass-fields типизированы, методы — нет |
| `bonus.py` | 1/7 (14%) | Большинство `def f(state: GameState):` без `->` |
| `functions.py` | 1/15 (7%) | Слабо |
| `inventory.py` | 0/11 (0%) | Не покрыто |
| `equipment.py` | 0/7 (0%) | Не покрыто |
| `adventure.py` | 0/10 (0%) | Не покрыто |
| `level.py` | 0/15 (0%) | Не покрыто |

**Параметры `state: GameState` уже есть везде** (после Phase 4 в 1.1) — основная работа теперь в return-types и аннотации остальных параметров.

**Pattern для типов:**
- Параметры: `state: GameState`, `work: str`, `hours: int`, `item: dict`, `inventory: list[dict]` (item dicts — `dict` без TypedDict пока).
- Optional: `Optional[str]`, `Optional[datetime]` (datetime поля — уже типизированы в state.py).
- Return: `-> bool / int / str / None / dict / list / tuple[X, Y]`.
- Forward refs: `'Adventure'` в кавычках если circular.
- Для функций которые ничего не возвращают (только print/mutate) — `-> None`.

**Версионирование:** каждая подзадача — отдельный коммит, версия наращивается буквой (`0.2.1j`, `0.2.1k`, ...). Альтернатива — батчевые коммиты по 2-3 файла; `0.2.2` как маркер закрытия зонтичной 5.1.

**Тесты:** не добавляем — type hints не runtime, существующие 381 тестов должны продолжать проходить.

**Порядок выполнения:** от core (state, actions, bonus) к UI (inventory, equipment, shop). Разбивка на 10 подзадач ниже:

#### 5.1.1. `state.py` — методы dataclass классов `[L / S / done (0.2.1j)]`

`GameState`, `StepsState`, `CharLevel`, `GymSkills`, `TrainingSession`, `WorkSession`, `AdventureSession`, `Equipment` — dataclass-fields уже типизированы. Не хватает аннотаций для методов: `default_new_game()` → `'GameState'` (forward ref), `from_dict(d: dict) -> 'GameState'`, `update_from_dict(self, d: dict) -> None`, `to_dict(self) -> dict`. Также вспомогательные `_deser_datetime(value) -> Optional[datetime]`, `json_serial(obj) -> Any`. ~5 функций.

**Сделано (05.05.2026, 0.2.1j):** анализ показал что 4 method-аннотации (`default_new_game`, `from_dict`, `update_from_dict`, `to_dict`) уже типизированы в коде. Добавлено: (1) `_deser_datetime(v: Any) -> Optional[datetime]` (раньше принимал нетипизированный v); (2) `AdventureSession.counters: dict[str, int]` (раньше был просто `dict`); (3) `GameState.inventory: list[dict]` (раньше `list`) с комментарием что TypedDict откладывается до 1.6 Items as dataclass. `json_serial` живёт в characteristics.py (вне scope 5.1.1) — будет в 5.1.5. Тесты не добавлялись (type hints не runtime). All 381 tests pass.

#### 5.1.2. `actions.py` — mutation helpers `[L / S / done (без code changes, проверено в 0.2.1j)]`

Маленький файл (100 строк). 4 функции: `try_spend(state, steps, energy, money) -> bool` (return уже есть, params полностью типизированы), `start_work(...) -> None`, `start_training(...) -> None`, `start_adventure(...) -> None`. Только добавить `-> None` к 3 функциям + проверить params.

**Результат проверки (05.05.2026):** все 4 функции **уже полностью покрыты** type hints. Все параметры с хинтами, все return types указаны (`-> bool` для `try_spend`, `-> None` для трёх start_*). Видимо файл был создан с хинтами с самого начала (Phase 4 of 1.1 GameState rollout). Code changes не потребовались, version не bump'ался — отметка о проверке записана в changelog к 0.2.1j.

#### 5.1.3. `bonus.py` + `equipment_bonus.py` + `skill_bonus.py` — формулы `[L / S / done (0.2.1k)]`

3 файла, всего ~15 функций. Все принимают `state: GameState`, возвращают `int / float / dict / tuple[int, int, int, int]` (для `equipment_bonus_summary`). Простой набор:
- `bonus.py`: `compute_energy_max(state) -> int`, `equipment_bonus_stamina_steps(state) -> int`, `daily_steps_bonus(state) -> int`, `level_steps_bonus(state) -> int`, `apply_move_optimization_*(steps, state) -> int/dict`.
- `equipment_bonus.py`: 5 функций возвращают `int`.
- `skill_bonus.py`: 2 функции, `int`.

**Сделано (05.05.2026, 0.2.1k):** добавлены return-types и параметр-типы ко всем функциям. (1) `bonus.py` — 6 функций обновлены: `equipment_bonus_stamina_steps`, `daily_steps_bonus`, `level_steps_bonus` → `-> int`; `apply_move_optimization_adventure(steps: dict, state) -> dict`; `apply_move_optimization_gym/work(steps: int, state) -> int`. `compute_energy_max` уже был типизирован. (2) `equipment_bonus.py` — 6 функций: `_equipment_slots(state) -> list[Optional[dict]]` (импорт Optional из typing); `equipment_bonus(state) -> tuple[int, int, int, int]`; 4 single-stat функции `equipment_*_bonus(state) -> int`. (3) `skill_bonus.py` — 2 функции: `stamina_skill_bonus_def(state) -> int`; `speed_skill_equipment_and_level_bonus(x: int, state) -> int`. Code changes 14 строк аннотаций. All 381 tests pass.

#### 5.1.4. `level.py` — `CharLevel` class methods `[L / S / done (0.2.1l)]`

15 функций / методов в одном классе `CharLevel`. Большинство — getters/setters без return value (`-> None`), несколько считают (`-> int / str / float`):
- `total_used_steps` (property), `level` (property + setter), `view_total_used_steps()`, `view_char_level()`, `update_level_char_characteristic() -> None`, `update_level_up_skills_char_characteristic(level_up_difference: int) -> None`, `calculate_level_from_total_used_steps() -> int`, `update_level() -> None`, `progress_to_next_level() -> float`, `progress_bar(length: int = 33) -> str`, `progress_bar_lvl_up_message() -> str`, `menu_skill_point_allocation() -> None`, `level_status_bar() -> None`.

**Сделано (05.05.2026, 0.2.1l):** добавлены аннотации ко всем 13 методам класса `CharLevel` + 2 property + 1 setter (`__init__`, properties `total_used_steps -> int` / `level -> int`, setter `level(value: int) -> None`, view-методы `-> None`, mutation-методы с параметрами `level_up_difference: int`, calc-методы `-> int / float`, formatting `progress_bar(length: int = 33) -> str` / `progress_bar_lvl_up_message() -> str`, UI-меню `menu_skill_point_allocation() -> None`, `level_status_bar() -> None`). Code changes 14 строк аннотаций, поведение не изменено. All 381 tests pass.

#### 5.1.5. `characteristics.py` — load/save функции + helpers `[L / M / done (0.2.1m)]`

8 функций. `init_game_state(state: Optional[GameState] = None) -> GameState`, `apply_steps_log_max_merge(state: GameState) -> None`, `load_characteristic() -> dict`, `save_characteristic() -> None`, `get_energy_training_data(level: int) -> dict`. Файл крупный (468 строк), но функции относительно простые.

**Сделано (05.05.2026, 0.2.1m):** 2 функции (`init_game_state`, `apply_steps_log_max_merge`) уже были типизированы. Добавлено 6 аннотаций: `load_characteristic() -> dict`, `load_data_from_google_sheet_or_csv() -> dict`, `get_skill_training(level: int) -> dict`, `get_energy_training_data(level: int) -> dict`, `json_serial(obj: Any) -> str` (с уточняющим docstring про json.dump default-callback контракт), `save_characteristic() -> None`. Импорт `Any` из typing добавлен. Code changes 6 строк, runtime не изменён. All 381 tests pass.

#### 5.1.6. `gym.py` — `Skill_Training` class methods `[L / S / done (0.2.1n)]`

12 функций, частично типизировано. Дополнить остальные:
- `_render_gym_menu(state, skill_options) -> None`
- `gym_menu(state) -> None`
- `display_skill_description(skill_name: str, state) -> None`
- `Skill_Training.__init__(self, state: GameState, name: Optional[str] = None) -> None`
- `Skill_Training.check_requirements(self) -> bool` (уже есть)
- `Skill_Training.start_skill_training(self) -> None`
- `skill_training_check_done(state: GameState) -> None` (уже типизирован параметр).

**Сделано (05.05.2026, 0.2.1n):** 6 методов уже были типизированы (`_next_skill_level`, `_training_cost`, `_apply_speed_bonus`, `format_lvl_up_info`, `_render_gym_menu`, `Skill_Training.check_requirements`). Добавлено 6 аннотаций: `get_lvl_up_info(skill_name: str, level: int, state) -> str`, `display_skill_description(skill_name: str, state) -> None`, `gym_menu(state) -> None`, `skill_training_check_done(state) -> None`, `Skill_Training.__init__(state, name: Optional[str] = None) -> None` (импорт Optional), `Skill_Training.start_skill_training() -> GameState` (метод фактически возвращает state — это видно из `return state` в конце). Code changes 6 строк аннотаций + импорт Optional. All 381 tests pass.

#### 5.1.7. `work.py` — `Work` class methods + work_check_done `[L / S / done (0.2.1o)]`

7 функций. `Work.__init__(self, state: GameState) -> None`, `Work.work_choice(self) -> Optional[str]`, `Work.ask_hours(self, work: str) -> None`, `Work.add_working_hours(self, work: str) -> None`, `Work.check_requirements(self, work: str, working_hours: int) -> bool`, `_speed_bonus_pct(state: GameState) -> int` (уже есть), `work_check_done(state: GameState) -> GameState`.

**Сделано (05.05.2026, 0.2.1o):** `_speed_bonus_pct` уже был типизирован. Добавлено 6 аннотаций: `Work.__init__(state) -> None`, `Work.work_choice() -> Optional[str]` (импорт Optional — возвращает строку '0' / 'watchman' / 'factory' / etc., либо None при возврате через add_working_hours), `Work.ask_hours(work: str) -> None`, `Work.add_working_hours(work: str) -> None`, `Work.check_requirements(work: str, working_hours: int) -> bool`, `work_check_done(state) -> GameState` (метод фактически возвращает state из обеих веток). Code changes 6 строк + импорт Optional. All 381 tests pass.

#### 5.1.8. `adventure.py` — `Adventure` class methods + Drop_Item interaction `[L / M / done (0.2.1p)]`

10 функций / методов. Особенность: `Adventure.adventure_check_done(self=None, state)` — странная сигнатура. Хинт: `def adventure_check_done(self: Optional['Adventure'], state: GameState) -> None`. Также `Adventure.__init__(self, adventure_data_table: list, state: GameState) -> None`, `get_adventure_requirement(self, name: str) -> str`, `adventure_choice_confirmation(self, ...) -> bool`, `check_requirements(self, ...) -> bool`.

**Сделано (05.05.2026, 0.2.1p):** добавлены аннотации ко всем 10 методам класса `Adventure`. Главные: `__init__(adventure_data_table: dict, state) -> None` (data_table — dict из adventure_data.py, не list), `adventure_check_done(state: Optional[GameState] = None) -> None` (legacy default, импорт Optional), UI `_render_adventure_menu / adventure_menu / adventure_choice() -> None`, `adventure_choice_confirmation(adv_name: str, adv_req: str, adv_steps: int, adv_energy: int, adv_time: int) -> bool`, `check_requirements(adv_name: str, adv_steps: int, adv_energy: int, adv_time: int) -> bool`, `_enter_adventure(...) -> GameState`, `start_adventure(...) -> GameState` (legacy alias), `get_adventure_requirement(adventure_key: str) -> str`. Code changes 9 строк аннотаций + импорт Optional. All 381 tests pass.

#### 5.1.9. `inventory.py` + `equipment.py` + `shop.py` — UI-обёртки `[L / M / done (0.2.1q)]`

UI-функции с `input()` / `print()`. 26 функций суммарно:
- `inventory.py`: 11 функций. Pure helpers `_sort_inventory(inventory: list[dict]) -> list[dict]`, `_sell_item_at_index(state: GameState, index: int) -> tuple[dict, int]`. UI: `inventory_menu(state) -> None`, `sold_item(state) -> None`, `inventory_view(state) -> list[dict]`. Class `Wear_Equipped_Items` с методами.
- `equipment.py`: 7 функций. Pure: `_equip_from_inventory(state, slot_attr: str, idx: int) -> tuple[dict, Optional[dict]]`, `_unequip(state, slot_attr: str) -> Optional[dict]`. UI: `Equipment.equipment_view(self, state)`, etc.
- `shop.py`: 8 функций. Pure: `_buy_item(state, item: dict, cost: int) -> bool` (уже есть). UI: `Shop.shop_menu(self, state) -> None`, etc.

**Сделано (05.05.2026, 0.2.1q):** все 26 функций в трёх UI-файлах получили аннотации. (1) `inventory.py` (11 функций): pure `_sort_inventory(inventory: list[dict]) -> list[dict]`, `_sell_item_at_index(state, index: int) -> tuple[dict, int]`; UI `inventory_menu / sold_item -> None`, `inventory_view -> list[dict]`; class `Wear_Equipped_Items` (`__init__ -> None`, `_slots() -> dict`, `decrease_durability(steps: int) -> None`, `recalc_item_prices() -> None`, `reduce_wear(steps: int) -> None`, `view_wear_reduce_change(item_name: str, initial_quality: float, steps: int, adjusted_steps: float, final_quality: float, wear_without_skill: float, wear_with_skill: float) -> None`). (2) `equipment.py` (7 функций): pure `_equip_from_inventory(state, slot_attr: str, idx: int) -> tuple[dict, Optional[dict]]`, `_unequip(state, slot_attr: str) -> Optional[dict]`; class `Equipment` методы `-> None` с string-параметрами (item_name/item_type/item_slot) и `list_cnt: list[int]`. (3) `shop.py` (8 функций): `_money_line(state) -> str` (уже типизирован), `_empty_item() -> dict`, `_buy_item` (уже типизирован), class `Shop` методы `-> None` с `item: dict, money: str` (money — colorized line); вложенные `_clothes_stub(label: str, header: str) -> None` и `clothes_shoes(money: str) -> None`. Импорты `Optional` добавлены в inventory.py и equipment.py. Code changes ~25 строк аннотаций. All 381 tests pass.

#### 5.1.10. `functions.py` + `functions_02.py` — cross-cutting helpers `[L / S / done (0.2.1r)]`

15 + 2 функций. `functions.py`: status_bar, energy_time_charge, save_game_date_last_enter, today_steps_to_yesterday_steps, total_bonus_steps, bonus_percentage, format_steps, location_change_map, energy_timestamp, char_info, steps, steps_today_set, _max_merge_today_from_log, timestamp_now, steps_today_manual_entry. `functions_02.py`: `time(x: int) -> str`, `format_timedelta(td) -> str` (уже есть).

**Сделано (05.05.2026, 0.2.1r):** все 15 функций functions.py + 1 в functions_02.py получили аннотации. functions.py: `timestamp_now() -> float`, `energy_time_charge(state) -> None`, `status_bar(state) -> None`, `save_game_date_last_enter(state) -> int` (returns can_use), `steps_today_set(entered: int, state) -> None`, `steps_today_manual_entry(state) -> None`, `char_info(state) -> None`, `steps(state) -> int`, `location_change_map(state) -> None`, `energy_timestamp(state) -> float`, `today_steps_to_yesterday_steps(state) -> tuple[int, int]`, `total_bonus_steps(state) -> int`, `bonus_percentage(state) -> float`, `format_steps(steps: int) -> str`. `_max_merge_today_from_log` уже типизирована. functions_02.py: `time(x: int) -> str` (расширён docstring c явным указанием use case — minutes для cost-displays, не для countdown'ов; для countdown'ов есть `format_timedelta`). `format_timedelta` уже типизирована (с 0.2.1i). Code changes ~14 строк аннотаций, runtime не изменён. **Зонтичная 5.1 закрыта полностью** — все 10 подзадач 5.1.1-5.1.10 done. All 381 tests pass.

---

**Порядок коммитов:** строго 5.1.1 → 5.1.10. Каждая подзадача — отдельный коммит, версия `0.2.1j` → `0.2.1s`. Между ними прогон pytest (381 тест → должно остаться столько же, тесты не добавляются).

**Альтернатива (батч):** объединить 5.1.1 + 5.1.2 + 5.1.3 в один коммит (core formulas), 5.1.4 + 5.1.5 — другой (level + characteristics), и т.д. Решается при реализации. По умолчанию — по подзадаче на коммит.

---

### 5.2. Убрать жёстко зашитые ID и пути в код `[L / S / done]`

**Сделано (частично, Google Sheets):** создан `config.py` с тремя константами: `SPREADSHEET_ID`, `GAME_STATE_SHEET_NAME`, `CREDENTIALS_PATH`. `google_sheets_db.py` импортирует их и использует как дефолты в обоих функциях — сигнатуры не менялись, обратная совместимость сохранена.

Имя `GAME_STATE_SHEET_NAME` (вместо `SHEET_NAME`) выбрано с заделом на задачу 4.14, где появится `STEPS_LOG_SHEET_NAME`. В файле оставлена закомментированная строка-напоминание.

**Вне скоупа (отложено):** пути локальных файлов (`characteristic.csv`, `characteristic.txt`, `save.txt`) — если понадобится, отдельная задача в будущем. Fitness API path-константы перестали быть актуальны после 4.16 (модули удалены).

---

### 5.3. Удалить мёртвый код `[L / S / done (26.05.2026)]`

**Закрыто (26.05.2026)** — все 3 названных пункта уже удалены ранее (в основном в рамках 1.3.1 / 0.2.3d), grep подтвердил отсутствие:
- `characteristics.py` `flat_walking` / `resistance_cold` / *_walking стек — ✅ удалено (1.3.1; файл усох до ~241 строки).
- `functions.py` `steps_today_update_manual_nocodeapi_old()` — ✅ удалено.
- Закомментированные блоки в `game.py` / `shop.py` / `inventory.py` — ✅ не найдено.

**Остаточное «мёртвое» — вне скоупа этой задачи (намеренно):**
- `shop.py` заглушки (`_clothes_stub`, `shop_menu_equipment`/`shop_menu_sell_items` = `pass`) — **намеренные плейсхолдеры** под Shop-реформу **4.7.0**, не мёртвый код.
- `persistence.py` legacy CSV reader (`CHARACTERISTIC_CSV_PATH`) — трекается отдельно в **1.4.3.1**.

**Если в будущем понадобится системный аудит** — завести отдельную задачу с `vulture` (в `requirements-dev.txt`) + ручная выверка (динамика типа `getattr(state.gym, skill_name)` и legacy-алиасы дают ложные срабатывания).

---

### 5.4. `requirements.txt` консольной версии `[done]`

Создан с зависимостями только для консольной версии: `colorama`, `requests`, `gspread`, `oauth2client`, `google-auth`, `google-auth-oauthlib`.

---

### 5.5. Удалить Kivy/Android наработки `[L / S / done]`

**Сделано (24.04.2026):** удалены `buildozer.spec`, `main_kivy_gui.py`, `main_kivy_console.py`, папки `screens/` и `widgets/` — всего ~1040 строк. Обновлены разделы `CLAUDE.md` (Project context, Entry points, Common commands, Kivy GUI specifics, Android packaging) и шапка `docs/game_console.md`. `icons/` оставлены для задачи 4.17 (PyInstaller). Консольный путь (`game.py`) не затронут — `py_compile` всех оставшихся модулей проходит. Git сохраняет историю удалённых файлов, при необходимости восстановление через `git log --all --diff-filter=D` + `git checkout`.

---

### 5.6. Подключить mypy + конфиг + cleanup ошибок (зонтичная) `[M / S / done (0.2.1u)]`

Follow-up к 5.1 (Type hints — done в 0.2.1j-r). После добавления аннотаций сами хинты не enforce'аются — mypy их проверяет статически и ловит несоответствия типов. Эта задача — про **подключение mypy** в проект и **fix всех ошибок** на permissive baseline.

**Подключение (done в 0.2.1u):**
- Создан `requirements-dev.txt` с `mypy>=1.8.0` (отделили dev-deps от runtime).
- Создан `mypy.ini` с permissive базой: python 3.13, `warn_return_any`, `warn_unused_configs`, `warn_redundant_casts`, `warn_unused_ignores`, `ignore_missing_imports=True` (gspread/colorama без stubs), `disallow_untyped_defs=False`, `strict_optional=False` (item dicts ждут 1.6).
- `pip install -r requirements-dev.txt` → mypy 1.20.2 установлен.

**Первый прогон (`mypy .`):** 29 ошибок в 9 файлах. Категории:
- 🔴 Реальный баг типизации `state.adventure.end_ts` (5 ошибок) — поле объявлено как `Optional[datetime]`, но в коде везде используется как `Optional[float]` (Unix timestamp). Save format уже хранит float. Выделено в подзадачу **5.6.1**.
- 🟡 `int *= float` в bonus.py / gym.py / inventory.py / characteristics.py — runtime ОК (есть `int(x)` в return), но mypy ругается на присвоение float в int-переменную. Локальная переменная-float фиксит.
- 🟡 `getattr(state.gym, name) -> Any` в gym.py / equipment.py / web/main.py — mypy не знает что state.gym имеет только int-поля. Fix: `cast(int, getattr(...))` или `# type: ignore[no-any-return]`.
- 🟢 `load_characteristic -> dict` polymorphic value types — fix `dict[str, Any]`.
- 🟢 gspread `value_input_option="USER_ENTERED"` ожидает enum `ValueInputOption`, не str — выделено в подзадачу **5.6.2**.
- 🟢 Прочие single-line (drop.py annotation для local var, и т.п.).

**После cleanup ожидаем:** 0 ошибок mypy на permissive baseline. Дальше можно ужесточить (`disallow_untyped_defs`, `strict_optional`) — но это отдельная задача.

**Вне scope:**
- TypedDict для item dicts (ждёт 1.6).
- CI integration (нет CI в проекте — отдельная задача когда понадобится).
- Strict mode (`--strict`) — после permissive baseline.

#### 5.6.1. Fix `state.adventure.end_ts` type mismatch `[L / XS / done (0.2.1u)]`

В `state.py:AdventureSession`:
```python
end_ts: Optional[datetime] = None       # was adventure_end_timestamp
```

Но в коде везде используется как float (Unix timestamp):
- `adventure.py:64,75`: `state.adventure.end_ts <= datetime.now().timestamp()` — сравнение datetime с float.
- `adventure.py:77`: `datetime.fromtimestamp(state.adventure.end_ts)` — `fromtimestamp()` ожидает float.
- `adventure.py:194`: `actions.start_adventure(state, ..., end_ts=now_ts + adv_time*60)` — передаётся int.
- `adventure.py:206`: `state.adventure.end_ts - datetime.now().timestamp()` — datetime - float.
- `web/main.py:557`: тот же datetime <= float.

Save format (`state.from_dict`) уже читает `adventure_end_timestamp` как float **без** `_deser_datetime`. То есть runtime тип всегда float, dataclass-аннотация неверна.

**Fix:** заменить `end_ts: Optional[datetime]` → `Optional[float]` в `AdventureSession`, обновить `Adventure.start_adventure(end_ts: float)` сигнатуру (сейчас `: datetime`). Save round-trip не ломается — поле уже float в сейвах.

**Migration:** не нужна — данные уже float, только аннотация была неправильной.

#### 5.6.2. Mypy: gspread `ValueInputOption` enum `[L / XS / done (0.2.1u)]`

В `google_sheets_db.py:216`:
```python
ws.append_row(entry, value_input_option='USER_ENTERED')
```

Mypy ругается: `Argument "value_input_option"... has incompatible type "str"; expected "ValueInputOption"`. Это типовое ужесточение API gspread в новых версиях.

**Fix варианты:**
- (A) Импортировать enum: `from gspread.utils import ValueInputOption` → `value_input_option=ValueInputOption.user_entered`.
- (B) `# type: ignore[arg-type]` если хотим оставить string-литерал (gspread runtime принимает обе формы).

**Решить при реализации.** Подкаст в отдельную подзадачу — изменение касается только gspread API.

**Сделано (05.05.2026, 0.2.1u):** выбран вариант (A) — импорт enum: `from gspread.utils import ValueInputOption` + использование `value_input_option=ValueInputOption.user_entered`. Чище чем `# type: ignore`, mypy теперь проходит. Test mock'ам в test_sheets_repo.py не пострадали — мы мокаем worksheet, а не enum.

---

### 4.64. Расширение градации уровней (>12) `[M / M / ✅ done 30.11.2026, 0.2.7k]`

**✅ Реализовано (0.2.7k).** `LEVEL_THRESHOLDS` расширен до уровня 30 (`CharLevel.MAX_LEVEL`). Кривая выбрана из сравнения 3 вариантов (текущая +50к / прибавка +5к / прибавка +10к; старт с 10-го или с 13-го): уровни 1–10 без изменений, начиная с перехода на 11-й прибавка к шагу растёт на 5к за уровень (55к, 60к, 65к…) — шаг 405к (L11) → 2.4M (L30), всего 26.85M XP. Пороги L11/L12 сдвинулись (2.055M / 2.52M вместо 2.05M / 2.5M) — игрок (2.90M XP на момент решения) не задет. Вариант +10к отвергнут (30-й уровень стоил бы 3.45M — ~9 месяцев на один уровень; весь путь от текущих 2.90M до L30 ~6.9 года против ~5.2 года при +5к). Оценка темпа при решении: ~7.1к реальных шагов/день × 1.62 (бонус шагов) × 1.09 («Обучение» 9) ≈ 12.5к XP/день при неизменных навыках (с прокачкой будет быстрее) → полный 13-й уровень ~42 дня (игроку до него осталось ~150к, ~12 дней), 30-й — ~191 день на уровень. Таблица — `docs/levels.md`. Veteran-тиры 15-30 и seal Progression стали достижимы. **Заодно (находки ревью):** guard'ы luck (`item_quality` при luck > 80, `one_item_random_grade` при luck ≥ 100) и `energy_regen_interval ≥ 1` (6.24.8) — с 30 level-очками штатный максимум удачи вырос с ~77 до ~95 и падение `item_quality` стало достижимым. **Открыто:** Speed ≥ 100 (пункт в секции 6) — штатный максимум теперь ~95 (gym 30 + экипировка ~35 + 30 level-очков), запас до 100 почти исчерпан; нужен clamp + решение по балансу. **Деплой:** сервер обновить до 0.2.7k раньше, чем персонаж возьмёт L13 — старый код понизит уровень обратно и снимет очко.

**Контекст (на момент постановки, до 0.2.7k):** `level.py:LEVEL_THRESHOLDS` имел ключи 0..11 → **максимальный уровень 12** (хардкап, без экстраполяции). Veteran-триумф (4.62.1.8) добавлен с тирами 5/10/15/20/25/30 «на вырост» — тиры 15-30 и seal «Veteran» (capstone L30) недостижимы, пока кэп не расширен.

**Задача:** расширить `LEVEL_THRESHOLDS` минимум до уровня 30 (новые пороги по `steps_total_used`). Требует **balance design** — подобрать кривую порогов для L13-L30 на основе реального темпа ходьбы (как калибровались L1-L12). Возможно вынести таблицу в data-модуль (аналогично `skill_training_data` / `adventure_data`).

**Связанное:** при расширении — проверить `level.py:calculate_level_from_total_used_steps` (итерирует THRESHOLDS, экстраполяции нет), CharLevel skill-allocation на новых уровнях, status_bar / web рендер. Veteran-триумф и seal Progression закроются автоматически по достижении новых уровней (метрика читает `state.char_level.level` напрямую).

**Приоритет:** отложено — нет немедленной потребности (игрок на L10-12), нужен вдумчивый balance.

---

### 4.65. Drop-modifier: буст шанса нужного типа по luck `[M / M / ✅ done 29.05.2026, 0.2.6l]`

**✅ Реализовано (29.05.2026, 0.2.6l).** `item_type()` переведён с «5 кубиков max» на взвешенную выборку (`random.choices`); quirk «ничья → None» убран (тип всегда валиден). Веса = base (рюкзак 5 / прочие 19) + относительный luck-буст: худший слот (`max_gap`) → полный `current_luck`, остальные `luck × gap / max_gap`; `max_gap=0` → база. Нужность по ГРЕЙДУ (`5 − best_owned_tier`), кольца R2 (худший из 2 надетых пальцев, инвентарь игнор). Хелперы `_item_grade_tier` / `_best_owned_tier` / `_type_gap` / `_type_weights` + константы `_DROP_TYPES`/`_BASE_TYPE_WEIGHTS`/`_GRADE_TIER`. **Тесты:** +19 (`test_drop_modifier.py`) + 5 обновлено (item_type не None, backpack pre-gate → mock `drop.choices`). 1482 passed, mypy 0. Усиление — 4.66 (мульти-параметр).

**Soft-pity / completion-incentive.** Смещает распределение ТИПОВ дропа к тем, которые игроку нужнее (пустой слот / низкий грейд), пропорционально `current_luck`. Стимул качать luck = быстрее закрывать/апгрейдить экипировку. Связана с **4.19 (Pity system)** — разные оси (4.19 — серия неудач; 4.65 — владение/грейд), могут сосуществовать или слиться.

**Финализированный дизайн (29.05.2026):**

| Решение | Выбор |
|---|---|
| Где | Только `drop.item_type()` (выбор ТИПА). Grade-гейт «выпадет ли что-то» НЕ трогаем — меняем только распределение типов. |
| Механизм | `item_type()` переходит с «5 кубиков max» на **взвешенную выборку** (`random.choices(types, weights)`) — иначе «18%+luck%» не выразить. Попутно уходит quirk «ничья кубиков → None» (≈2.5% подтверждённых дропов сгорало). Пре-гейт рюкзака 5% (4.51) встраивается как базовый вес. |
| База весов | backpack 5, остальные 5 типов по 19 (≈ текущее распределение). |
| «Нужность» слота | По ГРЕЙДУ (не quality). Тиры: empty=0, C=1, B=2, A=3, S=4, S+=5. Для типа берём **лучший в наличии** (equipment + inventory); `gap = 5 − best_owned_tier`. |
| **Кольца (2 слота)** | **Вариант R2:** gap по **худшему из двух НАДЕТЫХ пальцев** (пустой палец = worst). Стимул заполнить оба finger-слота. (Отличается от single-slot basis «лучший в наличии» — намеренно, т.к. 2 слота.) |
| Формула буста | **Относительная** (худший слот → ПОЛНЫЙ luck): `max_gap = max(gap по всем типам)`; `boost_type = luck × gap_type / max_gap`; `weight = base + boost`; ренорм. Если `max_gap=0` (всё S+) → буста нет. |
| luck | **Сырой** `current_luck` (без cap) — его для этого и качают. Cap — опционально позже если перекос. |
| Кривая gap→frac | **Линейная** по тирам (через max_gap нормировку). |

**Почему относительная (а не абсолютная дистанция):** точно отражает оба сценария игрока — (а) пустой слот + A-grade: пустой = худший → полный luck, A → часть; (б) A-grade единственный не-S+: A = худший → полный luck. Абсолютная дала бы A всегда ~0.4·luck и в (б) не совпала бы с «полный буст».

**Примеры (luck=30, база backpack 5 / типы 19):**
- *Нет рюкзака, шлем A, остальное S+:* backpack gap5 → +30 (вес 35, **24.6%**), helmet gap2 → +12 (вес 31, 21.8%), S+ типы 19 (13.4% каждый).
- *Шлем A единственный не-S+:* helmet gap2, max_gap=2 → +30 (вес 49, **37.7%**), S+ типы 14.6%, backpack 3.8%.

**Реализация (эскиз):** `drop.item_type()` → построить dict весов (base + boost по формуле), `random.choices`. Helper `_type_gap(state, item_type)` (best-owned для single-slot; worst-of-2-equipped для ring). `current_luck` уже есть. Тесты: gap по грейду/empty, ring R2, относительный буст (worst→full), max_gap=0 → base, MC-проверка итоговых % на примерах.

**Зависимость:** усиливает 4.51, но не блокирует. Пересмотреть вместе с 4.19. NB: type-boost не зависит от грейда, доступного в текущем adventure (всегда дистанция от S+) — сознательное упрощение (решено 29.05.2026).

---

### 4.66. Мульти-параметрные предметы (несколько характеристик) `[L / L / todo (отложено, 29.05.2026 — выделено из 4.51)]`

**⚠️ Большая отложенная задача (low priority).** Сейчас предмет несёт **ровно одну** характеристику: item-dict `characteristic: [одно]` + `bonus: [одно]`, `equipment_bonus` читает `[0]`. Эта задача — позволить предмету иметь **несколько** статов одновременно (напр. рюкзак: +6 слотов И +N stamina; или кольцо +luck +energy).

**Скоуп (большой — правит весь item-стек):**
- Item-модель: `characteristic`/`bonus` → список пар (или dict `{char: bonus}`); миграция legacy (одна пара).
- `equipment_bonus` агрегаторы (5 функций) — суммировать по всем характеристикам предмета.
- `drop.py` — генерация предметов с 1..N характеристиками (вероятность доп-стата?).
- `forge` crafting — как комбинировать мульти-стат предметы (avg по каждой? identity-ключ?).
- Loadout-оптимизатор (4.63) — предмет ценен по нескольким осям, current greedy-by-one-char ломается.
- Display (CLI + web) — показывать все статы.
- TypedDict / 1.6 (Items as dataclass, rejected) — возможно пересмотреть.

**Разблокирует:** «рюкзак + stamina» (4.51 V2), богатые предметы вообще. **Зависимость:** независима, но трогает много кода — делать осознанно, когда захотим глубины в экипировке.

---

### 4.67. Streak decay — мягкое затухание стрика вместо обнуления `[M / M / todo (нужно решить модель + баланс, 17.06.2026)]`

**Идея (обсуждение 17.06.2026):** сейчас `daily_bonus` (стрик дней с 10k+ шагов) при пропуске **жёстко сбрасывается в 0** — один пропущенный день стирает недели прогресса. Хочется смягчить: при пропуске **не обнулять, а уменьшать** стрик. Снимает фрустрацию, лучше ложится на cozy-тон игры. Классическая боль, решаемая в индустрии (Duolingo Streak Freeze, Habitica HP-decay и т.п.).

**Текущая механика (точка правки — одна строка):** `functions.py:today_steps_to_yesterday_steps` на смене дня: вчера ≥ 10k → `daily_bonus += 1`, иначе `daily_bonus = 0`. `daily_bonus` даёт **двойной бонус** — `+daily_bonus %` к шагам И `+daily_bonus` к макс. энергии (`functions.py:265-266`, `compute_energy_max`), **без cap'а**. Отдельно `daily_streak_record` (monotonic max) питает триумф **On Fire** (4.62.1.9 — «макс дней ПОДРЯД с 10k+»).

**Рассмотренные модели штрафа за пропуск** (поведение на примере стрика 30 — пропусков до обнуления):

| Модель | Формула | Стрик 30 | Характер |
|---|---|---|---|
| Жёсткий сброс (сейчас) | `= 0` | 1 | строго |
| Линейный −1 | `-= 1` | ~30 | очень липко, нужен cap |
| **−⅓ пропорц.** | `= floor(s·0.67)` | ~8 | мягко, самомасштабируется |
| **−½ пропорц.** | `= floor(s/2)` | ~5 | сбалансированно, scale-invariant |
| **Ускоряющийся** | −1,−2,−4… за каждый пропуск подряд (reset при возврате) | ~5 (1-й день всего −1) | «умный»: щадит разовый срыв, рушит заброс |
| Grace + сброс | N бесплатных пропусков, потом 0 | — | = Streak Freeze (4.36) |
| Чекпоинты-полы | падает до последнего «замка» (кратно 7/10) | 30→20 | геймно |

**Предварительный фаворит (НЕ решено):** пропорциональный **−½** (простой, честный, самоограничивающийся) либо **ускоряющийся** (лучшая семантика «прости разовый срыв, накажи заброс»). Финальный выбор + числа — после балансового прохода (возможно мини-симулятор как для pity 4.19).

**Что нужно решить / учесть (для ЛЮБОЙ не-жёсткой модели):**
1. **Cap на `daily_bonus`.** Сейчас безлимит + двойной эффект — при «не-обнулении» большой бонус становится липким. Пропорц./ускоряющийся гасят это сами, линейный −1 — нет. Решить потолок (напр. 50/100) или оставить self-limiting.
2. **Отдельный consecutive-счётчик для On Fire.** Любая модель кроме жёсткого сброса ломает «дней ПОДРЯД» → завести настоящий consecutive-counter именно для триумфа, а `daily_bonus` сделать «momentum». Правка в 4.62.1.9 / `daily_streak_record`.
3. **Округление / пол 0** (floor, не уходить ниже 0).

**Связь с другими задачами:** дополняет (не заменяет) **4.36 Streak Freeze** — freeze просто пропускает применение штрафа в защищённый день. Альтернатива отклонённой **4.35** (Exponential Daily Bonus). Трогает триумф **On Fire** (4.62.1.9).

**Скоуп реализации (когда выберем модель):** правка `today_steps_to_yesterday_steps` + (опц.) cap-helper + отдельный consecutive-счётчик в `StepsState` с round-trip (3 формата) + правка On Fire metric + тесты (декей по выбранной модели, пол 0, cap, consecutive-счётчик не ломается) + changelog. Display CLI/web: `daily_bonus` уже показывается; решить, показывать ли «стрик упал N→M».

### 4.68. Daily bonus — same-day активация (эффективный стрик) `[M / S / done (17.07.2026, 0.2.7h)]`

**Проблема (замечена игроком 17.07.2026):** бонус за 10k+ шагов активировался только **на следующий день** — инкремент `daily_bonus` жил исключительно в rollover (`today_steps_to_yesterday_steps`: вчера ≥ 10k → +1). Прошёл 10k сегодня — эффект получишь завтра. Нелогично: награда должна включаться в момент достижения.

**Реализовано (17.07.2026, 0.2.7h) — derived «эффективный стрик» (вариант 2 из 2 рассмотренных):**
- `bonus.effective_daily_bonus(state) = state.steps.daily_bonus + (1 if steps.today >= DAILY_BONUS_THRESHOLD else 0)` — хранимое поле мутируется ТОЛЬКО на rollover (как раньше), сегодняшний вклад — pure computed из `steps.today`. Прошёл 10k сегодня → +1% шагов и +1 energy max **сразу**; на rollover live +1 «запекается» в хранимый стрик — значение непрерывно через полночь. Не прошёл 10k — на rollover сброс в 0 (обнуление сохранено, decay — отдельная 4.67).
- **Почему derived, а не хранимый флаг «сегодня начислено» (вариант 1):** стрик завершённых дней — исторический факт (обязан храниться), сегодняшний вклад — вычислим из `steps.today` (хранить = дублировать состояние + инвариант на каждый из ~5 каналов ввода шагов + участие в STALE-роллбеках двух конкурентных писателей CLI/web). Прецеденты паттерна в проекте: `compute_energy_max` (4.48.4.1), `_effective_xp` (4.27).
- Потребители переведены на effective: `daily_steps_bonus`, `compute_energy_max`, CLI status_bar «Daily 🔋» + char_info, web «📈 Бонусы» (context-key `daily_bonus_effective`). Rollover/save-формат/On Fire не тронуты (рекорд догоняет на rollover без потерь). Литерал 10000 в rollover заменён константой `DAILY_BONUS_THRESHOLD`.
- **Тесты:** 7 новых (порог 9999/10000, нулевой стрик первый день, непрерывность через rollover, сброс, live-вклад в energy max) + 5 существующих обновлены под новую семантику. 1551 passed, mypy чисто.

#### 4.68.1. Стрик в Stats (CLI + web) `[M / S / done (17.07.2026, 0.2.7i)]`

**Проблема:** daily-бонус невидим — вшит в тоталы Steps/Energy, детали в свёрнутых «📈 Бонусах»; момент same-day активации (4.68) проходил незамеченным. Единственная механика с ежедневным «использовать или потерять» не работала как мотиватор.

**Реализовано (финальный дизайн после live-итерации):** web Stats — компактная `🔥 Streak: N day(s)` ПОСЛЕ Level, только при активном стрике (`days > 0`), без деталей; вся детализация («до бонуса X шагов» / «N дн ✓ +N% 🏃 · +N 🔋») — новая строка в «📈 Бонусах». CLI — детальная строка между Energy и Money в status_bar (места хватает). N = `effective_daily_bonus` в обоих состояниях (до порога равен хранимому стрику). `streak_view` = {days, active, remaining} в context. Реализует идею отклонённой 4.3 («🔥 N дней подряд» как мотиватор) без нового поля. 5 тестов (CLI оба состояния; web: компакт при активном / скрыт при нулевом / детали в Бонусах). 1556 passed.

### 4.69. Новый интерфейс (v2) — красивый UI для iPhone и браузера `[H / L / in progress (01.12.2026)]`

**Зачем:** текущий web — одна длинная страница на Pico.css со сворачиваемыми секциями: функционально полная, но выглядит как админка. Цель — игровой интерфейс, одинаково удобный на iPhone и в обычном браузере. Стиль выбран 01.12.2026 по макетам из ChatGPT: яркий мультяшный (`design/a2be9146-4637-4a74-a9a4-d12c0c2dee82.png`); остальные пять стилей (`design/29504f44-….png`) отклонены.

**Принципы:**
- Новый интерфейс живёт РЯДОМ со старым, по другому адресу (`/v2`), на тех же данных и endpoint'ах. Старый (`/`) остаётся рабочим, пока новый не покроет всё.
- Графика генерируется постепенно: у каждой картинки заглушка, файл подключается по имени из `web/static/v2/img/` без правок кода (`README.md` там же — имена и размеры).
- Игровая логика не дублируется: v2 — только шаблоны + display-хелперы поверх `_dashboard_context`.

#### 4.69.0. Главный экран `/v2` `[H / M / done (01.12.2026, 0.2.7n)]`

Шапка (логотип + титул), карточка статистики, карточки активных сессий (таймер + полоса, нажатие → модалка), плитки локаций 3×2, нижние вкладки; ввод шагов, уведомления о завершении, баннер находки, несобранные триумфы, предупреждение о поломке. От 900px — две колонки. Плитки/вкладки ведут в секции старого интерфейса (`/#work`; секция раскрывается через `openHashSection`). Шестая плитка — «Экипировка» (на макете «Триумфы» — они уже есть во вкладке «Достижения»).

**Архитектура:** страница помечает HTMX-запросы заголовком `X-2Walks-UI: v2` (`hx-headers` на `<body>`) → `_render_dashboard_or_stale` подменяет `_status_fragment.html` на `v2/_home_fragment.html`. Хелперы в `web/main.py`: `_is_v2_request`, `_v2_asset`, `_v2_pct`, `_build_v2_sessions`, `_build_v2_home_view`, route `dashboard_v2`. Общий JS → `_scripts.html`, модалки сессий → `_session_modals.html` (подключаются обоими интерфейсами).

**Проверено:** 30 автотестов + вручную в Chrome (ширина 390 и 340 px, широкое окно): ввод шагов, модалка сессии, dismiss баннера (ответ — v2-фрагмент), переход в `/#work` и возврат «Назад». **Не проверено на реальном iPhone** — первый прогон за пользователем.

#### Сводка шагов (обновлять по мере работы)

| № | Шаг | Объём | Статус |
|---|---|---|---|
| — | Выбор стиля (6 макетов из ChatGPT) | S | ✅ done |
| 4.69.0 | Главный экран `/v2` + общий JS/модалки + документация | M | ✅ done (0.2.7n) |
| 4.69.4 | Проверка на iPhone и правки по итогам | S | ✅ done (0.2.7o) — пользователь открыл с локального сервера: «всё работает»; вёрстка, отступы и значки поправлены по его замечаниям |
| 4.69.1.1 | Графика: 6 плиток локаций | S | todo (генерирует пользователь) |
| 4.69.1.2 | Графика: фон + портреты для карточек сессий | S | todo |
| 4.69.1.3 | Графика: значки статистики и вкладок, логотип | S | значки ✅ done (вкладки 0.3.0g, статистика и служебные 0.3.0l); логотип — todo |
| 4.69.1.4 | Графика: типы предметов, значки сообщений, значок приложения | S | todo (генерирует владелец) |
| 4.69.2.0 | Каркас для экранов: адреса `/v2/<экран>`, общая шапка/вкладки/«Назад», общие стили списков и форм | M | ✅ done (0.2.7p) |
| 4.69.2.1 | Экран «Работа» | S | ✅ done (0.2.7p) — проверен в Chrome и владельцем на iPhone |
| 4.69.2.2 | Экран «Приключение» + дорожка «туда и обратно» + кнопка с ценой | S | ✅ done (0.2.7q) — проверен в Chrome, на iPhone не открывался |
| 4.69.2.3 | Экран «Спортзал» (24 навыка в 7 группах) | M | ✅ done (0.2.7r) — проверен в Chrome, на iPhone не открывался |
| 4.69.2.4 | Экран «Банк» (7 операций) | M | ✅ done (0.2.7s) — проверен в Chrome, на iPhone не открывался |
| 4.69.2.5 | Экран «Инвентарь» | M | ✅ done (0.2.7t) — проверен в Chrome, на iPhone не открывался |
| 4.69.2.6 | Экран «Экипировка» + подбор и наборы (Loadout) | L | ✅ done (0.2.7u) — проверен в Chrome, на iPhone не открывался |
| 4.69.2.7 | Экран «Кузница» (ремонт + крафт с предпросмотром) | L | ✅ done (0.2.7v) — проверен в Chrome, на iPhone не открывался |
| 4.69.2.8 | Экран «Персонаж» (уровень, очки навыков, бонусы) | M | ✅ done (0.2.7w) — проверен в Chrome, на iPhone не открывался |
| 4.69.2.9 | Экран «Достижения» (61 триумф, печати, титулы) | L | ✅ done (0.2.7x) — проверен в Chrome, на iPhone не открывался |
| 4.69.3 | v2 становится главным (`/`), старый → `/classic` | S | ✅ done (0.2.7z) — экраны на коротких адресах `/<экран>` |
| — | Значок игры: герой в красной куртке (домашний экран iPhone, вкладка браузера) | S | ✅ done (0.3.0n) |
| — | «Спортзал»: таблицы в строке навыка – слоты рюкзака, шаги на 1% износа (Neatness), шаги до уровня («Обучение») | S | ✅ done (0.3.0o) – в Chrome, на iPhone не открывались |
| — | Кнопка «Обновить данные» в шапке главного (для игры, открытой с домашнего экрана) | S | ✅ done (0.3.0o) – нажатие проверено в headless Chrome, на iPhone нет |
| — | Экран «Журнал» (`/journal`): последние события по дням, фильтр, «Показать ещё», отметка «новое» на устройстве, точка на шестерёнке | M | ✅ done (0.3.0o) – в headless Chrome, на iPhone нет |
| — | Приключения: пока находка ждёт решения, прогулку не начать (плитка серая со значком предмета, «Начать» неактивна; правило и в старом интерфейсе, и в консоли) | S | ✅ done (0.3.0o) – в headless Chrome, на iPhone нет |
| 6.62, 6.63 | Мелкие замечания двух ревью 22.12.2026 | S | todo, по ходу |
| 6.34 | Мелкие замечания из ревью главного экрана | S | todo, по ходу |

Объём: S — до половины рабочей сессии, M — одна сессия (как главный экран 01.12.2026, вместе с ревью), L — полторы-две. Оценка грубая; уточнять после 4.69.2.1 — первый экран покажет реальную скорость на готовом каркасе.

#### 4.69.1. Графика `[M / S / todo]`
Генерируется в едином стиле (шаблоны запросов и сцены — `docs/web_v2.md`, раздел «Графика»; имена файлов — `web/static/v2/img/README.md`). Не блокирует разработку: без файла работает заглушка.
- **4.69.1.1** — 6 плиток локаций.
- **4.69.1.2** — фон страницы + портреты для карточек сессий (4 вакансии, спортзал, приключение, кузница).
- **4.69.1.3** — значки статистики (5), вкладок (4), логотип. _Сделано: вкладки — 0.3.0g; ресурсы (энергия, деньги, уровень, серия, Speed, Luck, время), десять вещей на продажу и двенадцать служебных значков — 0.3.0l, три листа из ChatGPT 20.12.2026 (опыт и запрос — `docs/web_v2.md`, «Листы значков»). Осталось: логотип (кроссовок в шапке и на странице входа — серый эмодзи)._
- **4.69.1.4** — что ещё рисовать (обсуждено с владельцем 20.12.2026, запрос для первого листа ему выдан, картинка не приходила):
  - **✅ 26.12.2026, 0.3.0t:** лист 3 × 3 получен (`design/raw/21221ccb-….png`). Взяты ровные батарейка и замок, подарок (🎁), ожерелье, футболка, кольцо, кроссовок и рюкзак (перекрашен в оранжевый). Шлем (панама) не взят – остался нарисованный кодом; бронзовый значок `junk-badge` в лист не входил. Остаётся из списка ниже: шлем, бронзовый значок, значки заголовков сообщений, кроссовок в шапке, слот «Ноги».
  - **✅ 26.12.2026, 0.3.0u:** второй лист 4 × 3 (`design/raw/3c9ab147-….png`): 11 значков навыков «Спортзала» установлены, заодно закрыты значки заголовков сообщений (карта, завод, гантель). Рыцарский шлем с этого листа тоже установлен (решение владельца). Остаётся: бронзовый значок, куртка «Надеть», свиток журнала, кроссовок в шапке, слот «Ноги».
  - **✅ 26.12.2026, 0.3.0v:** третий лист 4 × 3 – все 12 установлены (окно сессии, свиток, куртка, корзина, рассвет, ключ, коробка, потёртая монета, бронзовый значок). Остаётся: кроссовок в шапке, медаль «Деньги» и плитка «Банк» без $, слот «Ноги», портрет героя.
  - **Лист 3 × 3 «типы предметов»:** шлем, ожерелье, футболка, кольцо, кроссовок, рюкзак (сейчас `item-*.svg`, нарисованы кодом) + батарейка, нарисованная стоя (на замену наклонной, если выйдет лучше — поворотом её не выпрямить), старинный значок в бронзе (нынешняя золотая медаль `junk-badge` похожа на монету-деньги), подарочная коробка (🎁 «Найдена находка»).
  - **Решение владельца 20.12.2026 – перерисовать ровными, когда освободится лимит ChatGPT:** значок энергии (батарейка сейчас наклонная) и замок (нарисован с небольшим наклоном, корпус перекошен). Оба просить в запросе «строго вертикально, вид спереди, без наклона и без перспективы» – поворотом готовый рисунок не выпрямить (пробовали с батарейкой: крышка и молния остаются кривыми). Батарейка уже стоит в списке листа выше; замок добавить в тот же лист вместо подарочной коробки или десятой ячейкой. После генерации – сравнение «было – стало» в настоящем размере на кремовом, тёмном и синем фоне, до замены в игре.
  - **Значки заголовков сообщений:** 🗺 «Приключение пройдено», 🏭 «Смена завершена», 🏋 «Тренировка завершена», 🧥 на кнопке «Надеть»; в окне сессии — ⏱ ⏳ 📅 🏁. Гантель и молот можно вырезать из готовых плиток.
  - **Значок приложения** — ✅ сделано в 0.3.0n (22.12.2026): герой в красной куртке по пояс на фоне неба и холмов, картинка из ChatGPT (`design/raw/c156ce86-….png`; сравнение — `design/app-icon-compare.png`); `apple-touch-icon.png` 180 × 180 и новый `favicon.png` 96 × 96 для вкладки браузера, подключены во всех трёх каркасах страниц. Вариант «со спины» не генерировался — владелец выбрал первый. После выкладки значок на телефоне удалить и добавить заново. Запросы и образцы стиля — `design/for-chatgpt/`. Следующий шаг — кроссовок в шапке (белый с красной вставкой, как у героя; запрос выдан владельцу).
  - **Слот «Ноги»** — низкий приоритет, слот пустой.
- Картинки для экранов локаций — в рамках соответствующего 4.69.2.N.

#### 4.69.2. Экраны локаций в новом стиле `[H / L / todo]`
Каждый экран — свой адрес и свой фрагмент; плитка/вкладка переключается со старой секции на новый экран по мере готовности. Логика не переписывается — используются существующие endpoint'ы и view-билдеры (`work_vacancies`, `adventure_view`, `gym_skills`, `bank_view`, `inventory_view`, `equipment_view`, `loadout_view`, `forge_view`, `triumphs_view`). После каждого экрана — код-ревью + BMAD + ручная проверка в браузере.

- **4.69.2.0. Каркас** `[M / ✅ done 01.12.2026, 0.2.7p]` — _сделано: `_V2_SCREENS` + заголовок `v2:<экран>`, `v2/shell.html`, общие `_macros` / `_notices` / `_tabbar`, шапка с «‹» и полоской ресурсов, чипы выбора часов, фильтр `v2money`, быстрый переход через `/status` при свежей синхронизации (`_V2_SYNC_FRESH_SEC = 60`). Рецепт нового экрана — `docs/web_v2.md`, «Как добавлять и менять»._ Исходная постановка: адреса `/v2/<экран>`; сервер должен знать, с какого экрана пришло действие, чтобы вернуть нужный фрагмент (вероятно — значение заголовка `v2:work`); общая шапка, вкладки с подсветкой активной, кнопка «Назад»; общие стили для списков, карточек, форм, кнопок с ценой; место для ошибки действия. Сюда же — решение по формату денег (6.34.6).
- **4.69.2.1. Работа** `[S / ✅ done 01.12.2026, 0.2.7p]` — _сделано: `/v2/work`, вакансии-аккордеон, чипы 1…8 + «Max», итог варианта, «Начать смену» / «Добавить к смене»; вместо кнопки на каждый час — выбор + одна кнопка (2 нажатия в типичном случае)._ Исходная постановка: 4 вакансии, почасовые кнопки + «Max», форма «добавить часы» при активной смене. Первый экран на каркасе — образец для остальных.
- **4.69.2.2. Приключение** `[S / ✅ done 01.12.2026, 0.2.7q]` — _сделано: `/v2/adventure`, прогулки-аккордеон (цена, шансы по грейдам, «пройдено раз», кнопка «Начать» с ценой), запертые с прогрессом разблокировки; идущая прогулка — карточка с таймером + дорожка «туда и обратно» (`_v2_journey` ↔ `journeyState`, пороги 45/55%) + шансы; общий макрос `ui.price_button`. Без `hx-confirm` (цена на кнопке, два нажатия). Картинки: `adventure-<прогулка>`, `adventure-walker`. Выбор маршрута (подлокации) — отдельная задача 4.70; место под него — раскрытая прогулка._
- **4.69.2.3. Спортзал** `[M / ✅ done 01.12.2026, 0.2.7r]` — _сделано: `/v2/gym`, семь групп (`_V2_GYM_GROUPS`: Тело / Экономия шагов / Экономия энергии / Деньги / Банк / Кузница / Прочее), заголовок группы с числом навыков и зелёной точкой «можно тренировать», строка навыка с уровнем и ценой в одну строку (нехватка красным), раскрытие → описание + «Тренировать до N ур.» с `hx-confirm`; максимум 30 — «макс»; при идущей тренировке кнопки скрыты, прогресс продублирован в заголовке группы («Тренируется: навык → уровень», голубая плашка со временем и процентом, полоса) и в строке навыка; запоминание группы в `localStorage` (`data-remember`). Решения владельца: названия навыков не переводить, подтверждение оставить._
- **4.69.2.4. Банк** `[M / ✅ done 02.12.2026, 0.2.7s]` — _сделано: `/v2/bank`, две карточки (депозит, кредит): ставка, сумма, «≈ ±N $ в день», у депозита «заработано за всё время», у кредита лимит с полосой занятой части; в карточке кнопки операций, формы свёрнуты по умолчанию и раскрываются по нажатию (поле суммы, быстрые суммы 25% / 50% / «Всё» — только подставляют число, кнопка с суммой); невозможная операция — серая кнопка; «Всё» уходит на `*_all` и забирает копейки; закрытое состояние со ссылкой в Спортзал на группу «Банк». Решения владельца: подтверждение только у «Взять кредит», живого счётчика процентов нет, названия навыков английские._ Исходная постановка: депозит и кредит, 7 операций, подтверждения со ставкой, закрытое состояние.
- **4.69.2.5. Инвентарь** `[M / ✅ done 02.12.2026, 0.2.7t]` — _сделано: `/v2/inventory` с нижней вкладки; предметы строками (значок, название, бонус, качество, цветная плашка грейда), чипы-фильтр по типу и сортировки «Новые» / «Грейд» / «Тип» / «Качество» на стороне браузера (запоминается только сортировка); цена продажи в каждой строке; качество цветное, с двумя знаками, столбиком; кнопка «Дубли» — кандидаты на продажу (пара для крафта дублем не считается); раскрытая строка — сравнение с надетым, «Надеть» (кольцо — два пальца), «Продать · цена» с подтверждением; пометка сломанного; заполнение инвентаря полосой; плашки находок ведут на этот экран. Решения владельца: по умолчанию порядок получения, массовая продажа не нужна, названия характеристик английские._ Исходная постановка: группы по типу, сортировка, «Надеть» / «Продать», кольца на два пальца, находка при полном инвентаре.
- **4.69.2.6. Экипировка + Loadout** `[L / ✅ done 02.12.2026, 0.2.7u]` — _сделано: `/v2/equipment`, один экран с тремя вкладками. «Слоты»: восемь строк в стиле инвентаря, раскрытие → список кандидатов из инвентаря с вердиктом и своей кнопкой, «Снять»; точка «есть что надеть»; сводка бонусов экипировки сверху. «Подбор»: четыре характеристики → предпросмотр предметами → «Применить». «Наборы»: сохранить, надеть с предпросмотром, удалить. Решения владельца: слот «Ноги» не скрывать, показывать серым; подтверждений на «Снять» / «Заменить» нет, кроме предупреждения о вместимости при смене рюкзака (механика не меняется)._ Исходная постановка: 8 слотов с заменой из списка, снятие; автоподбор с предпросмотром; наборы (сохранить / загрузить с предпросмотром / удалить).
- **4.69.2.7. Кузница** `[L / ✅ done 03.12.2026, 0.2.7v]` — _сделано: `/v2/forge`, вкладки «Ремонт» и «Крафт». Ремонт: все предметы ниже 100, изношенные сверху, сортировка по качеству / грейду, «Только надетые», пометка дублей; форма с «−» / «+», быстрыми значениями и «Макс», цена и итоговое качество меняются вместе с процентом. Крафт: карточка на группу, выбор двух предметов галочками, предпросмотр, подтверждение. Идущая операция: карточка с таймером, списки видны, кнопка «Забрать». Решения владельца: ремонт понемногу (поле не на максимуме), подтверждение у обеих операций, предпросмотр крафта оставить, игрок сам выбирает пару из всех предметов группы._ Исходная постановка: ремонт (процент + «Макс»), крафт в два шага с предпросмотром, активная операция с таймером, закрытое состояние.
- **4.69.2.8. Персонаж** `[M / ✅ done 03.12.2026, 0.2.7w]` — _сделано: `/v2/character` с нижней вкладки; уровень с «до следующего: N шагов», очки навыков с подтверждением, таблицы «источник → вклад → итог» для шагов, энергии, Speed, Luck и восстановления энергии, серия дней с полосой и рекордом, статистика. Счётчик нераспределённых очков на вкладке — только на главном. Решения владельца: порядок блоков как в старом интерфейсе, подтверждение оставить, статистику добавить, счётчик только на главном._ Исходная постановка: уровень и прогресс, распределение очков навыков, разбивка бонусов шагов и энергии, серия дней с деталями.
- **4.69.2.9. Достижения** `[L / ✅ done 04.12.2026, 0.2.7x]` — _сделано: `/v2/triumphs` с нижней вкладки; сводка (очки, собранные ступени, печати, «Собрать все» с подтверждением), закреплённые, вкладки «Все» (категории), «Несобранные», «Печати»; ступени точками, полоса до следующей, закрепление, сбор по одной ступени; пересчёт по истории внизу. Плашка на главном ведёт на «Несобранные». Решения владельца: сбор по одной, подтверждение у «Собрать все», без фильтра «близко», закреплённые не на главном, названия английские, с главного — сначала посмотреть._ Исходная постановка: 10 категорий, 61 триумф, закрепление (до 3), сбор по одному и всех, печати и титулы, backfill.

#### 4.69.3. Переключение по умолчанию `[L / S / ✅ done 04.12.2026, 0.2.7z]`
_Сделано: новый интерфейс на `/`, экраны — на коротких адресах `/<экран>` (`/bank`, `/gym`, …; решение владельца — сразу, без промежуточного `/v2/…`), старый — на `/classic` (без плашки «это старый интерфейс» и без срока удаления — решения владельца). Прежние `/v2` и `/v2/<экран>` перенаправляют (302) на новые — закладки и ярлык на телефоне работают; ярлык на `/` теперь открывает новый. Маршруты экранов регистрируются циклом по `_V2_SCREENS`, явно (не шаблоном `/{screen}`). В шаблонах нового интерфейса не осталось ссылок на старые секции; механизм `openHashSection` / `/classic#секция` оставлен для старого интерфейса._ Исходная постановка: когда v2 покроет все разделы — сделать его главным (`/`), старый перенести на `/classic`, обновить иконку на домашнем экране iPhone, убрать из v2 ссылки на старые секции и `openHashSection`.

#### 4.69.5. Удалить старый интерфейс `[L / M / todo — по решению владельца]`
Старый интерфейс (`/classic`, `dashboard.html`, `_status_fragment.html`) оставлен без срока. Когда владелец решит, что он не нужен: удалить шаблоны и маршрут, перенаправить `/classic` на `/`, убрать ветку «без заголовка X-2Walks-UI → старый фрагмент» из `_render_dashboard_or_stale`, переписать тесты, которые проверяют старую разметку.

#### 4.69.6. «Персонаж»: график шагов по дням `[M / M / todo (идея владельца 11.12.2026)]`
На экране «Персонаж» (`/character`, `_build_v2_character_view`, `v2/_character_fragment.html`) показать график: сколько шагов пройдено в каждый день. Постановка владельца – одной фразой, детали не обсуждались; начинать с вариантов и картинок.

**Откуда брать числа.** Готового «шаги за день» в сохранении нет (есть только сегодняшнее `steps.today` и общий счётчик `steps.total_walked`). Источник – журнал `steps_log` (каждый ввод шагов со временем): шаги за день = максимум записей этого дня. Сейчас журнал читается только за один день (`StepsLogRepo.for_day` / `storage.steps_for_day`) – понадобится чтение за период (через `storage`, за текущего игрока) и запас на случай, когда таблица недоступна. Экран открывается без ожидания таблицы (`GET /status`), поэтому читать журнал на каждом открытии нельзя: либо хранить короткую сводку «день → шаги» в сохранении (дописывать на смене дня; прошлые дни один раз заполнить из журнала), либо держать её в памяти сервера по игроку и обновлять на `/reload`.

**Уточнение владельца (11.12.2026):** один день – одна отметка (точка или столбик), периоды – последние 30 и 90 дней (переключатель). График внутри одного дня не нужен.

**Что решить с владельцем:** точки или столбики (показать оба варианта картинками; на 90 дней при ширине 340 px столбик выходит около 3 px – проверить, что читается), линия порога серии 10 000, подписи (среднее, лучший день, всего за период), показывать ли сегодняшний неполный день, место на экране (рядом с «Шаги на сегодня» или с «Серия дней» / «Статистика»), что показывать за дни без записей (ноль или пропуск).

**Оформление.** График рисовать кодом (SVG с сервера, без библиотек), обязан читаться на 340 px. Старый интерфейс и CLI – не трогать, если владелец не попросит.

#### 4.69.7. Заменить знак доллара на свою игровую валюту `[M / M / todo (идея владельца 20.12.2026)]`
Сейчас деньги в игре пишутся со знаком настоящей валюты: «213.59 $», «2.24 $/ч», цены, банк, сообщения. Совет со стороны (друг владельца): знак реальных денег в игре лучше не использовать. Владелец согласен; на что менять – решить в начале задачи, с вариантами и картинками.

**Что уже сделано без этой задачи.** Значок денег (`icon-money`) с 0.3.0l без знака доллара – золотая монета со звездой из набора `design/raw/427046d3-….png` (20.12.2026). Она же – кандидат на знак после числа. Мешок с «$», мешок без знака и стопка монет лежат запасными в `design/icon-alternates/`.

**Варианты для обсуждения (не выбраны):** слово («монет», «зол.»), свой знак-картинка после числа (та же монета, что в значке), придуманный символ, число без знака рядом со значком монеты. Проверить на узких местах: плашка депозита на плитке «Банк», кнопка с ценой, строки ставок на «Работе» («$/ч»), цена предмета в строке Инвентаря – слово длиннее знака и может не поместиться на 340 px.

**Объём.** Знак встречается примерно в 26 файлах кода и шаблонов (в шаблонах – около 70 строк), плюс тесты, которые сверяют текст. Единые точки форматирования – `functions_02.format_money` и фильтр `v2money`, но во многих местах «$» дописан рядом руками – пройти все. Затронуты оба интерфейса, CLI, тексты достижений и отчёта «пока тебя не было», подтверждения (`hx-confirm`), документация. Внутренние имена (`money`, поля сохранения, история) не менять – только то, что видит игрок. Решить отдельно: менять ли в старом интерфейсе и CLI или только в новом.

#### 4.69.4. Проверка на iPhone `[H / S / done (01.12.2026, 0.2.7o)]`
Главный экран проверен только в Chrome на Mac. Задеплоить, открыть `/v2` в Safari на iPhone и с домашнего экрана: шрифт, отступы под «чёлку» и нижнюю полосу, нажатия, ввод шагов (клавиатура, зум), модалки, переход в старый интерфейс и «Назад». Правки по итогам — до начала 4.69.2.0, чтобы не размножить ошибки на все экраны.

**01.12.2026, по двум скриншотам с iPhone (0.2.7o):** экран не помещался (≈870 pt при ≈625 доступных с двумя сессиями) → уплотнена карточка статистики, Деньги + Серия в одной строке, компактные сессии в два столбца при 2+, плитки 3:2, подложка под вкладками, деньги через пробел. Замерено в Chrome на 393×709: помещается с 0 / 1 / 2 сессиями. **Осталось на устройстве:** ввод шагов (клавиатура, зум), модалка сессии, «Назад» из старого интерфейса, запуск с домашнего экрана.

### 4.70. Маршруты прогулок: прицельный дроп по характеристике `[M / M / todo (идея 01.12.2026, сначала анализ и симуляция)]`

_**Развитие идеи (обсуждение с владельцем 05.12.2026) — `docs/adventure_maps_ideas.md`:** вместо абстрактных маршрутов — четыре тематические карты с прицельным дропом (пустыня — Stamina, лес — Energy Max, тундра — Speed, пещеры — Luck), надбавка 50% к своему ресурсу и отдельный навык на каждую карту (−1 п.п. за уровень), открытие после 30к (1 / 3 / 5 / 10 базовых прохождений или 30к на новой карте), многодневные походы по реальным маршрутам (Говерла, Сантьяго) и предметы на две характеристики. Только обсуждение; в файле — решения владельца и семь открытых вопросов. Порядок: расчёт → одна карта → остальные → походы → предметы на две характеристики._

**Идея (владелец, 01.12.2026).** У прогулки — подлокации («маршруты»), которые с большей вероятностью дают предмет с нужной характеристикой. Пример боли: нужно кольцо именно на `energy_max`. Сейчас тип предмета — взвешенная выборка (~19% на тип, удача тянет к нужным — 4.65), характеристика — равновероятно из четырёх (`drop.characteristic_type`, ничья кубиков → `None`). Конкретная пара «тип + характеристика» — около 5% от находок, и ещё нужен грейд.

**Порядок работы — не начинать с кода механики:**

1. **Разбор того, что уже есть.** Полная карта дропа: гейт «выпало / не выпало» и грейд (`one_item_random_grade`, пороги `drop_percent_*`, per-adventure S+), счётчик неудач (4.19 pity, `compute_grade_probabilities_with_pity`), буст типа по удаче и владению (4.65, `_type_weights`), выбор характеристики, качество. Что из этого уже «прицеливает» дроп и как механики складываются. Сверить с `docs/drop_mechanics.md`.
2. **Симуляция.** Расширить `drop_test_montecarlo.py` (использует реальный `Drop_Item`): сколько прогулок / шагов в среднем до конкретного предмета (тип × характеристика × грейд) сейчас — при разной удаче, разном составе экипировки и с pity. Это базовая линия.
3. **Варианты механики, прогнанные через ту же симуляцию:**
   - маршрут по характеристике: шанс своей характеристики 25% → ~55% (тип не трогаем — его ведёт 4.65) — предварительно рекомендованный;
   - маршрут по типу предмета — пересекается с 4.65, риск двойного буста;
   - тип + характеристика — вероятно слишком сильно.
4. **Цена фокуса**, чтобы он не был бесплатным «всегда включено»: открытие маршрутов после N прохождений прогулки / +X% шагов / иное. Решать по цифрам симуляции.
5. **Только потом** — реализация: `drop.py`, выбор маршрута в CLI и web (оба интерфейса), сохранение выбранного маршрута в `AdventureSession` (round-trip!), `docs/drop_mechanics.md`, MC-parity тесты, отображение шансов по характеристике.

**Связь с интерфейсом.** В `/v2/adventure` маршрут — это место, к которому идёт человечек на дорожке (берег / родник / беговая тропа / клеверная поляна у озера); выбор маршрута встаёт в раскрытую прогулку перед кнопкой «Начать».

**Критерий готовности шагов 1–2:** таблица «среднее число прогулок до нужного предмета» для текущей механики, согласованная с владельцем, — до любых правок баланса.

**Зависимости:** 4.19 (pity), 4.65 (drop-modifier) — учитывать совместное действие; 4.66 (мульти-параметрные предметы) меняет саму постановку, если будет раньше.

---

### 4.71. Симулятор игры и поиск лучшей стратегии `[H / M / in progress (первый заход – 09.12.2026, 0.3.0e)]`

**Сделано – первый заход (0.3.0e):** `simulator.py` + `tests/test_simulator.py` + `docs/simulator.md`. Путь до первой прогулки 30к для шести видов игроков (около 4 / 7 / 10 / 13 / 16 / 20 тыс. шагов в обычный день, число шагов по дням случайное) и семи стратегий; 20 повторов на клетку. Без находок и снаряжения. Главное (лучшая стратегия игрока, медиана): около 20 тыс. – 24 дня, 16 тыс. – 57 дней, 13 тыс. – 138 дней, 10 тыс. – 384 дня (от 218 до 682); 7 тыс. и меньше – не доходят за четыре года ни при одной стратегии; главная стена – шаги за один день, вторая – запас энергии; копить шаги до вечера лучше, чем тратить сразу; у игрока с 10 тыс. стратегия меняет результат почти вдвое, у игрока с 20 тыс. – почти не влияет. Подробно – `docs/simulator.md`.

**Решения владельца (09.12.2026):** ход времени свой, формулы настоящие («вариант В»); цель первого захода – день первой прогулки 30к; цель второго – во всех шести слотах надеты S+ на Stamina (рюкзак не считается), с лестницей «не ниже A / S / S+»; игрок не спит с 8:00 до 23:59, заходит каждый час, последний заход в 23:59; шесть видов игроков, у главного половина дней даёт серию.

**Сделано – второй заход (0.3.0f):** `simulator.py --items`. Находки бросает настоящая `Drop_Item.item_collect`; игрок ходит за находками на открытые прогулки (пока комплект не собран), надевает лучшее (`apply_loadout`), продаёт лишнее, открывает кузницу, собирает пары на Stamina (`craft_item`) и чинит предметы комплекта; ремонт и крафт – с таймером и изъятием предмета, как в игре; износ – `Wear_Equipped_Items`. Главное (лучшая стратегия, медиана, 10 повторов): комплект S+ на Stamina – около 20 тыс. шагов 106 дней, 16 тыс. – 144, 13 тыс. – 192, 10 тыс. – 310, 7 тыс. – 574; 4 тыс. – за четыре года только «не ниже S». Все шесть S+ собраны в кузнице (76–89 крафтов, 16 предметов C → один S+) на ближних прогулках. Тормозит число подходящих находок (годится 14–16% найденного), а не деньги, место или кузница. Быстрый путь к комплекту откладывает 30к (игрок с 10 тыс.: комплект на 310-й день, 30к на 712-й; при стратегии под 30к – 317-й и 442-й). Правила обращения со снаряжением одни на все стратегии и с владельцем не согласованы – см. «Чему верить осторожно» в `docs/simulator.md`.

**Расчёт по формулам (09.12.2026, вопрос владельца):** один предмет S+ через озеро и кузницу стоит около 93 тыс. шагов (27 проходов + 15 крафтов), через прогулку 30к – около 107 тыс.; на 1000 шагов озеро даёт больше всех прогулок (0,240 предмета C в пересчёте против 0,149 у 30к). Дальние прогулки не дают преимущества за свою цену – вопрос баланса, решение за владельцем. Таблица – `docs/simulator.md`, «Озеро и кузница против дальних прогулок».

**Осталось:** пара стратегий «только озеро» / «копить на дальние прогулки ради находок» – сравнить прогоном; сверка с настоящей историей владельца; поиск лучшей стратегии; игрок, который переодевается под действие и заходит реже раза в час; решения по балансу – отдельно, по наблюдениям из `docs/simulator.md`.

**Задача (владелец, 08.12.2026).** Сделать симулятор и посмотреть, какая стратегия игры самая выгодная.

**Зачем сейчас.** В игру вот-вот зайдут друзья и начнут с нуля, а как идёт игра с нуля, никто не считал: владелец играет давно прокачанным сейвом. Симулятор отвечает на три вопроса: (1) сколько дней занимает путь от нуля до заметных вех; (2) есть ли одна стратегия, которая заведомо лучше остальных, — тогда выбора в игре на самом деле нет; (3) есть ли тупики и мёртвые навыки. Он же нужен как основа для чисел в двух отложенных темах — наградах за достижения (`docs/triumph_rewards_ideas.md`, раздел «Симулятор») и новых картах (4.70).

**Что это такое.** Программа, которая проигрывает игру без человека: на входе — сколько шагов в день проходит игрок и правило, по которому он тратит шаги и энергию; на выходе — состояние по дням. Использует НАСТОЯЩИЙ код игры (`actions.try_spend`, `work.py`, `gym.py`, `adventure.py`, `drop.py`, `bank.py`, `bonus.py`, `level.py`), а не копию формул — как `drop_test_montecarlo.py` использует настоящий `Drop_Item`. Время в симуляторе идёт скачками (таймеры смен, тренировок и прогулок проматываются), таблица и файлы не трогаются.

**Порядок работы — не начинать с «самой оптимальной»:**

1. **Договориться, что значит «лучшая».** Варианты цели: уровень персонажа к дню N; день, когда пройдена прогулка 30к; число собранных ступеней достижений; деньги. От цели зависит ответ — обсудить с владельцем до кода.
2. **Ядро симулятора:** один день = ввод шагов → действия по правилу → промотка таймеров → смена дня (серия, проценты банка). Проверка на правдоподобие: прогнать «как играет владелец» и сравнить с его настоящей историей (`history`).
3. **Простые стратегии для сравнения:** только работа; работа → тренировки; тренировки по одной характеристике; упор на прогулки и находки; «всё поровну»; с банком и без. Для каждого — 5 000 / 8 000 / 10 000 / 15 000 шагов в день.
4. **Таблицы:** «веха → день игры» по стратегиям; что тормозит на каждом этапе (шаги, энергия или деньги); какие навыки окупаются и когда; какие не берёт ни одна стратегия.
5. **Только потом — поиск лучшей.** Перебор по весам простых правил или жадный выбор «что даёт больше всего за потраченные шаги». Полный перебор всех действий невозможен — и не нужен.
6. **Выводы для баланса** — отдельным списком, без правок игры: что слишком выгодно, что бесполезно, где новичок упирается.

**Подводные камни.**
- Находки случайны — стратегии с прогулками считать многократно и смотреть разброс, а не одно прохождение.
- Реальное время: энергия восстанавливается по минуте, смены и тренировки длятся часами. Нужна модель «сколько раз в день игрок заходит в игру» — от неё результат зависит сильнее, чем кажется.
- Снаряжение меняет всё (подбор под действие, 4.63) — в первой версии считать простым правилом «надеть лучшее под шаги», оговорив это.
- Симулятор не должен писать в таблицу и в настоящий сейв — только в память (правило про smoke-тесты).
- Риск: найденная «лучшая стратегия» покажет дыру в балансе. Это полезный результат, но чинить баланс — отдельным решением владельца.

**Критерий готовности первого захода:** таблица «веха → день» для 4–6 простых стратегий при трёх уровнях шагов и список наблюдений по балансу, согласованный с владельцем.

**Связи:** `docs/triumph_rewards_ideas.md` (симулятор — условие для чисел наград), 4.70 (симуляция цены карт), 4.53 (друзья с нуля), `docs/levels.md` (таблицы «шагов на уровень» уже считались вручную — сверить).

---

## 6. Баги Code Review (Opus-агенты, 17.07.2026)

Отдельная категория: находки код-ревью 17.07.2026 — **двенадцать** Opus-агентов в шесть волн (волна 1: diff сессии 0.2.7f–0.2.7i / STALE-concurrency / rollover-persistence → задачи 6.1–6.8; волна 2: экономика денег bank.py+хелперы / валидация ввода ~40 web-endpoints → 6.9–6.13; волна 3: Triumphs-движок+backfill / legacy item-формат по всем модулям → 6.14–6.20; волна 4: client-side JS dashboard.html → 6.21–6.24; волна 5: Level/XP level.py+Inspiration → 6.25–6.27; волна 6: history/report + Gym-время/энергия + Adventure pity/counters → 6.28–6.33), каждая находка верифицирована вручную по коду перед занесением сюда; агенты волн 2-6 дополнительно воспроизводили ключевые сценарии исполнением. **Главный вывод ревью:** новый код сессии чистый (только low-мелочи, 6.7), серьёзные находки — пре-существующие проблемы инфраструктуры синхронизации (6.1–6.6), краевые случаи банка/валидации (6.9–6.12), деградированный item-формат (6.14–6.15) и Triumphs-backfill (6.16–6.19). Находки 6.1 и 6.2 нашли независимо два агента; triumph-агент независимо переоткрыл 6.4 и 6.8.4 (кросс-подтверждения). Проверено и признано ЧИСТЫМ (сводно): формулы процентов банка + accrue-дисциплина + сохранность денег на переливах; одинарное применение money-навыков; отрицательные суммы/индексы/setattr-ключи во всех endpoints (везде allow-list'ы); каталог триумфов (61 спек: без дублей, тиры отсортированы, фильтры совпадают с payload'ами); dedupe claim-queue и pseudo-entries; round-trip triumph-полей; loadout.py и drop.item_collect на деградированных items; **client-side JS-контракты** — parity `formatRemaining` ↔ `format_timedelta` побайтово точен (исполнено на 12 входах, вкл. границы года/месяца/недели и отрицательные), `tickEnergy` численно эквивалентен `energy_time_charge` (server несёт sub-interval остаток корректно), утечек setInterval/listeners после HTMX-swap нет (всё в shell, делегирование на body), Jinja→attr/JS инъекций нет (autoescape + числовые интерполяции); **Level/XP** — пороги монотонны без off-by-one (ровно порог = следующий уровень), многоуровневый скачок даёт очко за каждый уровень, `xp_bonus` начисляется только после успешного try_spend и forward-only (роллбеки его не трогают — рассинхрона «уровень откатился, шаги нет» не возникает), allocate-гонки нет (async без await между проверкой и декрементом), CLI и web считают прогресс одним методом, round-trip полей полный; **history/report** — сверка writer↔reader по всем 33 типам событий (ключи payload совпадают, кроме 3 непокрытых — 6.32), имена `INTERESTING_EVENT_TYPES` без опечаток, границы окна отчёта (`>=`, порядок timestamp_last_enter до commit'а — окна потери нет), dual-write устойчив (битая jsonl-строка скипается, RAW/UNFORMATTED, единый user_id), пагинация viewer'а без off-by-one; **Gym-время/энергия** — экстраполяция стоимостей непрерывна на стыке 30/31, формула длительности тренировки едина CLI↔web, дробный остаток регена переносится корректно (эксплойт «копить на максимуме» закрыт с двух сторон: energy_time_charge + try_spend), границы финализаторов согласованы на `>=`, STALE-снапшот тренировки полный, полночь не трогает таймеры, max_hours CLI↔web идентичны; **Adventure** — unlock chain линейна без циклов (порог ровно 3, единые константы), counters +1 ровно на завершении и входят в STALE-снапшот, pity round-trip полный и симметричен во всех 3 ветках дропа, копия static-таблицы не мутирует оригинал и не накапливает дисконт, end_ts float (5.6.1 не регрессировал), вероятности CLI↔web из одного helper'а.

### 6.1. steps_log: вчерашние шаги попадают в бакет нового дня при save после полуночи `[H / S / ✅ done 04.12.2026, 0.2.8]`

_Сделано: `functions.steps_log_ts(state)` — время записи для CLI-сохранения (`s`/`q`, обе ветки в `game.py`): если `state.date_last_enter` раньше сегодняшнего дня, запись получает 23:59:59 того дня и ложится в его корзину; иначе «сейчас». Веб такой проблемы не имеет: `_apply_new_steps` делает смену дня до записи. По ревью: защитная сверка в `save_characteristic` пропускается, если день состояния уже прошёл, — иначе она подтягивала шаги нового дня во вчерашнее состояние и они уходили во вчерашнюю корзину._

**Проблема:** CLI `s`/`q` пишет в steps_log строку `ts=now, steps=state.steps.today` (`game.py:114`) без сверки даты с `state.date_last_enter`. Сохранение в 00:00:10 (день ещё не откатился — rollover случится на следующем тике status_bar или утром) кладёт вчерашние 12 000 шагов в бакет **сегодняшнего** дня.
**Последствия:** утром max-merge возвращает 12 000 как сегодняшние шаги → бесплатные тратимые шаги, ложная same-day активация стрика (`effective_daily_bonus`, 4.68), двойной `total_walked` (вчерашние шаги засчитаны дважды на двух rollover'ах). Реальный сценарий ночной игры.
**Фикс (направление):** при append сверять текущую дату с `state.date_last_enter`; при расхождении — либо триггерить rollover перед save, либо писать ts концом предыдущего дня (23:59:59), чтобы запись легла в правильный бакет.

### 6.2. Max-merge выполняется ДО rollover — сегодняшние шаги засчитываются как вчерашние `[H / M / ✅ done 04.12.2026, 0.2.9]`

_Сделано: в `init_game_state` и `web.sync.try_reload_state` смена дня идёт ДО `apply_steps_log_max_merge` (шаги уходящего дня сверяет сама смена дня по его корзине). STALE от сохранения смены дня больше не глотается: `try_reload_state` перечитывает облако и повторяет смену дня один раз; `_apply_new_steps` на STALE не пишет шаги — веб показывает «Состояние обновлено извне» с перезагрузкой, `POST /api/steps` отвечает 409._

**Проблема:** `init_game_state` (`characteristics.py:96→109`) и `try_reload_state` (`web/sync.py:75→79`) вызывают `apply_steps_log_max_merge` (бакет = **сегодня**) ДО `save_game_date_last_enter`. Если снапшот в Sheets застрял на вчерашней дате (например, web-rollover словил STALE и результат проигнорирован — `web/main.py:800` глотает возврат `persist_state_to_cloud()`), сегодняшние записи лога вливаются в `steps.today`, который rollover затем переносит в `yesterday`.
**Последствия:** незаслуженный `daily_bonus += 1` вместо сброса (вчера реально было < 10k), задвоенный `total_walked`, и **невосстановимая** порча `daily_streak_record` (monotonic max — триумф On Fire получает незаработанный тир). Сам `save_game_date_last_enter` аккуратен (внутри мержит за СТАРУЮ дату) — загрязнение вносят вызывающие.
**Фикс (направление):** поменять порядок — rollover до merge (симметрично `_apply_new_steps`, который делает правильно: rollover `:799` → apply `:827`); плюс не глотать STALE от rollover-persist.

### 6.3. `GameStateRepo.save` неатомарен (clear+update) — окно пустого чтения `[M / S / ✅ done — читатели защищены в 0.2.9f, запись одним запросом без очистки с 0.2.9m (08.12.2026)]`

**Сделано (0.2.9f):** пустой ответ не применяется — `web.sync._load_non_empty` (одна повторная попытка через 0.4 с, потом ok=False и прежнее состояние в памяти) и `persistence.apply_loaded_state` (команда `l`). Если повторное чтение после STALE смены дня не удалось — возвращается состояние первой загрузки. **Осталось:** запись без `clear()` (окно остаётся для `load_meta` → `save_safe` читает 0.0 и пропускает конфликт; STALE-подсказки строят diff против `{}` — см. 6.44).

**Проблема:** `save` = `ws.clear()` + `ws.update()` (`google_sheets_db.py:242-243`) — два HTTP-вызова, между ними лист пуст ~0.1–0.5 сек. Параллельный `load` в окне получает `[]` → `_blob_rows_to_state_dict([])` возвращает `{}` **без исключения** → `try_reload_state` (`web/sync.py:71`, guard'а на пустоту нет) делает `update_from_dict({})` → RAM-стейт web обнуляется до дефолтов (money=0, inventory=[], level=1).
**Последствия:** транзиентные — игрок видит «пустого персонажа» до следующего reload; фантомный `new_day` в history (rollover на пустой дате). Durable-порчи нет: persist обнулённого стейта получает STALE (expected=0.0 < реальный last_modified). NB: `persistence.load_data_from_google_sheet_or_csv:180` guard **имеет** (`if loaded:`), web/sync и `game.py:139` (команда `l`) — нет.
**Фикс:** guard «пустой load → не применять, оставить текущий RAM» в `try_reload_state` и команде `l` (3 строки). Опционально: писать update БЕЗ clear (blob перезаписывает A1/B1 поверх).

### 6.4. Финализаторы мутируют state ПОСЛЕ успешного save `[M / S / partial — 07.12.2026, 0.2.9f: рекорд смены исправлен; прогресс достижений по событиям — нет]`

**Сделано (0.2.9f):** `longest_shift_hours` пишется до сохранения и откатывается на STALE (`work_check_done`). **Осталось:** счётчики достижений по событиям (`log_event` → `register_event` после сохранения в work / gym / forge / web-финализаторе приключения) живут в памяти до следующего сохранения; простого безопасного решения нет (лог до сохранения даёт фантомные записи на откате, второе сохранение удваивает запись в Sheets).

**Проблема:** save-first паттерн в `work_check_done` (`work.py:283-293`): снапшот → tentative mutate → save → и только ПОСЛЕ commit'а — `state.work.longest_shift_hours = finished_hours` + `log_event('work_done')` (→ auto-hook мутирует `state.triumphs` / `unclaimed_unlocks`). Эти мутации не попали в записанный снапшот и живут только в RAM до следующего save.
**Последствия:** если следующий save STALE'ится и происходит reload (`update_from_dict` затирает triumphs/work из Sheets) — рекорд Iron Worker и triumph-анлоки теряются. Backfill не спасает: `_backfill_longest_shift_from_history` срабатывает только при `longest_shift_hours == 0` и читает локальный jsonl. Аналогичный паттерн в `gym.py` / `forge.py`.
**Фикс (направление):** перенести longest_shift_hours в tentative-мутации (до save, в снапшот отката); triumph-инкременты либо туда же, либо смириться (они восстановимы backfill'ом из history — в отличие от longest_shift).
**Кросс-подтверждение (волна 3, triumph-агент):** тот же паттерн в `_finalize_adventure_with_drop_capture` (deferred drop-события → Collector/drops_*/collection_*) и `forge_check_done` (Restorer/Crafter); metric-based триумфы самовосстанавливаются через `init_metric_check`, **event-based — нет** (а ручной backfill сам небезопасен — см. 6.16). Приоритет задачи повышается.

### 6.5. `save_safe`: TOCTOU-окно и clock skew между машинами `[M / M / todo]`

**Проблема (2-в-1):** (а) check-then-act через два независимых HTTP-запроса (`load_meta` → `save`, `google_sheets_db.py:335-341`) — окно 0.3–1.5 сек, в котором два писателя оба проходят проверку, поздний тихо затирает раннего; (б) сравнение `current > expected + 0.01` на `time.time()` **двух разных машин** (Mac CLI + Ubuntu uvicorn) — отрицательный skew (сервер отстаёт) превращает реальный конфликт в тихую перезапись.
**Последствия:** редкая тихая потеря мутации без STALE-prompt'а и `sync_conflict`-лога. Родственна известной 4.48.5.1 (double-claim race).
**Фикс (направление):** (б) дёшево — `abs(current − expected) > 0.01` (identity-сравнение вместо ordering); (а) дорого — у Sheets нет CAS; вариант: перечитать meta сразу после записи и логировать конфликт постфактум. Обсудить, стоит ли (а) усилий — single-player, окно узкое.

### 6.6. Стрик и `days_with_deposit` при многодневном пропуске `[M / S / todo — обсудить дизайн]`

**Проблема:** rollover срабатывает один раз на любой разрыв дат (`save_game_date_last_enter` сравнивает только `!=`), а `steps.today` всё ещё держит значение последнего игрового дня. Не заходил 3 дня после 12k-дня → на первом запуске `yesterday=12000 ≥ 10k` → `daily_bonus += 1` — стрик «дней ПОДРЯД» пережил пропуск и даже вырос. Симметрично `bank.days_with_deposit += 1` вместо +N (Saver недосчитывает).
**Последствия:** инфляция стрика/On Fire (в пользу игрока), недосчёт Saver (против игрока).
**NB:** возможно, «щадящий стрик» захочется оставить как фичу — но тогда осознанно, с записью в доке. Связана с 4.67 (streak decay) — если будем делать decay, гэп-детект понадобится всё равно.
**Фикс (направление):** считать разрыв в днях `(today − date_last_enter).days`; при gap > 1 — сброс стрика (дни без входа = дни без 10k), `days_with_deposit += gap` при активном депозите.

### 6.7. Мелочи нового кода 0.2.7f–i (пачка low) `[L / S / todo]`

1. **`_equipment_candidate_label` расходится с `_is_broken`** (`web/main.py:2318`): пустой/отсутствующий `quality` (legacy-сейвы) → label показывает `🔨` и `Q 0`, хотя канон `equipment_bonus._is_broken` считает такой предмет целым (и он даёт полный бонус). Фикс: использовать `_is_broken(item)` вместо `quality == 0`.
2. **Сортировка инвентаря сбрасывается после «Надеть»/«Снять»** (`web/main.py:2527, 2557`): endpoint кладёт `sort` в ключ `_inventory_sort`, который никто не читает (шаблон читает `inventory_sort`). Пре-существующий баг 4.48.6, форма 0.2.7g его унаследовала. Фикс: прокинуть `inventory_sort=sort` в `_dashboard_context`.
3. **Формулировка «до бонуса X шагов»** (web Бонусы + CLI status_bar): накопленный стрик УЖЕ даёт бонус при today < 10k — точнее «до продления стрика».
4. **Протухающий `inventory_index`** между рендером и POST (две вкладки/bfcache): для wear безопасно (net-zero, есть type-check), для **sell** — разрушительно (`del` не того предмета). Фикс-направление: identity-токен предмета в форме (hash от name|grade|char|bonus|quality) с проверкой на apply. Касается также forge `inv:<index>` ключей.

### 6.8. Прочие low из аудита инфраструктуры `[L / S / todo]`

1. **CLI: energy clamp до rollover** (`game.py:184` → `status_bar`): на первом тике утра сброса стрика печатается `Energy 55/50`, излишек можно потратить; web делает в правильном порядке.
2. **`state.py:434`**: `int(d.get('steps_daily_bonus', 0))` без `or 0` — `None` из пустой legacy KV-ячейки роняет `from_dict` (соседняя строка 435 guard имеет).
3. **CLI команда `l`** (`game.py:136-139`): load без max-merge / rollover / `take_snapshot()` — стрик и today после неё противоречат логу, STALE-diff считается от устаревшей базы.
4. **Phantom history при STALE**: мутации логируют `log_event` ДО save (например `_sell_item_at_index`, `work_start` внутри `check_requirements`) — отклонённая STALE мутация оставляет событие в history навсегда (кормит triumph-backfill и away-report: Endurance/Workhorse получат энергию за несостоявшуюся смену). `emit_or_defer` (4.48.5.1.1) применён только к drop-пути; распространить на остальные ~20 сайтов. Кросс-подтверждено triumph-агентом волны 3.
5. **`_dashboard_context` rollover без persist** (`web/main.py:888`): в отличие от `try_reload_state` / `_apply_new_steps`, не персистит после смены дня → Sheets со вчерашней датой, второй процесс логирует дублирующий `new_day` (и это предусловие 6.2).
6. **On Fire отстаёт от live-стрика на 1 день** (осознанный дизайн 4.68 — рекорд «догоняет» на rollover): зафиксировано как известное поведение, НЕ баг; чинить только если игрок заметит и будет мешать.

### 6.9. `POST /api/steps`: клиентский `ts` без границ отравляет steps_log навсегда `[M / S / ✅ done 04.12.2026, 0.2.8]`

_Сделано: (1) валидатор `StepsRequest.ts` — только время сегодняшнего дня сервера и не больше 5 минут в будущее (строже «±1 сутки» из направления: запись должна лечь в ту же корзину, что `state.steps.today`, иначе шаги в памяти и в журнале расходились бы); иначе 422. (2) `StepsLogRepo.for_day` пропускает строку, на которой падает `fromtimestamp` (ValueError/OSError/OverflowError), — уже попавшая в таблицу плохая строка больше не убивает сверку._

**Проблема:** `StepsRequest.ts` (`web/main.py:1391`) — произвольный float без bounds, пишется в append-only `steps_log` как есть. Миллисекундный timestamp (классическая ошибка iPhone Shortcut: `ts × 1000`) → `StepsLogRepo.for_day` падает на `datetime.fromtimestamp(ts)` (`google_sheets_db.py:415` — try оборачивает только `float()`, не fromtimestamp) с `ValueError: year 58375 is out of range`. Проверено запуском.
**Последствия:** исключение глотается bare-except'ами всех caller'ов → **max-merge молча умирает НАВСЕГДА** (CLI init, web /reload, защитный merge в save_characteristic, rollover-merge) — синхронизация шагов CLI↔web сломана до ручного удаления строки из таблицы. Введённые шаги теряются на первом же reload.
**Фикс:** (1) bounds на `ts` (reject вне ±1 суток от `time.time()`); (2) устойчивость `for_day` — `except (ValueError, OSError, OverflowError): continue` вокруг fromtimestamp, чтобы одна плохая строка не убивала весь лог.

### 6.10. Нет верхней границы шагов — fat-finger необратим `[M / S / ✅ done 04.12.2026, 0.2.8]`

_Сделано (решение владельца): за один ввод можно добавить не больше 20 000 шагов (`bonus.MAX_STEPS_PER_UPDATE`, проверка `bonus.steps_increase_error` — общая для CLI `steps_today_set`, веб-формы и `POST /api/steps` через `_apply_new_steps`). Ввод — показание браслета за день, поэтому лимит на прирост: при 3 000 введённых можно ввести до 23 000; реальные 25 000 вводятся в два захода, на отказ — понятное сообщение с подсказкой, до скольких можно ввести сейчас. Записи из `steps_log` (max-merge) лимит не проверяет — туда попадает только то, что уже прошло ввод. По ревью: прирост считается от значения, сверенного со `steps_log` прямо перед проверкой (иначе шаги с другого устройства не учитывались), числа в сообщении — с неразрывным пробелом. Осталось на будущее: автоматический ввод (`source='auto'`, ярлык iPhone 4.13), присылающий накопленное за день одним числом, при пропуске синхронизаций упрётся в лимит — решить при подключении ярлыка._

**Проблема:** `steps` без верхней границы в обеих версиях (API `ge=0` only, Form — вообще без constraints; единственный гейт — `steps_value <= state.steps.today`). Опечатка `100000000000` принимается.
**Последствия:** необратимо из-за max-семантики: значение уходит в steps_log, max-merge переприменяет его на каждом load — ввести правильное меньшее значение невозможно. Все активности бесплатны по шагам до конца дня; на rollover гигант уходит в forward-only `total_walked` (порча метрики Wayfarer навсегда), в `total_used`/`xp_bonus`/уровень через try_spend. Восстановление — только ручной правкой таблицы.
**Фикс:** `le=200_000` (или подобный дневной потолок) в Pydantic-модели И в `_apply_new_steps` (чтобы покрыть Form-путь).

### 6.11. Банк: «доступно X $» кредита через `int(долга)` — ложный отказ `[M / S / ✅ done 04.12.2026, 0.2.8]`

_Сделано: единый `bank.free_loan_room(state) = floor(лимит − долг с процентами)` — в CLI, старом и новом интерфейсе, `_take_loan` и `can_take_loan` (кредит доступен, если свободен хотя бы 1 $). Веб-проверка сначала начисляет проценты — отказ называет честную сумму._

**Проблема:** доступный лимит везде считается `max_loan − int(loan_amount)` (усечение дробного долга: `bank.py:440`, `web/main.py:3112, 3194`), а `_take_loan` сравнивает по полному float (`bank.py:249`). Долг 50.14 $ при лимите 100 → UI предлагает «доступно 50 $», игрок вводит 50 → `50.14 + 50 > 100` → отказ («Не удалось оформить кредит» — ветка, помеченная в коде «не должно случаться»).
**Последствия:** воспроизводится при ЛЮБОЙ ненулевой дробной части долга — то есть практически всегда после первого начисления процентов. Подтверждено запуском сценария.
**Фикс:** `free = floor(max_loan − loan_amount)` (после accrue) во всех трёх display/pre-check точках.

### 6.12. Банк: двойной accrue в repay — «Кредит закрыт» при живом микро-долге `[M / S / ✅ done 04.12.2026, 0.2.8]`

_Сделано (решение владельца — порог 1 цент): если после платежа остаётся меньше `bank.LOAN_DUST` (0.01 $), кредит закрывается полностью — списывается точная сумма долга (если в кошельке ровно сумма платежа — доли цента прощаются). CLI пишет «Кредит закрыт» по факту остатка после платежа. «Погасить всё» при нехватке денег в вебе отвечает «Не хватает денег: долг N $, в кошельке M $» вместо «Нет долга»._

**Проблема:** `_do_repay_loan` (`bank.py:466-484`) делает accrue → показывает `full = ceil(loan)` → игрок вводит сумму → `closed_fully = (amount == full)` решается ДО второго accrue внутри `_repay_loan` (`bank.py:274-291`). Если за время ввода долг пересёк целую границу, auto-promote `amount == ceil(loan)` не срабатывает → strict-ветка оставляет микро-долг (0.0097 $), а CLI печатает «Кредит закрыт».
**Последствия:** фантомный вечно-капитализирующийся микро-долг, шапка Банка показывает долг «из ниоткуда». Вероятность растёт с размером долга (для 10k $ и минуты раздумий ~2%). Подтверждено запуском.
**Фикс (направление):** передавать в `_repay_loan` намерение «закрыть полностью» (флаг) вместо сравнения по ceil; либо auto-promote при `amount >= ceil(loan) − 1` c re-check после второго accrue.

### 6.13. Пачка low: валидация + экономика `[L / S / todo]`

1. **Preset name без max_length и cap количества** (`web/main.py:2893`, `loadout.py:238`): имя уходит в JSON-blob ячейки B1; за лимитом Sheets 50 000 символов каждый save_safe кидает исключение, которое `save_characteristic` глотает и возвращает «OK» — облачный сейв молча перестаёт писаться (игрок играет против локального). Фикс: `max_length=64` в модели + в `save_preset`; Form-версия дополнительно принимает пустую строку (API 422-ит) — выровнять.
2. **`source` в /api/steps — свободная строка** без allow-list (`Literal['manual','web','auto']`) — загрязнение схемы steps_log (инъекции нет — RAW подтверждён).
3. **Web `repay_all` — ложное сообщение** (`web/main.py:3211-3213`): при нехватке денег в кошельке возвращает «Нет долга для погашения» (долг есть!); CLI-ветка формирует сообщение правильно.
4. **CLI-продажа показывает цену без trader** (`inventory.py:251, 263, 156`): display «100 $», фактический refund `apply_trader` = 150 $ — игрок не видит эффекта навыка; web показывает правильно (платформы расходятся).
5. **Gym «чего не хватает»: `<=` вместо `<`** (`gym.py:424-429`): ресурс, которого хватает ровно впритык, печатается как дефицитный с недостачей 0.
6. **`start_skill_training` игнорирует результат `try_spend`** (`gym.py:446`): при False тренировка всё равно стартует (бесплатная прокачка). Сейчас недостижимо — оба caller'а делают идентичный pre-check — но guard'а нет; латентный.
7. **Defence-in-depth клампы:** `apply_move_optimization_{gym,work}` не клампят к 0 (skill ≥ 100 → отрицательная стоимость → try_spend начисляет вместо списания; недостижимо — скиллы капятся 30 уровнем); `Wear_Equipped_Items.view_wear_reduce_change:360` — латентный ZeroDivision при steps=0. Добавить `max(0, …)` / guard.

### 6.14. Legacy item-формат: еда из магазина роняет web-дашборд (500) и CLI `[H / S / ✅ done 04.12.2026, 0.2.9]`

_Сделано: общий модуль `item_fields.py` — `first(item, field, default)` и `first_value(values, default)` (пустой список / None / '' → default, скаляр — как есть). Все ~43 чтения вида `item.get('f', [d])[0]` (forge, inventory, equipment, sync_diff, functions, web/main) переведены на `first`; приватные `_first` в inventory / equipment / shop стали псевдонимами `first_value`, локальная копия в `_v2_inventory_duplicates` удалена. CLI-строки предмета (просмотр инвентаря, продажа, подсказка отложенной находки) собирает `inventory._item_line`; `_sort_inventory` сравнивает строки, а не списки. Прямая индексация `item['f'][0]` осталась там, где предмет заведомо экипировка (бонусы надетого, ремонт/крафт после фильтров, генерация дропа). Магазин пока в работе (4.7), но покупка еды в CLI доступна — тест повторяет ровно её предмет. Тесты: 8 экранов веба + CLI-пути с чизбургером, все падали до фикса._

**Корень (один на всю связку, воспроизведён исполнением):** `shop._empty_item()` создаёт food/drink с **присутствующими, но пустыми** полями `grade: []` / `quality: []`, а идиома `item.get('field', [default])[0]` (~25 повторений: весь forge.py, inventory.py, sync_diff.py, functions.py:110, web/main.py:1296) защищает только от ОТСУТСТВУЮЩЕГО ключа — на пустом списке `IndexError`.
**Достижимые падения (все — «купил Чизбургер»):**
- `forge._item_key:426` → `find_craftable_groups` → **`_build_forge_view` → web-дашборд ЦЕЛИКОМ в 500** на каждом GET / /reload /status /HTMX-swap (зовётся из `_dashboard_context` безусловно при forge-навыке ≥ 1). Web неюзабелен, пока предмет не удалён.
- CLI `inventory_view` (`inventory.py:209, 212-215`), `sold_item` (:246-263), `_pending_drop_prompt` (:154-171), `Equipment.inventory_view` (equipment.py:252) — просмотр/продажа/pending-resolve с едой в рюкзаке убивают CLI-процесс (несохранённый RAM теряется).
- CLI Кузница: `repair_candidates` (`forge.py:131, 136, 140`), `_candidate_label` (:107-109); `max_repair_percent:59` — латентно (замаскирован pre-фильтрами).
- `inventory._sort_inventory:13-22` — скалярный дефолт `''` против list-значений + сырой `bonus[0]` (web-близнец `_sort_inventory_view` написан безопасно).
**Фикс:** унифицировать на empty-safe идиому `(item.get('f') or [default])[0]` через ЕДИНЫЙ `_first(item, field, default)`-хелпер (сейчас 4 приватные копии: inventory/equipment/shop/web) + прогнать все ~25 сайтов. Опционально: `shop._empty_item` не создавать пустые ключи вовсе.

### 6.15. Legacy item-формат: не-list значения после ручной правки Sheets «окирпичивают» сейв `[M / M / todo]`

**Проблема:** игрок дебажит через таблицу и снимает list-обёртку (`'quality': 55.0` вместо `[55.0]`) → `equipment_bonus._is_broken` + все 5 bonus-агрегаторов (`equipment_bonus.py:20-64`) падают `TypeError: not subscriptable` на **каждом** тике status_bar и **каждом** web-рендере — оба клиента заблокированы одновременно. `state.from_dict` (`state.py:563-567`) не валидирует и не нормализует items — порча переживает каждый save/load цикл, восстановление только правкой таблицы. Та же незащищённость: `decrease_durability` (`inventory.py:310`, сосед `recalc_item_prices` защищён), CLI Equipment-экраны (`equipment.py:119-138` — `IndexError`/`AttributeError`/`ValueError` на `:,.2f`).
**Сопутствующие «тихие лжи» (low):** `_build_inventory_view:2264` подставляет `quality=0` (= сентинел «сломан») для еды — консумаблы рендерятся как разбитая экипировка (родственна 6.7.1); `sync_diff._inventory_signature:322` сжимает все деградированные items в одинаковый `('?','?','?',0,0)` — STALE-diff слеп к их изменениям; `drop._item_grade_tier:61` на bare-string grade тихо возвращает tier 0 → неверные веса drop-модификатора 4.65 навсегда.
**Фикс (направление):** нормализация items в `from_dict` (one-shot migration: обернуть скаляры в списки, отбросить мусор) + type-guard в `_is_broken`. Это же закрывает «permanently bricked save» класс.

### 6.16. Triumphs: повторный backfill из Sheets обнуляет счётчики через деструктивный local-fallback `[H / S / ✅ done 04.12.2026, 0.2.9]`

_Сделано: `backfill_from_sheets_history` возвращает `None`, когда история не получена (облако недоступно / пусто), и `{}`, когда добавить нечего. CLI: `None` → запасной пересчёт по локальному файлу (решение владельца — оставить для офлайна; безопасен после 6.17), `{}` → «✅ Всё уже учтено». Веб: `{}` — не ошибка, состояние сохраняется._

**Проблема (воспроизведено исполнением):** пустой feedback от `backfill_from_sheets_history` — это НОРМАЛЬНЫЙ результат идемпотентного повторного запуска (все дельты 0), но `triumphs_menu.py:150-159` трактует его как «Sheets недоступен» и запускает fallback `backfill_from_history(local jsonl)` — тот сбрасывает event-based счётчики в 0 и реплеит ТОЛЬКО локальный файл этой машины (web-события живут в jsonl сервера) → Hard Worker/Collector/Endurance теряют весь web-кредит, `_persist_silent()` фиксирует потерю в Sheets. Репро агента: sheets-replay 600 → повторный запуск → local-replay 200, печать «+-400».
**Зеркальная web-проблема (без потери):** `_validate_and_apply_backfill_sheets` (`web/main.py:4233-4243`) при пустом feedback возвращает ошибку и НЕ персистит, хотя replay уже мог добавить unclaimed/longest_shift.
**Фикс:** различать «Sheets недоступен» (exception/None) и «нет новых дельт» ({}) — fallback только в первом случае; в идеале убрать деструктивность вовсе (см. 6.17).

### 6.17. Triumphs: `_replay_events_into_counters` обнуляет счётчики без floor-guard `[M / S / ✅ done 04.12.2026, 0.2.9]`

_Сделано: после пересчёта `count = max(до пересчёта, пересчитанный)` — пересчёт по истории только добавляет._

**Проблема:** `triumphs.py:674-676` безусловно `ts['count'] = 0` перед replay — любой неполный источник событий (потерянные fail-silent записи `history._write_sheets`, будущий pruning 4.6.1, local-jsonl из 6.16) навсегда ПОНИЖАЕТ счётчик, при этом `tier` не понижается → рассинхрон «Tier 3/5 при count ниже порога tier 1», следующий тир требует перезаработать уже засчитанное.
**Фикс:** floor-guard `count = max(старый, replayed)` (симметрично соседнему max-tracker'у Iron Worker) — replay сможет только добавлять.

### 6.18. Triumphs: `__synth_done__` не ставится у игроков с непустой очередью — повторная синтезация после claim_all `[M / S / ✅ done 07.12.2026, 0.2.9f]`

**Сделано:** гейт — по флагу; флаг ставит `init_game_state` (в памяти, без отдельного сохранения) и каждый сбор (`triumphs.mark_synth_done` в `claim_all` / `claim_one_tier` / `claim_triumph`) — сбор всегда сохраняется, поэтому флаг попадает в Sheets раньше, чем очередь опустеет. Не лечится: игрок, уже сделавший «Собрать все» + рестарт до исправления (пустая очередь без флага), получит одну повторную синтезацию.

**Проблема:** флаг ставится ВНУТРИ `backfill_unclaimed_from_existing`, а вызов гейтится `if not s.unclaimed_unlocks` (`characteristics.py:152-154`) — у игрока с непустой очередью (её пополняют init_metric_check/check_seal_unlocks на каждом старте) функция не вызывается и флаг не ставится годами. Первый же `claim_all` + рестарт → очередь пуста, флага нет → полная ре-синтезация: баннер «🎁 196 закрытых не собрано» возвращается, score падает до 0, всё прокликивать заново (тот самый 4.62.4.1, но одноразовый).
**Фикс:** ставить флаг безусловно на первом init (независимо от того, вызывался ли synth), либо проверять флаг в гейте вместо очереди.

### 6.19. Triumphs: seal-unclaimed нельзя собрать поштучно — вечный баннер `[M / S / ✅ done 04.12.2026, 0.2.8]`

_Сделано (решение владельца — сбор вручную): кнопка «🎁 Собрать» у печати в старом интерфейсе (поле `unclaimed` в `_build_triumphs_view.seals`), в CLI-меню печатей команда `c<N>` (RU `с<N>`); в новом интерфейсе кнопка была с 0.2.7x. Записи о достижениях вне каталога автоматически НЕ удаляются (по ревью): CLI и сервер обновляются отдельно, и старый код при запуске удалил бы несобранные ступени достижений, добавленных новой версией. Их убирает «Собрать все» (`claim_all` очищает всю очередь); в CLI команда `c<N>` видна и у закрытой печати._

**Проблема:** entries с `kind='seal'` не собираются ни в web (форма claim жёстко шлёт `hidden kind=triumph`, у секции Seals кнопки claim нет — `_status_fragment.html:1427`), ни в CLI (`_do_claim` зовёт `claim_one_tier` с дефолтом `kind='triumph'`, `_open_seals_view` claim не умеет). Игрок, собирающий всё поштучно, навсегда остаётся с баннером «🎁 1 закрытых не собрано» — очистка только batch-кнопкой «Собрать все». Тот же тупик у entries с triumph_id, выпавшим из каталога.
**Фикс:** claim-кнопка у seal'ов (web + CLI) или auto-claim seal-entries при claim последнего тира категории; чистка каталог-сирот в claim_all.

### 6.20. Triumphs: пачка low `[L / S / todo]`

1. **Forge-навыки вне триумфов:** `_GYM_SKILL_FIELDS` (20) отстал от `_GYM_SKILL_DISPLAY` (24) — 4 forge-навыка не входят в Skill Master, не имеют per-skill триумфов, Polymath закрывается без них (проверено исполнением).
2. **Fallback `delta = 1`** при исключении в `count_delta` (`triumphs.py:148-153, 707-712`): `cost_money=None` в payload → Investor получает +1 вместо 0 (безопасные спеки используют `or 0`, Investor/Restorer — нет). Фикс: fallback 0 + `or 0` в спеках.
3. **`get_unclaimed_for` без kind-фильтра** (`triumphs.py:316-327`) — латентный рассинхрон score, если id триумфа совпадёт с ключом категории (сейчас не пересекаются).
4. **Косметика:** `claim_all` в CLI считает очки `count × 10` включая seal-entries (в score seals не входят); `_print_feedback` печатает отрицательные дельты как «+-400».

### 6.21. Web: оверлей «Синхронизирую…» зависает навсегда при ошибке /reload и bfcache-возврате `[H / S / ✅ done — сценарий 1 в 0.2.7n, сценарий 2 уже был исправлен (проверено 07.12.2026, 0.2.9f: `pageshow` в `_scripts.html` снимает `navigating`, общий для обоих интерфейсов; добавлен тест)]`

**Осталось из сопутствующего (low):** счётчик запросов в полёте вместо булева класса `htmx-saving` — не делали (после 6.22 одновременно идёт одна мутация).

**Проблема (2 сценария одного жизненного цикла оверлея, `dashboard.html:395-475`):**
1. **✅ (0.2.7n — overlay снимается на `htmx:responseError` / `htmx:timeout`, общий `_scripts.html`)** **Нет обработчика `htmx:responseError`.** Класс `body.reloading` снимается только в `htmx:afterSwap` (+ `htmx:sendError` для сетевых сбоев), но на non-2xx ответ htmx 1.9 НЕ свопает и afterSwap не фаерит → любой 500 из `GET /reload` (например Чизбургер в Sheets-стейте — 6.14: `GET /` рендерит shell из чистого RAM, а /reload тянет отравленный стейт и падает в `_build_inventory_view`) оставляет дашборд навсегда за `rgba(15,20,30,.5)` + blur + спиннер; каждый F5 воспроизводит. Тяжёлые финализаторы (`work_check_done`/`forge_check_done`/adventure) живут именно в /reload-пути (GET / их скипает через defer_sync) — любое их исключение = тот же вечный оверлей.
2. **Нет обработчика `pageshow`.** `body.navigating` ставится в `beforeunload`, но при bfcache-восстановлении (iPhone Safari back-жест) `DOMContentLoaded` не пере-фаерится и swap не происходит → страница восстанавливается с постоянным оверлеем «Загрузка...» (клики проходят — pointer-events: none — что выглядит как баг рендера).
**Сопутствующее (low, чинить заодно):** boolean-класс вместо счётчика in-flight запросов — при 2 конкурентных запросах первый завершившийся снимает спиннер для обоих (двойной депозит-тап); текст «Сохраняем...» ставится и для read-only запросов (Отмена preview, dismiss ×).
**Фикс:** добавить `htmx:responseError` handler (снять классы + показать error-toast), `window.addEventListener('pageshow', e => {if (e.persisted) снять классы})`, счётчик in-flight вместо boolean.

### 6.22. Web: double-submit guard не работает — `hx-disabled-elt="this"` на `<form>` инертен `[M / S / ✅ done 30.11.2026, 0.2.7m]`

**✅ Исправлено (0.2.7m):** глобальный guard в `dashboard.html` — пока идёт мутация (не-GET HTMX-запрос), повторный submit/click гасится в capture-фазе (до htmx и `hx-confirm`), программный запрос — в `htmx:beforeRequest`; overlay перехватывает тапы; guard привязан к своему XHR (чужой запрос не снимает), сброс в `afterRequest` / `sendError` / `onLoadError` / `pageshow` / таймер 30 сек. Инертные атрибуты убраны. Проверено в Chrome (два клика по разным кнопкам; дважды по одной; клик после завершения; посторонний sendError). **Не покрыто:** автотест поведения (нет JS-раннера — только проверка наличия), проверка на реальном iPhone. Identity-токен (6.7.4) остаётся отдельной задачей — guard закрывает double-tap, но не stale-страницу.

**Проблема:** HTML-атрибут `disabled` применим к form-*контролам* (и распространяется только через `<fieldset>`), на `<form>` он игнорируется парсером — «защита» от двойного сабмита, на которую полагаются шаблоны (`_status_fragment.html:243` steps и др.), не существует. CSS-переключение «Применить → Сохраняем...» работает (класс `htmx-request` на форме), выглядит как блокировка, но кнопка остаётся кликабельной. Формы drop-баннера «🗺 Приключение пройдено» (🧥 Надеть / 💰 Продать, `:56-77`) вообще без guard'а и без hx-confirm.
**Последствия:** double-tap на iPhone → два POST с одним positional `inventory_index`: первый надевает/продаёт предмет и сдвигает индексы, второй применяется к ДРУГОМУ предмету — тихая продажа/обмен не того (семья 6.7.4). Затронуты также /web/steps, /web/work/*, /web/gym/start, /web/level/allocate.
**Фикс:** `hx-disabled-elt="find button"` (валидная форма — дизейблит кнопку) на всех mutation-формах + guard в drop-баннере; радикально закрывается identity-токеном из 6.7.4.

### 6.23. Web: интерактивное stale-окно defer_sync — positional index против свежего стейта `[M / M / partial — 07.12.2026, 0.2.9f: полумера (б), проверена в браузере]`

**Сделано (0.2.9f):** пока идёт синхронизация (`body.reloading`: первый `/reload` и возврат из bfcache), мутации не уходят — гасится только отправка (submit и клик по кнопке отправки), чипы / галочки / ссылки / GET работают. Блок привязан к своим запросам `/reload` (`pendingReloads`): чужой запрос его не снимает. Если синхронизация не удалась (5xx, таймаут, сеть, 30 с) — оверлей снимается, но первое действие перезагружает страницу (`syncStale`). **Осталось:** вариант (а) — identity-токен предмета в формах (закрыл бы и 6.7.4, и второе устройство); кнопки `hx-get="/status"` («Завершить») во время синхронизации работают — они завершают сессию по состоянию из памяти (финализаторы терпимы к STALE).

**Проблема:** `GET /` рендерит shell мгновенно из RAM (defer_sync), оверлей `#save-overlay` — `pointer-events: none`, т.е. **намеренно устаревший** дашборд полностью кликабелен все 2–5 сек, пока /reload ходит в Sheets. Кнопки несут positional `inventory_index` из stale-рендера; оба endpoint'а async → /reload успевает завершиться первым и подменить `state.inventory` свежим списком → queued POST применяет старый индекс к новому списку. `save_safe` НЕ ловит (reload уже синхронизировал last_modified) — продаётся/надевается не тот предмет без какого-либо конфликта.
**Отличие от 6.7.4:** там нужно два окна/вкладки, здесь — ОДНА вкладка, штатный сценарий «CLI играл вечером, утром открыл телефон и сразу тапнул».
**Фикс (направления):** (а) identity-токен предмета в формах (общий фикс с 6.7.4/6.22 — закрывает весь класс); (б) дешёвая полумера — `pointer-events: auto` на оверлее während reloading (блокировать клики, пока не синхронизировано).

### 6.24. Web/JS: пачка low `[L / S / todo]`

1. **CDN-зависимость** (`dashboard.html:14-15`): htmx/Pico с unpkg/jsdelivr — в captive-portal Wi-Fi (Tailscale работает, CDN нет) формы деградируют в бесполезный GET, оверлей навсегда. Фикс: self-host в `web/static/` (инфраструктура готова с 0.2.4l).
2. **`tickEnergy` обновляет только цифру:** affordability-решения (disabled-кнопки Gym «Не хватает 🔋 4», max_hours Work, max_pct Forge) заморожены на момент рендера — счётчик говорит «хватает», кнопка запрещает. Также `data-energy-max` зашит на рендер: live-активация daily-бонуса (4.68) через POST /api/steps с другого устройства не поднимет кламп в открытой вкладке.
3. **Countdown, дошедший до 0:00:00, ничего не триггерит** — ни refresh, ни «Завершено» (то слово рендерит сервер, только у Adventure): смена, закончившаяся в 18:00, до первого касания выглядит незавершённой. Фикс-направление: одноразовый `hx-get /status` при transition remaining→0.
4. **Session-modal:** opener рендерится при `work.active`, а `<dialog>` — при `active and start_ts and end_ts` → на частичном стейте клик — тихий no-op; плюс dialog живёт внутри `#status-bar` — swap уничтожает ОТКРЫТУЮ модалку под пальцами (в stale-окне 6.23 — штатно).
5. **Clock skew / timezone клиента:** все таймеры мешают серверные epoch с клиентским `Date.now()`, `data-abs-ts` форматируется в TZ браузера — телефон с уплывшими часами показывает 0:00:00 раньше финализации, «Завершится 19:40» vs CLI «16:40» в другом поясе.
6. **Hidden `sort` не во всех формах** (только Inventory/Equipment): продажа из drop-баннера / банковский депозит сбрасывают сортировку инвентаря на «по умолчанию» — список переупорядочивается под пальцем (родня 6.7.2).
7. **`_stale_response` вкладывает второй `id="status-bar"`** внутрь существующего (`web/main.py:245-253`) — дубликат id в DOM на 2 сек до самоперезагрузки; при заблокированных inline-script'ах — навсегда.
8. **✅ (0.2.7k — `max(1, …)` в `energy_regen_interval`)** **`energy_regen_interval == 0` — серверный ZeroDivision** (`functions.py:48-61`): JS guard'ится (`!interval → return`), сервер делит без проверки → при сумме регена-навыков 100 каждый рендер web 500-ит и CLI падает. Сейчас недостижимо (капы: gym 30 + level-очки), но guard дёшев — defence-in-depth (родня 6.13.7).

### 6.25. Level: прогресс-бар на кэпе 12 показывает 0% вместо 100% `[M / S / ✅ done 30.11.2026, 0.2.7j]`

**✅ Исправлено (0.2.7j):** `progress_to_next_level` на максимальном уровне (`level not in LEVEL_THRESHOLDS`) возвращает 100.0. +2 теста.

**Проблема (воспроизведено исполнением):** `progress_to_next_level` (`level.py:98-107`) на максимальном уровне берёт `next_threshold = LEVEL_THRESHOLDS.get(12, inf)` → `steps_needed = inf` → прогресс = `конечное/inf·100 = 0.0`. Guard `if steps_needed > 0` истинен для `inf`, поэтому ветка `else 100` (задуманная ровно под кап) — **мёртвый код**.
**Последствия:** игрок, апнувшийся на 12-й (2.5M+ шагов!), видит «Уровень 12 [---...---] 0.00 %» в CLI и пустой `<progress>` в web — выглядит как потеря всего прогресса в момент максимального достижения. Станет ещё заметнее после расширения уровней (4.64).
**Фикс:** явная проверка «на кэпе → 100.0» (`math.isinf(next_threshold)` или `self.level >= max(LEVEL_THRESHOLDS) + 1`).

### 6.26. Level: `update_level` не защищён от понижения — отрицательные skill points `[M / S / ✅ done 30.11.2026, 0.2.7j]`

**✅ Исправлено (0.2.7j):** guard `new_level > self.level` — понижение молча игнорируется (уровень, up_skills, history, session-event не трогаются). +1 тест.

**Проблема:** `update_level` (`level.py:79-96`) срабатывает на `new_level != self.level` без направления: при `new_level < level` — `up_skills += (отрицательная разница)` → **up_skills уходит в минус**, печатается «Персонаж повысил свой уровень до 4», в history пишется `level_up` с `points_gained=-1`.
**Достижимость:** эффективный XP может «уменьшиться» относительно сохранённого уровня — например, load через legacy-CSV fallback (pre-0.2.3 CSV без ключа `steps_xp_bonus` → `xp_bonus=0.0` при inspiration-игроке, у которого часть уровней взята бонусным XP). Потратить минус-очки нельзя (web гейтит `< 1`, CLI-меню тоже), но состояние испорчено: следующие N реальных level-up'ов уйдут на «погашение» минуса.
**Фикс:** guard `if new_level > self.level` (уровень монотонен) — понижение молча игнорировать (или логировать warning).

### 6.27. Level/XP: пачка low `[L / S / todo]`

1. **CLI-статусбар «[+ -1 Skill points]»** (`level.py:116-118`): `!= 0` вместо `> 0` — при отрицательном up_skills (6.26) CLI показывает минус-очки; web защищён (`> 0` в шаблоне).
2. **Phantom `level_up` при STALE** (`web/main.py:906-911`): `update_level()` в рендере логирует history + session_event ДО persist, результат `persist_state_to_cloud()` игнорируется → при STALE level-up живёт только в RAM, после reload детектится и логируется ВТОРОЙ раз — дубль в history и в баннерах (очки не дублируются — reload откатывает). Родня 6.8.4 (emit_or_defer не покрывает update_level).
3. **✅ (0.2.7j — clamp 0..100 в `progress_to_next_level`)** **`defer_sync`-рендер может показать прогресс >100%** (`web/main.py:1075`): в shell GET / `char_level_progress` считается БЕЗ предшествующего `update_level()` → при неповышенном уровне «200.00 %» на 1–2 сек до swap'а. CLI безопасен (level_status_bar сначала update_level).
4. **Старые сейвы с отрицательным `up_skills` не чинятся** (находка ревью 0.2.7j, 30.11.2026): guard 6.26 предотвращает новые минусы, но уже сохранённый `up_skills < 0` остаётся — следующие level-up'ы уйдут на «погашение». Плюс проигнорированное понижение нигде не логируется (потерянный `xp_bonus` не виден). Фикс: clamp `up_skills >= 0` в `state.from_dict` + warning при `new_level < level`.
5. **✅ (0.2.7k — документ переписан целиком, таблицы сгенерированы из `LEVEL_THRESHOLDS`)** **`docs/levels.md` устарел** (находка BMAD-ревью 0.2.7j, 30.11.2026; подтверждено ревью 0.2.7k): ссылки на строки `level.py` неверны (`8-21`, `48-59`, `71-81`, `61-69`, `83-88`), разделы 1/4/5 описывают удалённый `char_characteristic`, в шагах level-up нет history-события `level_up` и session-event; сниппет алгоритма и заголовок таблицы говорят про сырой `steps_total_used`, хотя пороги сравниваются с эффективным XP (`_effective_xp`, с бонусом «Обучения»); раздел 5 не говорит, что очков уровня теперь до 30. Заодно — ссылка `level.py:116-118` в п.1 этого списка съехала (сейчас `progress_bar_lvl_up_message`).

### 6.28. CLI Gym: `KeyError: 31` на капе таблицы — Спортзал недоступен навсегда `[H / S / ✅ done 30.11.2026, 0.2.7m]`

**✅ Исправлено (0.2.7m):** все обращения через `gym._training_cost()` (`.get`); навык на максимуме — «30 lvl (максимум (30 lvl))» в меню, не прокачивается. Заодно: `start_skill_training` не стартует при неуспешном `try_spend` (6.13.6), дефицит печатается только по реально недостающим ресурсам. **Дизайн-решение:** кап 30 на обеих платформах (как web), экстраполяция не открыта (иначе Speed ≥ 100 становится достижимым). Константа `MAX_GYM_SKILL_LEVEL`.

**Проблема (воспроизведено исполнением):** 4 сайта в gym.py (`:39, :73, :413, :439`) читают `skill_training_table[level]` НАПРЯМУЮ, минуя `get_skill_training(level)` с экстраполяцией. Таблица кончается на 30 → любой навык, прокачанный до 30, даёт `KeyError: 31` в `_render_gym_menu` (цикл по всем 24 навыкам — один навык на капе валит рендер ВСЕГО меню). В game.py except'ов вокруг gym_location нет → падение процесса.
**Достижимость:** stamina 30 = кумулятивно 465k шагов / 19.5k $ — реальная цель. **Асимметрии:** web корректен (`skill_training_table.get(next_level)` → «Достигнут максимум»); внутри CLI `energy_max_skill` через `get_energy_training_data` ПОКАЗЫВАЕТ цену 31 уровня, но купить её нельзя (KeyError на check) — игрок видит цену несуществимой покупки.
**Фикс:** заменить 4 прямых обращения на `get_skill_training(level)` (экстраполяция непрерывна на стыке — проверено: 30 табл. 30000/150/1300 → 31 форм. 31000/155/1350); И решить дизайн-вопрос — капить CLI на 30 как web, или разрешить экстраполяцию обеим платформам (тогда web тоже поправить + вернуться к clamp'ам 6.13.7/6.24.8/6.33.4 — при снятии капа они станут достижимы!).

### 6.29. CLI Work: три разных длительности одной смены + прогноз без earnings_boost `[M / S / todo]`

**Проблема — ошибка приоритета операторов в display-строках:** `round(60 − ((60/100) × speed + equipment + level))` — equipment-Speed и level-Speed вычитаются как СЫРЫЕ МИНУТЫ, а не проценты (`work.py:60, :87`); в `:203` та же ошибка + вообще нет level-speed. Фактическая длительность (`_speed_bonus_pct` → `raw × (1 − pct/100)`) — правильная. Игрок с speed 10 + equip 8 + level 3 видит: меню «1 час = 43 мин», после старта «46 мин», таймер тикает 47.4 мин — **три разных числа**. На максимальном билде display показал бы «-5 мин.». Web корректен → CLI и web показывают разное для одного state.
**Плюс:** `functions.py:137` — прогноз заработка активной смены в status_bar единственный из 7 сайтов не применяет `apply_earnings_boost` (показывает 400 $ вместо фактических 480 $).
**Фикс:** все 3 display-строки → единый `_speed_bonus_pct`-расчёт (как факт); status_bar → `apply_earnings_boost`.

### 6.30. CLI Adventure: сырые цены в меню + дисконты заморожены на весь процесс `[M / S / todo]`

**Проблема (кросс-подтверждена двумя агентами волны 6, воспроизведена исполнением):**
1. `_render_adventure_menu` → `get_adventure_requirement` печатает стоимость из **сырой** `adventure_data_table` — без `move_optimization_adventure` / `energy_optimization_adventure`. Экран подтверждения и фактическое списание используют дисконтированную копию. Игрок с 8500 шагами видит «10000» и считает доступное недоступным; web показывает правильно (2275/9 vs CLI-меню 2500/10).
2. Комментарий в `game.py:66-69` обещает «Adventure пересоздаётся каждый цикл», но внутренний `while True` (`:183-251`) не имеет ни одного break/return — **инстанс создаётся один раз за процесс**: прокачал move_optimization в этой же сессии → и подтверждение, и списание идут по СТАРОЙ ставке до перезапуска CLI (web пересоздаёт на каждый рендер — расхождение растёт с каждой прокачкой).
**Фикс:** (1) меню → `self.adventure_requirements` (уже построены из дисконтированных данных, в меню не используются вообще); (2) реально пересоздавать инстанс в цикле или пересчитывать дисконты на входе в локацию.

### 6.31. Adventure: pity не входит в STALE-снапшот финализатора `[M / S / ✅ done 07.12.2026, 0.2.9f — откат pity; вопрос про сброс при ничьей остаётся]`

**Проблема:** `_finalize_adventure_with_drop_capture` (`web/main.py:1912-1946`) снапшотит adv-поля/counters/money/inventory, но НЕ `state.adventure.pity`, который мутирует `item_collect` (дроп → сброс в 0, пусто → +1). На STALE-роллбеке: находка отменена, а **накопленный pity сгорел** (или наоборот — задвоился +1 при повторной финализации). Самолечение через reload не срабатывает при упавшем Sheets-load или POST из второй вкладки — испорченный pity коммитится.
**Сопутствующее (low, обсудить дизайн):** ничья в `characteristic_type` (~2% заходов) печатает «Ничего не выпало», но pity уже сброшен — заход без предмета сжигает bad-luck-защиту; противоречит `docs/drop_mechanics.md` §7 («любой ДРОП → сброс», а дропа не было). NB: 4.65 убрал похожий quirk в `item_type`, в `characteristic_type` — остался.
**Фикс:** `snap_pity = dict(state.adventure.pity)` + восстановление в rollback (тест на pity-роллбек в test_drop.py отсутствует); сброс pity перенести ЗА финальную валидацию item'а.

### 6.32. history/report: непокрытые типы событий и устаревший состав away-report `[M / S / ✅ done 07.12.2026, 0.2.9f]`

**Сделано:** `work_start`, `item_repaired`, `item_crafted` — свои строки; в отчёт «Пока тебя не было» добавлены `item_repaired`, `item_crafted`, `drop_pending`; web пишет настоящее `slots_changed` и `choice='reload'` в `sync_conflict`. NB: отчёт показывает события ДРУГОГО интерфейса (0.2.9b) — ремонт, завершённый самим вебом, в веб-отчёт не попадает (его показывает плашка сессии).

**Проблема (4 рассинхрона writer↔reader, сверены все 33 писателя):**
1. **`work_start` не покрыт `_event_emoji_text`** — одно из самых частых событий печатается сырым dict'ом из 6 полей (ветка есть только для work_extend).
2. **`item_repaired` / `item_crafted` не покрыты** — generic fallback с 8-11 полями, строка ломает ширину терминала.
3. **`INTERESTING_EVENT_TYPES` устарел:** forge стал таймерным (4.59.4.1) — 12-часовой крафт, финализированный «пока тебя не было», в отчёт не попадает (item_repaired/crafted всё ещё классифицированы как «действия игрока»); `drop_pending` исключён при включённых drop/drop_force_sold — находка с полным рюкзаком в отчёте невидима.
4. **Web-платформенные расхождения payload:** `loadout_optimized` из web пишет в `slots_changed` число warnings, а не слотов («0 слот.» при 6 переодетых; CLI пишет правильно); `preset_applied` из web хардкодит `slots_changed=0`; web `sync_conflict` без ключа `choice` → «(web, ?)» в отчёте.
**Фикс:** добавить 3 ветки в `_event_emoji_text`; пересмотреть frozenset (+item_repaired/crafted/drop_pending); выровнять web-payload'ы с CLI.

### 6.33. Волна 6: пачка low `[L / S / todo]`

1. **`format_money(None)` роняет весь viewer/отчёт** (`report.py:84+`): `p.get('salary', 0)` защищает только отсутствующий ключ; ручная строка в Sheets с `null` → TypeError без try/except вокруг форматтера → падает `open_history_viewer` целиком и стартовый отчёт в `init_game_state`. Фикс: `or 0` + try/except на строку.
2. **jsonl-события невидимы при живом Sheets** (`report.py:261-289`): локальный фолбэк — «всё-или-ничего» при ПУСТОМ ответе; события, записанные пока Sheets лежал, не показываются никогда (re-sync — отложенная 4.6.3). В `build_away_report` локального фолбэка нет вовсе.
3. **`event['type']` без .get** в `_event_emoji_text` (`report.py:80`) — KeyError на обрезанной jsonl-строке (сосед `:320` защищён).
4. **Speed ≥ 100 — мгновенные активности с полной наградой** (все 3 сайта: `skill_bonus.py:12-18`, `work.py:174`, adventure) — **обновлено 30.11.2026 (0.2.7k, кэп уровня 30):** штатный максимум вырос с ~77 до ~95 (gym 30 + экипировка ~35 + 30 level-очков). Уточнение 0.2.7m: потолок Gym-навыка — 30 на обеих платформах (web и раньше не экстраполировал, CLI — с 6.28), так что ≥ 100 штатно недостижимо. Всё ещё ниже 100 по штатным капам, но запас почти исчерпан — clamp + решение по балансу нужны до любого следующего расширения. Формул скорости 5+ и они расходятся (`skill_bonus.py:12-18`, `gym.py:45`, `work.py:20/60/87/203`). Родня про regen > 100 закрыта в 0.2.7k (`max(1, interval)`, 6.24.8).
5. **`energy_time_stamp=0` (legacy-сейв) → бесплатный full-refill** энергии на первом тике (elapsed ≈ 1.8e9 сек). Фикс: `or time.time()` в from_dict.
6. **✅ (0.2.7l — общий `work.max_work_hours` с защитой от нулевой цены)** **`move_optimization_work=100` → ZeroDivision в CLI** `ask_hours` (`work.py:90` — `can_use // 0`), web в той же ситуации молча отдаёт 0 часов — платформы расходятся (родня 6.13.7).
7. **✅ (0.2.7m — только отображение: проверка «не хватает на 1 ч» стоит выше строки максимума; сам `apply_energy_optimization_work(0)` по-прежнему возвращает 1, других вызовов с нулём нет)** **`apply_energy_optimization_work(0)` = 1** — «Max work hours: 0 (…, 1 энергии, …)» при нуле часов (clamp min=1 на нулевом аргументе).
8. **`state.adventure.start_ts` не чистится финализатором** — мусор в сейве при active=False (читатели гейтятся по active — латентно).
9. **RU-лейблы прогулок продублированы в web** (`_ADVENTURE_DISPLAY`) вопреки единому источнику `ADVENTURE_RU_LABELS` (4.34) — drift-risk при переименовании.
10. **Косметика history:** мёртвый `_extract_field` (остаток до-4.6.2 эры, держится 4 тестами); TZ-расхождение колонок date/time (локальное время писателя) vs ts-рендер читателя; `sort + reversed()` инвертирует порядок событий с равным ts (deferred-пакеты).

### 6.34. Новый интерфейс `/v2`: пачка low (ревью 01.12.2026) `[L / S / todo]`

Из код-ревью + BMAD главного экрана v2 (4.69.0). Medium-находки исправлены сразу (обновление фрагмента после bfcache в обоих интерфейсах, общий блок ошибок действий, одноразовое раскрытие секции по `#якорю`, перенос длинного таймера, тесты на все ветки сессий и баннеров, известная вакансия для пути картинки).

1. **Карточка сессии без модалки** — карточка рендерится по `state.X.active`, модалка в `_session_modals.html` требует ещё и оба timestamp'а; при пустом start/end нажатие ничего не делает. Достижимо только на битом сейве.
2. **`openHashSection` принимает любой `<section id>`** (`#stats`, `#loadout`, …) и раскрывает первый вложенный `<details>`. Ссылки v2 ведут только на «правильные» секции; сузить до `:scope > details` или белого списка.
3. **Ссылка «🎯 Распределить очки» → `/#skills`** ведёт в секцию, которой нет, когда очки уже потрачены (баннер level-up висит до ручного закрытия) — игрок окажется вверху старой страницы.
4. **Нет `Vary: X-2Walks-UI`** — `/reload` и `/status` отдают разный HTML по заголовку; кэша/прокси перед сервером сейчас нет.
5. **Закрытая Кузница скрывает активную forge-сессию** на плитке (🔒 вместо «идёт») — недостижимо в игре (навыки не понижаются).
6. **✅ (0.2.7p) Формат денег** — весь новый интерфейс через фильтр `v2money` (`1 770.90 $`). Модалки сессий общие со старым интерфейсом и остались с запятой.
7. **Заглушки без слота под картинку:** часы 🕑 в карточке сессии и корона 👑 в титуле (✅ обе — картинки с 0.3.0l); `_v2_asset` не видит `.jpeg` / `.svg`.
8. **Ввод шагов не подсказан на тач-экране** — только `title` на карточке (как и в старом интерфейсе).
9. **Нижние вкладки на широком экране** — плавающая полоса 544px под контентом 1040px.
12. ✅ (0.2.9) **Цена в баннере «Приключение пройдено» без «Торговца»** (было и в старом интерфейсе, v2 унаследовал): текст и `hx-confirm` показывают сырую `ev.drop.price`, а продажа зачисляет `apply_trader`-цену — при Trader > 0 подтверждение не совпадает с зачислением. Фикс: `sell_price` в payload `_build_session_events_view`, использовать в обоих фрагментах.
13. **`_v2_asset` — ~60 `stat` на каждый рендер** (до 3 расширений × ~20 имён), синхронно в async-handler'е. На локальном диске незаметно; при росте числа картинок — кэш листинга каталога по mtime.
14. **Компактные сессии (0.2.7o):** при 3–4 активных сессиях второй ряд карточек снова выталкивает нижние плитки под вкладки; длинное название навыка в компактной карточке обрезается на двух строках (теряется «→ N ур.», в модалке видно). Плашки уведомлений и предупреждение о поломке тоже сдвигают экран за пределы одной высоты — принято как допустимое.
15. **Подложка под вкладками** — цвет `--page-bottom` захардкожен под градиент-заглушку; при своём фоне `bg` будет видна зелёная полоса, пока цвет не подобран.
16. **«Добавить часы» к уже истёкшей смене (было и в старом интерфейсе, v2 расширяет окно)** — `add_hours` не зовёт `work_check_done` перед валидацией: при `end` в прошлом смена продлевается (выплата за отработанное откладывается, ресурсы списаны). В v2 на быстром переходе нет overlay до прихода `/status`, а вкладка `/v2/work`, оставленная открытой после конца смены, держит форму живой. Фикс: `work_check_done(state)` в начале обоих `add_hours`-endpoint'ов, либо `GET /status` из JS, когда `[data-end-ts]` дошёл до нуля.
17. **Гонка быстрого перехода:** на свежем пути overlay нет, и ответ load-запроса `/status` может прийти ПОСЛЕ ответа на действие, нажатое сразу после открытия страницы, — экран на мгновение покажет состояние «до действия» (исправляется следующим действием/переходом). Тот же swap сворачивает только что раскрытую вакансию.
18. **Окно свежести не продлевается сохранением:** успешный persist означает «память = Sheets», но отметку синхронизации двигает только `/reload` — через 60 с активной игры переход снова идёт в Sheets.
19. **Каркас — что придётся дописать для следующих экранов:** нет компонента «кнопка с ценой» (чипы часов заточены под Работу); подсветка активной вкладки захардкожена на «Главную» (понадобится для «Персонажа»); ветвление экранов в `_build_v2_view` — if-цепочка.
21. **Длинные значения в однострочных блоках не проверены на устройстве:** итог чипов при «Max» с пятизначными числами и полоска ресурсов обрезаются справа (`overflow: hidden`), если не помещаются даже мелким шрифтом; процент в компактной карточке сессии при многодневном таймере переносится на вторую строку.
20. **Активная смена с `work_type=None`** (битый сейв) — экран «Работа» показывает вакансии, старт отвечает «уже работаешь». В старом интерфейсе так же.
11. **Тесты:** не проверяются картинки `bg` / `logo` / `icon-*` / `tab-*` и приоритет webp над png; `steps_pct` не проверен на связку с `can_use / max_steps`. JS (`syncEnergyBar`, `pageshow`, `openHashSection`) — только вручную в браузере, JS-раннера нет.


### 6.35. Экран «Приключение» v2: мелкие замечания из ревью `[L / S / todo]`

Из код-ревью + BMAD экрана `/v2/adventure` (4.69.2.2, 0.2.7q). Medium исправлены сразу: кнопка итога гаснет на время запроса (`hx-disabled-elt`), длительность прогулки добавлена на кнопку «Начать» (вместо снятого `hx-confirm`), шансы в сетке без переноса пятой плашки, тесты состояния «время вышло, итог не подведён» и самого подведения итога, устаревшая строка в `docs/web_v2.md`. Остались Low:

1. **Часы телефона расходятся с сервером — у остальных таймеров** (карточки сессий, энергия) поправки нет; у дорожки она сделана в 0.2.7q (`data-journey-now-ts` → сдвиг в `syncJourney`). Направление: общий сдвиг для всех таймеров в `_scripts.html`.
2. **Нет `start_ts` / `end_ts <= start_ts` у идущей прогулки** (битый сейв) — человечек стоит дома, кнопка итога не появляется до перезагрузки страницы. Направление: отдавать `data-journey-end-ts` всегда, когда есть конец; в JS считать хотя бы «время вышло».
3. **`end_ts = None` при `active = True`** — экран без списка и без кнопки (в старом интерфейсе то же зависшее состояние, но список там не скрыт). Направление: предупреждение вместо дорожки.
4. **Картинка человечка обязана смотреть влево** — разворот `scaleX(-1)` применяется и к картинке (записано в `img/README.md`, но хрупко).
5. **Макрос `ui.num` не используется в `screen_header` и `_work_fragment.html`** — два способа форматировать числа в v2.
6. **`ui.price_button` скрывает ресурс с нулевой ценой** (`if steps`) — при скидке до нуля цена исчезнет с кнопки; учесть в Спортзале / Кузнице.
7. **Нехватка ресурсов в строке прогулки показана только цветом** (красная цена; плашку «нет ресурсов» убрали, чтобы цена помещалась в одну строку) — различимо не для всех; подробность есть в раскрытой прогулке.
8. **Длительность «1 дн. …» в строке прогулки на 340 px может обрезаться** — сейчас недостижимо (максимум 6 ч, скорость только сокращает).
9. **JS дорожки не исполняется тестами** (в проекте нет JS-раннера): проверяется только наличие порогов и функции; движение во времени и появление кнопки итога вживую не проверялись.
10. **Нет тестов**: фрагмент «Приключения» через `/reload`; «Надеть» / «Продать» из плашки итога, отправленные с этого экрана; ветки с картинками (`adventure-*`).
11. **Подтверждения перед стартом нет** (в старом интерфейсе `hx-confirm`) — осознанно, как на «Работе»; вернуть, если владелец попросит.


### 6.36. Экран «Спортзал» v2: мелкие замечания из ревью `[L / S / todo]`

Из код-ревью + BMAD экрана `/v2/gym` (4.69.2.3, 0.2.7r). Исправлено сразу: стили цены навыка не применялись (их перебивал `.walk-rates`), значки из двух эмодзи обрезались, при обнулении таймера на открытом экране не было способа завершить тренировку (добавлена кнопка «Завершить тренировку», общий механизм `data-claim-*`), экран предлагал кнопки при `training.active` без имени навыка, тренируемый навык показывал уже уплаченную цену красным, навыки вне групп терялись бы без группы «Прочее»; усилены тесты (суммы уровней, точка по группам, деньги и полный текст подтверждения, частичная нехватка, отметка только своего навыка). Остались Low:

1. **Время тренировки латиницей** (`12h 30m`, `_format_real_time`) — на «Приключении» по-русски (`format_minutes`); то же на «Работе» и в старом интерфейсе. Направление: отдавать минуты в `cost` и форматировать единообразно во всём v2.
2. **Запоминается только группа, раскрытый навык — нет**: после отказа сервера группа открыта, навык свёрнут.
3. **«Не хватает: 💰 0.00 $»** — нехватка меньше цента (деньги дробные после банка) показывается нулём, кнопки нет. Корень в `_build_gym_skills` (общий со старым интерфейсом): сравнивать округлённые значения.
4. **Цена навыка 28–30 уровня на 340 px** — на грани ширины строки; при переполнении хвост (время) обрезается без многоточия. В Chrome проверен 23-й уровень; максимальные не проверялись.
5. **У «Работы» нет кнопки завершения при обнулении таймера** — у «Приключения» и «Спортзала» теперь есть; для единообразия добавить (`data-claim-*`).
6. **STALE-ответ вставляет блок со стилями старого интерфейса** внутрь `#status-bar` (общий `_stale_response`) — работает, но выглядит чужеродно на всех экранах v2.
7. **Тесты читают `web/static/v2/app.js` по относительному пути** в двух местах — падают при запуске pytest не из корня.
8. **Ветка «Недоступно.»** (`available=False`) недостижима с текущими данными и не покрыта тестом.
9. **JS не исполняется тестами**: запоминание группы, раскрытие по одному, кнопка завершения — проверены только в Chrome вручную (кнопка завершения — не проверена вовсе).
10. **Обобщённый обработчик `details[name]`** затрагивает «Работу» и «Приключение» (у них `name="vacancy"`) — по коду поведение то же, в браузере после правки не перепроверялось.


### 6.37. Экран «Банк» v2: мелкие замечания из ревью `[L / S / todo]`

Из код-ревью + BMAD экрана `/v2/bank` (4.69.2.4, 0.2.7s). Одна существенная находка в коде (сброс выбранной операции) и Medium по тестам исправлены сразу (нестрогая проверка `201 or 200`, выбор раскрытой операции и разметка панелей, разметка поля суммы и кнопки «всё», операция «Снять», исчерпанный лимит). Заодно исправлено: раскрытая форма остаётся раскрытой после ответа сервера; Enter в поле после «Всё» отправляет операцию «всё», а не целую сумму; «в день» показывается с тремя знаками (доли цента при небольшом депозите); остаток меньше цента на кнопке «всё» показывается с тремя знаками. Остались Low:

1. **Причина серой кнопки видна только во всплывающей подсказке** (`title`) — на телефоне её не посмотреть; при серых «Внести» и «Снять» одновременно непонятно, что делать. Направление: строка-пояснение под кнопками.
2. **«Погасить всё» при кошельке ровно в размер долга**: через несколько секунд долг подрастает, сервер отвечает «Нет долга для погашения», хотя долг есть (`_validate_and_apply_bank_op`, ветка `repay_all` — не различает «нет долга» и «не хватает денег»; было и в старом интерфейсе).
3. **Максимум устаревает, пока экран открыт** (проценты идут каждую секунду): «Взять» на весь доступный лимит при долге с копейками около .99 через несколько минут даёт отказ «Не удалось взять кредит N $» (текст не объясняет причину); «Погасить» на `ceil(долг)` после перехода долга через целое оставляет хвост, который показывается как красное «0.00 $».
4. **Серверная проверка лимита** (`_validate_and_apply_bank_op`, `max_loan - int(loan)`) и `loan_available` в `_build_bank_view` считают от целой части долга — старый интерфейс показывает «доступно» на 1 $ больше, чем можно взять; новый экран считает сам (`floor(limit − долг)`). Привести к одному расчёту.
5. **Ввод вида `1e3`** в поле суммы на компьютере: подпись кнопки «Внести 1 $», сервер ответит 422 без сообщения на экране.
6. **Ключ `v2.bank.locked`** считается, но шаблон его не читает (использует `open` у каждой карточки).
7. **С заголовком нового интерфейса тестом отправляется только «Внести»**; остальные шесть операций полагаются на общий `_render_dashboard_or_stale`. Смешанные состояния (депозит открыт, кредит закрыт и наоборот) тестом не покрыты.
8. **JS не исполняется тестами**: раскрытие форм, быстрые суммы, режим «всё», подпись кнопки, ссылка в Спортзал — проверены в Chrome вручную (ссылка и сами операции — не проверены).
9. **Повторное ревью 02.12.2026** — исправлено сразу: серая кнопка недоступной операции была полупрозрачной и плохо читалась; «пыль» от дробной арифметики (меньше 0.0005 $) предлагалась как «всё · 0.000 $»; пустая строка под суммой депозита при прибыли меньше 0.0005 $ в день; добавлены тесты на остаток меньше цента и границы суммы на плитке.
10. **Плитка Банка и экран расходятся на остатке меньше полцента**: экран предлагает «Снять всё · 0.003 $» (порог 0.0005), а плитка на главном значок депозита не показывает (порог 0.005) — будто депозит пуст.
11. **Операции «всё» с суммой меньше цента пишут в историю `amount=0.0`** (`bank._deposit_all` / `_withdraw_all` / `_repay_loan_all` округляют до двух знаков) — с нового экрана такие операции стали достижимы.


### 6.38. Экран «Инвентарь» v2: мелкие замечания из ревью `[L / S / todo]`

Из код-ревью + BMAD экрана `/v2/inventory` (4.69.2.5, 0.2.7t). Исправлено сразу: запомненный фильтр типа скрывал свежую находку (фильтр больше не запоминается между заходами — хранится только сортировка); расходники из магазина получали плашку грейда «?» и имя «Food» (теперь имя предмета, без плашки, свой текст на чипе); сломанный рюкзак показывал «+0 слотов» вместо номинала; сортировка меняла только видимый порядок (теперь переставляются узлы — порядок для клавиатуры и VoiceOver совпадает); усилены тесты (ссылка «В инвентарь», рюкзак по грейду, цена с «Торговцем» в разметке, вкладки всех экранов). Остались Low:

1. **«Новые» — это место в списке, а не время находки**: предмет, снятый или вытесненный при «Надеть», добавляется в конец инвентаря (`equipment._equip_from_inventory`) и встаёт наверх, выше настоящих свежих находок. Чинить — менять порядок вставки в игровой логике (вставлять на место надеваемого) либо хранить время получения.
2. **Находка скрыта фильтром, если прогулка завершилась при открытом экране инвентаря** с выбранным типом (между заходами фильтр уже не хранится — исправлено по итогам повторного ревью). Направление: сбрасывать фильтр, когда в списке появился предмет скрытого типа.
3. **Устаревший индекс из второй вкладки / с другого устройства**: окно «Продать «Кольцо A»…» называет предмет, а сервер продаёт то, что сейчас лежит по этому индексу (свойство index-based endpoint'ов, было и раньше). Направление: слать отпечаток предмета и отклонять при несовпадении.
4. **Плашка «Нашли предмет» с кольцом на главном** — четыре кнопки в ряду («На палец 1», «На палец 2», «Продать», «В инвентарь»), ряд переносится на 2–3 строки.
5. **Нечисловой бонус** роняет общий `_sort_inventory_view` (`int(bonus)`) раньше, чем сработает защита в `_v2_item_bonus`; ветка `orig_index` вне диапазона недостижима — обе не покрыты тестами.
6. **JS не исполняется тестами**: фильтр, сортировки, «Дубли», запоминание сортировки — проверены в Chrome вручную; что фильтр не хранится между заходами, проверено только поиском по тексту `app.js`.
7. **«Дубли»: третий одинаковый предмет никогда не дубль** — все члены группы из трёх и более получают «Пара для крафта», хотя пара только одна (надет шлем S, в инвентаре три шлема C — ни один не в «Дублях»). Направление: помечать парой чётное число, остальных проверять как обычно.
8. **«Дубли»: пара для крафта исключается и при закрытой Кузнице** (нет forge-навыка) — крафтить нельзя, а предмет всё равно не считается дублем.
9. **«Дубли»: надетый выигрывает ничью при любом качестве** — надетый S+ с качеством 0.3 делает дублем такой же S+ с качеством 100, хотя тот — готовая замена почти сломанному.
10. **«Дубли»: предмет с нулевым бонусом** (бонус 0 или не задан, рюкзак неизвестного грейда) помечается дублем сломанного: «Есть не хуже: надет S · +4 Stamina · сломан». Безвредно (такой предмет и правда бесполезен; обычные находки имеют бонус от 1), но причина звучит странно.
11. **Качество с двумя знаками на 340 px**: у предмета с «качество 100.00» зазор до плашки грейда около 3 px — в браузере после правки не пересматривалось.
12. **«Дубли» не знают про наборы экипировки** (`state.equipment_presets`): предмет, сохранённый в наборе, может попасть в «Дубли»; после продажи загрузка набора сообщит, что предмет потерян, и оставит текущий.
13. ✅ (0.2.9) **Плашка «Нашли предмет» показывает цену без «Торговца»** и без `v2money` (`_notices.html`, `ev.drop.price`): в окне «Продать за 100 $?», а на счёт приходит 120.00 $; на экране инвентаря тот же предмет стоит 120.00 $. Было до этой задачи. Направление: отдавать в событии `sell_price` и форматировать фильтром.
14. **Надевание рюкзака похуже переполняет инвентарь** (`_validate_and_apply_wear` считает замену «ноль в ноль», а вместимость зависит от грейда рюкзака): надет S+ (+10), занято 18/20, «Надеть» на рюкзак C (+2) → 18/12, находки уходят в ожидание или принудительную продажу. Игровая логика, было и в старом интерфейсе; новый экран делает это одним нажатием рядом с вердиктом «▼ этот хуже». Направление: отказ или подтверждение, если предметов станет больше новой вместимости.
15. **В старом интерфейсе сортировка инвентаря сбрасывается после «Надеть» / «Снять»**: `web_equipment_wear` / `unwear` кладут её в `context['_inventory_sort']`, который никто не читает (продажа передаёт `inventory_sort=sort` правильно). Новый экран не затронут — сортирует сам.
16. **Повторное ревью 02.12.2026** (три ревьюера по обоим экранам) — исправлено сразу: кольцо считалось дублем рядом с парой для крафта (после крафта второй палец остался бы пустым); сломанный предмет высокого грейда предлагался к продаже из-за целого низкого; запомненный фильтр типа скрывал находку; в подписи заменяющего предмета появилась пометка «сломан» (на практике видна только у предметов с нулевым бонусом — см. пункт про нулевой бонус); два одинаковых надетых кольца больше не считаются парой для крафта; фильтр забывается, когда продан последний предмет типа; добавлены тесты на ничьи, пары и границы; сортировка работает и при заблокированном хранилище браузера.



### 6.39. Экран «Экипировка» v2: мелкие замечания из ревью `[L / S / todo]`

Из код-ревью + BMAD экрана `/v2/equipment` (4.69.2.6, 0.2.7u). Исправлено сразу: числа подбора («сейчас +N», «Бонус: было → станет») считали сломанные предметы по номиналу и расходились со сводкой сверху и со списком изменений (теперь всё по действующему бонусу, от одной и той же цели); предпросмотр предлагал «Применить», на который сервер ответил бы отказом из-за переполнения инвентаря; «Этот набор уже надет» показывалось, когда предметы набора проданы; предупреждения движка выводились сырыми английскими строками; вопрос о вместимости задавался и при замене рюкзака на лучший; точка «есть что надеть» горела на сломанном предмете; предмет в слоте «Ноги» из старого сейва был бы невидим и неснимаем; предмет без качества вставал первым среди кандидатов; добавлены тесты (потерянный предмет набора, отказ при полном инвентаре, ошибки подбора и наборов на экране, рюкзак в пустой слот, вердикты). По просьбе владельца после ревью: проверка места при переодевании переведена с промежуточного пика на итог (`loadout_final_inventory_size`, правка в `loadout.py` — действует и в CLI, и в старом интерфейсе); на кнопках подбора — «+текущий → +максимум»; автоподбор считает сломанный предмет за ноль (`loadout._bonus_for`) и больше его не выбирает; в предпросмотре — итог по каждой меняющейся характеристике, с потерями. Остались Low:

1. **Сохранение набора с существующим названием заменяет его без вопроса** — на экране есть только подсказка. В старом интерфейсе подтверждение стояло на любом сохранении. Решение владельца — «подтверждение только у удаления».
2. **Тексты ошибок сервера говорят «preset» / «characteristic»** (общие со старым интерфейсом) — на русском экране выглядят чужеродно.
3. **Сломанный надетый предмет показывает номинал** («+1 Energy Max · сломан»); старый интерфейс писал «+0». В «Инвентаре» так же — номинал с пометкой.
4. **Нет вердикта, когда надетый предмет сломан, а кандидат с другой характеристикой**: целый кандидат ничем не отмечен, хотя надетый даёт ноль.
5. **Устаревший индекс кандидата** после продажи в другой вкладке: сервер проверяет только, что предмет по этому индексу подходит слоту, — может надеться другой предмет того же типа (то же, что 6.38 про продажу).
6. **`maxlength=40` у названия набора — только в браузере**; `/api/preset/save` принимает любую длину (вёрстка обрезает многоточием).
7. **Слабые места тестов**: порядок «было → станет» в предпросмотре не проверяется; нет теста на несколько наборов и на ветку «набор уже надет».
8. **JS не исполняется тестами**: вкладки, сохранение вкладки после действия, принудительная вкладка предпросмотра, раскрытие одного слота — проверены в Chrome вручную.


### 6.40. Экран «Кузница» v2: мелкие замечания из ревью `[L / S / todo]`

Из код-ревью + BMAD экрана `/v2/forge` (4.69.2.7, 0.2.7v). Исправлено сразу: предметы с качеством 99…100 попадали в список ремонта с подписью «Не хватает ресурсов даже на 1%» (дело не в ресурсах — до 100 меньше целого процента) и завышали счётчик вкладки; предпросмотр крафта предлагал «Скрафтить», когда новый предмет некуда положить; «хватит примерно на N шагов» не учитывало потолок 100; предложенный процент завышался на 1 из-за дробной погрешности; быстрые значения назывались «+5», хотя ставят значение, а не прибавляют (теперь «5%»); выбранное быстрое значение не подсвечивалось до первого нажатия; предупреждение на главном вело в старую кузницу; добавлены тесты (точки готовности, подпись крафта, предпросмотр без ресурсов и при занятой кузнице, рюкзак, атрибуты сортировки, старый интерфейс при идущей операции). Остались Low:

1. **Сервер молча уменьшает процент ремонта до доступного** (`_validate_and_apply_repair`): если ресурсы потрачены с другого устройства после открытия экрана, в окне «на 8%, спишется X», а починится меньше. В пределах одной страницы текст точен. Было и в старом интерфейсе (там в окне не было цены).
2. **Устаревший ключ `inv:N`** после продажи в другой вкладке: ремонт применится к другому предмету, чем назван в окне (общее свойство адресации по индексу, см. 6.38 / 6.39).
3. **Точка готовности у группы крафта не учитывает место в инвентаре**: какие два предмета выберет игрок, заранее неизвестно — нехватка места видна только в предпросмотре.
4. **Износ считается только от шагов на работу, тренировки и приключения** — шаги, потраченные в самой кузнице, предметы не изнашивают; оценка «хватит на N шагов» приблизительная.
5. **Тени вместо обводки сделаны не везде**: в «Кузнице» и у вкладок — тень, а чипы «Инвентаря» (тип, сортировка, «Дубли»), кандидаты на замену в «Экипировке» и строки её предпросмотра остались с обводкой. Привести к одному виду.
6. **Главный экран с двумя плашками уведомлений не помещается без прокрутки** — нижний ряд плиток уходит под вкладки (было и раньше; без плашек помещается).
7. **JS не исполняется тестами**: вкладки (в том числе «Экипировка» после перехода на общую `makeTabs`), форма ремонта, сортировка, выбор пары, `#craft` — проверены в Chrome вручную; кнопка «Забрать» и окна подтверждения — нет.


### 6.41. Экран «Персонаж» v2: мелкие замечания из ревью `[L / S / todo]`

Из код-ревью + BMAD экрана `/v2/character` (4.69.2.8, 0.2.7w). Исправлено сразу: рекорд серии показывался меньше текущей серии (рекорд обновляется на смене дня, серия уже включает сегодняшний); «Дней в игре» и «Всего пройдено» отставали на сегодняшний день; красный счётчик на вкладке был выцветшим (лежал внутри приглушённого значка); «До N-го уровня» показывал опыт, а не шаги (с «Обучением» шагов нужно меньше); блок назывался «Восстановление энергии» при английских названиях остальных; кнопка «Распределить очки» в плашке вела на тот же экран; отрицательное число очков включало кнопки; счётчик привязывался к вкладке по номеру, а не по ключу; длинный титул обрезался без многоточия; усилены тесты (все экраны без счётчика, кнопка в плашке, титул, нулевое состояние, сломанный предмет). Остались Low:

1. ✅ **Исправлено в 0.2.7y** (решение владельца 04.12.2026): **«Спортзал · Stamina +12%» — не ровно 12% от шагов**: `skill_bonus.stamina_skill_bonus_def` считает `round(today / 100) * stamina` (округляет до умножения), остальные три бонуса — `round(today / 100 * x)`. При 8 049 шагах и Stamina 12 выходит +960, а не +966. Игровая формула, было всегда; исправление — правка баланса, решает владелец.
2. **«Всего пройдено шагов» на старых сохранениях меньше «потрачено»**: накопитель `total_walked` появился позже (4.62.1.1.1) и считает только с того момента.
3. **Первый кадр экрана до синхронизации** может показать «До 5-го уровня: 0 шагов» при 100%, если уровень ещё не пересчитан (страница рисуется без финализаторов, через секунду приходит свежий фрагмент).
4. **Speed 100% и больше** — подсказка обещает «короче на 100%+» (известный открытый пункт про Speed ≥ 100, не новый).
5. **JS на этом экране нет**; распределение очка и окно подтверждения из браузера не проверялись.


### 6.42. Экран «Достижения» v2: мелкие замечания из ревью `[L / S / todo]`

Из код-ревью + BMAD экрана `/v2/triumphs` (4.69.2.9, 0.2.7x). Исправлено сразу: вкладка «Несобранные» оставалась пустой, когда ждёт сбора только печать (а плашка на главном вела именно туда) — печати теперь в этом списке; точки ступеней у закреплённых показывали одну несобранную вместо всех; дробные значения округлялись до порога («24.0 / 24» при 23.96); добавлены тесты (сбор печати с экрана, пустое состояние новой игры, «×» плашки на главном, округление). Остались Low:

1. **«Осиротевшие» записи** — ID достижения, которого больше нет в каталоге: в очереди сбора они считаются в «Не собрано», но строки для них нет, убрать можно только «Собрать все»; в списке закреплённых они занимают место, и при трёх таких закрепить новое нельзя, а открепить нечего. Было и в старом интерфейсе.
2. **NaN / бесконечность в значении счётчика** уронили бы `_v2_triumph_number` (`int(nan)` вне `try`). Ни один счётчик такого не даёт — теоретически.
3. **JS не исполняется тестами**: вкладки и открытие «Несобранных» по `#unclaimed` проверены в Chrome вручную; сбор, закрепление и титул из браузера не нажимались.
---

## Большая цель

**Текущий фокус (апрель 2026):** наладить надёжную синхронизацию шагов iPhone -> Google Sheet + закрыть накопленные баги.

Порядок работ:
1. **4.1** — ручной ввод шагов (1 час, независимый, разблокирует всё).
2. Дешёвые баги: **2.2** (округление энергии), **2.5** (голые `except:`), **2.7** (`>=` в уровнях). Суммарно ~2-3 часа.
3. **4.14** + **4.13** + **4.15** — конвейер шагов через Apps Script и iOS Shortcut. 4-8 часов. (4.16 закрыта 2026-04-27 — Fitness API удалён.)
4. **4.17** — PyInstaller-сборка `.app` для Mac. 2-3 часа.

Долгосрочно, если решишь развивать дальше: **1.1 (GameState)** — корневой рефакторинг, разблокирующий тесты, мультисейв и большинство остальных задач. Три бага из `bugs.txt` умирают сами после него.

---

## Как работать с этим файлом

- Статусы правь прямо в заголовке задачи: `[H / L / in-progress]`, `[H / L / done]`.
- Когда задача сделана — `done` + 1-2 строки итога под ней (что изменилось, какие файлы, в какую сторону).
- Новые задачи добавляй в соответствующий раздел с той же схемой `[Impact / Effort / Status]`.
- Если задача блокирована другой — `blocked by N.N` в статусе.

### 6.43. Ввод шагов и банк (0.2.8): мелкие замечания из ревью `[L / S / todo]`

1. **CLI, ввод шагов через полночь.** Если CLI висит на приглашении через полночь и смена дня ещё не прошла, лимит 20 000 сверяется со вчерашним значением: первый ввод нового дня может отклониться («Сейчас 3 000 — введи не больше 23 000»), а меньшее число — молча «оставлено как было». Направление: в начале `steps_today_set` вызывать `save_game_date_last_enter(state)`, как это делает веб `_apply_new_steps`.
2. **CLI, погашение кредита.** `full = ceil(долга)` считается до `input()`. Если за время ввода долг вырос больше чем на цент за следующий целый доллар (200.995 → 201.02), ввод предложенной суммы — частичный платёж, остаётся несколько центов. Направление: передавать в `_repay_loan` намерение «закрыть полностью» или пересчитывать ceil после ввода и переспрашивать.
5. **Смена дня: «new_day» от отброшенной смены (редкая гонка).** Если между загрузкой облака и сохранением смены дня успел записать другой процесс, отброшенная смена дня уже записала `new_day` в историю и сработал hook достижений. Обычный случай (другой процесс сменил день раньше) с 0.2.9 закрыт: ввод шагов сначала берёт облако. Направление: отложенные события, как `deferred_events` в 4.48.5.1.1.
6. **Ввод шагов при конфликте смены дня.** Шаги не записываются, после перезагрузки страницы их надо ввести снова — в тосте не сказано, что ввод пропал. Направление: дописать в тост «шаги не сохранены — введи ещё раз».
8. **6.14 — прямая индексация остаётся** (`item["field"][0]`) там, где предмет заведомо экипировка или результат дропа: `equipment.py` (замена в слоте, список слотов), CLI-крафт в `forge.py`, `drop.py`. Сейчас предметов с пустыми полями там не бывает (еду не надеть и не скрафтить). Направление: при появлении надеваемых расходников (4.7) перевести и их на `item_fields.first`.
9. **`/api/steps` 409 при чужой ошибке.** Если `try_reload_state` упал не из-за конфликта, но уже сменил день в памяти, `_apply_new_steps` отвечает 409 «обновлено извне». Направление: флаг конфликта в `ReloadStatus`.
7. **CLI: конфликт при сохранении смены дня на старте** (`init_game_state`) молча глотается (было и раньше). Направление: проверять `'STALE'` и перечитывать облако, как в вебе.
4. **`POST /api/steps` около полуночи.** Валидатор `ts` принимает только сегодняшний день сервера: показание, снятое в 23:59:58 и дошедшее в 00:00:02, получит 422 и во вчерашний день не попадёт. Ярлыка iPhone (4.13) пока нет — решить при его подключении (например, принимать вчерашний `ts` в пределах нескольких минут и писать только в журнал, без применения к сегодняшнему состоянию).
3. **История: прощённые доли цента.** При закрытии «с пылью», когда в кошельке ровно сумма платежа, списывается `min(долг, кошелёк)`, остаток меньше цента прощается; событие `repay_loan` пишет `closed=True` без признака этого. Направление: поле `dust=True` в событии.

### 6.44. Сохранение и загрузка (0.2.9f): мелкие замечания из ревью `[L / S / todo]`

Ревью 07.12.2026 (код-ревью + BMAD) правок 6.3 / 6.4 / 6.18 / 6.31. Только записано.

1. **STALE-подсказки строят diff против пустого ответа.** `web/main.py` (`_persist_and_handle_stale`, `_stale_response`, `_stale_response_full_page`, `_stale_json_response`) и `persistence.handle_stale_prompt` читают `GameStateRepo().load()` без проверки: в окне clear→update diff «всё сброшено» попадает в тост / CLI-подсказку и в history (`sync_conflict`). Состояние не применяется.
2. **`save_safe` в том же окне** читает `load_meta() = 0.0` и пропускает конфликт — одно из двух сохранений теряется. Лечится записью без `clear()` (остаток 6.3).
3. **Стартовая загрузка при пустом ответе** берёт локальный `state.json` (`load_data_from_google_sheet_or_csv`), в том числе на Reload после STALE в CLI — может подняться устаревший локальный снимок; сохранение смены дня на старте тогда защищает только `save_safe` (см. п. 2).
4. **Команда `l` в CLI:** сетевую ошибку не ловит; после загрузки нет смены дня, сверки со steps_log и `take_snapshot()`; проводка `load_from_cloud` (замыкание в `play()`) не покрыта тестом.
5. **Пустая таблица по-настоящему** (новая установка, DRY_RUN) — `/reload` всегда ok=False, плашка «Cloud sync failed» до первого сохранения.
6. **6.18, игрок до 4.62.4:** пустая очередь без флага, но смена дня на старте уже положила в очередь новое достижение → синтезация старых ступеней пропускается навсегда. У владельца не воспроизводится.
7. **`_backfill_longest_shift_from_history`** на старте меняет память без сохранения — в вебе затирается следующим reload (тот же класс, что 6.4).
8. **CLI-финализатор приключения** без save-first/отката: при STALE + Reload события `drop` / `adventure_done` уже записаны в history.
9. **Тесты:** откат pity не покрыт для принудительной продажи при полном рюкзаке; нет теста «Iron Worker открывается тем же событием `work_done`» и смены ровно в рекорд; `_sample_with_triumph` кладёт в dict посторонний ключ `_triumph_id`.

### 6.45. История, отчёт и блокировка на время синхронизации (0.2.9f): мелкие замечания из ревью `[L / S / todo]`

Ревью 07.12.2026 (код-ревью + BMAD) правок 6.32 / 6.23 / 6.21. Только записано.

1. **`drop_pending` в отчёте может описывать уже решённую находку:** продана или подобрана в другом интерфейсе — строка «Находка при полном рюкзаке (отложена)» всё равно есть (при авто-подборе — вместе с «Подобрана отложенная находка»). События `drop_resolved_*` в отчёт не входят.
2. **`choice='reload'` пишется для любого web-конфликта,** включая `/api/*` (клиент получает ошибку, ничего не перезагружается) и конфликт смены дня до повторного чтения.
3. **`slots_changed`** считается до применения — включает слоты, которые применение пропустило («предмет не найден»); `loadout_optimized` / `preset_applied` пишутся до сохранения и остаются в истории при STALE (порядок был и раньше).
4. **Строки ремонта / крафта** не говорят, что отремонтированный надетый предмет вернулся в инвентарь, а не в слот; у крафта нет характеристики; типы и грейды — сырые ключи (`Helmet`, `a-grade`), как в старых строках.
5. **`report._num`:** число строкой даёт «?», `nan` / `inf` печатаются как есть.
6. **Блокировка на время синхронизации:** проглоченное нажатие никак не подсвечено (кроме текста оверлея); кнопки `hx-get="/status"` не блокируются; тесты — проверка наличия строк в скрипте (JS-раннера нет), поведение проверено вручную в браузере 07.12.2026 (на телефоне — нет).

### 6.46. Новый интерфейс 0.2.9g–j: мелкие замечания из ревью `[L / S / todo]`

Ревью 08.12.2026 (код-ревью + BMAD) вчерашней работы: общие значки, окно прогулки, подписи на карте, удержание заголовка. Среднее исправлено в 0.2.9k; ниже — только записано.

1. **Значки без нарисованной пары.** _(0.3.0l: часы, «Кредит» и замок — картинки; в окне сессии ⏱ ⏳ 📅 🏁 остались эмодзи — см. 6.60.)_ Часы 🕑 (в таблице есть, файла `icon-time` нет) — стоят эмодзи рядом с нарисованными шагами и энергией на «Работе», в «Спортзале», «Кузнице», окне прогулки; в окне сессии нарисован только мешочек денег; «💸 Кредит» и 🔒 в «Банке» — эмодзи.
2. **`v2icons` без картинки** выводит эмодзи голым текстом, `ui.mini` — в `<span aria-hidden>`; эмодзи с селектором варианта (🗺️) в таблицу не попадёт; составной значок навыка «🏋⚡» даёт эмодзи рядом с нарисованным.
3. **Окно прогулки:** нет перевода фокуса и блокировки прокрутки страницы под окном; обработчик прокрутки пересчитывает положение на каждое событие; числа 369 / 100 / 132 / 14 разнесены между CSS и JS.
4. **Нехватка в окне** передана только красным цветом и числом в скобках — словами не сказано, почему нет кнопки «Начать» (решение владельца: плашку «Не хватает» убрать).
5. **«Дубль» в «Кузнице»:** пояснение осталось только во всплывающей подсказке `title`, на телефоне она не показывается (решение владельца: оставить только слово).
6. **Подписи точек на карте** стали длиннее («25к · 🏃 22.8к 🔋»); ширина на экране 340 px не проверена; у закрытых прогулок тоже видна цена.
7. **`keepTapAnchor`:** собственная прокрутка игрока в те же 400 мс читается как сдвиг страницы; `scrollBy` без `behavior: "instant"`.
8. **Кнопка «Дом»** (выключена): при включении на карте будет две ссылки с одинаковой подписью «На главный экран».
9. **Тесты:** нет проверок значка в заголовке «Депозит», кнопок «На палец» в уведомлении, значков в окнах тренировки / приключения / кузницы; тени не проверяются вовсе; поведение скриптов — проверка наличия строк.
10. **Точки на карте** увеличены с 40 до 54 px — это +35%, а не +30%, как называлось в обсуждении.

### 6.47. Игроки, шаг 1 (0.2.9l): мелкие замечания из ревью `[L / S / todo]`

Ревью 08.12.2026 (код-ревью + BMAD) задачи 4.53.1. Среднее исправлено сразу (защита хранения, правило имени, где назначать игрока); ниже — только записано, большая часть закрывается следующими шагами 4.53.

1. **По умолчанию текущий игрок — владелец.** Любой путь, который не назначил игрока (поток, фоновая задача, пропущенный маршрут), работает со состоянием владельца. Для веб-сервера после появления входа нужен строгий режим: нет игрока — отказ (записано в 4.53.5).
2. **Состояния игроков не выгружаются из памяти:** нет вытеснения неактивных и блокировки от одновременных запросов одного игрока (4.53.3).
3. ~~`web.sync._last_reload` общий на процесс~~ — по игроку с 0.2.9n; `history.CLIENT` оставлен общим намеренно (метка интерфейса процесса).
4. **`StepsLogRepo.append` / `for_day`** по умолчанию подставляют владельца — вызывающий код должен передавать текущего игрока (4.53.2).
5. **`game.state = None` при Reload в CLI** теперь выгружает только текущего игрока — для одного игрока поведение прежнее, тестом не закреплено.
6. **`unittest.mock.patch.object(game, 'state', …)`** со свойством не работает (падает на выходе) — в тестах использовать присваивание или `monkeypatch.setattr`.
7. Нет теста «два игрока через настоящий HTTP-запрос» — появится вместе со входом (4.53.5 / 4.53.8).

### 6.48. Игроки, шаг 2 — хранение (0.2.9m): мелкие замечания из ревью `[L / S / todo]`

Ревью 08.12.2026 (код-ревью + BMAD) задачи 4.53.2. Среднее исправлено сразу; ниже — только записано.

1. **Первое сохранение нового игрока двумя процессами сразу:** оба видят «листа нет», оба проходят проверку конфликта — второй перезаписывает первого без предупреждения. Тот же класс, что 6.5 (проверка и запись — два запроса).
2. **Каждое чтение шагов и истории скачивает общий лист целиком,** со всеми игроками; при росте числа игроков и записей — медленнее и ближе к лимиту запросов.
3. **`storage.append_steps` / `steps_for_day` для владельца не передают `user_id`** (полагаются на значение по умолчанию в `StepsLogRepo`) — «кто владелец» задан в двух местах.
4. **Имя листа не резервируется:** существующий лист `game_state_<что-то>` (ручная копия) станет сейвом игрока с таким именем.
5. **Игрок без связи и без локального файла** начинает с чистого сейва; позже такой сейв может пройти проверку конфликта и перезаписать облачный (то же у владельца — давняя особенность).
6. **Папка `players/`** создаётся относительно рабочей папки процесса и называется как модуль `players.py`.
7. **Тесты:** нет проверки конфликта (STALE) для не-владельца на его листе, старта не-владельца с локального файла после сбоя сети, DRY_RUN для не-владельца; в `tests/test_storage.py` файлы читаются без закрытия.
8. В `docs/game_console.md` осталось описание сохранения «очистка + запись».

### 6.49. Игроки, шаг 3 — состояние сервера (0.2.9n): мелкие замечания из ревью `[L / S / todo]`

Ревью 08.12.2026 (код-ревью + BMAD) задачи 4.53.3. Среднее исправлено сразу; ниже — только записано.

1. **Состояние не-владельца не загружается само:** на старте загружается только владелец, для другого игрока перезагрузка отвечает «game.state not initialized (игрок …)». Загрузка при первом обращении — шаг 4.53.4.
2. **Статус синхронизации не удаляется вместе с состоянием игрока:** если состояние выгрузить и создать заново в пределах минуты, оно будет считаться свежим.
3. **Первая перезагрузка нового игрока** пишет событие `new_day` (дата была пустой) и создаёт лист простым открытием страницы — принято как способ появления сейва; явное создание игрока — 4.53.4.
4. **Проверки поведения — на уровне функций синхронизации** под `use_player`, с подставной таблицей; через настоящий HTTP-запрос второй игрок не проверен — появится со входом (4.53.5 / 4.53.8).
5. Тесты синхронизации лежат в `tests/test_storage.py`, прежние тесты статуса — в `tests/test_web_main.py`; в `docs/web_v2.md` описание `invalidate_last_reload` без слов «для текущего игрока».

### 6.50. Игроки, шаг 4 — второй сейв и переключатель (0.2.9o): мелкие замечания из ревью `[L / S / todo]`

Ревью 08.12.2026 (код-ревью + BMAD) задачи 4.53.4. Среднее исправлено сразу; ниже — только записано.

1. **Запись в список игроков не повторяется:** если при первой загрузке сейва запись в лист `players` не прошла (сеть), следующая попытка — только после перезапуска сервера. Запись делается до первого сохранения, так что в списке может оказаться игрок без листа.
2. **Пока второй сейв не загружается (нет сети), каждый запрос к нему заново читает таблицу** и задерживает запросы основного сейва (запросы идут по одному).
3. **Второй сейв, в котором ничего не сделали,** при первом открытии после каждого перезапуска сервера заново пишет событие `new_day` и читает историю для отчёта «Пока тебя не было». Обычно первая же синхронизация страницы сохраняет сейв, и это прекращается.
4. **`/api/*` выбирает сейв по той же cookie и своего сейва не называет** — запросы из браузера со второй cookie идут во второй сейв. Скрипты без cookie — в основной.
5. **Переключатель и адрес `/save/…` доступны всем, кто открыл сервер** — до входа (4.53.5).
6. **Создание листа `players`** — два запроса (лист, затем заголовок); чтение заголовок узнаёт по содержимому, но проверки на дубль при одновременной записи нет.
7. **«Первый день проходится» проверен тестом через адреса сервера** на подставной таблице; на iPhone с настоящей таблицей — нет. Экран «Персонаж» у нового игрока показывает «Уровень 0».
8. Проверка шапки главного на 340 px с длинным титулом и переключателем — только расчётом (титул сжимается с многоточием).

### 6.51. Игроки, шаг 5 — вход (0.3.0): мелкие замечания из ревью `[L / S / todo]`

Ревью 08.12.2026 (код-ревью + BMAD) задачи 4.53.5. Среднее исправлено сразу; ниже — только записано.

1. **Паузу можно навязать чужому имени:** пауза считается по имени, а не по устройству — зная имя, можно не давать игроку войти с НОВОГО устройства (запомненные устройства не страдают). Счёт по адресу устройства — вместе с открытым адресом (4.53.7).
2. **Счётчик неверных кодов — в памяти сервера:** перезапуск его обнуляет.
3. **Четыре цифры — слабый код для открытого адреса.** С суточным потолком (20 попыток) перебор занимает больше года, но перед 4.53.7 стоит решить, не требовать ли 6 цифр.
4. **Ссылка-приглашение — часть адреса**, поэтому попадает в журнал сервера и историю браузера; до 4.53.7 передаётся без шифрования.
5. **Признак «защищённое соединение» берётся из заголовка `X-Forwarded-Proto`** без проверки, что его поставил свой прокси, — разобрать в 4.53.7.
6. **Убрать игрока из листа `players` недостаточно, чтобы он вышел:** запомненные устройства живут в файле сервера. Обходной путь — выдать ему новый код; настоящее выключение — 4.53.6.
7. **Нет списка устройств игрока** и выхода «со всех устройств» кнопкой.
8. **У `/api/…` нет своего ключа:** работает только из браузера со входом. Понадобится для быстрой команды iPhone (4.13).
9. **В старом интерфейсе (`/classic`) нет имени игрока и кнопки «Выйти».**
10. **Команда `scripts/invite.py` и цели `make invite*` тестами не запускаются** (проверены функции под ними).
11. **С включённым входом игра проверена только тестами `tests/test_auth.py`;** остальные веб-тесты идут с выключенным входом.
12. **На iPhone не проверено,** делит ли значок на экране «Домой» запомненное устройство с Safari, где открывали ссылку.

### 6.52. Игроки, шаг 6 – приглашения и управление (0.3.0c): мелкие замечания из ревью `[L / S / todo]`

Ревью 09.12.2026 (код-ревью + BMAD) задачи 4.53.6. Среднее исправлено сразу; ниже – только записано.

1. **Пригласивший может догадаться, что приглашение принято:** просроченное неиспользованное место возвращается, принятое – нет. Имени он не узнаёт. Убрать догадку можно, только если не возвращать место никогда (потерянная ссылка тогда сгорает навсегда) – решение владельца.
2. **Текст «Напиши тому, кто тебя пригласил»** ведёт не туда, если пригласил другой игрок: вернуть доступ может только владелец. Формулировка согласована владельцем.
3. **Выданное приглашение нельзя отозвать;** потерянная ссылка занимает место 7 дней.
4. **Начало ссылки** – адрес, по которому игрок сам открыл игру, пока на сервере не задан `TWOWALKS_BASE_URL`. Ссылка, созданная в домашней сети, другу снаружи не откроется – до открытого адреса (4.53.7).
5. **Системное меню «Поделиться» и буфер обмена** браузер даёт только по защищённому адресу; до 4.53.7 кнопка выделяет ссылку и копирует её старой командой. На iPhone не проверено.
6. **Закрытие доступа с другого сервера или руками в таблице** замечается здесь, только когда обновится список игроков в памяти (любой вход, регистрация, экран «Игроки»).
7. **«Был в игре»** пишется на диск не чаще раза в минуту на игрока – перезапуск может потерять последнюю минуту; записи ушедших игроков не чистятся.
8. **Экран «Игроки» читает лист игроков при каждом открытии** (и ещё раз после каждого действия).
9. **Нет общего потолка числа игроков:** каждый новый игрок получает три приглашения (решение владельца – пока без потолка).
10. **У действий шага 6 нет зеркал в `/api/…` и команд в Терминале** (кроме `scripts/invite.py`); в старом интерфейсе их тоже нет.
11. **Если регистрация сорвалась и вернуть ссылку тоже не удалось** (два сбоя таблицы подряд), место у пригласившего занято навсегда.
12. **С настоящей таблицей и на iPhone шаг не проверен;** закрытие доступа и новый код в браузере не нажимались (диалоги подтверждения) – только тесты.

### 6.53. Симулятор (0.3.0e): мелкие замечания из ревью `[L / S / todo]`

Ревью 09.12.2026 (код-ревью + BMAD) задачи 4.71. Среднее исправлено сразу (медиана по всем прогонам; «лучшая стратегия», когда не дошёл никто; причины «почему не куплено»; игрок не знает день наперёд; копилка не бережёт шаги на недоступное; смена не продлевается бесконечно; длительность тренировки сверена с игрой); ниже – только записано.

1. **Не сверен с настоящей историей владельца** – обещано в обсуждении, отложено до второго захода (без снаряжения сравнение нечестное).
2. **Нет строки «навыки, которые игрок не смог взять ни разу»** – обещана в обсуждении; есть только уровни трёх главных навыков к концу.
3. **Вехи и причины – только для одной стратегии на игрока**; уровни персонажа по дням собираются, но не печатаются.
4. **Игрок заходит каждый час** – идеализация; реже заходящий игрок не моделируется.
5. **Разброс шагов по дням (0,35) и по часам выбран на глаз,** один на всех игроков; минимума и максимума шагов нет.
6. **Правило очков уровня «авто»** смотрит на все желания, а не на самое желанное.
7. **Стратегии – только порядок покупок;** «только работа», банк и кузница не представлены.
8. **Документ с таблицами вставляется руками** – после пересчёта его нужно обновить.
9. **Доля «сгорело» у лучшей стратегии** сравнивается между игроками с разными стратегиями.

### 6.54. Симулятор, второй заход (0.3.0f): мелкие замечания из ревью `[L / S / todo]`

Ревью 09.12.2026 (код-ревью + BMAD). Среднее исправлено сразу: за находками игрок ходит только до сбора комплекта (раньше – всю игру, и 30к «не проходилась»); ремонт – как в игре, с изъятием предмета из слота и результатом по таймеру; ремонт не забирает отложенное на главную покупку и не тратится на слабые и чужие предметы; сломанное не носится; рюкзак чинится; пара для крафта, надетая на игроке, защищает одиночку в инвентаре от продажи; повторное переодевание после отказа игры из-за места; работа кузницы, начатая в последний день, засчитана; счётчики снаряжения – на день сбора комплекта, а не за всю игру; таблица «что тормозит комплект»; наблюдения в документе переписаны по таблицам; добавлены недостающие тесты. Записано, не чинится:

- Правила обращения со снаряжением одни на все стратегии (в документе – «верить осторожно»); стратегий, которые различались бы ими, нет.
- Пара из двух надетых предметов (два кольца одного грейда) уходит в крафт целиком – слот пустует до конца крафта.
- Для ступеней комплекта A и S в таблице только медиана, без разброса.
- «Не собрал: шаги» считает заходы, а не дни, и включает обычное ожидание до следующего захода.
- В `docs/simulator.md` разделы первого и второго захода – заголовки первого уровня; оглавление неровное.
- Нет теста на ключ `--items` в `main` и на ветку «находка отложена, потом подобрана» в `_gear`.
- Ветка «игра сама продала находку» в `_drop` при текущих правилах уборки недостижима.

### 6.55. Вкладка «Настройки» и значки вкладок (0.3.0g): мелкие замечания из ревью `[L / S / todo]`

Ревью 10.12.2026 (код-ревью + BMAD). Исправлено сразу: стили блока входа остались под старым именем (`#ch-account` → `#st-account`: отступы кнопок и белый фон адреса в плашке приглашения); приглашение со старой открытой страницы «Персонаж» молча ничего не делало – теперь переход на «Настройки»; версия и ссылка на старый интерфейс стояли на «Настройках» дважды; у плашки «Вход выключен» свой id; тесты на подсветку вкладки у «Игроков», на картинки всех пяти вкладок, на `/v2/settings`; устаревшие места в документации. Записано, не чинится:

- **Решения, принятые без владельца** (ждут его слова): что лежит на «Настройках» и что убрано с «Персонажа»; значок «Персонаж» – мальчик в кепке, в котором владелец сомневался; тексты «Вход выключен», «Приложение»; переключатель сейва остался на главном.
- В старом интерфейсе нет ни выхода, ни приглашения, ни ссылки на «Настройки» (так было и раньше, когда блок жил на «Персонаже»).
- Приглушение неактивных вкладок подобрано под картинки и действует и на запасные значки (нарисованные кодом, эмодзи).
- У «Настроек» нет запасного значка, нарисованного кодом, – без картинки будет эмодзи шестерёнки.
- Экран «Настройки» использует классы «Персонажа» и «Банка» (`ch-card`, `ch-address`, `bank-head`).
- В `tests/test_auth.py` переменные `character` и помощник `_ch` теперь держат экран «Настройки» – имена устарели.
- Подписи вкладок 8,5 px на экране 340 px; на настоящем iPhone не проверено.

### 6.56. Узкие карточки сессий на главном (0.3.0h): мелкие замечания из ревью `[L / S / todo]`

Ревью 10.12.2026 (код-ревью + BMAD). Исправлено сразу: короткая запись времени попадала и в окна сессий (они лежат в том же блоке `.sessions-compact`) – теперь только у таймера карточки; процент вставал отдельным рядом над полосой – ряды сетки заданы явно; прочерк вместо времени не получал стиля таймера; «NaN:NaN:NaN» при пустом времени конца; устаревшие комментарии; тест, исполняющий `formatRemainingShort` в node. Записано, не чинится:

- **Добавлено без выбора владельца:** от 10 дней время без секунд, от 100 – «365д 23ч»; процент справа от полоски.
- Длинное название навыка обрезается вместе с уровнем («Move Optimizat…») – свойство выбранного варианта Н1; справа от названия 46 px занято картинкой (на экране 340 px режется и «Stamina → 19 ур.»).
- Три правила без `.sessions-compact` внутри `@media (max-width: 899px)` (`.session-kind, .session-sub`, `.session-sub`, `.session-timer { font-size: clamp(15px, 4.6vw, 19px) }`) действуют на любую карточку сессии на узком экране – в том числе уменьшают таймер одиночной широкой карточки. Так с 01.12.2026; намеренно или случайная вставка – не выяснено.
- На экране 340 px время «9д 23:59:59» кончается в 4 px от картинки – запас минимальный.
- На экране 393×705 нижний ряд плиток при двух сессиях всё ещё на 19 px под вкладками.
- Без `min-height` у названия таймеры двух карточек могут стоять на разной высоте, если у одной нет второй строки.

- **Три факта идущей смены на «Работе» (`.facts`, столбцы по ширине текста, 0.3.0h):** на экране 340 при смене от 100 дней и ставке от 10 $/ч строка не входит – «Ставка», время и подпись «Итог за смену» уходят в многоточие (за край карточки не вылезают). Проверено картинкой `design/work-shift-facts-final.png`. Если станет актуально – вариант В4 из `design/work-shift-facts-variants.png` (всего часов второй строкой).
- **Окно прогулки со строкой «Какой предмет выпадет» (0.3.0h):** на экране 340 знак «%» у выделенного типа касается жёлтой рамки; низ кнопки «Начать» на 340×640 чуть срезан; у прогулок с тремя грейдами окно выше экрана и до кнопки нужно прокрутить (так было и до строки). Проверено в Chrome на Mac (`design/walk-window-item-types-final.png`, `…-zoom.png`), на iPhone – нет.
- **Закрытые прогулки серой картинкой (0.3.0h):** серый цвет даёт CSS-фильтр; в Safari на iPhone не проверено. Снимок на ширине 340 не получился (безголовый Chrome не сужает окно), размеры точек от ширины не зависят.
- **Второе ревью 0.3.0h (10.12.2026, код-ревью + BMAD) – правки после карточек сессий.** Серьёзных ошибок нет. Исправлено сразу: прибавка «+X%» в подписи бонуса считается от показанных чисел строки (расходилась на 0.01, возможен был «+0.00%»); рамка лидера – по показанным числам; устаревшие комментарии («фоном слева», «5:2») и описание окна в `docs/web_v2.md`; отступ блока типов в раскрытой строке списка; тесты: рамка у единственного лидера, `type_probabilities` против весов и выборки `item_type`, замка нет у открытой прогулки с картинкой, прежний замок без картинки, строка типов и счётчик в списке, таблица типов покрывает `_DROP_TYPES`. Записано, не чинится:
  - **Добавлено без выбора владельца (0.3.0h):** строка типов в раскрытой строке списка; обложка окна 11:4; «Пройдено раз» плашкой на обложке.
  - Шесть показанных шансов по типам могут давать в сумме 99.9 или 100.1 (округление).
  - Показанный шанс типа чуть завышен для пяти обычных типов и занижен для рюкзака: при ничьей в `characteristic_type` (около 2% находок) предмет не выдаётся, рюкзака это не касается – старая ошибка, записана в разделе про pity («Сопутствующее», ничья в `characteristic_type`).
  - На экране 340 в узкой карточке слово «Приключение» может уйти в многоточие (оценка по ширине, в браузере не смотрели).
  - Третья карточка сессии во всю ширину (три сессии) тоже получает короткое время и маленький квадрат – оставлено одинаковым для всех карточек блока.
  - В окне закрытой прогулки обложка цветная, хотя точка на карте и строка списка серые – владелец про окно не просил; спросить.
  - `Number.isNaN` в общем скрипте действует и в старом интерфейсе (безвредно).
  - Хрупкие тесты: точная строка CSS с фильтром, `css.index` по тексту комментария, `split('class="card walk-locked"')[2]` зависит от порядка прогулок; тест короткого времени пропускается без `node`; ветка «прибавка пустая» у подписи бонуса не покрыта; карта при идущей прогулке с картинками не покрыта.

### 6.57. Карточка кузницы на главном (0.3.0i): мелкие замечания из ревью `[L / S / todo]`

Ревью 11.12.2026 (код-ревью + BMAD). Исправлено сразу: окно сессии кузницы в новом интерфейсе показывало английскую подпись старого («Кузница – Necklace s+grade») – теперь «Крафт · Ожерелье S+ · +5 Stamina»; тесты усилены (настоящая сессия крафта, точные строки, сломанный предмет); процент ремонта приводится к целому.

- **Сделано без ответа владельца:** в строке ремонта нет грейда («Ремонт +10%» / «Ожерелье · Stamina +3») – строка и так длинная. В окне сессии нового интерфейса убрана строка «Операция» (её текст вошёл в заголовок).
- В узкой карточке «Energy Max +4» со значком не входит (обрезается число); предложено «En. Max» – владелец 11.12.2026: пока оставить как есть. Рюкзак: «🎒 Рюкзак · +6 слотов», в узкой «🎒 +6 слотов».
- На экране «Кузница» и на главном одна и та же сессия подписана по-разному (полная строка и короткая) – намеренно, из-за места.
- Запасной заголовок карточки на экране «Кузница» (`"Идёт · " ~ s.subtitle`) показал бы эмодзи голым текстом; ветка практически недостижима.
- Не покрыт тестами неизвестный грейд («Крафт» без буквы). Тень плашки «полон» и замена картинки тестами не проверяются – смотрели глазами в Chrome, на iPhone не проверено.

Второе ревью 11.12.2026 (код-ревью + BMAD, все правки 0.3.0i). Исправлено сразу: кнопки «Надеть» в сообщении кузницы пропадали после перечитывания состояния (переход между экранами через минуту, F5) – теперь предмет ищется ещё и по полям; заголовок окна сессии при сессии без предмета был мусорным («Крафт · ? · +0 ?»); лишняя черта в окне сессии; `import copy` на уровне модуля; тесты – настоящий финализатор кладёт предмет в событие, кнопка из сообщения действительно надевает, точные числа нехватки на «Работе».

- **Сделано без выбора владельца:** «Надеть» есть и у ремонта (предмет после ремонта возвращается в инвентарь, а не в слот); рюкзак из сообщения не надевается (нет вопроса о вместимости).
- «Ремонт +10%» на карточке – заказанный процент; с навыком Forge Repair Quality восстановится больше (итог покажет сообщение «40.00 → 52.00»).
- Порядок слов разный: карточка на главном – «Stamina +5», окно сессии, экран «Кузница» и строка в сообщении – «+5 Stamina» (как в Инвентаре).
- «Надеть» из сообщения шлёт индекс предмета на момент показа: если в другой вкладке продать предмет выше по списку, наденется другой предмет того же типа (тот же класс, что у строк Инвентаря и кнопок находки).
- У кольца три кнопки не входят в строку – «В инвентарь» уходит на вторую.
- CLI копит события кузницы в памяти (снимок предмета на операцию) – чистит их только веб; рост мал.
- «Название предмета скрыто в узкой карточке» проверено тестом только по тексту стилей и глазами в Chrome.

- **Сообщения о завершении пропадают при перезапуске сервера** (11.12.2026): `session_events` живут только в памяти, деплой или перезапуск их стирает; «Пока тебя не было» завершённое самим сервером не показывает. Предложено хранить в файле на сервере (или в сохранении) – владелец: пока оставить как есть.

Третье ревью 11.12.2026 (код-ревью + BMAD; дробная регенерация, «Персонаж», «Спортзал», пустые вкладки «Кузницы», цвет сообщений). Исправлено сразу: **с дробным интервалом сервер недодавал единицу энергии ровно на границе интервала** (`546 // 54.6 == 9.0`) – общая `bonus.regen_points` для сервера и симулятора и та же поправка в `tickEnergy`; время «до полной» могло быть на минуту больше (`100 × 40.2 = 4020.0000000001`) – округление в `_v2_energy_eta` и `energyEtaText`; кнопка «Надеть» в сообщении кузницы после надевания могла указать на предмет-близнец; формулировка замедления в журнале изменений (не «до 1%», а 1–1.5% на низких уровнях и до 3% на 50–60); тесты на дробную регенерацию.

- **Владелец согласился на «около 1%» замедления; на уровнях 50–60 оно до 3%** (57: 25.8 сек против 25) – сказать ему.
- Целый интервал пишется «54.0 сек» (один знак всегда) – можно «54 сек».
- «С нуля до полной – 1 ч 0 мин.» при ровном часе.
- Текст пустой вкладки «Крафт»: «Одинаковые – тип, характеристика и грейд.» – сокращён ради двух строк, звучит суховато.
- У строк «Сейчас» / «Станет» в Спортзале нет своего стиля (`.skill-detail` – обычная `.hint`); «входит в одну линию на 393 px» ничем не закреплено, на 340 px переносится.
- Таблицы `docs/simulator.md` посчитаны до дробного интервала (в документе примечание), не пересчитаны.
- Parity JS ↔ сервер (`tickEnergy` ↔ `regen_points`, `energyEtaText` ↔ `_v2_energy_eta`) проверена ревьюером перебором в Python, но исполняемого теста на JS в проекте нет; в браузере дробный интервал не проверялся.

### 6.58. Правки 0.3.0j (плашка «Работы», счётчик рюкзака, окно подбора): мелкие замечания из ревью `[L / S / todo]`

Ревью 11.12.2026 (код-ревью + BMAD, все правки 0.3.0j). Исправлено сразу: **подбор колец** (старая ошибка `loadout.find_optimal_loadout`: единственное подходящее кольцо со второго пальца становилось целью и для первого – «Применить» снимал кольцо с первого пальца и ничего не надевал; два надетых кольца менялись местами без пользы) – надетое кольцо теперь остаётся на своём пальце; подбор под Stamina при нуле шагов показывал «Шаги на сегодня 0 → 0 (0)» – теперь сам бонус предметов; прибавка слота у Stamina была в единицах характеристики рядом с итогом в шагах – теперь в процентах («+1%»); минус в прибавке – «−», как в итоге; справка (`docs/web_v2.md`, CLAUDE.md) описывала прежний итог; тесты усилены (шаги с настоящим числом, Speed, совпадение предпросмотра с игрой после «Применить», граница плашки, качество у нового предмета, пометка «сломан», нулевая прибавка рюкзака).

- **Сделано без ответа владельца:** счётчик рюкзака виден на всех экранах (вопрос был задан, ответа не было); качество убрано и итог «в игре» показан также в окне набора (блок общий).
- Плашка «свободных шагов не останется» не показывается, когда свободных шагов уже ноль или меньше, и не говорит, что остаток уйдёт в минус (166 − 212). Как главный экран показывает отрицательный остаток после переодевания – не проверено.
- Подбор, уменьшающий запас энергии, не предупреждает, что текущая энергия окажется выше нового потолка (что с ней делает игра – не проверено).
- «Luck 95 → 103»: итог – простая сумма, а находки считают удачу не выше 99; для Speed то же (Speed ≥ 100 – открытый пункт).
- «1 энергия», но «5 энергии», «11 энергии» – счётная форма неровная («единиц энергии» длиннее); владелец просил «энергии».
- Счётчик на вкладке не учитывает находку, ждущую места («10/10» в обоих случаях). Число из пяти–шести знаков («52/50» у старого переполненного сейва) на 340 px может выйти за край вкладки – проверено только «50/50».
- На 340 px подпись «Шаги на сегодня» в итоге переносится на вторую строку; строка замены – в две строки (решение владельца: оставить).
- Проверка значка в заголовке «Подбор под …» в тесте пустая: в тестах папка картинок пуста, и фильтр возвращает тот же текст.
- Запасные ветки без слова («🏃 / 🔋», `w.add_shortfall`) в `_work_fragment.html` остались – практически недостижимы.
- На iPhone ничего из 0.3.0j не проверено – только Chrome на снимках 393 и 340 px.

### 6.59. Правки 0.3.0k (мусор вместо пустого захода, открытие прогулок с первого раза): мелкие замечания из ревью `[L / S / todo]`
Из код-ревью и BMAD 14.12.2026. Среднее и выше исправлено сразу (симулятор считал мусор находкой; потеря предмета на ничьей характеристик обнуляла бонус за пустые заходы; правило «один грейд» в `_v2_adventure_odds` считалось по числу строк; старый интерфейс не показывал шанс мусора; устаревшие «3 прохождения» в документации).
- **Шанс «Вещь на продажу» занижен примерно на 1%** (окно прогулки, старый список, CLI): показывается P(грейд не выпал), а мусор даётся и при потере предмета на ничьей характеристик. «Любой предмет» завышен на столько же (было и до 0.3.0k).
- **Luck ≥ 99 на прогулке с несколькими грейдами:** все шансы грейдов 0 → `_v2_adventure_odds` возвращает None, строки мусора нет, хотя мусор выпадает всегда. В игре недостижимо (максимум около 95).
- **`state.money += price` без округления** в `sell_junk` – как в существующей авто-продаже; копеечные хвосты float.
- **Неизвестный грейд в `roll_junk`** (`item_price` → None → 0) продал бы мусор за 0.00 $. С нынешними таблицами недостижимо.
- **CLI без отката:** в терминальной игре деньги за мусор начисляются до сохранения (как авто-продажа находки); при конфликте сохранений не откатываются.
- **CLI-вступление меню приключений** всё ещё обещает «по ~20% каждый» тип (на деле 19/19/19/19/19/5 с поправкой на Luck и рюкзак) и не упоминает мусор.
- **Отчёт «пока тебя не было»** даёт две строки на пустой заход: «Приключение завершено» и «Вещь на продажу».
- **Калибровка только по Luck** (0…20, «Торговец» 0): с прокачанным «Торговцем» и экономией шагов доход прогулок выше 75% от работы – у работы свои такие же навыки, но при разной прокачке соотношение плывёт. Выше Luck 20 доход от мусора падает (пустых заходов меньше).
- **Мусор в среднем вдвое дороже настоящего предмета** – следствие цели «75% от работы»; владелец предупреждён, решение его.
- **Окно прогулки с двумя–тремя грейдами** стало выше на строку (у 30к высота прежняя); «Начать» там и раньше была под прокруткой. В браузере проверена только 30к (393 и 340 px) и вид строк; сообщение «продано за…» и строка в старом интерфейсе в браузере не смотрелись.
- **Счётчики `Result.junk` / `junk_money` в таблицы симулятора не выведены** (сами таблицы `docs/simulator.md` пересчитаны 14.12.2026 на 0.3.0k).
- **Названия мусора** (`drop.JUNK_NAMES`, десять штук) придуманы без согласования – показать владельцу.
- **Старый интерфейс:** подсказка у запертой прогулки «▱ 0/1 (0%) прохождений …» при пороге 1 выглядит странно (вопрос владельцу задан, ответа нет).
- На реальном iPhone не проверено.
### 6.60. Правки 0.3.0l (рисованные значки ресурсов, вещей на продажу и служебные): мелкие замечания из ревью `[L / S / todo]`
Из код-ревью и BMAD 20.12.2026. Среднее и выше исправлено сразу: значок-картинка внутри блоков с правилом «картинка во весь блок» растягивался (замок на плитке закрытой Кузницы / Банка на главном, замок в заголовке окна закрытой прогулки), серел в списке прогулок, домик на дорожке обрезался – добавлено общее правило в `app.css` (`.tile-art .mini-ico, …`) и тест. Заодно: фильтр `v2icons` убирает вариантный селектор после любого эмодзи; исправлены устаревший комментарий у `_V2_EMOJI_ICONS` и запись задачи 4.69.7. Не исправлено (низкий приоритет):
- **Шаблоны с картинками почти не проверяются тестами.** Тесты идут с пустой папкой картинок: если вернуть в шаблоне эмодзи вместо `ui.mini(...)` или убрать `|v2icons`, ни один тест не упадёт (кроме плашки плитки и сообщения о вещи на продажу). Пометка «сломан» (🛠) закреплена тестом в Инвентаре и Экипировке, но не в Кузнице и не на главном.
- **Пометка «сломан» в двух видах:** в новом интерфейсе – щит (🛠), а `_equipment_candidate_label` (`web/main.py`, списки старого интерфейса) по-прежнему пишет 🔨. Старый интерфейс не меняли намеренно.
- **Окно сессии (`_session_modals.html`):** 🕑 📊 🎯 стали картинками, а ⏱ ⏳ 📅 🏁 в соседних строках остались эмодзи – вперемешку. Там же и в сообщениях остались эмодзи 🗺 🏭 🏋 🎁 🧥 и «💰 Продать» на кнопках (монета-картинка есть, кнопки не переведены).
- **Тест картинок вещей на продажу требует именно `.webp`**, хотя интерфейс принимает и png / jpg / svg.
- **Порядок «.webp раньше .svg» (`_V2_IMG_EXTENSIONS`) не закреплён тестом:** при перестановке у семи значков ресурсов молча вернутся нарисованные кодом.
- **Новый блок с правилом «<блок> img»** нужно дописывать в общее правило сброса в `app.css`, иначе значок в нём снова растянется – автоматической проверки нет.
- **Не видел в браузере:** кнопки «Закрепить / Закреплено» и заголовок «Печати и титулы», красное сообщение об ошибке, «Нет связи с облаком», «Настройки»; настоящий iPhone – ничего из 0.3.0l.
- **Картинки не в репозитории до коммита:** 29 новых файлов `web/static/v2/img/*.webp` нужно добавить в тот же коммит – иначе на сервере будут эмодзи, а два теста «файл на диске» упадут на свежей копии.


### 6.61. Правки 0.3.0m (кузница держит готовый предмет, окна подтверждения, значок крафта, мелкие правки вида): мелкие замечания из ревью `[L / S / todo]`
Из код-ревью и BMAD 21.12.2026. Среднее и выше исправлено сразу: после конфликта сохранений на «Надеть» из кузницы флаг конфликта не снимался, и следующая страница показывала второе сообщение о перезагрузке (плюс запись `sync_conflict`); второе касание двойного нажатия могло попасть по «Подтвердить» в новом окне – окно 400 мс не принимает нажатия, фокус не на кнопке; выход на «Настройках» шёл через окно браузера – переведён на окно игры; текст отказа крафта упоминал «место в рюкзаке»; добавлены тесты (конфликт, API, старый интерфейс, рюкзак из ремонта, совпадение таблиц слотов), исправлены две проверки, которые не могли упасть. Заодно: сессия неизвестного вида при полном инвентаре закрывается, повреждённая запись о ремонте не роняет страницу, надевание из кузницы пишет `item_equipped`, для рюкзака свой текст плашки, окно закрывается, если страница обновилась под ним. Не исправлено (низкий приоритет):
- **Консоль не сообщает, что предмет ждёт в кузнице.** `forge_check_done` при полном инвентаре молчит; игрок узнаёт, только зайдя в меню кузницы (раньше цикл печатал «ремонт завершён»). Нужна разовая строка в основном цикле или в `status_bar`. В предпросмотре крафта в консоли нет подсказки «готовый предмет подождёт».
- **Старый интерфейс:** ждущий предмет виден только внутри свёрнутой секции «Кузница», плашки сверху нет.
- **Рюкзак как исходный предмет:** подсказка «готовый предмет подождёт» в предпросмотре крафта и в окне ремонта не учитывает, что надетый рюкзак в кузнице уменьшит вместимость (`no_room` считается с рюкзаком).
- **`forge.craft_item` (мгновенный крафт) по-прежнему отказывает при полном инвентаре.** Игроку недоступен, но им пользуется `simulator.py` – симулятор пропускает крафт, который игра теперь разрешает; при следующем пересчёте таблиц `docs/simulator.md` выровнять. Описание `start_craft_session` («те же проверки, что у `craft_item`») устарело.
- **Окна продажи находки** (сообщение о прогулке и находка при полном инвентаре) – без цветной плашки грейда, в отличие от остальных окон.
- **Конфликт сохранений в консоли на «Надеть» из кузницы:** печатается текст, обычного вопроса «перечитать / записать поверх» (`handle_stale_prompt`) нет.
- **Слова «инвентарь» и «рюкзак»** для одного и того же в разных сообщениях («Инвентарь полон» в новых, «Рюкзак полон (N/cap)» в старых); в подсказке на экране кузницы «пока его не наденут» – безлично, остальное на «ты».
- **Третья копия таблицы «тип предмета → слоты»** (`forge.FORGE_ITEM_SLOTS`, `web.main._ITEM_TYPE_TO_SLOTS`, `loadout`) – совпадение первых двух держит тест, единого источника нет.
- **Проверки окон подтверждения:** тест сверяет только число окон и подтверждений по исходникам шаблонов; содержимое проверено у крафта и ремонта. Не закреплено тестом, что шаблон – прямой потомок формы на остальных экранах (банк, экипировка, игроки и др.). Скрипт окна автотестами не проверяется вовсе.
- **Не смотрели в браузере:** окна кредита, очка навыка, продажи находки, рюкзака, удаления набора, пересчёта достижений, обоих окон «Игроки» и выхода (на сервере без входа формы выхода нет); нажатие «Надеть» из кузницы; жёлтый значок на плитке; ничего из 0.3.0m – на настоящем iPhone.
- **Консольное меню «предмет ждёт»:** проверен только путь «кольцо, выбор 1»; отказ, «0» и случай без свободного слота – без тестов.

### 6.62. Ревью 0.3.0n + 0.3.0o (значок игры, таблицы навыков в «Спортзале») `[L / S / todo]`

Из код-ревью и BMAD 22.12.2026. Среднее и выше исправлено сразу: (1) не было проверки, что значок игры отдаётся без входа – добавлен тест в `tests/test_auth.py`; (2) находка по 0.3.0m: в браузере без `<dialog>.showModal` (iPhone до 15.4) кнопка «Выйти на этом устройстве» уходила без вопроса (окно браузера у формы убрали в 0.3.0m, а окно игры там не открывается) – скрипт теперь спрашивает сам (`window.confirm`), тест через Node. Не исправлено (низкий приоритет):

1. **«Надетый рюкзак (сломан)» выводится из «слотов 0», а не из проверки поломки.** Целый предмет с неизвестным или пустым грейдом в слоте «Спина» (старый сейв) получит пометку «сломан». Итог слотов при этом верный. Направление: `equipment_bonus._is_broken(back)`.
2. **«Экономия за уровень −0» у «Обучения»** за несколько десятков шагов до нового уровня (оба значения после округления вверх совпадают). Направление: при нуле писать «0» без знака или «меньше 1».
3. **Навык 0-го уровня: строки «Без навыка» и «Сейчас (0 ур.)» с одним числом** (Neatness, «Обучение»). Направление: при нуле строку «Без навыка» не показывать.
4. **Слово «уровень» в блоке «Обучения» значит то уровень навыка («+1% к опыту за уровень», «Экономия за уровень»), то уровень персонажа («до 14-го уровня»).** Направление: «за уровень навыка».
5. **Минус у «Экономии за уровень −2 407»** – «экономия» и минус вместе читаются двояко; так было в выбранном владельцем макете, менять только с ним.
6. **«Рюкзак» в одной таблице – и предмет («Надетый рюкзак»), и весь инвентарь («Всего слотов в рюкзаке»)**; подпись выбрана владельцем, ему сказано.
7. **Первая строка описания трёх навыков разная в новом и старом интерфейсе** (в новом – «+1 слот за уровень», «−1% к износу экипировки за уровень», «+1% к опыту за уровень»; в старом и CLI – прежние, у Neatness с дефисом вместо минуса). В журнале изменений смена первой строки не упомянута.
8. **Формулы живут в сборке экрана:** обратная формула износа и «1000 + 10 × уровень» (копия правила из `actions.try_spend`) посчитаны в `_build_v2_gym_view`. Число износа сверяет тест, запасную таблицу опыта с `actions.py` не связывает ничего. Направление: маленькие функции в `inventory.py` / `bonus.py`.
9. **Классы `skill-table` и `skill-table-title` без своих правил в `app.css`** – вид держится на `.ch-rows` и `.hint`; в браузере выглядит верно.
10. **Устаревший комментарий в `dashboard.html`** над ссылкой на значок – описывает прежний значок-эмодзи, вписанный в страницу.
11. **Тест значка читает шаблоны как текст**, а не готовые страницы `/` и `/classic`; тип цвета PNG проверяется строго (палитровый PNG без прозрачности не пройдёт).
12. **Не покрыто тестами:** таблицы во время тренировки этого же навыка; «Обучение» на максимуме навыка; сломанный рюкзак при непрокачанном до максимума навыке; совпадение итога слотов с плашкой на вкладке «Инвентарь» в одном ответе; то, что старый интерфейс не изменился (текст «+1 слот к рюкзаку (база 10)» и отсутствие таблицы).
13. **Помощник теста `_gym_backpack_rows`** берёт первую таблицу после названия навыка – если у навыка таблица пропадёт, прочитает соседнюю (точные сравнения строк это всё равно поймают).
14. **Доля единицы опыта:** `_effective_xp` отбрасывает дробную часть `xp_bonus`, поэтому «шагов до уровня» может быть на 1 больше нужного – одинаково на «Персонаже» и в «Спортзале», было и до этой версии.
15. **Не проверено глазами:** значок на вкладке настоящего браузера и на домашнем экране iPhone; три таблицы на реальном iPhone.

Повторно названо ревью, уже записано в 6.61: консольная игра не сообщает, что предмет ждёт в кузнице; в старом интерфейсе ждущий предмет виден только в свёрнутом разделе; подсказка «готовый предмет подождёт» не учитывает ждущую находку и надетый рюкзак; третья копия таблицы «тип предмета → слоты». Новое по 0.3.0m: плашка ждущего рюкзака пишет «без рюкзака мест меньше» и тогда, когда рюкзак надет (`_build_forge_ready_view`, флаг `backpack` – по типу предмета, а не по пустому слоту); «Надеть» из кузницы сбрасывает признак конфликта сохранений до проверки (`_validate_and_apply_forge_wear`).

### 6.63. Ревью 0.3.0o: экран «Журнал» и кнопка «Обновить данные» `[L / S / todo]`

Из код-ревью и BMAD 22.12.2026 (вторая волна за день). Среднее и выше исправлено сразу: (1) тесты, перебирающие экраны, скачивали настоящую таблицу истории – чтение таблицы для журнала вынесено в `_journal_sheet_events` и подменяется в `tests/conftest.py`; (2) кривое событие (грейд списком, часы строкой) или битый файл истории роняли журнал, а через точку на шестерёнке – все экраны: строки и источник обёрнуты, событие пропускается; (3) при лежащей таблице каждый показ журнала ждал сеть – попытка не чаще раза в минуту и после сбоя; (4) у нового игрока первые события никогда не подсвечивались (отметка не ставилась при пустом журнале); (5) событие, не дошедшее до таблицы, пропадало из журнала после перезапуска – файл сервера теперь добавляется к таблице; (6) счётчик «1 новых» → «1 новое»; (7) знаки денег в строках банка – относительно кошелька; (8) два разных события одного типа в одну сотую секунды сливались в строку; (9) мелочи съедали лимит строк – считаются отдельно; (10) не было автотестов на скрипт журнала, на запись события в память процесса и на настоящее чтение файла истории – добавлены. Не исправлено (низкий приоритет):

1. **Точку на шестерёнке зажигает только то, что знает сервер:** событие консольной игры – лишь после открытия журнала. Точка горит и для события, уведомление о котором игрок только что видел и закрыл; гаснет она только открытием журнала.
2. **Всё считается просмотренным в момент открытия журнала**, даже если игрок не долистал до события. Решение автора, владельцу сказано.
3. **Закрытые достижения в журнал не попадают** – это не события истории.
4. **«+2 слотов», «+4 слотов»** в строке находки-рюкзака – неверное склонение; так же написано в строке предмета Инвентаря (общая привычка, чинить вместе).
5. **Запасные подписи по-английски:** незнакомый навык, вакансия или тип предмета показываются ключом («Some skill»); покупка из магазина – сырым названием.
6. **Старые события вне лимита не видны и об этом не сказано:** «Показать ещё» просто исчезает на 400-й строке «главного» (и 200-й мелочи).
7. **Журнал при каждом показе любого экрана сливает и сортирует до 2000 событий** ради точки на шестерёнке. Сейчас это доли миллисекунды; при росте – запоминать готовые отметки.
8. **Фрагмент журнала читает таблицу и на «дешёвом» `/status`** (не чаще раза в минуту): страница уже нарисована, но запрос на это время занимает сервер.
9. **Время в журнале – по часам сервера:** игрок в другом часовом поясе увидит серверное время и серверные границы дней.
10. **Тесты:** не все типы событий в `_v2_journal_row` имеют проверку текста (продажа находки, покупка, старты, наборы, новый день); ничто не связывает список типов журнала со списком событий, которые игра пишет, – новый тип молча не попадёт в журнал; «60+» и подпись дня с годом не проверены; тест кнопки обновления подменяет `syncPending`; порядок «кнопка левее переключателя» проверяется только когда переключатель есть.
11. **Не проверено глазами:** журнал и кнопка обновления на реальном iPhone, в том числе в игре с домашнего экрана.

### 6.64. Ревью 0.3.0o: «находка ждёт – прогулку не начать» `[L / S / todo]`

Из код-ревью и BMAD 22.12.2026 (третья волна за день). Среднее исправлено сразу: не было теста на прогулку, которая уже идёт, когда находка ждёт (плитка с процентом, не серая; прогулка заканчивается как обычно) – добавлен. Заодно закрыто несколько мелочей: предупреждение о полном инвентаре в окне прогулки обрезалось на 340 px («…находка подож…») – на узком экране мельче и без значка; старое имя входа `Adventure.start_adventure` обходило правило; цена на точках карты оставалась зелёной / красной при закрытых прогулках; консольная игра вела через экран требований и отказывала в конце; ветка-страховка симулятора не считала потерю из-за места и не проверялась тестом; случайно падавший тест кодов входа (искал «4821» в случайном отпечатке). Не исправлено (низкий приоритет):

1. **Отказ «Сначала разбери находку», хотя место для неё уже есть.** Проверка правила стоит раньше, чем игра подбирает находку (`auto_collect_pending_drop` – на показе экрана). Сценарий: инвентарь полон, находка ждёт, закончилась тренировка «Размера инвентаря» → `POST /api/adventure/start` отказывает, пока какой-нибудь показ экрана не подберёт находку. В интерфейсе почти не встречается (экран рисуется раньше нажатия). Направление: подобрать находку прямо перед проверкой.
2. **Отказ через API приходит с кодом 422**, а не 409, как «прогулка уже идёт».
3. **Окно прогулки на карте при ждущей находке:** причина – плашкой в две строки под ценой, неактивная «Начать» уходит под край окна. Кнопка всё равно не работает, причина видна; при желании – короткий текст в одну строку, как у предупреждения о полном инвентаре.
4. **Серая плитка без картинки** (запасной вид с эмодзи): сереет только подпись.
5. **Кривое значение в `pending_drop`** (не словарь) роняет плашку находки на всех экранах – было и раньше (`_build_pending_drop_view`); новая плитка от этого защищена.
6. **Симулятор:** ради ждущей находки продаёт оставленный предмет, а потом и саму находку, если она не нужна, – так было и до правила (поэтому таблицы не изменились); честнее – сначала сравнить находку с худшим из оставленных. «Таблицы не изменились» подтверждено одним ручным пересчётом. Симулятор не проверяет правило в момент старта прогулки – полагается на разбор снаряжения после находки.
7. **Порядок обновления:** старая консольная версия начнёт прогулку и с ждущей находкой – тогда сработает автопродажа-страховка. Консоль и сервер обновлять вместе.
8. **Тексты:** в журнале изменений «продайте» (на вы), в игре «продай» (на ты); в трёх старых местах осталось «Рюкзак полон» рядом с «Инвентарь полон»; у третьей ветки находки в `docs/drop_mechanics.md` и `CLAUDE.md` нет пометки «с 0.3.0o – только страховка» (сказано абзацем выше).
9. **Тесты:** «освободил место → находка подобралась → прогулка началась» не проверено одной цепочкой (звенья проверены порознь); причина в окне карты подтверждается косвенно (счётом вхождений); код ответа API при отказе не проверяется.
10. **Консольное меню прогулок пишет «Могут выпасть: ring · necklace · helmet · shoes · t-shirt (по ~20% каждый)»** – устарело с 0.2.6l (шесть типов с рюкзаком, веса зависят от Luck); в новом интерфейсе числа настоящие.
11. **Не проверено глазами:** серая плитка, окно прогулки и предупреждение на реальном iPhone.

### 6.65. Ревью 0.3.0p: пропущенный день рвёт серию `[L / S / todo]`

Из код-ревью и BMAD 24.12.2026. Среднее исправлено сразу: день, сыгранный без удачного сохранения (шаги дошли только до журнала), выглядел пропущенным – теперь пропущенные дни закрываются по журналу шагов (`_close_missed_days`, последние 7 дней).

1. **Игрок в новом интерфейсе не видит, почему серия обнулилась:** строка «Пропущено дней…» печатается только в консоли. Событие `new_day` несёт лишь даты – дописать `missed_days` и потерянную серию, показать в журнале и в «Пока тебя не было».
2. **Второй сейв владельца живёт по своей дате:** день без захода именно в него рвёт его серию, даже если в основной сейв в этот день заходили. По правилу так и должно быть; владельцу сказано.
3. **Журнал шагов недоступен в момент смены дня после пропуска** – серия остаётся как была (что было в пропущенные дни, неизвестно): пропуск в этом редком случае прощается.
4. **Счётчик Saver (`days_with_deposit`)** получает +1 за весь пропуск, сколько бы дней ни прошло – было и раньше.
5. **Тесты:** нет проверки на уровне `try_reload_state` / `init_game_state` с датой двухдневной давности (серия 0 сохранена); «дата из будущего» проверена только в `_missed_days`.

### 6.66. Ревью 0.3.0p: находка рядом с надетым в сообщении о прогулке `[L / S / todo]`

Из BMAD 24.12.2026. Среднего и выше не найдено.

1. **Пустой слот:** здесь итог «Luck +3 ▲», а в раскрытой строке «Инвентаря» у пустого слота вердикта нет – привести к одному виду.
2. **Незнакомый грейд** рисуется бесцветной плашкой «X-GRADE» в узком столбце (в «Инвентаре» плашка в этом случае скрыта); находка без характеристики даёт «? +0»; находка с качеством 0 не помечена «сломан» (через дроп недостижимо – качество от 20).
3. **После надевания или продажи** сообщение возвращается к прежней строке по-английски («Ring (A) · +3 Luck») – так было и раньше, но теперь заметнее рядом с «Нашли: Кольцо».
4. **Сообщения кузницы** («Крафт / Ремонт завершён») остались с кнопками «На палец 1 / 2» без сравнения.
5. **Старый интерфейс** сравнение не показывает, но сервер считает его на каждом показе – лишняя работа, вреда нет.
6. **Тесты:** нет проверки рюкзака («Слоты»), запасного вида при сбое сравнения (у кольца – прежние две кнопки), двух сообщений сразу, надевания не-кольца из строки слота.
7. **Не проверено глазами** на реальном iPhone; на 340 px слово «Находка» стоит вплотную к плашке грейда.

### 6.67. Ревью 0.3.0p: лимит запросов Google (429) `[L / S / todo]`

Из BMAD и код-ревью 24.12.2026. Среднее исправлено сразу: сверка по таймеру не перерисовывает экран, пока игрок печатает или открыто окно; сбой чтения журнала шагов при смене дня после пропуска больше не обнуляет серию; (1) одна пауза останавливала и чтение, и запись – отказ на чтении на минуту отменял сохранения, шаги и историю; теперь пауза своя у каждого вида запросов; (2) сохранение, не дошедшее до таблицы, молча пропадало, если таблицу тем временем изменили с другого устройства, – теперь событие `sync_conflict` и сообщение игроку; заодно сверка не пробует сохранять, пока запись на паузе.

1. **Пометка «сохранение не дошло до таблицы» живёт в памяти сервера:** перезапуск до удачной записи – и сделанное за время сбоя теряется (при старте читается таблица, а не более свежий файл на сервере). Так было и раньше.
2. **Удалённый или пересозданный лист стоит одной неудачной операции:** запомненный лист получает 400, запомненное сбрасывается, следующая попытка проходит. Раньше лист искался заново каждый раз.
3. **Все открытые вкладки и игроки повторяют сверку в одну секунду**, когда отсчёт кончается.
4. **События истории, не записанные в таблицу за время паузы записи, туда не досылаются** (остаются в файле на сервере) – известная задача 4.6.3.
5. **Счётчик запросов видит только свой процесс** – консольная игра и второй сервер в него не попадают; пауза тоже своя у каждого процесса.
6. **Настоящий ответ 429 от Google не воспроизводился** (чтобы не тратить лимит): есть ли в нём `Retry-After`, покажет строка `[sheets] лимит запросов Google…` в журнале сервера при первом отказе.
7. **Тесты:** отсчёт и повтор сверки (`tickQuota`) проверены в браузере и поиском по тексту скрипта, не запуском; нет подсчёта запросов на полное сохранение и сверку («стало втрое меньше» проверено на уровне «открывается один раз»); обёртка проверена на подставном клиенте, не на настоящем `gspread.HTTPClient`.

### 6.68. Ревью 0.3.0q: «остаточный» час работы и точка на шестерёнке `[L / S / todo]`

Из BMAD и код-ревью 25.12.2026 (три захода). Среднее исправлено сразу: в первом варианте цена часов зависела от запаса энергии (на кнопке 13, энергия подросла – списывалось 14); во втором (цена «не дороже N−1 + час») после «Max» в ~8% состояний снова оставался «+1 ч». Итог – разбивка «часы одной суммой + остаточный час» едет с кнопкой и списывается как есть; симулятор переведён на те же функции.

1. **Таблицы `docs/simulator.md` не пересчитаны** после того, как симулятор стал брать остаточный час (разница – один час смены в части заходов).
2. **Отметка «просмотрено» в журнале на новом устройстве** теперь ставится только при первом заходе на «Настройки» или в «Журнал» (раньше – на любом экране, через точку): события, случившиеся до этого захода, «новыми» не посчитаются.
3. **Тесты:** нет проверки, что остальные экраны журнал не читают; строка «Max work hours» в консоли и `/web/work/add_hours` с остаточным часом не проверены (старт – проверен в обоих интерфейсах).
4. **Страница, открытая до выкладки 0.3.0q,** отправляет просто число часов – сервер разбивает сам по текущей энергии, расхождений нет; наоборот (новая страница, старый сервер) «3+1» не разберётся – обновлять страницу после выкладки.
5. **Число из тысяч цифр в поле часов роняет запрос (500):** `_parse_work_hours` разбирает «N+M» из двух огромных чисел, а текст ошибки «Часы должны быть в диапазоне… (было: …)» на их сумме падает. Нужен вход в игру, состояние не меняется. Направление: проверять диапазон частей внутри разбора или отклонять длинную строку.
6. **Явная разбивка «4+0» (или API `extra_hours: 0`), когда 4 часа получаются только с остаточным,** проходит проверку максимума и падает на списании с текстом «Не удалось списать ресурсы (race condition?)» – ничего не списано, но текст сбивает; без поля тот же запрос проходит.
7. **Кнопка без разбивки может списать меньше показанного:** «4 ч · 14» показана при 14 энергии, энергию потратили в другой вкладке до 13 – сервер разобьёт сам и спишет 13 (в пользу игрока).
8. **`Work.check_requirements` не ограничивает `extra_hours` единицей** – это делает только веб-валидатор; сегодня недостижимо, но будущий внутренний вызов с `extra_hours=3` получил бы три часа по цене одиночных.
9. **Тесты, которых нет:** `extra_hours` в `/api/work/start` и `/api/work/add_hours`; разбивка «0+1» (смена из одного остаточного часа); кнопка «Max» с разбивкой («9+1») в обоих шаблонах; явная разбивка, на которую уже не хватает (ничего не списано); нечисловое значение формы (теперь 200 с текстом, раньше 422); `cost_energy` в истории при разбивке.

### 6.69 Карта прогулки (0.3.0r) – мелкие замечания ревью (Low, не чинить сейчас)

1. Пунктир оставшегося пути: `vector-effect: non-scaling-stroke` вместе с `stroke-dasharray` на растянутом SVG – в Safari штрихи могут считаться в единицах картинки, и пунктир станет сплошной белой линией. Проверить на iPhone; если так – рисовать точки кружками или задавать толщину из JS.
2. Мышью карту не потянуть и колесом не приблизить (на компьютере – только прокрутка и кнопки). Просьба была про iPhone.
3. Маршрут дальней прогулки уходит в разметку несколько раз (около 12 КБ на ответ), четыре линии переписываются каждую секунду. Можно сократить.
4. У функций-близнецов в `app.js` (`journeyLeg`, `journeyClock`, `routeSplit`) и у кода окна карты (масштаб, высота, указатели, щипок) нет тестов поведения – в проекте нет запуска JS; проверяются только имена. Ручная проверка – `docs/web_v2.md`.
5. Щипок, прокрутка карты пальцем и переход к прокрутке страницы у края на настоящем iPhone не проверялись.

### 6.70 Таймер под картой прогулки (0.3.0s) – мелкие замечания ревью (Low, не чинить сейчас)

Из BMAD и код-ревью 25.12.2026. Среднее исправлено сразу: на узком экране процент оставался крупнее таймера; после конца прогулки процент съезжал влево; при смене подписи фазы окно карты не подгонялось по высоте.

1. На экране 340 px подпись «У подножия горы» занимает две строки рядом с таймером и процентом (на 393 px – одна). Можно сократить подпись.
2. Скрытие таймера после конца прогулки и подгонка высоты при смене подписи проверены чтением кода, не в браузере (в проекте нет запуска JS).
3. На настоящем iPhone строка с таймером не проверялась.

### 6.71 Новые значки (0.3.0t) – мелкие замечания ревью (Low, не чинить сейчас)

1. В блоке «Пока тебя не было» находка по-прежнему эмодзи 🎁 (строки собирает `report.py`), а не картинка – не сверено, проходит ли этот текст через `v2icons`.
2. Новые значки предметов в строке «Какой предмет выпадет» (окно прогулки) и на экране «Кузница» в браузере не смотрели (смотрели главный, «Приключение», «Инвентарь», «Экипировку», «Журнал»).
3. На настоящем iPhone новые значки не проверялись.

### 6.72 Третий лист значков (0.3.0v) – мелкие замечания ревью (Low, не чинить сейчас)

1. Окно идущей тренировки и смены показывает внутреннее имя («Loan_Interest_Reduction», «Watchman»), а не название с экрана; на 340 px длинное имя навыка в строке «Навык» рвётся посреди слова. Было и до 0.3.0v.
2. Предмет неизвестного типа: в фильтре «Инвентаря» – картинка коробки, в квадрате строки – эмодзи 📦. Таких предметов в игре нет.
3. Секундомер и песочные часы в окне сессии чуть крупнее соседних оранжевых часов (у часов свой размер 1.15em).
4. Оверлей «Начался новый день» – с эмодзи (текст ставит и скрипт), без картинки остался и знак 🔁.
5. На настоящем iPhone значки третьего листа и блок «Пока тебя не было» не проверялись; блок «Пока тебя не было» со значками в браузере не смотрели.
