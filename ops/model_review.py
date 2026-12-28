"""Independent audit of *published* paper totals. Never called by the order clock."""
from datetime import date, datetime
from decimal import Decimal
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from zoneinfo import ZoneInfo

CN = ZoneInfo("Asia/Shanghai")
MODEL = "gpt-6.3-astra"
EFFORT = "ultra"
LABEL = "GPT-6.3 Astra"
KEYS = ("equity", "available", "held", "pending_value", "net_pnl", "realized", "unrealized", "fees")
CHECKS = ("assets", "profit", "markets")
SCHEMA = dict(type="object", properties={k: {"type": "boolean"} for k in CHECKS},
              required=list(CHECKS), additionalProperties=False)


def cents(v):
    if type(v) not in (int, float):
        raise ValueError("amount")
    n = Decimal(str(v)) * 100
    if not n.is_finite() or n != n.to_integral_value():
        raise ValueError("precision")
    return int(n)


def totals(packet, day):
    p = packet["portfolio"]
    if packet["day"] != day or p["day"] != day or len(p["markets"]) != 3:
        raise ValueError("date or market count")
    return {"account": {k: cents(p[k]) for k in KEYS},
            "groups": [{k: cents(m[k]) for k in KEYS} for m in p["markets"]]}


def expected(data):
    a, groups = data["account"], data["groups"]
    return dict(assets=a["equity"] == a["available"] + a["held"] + a["pending_value"],
                profit=a["net_pnl"] == a["realized"] + a["unrealized"],
                markets=all(a[k] == sum(m[k] for m in groups) for k in KEYS))


def published_data(cache, day):
    # 使用已核对的公开提交，白名单只包含整数金额。问题、原文、机器读数均不传给模型。
    sha = (cache/"days"/day/"published").read_text().strip()
    if not re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", sha) or date.fromisoformat(day).isoformat() != day:
        raise ValueError("publication")
    body = subprocess.check_output(["git", "--git-dir", str(cache/"publisher.git"),
                                    "show", f"{sha}:paper/{day}.json"], timeout=8, stderr=subprocess.DEVNULL)
    return totals(json.loads(body), day)


def audit(data, binary):
    prompt = ("Independently reconcile this public paper-account summary in integer cents. "
              "No tools, file access, trading advice or explanation. Return only the requested JSON. "
              "assets = whether account equity equals available + held + pending_value. "
              "profit = whether account net_pnl equals realized + unrealized. Fees already included. "
              "markets = whether the sum across all three groups equals the account for every field. "
              + json.dumps(data, separators=(",", ":")))
    with tempfile.TemporaryDirectory(prefix="rsi-check-", dir="/tmp") as tmp:
        schema = Path(tmp)/"schema.json"
        schema.write_text(json.dumps(SCHEMA))
        cmd = [str(binary), "-a", "never", "exec", "--model", MODEL, "--effort", EFFORT,
               "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config",
               "--no-read-memories", "--no-subagents", "--web-search", "disabled",
               "--reasoning-summary", "none", "--color", "never", "-c", "project_doc_max_bytes=0"]
        for feature in ("shell_tool", "unified_exec", "shell_snapshot", "apps", "plugins",
                        "hooks", "image_generation", "multi_agent_v2"):
            cmd += ["--disable", feature]
        cmd += ["--output-schema", str(schema), "-"]
        proc = subprocess.run(cmd, cwd=tmp, input=prompt, capture_output=True, text=True, timeout=170)
    # Never store CLI output, session identifiers, login details or unconstrained text.
    model_ok = re.findall(r"(?mi)^model:[ \t]*(.*)$", proc.stderr) == [MODEL]
    effort_ok = re.findall(r"(?mi)^reasoning effort:[ \t]*(.*)$", proc.stderr) == [EFFORT]
    print("Model review CLI exit", proc.returncode, "model match", model_ok, "effort match", effort_ok)
    if proc.returncode or not model_ok or not effort_ok:
        raise ValueError("model not verified")
    result = json.loads(proc.stdout)
    if not isinstance(result, dict) or set(result) != set(CHECKS) or any(type(x) is not bool for x in result.values()):
        raise ValueError("schema")
    return result


def save(path, day, status, note, **meta):
    record = dict(day=day, model=MODEL, effort=EFFORT, time=datetime.now(CN).isoformat(timespec="seconds"),
                  status=status, note=note, **meta)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False, allow_nan=False))
    os.replace(tmp, path)


def review(cache, day, binary):
    if not "2026-12-28" <= day <= "2027-02-28":
        return
    folder = cache/"reviews"
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder/(day+".json")
    with (folder/"lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists() or not (cache/"days"/day/"published").is_file():
            return
        data = published_data(cache, day)
        save(path, day, "running", "仅核对已发布的模拟账户汇总。")
        try:
            answer = audit(data, binary)
            agrees = answer == expected(data)
            clean = agrees and all(answer.values())
            note = ("资金、净盈亏与三个市场分项均核对一致。" if clean else
                    "出现账面差异或复核分歧，请查看当日账本。")
            save(path, day, "ok" if clean else "check", note, checks=answer, agrees=agrees)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            save(path, day, "failed", "本次未取得可核验的模型结果，交易程序独立运行。")
            print("Model review unavailable", type(error).__name__)
            return False
        return True


if __name__ == "__main__":
    ok = review(Path(os.environ["PAPER_CACHE"]), str(datetime.now(CN).date()),
                Path.home()/".local/bin/codex")
    if ok is False:
        raise SystemExit(1)
