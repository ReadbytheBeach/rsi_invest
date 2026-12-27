"""Send only explicitly named public code and price snapshots to a private training node."""

from datetime import datetime
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
EXP = ROOT / "experiments/001"
sys.path.insert(0, str(EXP))
import fetch

BASE = Path(os.environ["PAPER_CACHE"])
SSH = ["ssh", "-oBatchMode=yes", "-oConnectTimeout=8", os.environ["TRAIN_HOST"]]
REMOTE = 'umask 077; mkdir -p "$HOME/.local/state/rsi-invest/001" && cd "$HOME/.local/state/rsi-invest/001" && '


def now():
    return datetime.now(fetch.CN).isoformat(timespec="milliseconds")


def train():
    state = dict(phase="training", started=now(), finished=None, completed=0,
                 total=36, symbol="", model="", fits=[], scores={}, replay={}, node="B")

    def save():
        state["updated"] = now()
        fetch.atomic(BASE / "training.json", json.dumps(state, allow_nan=False).encode())

    save()
    try:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as archive:
            for name in ["run.py", "test_run.py"]:
                archive.add(EXP / name, arcname=name, recursive=False)
            for code in (*fetch.STOCKS, "SOX"):
                name = code + ".json"
                archive.add(BASE / name, arcname="input/" + name, recursive=False)
        subprocess.run(SSH + [REMOTE + "tar -xzf -"], input=buf.getvalue(), check=True, timeout=60)
        cmd = (REMOTE + "export PYTHONPATH=../packages OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1; "
               "python3 -B test_run.py && python3 -B run.py --progress --data-dir input")
        with subprocess.Popen(SSH + [cmd], stdout=subprocess.PIPE, text=True) as job:
            for line in job.stdout:
                event = json.loads(line)
                state.update(symbol=event["symbol"], model=event["model"])
                if "loss" in event:
                    state["fits"].append(event)
                    state["completed"] += 1
                save()
            if job.wait() or state["completed"] != state["total"]:
                raise RuntimeError("Incomplete training")
        out = BASE / "trained"
        out.mkdir(exist_ok=True)
        for name in ["results.json", "predictions.csv"]:
            raw = subprocess.check_output(SSH + [REMOTE + "cat " + name], timeout=30)
            fetch.atomic(out / name, raw)
        result = json.loads((out / "results.json").read_bytes())
        baseline = json.loads((EXP / "results.json").read_bytes())
        if result["scores"] != baseline["scores"] or result["source"] != baseline["source"]:
            raise RuntimeError("Validation mismatch, no promotion")
        for name in ["results.json", "predictions.csv"]:
            fetch.atomic(EXP / name, (out / name).read_bytes())
        state.update(phase="completed", scores=result["scores"], finished=now(),
                     replay=json.loads((EXP / "replay.json").read_bytes()))
    except Exception:
        state.update(phase="failed", finished=now())
        raise
    finally:
        save()
    print(state["phase"], state["completed"], state["scores"]["overall"])


if __name__ == "__main__":
    train()
