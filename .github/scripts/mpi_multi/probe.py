#!/usr/bin/env python3
"""Sonda de rede entre runners do GitHub, direto ou pela rede do Tailscale (teste da ideia de MPI em várias máquinas).

Cada nó publica seus endereços numa branch temporária, espera os outros, tenta TCP direto
(IP privado e público) e UDP com "hole punching", mede ida e volta e vazão, e publica o
resultado. Nada aqui toca em produto ou dado do site.
"""
from __future__ import annotations

import base64, json, os, socket, statistics, subprocess, sys, threading, time, urllib.request

REPO = os.environ["GITHUB_REPOSITORY"]; TOKEN = os.environ["GH_TOKEN"]
BRANCH = os.environ["RDV_BRANCH"]; NODE = int(os.environ["NODE"]); N = int(os.environ["NODES"])
TCP_PORT, UDP_PORT = 47000, 47001


def api(method, path, body=None):
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def put(name, obj):
    content = base64.b64encode(json.dumps(obj, indent=1).encode()).decode()
    for attempt in range(30):
        try:
            api("PUT", f"contents/{name}", {"message": f"sonda {name}", "content": content, "branch": BRANCH})
            return
        except Exception as e:  # 409/422: outro nó gravou ao mesmo tempo
            time.sleep(1 + attempt * 0.5 + NODE * 0.3)
    raise SystemExit(f"não consegui gravar {name}")


def get(name):
    try:
        d = api("GET", f"contents/{name}?ref={BRANCH}")
        return json.loads(base64.b64decode(d["content"]))
    except Exception:
        return None


def wait_all(prefix, timeout=900):
    t0 = time.time()
    while time.time() - t0 < timeout:
        got = {i: get(f"{prefix}{i}.json") for i in range(N)}
        if all(got.values()):
            return got
        time.sleep(5)
    return {i: get(f"{prefix}{i}.json") for i in range(N)}


def sh(cmd, timeout=15):
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except Exception:
        return ""


def tcp_server():
    s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", TCP_PORT)); s.listen(16)
    while True:
        c, _ = s.accept()
        threading.Thread(target=serve, args=(c,), daemon=True).start()


def serve(c):
    c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    try:
        mode = c.recv(1)
        if mode == b"P":      # ping-pong de 64 bytes
            while True:
                d = c.recv(64)
                if not d: break
                c.sendall(d)
        elif mode == b"T":    # vazão: recebe até fechar
            n = 0
            while True:
                d = c.recv(1 << 20)
                if not d: break
                n += len(d)
            c.sendall(str(n).encode())
    except Exception:
        pass
    finally:
        c.close()


def tcp_test(ip):
    r = {"ip": ip}
    try:
        t = time.time(); c = socket.create_connection((ip, TCP_PORT), timeout=4); r["connect_ms"] = (time.time() - t) * 1000
        c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1); c.sendall(b"P")
        rtts = []
        for _ in range(300):
            t = time.perf_counter(); c.sendall(b"x" * 64); got = 0
            while got < 64: got += len(c.recv(64 - got))
            rtts.append((time.perf_counter() - t) * 1000)
        c.close()
        r.update(rtt_ms_p50=statistics.median(rtts), rtt_ms_p90=sorted(rtts)[int(.9 * len(rtts))])
        c = socket.create_connection((ip, TCP_PORT), timeout=4); c.sendall(b"T")
        buf = b"\0" * (1 << 20); t = time.time(); sent = 0
        while time.time() - t < 8:
            c.sendall(buf); sent += len(buf)
        c.shutdown(socket.SHUT_WR); c.recv(64); dt = time.time() - t; c.close()
        r["mbit_s"] = sent * 8 / dt / 1e6
    except Exception as e:
        r["error"] = f"{type(e).__name__}: {e}"
    return r


def udp_punch(peers):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("0.0.0.0", UDP_PORT)); s.settimeout(0.2)
    heard = set(); t0 = time.time()
    while time.time() - t0 < 30:
        for i, p in peers.items():
            try: s.sendto(f"n{NODE}".encode(), (p["public_ip"], UDP_PORT))
            except Exception: pass
        try:
            d, addr = s.recvfrom(64); heard.add((d.decode(), addr[0], addr[1]))
        except socket.timeout:
            pass
    return sorted(heard)


def main():
    threading.Thread(target=tcp_server, daemon=True).start()
    imds = sh("curl -s -m 3 -H Metadata:true 'http://169.254.169.254/metadata/instance/compute?api-version=2021-02-01'")
    loc = ""
    try: loc = json.loads(imds).get("location", "") if imds else ""
    except Exception: pass
    info = {"node": NODE, "hostname": socket.gethostname(), "private_ips": sh("hostname -I").split(),
            "tailnet_ip": sh("tailscale ip -4 2>/dev/null | head -1"),
            "public_ip": sh("curl -s -m 10 https://api.ipify.org"), "azure_location": loc,
            "cpu": sh("nproc") + " x " + sh("grep -m1 'model name' /proc/cpuinfo | cut -d: -f2"), "t": time.time()}
    print(json.dumps(info, indent=1)); put(f"info{NODE}.json", info)
    allinfo = wait_all("info")
    peers = {i: p for i, p in allinfo.items() if p and i != NODE}
    start_gap = max(p["t"] for p in allinfo.values() if p) - min(p["t"] for p in allinfo.values() if p)
    res = {"node": NODE, "start_spread_s": start_gap, "peers": {}}
    udp = {}
    th = threading.Thread(target=lambda: udp.update(h=udp_punch(peers))); th.start()
    for i, p in peers.items():
        if p.get("tailnet_ip"):
            # "via DERP" = relé do Tailscale; "via <ip:porta>" = conexão direta
            pings = sh(f"tailscale ping -c 10 --until-direct=false {p['tailnet_ip']} 2>&1 | tail -4", timeout=60)
            res["peers"][i] = {"tailnet": tcp_test(p["tailnet_ip"]), "tailscale_ping": pings}
        else:
            res["peers"][i] = {"private": [tcp_test(ip) for ip in p["private_ips"][:1]], "public": tcp_test(p["public_ip"])}
    th.join(); res["udp_heard"] = udp.get("h", [])
    print(json.dumps(res, indent=1)); put(f"result{NODE}.json", res)
    wait_all("result", timeout=300)   # mantém os servidores de pé até todos terminarem


if __name__ == "__main__":
    main()
