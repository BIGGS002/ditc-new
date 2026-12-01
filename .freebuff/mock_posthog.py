"""Local stand-in for PostHog's ingest endpoint: records what the browser sends."""
import base64
import gzip
import json
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = ".freebuff/ingest.log"


def decompress(data):
    if data[:2] == b"\x1f\x8b":
        try:
            return gzip.decompress(data)
        except OSError:
            return data
    for wbits in (15, -15, 47):
        try:
            return zlib.decompress(data, wbits)
        except zlib.error:
            continue
    return data


def decode(raw, encoding):
    """Return printable text for any payload shape posthog-js uses."""
    text = raw.decode("utf-8", "replace")
    if text.startswith("data="):
        blob = text[5:]
        blob += "=" * (-len(blob) % 4)
        try:
            text = decompress(base64.b64decode(blob)).decode("utf-8", "replace")
        except Exception:
            pass
    if encoding in ("gzip", "deflate") or raw[:2] == b"\x1f\x8b":
        text = decompress(raw).decode("utf-8", "replace")
    return text


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"method": "GET", "path": self.path}) + "\n")
        self._reply(b"{}")

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        text = decode(raw, (self.headers.get("Content-Encoding") or "").lower())
        record = {
            "method": "POST",
            "path": self.path,
            "content_type": self.headers.get("Content-Type"),
            "content_encoding": self.headers.get("Content-Encoding"),
            "body": text,
        }
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
        self._reply(b'{"status": 1}')

    def _reply(self, payload):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_OPTIONS(self):
        self._reply(b"{}")


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 5099), Handler).serve_forever()
