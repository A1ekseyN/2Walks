# Локальный запуск 2Walks

Шпаргалка по запуску игры на ноутбуке (Mac). Все команды выполняются из корня репозитория.

---

## Подготовка окружения (один раз)

```bash
# Активировать виртуальное окружение
source .venv/bin/activate

# Установить зависимости (если ещё не установлены)
pip install -r requirements.txt

# Положить service account для Google Sheets
# credentials/2walks_service_account.json — gitignored, нужно скопировать вручную

# Один раз — миграция листов в Google Sheets (rename Sheet1 → game_state, create steps_log)
python migrate_sheets.py
```

После этого `.venv` остаётся активной до закрытия терминала. В новых терминалах — снова `source .venv/bin/activate`.

---

## CLI (основной интерфейс)

```bash
python game.py
```

Команды в главном меню (русская раскладка автоматически мапится на латиницу):

| Ввод | Действие |
|---|---|
| `1`–`8` | Перейти в локацию (Home / Gym / Shop / Work / Adventure / Garage / Auto-dialer / Bank) |
| `+` | Ручной ввод количества шагов |
| `+1234` | Inline-ввод шагов (без подменю) |
| `i` | Инвентарь |
| `e` | Экипировка |
| `c` | Характеристики |
| `u` | Распределение очков навыков (после level up) |
| `s` | Сохранить (CSV + JSON + Sheets + steps_log) |
| `l` | Загрузить из Google Sheets |
| `q` | Сохранить и выйти |
| `Ctrl+C` / `Ctrl+D` | Выход **без сохранения** |

---

## Web интерфейс (read-only dashboard)

### Запуск только на ноутбуке (только `localhost`)

```bash
uvicorn web.main:app --reload
```

Открыть в браузере на самом ноутбуке: <http://127.0.0.1:8008/>.

### Запуск с доступом с телефона (домашняя Wi-Fi)

```bash
uvicorn web.main:app --reload --host 0.0.0.0 --port 8008
```

`--host 0.0.0.0` означает "слушать все сетевые интерфейсы", включая Wi-Fi.

**Узнать локальный IP ноутбука:**

```bash
ipconfig getifaddr en0
```

Например, выведет `192.168.0.201`. Это IP ноутбука в твоей домашней сети.

**Открыть с iPhone** (тот же Wi-Fi, что у ноутбука):

```
http://192.168.0.201:8008
```

> ⚠️ macOS firewall может попросить разрешить Python принимать входящие соединения — нажми **Allow**.

> С 0.3.0 у игры есть вход (имя и код): чужое устройство в сети без кода в игру не попадёт. Телефон на новом адресе нужно запомнить заново — ввести имя и код (устройство запоминается по адресу).

#### Посмотреть правки на телефоне до выкладки

Основной сервер (значок на домашнем экране) показывает выложенную версию. Чтобы увидеть ещё не выложенные правки на телефоне, игру запускают с ноутбука на другом порту:

```bash
# с записью в настоящий сейв, со входом по имени и коду
.venv/bin/uvicorn web.main:app --host 0.0.0.0 --port 8009

# только посмотреть: ничего не пишет, вход не спрашивает
DRY_RUN=1 TWOWALKS_AUTH=off .venv/bin/uvicorn web.main:app --host 0.0.0.0 --port 8009
```

На телефоне в Safari: `http://<IP ноутбука>:8009/` (дома, тот же Wi-Fi) или `http://<адрес ноутбука в Tailscale>:8009/` (не дома; адрес — `tailscale ip -4`).

- Сейв тот же, что у основного сервера: не играть одновременно здесь и там — одна из страниц покажет «Состояние обновлено извне» и перезагрузится.
- Вариант «только посмотреть» открыт без кода всем устройствам сети — после просмотра остановить (Ctrl+C).
- Если правка меняет формат сейва или таблицу уровней — с записью до выкладки не запускать (см. правила выкладки в `CLAUDE.md`).

### Endpoints

**GET (read-only):**
- `GET /` — dashboard (статус, активные сессии, инвентарь, экипировка). При заходе/F5 подтягивает свежий state из Sheets.
- `GET /` — главный экран нового интерфейса (по умолчанию с 0.2.7z), `GET /<экран>` — его экраны (`/bank`, `/gym`, …); старые `/v2`, `/v2/<экран>` перенаправляют на новые. См. раздел «Новый интерфейс» ниже и [`web_v2.md`](web_v2.md).
- `GET /classic` — старый интерфейс (до 0.2.7z жил на `/`). Фрагменты для обоих интерфейсов отдают одни и те же endpoint'ы: запросы нового интерфейса несут заголовок `X-2Walks-UI: v2` (или `v2:<экран>`), старого — без него.
- `GET /healthz` — `{"status": "ok", "state_loaded": true, "version": "..."}`.
- `GET /status` — HTML-фрагмент того же контента, что dashboard (без `<html>` обёртки). Используется HTMX swap при mutation. Авто-полинг отключён в 0.2.0j; цифры обновляются при F5 / submit формы. Таймеры активных сессий идут на JS без серверных запросов.

