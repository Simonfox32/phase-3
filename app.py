"""Flight planning assistant. Run with: python app.py"""
import shutil
import sys

import psycopg

from agent import Agent, AgentError
from config import GEMINI_API_KEY
from db import Database
from tools import Tools

try:
    import readline  # noqa: F401  (arrow keys; not available on Windows)
except ImportError:
    pass

MAX_ROWS = 20


def text(value):
    return "-" if value is None or value == "" else str(value)


def print_table(result):
    """Print the first rows, with as many columns as fit in the window."""
    if not result.rows:
        print("  (no rows)\n")
        return
    rows = result.rows[:MAX_ROWS]
    left = shutil.get_terminal_size().columns - 2
    widths = []
    for i, name in enumerate(result.columns):
        width = min(40, max(len(name), *(len(text(row[i])) for row in rows)))
        if widths and width > left:
            break
        widths.append(width)
        left -= width + 2

    def line(values):
        # zip stops at the last column that fits
        print("  " + "  ".join(text(v)[:w].ljust(w) for v, w in zip(values, widths)).rstrip())

    line(result.columns)
    line(["-" * w for w in widths])
    for row in rows:
        line(row)
    if len(result.rows) > MAX_ROWS:
        print(f"  ... {len(result.rows) - MAX_ROWS} more rows")
    print()


def show_result(tool, result, error):
    """Called after every tool the LLM uses."""
    print(f"[{tool}]" + (f" {error}" if error else ""))
    if result and tool not in ("get_database_schema", "modify_data"):
        print_table(result)


def confirm(change):
    """Show a data change and ask before saving it."""
    print(f"\n{change.sql}\n")
    for row in change.result.rows[:3]:
        for name, value in zip(change.result.columns, row):
            print(f"  {name}: {text(value)}")
        print()
    for effect in change.side_effects:
        print(f"  {effect}")
    try:
        answer = input(f"{change.verb} {change.count} row(s) in {change.table}. Save? (yes/no): ")
    except (EOFError, KeyboardInterrupt):
        answer = "no"
    saved = answer.strip().lower() in ("y", "yes")
    print("Saving..." if saved else "Not saved.")
    return saved


def main():
    if not GEMINI_API_KEY:
        sys.exit("Add your GEMINI_API_KEY to the .env file first (see README.md).")
    try:
        db = Database()
        if not db.read("SELECT to_regclass('public.routes')").rows[0][0]:
            sys.exit("The database is empty. Run: python setup_db.py")
    except psycopg.OperationalError as e:
        sys.exit(f"Cannot connect to the database. Check DATABASE_URL in .env.\n{e}")
    agent = Agent(Tools(db, confirm), GEMINI_API_KEY, show_result)

    print("Flight Planner")
    print("Ask a question about airports, airlines or routes. Type quit to exit.")
    while True:
        try:
            question = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if question.lower() in ("quit", "exit"):
            break
        if not question:
            continue
        print()
        try:
            print("Answer:", agent.ask(question))
        except AgentError as e:
            print("Error:", e)
        except psycopg.OperationalError as e:
            print("Database error:", e)
        except KeyboardInterrupt:
            print("\nStopped.")
    print("\nGoodbye!")


if __name__ == "__main__":
    main()
