"""대시보드 업무 로직. 서버 자원은 누구나 읽을 수 있는 /proc 에서 읽는다."""
from __future__ import annotations

import ipaddress
import os
import shutil
import time

from dac.core import ops


def _cpu_times() -> tuple[int, int]:
    with open("/proc/stat", encoding="ascii") as f:
        v = [int(x) for x in f.readline().split()[1:9]]
    return sum(v), v[3] + v[4]   # 전체, 쉬는 시간(idle + iowait)


def host() -> dict:
    t0, i0 = _cpu_times()
    time.sleep(0.2)
    t1, i1 = _cpu_times()
    mem = {}
    with open("/proc/meminfo", encoding="ascii") as f:
        for line in f:
            k, v = line.split(":")
            mem[k] = int(v.split()[0]) * 1024
    try:
        disk = shutil.disk_usage("/var/lib/docker")
    except OSError:
        disk = shutil.disk_usage("/var/lib")
    return {"cpu": round(100 * (1 - (i1 - i0) / max(1, t1 - t0)), 1), "cores": os.cpu_count(),
            "mem_total": mem["MemTotal"], "mem_used": mem["MemTotal"] - mem.get("MemAvailable", 0),
            "disk_total": disk.total, "disk_used": disk.total - disk.free}


def is_public(ip: str | None) -> bool:
    """이 서버 밖에서 접속할 수 있는 주소에 열렸는가. 모르는 값이면 열린 것으로 본다."""
    try:
        return not ipaddress.ip_address(ip or "0.0.0.0").is_loopback
    except ValueError:
        return True


def open_ports(rows: list[dict]) -> list[dict]:
    """IPv4 와 IPv6 에 함께 열린 것은 한 줄로 합친다."""
    found = {(p["public"], p["proto"], c["name"]) for c in rows for p in c["ports"] if is_public(p["ip"])}
    return [{"port": a, "proto": b, "name": n} for a, b, n in sorted(found)]


def overview() -> dict:
    engine = ops.query("docker_engine.status")["data"]
    rows = ops.query("docker_container.list")["data"] if engine["running"] else []
    return {"engine": engine, "host": host(), "open_ports": open_ports(rows),
            "counts": {"total": len(rows), "running": sum(c["state"] == "running" for c in rows)},
            "problems": [{"name": c["name"], "why": "unhealthy" if c["health"] == "unhealthy" else c["state"]} for c in rows
                         if c["health"] == "unhealthy" or c["state"] in ("restarting", "dead")]}