**POST mutations** — каждое действие имеет **пару endpoint'ов**: `/web/*` (Form-data, возвращает HTML-фрагмент для HTMX swap) и `/api/*` (JSON через Pydantic, возвращает `{ok, ...}` или `{ok: false, error}` со статусами 422 / 409 / 503):

| Endpoint | Body | Назначение |
|---|---|---|
| `POST /api/steps` / `POST /web/steps` | `{steps: int, ts?: float, source?: str}` | Ввод шагов (max-merge, > текущего today). **С 0.2.8:** прирост за один ввод — не больше 20 000 (иначе 422 с подсказкой, до скольких можно ввести сейчас); `ts` — Unix-время в **секундах**, только сегодняшнее и не больше 5 минут в будущее (иначе 422). **С 0.2.9:** если смена дня при вводе упёрлась в конфликт с другим устройством — шаги не пишутся, API отвечает 409 (повторить запрос), web — тост «Состояние обновлено извне» с перезагрузкой. |
| `POST /api/work/start` / `POST /web/work/start` | `{work_type, hours}` | Начать смену (1-24 ч за один запрос, 4 вакансии). В web — кнопки 1..8 ч и, если ресурсов хватает на 9+ ч, кнопка «Max» на весь доступный максимум. Часы вне 1-24: API → 422, Form → текст ошибки во фрагменте; больше, чем позволяют ресурсы → `ok: false` / текст ошибки, без списаний. |
| `POST /api/work/add_hours` / `POST /web/work/add_hours` | `{hours}` | Добавить часы к активной смене (1-24 за один запрос; в web — кнопки +1..+8 и «Max» при максимуме 9+ ч). Общая длина смены не ограничена. |
| `POST /api/gym/start` / `POST /web/gym/start` | `{skill_name}` | Прокачка Gym-навыка. |
| `POST /api/level/allocate` / `POST /web/level/allocate` | `{skill}` | Распределить очко уровня (после level-up). |
| `POST /api/adventure/start` / `POST /web/adventure/start` | `{adv_name}` | Стартовать прогулку (4.48.3, 0.2.4s). Auto-finalize при таймере, drop-banner. |
| `POST /api/inventory/sell` / `POST /web/inventory/sell` | `{index}` | **Продать предмет из инвентаря (4.48.6, 0.2.4u).** Trader skill applied к цене. |
| `POST /api/equipment/wear` / `POST /web/equipment/wear` | `{inventory_index, slot_attr?}` | **Надеть equipment (4.48.6, 0.2.4u).** `slot_attr` обязателен для ring (`finger_01`/`finger_02`), опционален для остальных (auto-pick из item_type). Auto-swap при занятом слоте. |
| `POST /api/equipment/unwear` / `POST /web/equipment/unwear` | `{slot_attr}` | **Снять equipment (4.48.6, 0.2.4u).** 422 если `inventory_full` — сначала продай предмет. |
| `POST /api/loadout/optimize` / `POST /web/loadout/optimize` | `{characteristic}` | **Auto-Optimizer loadout (4.63.3, 0.2.4v).** Web ещё имеет `/web/loadout/preview` для двухэтапного UX (preview → apply). |
| `POST /api/preset/save` / `POST /web/preset/save` | `{name}` | **Save current equipment как preset (4.63.3, 0.2.4v).** |
| `POST /api/preset/load` / `POST /web/preset/load` | `{name}` | **Apply preset (4.63.3, 0.2.4v).** Web ещё имеет `/web/preset/preview_load` для preview. |
| `POST /api/preset/delete` / `POST /web/preset/delete` | `{name}` | **Удалить preset (4.63.3, 0.2.4v).** |
| `POST /api/bank/{deposit,withdraw,take_loan,repay_loan}` / `POST /web/bank/*` | `{amount: int, gt=0}` | **Bank: amount-based операции (4.48.9, 0.2.4w).** Skill-gated (Banking Interest Rate / Loan Capacity). Свободный лимит кредита = `floor(лимит − долг с процентами)` (с 0.2.8); остаток долга меньше цента после платежа закрывает кредит целиком. |
| `POST /api/bank/{deposit_all,withdraw_all,repay_all}` / `POST /web/bank/*` | `{}` (без body) | **Bank: «всё»-операции (4.48.9, 0.2.4w).** Перенос всего кошелька / снятие всего депозита / погашение всего долга. |
| `POST /api/drop/sell_existing` / `POST /web/drop/sell_existing` | `{index}` | Pending drop resolve: продать item инвентаря + положить находку. **API-зеркало** — с 0.2.7e из web-UI не вызывается (инвентарь показывает обычные Надеть/Продать, авто-подбор сам кладёт находку). |
| `POST /api/drop/sell_new` / `POST /web/drop/sell_new` | `{}` | Pending drop resolve: продать находку (кнопка в pending-баннере). |

