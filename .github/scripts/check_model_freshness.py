#!/usr/bin/env python3
"""Daily health check of every Sideral model product.

For each product it reads the public "latest" manifest (or Release) and the
most recent runs of the workflow that produces it, then writes a Markdown
report. A product is flagged when:

* its forecast has already ended (last WRF frame is in the past);
* nothing new was published within the product's expected interval;
* the latest finished run of its workflow failed.

Only the standard library is used so the check runs on a bare runner.
Writes the report to --report and "alert=true|false" to $GITHUB_OUTPUT.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

REPO = os.environ.get("GITHUB_REPOSITORY", "sideralmeteorologia/sideral-web")
OWNER = REPO.split("/")[0]
API = os.environ.get("GITHUB_API_URL", "https://api.github.com")
RAW = "https://raw.githubusercontent.com"
TOKEN = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""

WRF = [
    # (product id, workflow file, label)
    ("cbr-wrf-4km-icon", "cbr-wrf-4km-icon.yml", "CBR 4 km WRF"),
    ("cbr-wrf-4km-wrf2-icon", "cbr-wrf-4km-wrf2-icon.yml", "CBR 4 km WRF2"),
    ("cim-wrf-4km-icon", "cim-wrf-4km-icon.yml", "CIM 4 km WRF"),
    ("cim-wrf-4km-wrf2-icon", "cim-wrf-4km-wrf2-icon.yml", "CIM 4 km WRF2"),
    ("cim-wrf-5km-icon", "cim-wrf-5km-icon.yml", "CIM 5 km WRF"),
    ("cim-wrf-5km-wrf2-icon", "cim-wrf-5km-wrf2-icon.yml", "CIM 5 km WRF2"),
    ("cim-wrf-8km-icon", "cim-wrf-8km-icon.yml", "CIM 8 km WRF"),
    ("cim-wrf-8km-wrf2-icon", "cim-wrf-8km-wrf2-icon.yml", "CIM 8 km WRF2"),
    ("metbr-wrf-4km-icon", "metbr-wrf-4km-icon.yml", "METBR 4 km WRF"),
    ("metbr-wrf-4km-wrf2-icon", "metbr-wrf-4km-wrf2-icon.yml", "METBR 4 km WRF2"),
    ("sudeste-wrf-4km-icon", "sudeste-wrf-4km-icon.yml", "Sudeste 4 km WRF"),
    ("sudeste-wrf-4km-wrf2-icon", "sudeste-wrf-4km-wrf2-icon.yml", "Sudeste 4 km WRF2"),
    ("sudeste-wrf-5km-icon", "sudeste-wrf-5km-icon.yml", "Sudeste 5 km WRF"),
    ("sudeste-wrf-5km-wrf2-icon", "sudeste-wrf-5km-wrf2-icon.yml", "Sudeste 5 km WRF2"),
    ("tarc-wrf-3km-icon", "tarc-wrf-3km-icon.yml", "TARC 3 km WRF"),
    ("tarc-wrf-3km-wrf2-icon", "tarc-wrf-3km-wrf2-icon.yml", "TARC 3 km WRF2"),
]
WRF_MAX_AGE_H = 30

OTHER = [
    # (product id, workflow file, label, max hours since last publish)
    ("global-nwp", "sideral-global-nwp-release.yml", "Global NWP", 30),
    ("multimodels-025", "sideral-multimodels-025.yml", "Multimodelos 0,25°", 16),
    ("sondagens-dwd-aicon", "sondagens-dwd-aicon.yml", "Sondagens DWD AICON", 16),
    ("sondagens-ecmwf-ifs", "sondagens-ecmwf-ifs.yml", "Sondagens ECMWF IFS", 16),
    ("sondagens-noaa-aigfs", "sondagens-noaa-aigfs.yml", "Sondagens NOAA AIGFS", 16),
    ("radar-products", "radar-nowcasting-products.yml", "Radar CAPPI", 3),
]

# Workflows in other repositories: flagged when no successful run within N hours.
EXTERNAL = [
    (f"{OWNER}/nowcasting", "modelos.yml", "Pré-processamento dos modelos (site)", 6),
    (f"{OWNER}/nowcasting", "nowcast.yml", "Nowcasting GOES-19", 8),
]


def http_json(url: str, api: bool = False):
    headers = {"User-Agent": "sideral-model-health"}
    if api:
        headers["Accept"] = "application/vnd.github+json"
        if TOKEN:
            headers["Authorization"] = f"Bearer {TOKEN}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def brt(dt: datetime | None) -> str:
    if dt is None:
        return "—"
    return (dt - timedelta(hours=3)).strftime("%d/%m %H:%M")


@dataclass
class Status:
    label: str
    published: datetime | None = None
    first_frame: datetime | None = None
    last_frame: datetime | None = None
    last_run: str = "—"
    run_url: str = ""
    problems: list[str] = field(default_factory=list)


def latest_publish(product: str) -> tuple[datetime | None, dict | None]:
    """publishedAt of the raw manifest, falling back to the Release assets."""
    manifest = None
    try:
        manifest = http_json(f"{RAW}/{REPO}/sideral-data-{product}-latest/manifest.json")
        published = parse_time(manifest.get("publishedAt"))
        if published:
            return published, manifest
    except (urllib.error.URLError, json.JSONDecodeError, TimeoutError):
        manifest = None
    try:
        rel = http_json(f"{API}/repos/{REPO}/releases/tags/sideral-data-{product}-latest", api=True)
        times = [parse_time(a.get("updated_at")) for a in rel.get("assets", [])]
        times = [t for t in times if t]
        return (max(times) if times else parse_time(rel.get("published_at"))), manifest
    except (urllib.error.URLError, json.JSONDecodeError, TimeoutError):
        return None, manifest


def frames(manifest: dict | None) -> tuple[datetime | None, datetime | None]:
    if not manifest:
        return None, None
    stamps = sorted(
        m.group(1)
        for f in manifest.get("files", [])
        if (m := re.match(r"frames/(\d{8}_\d{6})\.npz$", f.get("path", "")))
    )
    if not stamps:
        return None, None
    conv = lambda s: datetime.strptime(s, "%Y%m%d_%H%M%S").replace(tzinfo=timezone.utc)
    return conv(stamps[0]), conv(stamps[-1])


def last_finished_run(repo: str, workflow: str) -> dict | None:
    try:
        data = http_json(
            f"{API}/repos/{repo}/actions/workflows/{workflow}/runs?status=completed&per_page=5", api=True
        )
    except (urllib.error.URLError, json.JSONDecodeError, TimeoutError):
        return None
    for run in data.get("workflow_runs", []):
        # A queued run that the next day's schedule replaced is not a failure.
        if run.get("conclusion") in ("success", "failure", "timed_out", "startup_failure"):
            return run
    return None


def last_success(repo: str, workflow: str) -> datetime | None:
    try:
        data = http_json(
            f"{API}/repos/{repo}/actions/workflows/{workflow}/runs?status=success&per_page=1", api=True
        )
    except (urllib.error.URLError, json.JSONDecodeError, TimeoutError):
        return None
    runs = data.get("workflow_runs", [])
    return parse_time(runs[0].get("updated_at")) if runs else None


def describe_run(status: Status, run: dict | None) -> None:
    if not run:
        return
    concl = run.get("conclusion")
    status.last_run = {"success": "ok", "failure": "falhou", "timed_out": "estourou o tempo"}.get(concl, concl or "—")
    status.run_url = run.get("html_url", "")
    if concl in ("failure", "timed_out", "startup_failure"):
        status.problems.append(f"última rodada terminada {status.last_run} em {brt(parse_time(run.get('updated_at')))}")


def check(now: datetime) -> list[Status]:
    out: list[Status] = []
    for product, workflow, label in WRF:
        st = Status(label)
        st.published, manifest = latest_publish(product)
        st.first_frame, st.last_frame = frames(manifest)
        if st.published is None:
            st.problems.append("não encontrei a publicação mais recente")
        elif now - st.published > timedelta(hours=WRF_MAX_AGE_H):
            st.problems.append(f"nada publicado há {int((now - st.published).total_seconds() // 3600)} h")
        if st.last_frame and st.last_frame <= now:
            st.problems.append(f"previsão no site já acabou em {brt(st.last_frame)}")
        describe_run(st, last_finished_run(REPO, workflow))
        out.append(st)
    for product, workflow, label, max_h in OTHER:
        st = Status(label)
        st.published, _ = latest_publish(product)
        if st.published is None:
            st.problems.append("não encontrei a publicação mais recente")
        elif now - st.published > timedelta(hours=max_h):
            st.problems.append(f"nada publicado há {int((now - st.published).total_seconds() // 3600)} h (esperado ≤ {max_h} h)")
        describe_run(st, last_finished_run(REPO, workflow))
        out.append(st)
    for repo, workflow, label, max_h in EXTERNAL:
        st = Status(label)
        st.published = last_success(repo, workflow)
        st.last_run = "ok" if st.published else "—"
        if st.published is None or now - st.published > timedelta(hours=max_h):
            st.problems.append(f"sem rodada com sucesso há mais de {max_h} h")
        out.append(st)
    return out


def report(rows: list[Status], now: datetime) -> str:
    bad = [r for r in rows if r.problems]
    lines = [f"Verificação de {brt(now)} (horário de Brasília).", ""]
    if bad:
        lines.append(f"**{len(bad)} de {len(rows)} produtos precisam de atenção:**")
        lines.append("")
        for r in bad:
            link = f" ([rodada]({r.run_url}))" if r.run_url else ""
            lines.append(f"- **{r.label}:** {'; '.join(r.problems)}{link}")
    else:
        lines.append(f"Todos os {len(rows)} produtos estão em dia.")
    lines += ["", "<details><summary>Todos os produtos</summary>", "",
              "| Produto | Publicado | Início | Fim da previsão | Última rodada |",
              "|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r.label} | {brt(r.published)} | {brt(r.first_frame)} | {brt(r.last_frame)} | {r.last_run} |")
    lines += ["", "</details>"]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", default="model-health.md")
    ap.add_argument("--now", help="ISO time, for tests")
    args = ap.parse_args()
    now = parse_time(args.now) if args.now else datetime.now(timezone.utc)
    rows = check(now)
    text = report(rows, now)
    with open(args.report, "w", encoding="utf-8") as fh:
        fh.write(text)
    alert = any(r.problems for r in rows)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(f"alert={'true' if alert else 'false'}\n")
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
