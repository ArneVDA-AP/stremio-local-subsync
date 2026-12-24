"""Test helper: a Stremio stream addon that offers the public-domain benchmark films. Port 11491."""
import json
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests.bench import BASE, FILMS


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if "/manifest.json" in self.path:
            body = {"id": "test.films", "version": "1.0.0", "name": "Test films", "description": "test", "resources": ["stream"],
                    "types": ["movie"], "catalogs": []}
        else:
            imdb = self.path.rsplit("/", 1)[-1].removesuffix(".json")
            body = {"streams": [{"url": BASE + urllib.parse.quote(v), "name": "Test", "title": n,
                                 "behaviorHints": {"filename": v.split("/")[1]}} for n, (i, v, _) in FILMS.items() if i == imdb]}
        data = json.dumps(body).encode()
        self.send_response(200)
        for k, v in (("Access-Control-Allow-Origin", "*"), ("Content-Type", "application/json"), ("Content-Length", str(len(data)))):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 11491), H).serve_forever()
