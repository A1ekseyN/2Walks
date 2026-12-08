"""Создать одноразовую ссылку для входа в игру (4.53.5).

    .venv/bin/python scripts/invite.py                # приглашение новому игроку
    .venv/bin/python scripts/invite.py --owner        # задать код владельцу
    .venv/bin/python scripts/invite.py --pin misha    # новый код игроку (забыл код)
                                                      # имя — то, под которым игрок входит

Ссылка действует 7 дней и срабатывает один раз. В таблицу (лист `invites`)
записывается только её отпечаток — саму ссылку скрипт показывает один раз,
восстановить её нельзя. Адрес сервера берётся из `TWOWALKS_BASE_URL`
(по умолчанию — адрес в Tailscale) или из `--base`.
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import PUBLIC_BASE_URL  # noqa: E402
from players import OWNER_ID  # noqa: E402
from web import auth  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="Ссылка-приглашение или ссылка для нового кода")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--owner", action="store_true", help="ссылка, по которой владелец задаёт себе код")
    group.add_argument("--pin", metavar="ИМЯ", help="ссылка для нового кода существующему игроку")
    parser.add_argument("--base", default=PUBLIC_BASE_URL, help="адрес сервера для ссылки")
    args = parser.parse_args()

    if args.owner:
        token = auth.new_invite("pin", OWNER_ID)
        what = f"задать код владельцу ({auth.OWNER_LOGIN_NAME})"
    elif args.pin is not None:
        token = auth.new_invite("pin", args.pin)
        what = f"задать новый код игроку {args.pin}; прежние устройства после этого выйдут"
    else:
        token = auth.new_invite("invite")
        what = "приглашение новому игроку (имя и код он выбирает сам)"

    print(f"\nСсылка — {what}:\n\n    {args.base.rstrip('/')}/join/{token}\n")
    print("Действует 7 дней, срабатывает один раз. Повторно показать её нельзя — сохрани сейчас.")
    print(f"С другого адреса сервера ссылка та же, меняется только начало: <адрес>/join/{token}\n")


if __name__ == "__main__":
    main()
