"""Google Sheets backend — два repo для двух листов (задача 4.14).

Архитектура:
- ``GameStateRepo`` — snapshot состояния игры. Лист `game_state` (key/value).
  Используется для save/load всего GameState через flat-dict (`state.to_dict()`).
- ``StepsLogRepo`` — append-only лог замеров шагов. Лист `steps_log` с колонками
  `ts | user_id | steps | source`. Используется для max-merge (4.15) и iPhone /
  Web ввода (4.13 / 4.48.2).

Lazy singleton клиент (`_get_client()`) — один re-use'имый gspread connection
на весь процесс, чтобы избежать ~0.5 сек авторизации при каждом save/load.
"""

import json
import time
from datetime import datetime
from typing import Literal, Optional

import gspread
from gspread.utils import ValueInputOption, ValueRenderOption
from oauth2client.service_account import ServiceAccountCredentials

from config import (
    CREDENTIALS_PATH,
    DEFAULT_USER_ID,
    GAME_STATE_SHEET_NAME,
    HISTORY_SHEET_NAME,
    INVITES_SHEET_NAME,
    PLAYERS_SHEET_NAME,
    SPREADSHEET_ID,
    STEPS_LOG_SHEET_NAME,
)


_SCOPE = ["https://spreadsheets.google.com/feeds", "https://www.googleapis.com/auth/drive"]
_DATETIME_FMT = '%Y-%m-%d %H:%M:%S.%f'

# Заголовок steps_log листа.
_STEPS_LOG_HEADER = ["ts", "user_id", "steps", "source"]

# Заголовок history листа (4.6).
_HISTORY_HEADER = ["ts", "datetime", "user_id", "game_version", "event_type", "payload_json"]
# Заголовок листа players (4.53.4; `pin_hash` — с 4.53.5).
_PLAYERS_HEADER = ["id", "created_ts", "created", "pin_hash", "name", "invited_by", "disabled"]
# Заголовок листа invites (4.53.5).
_INVITES_HEADER = ["token_hash", "kind", "player_id", "created_ts", "expires_ts", "used_ts", "created_by"]


def _ensure_cols(ws: gspread.Worksheet, header: list) -> None:
    """Лист, созданный раньше, может быть уже нынешнего заголовка – расширить и
    дописать недостающие названия колонок (иначе новые колонки остались бы без
    подписи, а владелец правит таблицу и руками)."""
    if ws.col_count >= len(header):
        return
    ws.add_cols(len(header) - ws.col_count)
    first = ws.row_values(1)
    if first and str(first[0]).strip() == header[0]:
        ws.update([header], 'A1', value_input_option=ValueInputOption.raw)

# Ключи, для которых `to_dict()` отдаёт datetime — нужно специально парсить при load.
_DATETIME_KEYS = ('skill_training_time_end', 'working_end', 'adventure_end_timestamp')


# ----------------------------------------------------------------------------
# Lazy singleton client
# ----------------------------------------------------------------------------

_client: Optional[gspread.Client] = None

# 0.3.0p — открытая таблица и её листы запоминаются на время работы процесса.
# `open_by_key` и `.worksheet(name)` — это по отдельному запросу метаданных
# каждый; раньше они повторялись перед КАЖДЫМ обращением (три запроса вместо
# одного), из-за чего лимит Google (60 в минуту) достигался на ровном месте.
# Запомненное привязано к клиенту: сменился клиент (тесты, `_reset_client`) —
# всё открывается заново. Ошибка 400/404 от Google (лист удалили или
# пересоздали) тоже сбрасывает запомненное.
_cache_client: Optional[object] = None
_spreadsheets: dict[str, gspread.Spreadsheet] = {}
_worksheets: dict[tuple, gspread.Worksheet] = {}


def _instrument(client: gspread.Client) -> None:
    """Учёт запросов и лимит Google (см. `sheets_quota`): каждый запрос клиента
    считается; во время паузы после 429 запрос не отправляется; ответ 429
    превращается в `SheetsQuotaError` с числом секунд ожидания."""
    import sheets_quota
    http = getattr(client, 'http_client', None)
    original = getattr(http, 'request', None)
    if http is None or original is None or getattr(original, '_twowalks_quota', False):
        return

    def request(method, *args, **kwargs):
        kind = 'read' if str(method).lower() == 'get' else 'write'
        sheets_quota.check(kind)
        sheets_quota.note_request(kind)
        try:
            return original(method, *args, **kwargs)
        except gspread.exceptions.APIError as error:
            if sheets_quota.is_quota_error(error):
                retry_after = None
                try:
                    retry_after = float(error.response.headers.get('Retry-After'))
                except (AttributeError, TypeError, ValueError):
                    pass
                wait = sheets_quota.note_quota(kind, retry_after)
                print(f'[sheets] лимит запросов Google (429, {kind}); пауза {wait:.0f} с. '
                      f'Retry-After: {retry_after}')
                raise sheets_quota.SheetsQuotaError(wait, kind) from error
            if getattr(error, 'code', None) in (400, 404):
                _drop_sheet_cache()
            raise

    request._twowalks_quota = True  # type: ignore[attr-defined]
    try:
        http.request = request
    except (AttributeError, TypeError):
        pass


