from argparse import ArgumentParser
from getpass import getpass

from . import database, users


def main() -> None:
    parser = ArgumentParser(description="Create a local SimTerm user.")
    parser.add_argument("username")
    parser.add_argument(
        "--role", action="append", default=[], help="Repeat for multiple roles (default: none)"
    )
    args = parser.parse_args()

    password = getpass("Password: ")
    if password != getpass("Confirm password: "):
        parser.error("Passwords do not match.")

    database.initialize()
    try:
        users.create_user(args.username, password, roles=args.role)
    except ValueError as exc:
        parser.error(str(exc))
    print(f"Created user {args.username.strip()}.")


if __name__ == "__main__":
    main()
