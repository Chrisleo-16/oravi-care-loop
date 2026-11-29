"""Tiny web layer on the Python standard library: routing, sessions, CSRF, HTML helpers.

No framework and nothing to install, so the app runs on a closed hospital network from a
plain Python download. One request is handled at a time (a lock), which is plenty for a ward.
"""
import base64
import binascii
import datetime as dt
import hashlib
import hmac
import html
import http.cookies
import http.server
import json
import os
import re
import secrets
import sys
import threading
import time
import traceback
import urllib.parse

import actions
import careloop
import db

ROUTES = []
SESSIONS = {}            # unused store; kept so older tests can still call .clear()
LOCK = threading.Lock()
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
SCAN_VALID_S = 600       # a wristband scan and identity check stay valid for 10 minutes
CONFIRM_VALID_S = 600    # "this is the right patient" keeps a record open for 10 minutes, then is asked again
WARD_SESSION_S = 30 * 60  # a ward session lasts exactly this long from sign-in and is never extended
SESSION_MAX_AGE = 12 * 3600  # signed session cookies older than this are rejected
WARD_ROLES = ("nurse", "charge")
CLOCK = time.time        # real clock for sessions; tests replace this to move time forward
STATIC_FILES = {"style.css": "text/css; charset=utf-8", "app.js": "application/javascript; charset=utf-8",
                "jsQR.js": "application/javascript; charset=utf-8"}


def session_secret():
    """ORAVI_SECRET, or the same derived fallback used on Vercel, or a local development default."""
    secret = os.environ.get("ORAVI_SECRET")
    if not secret:
        if os.environ.get("VERCEL") or os.environ.get("VERCEL_PROJECT_ID"):
            text = "oravi-demo|" + os.environ.get("VERCEL_PROJECT_ID", "") + "|" + os.environ.get("VERCEL_TEAM_ID", "")
            secret = hashlib.sha256(text.encode()).hexdigest()
        else:
            secret = "dev-only-change-me"
    return secret.encode("utf-8")


def _b64e(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text):
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode(text.encode("ascii") + pad.encode("ascii"))


def new_session():
    return {"csrf": secrets.token_urlsafe(16), "iat": int(CLOCK())}


def compact_session(session):
    """Drop expired or empty fields so the cookie stays small."""
    now = CLOCK()
    scanned = {}
    for key, val in (session.get("scanned") or {}).items():
        try:
            t, method = val[0], val[1]
        except (TypeError, IndexError, KeyError):
            continue
        if now - float(t) < SCAN_VALID_S:
            scanned[str(key)] = [float(t), method]
    verified = {}
    for key, val in (session.get("verified") or {}).items():
        t = val if isinstance(val, (int, float)) else (val[0] if val else 0)
        if now - float(t) < SCAN_VALID_S:
            verified[str(key)] = float(t)
    confirmed = {}
    for key, val in (session.get("confirmed") or {}).items():
        if isinstance(val, (int, float)) and now - float(val) < CONFIRM_VALID_S:
            confirmed[str(key)] = float(val)
    pin_tries = {str(k): int(v) for k, v in (session.get("pin_tries") or {}).items() if v}
    out = {"csrf": session.get("csrf") or secrets.token_urlsafe(16),
           "iat": int(session.get("iat") or CLOCK())}
    if session.get("uid") is not None:
        out["uid"] = session["uid"]
    if session.get("patient") is not None:
        out["patient"] = session["patient"]
    if scanned:
        out["scanned"] = scanned
    if verified:
        out["verified"] = verified
    if confirmed:
        out["confirmed"] = confirmed
    if session.get("ward_session"):
        out["ward_session"] = session["ward_session"]
    if session.get("flash"):
        out["flash"] = [list(item) for item in session["flash"]]
    if session.get("id_tries"):
        out["id_tries"] = int(session["id_tries"])
    if pin_tries:
        out["pin_tries"] = pin_tries
    session.clear()
    session.update(out)
    return session


def encode_session(session):
    compact_session(session)
    raw = json.dumps(session, separators=(",", ":"), sort_keys=True).encode("utf-8")
    sig = hmac.new(session_secret(), raw, hashlib.sha256).digest()
    return _b64e(raw) + "." + _b64e(sig)


