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

    def test_every_lookup_field_has_a_format_rule(self):
        props = server.WineInfo.model_json_schema()["properties"]
        self.assertEqual([k for k, v in props.items() if "description" not in v and "enum" not in v], [])

    def test_location(self):
        server.lookup = lambda n, v: FAKE
        w = server.add_wine("Loc Test", "2010", 1, "Fridge")
        self.assertEqual(w["location"], "Fridge")
        self.assertEqual(server.add_wine("Loc Test", "2010", 1)["location"], "Fridge")  # top-up doesn't move it
        server.set_location(w["key"], "Cellar")
        server.set_qty(w["key"], 0)
        self.assertEqual(server.add_wine("Loc Test", "2010", 1, "Fridge")["location"], "Fridge")  # restock


class ManualTest(unittest.TestCase):
    def test_manual_details_skip_lookup(self):
        server.lookup = lambda n, v: self.fail("should not call Claude")
        w = server.add_wine("Hand Typed", "2019", 2, "Cellar", server.check_manual(dict(FAKE, region="  Rioja  ")))
        self.assertEqual(w["info"]["region"], "Rioja")
        self.assertEqual(server.add_wine("Hand Typed", "2019", 1)["qty"], 3)  # now cached

    def test_manual_details_validated(self):
        for bad in (dict(FAKE, drink_from=2040, drink_to=2030), dict(FAKE, style="Blue"),
                    dict(FAKE, country=" "), dict(FAKE, drink_to="soon"), "not an object"):
            with self.assertRaises(ValueError):
                server.check_manual(bad)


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
            self.assertIn(code(path), (401, 403), path)
        self.assertEqual(code("/api/qty", b'{"key":"x","qty":5}'), 403)
        menu = json.load(urllib.request.urlopen(base + "/api/menu"))
        self.assertTrue(menu and all(set(w) == {"name", "vintage", "info"} for w in menu))
        httpd.shutdown()


class LoginTest(unittest.TestCase):
    def setUp(self):
        import threading
        from http.server import ThreadingHTTPServer

        class Quiet(server.Handler):
            def log_message(self, *a): pass

        server.lookup = lambda n, v: FAKE
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        server.ADMIN_PASSWORD = ""

    def req_body(self, method, path):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port)
        c.request(method, path)
        r = c.getresponse()
        return r, r.read().decode()

    def req(self, method, path, body=None, headers=None):
        import http.client, json
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port)
        c.request(method, path, json.dumps(body) if body is not None else None, headers or {})
        r = c.getresponse()
        r.read()
        return r

    def test_cookie_login(self):
        server.ADMIN_PASSWORD = "correct horse"
        self.assertEqual(self.req("GET", "/").getheader("Location"), "/login")
        self.assertEqual(self.req("GET", "/api/wines").status, 401)
        self.assertEqual(self.req("POST", "/api/qty", {"key": "x", "qty": 1}).status, 401)
        self.assertEqual(self.req("GET", "/guest").status, 200)
        self.assertEqual(self.req("GET", "/login").status, 200)
        self.assertEqual(self.req("POST", "/api/login", {"password": "wrong"}).status, 401)

        r = self.req("POST", "/api/login", {"password": "correct horse"}, {"X-Forwarded-Proto": "https"})
        self.assertEqual(r.status, 200)
        cookie = r.getheader("Set-Cookie")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("Secure", cookie)
        cf = self.req("POST", "/api/login", {"password": "correct horse"}, {"CF-Visitor": '{"scheme":"https"}'})
        self.assertIn("Secure", cf.getheader("Set-Cookie"))
        jar = {"Cookie": cookie.split(";")[0]}
        self.assertEqual(self.req("GET", "/", headers=jar).status, 200)
        self.assertEqual(self.req("GET", "/api/wines", headers=jar).status, 200)
        self.assertEqual(self.req("GET", "/login", headers=jar).getheader("Location"), "/")

        forged = {"Cookie": "session=99999999999." + "0" * 64}
        self.assertEqual(self.req("GET", "/api/wines", headers=forged).status, 401)
        server.ADMIN_PASSWORD = "changed"  # changing the password logs everyone out
        self.assertEqual(self.req("GET", "/api/wines", headers=jar).status, 401)

    def test_scan_upload(self):
        import base64, http.client
        for path, prompt in (("/api/scan", server.SCAN_PROMPT), ("/api/label", server.LABEL_PROMPT)):
            server.ADMIN_PASSWORD = ""
            seen = []
            server.read_form = lambda b64, p=server.SCAN_PROMPT: seen.append((b64, p)) or [
                {"name": "Bollinger RD", "vintage": "2008", "qty": 1, "location": "Fridge", "unsure": False}]
            jpeg = base64.b64encode(b"\xff\xd8\xff\xe0 fake jpeg").decode()
            r = self.req("POST", path, {"image": jpeg})
            self.assertEqual(r.status, 200, path)
            self.assertEqual(seen, [(jpeg, prompt)])  # each endpoint asks Claude its own question
            png = base64.b64encode(b"\x89PNG\r\n").decode()
            for bad in ({"image": png}, {"image": "not base64!"}, {}):
                self.assertEqual(self.req("POST", path, bad).status, 400, (path, bad))
            c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port)  # announce a huge upload
            c.putrequest("POST", path)
            c.putheader("Content-Length", "9000000")
            c.endheaders()
            self.assertEqual(c.getresponse().status, 413, path)
            server.ADMIN_PASSWORD = "pw"
            self.assertEqual(self.req("POST", path, {"image": jpeg}).status, 401, path)
            self.assertEqual(len(seen), 1, path)  # nothing reached Claude except the one valid upload

    def test_script_links_change_when_the_script_does(self):
        import re, os
        page = lambda path: self.req_body("GET", path)[1]
        r, html = self.req_body("GET", "/")
        self.assertEqual(r.status, 200)
        v = re.search(r'src="scan.js\?v=(\d+)"', html)[1]
        self.assertIn('src="https://cdnjs.cloudflare.com/', html)  # CDN links are left alone
        self.assertEqual(self.req("GET", f"/scan.js?v={v}").status, 200)
        scan = server.ROOT / "static" / "scan.js"
        st = scan.stat()
        try:
            os.utime(scan, (st.st_atime, st.st_mtime + 60))  # "deploy" a newer scan.js
            self.assertNotIn(f"scan.js?v={v}", page("/"))
        finally:
            os.utime(scan, (st.st_atime, st.st_mtime))
        self.assertRegex(page("/guest"), r'src="menu.js\?v=\d+"')
        self.assertEqual(self.req("GET", f"/menu.js?v={v}").status, 200)

    def test_scripts_are_revalidated(self):
        for path in ("/scan.js", "/", "/guest", "/api/wines"):
            self.assertEqual(self.req("GET", path).getheader("Cache-Control"), "no-cache", path)

    def test_proxy_is_not_local_without_password(self):
        self.assertEqual(self.req("GET", "/api/wines").status, 200)  # this computer
        self.assertEqual(self.req("GET", "/api/wines", headers={"X-Forwarded-For": "1.2.3.4"}).status, 401)
        self.assertEqual(self.req("POST", "/api/qty", {"key": "x", "qty": 1}, {"X-Real-IP": "1.2.3.4"}).status, 403)


if __name__ == "__main__":
    unittest.main()