def _get_client() -> gspread.Client:
    """Возвращает gspread.Client. Авторизация происходит один раз за процесс."""
    global _client
    if _client is None:
        creds = ServiceAccountCredentials.from_json_keyfile_name(CREDENTIALS_PATH, _SCOPE)
        _client = gspread.authorize(creds)
        _instrument(_client)
    return _client


def _drop_sheet_cache() -> None:
    _spreadsheets.clear()
    _worksheets.clear()


def _reset_client() -> None:
    """Сбрасывает кэшированный клиент. Используется в тестах."""
    global _client, _cache_client
    _client = None
    _cache_client = None
    _drop_sheet_cache()


def _open_spreadsheet(spreadsheet_id: str) -> gspread.Spreadsheet:
    """Открытая таблица — один запрос метаданных на процесс, не на обращение."""
    global _cache_client
    client = _get_client()
    if client is not _cache_client:
        _drop_sheet_cache()
        _cache_client = client
    spreadsheet = _spreadsheets.get(spreadsheet_id)
    if spreadsheet is None:
        spreadsheet = client.open_by_key(spreadsheet_id)
        _spreadsheets[spreadsheet_id] = spreadsheet
    return spreadsheet


def _open_worksheet(spreadsheet_id: str, sheet_name: str) -> gspread.Worksheet:
    """Лист по имени — запоминается после первого удачного поиска. Листа нет —
    `WorksheetNotFound`, как у `spreadsheet.worksheet` (отказ не запоминается)."""
    spreadsheet = _open_spreadsheet(spreadsheet_id)
    key = (spreadsheet_id, sheet_name)
    ws = _worksheets.get(key)
    if ws is None:
        ws = spreadsheet.worksheet(sheet_name)
        _worksheets[key] = ws
    return ws


# ----------------------------------------------------------------------------
# Pure helpers — тестируются напрямую без gspread
# ----------------------------------------------------------------------------

def _state_dict_to_rows(data: dict) -> list:
    """flat-dict (`state.to_dict()`) → rows для записи на лист game_state.

    **LEGACY format (до 1.4.3 / 0.2.5).** С 1.4.3 используется `_state_dict_to_blob_rows`
    (JSON-blob в одной ячейке + last_modified в A1). Этот helper оставлен для
    обратной совместимости и для тестов которые проверяют parsing старого формата.

    Первая строка — заголовок ['Key', 'Value']. Списки/словари сериализуются
    как JSON-строки. Datetime — через strftime в legacy-формате. Float —
    явно через `repr()` (а не как Python-объект), чтобы Sheets не интерпретировал
    его по системной локали (баг 07.05.2026: `state.money=2018.10` сохранялся
    как `'2018,1'` при locale=ru, на чтении `ast.literal_eval('2018,1')` →
    tuple `(2018, 1)` → crash в `from_dict`).
    """
    rows = [["Key", "Value"]]
    for key, value in data.items():
        if isinstance(value, (list, dict)):
            rows.append([key, json.dumps(value)])
        elif isinstance(value, datetime):
            rows.append([key, value.strftime(_DATETIME_FMT)])
        elif isinstance(value, float):
            # repr(2018.1) = '2018.1' — точка как разделитель, не локаль-зависимо.
            rows.append([key, repr(value)])
        else:
            rows.append([key, value])
    return rows


def _rows_to_state_dict(rows: list) -> dict:
    """rows из листа game_state (LEGACY Key/Value layout) → flat-dict.

    Принимает rows БЕЗ заголовка (первая строка с ключом отброшена caller'ом).
    Использует unified `persistence._parse_value` (1.4.2, 0.2.4y) — общий
    parser для CSV и Sheets.

    **С 1.4.3 (0.2.5)** используется только как fallback в `GameStateRepo.load`
    когда auto-detect видит старый Key/Value layout. Удалится в 1.4.3.1
    Legacy cleanup через 1-2 недели после bake-test'а.
    """
    from persistence import _parse_value  # lazy: persistence → characteristics → state
    data = {}
    for row in rows:
        if len(row) < 2:
            continue
        key, value = row[0], row[1]
        data[key] = _parse_value(value, key=key)
    return data


