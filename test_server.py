"""Checks the cache: a repeat name+vintage must not call Claude again."""
import os, tempfile, unittest
from pathlib import Path

os.environ["WINE_DATA"] = str(Path(tempfile.mkdtemp()) / "data.json")
import server

FAKE = dict(producer="P", country="France", region="Bordeaux", grapes="Merlot", style="Red",
            drink_from=2020, drink_to=2035, peak="2028", alcohol="13.5%", price_estimate="£50",
            critic_score="95", serving_temp="17°C", decant="1h", tasting_notes="t", food_pairing="f")


class CacheTest(unittest.TestCase):
    def test_lookup_once_per_wine(self):
        calls = []
        server.lookup = lambda n, v: calls.append((n, v)) or FAKE
        server.add_wine("Château Test", "2015", 2)
        w = server.add_wine("  château   TEST ", "2015", 3)  # same wine, messy input
        self.assertEqual(len(calls), 1)
        self.assertEqual(w["qty"], 5)
        server.set_qty(w["key"], 0)
        server.add_wine("Château Test", "2015", 1)  # drunk then rebought: still cached
        server.add_wine("Château Test", "2016", 1)  # new vintage: new lookup
        self.assertEqual(len(calls), 2)

    def test_location(self):
        server.lookup = lambda n, v: FAKE
        w = server.add_wine("Loc Test", "2010", 1, "Fridge")
        self.assertEqual(w["location"], "Fridge")
        self.assertEqual(server.add_wine("Loc Test", "2010", 1)["location"], "Fridge")  # top-up doesn't move it
        server.set_location(w["key"], "Cellar")
        server.set_qty(w["key"], 0)
        self.assertEqual(server.add_wine("Loc Test", "2010", 1, "Fridge")["location"], "Fridge")  # restock


class GuestTest(unittest.TestCase):
    """A device on the network may only read the guest menu."""

    def test_remote_is_read_only(self):
        import json, threading, urllib.request, urllib.error
        from http.server import ThreadingHTTPServer

        class Remote(server.Handler):
            def is_local(self): return False
            def log_message(self, *a): pass

        server.lookup = lambda n, v: FAKE
        server.add_wine("Guest Test", "2001", 2)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Remote)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_port}"

        def code(path, data=None):
            try:
                return urllib.request.urlopen(base + path, data).status
            except urllib.error.HTTPError as e:
                return e.code

        self.assertEqual(code("/guest"), 200)
        self.assertEqual(code("/menu.js"), 200)
        for path in ("/", "/index.html", "/api/wines", "/guest/../index.html"):
            self.assertEqual(code(path), 403, path)
        self.assertEqual(code("/api/qty", b'{"key":"x","qty":5}'), 403)
        menu = json.load(urllib.request.urlopen(base + "/api/menu"))
        self.assertTrue(menu and all(set(w) == {"name", "vintage", "info"} for w in menu))
        httpd.shutdown()


if __name__ == "__main__":
    unittest.main()
