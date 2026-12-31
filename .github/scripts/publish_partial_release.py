#!/usr/bin/env python3
"""Publicação parcial de um produto WRF ao fim de cada segmento.

Cada segmento envia só os arquivos novos (os 3 horários dele, o metadata.json
atualizado e o que mais mudou) para uma branch própria
``sideral-data-<produto>-latest-live-<run>-sNN``. O manifesto da branch principal
``sideral-data-<produto>-latest`` passa a listar todos os horários da rodada até
ali; arquivos já enviados por segmentos anteriores da MESMA rodada são
reaproveitados pelo SHA-256, sem novo envio.

Regras de segurança:
- só substitui o que está no site se a previsão nova termina depois da publicada;
- nunca sobrescreve a publicação final (não parcial) da mesma rodada;
- a Release não é tocada: a publicação final continua igual e limpa as branches live.

Uso: publish_partial_release.py <pasta-do-produto-mesclado>
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
import publish_model_release as pmr  # noqa: E402

LIVE_MARK = "-live-"


def fetch_json(url: str) -> dict | None:
    request = Request(url, headers={"Cache-Control": "no-cache", "User-Agent": "sideral-partial-publisher"})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=60) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            if exc.code == 404:
                return None
            if attempt == 2:
                raise
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
    return None


def last_frame_time(metadata: dict | None) -> str:
    frames = (metadata or {}).get("frames") or []
    return max((str(item.get("time", "")) for item in frames), default="")


def published_state(repo: str, branch: str) -> tuple[dict | None, dict | None]:
    manifest = fetch_json(f"https://raw.githubusercontent.com/{repo}/{branch}/manifest.json")
    if not manifest:
        return None, None
    record = next((item for item in manifest.get("files") or [] if item.get("path") == "metadata.json"), None)
    if not record or len(record.get("parts") or []) != 1 or not record["parts"][0].get("url"):
        return manifest, None
    return manifest, fetch_json(record["parts"][0]["url"])


def live_branches(repo: str, branch: str) -> list[str]:
    result = subprocess.run(
        ["git", "ls-remote", "--heads", f"https://github.com/{repo}.git", f"refs/heads/{branch}{LIVE_MARK}*"],
        text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if result.returncode != 0:
        print(f"::warning::Não foi possível listar branches live: {result.stderr.strip()}")
        return []
    names = []
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) == 2:
            names.append(fields[1].removeprefix("refs/heads/"))
    return names


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("Uso: publish_partial_release.py <pasta-do-produto-mesclado>")
    products = Path(sys.argv[1]).resolve()
    repo = pmr.get("SOURCE_REPOSITORY", pmr.get("GITHUB_REPOSITORY"))
    run_id = pmr.get("SOURCE_RUN_ID")
    path, name = pmr.get("SOURCE_WORKFLOW_PATH"), pmr.get("SOURCE_WORKFLOW_NAME")
    segment = int(pmr.get("SEGMENT_INDEX", "0"))
    # Cada publicação precisa de branches live próprias: o push é forçado e apagaria os
    # arquivos que o manifesto anterior ainda aponta. Hora a hora usa sNN-hHH.
    label = pmr.get("PARTIAL_LIVE_LABEL", "") or f"s{segment:02d}"
    if not repo or not run_id or not path:
        raise RuntimeError("SOURCE_REPOSITORY, SOURCE_RUN_ID e SOURCE_WORKFLOW_PATH são obrigatórios.")
    if pmr.get("SOURCE_BRANCH", pmr.get("GITHUB_REF_NAME")) != "main":
        print("Publicação parcial só roda na main.")
        return 0
    if not pmr.supported(path, name) or "smoke" in path.lower() or "teste" in path.lower():
        print(f"Workflow sem publicação parcial: {path}")
        return 0

    metadata = json.loads((products / "metadata.json").read_text(encoding="utf-8"))
    new_end = last_frame_time(metadata)
    if not new_end:
        raise RuntimeError("metadata.json parcial sem frames.")

    key = pmr.product_key(path, name)
    branch = f"sideral-data-{key}-latest"
    manifest_now, metadata_now = published_state(repo, branch)
    published_run = str(((manifest_now or {}).get("workflow") or {}).get("runId", ""))
    published_end = last_frame_time(metadata_now)
    same_run = published_run == run_id

    if same_run and not (manifest_now or {}).get("partial"):
        print("A publicação final desta rodada já está no ar; nada a fazer.")
        return 0
    if published_end and published_end >= new_end:
        print(f"Site já tem previsão até {published_end} (rodada {published_run}); "
              f"parcial desta rodada vai até {new_end}. Mantendo a publicada.")
        return 0

    # Monta os registros do mesmo jeito que a publicação final.
    work = Path(pmr.get("RUNNER_TEMP", "/tmp")) / f"partial-publish-{key}"
    if work.exists():
        shutil.rmtree(work)
    assets_dir = work / "assets"
    assets_dir.mkdir(parents=True)
    files = sorted(
        (item, item.relative_to(products).as_posix())
        for item in products.rglob("*") if item.is_file() and not item.is_symlink()
    )
    if pmr.env_flag("PUBLISH_JSON_TWINS", True):
        files = pmr.expand_json_gzip(files, work / "expanded-json")

    previous = {}
    if same_run:
        previous = {item.get("path"): item for item in (manifest_now or {}).get("files") or []}

    records: list[dict] = []
    new_assets: list[Path] = []
    reused = 0
    for source, logical in files:
        old = previous.get(logical)
        if old and old.get("size") == source.stat().st_size and all(part.get("url") for part in old.get("parts") or []):
            digest = hashlib.sha256()
            with source.open("rb") as reader:
                for block in iter(lambda: reader.read(8 << 20), b""):
                    digest.update(block)
            if digest.hexdigest() == old.get("sha256"):
                records.append(old)
                reused += 1
                continue
        parts, record = pmr.split_file(source, logical, assets_dir)
        records.append(record)
        new_assets.extend(assets_dir / part["name"] for part in parts)

    # Distribui os arquivos novos em branches live desta rodada e segmento.
    groups = pmr.group_raw_assets(new_assets) if new_assets else []
    live_names = []
    branch_of: dict[str, str] = {}
    for index, group in enumerate(groups):
        live = f"{branch}{LIVE_MARK}{run_id}-{label}" + (f"-{index + 1}" if index else "")
        live_names.append(live)
        for asset in group:
            branch_of[asset.name] = live
    for record in records:
        for part in record["parts"]:
            live = branch_of.get(part["name"])
            if live:
                part["rawBranch"] = live
                part["url"] = f"https://raw.githubusercontent.com/{repo}/{live}/assets/{quote(part['name'])}"

    used_branches = sorted({part["rawBranch"] for record in records for part in record["parts"]})
    total_hours = metadata.get("availableForecastHours", metadata.get("forecastHours"))
    manifest = {
        "schema": "sideral-model-release-v1",
        "publisherVersion": 2,
        "productId": key,
        "partial": True,
        "availableUntil": new_end,
        "availableForecastHours": total_hours,
        "segmentsAvailable": metadata.get("segmentsAvailable"),
        "segmentsTotal": metadata.get("segmentsTotal"),
        "releaseTag": f"sideral-data-{key}-latest",
        "releaseUrl": f"https://github.com/{repo}/releases/tag/sideral-data-{key}-latest",
        "rawBranch": branch,
        "rawManifestUrl": f"https://raw.githubusercontent.com/{repo}/{branch}/manifest.json",
        "manifestUrl": f"https://raw.githubusercontent.com/{repo}/{branch}/manifest.json",
        "rawBaseUrl": f"https://raw.githubusercontent.com/{repo}/{branch}",
        "storage": "raw.githubusercontent.com",
        "releaseShards": [],
        "rawShards": [
            {"index": i + 1, "branch": b, "manifestUrl": f"https://raw.githubusercontent.com/{repo}/{b}/manifest.json"}
            for i, b in enumerate([branch] + [b for b in used_branches if b != branch])
        ],
        "workflow": {
            "name": name, "path": path, "runId": run_id,
            "runUrl": pmr.get("SOURCE_RUN_URL"), "branch": pmr.get("SOURCE_BRANCH"),
            "commit": pmr.get("SOURCE_COMMIT_SHA"),
            "completedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        "publishedAt": datetime.now(timezone.utc).isoformat(),
        "fileCount": len(records),
        "assetCount": sum(len(record["parts"]) for record in records),
        "files": records,
        "notes": [
            "Publicação PARCIAL: rodada ainda em andamento; os horários crescem durante a integração.",
            "Os dados ficam só nas branches raw (parts[].url). A Release recebe a rodada completa ao final.",
        ],
    }

    # Envia primeiro os dados, depois o manifesto (quem lê o manifesto já acha os arquivos).
    for index, group in enumerate(groups):
        pmr.publish_raw_branch(repo, live_names[index], group, manifest)
    pmr.publish_raw_branch(repo, branch, [], manifest)

    # Branches live de rodadas anteriores não são mais referenciadas.
    for old in live_branches(repo, branch):
        if f"{LIVE_MARK}{run_id}-" not in old:
            subprocess.run(["git", "push", f"https://github.com/{repo}.git", "--delete", old],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    print(f"Parcial publicada: {key} até {new_end} ({total_hours} h), {len(records)} arquivos, "
          f"{len(new_assets)} enviados agora, {reused} reaproveitados.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # nunca derruba o segmento: o step usa continue-on-error
        print(f"::warning::Publicação parcial falhou: {exc}", file=sys.stderr)
        raise SystemExit(1)
