"""Render the README screenshots with headless Chromium (needs: pip install playwright). Run from the repo root."""
import os
import subprocess
import sys
import tempfile
import time

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "screenshots")
PORT = "8799"
env = dict(os.environ, ORAVI_DB=os.path.join(tempfile.mkdtemp(), "shots.db"), PORT=PORT, ORAVI_NO_BROWSER="1")
subprocess.run([sys.executable, "seed.py"], cwd=ROOT, env=env, check=True, stdout=subprocess.DEVNULL)
srv = subprocess.Popen([sys.executable, "app.py"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL)
time.sleep(1.5)
base = "http://127.0.0.1:" + PORT
try:
    import sqlite3
    token = sqlite3.connect(env["ORAVI_DB"]).execute("SELECT token FROM patients WHERE hospital_id='ORV-00281'").fetchone()[0]
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=os.environ.get("CHROME_PATH") or None)
        ctx = br.new_context(viewport={"width": 1024, "height": 768})   # tablet landscape
        pg = ctx.new_page()
        pg.goto("%s/login" % base)
        pg.fill("input[name=pin]", "1111"); pg.click("button.block")
        pg.goto("%s/s/%s" % (base, token))
        pg.wait_for_selector("#staff_id")
        pg.screenshot(path=os.path.join(OUT, "01-id-and-pin-prompt.png"))
        pg.fill("#staff_id", "RN-1001"); pg.fill("#pin", "1111"); pg.click("button.block")
        pg.click("text=This is the right patient")      # the record opens only after staff confirm the patient
        pg.wait_for_selector(".ward-chip")
        pg.screenshot(path=os.path.join(OUT, "02-patient-with-ward-session.png"), full_page=True)
        pg.goto(base + "/loops?view=all")
        pg.screenshot(path=os.path.join(OUT, "03-care-loops.png"), full_page=True)
        pg.click("text=End ward session") if pg.query_selector(".end-form") else None
        ph = ctx.new_page()
        ph.set_viewport_size({"width": 390, "height": 844})
        ph.goto("%s/s/%s" % (base, token))
        ph.wait_for_selector("#staff_id")
        ph.screenshot(path=os.path.join(OUT, "04-prompt-phone.png"))
        br.close()
finally:
    srv.terminate()
print("done")
