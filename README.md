# Flight Planner (CSE 412, Group 10)

A terminal chat that answers flight planning questions in plain English. Gemini picks a
tool, the tool runs SQL on our PostgreSQL database, and Gemini explains the result.

## Setup

Needs Python 3.10+ and PostgreSQL 14+.

1. `python3 -m venv .venv`
2. `source .venv/bin/activate` (Windows: `.venv\Scripts\activate`)
3. `pip install -r requirements.txt`
4. Copy `.env.example` to `.env` and add a free Gemini key from
   https://aistudio.google.com/apikey. Do not submit `.env`.
5. `python setup_db.py` (skips if your `flights` database is already loaded;
   `--reset` erases it and reloads the original data)
6. `python app.py`

## Things to ask

- Which airlines fly direct from Phoenix to Los Angeles?
- How do I get from Phoenix to Tokyo with the fewest stops?
- Which London airport has the most airline options?
- Does Southwest fly to Cancun?
- Where can I fly nonstop from Phoenix?
- Change the callsign of airline 99 to TEST CALLSIGN. (asks before saving)

## Files

- `app.py`: the chat
- `agent.py`: sends questions to Gemini and runs the tools it picks
- `tools.py`: the tools and their SQL
- `db.py`: database connection
- `setup_db.py`: creates and loads the database
- `sql/schema.sql`: Phase 2 tables
- `sql/complex_queries.sql`: ten complex SELECT queries, run with
  `psql -d flights -f sql/complex_queries.sql`