**Concurrent safety (4.54, 0.2.4p):** все mutation endpoint'ы проходят через `_persist_and_handle_stale()` — на STALE отвечают 409 (api) или HTML-фрагмент с auto-reload script (web). См. раздел «Concurrent CLI ↔ web» ниже.

**Пример curl для /api/steps:**

```bash
curl -X POST http://127.0.0.1:8008/api/steps \
  -H "Content-Type: application/json" \
  -d '{"steps": 12500}'
```

**Пример curl для /api/adventure/start:**

```bash
curl -X POST http://127.0.0.1:8008/api/adventure/start \
  -H "Content-Type: application/json" \
  -d '{"adv_name": "walk_easy"}'
```

**Пример curl для /api/equipment/wear (ring → finger_02):**

```bash
curl -X POST http://127.0.0.1:8008/api/equipment/wear \
  -H "Content-Type: application/json" \
  -d '{"inventory_index": 0, "slot_attr": "finger_02"}'
```

**Ввод через web-форму:** на dashboard'е кликни на блок `🏃 Steps` — раскроется форма с input. Введи актуальное число шагов с браслета, нажми "Применить". В новом интерфейсе (`/`) — нажатие по карточке статистики; отмена — красная кнопка «✕».

### Layout dashboard'а (collapsible blocks)

_Раздел описывает старый интерфейс (`/classic`, до 0.2.7z — `/`). Новый — см. «Новый интерфейс» ниже._


В постоянно видимой Stats-секции — только текущие цифры (Steps + form, Energy, Money, Level + progress). Под ней — `⏱ Активные сессии` блок (показывается только если что-то активно). Дальше collapsible-блоки действий и просмотра, свёрнутые по умолчанию:

- **🏭 Работа** — стартовать смену (вакансия + часы) или добавить часы к активной (4.48.5). Кнопки 1–8 ч; если ресурсов хватает на 9 ч и больше — под ними выделенная кнопка «Max» (до 24 ч за одно нажатие, 0.2.7l).
- **🗺 Приключение** — 7 прогулок с прогрессивной разблокировкой, drop probabilities и стартом (4.48.3, 0.2.4s). Locked прогулки — greyed-out с unlock hint.
- **🏋 Спортзал** — прокачка Gym-навыков (4.48.4).
- **🏦 Банк** — депозиты + кредиты (4.48.9, 0.2.4w). Auto-accrue процентов на каждом render. Summary inline: active deposit/loan суммы или 🔒 при skill=0. Деп+Кред sub-blocks с inline формами; critical ops (take_loan, *_all) с `hx-confirm`. Take_loan confirm включает текущую rate-инфо.
- **📈 Бонусы** — детализация Steps/Energy bonuses + Total used.
- **🧥 Экипировка (N/7)** — список по слотам + ненулевые бонусы в summary. На каждом занятом слоте — кнопка «🗑 Снять» (disabled с tooltip если `inventory_full`, чтобы предмет не потерялся). 4.48.6 (0.2.4u).
- **🎯 Loadout** — Auto-Optimizer (выбор одной из 4 characteristics → Preview banner с diff и bonus before/after → Apply/Cancel) + Presets management (save current / preview load / load / delete). Двухэтапный preview-flow с защитой от stale state. 4.63.3 (0.2.4v) — закрывает зонтичную 4.63. С 0.2.7u место в инвентаре при переодевании проверяется по итогу (обмен «снял — надел» проходит и при полном инвентаре), а в новом интерфейсе всё это собрано на экране `/v2/equipment` — см. `docs/web_v2.md`.
- **🎒 Инвентарь (N/cap)** — отсортированный список предметов. **Sort dropdown** сверху (По типу / По grade / По цене / По бонусу) — server-side reorder через `<select onchange>`. На каждой строке — кнопка «💰 Продать (price$)» (с trader skill applied). Для equipment items дополнительно «🧥 Надеть» (auto-pick slot) или 2 кнопки «На палец 1» / «На палец 2» для ring (явный выбор). Auto-swap при занятом слоте — `hx-confirm` показывает что заменит. 4.48.6 (0.2.4u).