def _json_blob_default(obj: object) -> object:
    """Сериализация non-JSON типов для `json.dumps` в blob layout.

    Datetime → strftime в `_DATETIME_FMT` (тот же формат что использовался
    в legacy Key/Value layout). Это сохраняет совместимость с
    `persistence._parse_value` (`_DATETIME_KEYS` → strptime обратно).

    Future task 1.4.3.2 — переход на ISO-8601 (datetime.isoformat / fromisoformat).
    """
    if isinstance(obj, datetime):
        return obj.strftime(_DATETIME_FMT)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def _state_dict_to_blob_rows(data: dict) -> list:
    """flat-dict → rows для blob layout (1.4.3 / 0.2.5).

    Возвращает одну строку с двумя ячейками:
    - A1: `last_modified` (float, для fast load_meta)
    - B1: JSON-blob всего state (включая дубликат last_modified — round-trip simplicity)

    Datetime сериализуется через `_json_blob_default` в legacy strftime формат
    (чтобы `from_dict` не пришлось менять — он принимает и datetime, и str
    через `_deser_datetime`).
    """
    last_mod = data.get('last_modified', 0.0)
    if not isinstance(last_mod, (int, float)):
        last_mod = 0.0
    blob = json.dumps(data, ensure_ascii=False, default=_json_blob_default)
    return [[float(last_mod), blob]]


