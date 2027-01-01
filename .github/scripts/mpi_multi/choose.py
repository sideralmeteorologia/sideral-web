#!/usr/bin/env python3
"""Escolhe, pela matriz de latências, o melhor par e a melhor cadeia de 4 nós.

Cada nó fica com uma faixa do domínio e só troca bordas com os vizinhos de faixa,
então o custo de uma cadeia é a pior latência entre nós vizinhos (todos esperam o mais lento).
Saída: linhas "par ip1,ip2", "cadeia3 ...", "cadeia4 ..." e a matriz."""
import itertools, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rdv

n = int(os.environ["NODES"])
ips = {i: json.loads(rdv.get(f"ready{i}.json"))["ip"] for i in range(n)}
regions = {i: json.loads(rdv.get(f"ready{i}.json")).get("region", "?") for i in range(n)}
lat = {}
for i in range(n):
    d = json.loads(rdv.get(f"lat{i}.json") or b"{}")
    for j, v in d.items():
        if v.get("ms") is not None:
            lat.setdefault((min(i, int(j)), max(i, int(j))), []).append(v["ms"])
L = lambda a, b: (sum(lat[(min(a, b), max(a, b))]) / len(lat[(min(a, b), max(a, b))])) if (min(a, b), max(a, b)) in lat else 1e9
print("matriz (ms):", file=sys.stderr)
for i in range(n):
    print(f"  nó {i} [{regions[i]}]: " + "  ".join(f"{L(i, j):5.1f}" if i != j else "   - " for j in range(n)), file=sys.stderr)
def best(k):
    c = min(itertools.permutations(range(n), k), key=lambda p: (max(L(p[x], p[x + 1]) for x in range(k - 1)), sum(L(p[x], p[x + 1]) for x in range(k - 1))))
    return c, max(L(c[x], c[x + 1]) for x in range(k - 1))
for k, name in ((2, "par"), (3, "cadeia3"), (4, "cadeia4")):
    c, worst = best(k)
    print(f"{name} {','.join(ips[i] for i in c)} {worst:.1f} {'/'.join(regions[i] for i in c)}")