При active `pending_drop` (рюкзак полон в момент дропа) — баннер сверху с 3 опциями resolve (4.50.2). После авто-финализации приключения с дропом — «🎁 Находка» banner (4.48.3) переживает F5, исчезает после любого mutation.

После submit формы блоки сбрасываются в свёрнутое состояние (HTMX swap перерисовывает фрагмент).

### Новый интерфейс (0.2.7n; по умолчанию с 0.2.7z)

Новый интерфейс открывается по корневому адресу: `http://<адрес>:8008/` (на сервере — `http://aleksey-h61m-ds2h:8008/` через Tailscale), экраны — `/bank`, `/gym`, `/work`, `/adventure`, `/inventory`, `/equipment`, `/forge`, `/character`, `/triumphs`. Старый интерфейс — `http://<адрес>:8008/classic`. Оба работают с одним и тем же состоянием игры и одними endpoint'ами — переключаться можно ссылками «старый интерфейс» / «новый интерфейс» в подвале. До 0.2.7z новый жил на `/v2` — эти адреса перенаправляют на новые.

Что есть на главном: статистика (нажатие по карточке — ввод шагов), активные сессии (нажатие — подробности), плитки локаций, нижние вкладки, уведомления о завершении, баннер находки. Все плитки и вкладки ведут на экраны нового интерфейса.

**Картинки.** Пока файла нет, показывается заглушка (эмодзи на цветном фоне). Чтобы подключить картинку — положить файл с нужным именем в `web/static/v2/img/`; перезапуск не нужен. Имена и размеры — `web/static/v2/img/README.md`. На сервер картинки попадают обычным `git pull` (файлы коммитятся в репозиторий).

Подробно — стиль, состав экрана, шаблоны запросов для генерации картинок, устройство и чек-лист проверки — в [`web_v2.md`](web_v2.md).

**Иконка на домашнем экране iPhone:** открыть `/` в Safari (иконка, сохранённая раньше на `/` или `/v2`, тоже откроет новый интерфейс) → «Поделиться» → «На экран Домой» — игра открывается без адресной строки.

### Защита от двойного нажатия (0.2.7m)

Пока идёт сохранение (любая мутация — запуск смены, продажа, прокачка и т.п.), повторное нажатие не отправляется: второй тап по той же или другой кнопке гасится в браузере, поверх страницы висит слой «Сохраняем…». Защита снимается, когда запрос завершился (в том числе с ошибкой), либо через 30 секунд страховочным таймером.

- Работает на одной вкладке. Запросы через API (`/api/*`) и действия со второго устройства она не останавливает — там по-прежнему действует проверка конфликта сохранения (STALE).
- Если после нажатия страница не реагирует дольше 30 секунд — обновить (F5 / потянуть вниз).
- Как проверить после деплоя: быстро дважды тапнуть любую кнопку действия — действие должно выполниться один раз.

### Cross-channel input

Шаги можно вводить параллельно через CLI (`+N`), web-форму или `POST /api/steps`. Все три источника пишут в `steps_log` лист в Sheets. При следующем старте CLI или F5 на dashboard'е — `apply_steps_log_max_merge()` (задача 4.15) подтянет максимум за сегодня. То есть:

1. CLI стартанул в 10:00 с `today=872` (из game_state snapshot).
2. Через web в 10:30 ввёл `1500` — записалось в steps_log, в памяти uvicorn state.steps.today = 1500.
3. CLI exit + restart в 11:00 → `init_game_state()` загрузит game_state (872) + max-merge из steps_log (1500) → `today=1500`.

Тот же сценарий для F5 в браузере — `try_reload_state()` тоже применяет max-merge.

CLI и web — **отдельные процессы**, у каждого свой `game.state`. С версии 0.2.4p (задача 4.54) одновременная работа защищена через optimistic concurrency — см. раздел ниже.

---

## Вход (с 0.3.0)

Веб-интерфейс открывается только после входа — и на домашнем сервере, и на
локальном. Полное описание — `docs/players.md`, раздел «Вход».

```bash
make invite-owner                                   # ссылка: задать код владельцу
make invite                                         # приглашение новому игроку
.venv/bin/python scripts/invite.py --pin имя        # новый код игроку (забыл код)
```

