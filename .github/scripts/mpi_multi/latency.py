#!/usr/bin/env python3
"""Mede a latência (tailscale ping) deste nó até todos os outros e publica lat<NODE>.json."""
import json, os, re, statistics, subprocess, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rdv

node, n = int(os.environ["NODE"]), int(os.environ["NODES"])
t0 = __import__("time").time()
while True:
    got = {i: rdv.get(f"ready{i}.json") for i in range(n)}
    if all(got.values()) or __import__("time").time() - t0 > 2400:
        break
    __import__("time").sleep(10)
ips = {i: json.loads(v)["ip"] for i, v in got.items() if v}
out = {}
for j, ip in ips.items():
    if j == node:
        continue
    txt = subprocess.run(["tailscale", "ping", "-c", "8", "--until-direct=false", ip],
                         capture_output=True, text=True, timeout=90).stdout
    ms = [float(x) for x in re.findall(r" in ([0-9.]+)ms", txt)]
    direct = "via DERP" not in txt.splitlines()[-1] if txt.strip() else False
    out[str(j)] = {"ms": statistics.median(ms[-5:]) if ms else None, "direct": direct}
print(json.dumps(out))
rdv.put(f"lat{node}.json", json.dumps(out).encode())
