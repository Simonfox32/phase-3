"""The LLM agent: Gemini decides which database tool to call, we run it, repeat."""
from __future__ import annotations

from google import genai
from google.genai import errors, types

from config import MODELS
from db import QueryError, Result
from tools import DECLARATIONS, Tools

MAX_STEPS = 10       # tool rounds per question
ROWS_FOR_LLM = 40    # enough to answer from, without wasting quota
HISTORY_TURNS = 8

SYSTEM_PROMPT = """You are the assistant in a flight planning application for individual travelers.
You answer questions using ONLY a PostgreSQL database of airports, airlines, airplanes and routes,
through the tools provided. Never answer aviation facts from memory, and never invent rows.

How to work:
- Prefer the specific tools; use execute_sql for anything they do not cover (call
  get_database_schema first). Make several tool calls when a question has several parts.
- Convert places to IATA codes when you are sure of them (Phoenix -> PHX, Los Angeles -> LAX).
  Use a city name when the city has several airports and the user did not pick one.
- If a query fails, read the error, fix it and try again. If nothing is found, say so plainly.
- Write complete answers in SQL: join, group and aggregate in the database rather than by hand.

Facts about the data:
- routes.airline_id / source_airport_id / destination_airport_id may be NULL; the *_code columns
  keep the original code. stops = 0 means nonstop.
- A row in routes is one airline flying one direction of one airport pair. COUNT(DISTINCT ...)
  when counting destinations or airlines.
- uses_airplane links routes to airplanes by airplane_name.
- US states are not stored. 'International' means source and destination country differ.
- Some source rows are mislabeled (airport 5613 is Los Alamitos, California, but its city and
  routes are Solwesi, Zambia). For distance rankings require iata IS NOT NULL on both airports.
- Compare text case-insensitively. Country names are full English names ('United States').
- It is a static snapshot: there are no prices, schedules, seats, dates or bookings, and some
  listed airlines no longer exist. Say so if asked for those.

Changing data: use modify_data only when the user explicitly asks to add, change or remove
something. Look the record up first so the WHERE clause uses its primary key. For a new row
pick the next free id. The app asks the user for confirmation, so do not ask again yourself.
If the user declines, do not retry.

Answering: the app prints the first 20 rows of every tool result, so do not repeat the table.
Reply with a short, friendly summary (1 to 5 sentences, or a few lines starting with "-") that
leads with the answer. Plain text only: no markdown, no asterisks, no headings."""


class AgentError(Exception):
    """Something the user should be told about (bad key, quota, network)."""


class Agent:
    def __init__(self, tools: Tools, api_key: str, on_result):
        self.tools = tools
        self.client = genai.Client(
            api_key=api_key, http_options=types.HttpOptions(timeout=60_000))
        self.on_result = on_result
        self.model_index = 0
        self.history: list[tuple[str, str]] = []
        self._shown: str = ""

    @property
    def model(self) -> str:
        return MODELS[self.model_index]

    # ----------------------------------------------------------- one question

    def ask(self, question: str) -> str:
        """Answer a question, moving to the next model if one is unavailable."""
        self.tools.wrote = False
        tried = 0
        while True:
            try:
                answer = self._run(question)
                break
            except errors.APIError as e:
                tried += 1
                # Never replay a turn that already changed the database.
                if e.code in (404, 429, 500, 503) and tried < len(MODELS) and not self.tools.wrote:
                    self.model_index = (self.model_index + 1) % len(MODELS)
                    continue
                note = " (your change WAS saved)" if self.tools.wrote else ""
                raise AgentError(_explain(e) + note) from e
            except (AgentError, QueryError):
                raise
            except Exception as e:
                if type(e).__module__.split(".")[0] in ("httpx", "httpx2", "httpcore", "requests"):
                    raise AgentError("Could not reach the Gemini API. Check your internet "
                                     "connection.") from e
                raise
        self.history.append((question, answer))
        del self.history[:-HISTORY_TURNS]
        return answer

    def _run(self, question: str) -> str:
        contents = []
        for q, a in self.history:
            contents.append(types.Content(role="user", parts=[types.Part(text=q)]))
            contents.append(types.Content(role="model", parts=[types.Part(text=a)]))
        text = question
        if self._shown:
            text = f"(The table on my screen right now:\n{self._shown})\n\n{question}"
        contents.append(types.Content(role="user", parts=[types.Part(text=text)]))

        for step in range(MAX_STEPS + 1):
            last = step == MAX_STEPS
            response = self.client.models.generate_content(
                model=self.model, contents=contents, config=_config(allow_tools=not last))
            content = response.candidates[0].content if response.candidates else None
            calls = [p.function_call for p in (content.parts if content else None) or []
                     if p.function_call]
            if not calls or last:
                return (_text(content) or
                        "I could not come up with an answer. Try rephrasing the question.")
            # The model's turn goes back unchanged: it carries the thought signatures.
            contents.append(content)
            contents.append(types.Content(role="user", parts=[self._call(c) for c in calls]))

    def _call(self, call) -> types.Part:
        args = dict(call.args or {})
        result, error = None, None
        try:
            if call.name not in {d["name"] for d in DECLARATIONS}:
                raise QueryError(f"There is no tool called {call.name}.")
            result = getattr(self.tools, call.name)(**args)
            payload = _payload(result)
            if call.name != "get_database_schema" and result.rows:
                self._shown = _preview(result)
        except QueryError as e:
            error = str(e)
        except (TypeError, ValueError) as e:
            error = f"Bad arguments: {e}"
        if error:
            payload = {"error": error}
        self.on_result(call.name, result, error)
        return types.Part(function_response=types.FunctionResponse(
            id=call.id, name=call.name, response=payload))


def _config(allow_tools: bool) -> types.GenerateContentConfig:
    mode = "AUTO" if allow_tools else "NONE"
    return types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        tools=[types.Tool(function_declarations=[
            types.FunctionDeclaration(**d) for d in DECLARATIONS])],
        tool_config=types.ToolConfig(
            function_calling_config=types.FunctionCallingConfig(mode=mode)),
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )


def _text(content) -> str:
    parts = (content.parts if content else None) or []
    return "".join(p.text for p in parts if p.text and not p.thought).strip()


def _plain(value):
    if value is None or isinstance(value, (bool, int, float)):
        return value
    text = str(value)
    return text if len(text) <= 200 else text[:200] + "..."


def _payload(result: Result) -> dict:
    data = {
        "columns": result.columns,
        "row_count": len(result.rows),
        "rows": [[_plain(v) for v in row] for row in result.rows[:ROWS_FOR_LLM]],
    }
    if len(result.rows) > ROWS_FOR_LLM:
        data["note"] = (f"Only the first {ROWS_FOR_LLM} rows are included here. Use SQL "
                        "aggregates if you need totals.")
    return data


def _preview(result: Result, limit: int = 10) -> str:
    lines = [" | ".join(result.columns)]
    for row in result.rows[:limit]:
        lines.append(" | ".join("" if v is None else str(v)[:60] for v in row))
    return "\n".join(lines)


def _explain(e: errors.APIError) -> str:
    text = str(e.message or "")
    if e.code in (401, 403) or "API key" in text:
        return "Gemini rejected the API key. Check GEMINI_API_KEY in the .env file."
    if e.code == 429:
        return ("The free Gemini quota is used up for now. Wait a minute and try again.")
    if e.code in (500, 503):
        return "Gemini is overloaded right now. Try again in a moment."
    return f"Gemini error {e.code}: {text}"