- Команды запускаются на Mac и пишут в таблицу. Ссылка печатается с адресом
  домашнего сервера; для локального сервера замени начало на
  `http://127.0.0.1:8009`.
- Код хранится в таблице и один на все серверы. Запомненные устройства — в
  файле `auth_sessions.json` в папке проекта, у каждого сервера свой: локальный
  и домашний просят код каждый по одному разу на устройство.
- Владелец входит под именем «Allehandro»: `/play/allehandro` и код.
- `DRY_RUN=1` вход не отключает, но запомненные устройства живут только до
  перезапуска, а регистрация по приглашению в таблицу не записывается.
- Локально без входа: `TWOWALKS_AUTH=off .venv/bin/uvicorn web.main:app …` —
  сервер играет за владельца, как до 0.3.0. На домашнем сервере — только как
  аварийная мера (`docs/players.md`).

## Production: web 24/7 на Ubuntu-сервере

С 18.05.2026 (задача 4.48.0.1) web развёрнут на домашнем Ubuntu-сервере и работает 24/7 через systemd. Локальный `uvicorn --reload` на MacBook'е больше не нужен для обычной игры — открываешь URL с iPhone / MacBook / любого устройства в той же Wi-Fi сети.

### URL для доступа

**Из домашней сети:**

- **По mDNS hostname (рекомендуется):** <http://aleksey-H61M-DS2H.local:8008/> — резолвится автоматически на macOS / iOS через Bonjour, **переживает смену IP** (роутер при перезагрузке может выдать другой адрес).
- По IP: <http://192.168.1.155:8008/> — IP **меняется** при перезагрузке роутера (был `192.168.0.155` до 30.06.2026, стал `192.168.1.155`). Если перестал открываться — IP уплыл, узнай новый: `ping aleksey-H61M-DS2H.local`.

**Из любой точки (мобильный интернет / чужой Wi-Fi) — через Tailscale (настроено 17.07.2026):**

- <http://aleksey-h61m-ds2h:8008/> (MagicDNS-имя; на устройстве должно быть включено приложение Tailscale, Exit Node = None) или по tailscale-IP <http://100.71.10.117:8008/>.
- Работает **и дома тоже** (в одной LAN трафик идёт напрямую) — можно держать одну эту закладку на все случаи. Подробности и настройка — [`remote_access_tailscale.md`](remote_access_tailscale.md).

Bookmark в Safari на iPhone: tailscale-имя (универсальная) или mDNS (только дома) — обе переживают смену локального IP.

### Управление сервисом (на сервере через SSH)

```bash
ssh aleksey@aleksey-H61M-DS2H.local   # или по IP: ssh aleksey@192.168.1.155

# Статус.
sudo systemctl status 2walks

# Логи реал-тайм (Ctrl+C для выхода).
sudo journalctl -u 2walks -f

# Последние 50 строк логов.
sudo journalctl -u 2walks -n 50 --no-pager

# Restart (например, после правки конфига или ручного git pull).
sudo systemctl restart 2walks

# Stop / start (если нужно временно освободить порт для тестов).
sudo systemctl stop 2walks
sudo systemctl start 2walks
```

### Workflow обновлений (с MacBook'а в одну команду)

Из корня проекта — обёртка в `Makefile`:

```bash
make deploy                                # git pull + pip install + restart + is-active (HOST по умолчанию — mDNS)
make deploy HOST=aleksey@192.168.1.155     # принудительно по IP, если mDNS не резолвится
make status                                # systemctl status юнита
make logs                                  # journalctl -n 50 (FOLLOW=-f для live-хвоста)
```

`HOST` в `Makefile` по умолчанию — mDNS-имя `aleksey@aleksey-H61M-DS2H.local` (с 30.06.2026; устойчиво к смене IP — был `192.168.0.155`, стал `192.168.1.155`). `make deploy` разворачивается в ssh-команду (флаг `-t` обязателен — выделяет TTY, иначе `sudo` не сможет запросить пароль: «a terminal is required»):

```bash
ssh -t aleksey@aleksey-H61M-DS2H.local "cd ~/2Walks && git pull && .venv/bin/pip install -r requirements.txt && sudo systemctl restart 2walks && systemctl is-active 2walks"
```

`sudo` попросит пароль один раз. Если в обновлении не было новых зависимостей — `pip install` отрабатывает за секунду (все packages already satisfied). Downtime ~2-3 секунды, для single-user'а невидимо.

### Опциональные алиасы на MacBook'е

Чтобы не печатать длинную команду — добавь в `~/.zshrc`:

