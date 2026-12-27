"""Serve exactly one page and two JSON resources on loopback."""
from concurrent.futures import ThreadPoolExecutor
import http.server
import json
import os
from pathlib import Path
import subprocess
import threading
import time

import metrics

ROOT = Path(__file__).resolve().parents[1]
STATE = Path(os.environ["PAPER_CACHE"])
HEALTH = b'{"nodes":[]}'


def node(name):
    try:
        if name == "A":
            data = metrics.sample()
        else:
            proc = subprocess.run(["ssh", "-oBatchMode=yes", "-oConnectTimeout=4", "-oControlMaster=auto",
                                   "-oControlPersist=60", "-oControlPath=" + str(STATE / "health.sock"),
                                   os.environ["TRAIN_HOST"], "python3 -B -"],
                                  input=Path(metrics.__file__).read_bytes(), capture_output=True,
                                  timeout=9, check=True)
            data = json.loads(proc.stdout)
        return dict(data, name=name)
    except Exception:
        return dict(name=name, online=False, updated=metrics.now())


def monitor():
    global HEALTH
    with ThreadPoolExecutor(max_workers=2) as pool:
        while True:
            nodes = list(pool.map(node, ["A", "B"]))
            HEALTH = json.dumps(dict(updated=metrics.now(), nodes=nodes)).encode()
            time.sleep(4)


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Host", "").split(":")[0] not in {"localhost", "127.0.0.1"}:
            return self.send_error(403)
        path = self.path.partition("?")[0]
        kind = "application/json"
        if path in {"/", "/index.html"}:
            data = (ROOT / "dashboard/index.html").read_bytes()
            kind = "text/html"
        elif path == "/status.json":
            data = json.loads((STATE / "training.json").read_bytes())
            live = STATE / "live.json"
            if live.exists():
                data["live"] = json.loads(live.read_bytes())
            data = json.dumps(data).encode()
        elif path == "/metrics.json":
            data = HEALTH
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    threading.Thread(target=monitor, daemon=True).start()
    http.server.ThreadingHTTPServer(("127.0.0.1", 8799), Handler).serve_forever()
