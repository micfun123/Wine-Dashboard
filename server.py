"""Wine cellar dashboard: stdlib web server + Claude lookups, cached in data.json.

Run:  ANTHROPIC_API_KEY=... python server.py   then open http://127.0.0.1:8000
"""
import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import os
import re
import socket
import threading
import time
from http.cookies import CookieError, SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import anthropic
from pydantic import BaseModel, Field, ValidationError

ROOT = Path(__file__).parent
DATA = Path(os.environ.get("WINE_DATA", ROOT / "data.json"))
LOCK = threading.Lock()


class WineInfo(BaseModel):
    # Each description is the field's format rule; Claude sees them in the output schema.
    # (Length limits like max_length can't go in the schema: the SDK would enforce them afterwards and fail the lookup.)
    producer: str = Field(description='Producer name only, e.g. "Château Lynch-Bages". No notes or alternatives.')
    country: str = Field(description='Country name in English, e.g. "France".')
    region: str = Field(description='Region, then sub-region if any, e.g. "Bordeaux – Pauillac" or "Marlborough". No notes.')
    grapes: str = Field(description='Grape varieties, comma-separated, largest share first, e.g. "Merlot, Cabernet Franc". No percentages.')
    style: Literal["Red", "White", "Rosé", "Sparkling", "Dessert", "Fortified", "Orange"]
    drink_from: int = Field(description="First year it is good to drink, e.g. 2026.")
    drink_to: int = Field(description="Last year it will still be good, e.g. 2032.")
    peak: str = Field(description='Best year or range, e.g. "2028" or "2028–2032". Years only.')
    alcohol: str = Field(description='One value, e.g. "13.5%".')
    price_estimate: str = Field(description='Typical UK retail price of one bottle, e.g. "£45". One amount, no range.')
    critic_score: str = Field(description='One published score out of 100, e.g. "93/100". Empty string "" if no score is published for this wine. Never write an explanation.')
    serving_temp: str = Field(description='e.g. "16–18°C".')
    decant: str = Field(description='"No", or a time, e.g. "1 hour".')
    tasting_notes: str = Field(description="One sentence, at most 20 words.")
    food_pairing: str = Field(description='Two to four foods, comma-separated, e.g. "Roast lamb, beef stew, hard cheese".')


PROMPT = """Look up this wine and fill in every field: {name}, vintage {vintage}.
First find the producer's official website and read its page for this wine (its tech sheet or fact sheet, if there is one):
trust it for grapes, region, style, tasting notes, pairing and the drinking window.
Then use web search for critic scores and current price, which producers don't publish.
Follow each field's format exactly: just the value, with no notes, sources, caveats or "est.".
If you can't find something, give your best estimate in the same format (except critic_score, which stays empty)."""


class ScannedWine(BaseModel):
    name: str
    vintage: str
    qty: int
    location: Literal["Cellar", "Fridge"]
    unsure: bool


class ScannedForm(BaseModel):
    wines: list[ScannedWine]


SCAN_PROMPT = """This is a photo of a printed wine intake form, filled in by hand. Each numbered row has:
wine name (and producer), vintage (one digit per box, or "NV"), number of bottles, and two tick boxes,
Cellar and Fridge. The image may be rotated or upside down.

Return one wine for every row that has writing in it, in row order:
- name: the wine as written, including the producer if given. Fix obvious misspellings of well-known wines.
- vintage: the four-digit year, or "NV" if it says NV or is blank.
- qty: the number of bottles, or 1 if blank.
- location: "Fridge" only if the Fridge box is ticked, otherwise "Cellar".
- unsure: true if anything in the row was hard to read, or if you corrected the spelling.
Skip empty rows and rows that are crossed out. Ignore the printed headings and the date."""


LABEL_PROMPT = """This is a photo of one or more wine bottles. Read each different wine's label and return one wine per label:
- name: producer and wine as a merchant would list it, e.g. "Château Talbot" or "Cloudy Bay Sauvignon Blanc".
  If the front only names a grape and region, add the producer or bottler from the small print.
- vintage: the four-digit year on the label, or "NV" if there isn't one.
- qty: how many bottles of that wine are in the photo.
- location: "Cellar".
- unsure: true if the label was hard to read or you had to guess any part of the name.
Return no wines if there is no wine label in the photo."""


def read_form(jpeg_b64: str, prompt: str = SCAN_PROMPT) -> list[dict]:
    """Read a photo into wines to add: an intake form (straightened in the browser by scan.js) or, with LABEL_PROMPT, bottle labels."""
    resp = anthropic.Anthropic().beta.messages.parse(
        model="claude-haiku-5-5",
        max_tokens=8000,
        output_format=ScannedForm,
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": jpeg_b64}},
            {"type": "text", "text": prompt},
        ]}],
    )
    if resp.parsed_output is None:
        raise RuntimeError(f"Could not read the photo (stop_reason={resp.stop_reason})")
    return [w.model_dump() for w in resp.parsed_output.wines]


def check_jpeg(data: str) -> str:
    """Validate an uploaded image: base64 of a JPEG under Claude's 5MB image limit."""
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("That photo couldn’t be read. Please try another.") from None
    if not raw.startswith(b"\xff\xd8"):
        raise ValueError("The photo must be a JPEG.")
    if len(raw) > 5_000_000:
        raise ValueError("The photo is too large (5 MB at most).")
    return data