def decode_session(token):
    """Return the session dict, or None if the cookie is missing, stale or has been tampered with."""
    if not token or token.count(".") != 1:
        return None
    try:
        raw_b64, sig_b64 = token.split(".", 1)
        raw = _b64d(raw_b64)
        expected = hmac.new(session_secret(), raw, hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64d(sig_b64)):
            return None
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or "csrf" not in data:
            return None
        iat = data.get("iat")
        if not isinstance(iat, (int, float)):
            return None
        now = CLOCK()
        if now - iat > SESSION_MAX_AGE or iat > now + 60:
            return None
        return data
    except (ValueError, json.JSONDecodeError, TypeError, binascii.Error):
        return None


def reset_ephemeral_state():
    """Clear leftover process-local state. Tests call this between requests to mimic a new serverless instance."""
    SESSIONS.clear()


def csrf_ok(session, token):
    expected = session.get("csrf") or ""
    got = token or ""
    if not expected or len(expected) != len(got):
        return False
    return hmac.compare_digest(expected, got)


def session_cookie(session, secure):
    return ("Set-Cookie",
            "sid=%s; HttpOnly; SameSite=Lax; Path=/; Max-Age=%d%s" % (
                encode_session(session), SESSION_MAX_AGE, "; Secure" if secure else ""))




def route(method, pattern, public=False, roles=None):
    def deco(fn):
        ROUTES.append((method, re.compile("^" + pattern + "$"), fn, public, roles))
        return fn
    return deco


class Redirect:
    def __init__(self, url):
        self.url = url


class Raw:
    def __init__(self, body, ctype="text/html; charset=utf-8", status=200):
        self.body, self.ctype, self.status = body, ctype, status


def esc(s):
    return html.escape("" if s is None else str(s), quote=True)


