"""Wine cellar dashboard: stdlib web server + Claude lookups, cached in data.json.

Run:  ANTHROPIC_API_KEY=... python server.py   then open http://127.0.0.1:8000
"""
import hashlib
import hmac
import ipaddress
import json
import os
import socket
import threading
import time
from http.cookies import CookieError, SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import anthropic
from pydantic import BaseModel

ROOT = Path(__file__).parent
DATA = Path(os.environ.get("WINE_DATA", ROOT / "data.json"))
LOCK = threading.Lock()


class WineInfo(BaseModel):
    producer: str
    country: str
    region: str
    grapes: str
    style: Literal["Red", "White", "Rosé", "Sparkling", "Dessert", "Fortified", "Orange"]
    drink_from: int
    drink_to: int
    peak: str
    alcohol: str
    price_estimate: str
    critic_score: str
    serving_temp: str
    decant: str
    tasting_notes: str
    food_pairing: str


PROMPT = """Look up this wine and fill in every field: {name}, vintage {vintage}.
Use web search for the drinking window, critic scores and price where you can.
drink_from / drink_to are calendar years. price_estimate is the typical UK retail price of one
bottle in GBP, written like "£45". Keep text fields short (one or two sentences).
If something is unknown, give your best estimate and say "est." in that field."""


def lookup(name: str, vintage: str) -> dict:
    resp = anthropic.Anthropic().beta.messages.parse(
        model="claude-haiku-5-5",
        max_tokens=16000,
        output_config={"effort": "low"},
        # Haiku takes the basic web search tool; the _20260209 variant is Sonnet/Opus+ only
        tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}],
        output_format=WineInfo,
        messages=[{"role": "user", "content": PROMPT.format(name=name, vintage=vintage)}],
    )
    if resp.parsed_output is None:
        raise RuntimeError(f"Lookup failed (stop_reason={resp.stop_reason})")
    return resp.parsed_output.model_dump()


def load() -> dict:
    return json.loads(DATA.read_text()) if DATA.exists() else {}


def save(wines: dict) -> None:
    tmp = DATA.with_suffix(".tmp")  # write-then-rename so a crash can't truncate the cellar
    tmp.write_text(json.dumps(wines, indent=2, ensure_ascii=False))
    tmp.replace(DATA)


def key_of(name: str, vintage: str) -> str:
    return f"{' '.join(name.lower().split())}|{vintage.strip().upper()}"


LOCATIONS = ("Cellar", "Fridge")
GUEST_PATHS = {"/guest", "/guest.html", "/menu.js", "/menu.css", "/api/menu"}
LOGIN_PATHS = {"/login", "/login.html"}
# With a password set, everything except the guest menu needs a login cookie.
# Without one, only this computer (not via a proxy) gets the admin side.
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
SESSION_DAYS = 30


def session_token(expires: int) -> str:
    # keyed on the password, so changing it logs everyone out
    key = hashlib.sha256(b"wine-session:" + ADMIN_PASSWORD.encode()).digest()
    return f"{expires}.{hmac.new(key, str(expires).encode(), 'sha256').hexdigest()}"


def valid_session(cookie_header: str) -> bool:
    try:
        token = SimpleCookie(cookie_header or "").get("session")
    except CookieError:
        return False
    if not token:
        return False
    expires = token.value.partition(".")[0]
    return expires.isdigit() and int(expires) > time.time() and hmac.compare_digest(token.value, session_token(int(expires)))


def check_manual(info) -> dict:
    """Validate details typed in by hand (instead of a Claude lookup)."""
    if not isinstance(info, dict):
        raise ValueError("info must be an object")
    wine = WineInfo.model_validate(info).model_dump()  # pydantic's ValidationError is a ValueError
    for field, value in wine.items():
        if isinstance(value, str):
            wine[field] = value.strip()
            if len(wine[field]) > 1000:
                raise ValueError(f"{field} is too long (max 1000 characters)")
    if not wine["country"]:
        raise ValueError("country is required")
    if not 1800 <= wine["drink_from"] <= wine["drink_to"] <= 2200:
        raise ValueError("drink window must be years with 'from' no later than 'to'")
    return wine


def add_wine(name: str, vintage: str, qty: int, location: str = "Cellar", manual: dict | None = None) -> dict:
    """Add bottles. A new wine gets the hand-entered details, or else one Claude lookup."""
    key = key_of(name, vintage)
    with LOCK:
        cached = key in load()
    info = None if cached else (manual or lookup(name, vintage))
    with LOCK:
        wines = load()
        if key in wines:
            if wines[key]["qty"] == 0:  # restocking a finished wine: put it where the form says
                wines[key]["location"] = location
            wines[key]["qty"] += qty
        else:
            wines[key] = {"key": key, "name": name, "vintage": vintage, "qty": qty, "info": info,
                          "location": location}
        save(wines)
        return wines[key]


def set_location(key: str, location: str) -> dict:
    with LOCK:
        wines = load()
        wines[key]["location"] = location
        save(wines)
        return wines[key]


