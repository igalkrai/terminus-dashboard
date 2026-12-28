"""Interactive check: does an unattended Mashov login work for this account?

Asks for the school, username and password, and never stores or prints the password.
Prints counts and event type names only, never message texts or teacher names.
"""

from __future__ import annotations

import getpass
import sys
from collections import Counter
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from client import Client, Forbidden, MashovError, school_year

STATE_DIR = Path.home() / ".mashov"
MAX_CHOICES = 20

Items = list[dict[str, Any]]


def find_schools(schools: Items, search: str) -> Items:
    """Return the schools whose code and name contain every searched word."""
    words = search.split()
    return [
        school
        for school in schools
        if words and all(w in f"{school['semel']} {school['name']}" for w in words)
    ]


def choose_school(schools: Items) -> dict[str, Any]:
    """Ask until one school is chosen."""
    while True:
        matches = find_schools(schools, input("School name (part of it) or code: "))
        if not matches or len(matches) > MAX_CHOICES:
            print(f"{len(matches)} schools match. Try again.")
            continue

        for number, school in enumerate(matches, 1):
            print(f"  {number}. {school['name']} ({school['semel']})")
        answer = input("Number (Enter to search again): ").strip()
        if answer.isdigit() and 1 <= int(answer) <= len(matches):
            return matches[int(answer) - 1]


def read(label: str, fetch: Callable[[], Items | None]) -> Items:
    """Fetch one list. A failure is printed, so the rest of the report still runs."""
    try:
        return fetch() or []
    except Forbidden:
        print(f"  {label}: the school does not expose this")
    except MashovError as error:
        print(f"  {label}: failed ({error})")
    return []


def report_child(client: Client, guid: str, year_start: date) -> Items:
    """Print one child's counts and return the child's behavior events."""
    homework = read("homework", lambda: client.homework(guid))
    lengths = [len((item.get("homework") or "").strip()) for item in homework]
    days = Counter(item["lessonDate"][:10] for item in homework)
    print(f"  homework: {len(homework)} items, latest {max(days, default='none')}")
    print(f"  longest text: {max(lengths, default=0)} characters")
    print(f"  busiest day: {max(days.values(), default=0)} items")

    events = read("behavior", lambda: client.behavior(guid, year_start))
    print(f"  behavior events since {year_start}: {len(events)}")

    for route in ("outBehave", "dailyBehave"):
        path = f"students/{guid}/{route}"
        print(f"  {route}: {len(read(route, lambda path=path: client.get(path)))}")
    return events


def report_event_types(client: Client, events: Items) -> None:
    """Print the event types that were used, then all types the school defines."""
    print("\nEvent types used, both children together (name | code | value | count):")
    types = Counter(
        (event.get("achvaName"), event.get("achvaCode"), event.get("achvaAval"))
        for event in events
    )
    for (name, code, value), count in types.most_common():
        print(f"  {name} | {code} | {value} | {count}")

    print("\nAll event types this school shows to parents (name | code | value):")
    for item in read("event types", lambda: client.get("achvas")):
        if not item.get("hidden") and not item.get("hideFromStudents"):
            print(f"  {item.get('name')} | {item.get('code')} | {item.get('aval')}")


def report(client: Client) -> None:
    """Print what the account can read, without any personal text."""
    year_start = date(school_year(date.today()) - 1, 9, 1)
    events: Items = []

    print(f"\nChildren in this account: {len(client.children)}")
    for number, child in enumerate(client.children, 1):
        grade = f"{child.get('classCode')}{child.get('classNum')}"
        print(f"\nChild {number}, class {grade}")
        events += report_child(client, child["childGuid"], year_start)

    report_event_types(client, events)


def main() -> None:
    """Log in once with the password, once without it, and print the report."""
    client = Client(STATE_DIR)
    school = choose_school(client.schools())
    username = input("Mashov username: ").strip()
    password = getpass.getpass("Mashov password (hidden while typing): ")

    client.login(school["semel"], username, password)
    print("\nPassword login: OK")

    if client.can_renew:
        # A new client proves that the saved files are enough on their own.
        client = Client(STATE_DIR)
        client.renew()
        print("Login without the password: OK")
    else:
        print("Login without the password: NOT AVAILABLE (no device pass returned)")

    report(client)


if __name__ == "__main__":
    try:
        main()
    except MashovError as error:
        sys.exit(f"\nStopped: {error}\nDo not keep retrying, the account can lock.")
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nCancelled.")