def lookup(name: str, vintage: str) -> dict:
    resp = anthropic.Anthropic().beta.messages.parse(
        model="claude-haiku-5-5",
        max_tokens=16000,
        output_config={"effort": "low"},
        # Haiku takes the basic web search tool; the _20260209 variant is Sonnet/Opus+ only
        tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 3},
               # fetch reads the producer's page itself, not just a search snippet; capped to keep each lookup cheap
               {"type": "web_fetch_20250910", "name": "web_fetch", "max_uses": 2, "max_content_tokens": 15000}],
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
        raise ValueError("The wine details couldn’t be read.")
    try:
        wine = WineInfo.model_validate(info).model_dump()
    except ValidationError as e:  # name the fields in plain words instead of pydantic's report
        fields = dict.fromkeys(str(err["loc"][0]).replace("_", " ") for err in e.errors() if err["loc"])
        raise ValueError(f"Please check these details: {', '.join(fields)}.") from None
    for field, value in wine.items():
        if isinstance(value, str):
            wine[field] = value.strip()
            if len(wine[field]) > 1000:
                raise ValueError(f"{field.replace('_', ' ').capitalize()} is too long (1,000 characters at most).")
    if not wine["country"]:
        raise ValueError("Please enter a country.")
    if not 1800 <= wine["drink_from"] <= wine["drink_to"] <= 2200:
        raise ValueError("Enter the drink window as years, with “drink from” no later than “drink by”.")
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

    def end_headers(self):
        # Browsers must check for a newer copy each time (cheap: unchanged files get a 304), otherwise
        # Cloudflare's default 4h browser cache keeps old scripts running against a newly deployed page
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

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
                return self.send_json(401, {"error": "Please sign in."})
            if ADMIN_PASSWORD:
                return self.redirect("/login")
            return self.send_json(403, {"error": "Guests can only view the wine list."})
        if path == "/api/wines":
            with LOCK:
                return self.send_json(200, list(load().values()))
        if path == "/api/menu":  # in-stock wines without counts or storage location
            with LOCK:
                wines = [w for w in load().values() if w["qty"] > 0]
            return self.send_json(200, [{k: w[k] for k in ("name", "vintage", "info")} for w in wines])
        if path == "/guest":
            self.path = "/guest.html"
        if not self.send_page():
            super().do_GET()

    def send_page(self) -> bool:
        """Send an HTML page with its local scripts and styles linked as name.js?v=<mtime>.

        Cloudflare tells browsers to keep .js/.css for 4 hours whatever we send, so a changed file
        needs a new URL or a fresh page would run yesterday's script against it."""
        page = Path(self.translate_path(self.path))
        if page.is_dir():
            page /= "index.html"
        if page.suffix != ".html" or not page.is_file():
            return False

        def versioned(m):
            f = Path(self.directory) / m[2]
            return f'{m[1]}="{m[2]}?v={int(f.stat().st_mtime)}"' if f.is_file() else m[0]

        body = re.sub(r'(src|href)="([\w.-]+\.(?:js|css))"', versioned, page.read_text()).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        return True

    def do_POST(self):
        if self.path == "/api/logout":
            return self.redirect("/login", self.cookie("", 0))
        if self.path == "/api/login":
            return self.login()
        if not self.is_admin():
            return self.send_json(401 if ADMIN_PASSWORD else 403, {"error": "Please sign in."})
        length = int(self.headers.get("Content-Length") or 0)
        if length > 8_000_000:  # a scanned form is well under this once base64-encoded
            return self.send_json(413, {"error": "That file is too large."})
        try:
            body = json.loads(self.rfile.read(length))
            if self.path == "/api/scan":
                return self.send_json(200, {"wines": read_form(check_jpeg(str(body.get("image", ""))))})
            if self.path == "/api/label":
                return self.send_json(200, {"wines": read_form(check_jpeg(str(body.get("image", ""))), LABEL_PROMPT)})
            qty = int(body.get("qty", 1))
            location = body.get("location", "Cellar")
            if not 0 <= qty <= 10000:
                raise ValueError("Bottles must be between 0 and 10,000.")
            if location not in LOCATIONS:
                raise ValueError(f"Stored in must be {' or '.join(LOCATIONS)}.")
            if self.path == "/api/wines":
                name, vintage = str(body["name"]).strip(), str(body.get("vintage") or "NV").strip()
                if not name or len(name) > 200 or len(vintage) > 10 or qty < 1:
                    raise ValueError("Enter a wine name (200 characters at most), a vintage (10 characters at most) and at least 1 bottle.")
                manual = check_manual(body["info"]) if body.get("info") is not None else None
                return self.send_json(200, add_wine(name, vintage, qty, location, manual))
            if self.path == "/api/qty":
                return self.send_json(200, set_qty(str(body["key"]), qty))
            if self.path == "/api/location":
                return self.send_json(200, set_location(str(body["key"]), location))
            self.send_json(404, {"error": "Not found."})
        except KeyError as e:
            self.send_json(400, {"error": f"Missing {e.args[0]}."})
        except (ValueError, TypeError) as e:
            self.send_json(400, {"error": str(e)})
        except Exception as e:  # API/network errors: report to the page instead of dropping the connection
            # not 502: Cloudflare swaps an origin 502's body for its own page, hiding this message
            print(f"lookup/update failed: {e!r}", flush=True)
            self.send_json(500, {"error": "Something went wrong. Please try again in a moment."})

    def login(self):
        if not ADMIN_PASSWORD:
            return self.send_json(400, {"error": "Sign-in isn’t set up on this server."})
        try:
            given = str(json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 4096)))["password"])
        except (ValueError, KeyError, TypeError):
            return self.send_json(400, {"error": "Please enter your password."})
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
