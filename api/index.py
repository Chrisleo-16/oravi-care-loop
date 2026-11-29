"""Vercel entry point. Keeps the Flask app unchanged and prepares a demo database in /tmp."""
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# Vercel only allows writes under /tmp. The path must be set before db.py is imported.
os.environ.setdefault("ORAVI_DB", "/tmp/oravi.db")

# The Vercel connector cannot set environment variables, so when ORAVI_SECRET is missing we derive
# a stable per-project value. Set ORAVI_SECRET in the Vercel project settings to override it.
if not os.environ.get("ORAVI_SECRET"):
    import hashlib
    seed_text = "oravi-demo|" + os.environ.get("VERCEL_PROJECT_ID", "local") + "|" + os.environ.get("VERCEL_TEAM_ID", "")
    os.environ["ORAVI_SECRET"] = hashlib.sha256(seed_text.encode()).hexdigest()

import db as dbm  # noqa: E402
import seed as seed_module  # noqa: E402

if not os.path.exists(dbm.DEFAULT_DB):
    random.seed(42)
    seed_module.seed(dbm.DEFAULT_DB).close()

from app import app  # noqa: E402,F401
