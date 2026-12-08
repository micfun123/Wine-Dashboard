"""Wine cellar dashboard: stdlib web server + Claude lookups, cached in data.json.

Run:  ANTHROPIC_API_KEY=... python server.py   then open http://127.0.0.1:8000
"""
import ipaddress
import json
import os
import socket
import threading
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
drink_from / drink_to are calendar years. Keep text fields short (one or two sentences).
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


def add_wine(name: str, vintage: str, qty: int, location: str = "Cellar") -> dict:
    """Add bottles. Only calls Claude the first time a name+vintage is seen."""
    key = key_of(name, vintage)
    with LOCK:
        cached = key in load()
    info = None if cached else lookup(name, vintage)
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

    def is_local(self):
        return ipaddress.ip_address(self.client_address[0]).is_loopback

    def do_GET(self):
        path = urlsplit(self.path).path
        # Other devices on the network only get the read-only guest menu
        if not self.is_local() and path not in GUEST_PATHS:
            return self.send_json(403, {"error": "guests can only view /guest"})
        if path == "/api/wines":
            with LOCK:
                return self.send_json(200, list(load().values()))
        if path == "/api/menu":  # in-stock wines without counts or storage location
            with LOCK:
                wines = [w for w in load().values() if w["qty"] > 0]
            return self.send_json(200, [{k: w[k] for k in ("name", "vintage", "info")} for w in wines])
        if path == "/guest":
            self.path = "/guest.html"
        super().do_GET()

    def do_POST(self):
        if not self.is_local():
            return self.send_json(403, {"error": "read-only for guests"})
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
                return self.send_json(200, add_wine(name, vintage, qty, location))
            if self.path == "/api/qty":
                return self.send_json(200, set_qty(str(body["key"]), qty))
            if self.path == "/api/location":
                return self.send_json(200, set_location(str(body["key"]), location))
            self.send_json(404, {"error": "not found"})
        except (ValueError, KeyError, TypeError) as e:
            self.send_json(400, {"error": str(e)})
        except Exception as e:  # API/network errors: report to the page instead of dropping the connection
            self.send_json(502, {"error": str(e)})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    host = os.environ.get("HOST", "127.0.0.1")  # HOST=0.0.0.0 lets guests on your Wi-Fi open /guest
    print(f"Wine dashboard on http://127.0.0.1:{port}")
    if host == "0.0.0.0":
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # UDP connect sends nothing; it just picks the LAN interface
            print(f"Guest menu for your Wi-Fi: http://{s.getsockname()[0]}:{port}/guest")
    ThreadingHTTPServer((host, port), Handler).serve_forever()
