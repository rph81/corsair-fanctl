"""Stands in for version 1 in the installer tests: the same file, port and answers."""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

with open(sys.argv[sys.argv.index("--config") + 1], encoding="utf-8") as handle:
    port = json.load(handle)["http"]["port"]


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"ok": True, "version": "1.7.1", "connected": True}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


HTTPServer(("127.0.0.1", port), Handler).serve_forever()
