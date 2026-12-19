"""Independent worker: python worker.py (set WORKER=0 for the API process)."""
import os, signal, sys
from gympilot_core import runtime

runtime.load_env_file()
os.environ["WORKER"] = "0"
import app

signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
app.boot()
app.worker()
