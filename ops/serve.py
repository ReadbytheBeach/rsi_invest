"""Serve the dashboard, atlas and fixed JSON resources on loopback."""
from concurrent.futures import ThreadPoolExecutor
import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from urllib.parse import parse_qs
import time

import metrics

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "experiments/001"))
import rag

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
        elif path in {"/atlas", "/atlas/"}:
            try:
                data = (ROOT / "atlas/index.html").read_bytes()
            except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
                return self.send_error(404)
            kind = "text/html"
        elif path == "/status.json":
            data = json.loads((STATE / "training.json").read_bytes())
            live = STATE / "live.json"
            if live.exists():
                data["live"] = json.loads(live.read_bytes())
            intraday = STATE / "intraday.json"
            if intraday.exists():
                data["intraday"] = json.loads(intraday.read_bytes())
            data = json.dumps(data).encode()
        elif path == "/rag.json":
            if self.headers.get("Sec-Fetch-Site", "none") not in {"same-origin", "none"}:
                return self.send_error(403)
            try:
                params = parse_qs(self.path.partition("?")[2], max_num_fields=1, strict_parsing=True)
                result = rag.answer(STATE / rag.INDEX, params["q"][0])
                data = json.dumps(result, ensure_ascii=False).encode()
            except (KeyError, ValueError):
                return self.send_error(400)
            except Exception:
                return self.send_error(503)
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
