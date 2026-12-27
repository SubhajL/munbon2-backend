import sys
from pathlib import Path

# W2-S1b: import canonical source as ``src.*`` (same relative-import layout as
# installed ``munbon_canal.ros_gis.*``); do NOT put ``src/`` itself on sys.path.
SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))
