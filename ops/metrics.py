"""Local, read-only Linux telemetry. Never sent to the public report."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def cpu():
    c = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    return sum(c), c[3] + c[4]


def sample():
    a, b = cpu()
    gpu = subprocess.run(["nvidia-smi", "-q", "-d", "TEMPERATURE,PERFORMANCE,UTILIZATION"],
                         capture_output=True, text=True, timeout=4, env=dict(os.environ, LC_ALL="C")).stdout

    def lookup(key):
        match = re.search(r"^\s*" + key + r"\s*:\s*(-?\d+)\s*[C%]", gpu, re.M)
        return int(match[1]) if match else None

    limited = re.findall(r"^\s*(?:SW|HW) Thermal Slowdown\s*:\s*(Active|Not Active)\s*$", gpu, re.M)
    zones = {}
    for path in Path("/sys/class/thermal").glob("thermal_zone*"):
        try:
            key = (path / "device/path").read_text().strip().split(".")[-1]
            zones[key] = round(int((path / "temp").read_text()) / 1000, 1)
        except (ValueError, OSError):
            continue
    temps = []
    for hw in Path("/sys/class/hwmon").glob("hwmon*"):
        try:
            if (hw / "name").read_text().strip() == "nvme":
                temps.extend(float(p.read_text()) / 1000 for p in hw.glob("temp*_input"))
        except (ValueError, OSError):
            continue
    memory = dict(re.findall(r"^(MemTotal|MemAvailable):\s+(\d+)", Path("/proc/meminfo").read_text(), re.M))
    disk = shutil.disk_usage(Path.home())
    avail = int(memory["MemAvailable"])
    time.sleep(0.35)
    c, d = cpu()
    return dict(updated=now(), online=True, cpu_pct=round(100*(1-(d-b)/max(1,c-a)),1),
                load=round(os.getloadavg()[0],2), gpu_pct=lookup("GPU"), gpu_c=lookup("GPU Current Temp"),
                margin_c=lookup(r"GPU (?:Current )?T\.Limit Temp"), soc_c=zones.get("TSOC"),
                gpu_peak_c=zones.get("TGPU"), ssd_c=max(temps, default=None),
                throttle=("Active" in limited if limited else None),
                disk_pct=round(100*disk.used/(disk.used+disk.free),1),
                disk_free_gib=round(disk.free/2**30,1),
                ram_pct=round(100*(1-avail/int(memory["MemTotal"])),1), available_gib=round(avail/2**20,1),
                uptime_s=int(float(Path("/proc/uptime").read_text().split()[0])),
                jobs=int(Path("/proc/stat").read_text().split("procs_running ")[1].split()[0]))


if __name__ == "__main__":
    print(json.dumps(sample()))
