"""Vercel entry point. Keeps the Flask app unchanged and prepares a demo database in /tmp."""
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# Vercel only allows writes under /tmp. The path must be set before db.py is imported.
os.environ.setdefault("ORAVI_DB", "/tmp/oravi.db")

import db as dbm  # noqa: E402
import seed as seed_module  # noqa: E402

if not os.path.exists(dbm.DEFAULT_DB):
    random.seed(42)
    seed_module.seed(dbm.DEFAULT_DB).close()

from app import app  # noqa: E402,F401
