"""Резервная копия ВСЕЙ Google-таблицы игры в один файл на диске.

Снимает все листы как есть (сейвы игроков, журнал шагов, историю) —
необработанными значениями, чтобы числа не округлялись. Таблицу только
ЧИТАЕТ, ничего в неё не пишет.

Запуск из корня проекта:
    .venv/bin/python scripts/backup_sheets.py

Создаёт `backup_before_sheets_YYYYMMDD_HHMMSS.json` (имя под правило
`backup_before_*.json` в .gitignore — в репозиторий не попадёт):
    {"spreadsheet_id": ..., "taken_at": ..., "sheets": {"<лист>": [[ячейки строки], ...]}}

Восстановление: открыть файл, найти лист; у листа сейва первая строка —
`[last_modified, JSON-сейв]`, её две ячейки вставляются в A1 и B1.
"""

import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> None:
    from gspread.utils import ValueRenderOption

    from config import SPREADSHEET_ID
    from google_sheets_db import _get_client

    spreadsheet = _get_client().open_by_key(SPREADSHEET_ID)
    sheets: dict[str, list] = {}
    for ws in spreadsheet.worksheets():
        rows = ws.get_all_values(value_render_option=ValueRenderOption.unformatted)
        sheets[ws.title] = rows
        print(f'  {ws.title}: строк {len(rows)}')
    if not sheets:
        print('⚠️ В таблице нет листов — копировать нечего.')
        sys.exit(1)

    now = datetime.now()
    out_path = Path(f"backup_before_sheets_{now.strftime('%Y%m%d_%H%M%S')}.json")
    out_path.write_text(json.dumps({
        'spreadsheet_id': SPREADSHEET_ID,
        'taken_at': now.strftime('%Y-%m-%d %H:%M:%S'),
        'sheets': sheets,
    }, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'✅ Копия сохранена: {out_path.resolve()}')
    print(f'   Размер: {out_path.stat().st_size:,} байт, листов: {len(sheets)}')


if __name__ == '__main__':
    main()
