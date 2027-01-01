#!/usr/bin/env python3
"""Ponto de encontro dos runners numa branch temporária (rdv.py put|get|wait)."""
from __future__ import annotations

import argparse, base64, json, os, sys, time, urllib.error, urllib.request

REPO = os.environ["GITHUB_REPOSITORY"]; TOKEN = os.environ["GH_TOKEN"]; BRANCH = os.environ["RDV_BRANCH"]


def api(method, path, body=None):
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def get(name):
    try:
        return base64.b64decode(api("GET", f"contents/{name}?ref={BRANCH}")["content"])
    except Exception:
        return None


def put(name, data: bytes):
    for attempt in range(40):
        try:
            api("PUT", f"contents/{name}", {"message": name, "content": base64.b64encode(data).decode(), "branch": BRANCH})
            return
        except Exception:
            time.sleep(1 + attempt * 0.5)
    sys.exit(f"não consegui gravar {name}")


def main():
    ap = argparse.ArgumentParser(); sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("put"); p.add_argument("name"); p.add_argument("file")
    g = sub.add_parser("get"); g.add_argument("name"); g.add_argument("file")
    w = sub.add_parser("wait"); w.add_argument("names", nargs="+"); w.add_argument("--timeout", type=int, default=3600)
    a = ap.parse_args()
    if a.cmd == "put":
        put(a.name, open(a.file, "rb").read())
    elif a.cmd == "get":
        d = get(a.name)
        if d is None: sys.exit(f"{a.name} ausente")
        open(a.file, "wb").write(d)
    else:
        t0 = time.time()
        while time.time() - t0 < a.timeout:
            if all(get(n) is not None for n in a.names):
                return
            time.sleep(10)
        sys.exit(f"tempo esgotado esperando {a.names}")


if __name__ == "__main__":
    main()
