"""Settings, read from a .env file next to this script (see .env.example)."""
import os
from pathlib import Path

from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
load_dotenv(HERE / ".env")

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql:///flights")
GEMINI_API_KEY = (os.getenv("GEMINI_API_KEY") or "").strip()

# Free-tier quotas are counted per model, so when one runs out we try the next.
MODELS = [
    m.strip()
    for m in os.getenv(
        "GEMINI_MODELS", "gemini-3.8-flash,gemini-3.6-flash,gemini-3.5-flash-lite"
    ).split(",")
    if m.strip()
]