class Req:
    def __init__(self, method, path, query, form, session, con, base_url, referer):
        self.method, self.path, self.query, self.form = method, path, query, form
        self.session, self.con, self.base_url, self.referer = session, con, base_url, referer
        self.user = None
        uid = session.get("uid")
        if uid:
            row = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            self.user = dict(row) if row else None
        self.now = db.now(con)

    def f(self, key, default=""):
        return self.form.get(key, default).strip()

    def flash(self, msg, kind="ok"):
        self.session.setdefault("flash", []).append((kind, msg))

    @property
    def actor(self):
        return self.user or {"id": None, "name": "Not signed in", "role": "public"}

    # wristband scan state lives in the session and uses the real clock, not the demo clock
    def mark_scanned(self, pid, method):
        self.session.setdefault("scanned", {})[str(pid)] = [time.time(), method]
        self.session.setdefault("verified", {}).pop(str(pid), None)
        self.session.get("verified", {}).pop(pid, None)

    # ward session: one nurse, one ward, a fixed window that starts at sign-in
    def ward_session(self):
        """The active ward session for the signed-in person, or None. Records expiry the first time it is noticed."""
        ws = self.session.get("ward_session")
        if not ws:
            return None
        if not self.user or ws["uid"] != self.user["id"]:
            self.session.pop("ward_session", None)
            return None
        if CLOCK() >= ws["expires"]:
            self.session.pop("ward_session", None)
            db.audit(self.con, self.user, "ward_session_expired", None,
                     "%s, started %s, ended automatically after %d min" % (
                         ws["ward"], dt.datetime.fromtimestamp(ws["started"]).strftime("%H:%M:%S"), WARD_SESSION_S // 60))
            return None
        return ws

    def start_ward_session(self, ward):
        old = self.ward_session()
        if old:
            self.end_ward_session("replaced by a new session for " + ward)
        t = CLOCK()
        self.session["ward_session"] = {"uid": self.user["id"], "ward": ward, "started": t, "expires": t + WARD_SESSION_S}
        db.audit(self.con, self.user, "ward_session_start", None,
                 "%s, %d minute window, staff ID %s" % (ward, WARD_SESSION_S // 60, self.user.get("staff_id") or "none"))

    def end_ward_session(self, reason="ended by the nurse"):
        ws = self.session.pop("ward_session", None)
        if ws and self.user and ws["uid"] == self.user["id"] and CLOCK() < ws["expires"]:
            db.audit(self.con, self.user, "ward_session_end", None, "%s, %s" % (ws["ward"], reason))
        elif ws and self.user and ws["uid"] == self.user["id"]:
            db.audit(self.con, self.user, "ward_session_expired", None, "%s, ended automatically" % ws["ward"])

    # "Staff confirm who the patient is before a record shows": one confirmation per patient, per person
    def confirm_patient(self, pid):
        self.session.setdefault("confirmed", {})[str(pid)] = CLOCK()

    def patient_confirmed(self, pid):
        t = (self.session.get("confirmed") or {}).get(str(pid))
        return bool(t) and CLOCK() - float(t) < CONFIRM_VALID_S

    def scan_method(self, pid):
        t = (self.session.get("scanned") or {}).get(str(pid))
        return t[1] if t and time.time() - t[0] < SCAN_VALID_S else None

    def id_method(self, pid):
        """How the patient was identified, or None if scan plus two-identifier check is not current."""
        v = (self.session.get("verified") or {}).get(str(pid))
        m = self.scan_method(pid)
        return m if m and v and time.time() - float(v) < SCAN_VALID_S else None


# ---------------------------------------------------------------- HTML helpers

def chip(text, cls="grey"):
    return '<span class="chip %s">%s</span>' % (cls, esc(text))


def table(headers, rows, empty="Nothing here."):
    if not rows:
        return '<div class="empty">%s</div>' % esc(empty)
    head = "".join("<th>%s</th>" % esc(h) for h in headers)
    body = "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % c for c in r) for r in rows)
    return '<div class="scroll"><table><thead><tr>%s</tr></thead><tbody>%s</tbody></table></div>' % (head, body)


def form(req, action, inner, cls=""):
    return ('<form method="post" action="%s" class="%s"><input type="hidden" name="csrf" value="%s">%s</form>'
            % (esc(action), cls, esc(req.session["csrf"]), inner))


def when(s):
    """'2026-11-29 02:15:00' -> '29 Nov 02:15'."""
    if not s:
        return ""
    return db.parse(s).strftime("%d %b %H:%M")


def rel(req, s):
    if not s:
        return ""
    mins = int((db.parse(s) - req.now).total_seconds() // 60)
    a = abs(mins)
    txt = "%d min" % a if a < 90 else ("%d h" % round(a / 60.0) if a < 2880 else "%d days" % round(a / 1440.0))
    return "in " + txt if mins > 0 else ("now" if a == 0 else txt + " ago")


def when_rel(req, s):
    return '%s <span class="muted">(%s)</span>' % (esc(when(s)), esc(rel(req, s))) if s else ""


def age(dob, today):
    try:
        d = dt.datetime.strptime(dob, "%Y-%m-%d")
    except ValueError:
        return "?"
    return today.year - d.year - ((today.month, today.day) < (d.month, d.day))


def parse_local(s):
    """Value of <input type=datetime-local>, or None."""
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return dt.datetime.strptime(s, fmt)
        except (ValueError, TypeError):
            pass
    return None


def my_loops(con, user):
    """Open or escalated loops this person is expected to act on."""
    out = []
    for l in con.execute("SELECT * FROM loops WHERE status IN ('open','escalated') ORDER BY due_at").fetchall():
        if user["role"] == "charge":
            if l["status"] == "escalated" or l["owner_role"] in ("nurse", "charge"):
                out.append(l)
        elif l["owner_role"] == user["role"]:
            if l["owner_user_id"] and l["owner_user_id"] != user["id"]:
                continue
            if l["ward"] and user.get("ward") and l["ward"] != user["ward"]:
                continue
            out.append(l)
    return out


NAV = [("/", "Home", None), ("/loops", "Care loops", None), ("/terms", "Language engine", None),
       ("/identity", "Identity", ("records", "charge")), ("/register", "Register", ("records", "charge", "nurse")),
       ("/meds", "Formulary", None), ("/audit", "Audit", ("records", "charge")), ("/demo", "Demo clock", None)]


def ward_chip(req):
    """Visible countdown for the active ward session, with the button that ends it."""
    ws = req.ward_session() if req.user else None
    if not ws:
        return ""
    left = max(0, int(ws["expires"] - CLOCK()))
    mins = (left + 59) // 60
    return ('<div class="ward-chip" data-countdown="%d" data-ward="%s" role="status">'
            '<span class="dot" aria-hidden="true"></span>'
            '<span class="ward-name">%s</span><span class="sep" aria-hidden="true">·</span>'
            '<span class="ward-left"><span class="mins">%d</span> min left</span>'
            '%s</div>' % (left, esc(ws["ward"]), esc(ws["ward"]), mins,
                          form(req, "/ward/end", '<button class="ghost small">End ward session</button>', "end-form")))


def page(req, title, body, wide=False):
    nav = ""
    who = ""
    chip_html = ""
    if req.user:
        n = len(my_loops(req.con, req.user))
        for href, label, roles in NAV:
            if roles and req.user["role"] not in roles:
                continue
            badge = ' <span class="badge">%d</span>' % n if href == "/loops" and n else ""
            cur = ' class="cur" aria-current="page"' if req.path == href else ""
            nav += '<a href="%s"%s>%s%s</a>' % (href, cur, esc(label), badge)
        who = ('<span class="who"><span class="avatar" aria-hidden="true">%s</span>'
               '<span class="who-text"><strong>%s</strong><small>%s%s</small></span></span>'
               '<a class="signout" href="/logout">Sign out</a>' % (
                   esc(req.user["name"].split()[-1][:1]), esc(req.user["name"]), esc(careloop.ROLE_LABEL[req.user["role"]]),
                   " · " + esc(req.user["ward"]) if req.user.get("ward") else ""))
        chip_html = ward_chip(req)
    elif req.session.get("patient"):
        who = '<span class="who"><span class="who-text"><strong>Patient view</strong></span></span><a class="signout" href="/logout">Leave</a>'
    kinds = {"ok": "Done", "err": "Problem", "warn": "Check"}
    flashes = "".join('<div class="flash %s" role="%s"><strong>%s</strong> %s</div>' % (
        k, "alert" if k == "err" else "status", kinds.get(k, ""), esc(m)) for k, m in req.session.pop("flash", []))
    off = db.clock_offset(req.con)
    banner = ""
    if off:
        banner = ('<div class="demo">Demo clock is %s ahead of real time. Oravi time: %s. '
                  '<a href="/demo">Change</a></div>' % (esc(_span(off)), esc(req.now.strftime("%a %d %b %H:%M"))))
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<meta name="color-scheme" content="light">'
            '<title>%s · Oravi</title><link rel="stylesheet" href="/static/style.css">'
            '<script src="/static/app.js" defer></script></head><body>'
            '<a class="skip" href="#main">Skip to content</a>'
            '<header class="topbar"><div class="bar"><a class="brand" href="/"><span class="mark" aria-hidden="true"></span>Oravi</a>'
            '%s<div class="right">%s</div></div>'
            '<nav aria-label="Main">%s</nav></header>'
            '%s<main id="main" class="%s">%s<h1>%s</h1>%s</main>'
            '<footer>Fictional demonstration data only. Oravi supports staff checks and does not replace them. '
            'Staff confirm every action.</footer></body></html>'
            % (esc(title), chip_html, who, nav, banner, "wide" if wide else "", flashes, esc(title), body))


def _span(minutes):
    if minutes % 1440 == 0:
        return "%d day(s)" % (minutes // 1440)
    if minutes % 60 == 0:
        return "%d hour(s)" % (minutes // 60)
    return "%d min" % minutes


# ---------------------------------------------------------------- server


def form_fields(raw):
    """Parse an application/x-www-form-urlencoded body. If a key is sent more than once, keep the last non-empty value."""
    out = {}
    for key, vals in urllib.parse.parse_qs(raw, keep_blank_values=True).items():
        nonempty = [v for v in vals if (v or "").strip()]
        out[key] = nonempty[-1] if nonempty else (vals[-1] if vals else "")
    return out


def security_headers():
    return [("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"),
            ("Referrer-Policy", "same-origin"),
            ("Content-Security-Policy",
             "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; form-action 'self'")]


def respond(method, rawpath, headers, read_body):
    """Handle one request. Shared by the built-in server and the WSGI entry point.

    headers needs .get(name); read_body() returns (length, reader). Returns (status, ctype, body, extra headers).
    """
    parsed = urllib.parse.urlsplit(rawpath)
    path = parsed.path
    if path.startswith("/static/") and path[8:] in STATIC_FILES:
        with open(os.path.join(STATIC_DIR, path[8:]), "rb") as fh:
            return 200, STATIC_FILES[path[8:]], fh.read(), []
    query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
    form = {}
    if method == "POST":
        length, reader = read_body()
        if length > 200000:
            return 413, "text/plain", "Too large", []
        raw = reader().decode("utf-8", "replace")
        form = form_fields(raw)

    cookie = http.cookies.SimpleCookie(headers.get("Cookie") or "")
    raw_sid = cookie["sid"].value if "sid" in cookie else ""
    session = decode_session(raw_sid) or new_session()
    extra = []
    scheme = (headers.get("X-Forwarded-Proto") or "http").split(",")[0].strip()
    secure = scheme == "https"
    base_url = os.environ.get("ORAVI_BASE_URL") or "%s://%s" % (scheme, headers.get("X-Forwarded-Host") or headers.get("Host") or "localhost:8000")
    back = "/"
    ref = headers.get("Referer")
    if ref:
        u = urllib.parse.urlsplit(ref)
        if u.path.startswith("/") and not u.path.startswith("//"):
            back = u.path + ("?" + u.query if u.query else "")

    with LOCK:
        con = db.connect()
        try:
            careloop.sweep(con)
            con.commit()
            req = Req(method, path, query, form, session, con, base_url.rstrip("/"), back)
            result = Handler._dispatch(req)
            con.commit()
        except (actions.ActionError, careloop.LoopError) as e:
            # Actions validate before they write, so committing keeps only the audit entry
            # (for example a blocked medication mismatch), which we want to keep.
            con.commit()
            session.setdefault("flash", []).append(("err", str(e)))
            result = Redirect(back if method == "POST" else "/")
        except Exception:
            con.rollback()
            traceback.print_exc()
            result = Raw("<h1>Something went wrong</h1><p>Nothing was saved. <a href='/'>Back to home</a></p>", status=500)
        finally:
            con.close()

    extra.append(session_cookie(session, secure))
    if isinstance(result, Redirect):
        return 303, "text/plain", "", extra + [("Location", result.url)]
    if isinstance(result, Raw):
        return result.status, result.ctype, result.body, extra
    return 200, "text/html; charset=utf-8", result, extra


def wsgi(environ, start_response):
    """WSGI entry point (used on Vercel). The built-in server above is still what `python app.py` runs."""
    headers = {}
    for k, v in environ.items():
        if k.startswith("HTTP_"):
            headers[k[5:].replace("_", "-").title()] = v
    headers.setdefault("Host", environ.get("HTTP_HOST", ""))
    if environ.get("CONTENT_TYPE"):
        headers.setdefault("Content-Type", environ["CONTENT_TYPE"])
    length = int(environ.get("CONTENT_LENGTH") or 0)
    if not length and environ.get("CONTENT_LENGTH"):
        length = int(environ.get("CONTENT_LENGTH") or 0)
    rawpath = environ.get("PATH_INFO", "/") + ("?" + environ["QUERY_STRING"] if environ.get("QUERY_STRING") else "")
    status, ctype, body, extra = respond(environ["REQUEST_METHOD"], rawpath, headers,
                                         lambda: (length, lambda: environ["wsgi.input"].read(length)))
    if isinstance(body, str):
        body = body.encode("utf-8")
    start_response("%d %s" % (status, http.HTTPStatus(status).phrase),
                   [("Content-Type", ctype), ("Content-Length", str(len(body)))] + security_headers() + extra)
    return [body]



class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "Oravi"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if os.environ.get("ORAVI_LOG"):
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def _handle(self, method):
        def read_body():
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            return length, (lambda: self.rfile.read(length))
        status, ctype, body, headers = respond(method, self.path, self.headers, read_body)
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in security_headers() + headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    @staticmethod
    def _dispatch(req):
        if req.method == "POST" and not csrf_ok(req.session, req.form.get("csrf")):
            return Raw("<h1>Form expired</h1><p><a href='/'>Go back and try again</a></p>", status=403)
        for method, rx, fn, public, roles in ROUTES:
            m = rx.match(req.path)
            if not m or method != req.method:
                continue
            if not public and not req.user:
                return Redirect("/login?next=" + urllib.parse.quote(req.path))
            if roles and req.user["role"] not in roles:
                return Raw(page(req, "Not available for your role",
                                "<p>This page is for: %s.</p>" % esc(", ".join(careloop.ROLE_LABEL[r] for r in roles))),
                           status=403)
            return fn(req, *m.groups())
        return Raw(page(req, "Page not found", "<p><a href='/'>Back to home</a></p>"), status=404)


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    # On Windows, address reuse lets two programs listen on one port and the browser may reach
    # the wrong one. Turn it off there so a busy port is reported instead.
    allow_reuse_address = os.name != "nt"


def serve(host="0.0.0.0", port=8765):
    return Server((host, port), Handler)