def set_qty(key: str, qty: int) -> dict:
    with LOCK:
        wines = load()
        wines[key]["qty"] = qty  # kept at 0 rather than deleted so the lookup stays cached
        save(wines)
        return wines[key]


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(ROOT / "static"), **kw)

    def send_json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, to, cookie=None):
        self.send_response(303)
        self.send_header("Location", to)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def is_local(self):
        # a reverse proxy or tunnel connects from loopback too, so proxied requests never count as local
        proxied = self.headers.get("X-Forwarded-For") or self.headers.get("X-Real-IP")
        return ipaddress.ip_address(self.client_address[0]).is_loopback and not proxied

    def is_admin(self):
        return valid_session(self.headers.get("Cookie")) if ADMIN_PASSWORD else self.is_local()

    def cookie(self, value, max_age):
        # Cloudflare reaches nginx over http, so its CF-Visitor header carries the visitor's real scheme
        https = self.headers.get("X-Forwarded-Proto") == "https" or '"https"' in self.headers.get("CF-Visitor", "")
        secure = "; Secure" if https else ""
        return f"session={value}; Max-Age={max_age}; Path=/; HttpOnly; SameSite=Lax{secure}"

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in LOGIN_PATHS:
            if not ADMIN_PASSWORD or self.is_admin():
                return self.redirect("/")
            self.path = "/login.html"
            return super().do_GET()
        if path not in GUEST_PATHS and not self.is_admin():
            if path.startswith("/api/"):
                return self.send_json(401, {"error": "please log in"})
            if ADMIN_PASSWORD:
                return self.redirect("/login")
            return self.send_json(403, {"error": "guests can only view /guest"})
        if path == "/api/wines":
            with LOCK:
                return self.send_json(200, list(load().values()))
        if path == "/api/menu":  # in-stock, ready-to-drink wines without counts or storage location
            year = time.localtime().tm_year
            with LOCK:
                wines = [w for w in load().values()
                         if w["qty"] > 0 and w["info"]["drink_from"] <= year <= w["info"]["drink_to"]]
            return self.send_json(200, [{k: w[k] for k in ("name", "vintage", "info")} for w in wines])
        if path == "/guest":
            self.path = "/guest.html"
        super().do_GET()

    def do_POST(self):
        if self.path == "/api/logout":
            return self.redirect("/login", self.cookie("", 0))
        if self.path == "/api/login":
            return self.login()
        if not self.is_admin():
            return self.send_json(401 if ADMIN_PASSWORD else 403, {"error": "please log in"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            qty = int(body.get("qty", 1))
            location = body.get("location", "Cellar")
            if not 0 <= qty <= 10000:
                raise ValueError("qty must be 0-10000")
            if location not in LOCATIONS:
                raise ValueError(f"location must be one of {LOCATIONS}")
            if self.path == "/api/wines":
                name, vintage = str(body["name"]).strip(), str(body.get("vintage") or "NV").strip()
                if not name or len(name) > 200 or len(vintage) > 10 or qty < 1:
                    raise ValueError("need a name (≤200 chars), vintage (≤10 chars) and qty ≥ 1")
                manual = check_manual(body["info"]) if body.get("info") is not None else None
                return self.send_json(200, add_wine(name, vintage, qty, location, manual))
            if self.path == "/api/qty":
                return self.send_json(200, set_qty(str(body["key"]), qty))
            if self.path == "/api/location":
                return self.send_json(200, set_location(str(body["key"]), location))
            self.send_json(404, {"error": "not found"})
        except (ValueError, KeyError, TypeError) as e:
            self.send_json(400, {"error": str(e)})
        except Exception as e:  # API/network errors: report to the page instead of dropping the connection
            # not 502: Cloudflare swaps an origin 502's body for its own page, hiding this message
            print(f"lookup/update failed: {e!r}", flush=True)
            self.send_json(500, {"error": f"{type(e).__name__}: {e}"})

    def login(self):
        if not ADMIN_PASSWORD:
            return self.send_json(400, {"error": "login is not enabled (set ADMIN_PASSWORD)"})
        try:
            given = str(json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 4096)))["password"])
        except (ValueError, KeyError, TypeError):
            return self.send_json(400, {"error": "password required"})
        if not hmac.compare_digest(given.encode(), ADMIN_PASSWORD.encode()):
            time.sleep(1)  # slows down password guessing
            return self.send_json(401, {"error": "That password isn't right."})
        expires = int(time.time()) + SESSION_DAYS * 86400
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Set-Cookie", self.cookie(session_token(expires), SESSION_DAYS * 86400))
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    host = os.environ.get("HOST", "127.0.0.1")  # HOST=0.0.0.0 lets guests on your Wi-Fi open /guest
    print(f"Wine dashboard on http://127.0.0.1:{port}")
    if host == "0.0.0.0":
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # UDP connect sends nothing; it just picks the LAN interface
            print(f"Guest menu for your Wi-Fi: http://{s.getsockname()[0]}:{port}/guest")
    ThreadingHTTPServer((host, port), Handler).serve_forever()