def _blob_rows_to_state_dict(rows: list) -> dict:
    """rows blob layout → flat-dict.

    Ожидает row[0] = [last_modified, json_blob_string]. Datetime поля из
    `_DATETIME_KEYS` конвертируются обратно из str → datetime через strptime
    (legacy формат). Остальные поля приходят как native Python типы из JSON.

    Returns {} если row[0] пустой / blob невалидный — caller fallback на legacy.
    """
    if not rows or len(rows[0]) < 2:
        return {}
    blob = rows[0][1]
    if not isinstance(blob, str) or not blob:
        return {}
    try:
        data = json.loads(blob)
    except (json.JSONDecodeError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    # Datetime поля приходят как str (legacy strftime формат) — конвертируем обратно.
    for key in _DATETIME_KEYS:
        v = data.get(key)
        if isinstance(v, str) and v:
            try:
                data[key] = datetime.strptime(v, _DATETIME_FMT)
            except ValueError:
                pass  # оставим как есть, _deser_datetime в from_dict разрулит
    return data


def _is_legacy_kv_layout(rows: list) -> bool:
    """Auto-detect: первая строка — ['Key', 'Value'] header → legacy layout.

    Auto-detect нужен для миграции 1.4.3 → 0.2.5: первый load после deploy
    видит старый формат, парсит его, первый save переписывает в blob layout.
    """
    if not rows:
        return False
    first = rows[0]
    return len(first) >= 2 and first[0] == 'Key' and first[1] == 'Value'


def _format_steps_entry(ts: float, user_id: str, steps: int, source: str) -> list:
    """Готовит строку для append в steps_log. Pure, без I/O."""
    return [ts, user_id, int(steps), source]


# ----------------------------------------------------------------------------
# GameStateRepo — read/write game_state листа
# ----------------------------------------------------------------------------

class GameStateRepo:
    """Snapshot-сохранение и загрузка GameState (как flat-dict) в Google Sheets.

    `save()` пишет сейв одним запросом в A1:B1, без очистки листа (0.2.9m).
    `load()` читает строки и восстанавливает типы.
    """

    def __init__(self,
                 spreadsheet_id: str = SPREADSHEET_ID,
                 sheet_name: str = GAME_STATE_SHEET_NAME,
                 may_be_missing: bool = False):
        self.spreadsheet_id = spreadsheet_id
        self.sheet_name = sheet_name
        # 4.53.2: у НОВОГО игрока листа ещё нет — это «сейва нет», а первое
        # сохранение лист создаёт. Для листа владельца так нельзя: его
        # отсутствие (переименовали, удалили, не та таблица) — ошибка, которую
        # нужно увидеть, а не молча завести пустой лист. Поэтому по умолчанию
        # False; True передаёт `storage.state_repo()` для не-владельца.
        self.may_be_missing = may_be_missing

    def _worksheet(self, create: bool = False) -> Optional[gspread.Worksheet]:
        """Лист с сейвом.

        Листа нет и `may_be_missing` выключен (лист владельца) — ошибка
        `WorksheetNotFound`, как раньше. С `may_be_missing`: возвращается None,
        а с `create=True` лист создаётся. Если его тем временем создал другой
        процесс, берём уже существующий.
        """
        spreadsheet = _open_spreadsheet(self.spreadsheet_id)
        try:
            return _open_worksheet(self.spreadsheet_id, self.sheet_name)
        except gspread.WorksheetNotFound:
            if not self.may_be_missing:
                raise
            if not create:
                return None
            try:
                ws = spreadsheet.add_worksheet(title=self.sheet_name, rows=2, cols=2)
                print(f"Создан лист сейва «{self.sheet_name}».")
                return ws
            except gspread.exceptions.APIError:
                return _open_worksheet(self.spreadsheet_id, self.sheet_name)

    def save(self, state_dict: dict) -> None:
        """Записать flat-dict на лист сейва в blob layout (1.4.3 / 0.2.5).

        Layout:
        - A1: `last_modified` (float) — для fast `load_meta` без parse JSON.
        - B1: JSON-blob всего state.

        Запись — ОДНИМ запросом, без предварительной очистки листа (6.3,
        0.2.9m). Раньше было `clear()` + `update()`: между двумя запросами
        лист был пуст — чтение в этот момент получало пустой сейв, а
        `load_meta` — 0.0, из-за чего проверка конфликта пропускала чужое
        сохранение. Blob целиком лежит в A1:B1, поэтому перезапись этих двух
        ячеек и есть полное сохранение. Листа нет (новый игрок) — создаётся.

        Старый Key/Value-формат (до 0.2.5) занимал десятки строк: при первой
        записи поверх него строки ниже первой остались бы мусором. Чтение их
        не использует (blob читается из первой строки), а лист владельца давно
        в новом формате, поэтому отдельной очистки нет.

        `ValueInputOption.raw` — same reason что и до 1.4.3: float без
        локальной интерпретации (запятая как десятичный разделитель).
        """
        import settings
        if settings.dry_run:   # 4.54.0.3 — smoke: не пишем в Sheets
            return
        ping = time.time()
        rows = _state_dict_to_blob_rows(state_dict)
        ws = self._worksheet(create=True)
        ws.update(rows, value_input_option=ValueInputOption.raw)
        print(f"Save Data to Google Sheets. [{time.time() - ping:,.2f} sec]")

    def load(self) -> dict:
        """Прочитать лист game_state → flat-dict для GameState.from_dict().

        Auto-detect (1.4.3 / 0.2.5): если первая строка — legacy header
        `['Key', 'Value']` → парсим старым `_rows_to_state_dict` и печатаем
        migration notice. Иначе — blob layout через `_blob_rows_to_state_dict`.
        Это позволяет первому load после deploy прочитать pre-migration данные;
        первый save автоматически перепишет в новый формат.
        """
        ping = time.time()
        print("Loading...")
        ws = self._worksheet()
        if ws is None:           # листа нет — у игрока ещё нет сейва
            return {}
        rows = ws.get_all_values()
        if _is_legacy_kv_layout(rows):
            print("[migration 1.4.3] Detected legacy Key/Value layout – "
                  "next save will convert to JSON-blob format.")
            data = _rows_to_state_dict(rows[1:])
        else:
            data = _blob_rows_to_state_dict(rows)
        print(f"Data Loaded from Google Sheets. [{time.time() - ping:,.2f} sec]")
        return data

    def load_meta(self) -> float:
        """4.54.2 — Облегчённый запрос только `last_modified` ячейки.

        Используется для optimistic concurrency check в `save_safe()`: нужен
        только timestamp, не полный state.

        1.4.3 (0.2.5) — fast-path через `acell('A1')`: одна cell read вместо
        scan всех rows. Auto-detect (1.4.3): если A1 не parsable как float
        (legacy Key/Value layout до миграции) → fallback на старый scan
        `last_modified` row.

        Returns 0.0 если ключ отсутствует (legacy save до 4.54) или формат
        невалидный. Default 0.0 + check `current > expected + epsilon` → legacy
        save без `last_modified` пройдёт первый save_safe (expected тоже 0.0).
        """
        ws = self._worksheet()
        if ws is None:           # листа нет — сохранений ещё не было
            return 0.0
        # Fast-path: A1 в blob layout = last_modified (float).
        # 4.48.5.4 (0.2.5d) — UNFORMATTED_VALUE критично: cell A1 имеет дефолтное
        # форматирование "Number" (без decimals) → FORMATTED_VALUE возвращает
        # округлённый до integer string ('1779300151' вместо реального
        # 1779300150.71383). Это давало false-positive STALE: load_meta
        # возвращал rounded value > expected + 0.01 epsilon → каждый второй
        # save'ил STALE без реальной причины (диагноз 20.05.2026).
        try:
            cell = ws.acell('A1',
                            value_render_option=ValueRenderOption.unformatted).value
            if cell is not None and cell != 'Key':
                # UNFORMATTED для number cell возвращает int/float напрямую,
                # не string. float() работает на обоих.
                return float(cell)
        except (TypeError, ValueError):
            pass
        # Сетевую ошибку чтения A1 НЕ глотаем (ревью 08.12.2026): раньше она
        # уводила в поиск по строкам, который на нынешнем формате ничего не
        # находит и отдаёт 0.0 — проверка конфликта молча пропускала чужое
        # сохранение. Теперь ошибка уходит наверх, сохранение идёт «только
        # локально», таблица не перезаписывается.
        # Legacy fallback (A1 не число — старый Key/Value формат): scan rows.
        rows = ws.get_all_values()
        for row in rows:
            if len(row) >= 2 and row[0] == 'last_modified':
                try:
                    return float(row[1])
                except (TypeError, ValueError):
                    return 0.0
        return 0.0

    def save_safe(
        self,
        state_dict: dict,
        expected_last_modified: Optional[float],
    ) -> Literal["OK", "STALE"]:
        """4.54.2 — Optimistic concurrency save.

        Если `expected_last_modified is None` — bypass check (Force option в
        CLI STALE prompt, 4.54.5). Иначе сначала `load_meta()` сверить с
        Sheets: если Sheets newer чем expected → return `"STALE"` без записи.

        На `OK`: мутирует `state_dict['last_modified'] = time.time()`, делает
        полный save через `self.save()`, возвращает `"OK"`. Caller (4.54.4
        wrappers) рассчитывает на мутацию `state_dict` чтобы синкнуть
        `state.last_modified` после успеха.

        Epsilon `0.01` сек на float-сравнение — float-точность timestamp'ов
        Sheets / Python округляется в микросекундах, без epsilon идентичные
        saves могли бы давать false-positive STALE.
        """
        import settings
        if settings.dry_run:   # 4.54.0.3 — smoke: no-op, без load_meta/записи
            return "OK"
        if expected_last_modified is not None:
            current = self.load_meta()
            if current > expected_last_modified + 0.01:
                return "STALE"
        state_dict['last_modified'] = time.time()
        self.save(state_dict)
        return "OK"


# ----------------------------------------------------------------------------
# PlayersRepo — список игроков (4.53.4)
# ----------------------------------------------------------------------------

class PlayersRepo:
    """Список игроков: id | created_ts | created | pin_hash | name | invited_by | disabled.

    `invited_by` – кто выдал приглашение (4.53.6); `disabled` – «1», если
    владелец закрыл игроку доступ (войти нельзя, сейв цел).

    `name` — имя так, как игрок его ввёл (с большими буквами); `id` — оно же
    в едином виде, по нему игрок и ищется.

    Запись появляется, когда игрок создан. `pin_hash` — отпечаток кода входа
    (4.53.5); пустой — войти этим игроком нельзя (второй сейв владельца).
    Владелец попадает в список, когда задаёт себе код.
    """

    def __init__(self,
                 spreadsheet_id: str = SPREADSHEET_ID,
                 sheet_name: str = PLAYERS_SHEET_NAME):
        self.spreadsheet_id = spreadsheet_id
        self.sheet_name = sheet_name

    def _worksheet(self, create: bool = False) -> Optional[gspread.Worksheet]:
        spreadsheet = _open_spreadsheet(self.spreadsheet_id)
        try:
            return _open_worksheet(self.spreadsheet_id, self.sheet_name)
        except gspread.WorksheetNotFound:
            if not create:
                return None
            ws = spreadsheet.add_worksheet(title=self.sheet_name, rows=100, cols=len(_PLAYERS_HEADER))
            ws.update([_PLAYERS_HEADER], value_input_option=ValueInputOption.raw)
            return ws

    @staticmethod
    def _is_header(row: list) -> bool:
        # Заголовок узнаём по содержимому, а не по номеру строки: лист мог
        # быть создан без заголовка (сбой между созданием и записью).
        return str(row[0]).strip().lower() == _PLAYERS_HEADER[0]

    def all(self) -> list[dict]:
        """Все записи списка. Листа нет — пустой список; сбой сети — исключение."""
        ws = self._worksheet()
        if ws is None:
            return []
        rows = ws.get_values(value_render_option=ValueRenderOption.unformatted)
        result = []
        for row in rows:
            if not row or not str(row[0]).strip() or self._is_header(row):
                continue
            try:
                created_ts = float(row[1]) if len(row) > 1 else 0.0
            except (ValueError, TypeError):
                created_ts = 0.0
            result.append({'id': str(row[0]).strip().lower(), 'created_ts': created_ts,
                           'created': str(row[2]) if len(row) > 2 else '',
                           'pin_hash': str(row[3]).strip() if len(row) > 3 else '',
                           'name': str(row[4]).strip() if len(row) > 4 else '',
                           'invited_by': str(row[5]).strip().lower() if len(row) > 5 else '',
                           'disabled': len(row) > 6 and str(row[6]).strip().lower() in ('1', '1.0', 'true', 'да')})
        return result

    def add(self, player_id: str, created_ts: float, pin_hash: str = '', name: str = '',
            invited_by: str = '') -> None:
        """Добавить игрока. Fail-fast при сетевой ошибке."""
        import settings
        if settings.dry_run:   # smoke: в таблицу не пишем
            return
        ws = self._worksheet(create=True)
        created = datetime.fromtimestamp(created_ts).strftime('%Y-%m-%d %H:%M:%S')
        _ensure_cols(ws, _PLAYERS_HEADER)
        ws.append_row([player_id, repr(float(created_ts)), created, pin_hash, name, invited_by, ''],
                      value_input_option=ValueInputOption.raw)

    def set_pin(self, player_id: str, pin_hash: str, created_ts: float, name: str = '',
                invited_by: str = '') -> None:
        """Записать отпечаток кода игрока; игрока нет в списке — добавить.
        `name` (имя как введено) пишется, только если передано; `invited_by` –
        только новому игроку."""
        import settings
        if settings.dry_run:
            return
        ws = self._worksheet(create=True)
        rows = ws.get_values(value_render_option=ValueRenderOption.unformatted)
        for number, row in enumerate(rows, start=1):
            if row and not self._is_header(row) and str(row[0]).strip().lower() == player_id:
                _ensure_cols(ws, _PLAYERS_HEADER)         # лист мог быть создан уже
                if name:
                    ws.update([[pin_hash, name]], f'D{number}:E{number}', value_input_option=ValueInputOption.raw)
                else:
                    ws.update([[pin_hash]], f'D{number}', value_input_option=ValueInputOption.raw)
                return
        self.add(player_id, created_ts, pin_hash, name, invited_by)

    def set_disabled(self, player_id: str, disabled: bool) -> None:
        """Закрыть или вернуть игроку доступ. Игрока нет в списке – LookupError."""
        import settings
        if settings.dry_run:
            return
        ws = self._worksheet()
        rows = ws.get_values(value_render_option=ValueRenderOption.unformatted) if ws is not None else []
        for number, row in enumerate(rows, start=1):
            if row and not self._is_header(row) and str(row[0]).strip().lower() == player_id:
                _ensure_cols(ws, _PLAYERS_HEADER)
                ws.update([['1' if disabled else '']], f'G{number}', value_input_option=ValueInputOption.raw)
                return
        raise LookupError(f"игрока {player_id!r} нет в списке игроков")


# ----------------------------------------------------------------------------
# InvitesRepo — приглашения и ссылки для нового кода (4.53.5)
# ----------------------------------------------------------------------------

class InvitesRepo:
    """Одноразовые ссылки: token_hash | kind | player_id | created_ts | expires_ts | used_ts | created_by.

    `created_by` – кто выдал ссылку (4.53.6): по нему считается лимит
    приглашений игрока и записывается «кто пригласил».

    `kind`: `invite` — новый игрок (имя выбирает сам), `pin` — задать код
    существующему игроку `player_id` (владелец; забытый код). В таблице лежит
    отпечаток ссылки, а не сама ссылка: по таблице войти нельзя.
    """

    def __init__(self,
                 spreadsheet_id: str = SPREADSHEET_ID,
                 sheet_name: str = INVITES_SHEET_NAME):
        self.spreadsheet_id = spreadsheet_id
        self.sheet_name = sheet_name

    def _worksheet(self, create: bool = False) -> Optional[gspread.Worksheet]:
        spreadsheet = _open_spreadsheet(self.spreadsheet_id)
        try:
            return _open_worksheet(self.spreadsheet_id, self.sheet_name)
        except gspread.WorksheetNotFound:
            if not create:
                return None
            ws = spreadsheet.add_worksheet(title=self.sheet_name, rows=100, cols=len(_INVITES_HEADER))
            ws.update([_INVITES_HEADER], value_input_option=ValueInputOption.raw)
            return ws

    @staticmethod
    def _num(row: list, index: int) -> float:
        try:
            return float(row[index]) if len(row) > index and str(row[index]).strip() else 0.0
        except (ValueError, TypeError):
            return 0.0

    def all(self) -> list[dict]:
        """Все ссылки. Листа нет — пустой список; сбой сети — исключение."""
        ws = self._worksheet()
        if ws is None:
            return []
        result = []
        for row in ws.get_values(value_render_option=ValueRenderOption.unformatted):
            if not row or not str(row[0]).strip() or str(row[0]).strip() == _INVITES_HEADER[0]:
                continue
            result.append({'token_hash': str(row[0]).strip(),
                           'kind': str(row[1]).strip() if len(row) > 1 else '',
                           'player_id': str(row[2]).strip().lower() if len(row) > 2 else '',
                           'created_ts': self._num(row, 3), 'expires_ts': self._num(row, 4),
                           'used_ts': self._num(row, 5),
                           'created_by': str(row[6]).strip().lower() if len(row) > 6 else ''})
        return result

    def add(self, token_hash: str, kind: str, player_id: str,
            created_ts: float, expires_ts: float, created_by: str = '') -> None:
        import settings
        if settings.dry_run:
            return
        ws = self._worksheet(create=True)
        _ensure_cols(ws, _INVITES_HEADER)
        ws.append_row([token_hash, kind, player_id, repr(float(created_ts)),
                       repr(float(expires_ts)), '', created_by], value_input_option=ValueInputOption.raw)

    def mark_used(self, token_hash: str, used_ts: float) -> None:
        import settings
        if settings.dry_run:
            return
        ws = self._worksheet()
        rows = ws.get_values(value_render_option=ValueRenderOption.unformatted) if ws is not None else []
        for number, row in enumerate(rows, start=1):
            if row and str(row[0]).strip() == token_hash:
                ws.update([[repr(float(used_ts))]], f'F{number}', value_input_option=ValueInputOption.raw)
                return
        # Молча «пометить» несуществующую ссылку нельзя — она осталась бы рабочей.
        raise LookupError("ссылка не найдена в листе приглашений")

    def unmark_used(self, token_hash: str) -> None:
        """Вернуть ссылке «не использована» (регистрация по ней не состоялась)."""
        import settings
        if settings.dry_run:
            return
        ws = self._worksheet()
        rows = ws.get_values(value_render_option=ValueRenderOption.unformatted) if ws is not None else []
        for number, row in enumerate(rows, start=1):
            if row and str(row[0]).strip() == token_hash:
                ws.update([['']], f'F{number}', value_input_option=ValueInputOption.raw)
                return
        raise LookupError("ссылка не найдена в листе приглашений")


# ----------------------------------------------------------------------------
# StepsLogRepo — append-only лог замеров
# ----------------------------------------------------------------------------

class StepsLogRepo:
    """Append-only лог замеров шагов: ts | user_id | steps | source.

    Используется для max-merge (4.15) при определении актуальных шагов за день
    и для отображения истории ввода.

    `_ensure_sheet()` — auto-create листа с заголовком, если его нет. Защитный
    код (вариант B), который удалится после задачи 4.14.2 (когда миграция
    точно прошла на всех окружениях). Миграция же делается через скрипт
    `migrate_sheets.py`.
    """

    def __init__(self,
                 spreadsheet_id: str = SPREADSHEET_ID,
                 sheet_name: str = STEPS_LOG_SHEET_NAME):
        self.spreadsheet_id = spreadsheet_id
        self.sheet_name = sheet_name

    def _spreadsheet(self) -> gspread.Spreadsheet:
        return _open_spreadsheet(self.spreadsheet_id)

    def _ensure_sheet(self) -> gspread.Worksheet:
        """Возвращает worksheet steps_log. Создаёт + добавляет заголовок если нет.

        Удалить после 4.14.2 — когда миграция гарантирована на всех окружениях.
        """
        spreadsheet = self._spreadsheet()
        try:
            return _open_worksheet(self.spreadsheet_id, self.sheet_name)
        except gspread.WorksheetNotFound:
            ws = spreadsheet.add_worksheet(title=self.sheet_name, rows=1000, cols=len(_STEPS_LOG_HEADER))
            ws.update([_STEPS_LOG_HEADER])
            return ws

    def append(self, ts: float, steps: int, source: str,
               user_id: str = DEFAULT_USER_ID) -> None:
        """Добавляет одну запись в лог. Fail-fast при сетевой ошибке.

        `ValueInputOption.raw` — чтобы Sheets не парсил `ts` (float) по локали.
        Без этого `1714398000.123` мог бы сохраниться как `'1714398000,123'`
        и потом падать `float(...)` в `for_day()`. См. fix в `GameStateRepo.save`.
        """
        import settings
        if settings.dry_run:   # 4.54.0.3 — smoke: не пишем в steps_log
            return
        ws = self._ensure_sheet()
        entry = _format_steps_entry(ts, user_id, steps, source)
        ws.append_row(entry, value_input_option=ValueInputOption.raw)

    def for_day(self, date_str: str, user_id: str = DEFAULT_USER_ID) -> list:
        """Возвращает все записи лога за указанный день для пользователя.

        ``date_str`` — строка `YYYY-MM-DD`. ``ts`` в логе хранится как Unix
        timestamp (float), сравнение делается через `datetime.fromtimestamp`.
        """
        ws = self._ensure_sheet()
        rows = ws.get_all_values()[1:]  # Пропускаем заголовок.
        result = []
        for row in rows:
            if len(row) < 4:
                continue
            try:
                ts = float(row[0])
            except (ValueError, TypeError):
                continue
            if row[1] != user_id:
                continue
            # 6.9: одна испорченная строка (например, время в миллисекундах —
            # «год 58375») не должна ронять чтение всего журнала: раньше
            # исключение глушили вызывающие, и сверка шагов умирала навсегда.
            try:
                entry_date = datetime.fromtimestamp(ts).strftime('%Y-%m-%d')
            except (ValueError, OSError, OverflowError):
                continue
            if entry_date != date_str:
                continue
            try:
                steps_val = int(row[2])
            except (ValueError, TypeError):
                continue
            result.append({
                'ts': ts,
                'user_id': row[1],
                'steps': steps_val,
                'source': row[3],
            })
        return result

    def max_by_day(self, dates: list, user_id: str = DEFAULT_USER_ID) -> dict:
        """Наибольший замер за каждый из дней ``dates`` (`YYYY-MM-DD`) — ОДНИМ
        чтением листа (0.3.0p: закрытие пропущенных дней; `for_day` на каждый
        день читал бы лист заново). День без записей в ответ не попадает."""
        wanted = set(dates)
        ws = self._ensure_sheet()
        result: dict = {}
        for row in ws.get_all_values()[1:]:
            if len(row) < 4 or row[1] != user_id:
                continue
            try:
                day = datetime.fromtimestamp(float(row[0])).strftime('%Y-%m-%d')
                steps_val = int(row[2])
            except (ValueError, TypeError, OSError, OverflowError):
                continue
            if day in wanted and steps_val > result.get(day, 0):
                result[day] = steps_val
        return result


# ----------------------------------------------------------------------------
# HistoryLogRepo — append-only лог значимых игровых событий (4.6)
# ----------------------------------------------------------------------------

class HistoryLogRepo:
    """Лог значимых событий игры: ts | datetime | user_id | game_version | event_type | payload_json.

    Используется как Sheets-копия параллельно с локальным `history.jsonl` —
    local primary, Sheets best-effort (см. `history.log_event`). Pruning /
    rotation — задача 4.6.1. Re-sync missed events — 4.6.3.

    `_ensure_sheet()` — auto-create листа с заголовком при отсутствии. Защитный
    код: если миграция `migrate_sheets.py` не была обновлена для нового листа,
    лист создаётся автоматически на первой записи.
    """

    def __init__(self,
                 spreadsheet_id: str = SPREADSHEET_ID,
                 sheet_name: str = HISTORY_SHEET_NAME):
        self.spreadsheet_id = spreadsheet_id
        self.sheet_name = sheet_name

    def _spreadsheet(self) -> gspread.Spreadsheet:
        return _open_spreadsheet(self.spreadsheet_id)

    def _ensure_sheet(self) -> gspread.Worksheet:
        spreadsheet = self._spreadsheet()
        try:
            return _open_worksheet(self.spreadsheet_id, self.sheet_name)
        except gspread.WorksheetNotFound:
            ws = spreadsheet.add_worksheet(title=self.sheet_name, rows=1000, cols=len(_HISTORY_HEADER))
            ws.update([_HISTORY_HEADER])
            return ws

    def append(self, event: dict) -> None:
        """Append event-dict (см. `history._build_event`) в Sheets `history` лист.

        `value_input_option=RAW` — критично, чтобы float `ts` и числовые
        payload-поля не парсились по локали (баг 2.13 / 0.2.3g). payload
        сериализуется в JSON-строку.
        """
        import settings
        if settings.dry_run:   # 4.54.0.3 — smoke: не пишем в history Sheet
            return
        ws = self._ensure_sheet()
        dt_str = f"{event['date']} {event['time']}"
        payload_json = json.dumps(event.get('payload', {}), ensure_ascii=False)
        row = [
            event['ts'],
            dt_str,
            event['user_id'],
            event['game_version'],
            event['type'],
            payload_json,
        ]
        ws.append_row(row, value_input_option=ValueInputOption.raw)

    def since(self, ts: float) -> list[dict]:
        """4.2 (0.2.5e) — Возвращает все events с `ts >= since` для report
        «пока тебя не было». Используется на старте CLI / web init.

        Полный read всех rows (через `get_all_values`) + Python-filter. Для
        тысяч rows ~500-700 мс. UNFORMATTED для ts чтобы избежать precision
        loss (как с last_modified — см. 4.48.5.4 / 0.2.5d).

        Returns list of dicts: `{'ts': float, 'datetime': str, 'user_id': str,
        'game_version': str, 'type': str, 'payload': dict}`. На ошибке возвращает
        пустой список (silent-fail, report — не критичная фича).
        """
        try:
            ws = self._ensure_sheet()
            rows = ws.get_values(value_render_option=ValueRenderOption.unformatted)
        except Exception:  # noqa: BLE001
            return []
        events: list[dict] = []
        for row in rows[1:]:  # skip header
            if len(row) < 6:
                continue
            try:
                event_ts = float(row[0])
            except (TypeError, ValueError):
                continue
            if event_ts < ts:
                continue
            try:
                payload = json.loads(row[5]) if row[5] else {}
            except (json.JSONDecodeError, TypeError):
                payload = {}
            events.append({
                'ts': event_ts,
                'datetime': str(row[1]),
                'user_id': str(row[2]),
                'game_version': str(row[3]),
                'type': str(row[4]),
                'payload': payload,
            })
        return events


# ----------------------------------------------------------------------------
# Standalone smoke (запуск файла напрямую): show current state contents.
# ----------------------------------------------------------------------------

if __name__ == "__main__":
    state_dict = GameStateRepo().load()
    print(f"Loaded {len(state_dict)} keys from {GAME_STATE_SHEET_NAME}")