```bash
alias 2walks-deploy='ssh -t aleksey@aleksey-H61M-DS2H.local "cd ~/2Walks && git pull && .venv/bin/pip install -r requirements.txt && sudo systemctl restart 2walks && sudo systemctl status 2walks"'
alias 2walks-logs='ssh aleksey@aleksey-H61M-DS2H.local "sudo journalctl -u 2walks -n 50 --no-pager"'
alias 2walks-status='ssh aleksey@aleksey-H61M-DS2H.local "sudo systemctl status 2walks --no-pager"'
```

После `source ~/.zshrc` доступны: `2walks-deploy` / `2walks-logs` / `2walks-status`.

### Локальный uvicorn vs сервер

Локальный `uvicorn --reload` на MacBook'е остаётся полезным для:

- Разработки новых фич (hot reload на изменение файлов)
- Smoke-теста перед `git push` (увидеть свои изменения вживую до того как они уедут на сервер через `2walks-deploy`)

Для обычной игры — production-сервер. Если запустишь оба одновременно (локальный uvicorn + production), они будут конкурировать за один state в Sheets — STALE prompt'ы будут срабатывать чаще (но защита 4.54 сработает). Лучше выбрать один в каждый момент.

### Smoke-тестирование без загрязнения прода — `DRY_RUN` (4.54.0.3)

⚠️ **Никогда не дёргай live mutation-endpoint'ы (`POST /api/work/start`, `/api/steps`, …) против боевого state без `DRY_RUN`** — они пишут в реальные Sheets (`steps_log` / `game_state`) под твоим user_id, и наутро max-merge подтянет мусор (реальный инцидент 03.05.2026). То же касается ручных `python -c` смоков, мутирующих `game.state`.

**Решение — флаг `DRY_RUN`** (env-переменная, читается в `settings.dry_run`): все записи (Sheets `game_state` / `steps_log` / `history` + локальные `state.json` / `history.jsonl`) становятся **no-op**, а чтение работает как обычно → смокаешь поверх RAM-копии реального state, прод не трогается. На старте печатается `⚠️ DRY_RUN: запись отключена …`.

```bash
# Web-смок в песочнице
DRY_RUN=1 uvicorn web.main:app --reload --port 8008
# → дёргай любые endpoint'ы: ответы честные, в Sheets/state.json НИЧЕГО не пишется

# Ручной python-смок в песочнице
DRY_RUN=1 python -c "import characteristics; characteristics.init_game_state(); ..."
```

NB: `DRY_RUN` отключает и реальный Sheets round-trip — для проверки самой персистентности (что save_safe корректно ловит STALE и т.п.) используются unit-тесты с mock'ом gspread (`tests/test_sheets_repo.py`), а изолированный реальный Sheet (отдельный spreadsheet) — отложенный вариант B до появления CI.

### Лимит запросов Google (0.3.0p)

У Google 60 чтений и 60 записей таблицы в минуту на служебную учётную запись,
а она одна на сервер, консольную игру и локальный `uvicorn`. При превышении
Google отвечает 429 примерно на минуту. Игра это распознаёт:

- **Веб** – плашка «Google ограничил запросы к таблице» с отсчётом, на нуле
  сверка повторяется сама; действия в это время сохраняются на сервере и
  дописываются в таблицу при первой удачной сверке.
- **Консоль** – при сохранении: «Сохранено только на этом устройстве: Google
  временно ограничил запросы к таблице. Повтори сохранение через N с.»
- **Журнал сервера** (`make logs`) – строка `[sheets] лимит запросов Google…`
  при каждом отказе; в ней же видно, прислал ли Google точное время ожидания.
- **Счётчик** – «Настройки» → «Приложение», виден только владельцу; считает
  запросы одного сервера.

Таблица и листы теперь открываются один раз на процесс (раньше – перед каждым
обращением), поэтому запросов примерно втрое меньше. Чаще всего в лимит
упираются, когда одновременно работают сервер, консоль и локальный сервер
разработки. **Не выкладывать (`make deploy`), пока на экране висит плашка о
лимите или «Нет связи с облаком»:** несохранённое в таблицу живёт в памяти
сервера и при перезапуске пропадёт. Подробности – `docs/web_v2.md`,
«Сообщение о лимите Google».

### CLI ↔ production-web concurrency

Тот же дизайн что и для локального case (см. раздел «Concurrent CLI ↔ web — sync через optimistic timestamp» ниже). Сервер записывает `last_modified` в Sheets при mutation; CLI на MacBook'е на следующем `s` получает STALE-prompt с diff'ом если сервер успел сохранить позже. Reload (`r`) → re-init из Sheets → синхронизация.

