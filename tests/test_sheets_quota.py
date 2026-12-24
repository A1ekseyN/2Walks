"""Лимит запросов Google Sheets (0.3.0p): распознавание 429, пауза, счётчик,
запоминание открытой таблицы и листов."""
from unittest.mock import MagicMock

import gspread
import pytest

import google_sheets_db as db
import sheets_quota
from sheets_quota import SheetsQuotaError


class _Resp:
    def __init__(self, code, headers=None, status='RESOURCE_EXHAUSTED'):
        self.status_code = code
        self.headers = headers or {}
        self.text = ''
        self._body = {'error': {'code': code, 'status': status,
                                'message': ("Quota exceeded for quota metric 'Read requests'"
                                            if code == 429 else 'something else')}}

    def json(self):
        return self._body


def _api_error(code, headers=None, status='RESOURCE_EXHAUSTED'):
    return gspread.exceptions.APIError(_Resp(code, headers, status))


# ----- распознавание -----

def test_is_quota_error_recognises_gspread_429_and_own_error():
    assert sheets_quota.is_quota_error(_api_error(429))
    assert sheets_quota.is_quota_error(SheetsQuotaError(30))
    assert sheets_quota.is_quota_error(RuntimeError("APIError: [429]: Quota exceeded for quota metric"))
    assert not sheets_quota.is_quota_error(_api_error(500, status='INTERNAL'))
    assert not sheets_quota.is_quota_error(ConnectionError("network down"))


def test_quota_message_uses_short_dash_and_whole_seconds():
    text = str(SheetsQuotaError(41.2))
    assert '42 с' in text and '–' in text and '—' not in text


# ----- пауза и счётчик -----

def test_cooldown_runs_a_minute_and_check_raises_with_seconds_left():
    sheets_quota.note_quota('read', now=1000.0)
    assert sheets_quota.cooldown_left(now=1000.0) == 60
    with pytest.raises(SheetsQuotaError) as err:
        sheets_quota.check('read', now=1017.5)
    assert err.value.retry_after == 43
    sheets_quota.check('write', now=1017.5)   # запись считается отдельно – идёт
    sheets_quota.check('read', now=1060.0)    # минута прошла – запросы идут


def test_retry_after_from_google_wins_when_sane():
    assert sheets_quota.note_quota('read', retry_after=12, now=0.0) == 12
    sheets_quota.reset()
    assert sheets_quota.note_quota('read', retry_after=99999, now=0.0) == 60
    sheets_quota.reset()
    assert sheets_quota.note_quota('read', retry_after='x', now=0.0) == 60


def test_usage_counts_only_last_minute_by_kind():
    for t in (0.0, 10.0, 30.0):
        sheets_quota.note_request('read', now=t)
    sheets_quota.note_request('write', now=40.0)
    assert sheets_quota.usage(now=45.0) == {
        'reads': 3, 'writes': 1, 'limit': 60, 'cooldown_left': 0, 'cooldown_until': 0.0,
        'write_paused': False}
    assert sheets_quota.usage(now=75.0)['reads'] == 1      # 0 и 10 вышли из минуты


# ----- обёртка над клиентом -----

class _Http:
    def __init__(self, outcome=None):
        self.calls = []
        self.outcome = outcome

    def request(self, method, endpoint, **kwargs):
        self.calls.append((method, endpoint))
        if self.outcome is not None:
            raise self.outcome
        return 'ok'


class _Client:
    def __init__(self, outcome=None):
        self.http_client = _Http(outcome)


def test_instrument_counts_requests_by_kind():
    client = _Client()
    db._instrument(client)
    assert client.http_client.request('get', 'u') == 'ok'
    client.http_client.request('post', 'u')
    client.http_client.request('PUT', 'u')
    usage = sheets_quota.usage()
    assert (usage['reads'], usage['writes']) == (1, 2)


def test_instrument_turns_429_into_quota_error_and_stops_sending():
    client = _Client(_api_error(429))
    sent = client.http_client.calls
    db._instrument(client)
    with pytest.raises(SheetsQuotaError) as err:
        client.http_client.request('get', 'u')
    assert err.value.retry_after == 60 and err.value.kind == 'read'
    # пауза: следующее чтение в сеть не уходит, а запись – идёт (лимиты разные)
    with pytest.raises(SheetsQuotaError):
        client.http_client.request('get', 'u')
    assert len(sent) == 1
    client.http_client.outcome = None
    assert client.http_client.request('post', 'u') == 'ok' and len(sent) == 2
    assert sheets_quota.usage()['write_paused'] is False
    assert sheets_quota.usage()['cooldown_left'] > 0


def test_instrument_uses_retry_after_header():
    client = _Client(_api_error(429, headers={'Retry-After': '17'}))
    db._instrument(client)
    with pytest.raises(SheetsQuotaError) as err:
        client.http_client.request('get', 'u')
    assert err.value.retry_after == 17


def test_instrument_passes_other_errors_through_and_is_applied_once():
    client = _Client(_api_error(500, status='INTERNAL'))
    db._instrument(client)
    wrapped = client.http_client.request
    db._instrument(client)
    assert client.http_client.request is wrapped
    with pytest.raises(gspread.exceptions.APIError):
        client.http_client.request('get', 'u')
    assert sheets_quota.cooldown_left() == 0


# ----- таблица и листы открываются один раз -----

def _fake_client(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(db, "_get_client", lambda: client)
    db._drop_sheet_cache()
    return client


def test_spreadsheet_and_worksheet_are_opened_once(monkeypatch):
    client = _fake_client(monkeypatch)
    repo = db.StepsLogRepo()
    repo._ensure_sheet().get_all_values.return_value = [['ts', 'user_id', 'steps', 'source']]
    repo.for_day('2026-12-24')
    repo.for_day('2026-12-23')
    db.HistoryLogRepo()._ensure_sheet()
    assert client.open_by_key.call_count == 1
    spreadsheet = client.open_by_key.return_value
    assert [c.args[0] for c in spreadsheet.worksheet.call_args_list] == [repo.sheet_name,
                                                                         db.HistoryLogRepo().sheet_name]


def test_missing_worksheet_is_not_remembered(monkeypatch):
    client = _fake_client(monkeypatch)
    spreadsheet = client.open_by_key.return_value
    spreadsheet.worksheet.side_effect = gspread.WorksheetNotFound('x')
    with pytest.raises(gspread.WorksheetNotFound):
        db._open_worksheet('sid', 'nope')
    spreadsheet.worksheet.side_effect = None
    assert db._open_worksheet('sid', 'nope') is spreadsheet.worksheet.return_value


def test_new_client_and_400_404_drop_remembered_sheets(monkeypatch):
    first = _fake_client(monkeypatch)
    db._open_worksheet('sid', 'a')
    second = MagicMock()
    monkeypatch.setattr(db, "_get_client", lambda: second)
    db._open_worksheet('sid', 'a')
    assert first.open_by_key.call_count == 1 and second.open_by_key.call_count == 1

    http_client = _Client(_api_error(404, status='NOT_FOUND'))
    db._instrument(http_client)
    with pytest.raises(gspread.exceptions.APIError):
        http_client.http_client.request('get', 'u')
    assert not db._worksheets and not db._spreadsheets
