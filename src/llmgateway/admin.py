"""Manage API users from the terminal.

    python -m llmgateway.admin create-user kruthika --requests-per-day 50 --cost-per-day 0.25
    python -m llmgateway.admin list-users
    python -m llmgateway.admin disable kruthika
    python -m llmgateway.admin enable kruthika
"""

import argparse

from .config import get_settings
from .storage import Storage


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage LLM Gateway users and API keys")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-user", help="create a user and print their API key")
    create.add_argument("name")
    create.add_argument("--requests-per-day", type=int, default=100)
    create.add_argument("--cost-per-day", type=float, default=0.50, help="US dollars")
    sub.add_parser("list-users")
    for command in ("disable", "enable"):
        p = sub.add_parser(command)
        p.add_argument("name")
    args = parser.parse_args()

    storage = Storage(get_settings())
    if args.command == "create-user":
        try:
            key = storage.create_user(args.name, args.requests_per_day, args.cost_per_day)
        except Exception as error:  # noqa: BLE001 - e.g. the name already exists
            raise SystemExit(f"Could not create user: {error}")
        print(f"Created user '{args.name}' ({args.requests_per_day} requests/day, ${args.cost_per_day}/day).")
        print(f"API key (shown only once, save it now):\n\n    {key}\n")
    elif args.command == "list-users":
        for u in storage.list_users():
            print(f"{u['name']:15} key {u['key_prefix']}...  {u['daily_request_limit']} req/day  "
                  f"${u['daily_cost_limit_usd']}/day  {'active' if u['active'] else 'DISABLED'}")
    else:
        ok = storage.set_active(args.name, args.command == "enable")
        print(f"{args.command}d {args.name}" if ok else f"No user called {args.name}")


if __name__ == "__main__":
    main()