### Если что-то сломалось

| Симптом | Куда смотреть |
|---|---|
| URL не открывается с MacBook/iPhone | Сначала проверь, не сменился ли IP сервера (после перезагрузки роутера): `ping aleksey-H61M-DS2H.local`. Затем: `ssh aleksey@aleksey-H61M-DS2H.local "sudo systemctl status 2walks"` — Active: failed? Лог `journalctl -u 2walks -n 50` покажет причину |
| Web показывает «Cloud sync failed» | Sheets temporarily unavailable. Через минуту обычно восстанавливается. Проверь интернет на сервере: `ssh ... "curl -I https://google.com"` |
| systemd сервис в `failed` | `journalctl -u 2walks -n 50 --no-pager` → чаще всего: credentials изменились / Sheets API revoked / диск переполнен. Fix → `sudo systemctl restart 2walks` |
| Кнопки не реагируют сразу после нажатия | Идёт сохранение — защита от двойного нажатия держит страницу до ответа сервера (обычно 1–2 сек, максимум 30). Если дольше — обновить страницу и проверить `make logs` |
| После `git pull` web не подхватил изменения | Забыли `sudo systemctl restart 2walks`. uvicorn запущен БЕЗ `--reload` (намеренно, для стабильности production) |
| Сервер перезагрузился — web недоступен | systemd unit `enabled` → auto-start должен сработать. Если нет: `ssh ... "sudo systemctl start 2walks"`. Сверить enable: `sudo systemctl is-enabled 2walks` → ожидаем `enabled` |

---

## Concurrent CLI ↔ web — sync через optimistic timestamp

С 0.2.4p (задача 4.54) можно безопасно держать оба процесса запущенными одновременно. Раньше последний `s` в CLI мог затереть прогресс web'а (или наоборот) — теперь каждый save проверяет «не обновил ли кто-то Sheets с момента моего load'а» и при конфликте даёт игроку выбрать что делать.

### Как это работает

1. `state.last_modified: float` — каждый save в Sheets ставит свежий `time.time()` в специальную ячейку `game_state` листа.
2. На load (`init_game_state` в CLI, `try_reload_state` в web) делается `take_snapshot()` — deep-copy текущего state'а в RAM-only поле `state.last_loaded_snapshot`.
3. На save помимо записи `GameStateRepo.save_safe()` сначала зовёт `load_meta()` — лёгкий запрос только `last_modified` ячейки. Если в Sheets значение newer чем `state.last_modified` (другой процесс успел записать первым) → возвращается `"STALE"` без записи.

### Что увидишь при STALE

**В CLI** (после `s` / `q`):
```
============================================================
⚠️  STALE — состояние на Sheets изменилось извне (web сервер / другой CLI).
============================================================
  💰 Wallet: 1,133.20 → 1,733.20 (+600.00, зарплата от смены)
  🏋 Energy_Optimization_Gym: 3 → 4
============================================================

[r] Reload — потерять свои несохранённые изменения, подтянуть свежее
[f] Force  — перезаписать сервер (потеряешь изменения выше)
[c] Cancel — продолжить без save, prompt появится снова
>>> 
```

- **`r` Reload** — перезагружает state из Sheets через `init_game_state()`. Свои несохранённые изменения теряются. Безопасный default.
- **`f` Force** — требует второго подтверждения (`yes`). Перезаписывает Sheets своими данными — изменения с сервера выше исчезнут. Используй когда уверен что серверная версия неправильная.
- **`c` Cancel** — продолжить без save, prompt всплывёт снова при следующем save attempt. Полезно если хочешь сначала посмотреть что в CLI и подумать.

**В web** (после любой формы — Steps / Work / Gym / Drop):
- Появится красный баннер «⚠️ Состояние обновлено извне: 💰 +600 / 🏭 смена окончена. Перезагружаю...»
- Через 2 сек страница автоматически перезагружается (full reload).
- Никаких выборов в web нет — только auto-reload (легко нажать «Force» случайно). Если нужен Force — переключись на CLI.

### Логирование

Каждый STALE-event пишется в `history.jsonl`:
```json
{"type": "sync_conflict", "source": "cli", "diff": "💰 +600 / 🏋 +1 skill", "choice": "reload"}
```

Если STALE'ы случаются часто — это сигнал что workflow требует адаптации (например, держишь обе вкладки слишком активно). Посмотри `grep '"sync_conflict"' history.jsonl | wc -l` за день.

