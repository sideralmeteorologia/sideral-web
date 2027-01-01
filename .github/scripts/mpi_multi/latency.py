#!/usr/bin/env python3
"""Mede a latência (tailscale ping) deste nó até os outros presentes e publica lat<NODE>.json."""
import json, os, re, statistics, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rdv

node, n = int(os.environ["NODE"]), int(os.environ["NODES"])
wait_s = int(os.environ.get("LAT_WAIT_S", "1800"))
# Com coordenador (segmento operacional): espera a lista de presentes que ele publica.
# Sem coordenador (teste): espera todos os NODES nós.
t0 = time.time(); present = None
while time.time() - t0 < wait_s:
    raw = rdv.get("presentes.json")
    if raw:
        present = json.loads(raw); break
    if os.environ.get("LAT_NO_COORD") == "1" and all(rdv.get(f"ready{i}.json") for i in range(n)):
        present = list(range(n)); break
    time.sleep(10)
if present is None:
    present = [i for i in range(n) if rdv.get(f"ready{i}.json")]
if node not in present:
    print("este runner chegou depois da lista de presentes; não mede latência")
    sys.exit(0)
ips = {i: json.loads(rdv.get(f"ready{i}.json"))["ip"] for i in present}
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
