import os
import sys
from pathlib import Path

# W2-S1c: import canonical source as ``src.*`` (same relative-import layout as
# installed ``munbon_canal.bff.*``); do NOT put ``src/`` itself on sys.path.
SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

# Standalone `src.main` instantiates Settings() and requires CORS_ORIGINS;
# provide a safe dummy value so tests never depend on a developer's .env.
os.environ.setdefault("CORS_ORIGINS", "http://localhost:3000")
