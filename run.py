"""Arranque sin Docker (Windows, Linux, macOS, VPS). Lee .env si existe."""
import os
from pathlib import Path

root = Path(__file__).resolve().parent
os.chdir(root)
env = root / ".env"
if env.exists():
    for line in env.read_text(encoding="utf-8-sig").splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and not key.startswith("#") and value:
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))
if os.getenv("API_KEY") in (None, "", "cambia-esta-clave"):
    raise SystemExit("Define una API_KEY larga y propia en .env o en las variables del hosting.")

import uvicorn
uvicorn.run("app.main:app", host=os.getenv("HOST", "0.0.0.0"), port=int(os.getenv("PORT", "8000")))
