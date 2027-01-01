#!/usr/bin/env python3
"""Mede a latência (tailscale ping) deste nó até os outros presentes e publica lat<NODE>.json.

Espera os ready<i>.json de todos os NODES nós por até LAT_WAIT_S segundos (padrão 420) e mede
os que apareceram: runner que ficou na fila do GitHub não segura o segmento."""
import json, os, re, statistics, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rdv

node, n = int(os.environ["NODE"]), int(os.environ["NODES"])
wait_s = int(os.environ.get("LAT_WAIT_S", "420"))
t0 = time.time()
while True:
    got = {i: rdv.get(f"ready{i}.json") for i in range(n)}
    if all(got.values()) or time.time() - t0 > wait_s:
        break
    time.sleep(10)
ips = {i: json.loads(v)["ip"] for i, v in got.items() if v}
out = {}
for j, ip in ips.items():
    if j == node:
        continue
    try:
        txt = subprocess.run(["tailscale", "ping", "-c", "6", "--until-direct=false", ip],
                             capture_output=True, text=True, timeout=60).stdout
    except Exception:
        txt = ""
    ms = [float(x) for x in re.findall(r" in ([0-9.]+)ms", txt)]
    last = txt.strip().splitlines()[-1] if txt.strip() else ""
    out[str(j)] = {"ms": statistics.median(ms[-4:]) if ms else None, "direct": bool(ms) and "via DERP" not in last}
print(json.dumps(out))
rdv.put(f"lat{node}.json", json.dumps(out).encode())
