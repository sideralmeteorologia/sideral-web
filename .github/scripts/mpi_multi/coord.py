#!/usr/bin/env python3
"""Escolhe o grupo de runners de um segmento do TSA e publica grupo.json.

Espera os nós se apresentarem (ready<i>.json) e medirem latência (lat<i>.json), e escolhe a
cadeia de até MAX_GROUP nós que mais acelera o WRF. Cada nó fica com uma faixa do domínio e
só conversa com os vizinhos de faixa, então uma cadeia vale pela pior latência entre vizinhos.
Medido em 01/01/2027 (15 min do TSA, 1 ms entre runners): 1 nó 11,26 s/passo, 2 nós 6,74,
3 nós 4,69, 4 nós 3,85. Com 31-52 ms entre vizinhos, 4 nós renderam só 1,22x; com 12 ms, 2
nós renderam 1,70x. Por isso só entram ligações diretas de até MAX_LINK_MS."""
from __future__ import annotations

import itertools, json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rdv

N = int(os.environ["NODES"])
MAX_GROUP = int(os.environ.get("MAX_GROUP", "6"))
MAX_LINK_MS = float(os.environ.get("MAX_LINK_MS", "15"))
READY_WAIT_S = int(os.environ.get("READY_WAIT_S", "300"))
GRACE_S = int(os.environ.get("GRACE_S", "300"))
# fração do ganho ideal (medida até 4 nós; 5 e 6 extrapolados)
EFF = {1: 1.0, 2: 0.84, 3: 0.80, 4: 0.73, 5: 0.68, 6: 0.63}


def load(prefix):
    out = {}
    for i in range(N):
        raw = rdv.get(f"{prefix}{i}.json")
        if raw:
            out[i] = json.loads(raw)
    return out


t0 = time.time(); first = None
while True:
    ready = load("ready")
    now = time.time()
    if ready and first is None:
        first = now
    # todos presentes; ou o prazo mínimo passou e já deu 5 min de tolerância desde a primeira
    # chegada (a fila do GitHub solta os runners aos poucos); ou 25 min sem ninguém
    if len(ready) == N or (first is not None and now - t0 > READY_WAIT_S and now - first > GRACE_S) or now - t0 > 1500:
        break
    time.sleep(10)
if not ready:
    sys.exit("nenhum runner se apresentou em 25 min")
present = sorted(ready)
rdv.put("presentes.json", json.dumps(present).encode())   # os runners medem latência só entre estes
t1 = time.time()
while True:
    lat = load("lat")
    if set(present) <= set(lat) or time.time() - t1 > 240 or len(present) == 1:
        break
    time.sleep(10)

pair = {}
for i, d in lat.items():
    for j, v in d.items():
        j = int(j)
        if v.get("ms") is not None and v.get("direct"):
            pair.setdefault((min(i, j), max(i, j)), []).append(v["ms"])
L = lambda a, b: max(pair[(min(a, b), max(a, b))]) if (min(a, b), max(a, b)) in pair else float("inf")

nodes = sorted(i for i in ready if i in lat) or sorted(ready)
best, best_key = (nodes[0],), (1.0, 0.0, 0.0)
for k in range(2, min(MAX_GROUP, len(nodes)) + 1):
    for perm in itertools.permutations(nodes, k):
        if perm[0] > perm[-1]:
            continue  # a cadeia ao contrário é a mesma
        links = [L(perm[x], perm[x + 1]) for x in range(k - 1)]
        worst = max(links)
        if worst > MAX_LINK_MS:
            continue
        key = (k * EFF[k], -worst, -sum(links))
        if key > best_key:
            best, best_key = perm, key

group = {
    "nodes": list(best), "ips": [ready[i]["ip"] for i in best],
    "regions": [ready[i].get("region", "?") for i in best],
    "worst_link_ms": 0.0 if len(best) == 1 else max(L(best[x], best[x + 1]) for x in range(len(best) - 1)),
    "speedup_estimate": round(best_key[0], 2), "present": sorted(ready),
}
lines = [f"runners presentes: {len(ready)} de {N}"]
for i in sorted(ready):
    row = " ".join(f"{L(i, j):5.1f}" if j != i and L(i, j) != float('inf') else ("   - " if j == i else "  n/d") for j in sorted(ready))
    lines.append(f"nó {i} [{ready[i].get('region', '?')}]: {row}")
lines.append(f"grupo: nós {group['nodes']} ({'/'.join(group['regions'])}), pior ligação {group['worst_link_ms']:.1f} ms, ganho estimado {group['speedup_estimate']}x")
print("\n".join(lines))
summary = os.environ.get("GITHUB_STEP_SUMMARY")
if summary:
    with open(summary, "a", encoding="utf-8") as f:
        f.write("### Grupo de runners do segmento\n\n```\n" + "\n".join(lines) + "\n```\n")
rdv.put("grupo.json", json.dumps(group).encode())