### Когда STALE НЕ срабатывает

- **Steps_log writes** (`+N` в CLI / `POST /api/steps` / web-форма) не bumpят `last_modified` — это append-only лог, max-merge на load сам разрешает конфликты.
- **Один процесс на одну Sheets** — если CLI и web на разных машинах с разными credentials, защита работает (та же Sheets API).
- **Multi-tab в одном браузере** — общий uvicorn process, общий state в RAM, конфликта нет.

### Почему по-прежнему не игнорировать F5

Финализаторы web (закрытие смены / повышение скилла / day rollover) мутируют state и зовут save. Если CLI открыт с устаревшим snapshot'ом — на первом же `s` получит STALE. Это не баг, а правильное поведение, но F5 в web после CLI-save (или Reload в CLI после активной web-сессии) экономит один цикл «STALE → Reload → редо».

---

## Тесты

```bash
.venv/bin/pytest tests/
```

Все тесты не зависят от Google Sheets — `import characteristics` ничего не качает (после задачи 1.2). Тестовый прогон ~1 секунда.

---

## BMAD: ревью после задачи

После каждой задачи правки проходят два ревью: встроенный `/code-review` и BMAD (`bmad-code-review`, режим `thorough`). Находки Medium и выше чинятся сразу, Low записываются в реестр багов (`TASKS.md`, секция 6).

BMAD Method — сторонний набор навыков для Claude Code ([docs.bmad-method.org](https://docs.bmad-method.org/)). **Держим его только локально:** файлы в `.gitignore`, в репозиторий и на сервер не попадают, игре не нужны.

**Установка (один раз на машину; нужны Node.js 22+, `uv`, Git):**

```bash
cd ~/PycharmProjects/2Walks
npx bmad-method install -m method -t claude-code -y
```

Затем в Claude Code сказать `bmad setup` и принять значения по умолчанию (дизайн-система — пусто, `repo_topology = monorepo`). После этого перезапустить сессию Claude Code, чтобы навыки подхватились.

**Что появляется в проекте (всё игнорируется git'ом):**

| Путь | Что это |
|---|---|
| `.claude/skills/` | Навыки BMAD (26 шт., ~3 МБ) |
| `_bmad/` | Конфиг (`config.toml`) и служебные скрипты |
| `_bmad-output/` | Вывод BMAD (планы, отложенные находки) — создаётся по мере использования |
| `skills-lock.json` | Версии установленных навыков |

**Запуск ревью** — в Claude Code: `/bmad-code-review thorough` (ревью незакоммиченных правок).

**Обновление:** `npx bmad-method update` (или сказать `bmad update` в Claude Code). **Статус:** `npx bmad-method status`.

**Нюанс с mypy:** `mypy.ini` исключает `_bmad/` и `.claude/` — без этого `mypy .` проверяет скрипты BMAD и выдаёт 100+ чужих ошибок.

## Утилиты

```bash
# Показать текущее содержимое game_state листа из Sheets (debug)
python google_sheets_db.py

# Monte-Carlo симуляция drop-механики (10k × 6 сложностей)
python drop_test_montecarlo.py

# Миграция Google Sheets — idempotent, безопасно запускать повторно
python migrate_sheets.py

# Второй сейв «с нуля» (переключатель в шапке главного экрана): начать его
# заново — удалить лист game_state_alex2 в таблице и перезапустить сервер.
# Подробности — docs/players.md.

# Копия всех листов таблицы в один файл (только читает таблицу).
# Запускать перед выкладкой, которая меняет сохранение. Как восстановить
# сейв из копии — docs/players.md, раздел «Копия таблицы».
.venv/bin/python scripts/backup_sheets.py
```

---

## Проблемы и решения

**`zsh: command not found: uvicorn`** — venv не активирована. Либо:
```bash
source .venv/bin/activate
uvicorn web.main:app --reload
```

либо вызывать напрямую:
```bash
.venv/bin/uvicorn web.main:app --reload
```

**Не открывается с iPhone** — проверь:
1. iPhone в той же Wi-Fi сети, что ноутбук.
2. uvicorn запущен с `--host 0.0.0.0`.
3. macOS firewall разрешил Python (System Settings → Network → Firewall → Allow incoming connections for Python).
4. URL в браузере iPhone — `http://<IP_ноутбука>:8008`, не `https://`.

**Отвалилась `game.state`** — после `init_game_state()` падает с ошибкой Sheets — проверь что `credentials/2walks_service_account.json` на месте. Без него фолбэк на CSV (`characteristic.csv`) — игра запустится, но без облака.
