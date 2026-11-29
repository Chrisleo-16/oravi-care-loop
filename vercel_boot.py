"""Vercel bootstrap. Does nothing locally. On Vercel it points the database at /tmp and seeds it once."""
import hashlib
import os
import random

if os.environ.get("VERCEL"):
    # Vercel only allows writes under /tmp. This must run before db.py is imported.
    os.environ.setdefault("ORAVI_DB", "/tmp/oravi.db")
    # The Vercel connector cannot set environment variables, so derive a stable per-project secret
    # when ORAVI_SECRET is missing. Set ORAVI_SECRET in the Vercel project settings to override it.
    if not os.environ.get("ORAVI_SECRET"):
        text = "oravi-demo|" + os.environ.get("VERCEL_PROJECT_ID", "") + "|" + os.environ.get("VERCEL_TEAM_ID", "")
        os.environ["ORAVI_SECRET"] = hashlib.sha256(text.encode()).hexdigest()
    if not os.path.exists(os.environ["ORAVI_DB"]):
        import seed
        random.seed(42)
        seed.seed(os.environ["ORAVI_DB"]).close()
