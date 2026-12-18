#!/usr/bin/env python3
"""Publish final model products to GitHub Releases and a CORS-readable raw branch."""
from __future__ import annotations

import gzip
import hashlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

# GitHub git repositories reject individual files >100 MiB. Keep raw assets
# below 50 MiB so Git blobs remain portable and reliable.
MAX_CHUNK_BYTES = 45 * 1024 * 1024
MAX_RELEASE_ASSETS = 850
MAX_RAW_BRANCH_BYTES = 350 * 1024 * 1024
MAX_RAW_BRANCH_FILES = 250
SKIP_PARTS = {
    "restart", "restarts", "checkpoint", "checkpoints", "rsl", "raw",
    "input", "inputs", "logs", "log", "__pycache__", "wrf_diagnostics",
}
PRODUCT_MARKERS = ("release-assets", "products", "product", "publish", "severe", "output")
DATA_SUFFIXES = {
    ".json", ".geojson", ".npz", ".npy", ".nc", ".nc4", ".grib", ".grib2",
    ".grb", ".grb2", ".csv", ".parquet", ".zip", ".gz", ".tar", ".png",
    ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bin", ".dat",
}
# Every network operation below (git push, gh release *, raw CDN checks) used to
# run exactly once; a single transient 5xx/timeout among hundreds of calls
# failed the whole publication. Retry with linear backoff.
NETWORK_ATTEMPTS = 4
NETWORK_BACKOFF_SECONDS = 15
# raw.githubusercontent.com can answer 404 for a few minutes after a branch is
# first pushed or force-pushed; keep checking before declaring a failure.
RAW_CHECK_ATTEMPTS = 8
RAW_CHECK_BACKOFF_SECONDS = 20
FINAL_ARTIFACT_MARKERS = (
    "wrf-final-", "sideral-global-nwp-", "sideral-multimodels-", "sideral-soundings-",
)


def env_flag(name: str, default: bool) -> bool:
    value = os.environ.get(name, "").strip().lower()
    if not value:
        return default
    return value not in {"0", "false", "no", "off"}


def env_int(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    return int(value) if value else default


def get(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def supported(path: str, name: str) -> bool:
    filename = Path(path).name.lower()
    workflow_name = name.lower()
    if not path.startswith(".github/workflows/") or "publish-model-releases" in filename:
        return False
    if any(x in filename for x in ("validate-", "watchdog", "maestro", "launchpad")):
        return False
    return (
        "wrf" in filename
        or "sondagens" in filename
        or "multimodel" in filename
        or "global-nwp" in filename
        or "multimodel" in workflow_name
        or "global nwp" in workflow_name
    )


def slug(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", value).strip("-") or "model"


def product_key(path: str, name: str) -> str:
    stem = Path(path).stem
    lowered = stem.lower()
    workflow_name = name.lower()
    if "global-nwp" in lowered or "global nwp" in workflow_name:
        return "global-nwp"
    if "multimodel" in lowered or "multimodel" in workflow_name:
        return "multimodels-025"

    # Generic/manual entry points share the same model-specific Release tags
    # as their dedicated source workflows instead of creating a competing
    # generic "manual" product.
    manual_products = {
        "sideral-brasil-wrf": ("brasil-wrf-21km", True),
        "cbr-wrf": ("cbr-wrf-4km", True),
        "cim-wrf-5km": ("cim-wrf-5km", True),
        "cim-wrf-8km": ("cim-wrf-8km", True),
        "metbr-wrf": ("metbr-wrf-4km", True),
        "tarc-wrf": ("tarc-wrf-3km", True),
    }
    if lowered in manual_products:
        prefix, include_variant = manual_products[lowered]
        source = get("SOURCE_MODEL", "icon").lower() or "icon"
        variant = get("MODEL_VARIANT", "wrf").lower() or "wrf"
        return slug(f"{prefix}-{variant}-{source}" if include_variant else f"{prefix}-{source}")
    return slug(stem)

def command(args: list[str], capture: bool = False) -> subprocess.CompletedProcess[str]:
    print("+", " ".join(args[:5]), flush=True)
    return subprocess.run(
        args,
        check=True,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )


def command_retry(args: list[str], attempts: int | None = None) -> None:
    """Run an idempotent network command, retrying transient failures."""
    total = attempts or NETWORK_ATTEMPTS
    for attempt in range(1, total + 1):
        try:
            command(args)
            return
        except subprocess.CalledProcessError as exc:
            if attempt == total:
                raise
            delay = NETWORK_BACKOFF_SECONDS * attempt
            print(
                f"::warning::{' '.join(args[:3])} falhou (exit {exc.returncode}); "
                f"tentativa {attempt}/{total}, nova tentativa em {delay}s",
                flush=True,
            )
            time.sleep(delay)


def fetch_raw(url: str, headers: dict[str, str]) -> tuple[int, str, bytes]:
    """GET a raw.githubusercontent.com URL, waiting out CDN propagation."""
    last: Exception | None = None
    for attempt in range(1, RAW_CHECK_ATTEMPTS + 1):
        try:
            with urlopen(Request(url, headers=headers, method="GET"), timeout=60) as response:
                return (
                    response.status,
                    response.headers.get("Access-Control-Allow-Origin", ""),
                    response.read(),
                )
        except (HTTPError, URLError, TimeoutError) as exc:
            last = exc
            if attempt < RAW_CHECK_ATTEMPTS:
                delay = RAW_CHECK_BACKOFF_SECONDS * attempt
                print(f"Raw ainda indisponível ({exc}); nova verificação em {delay}s: {url}", flush=True)
                time.sleep(delay)
    raise RuntimeError(f"raw.githubusercontent.com não serviu {url}: {last}")


def ignored(rel: Path) -> bool:
    for part in rel.parts:
        low = part.lower()
        if low in SKIP_PARTS or "checkpoint" in low or low.startswith("rsl."):
            return True
        if low.startswith(("wrfout_d", "wrfrst_d", "cbr-wrfout-", "tarc-wrfout-", "metbr-wrfout-")):
            return True
    filename = rel.name.lower()
    if filename.startswith(("wrfout", "wrfrst", "rsl.")):
        return True
    if rel.suffix.lower() in {".log", ".tmp", ".cache", ".pyc"}:
        return True
    return False


def final_artifact_directory(path: Path) -> bool:
    name = path.name.lower()
    return any(name.startswith(prefix) for prefix in FINAL_ARTIFACT_MARKERS)


def product_file(path: Path, artifact_root: Path) -> bool:
    rel = path.relative_to(artifact_root)
    if not rel.parts or ignored(rel):
        return False
    dirs = [part.lower() for part in rel.parts[:-1]]
    under_product = any(
        marker in part or part.endswith("_json") or part.endswith("_severe")
        for part in dirs for marker in PRODUCT_MARKERS
    )
    if under_product:
        return True
    return rel.suffix.lower() in DATA_SUFFIXES or rel.name.lower().endswith(".tar.gz")


def collect(root: Path) -> list[tuple[Path, str]]:
    if not root.is_dir():
        raise FileNotFoundError(f"Artifacts directory missing: {root}")

    # Ignore intermediate segment artifacts. They contain checkpoint/raw model
    # data; only the completed workflow's final product artifacts are public.
    artifact_dirs = sorted(
        path for path in root.iterdir() if path.is_dir() and final_artifact_directory(path)
    )
    chosen: dict[str, tuple[Path, int]] = {}
    for artifact_dir in artifact_dirs:
        priority = 2 if "register-run" in artifact_dir.name.lower() else 1
        for path in sorted(artifact_dir.rglob("*")):
            if not path.is_file() or path.is_symlink() or not product_file(path, artifact_dir):
                continue
            logical = path.relative_to(artifact_dir).as_posix()
            prior = chosen.get(logical)
            if prior is None or priority >= prior[1]:
                chosen[logical] = (path, priority)

    return [(path, logical) for logical, (path, _) in sorted(chosen.items())]


def safe_name(logical: str) -> str:
    rel = Path(logical)
    parent = "--".join(slug(part) for part in rel.parts[:-1])
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", rel.stem).strip("-") or "data"
    suffix = rel.suffix
    digest = hashlib.sha256(logical.encode("utf-8")).hexdigest()[:10]
    prefix = f"{parent}--" if parent else ""
    max_stem = max(16, 170 - len(prefix) - len(suffix) - len(digest) - 1)
    return f"{prefix}{stem[:max_stem]}-{digest}{suffix}"


def split_file(source: Path, logical: str, assets_dir: Path) -> tuple[list[dict], dict]:
    size = source.stat().st_size
    filename = safe_name(logical)
    mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    source_hash = hashlib.sha256()
    parts: list[dict] = []
    with source.open("rb") as reader:
        index = 0
        while True:
            block = reader.read(MAX_CHUNK_BYTES)
            if not block:
                break
            index += 1
            asset_name = filename if size <= MAX_CHUNK_BYTES else f"{filename}.part{index:03d}"
            target = assets_dir / asset_name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(block)
            source_hash.update(block)
            parts.append({
                "name": asset_name,
                "size": len(block),
                "sha256": hashlib.sha256(block).hexdigest(),
                "contentType": mime,
                "part": index,
            })

    record = {
        "path": logical,
        "size": size,
        "sha256": source_hash.hexdigest(),
        "contentType": mime,
        "parts": parts,
    }
    if len(parts) == 1:
        record["asset"] = parts[0]["name"]
    else:
        record["chunked"] = True
        record["reassemble"] = "Concatenate parts in ascending part order to reconstruct the original file."
    return parts, record


def write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def publish_raw_branch(repo: str, branch: str, asset_paths: list[Path],
                       manifest: dict) -> str:
    """Publish one bounded CORS-readable snapshot branch containing its assigned chunks."""
    stage = Path(get("RELEASE_ASSETS_DIR", "release-assets")).resolve().parent / f"raw-{slug(branch)}"
    if stage.exists():
        shutil.rmtree(stage)
    (stage / "assets").mkdir(parents=True)
    for asset in asset_paths:
        target = stage / "assets" / asset.name
        try:
            os.link(asset, target)
        except OSError:
            shutil.copy2(asset, target)

    write_json(stage / "manifest.json", manifest)
    command(["gh", "auth", "setup-git"])
    command(["git", "init", str(stage)])
    command(["git", "-C", str(stage), "config", "user.name", "github-actions[bot]"])
    command([
        "git", "-C", str(stage), "config", "user.email",
        "41898282+github-actions[bot]@users.noreply.github.com",
    ])
    command(["git", "-C", str(stage), "add", "-A"])
    command(["git", "-C", str(stage), "commit", "-m", f"Publish latest {manifest['productId']} raw shard"])
    command(["git", "-C", str(stage), "remote", "add", "origin", f"https://github.com/{repo}.git"])
    command_retry(["git", "-C", str(stage), "push", "--force", "origin", f"HEAD:refs/heads/{branch}"])

    manifest_url = f"https://raw.githubusercontent.com/{repo}/{branch}/manifest.json"
    status, cors, body = fetch_raw(
        manifest_url,
        {"Origin": "https://sideral-browser-check.example", "Cache-Control": "no-cache"},
    )
    if status != 200:
        raise RuntimeError(f"Raw manifest returned HTTP {status} for {branch}")
    if cors != "*":
        raise RuntimeError(f"raw.githubusercontent.com CORS header is not '*': {cors!r}")
    check = json.loads(body.decode("utf-8"))
    if check.get("productId") != manifest["productId"]:
        raise RuntimeError(f"Downloaded raw manifest has a different productId in {branch}")
    if asset_paths:
        asset_url = f"https://raw.githubusercontent.com/{repo}/{branch}/assets/{quote(asset_paths[0].name)}"
        status, cors, _ = fetch_raw(asset_url, {"Origin": "https://sideral-browser-check.example"})
        if status != 200 or cors != "*":
            raise RuntimeError(f"Raw asset CORS/HTTP verification failed: {asset_url}")
    return manifest_url


def existing_release_assets(repo: str, tag: str) -> list[str] | None:
    result = subprocess.run(
        ["gh", "release", "view", tag, "--repo", repo, "--json", "assets"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if result.returncode != 0:
        return None
    return [item["name"] for item in json.loads(result.stdout).get("assets", [])]


def publish_release(repo: str, tag: str, title: str, notes_path: Path,
                    asset_paths: list[Path], commit_sha: str) -> None:
    if not asset_paths:
        raise RuntimeError("No data assets prepared for Release.")
    old_assets = None
    for attempt in range(1, NETWORK_ATTEMPTS + 1):
        # Re-check on every attempt: a create whose response was lost may
        # already have produced the Release, and a second create would fail.
        old_assets = existing_release_assets(repo, tag)
        try:
            if old_assets is None:
                command([
                    "gh", "release", "create", tag, "--repo", repo, "--title", title,
                    "--notes-file", str(notes_path), "--prerelease",
                    # Target the current default branch, not the older forecast commit.
                    # GitHub's release API rejects GITHUB_TOKEN when target_commitish
                    # differs from default branch because the target commit changes
                    # .github/workflows; the source forecast SHA remains in manifest.workflow.commit.
                    "--target", "main",
                ])
                old_assets = []
            else:
                command([
                    "gh", "release", "edit", tag, "--repo", repo, "--title", title,
                    "--notes-file", str(notes_path), "--prerelease",
                ])
            break
        except subprocess.CalledProcessError:
            if attempt == NETWORK_ATTEMPTS:
                raise
            time.sleep(NETWORK_BACKOFF_SECONDS * attempt)

    # Upload (with --clobber, so retries are idempotent) BEFORE deleting stale
    # assets: a failed upload must not leave a Release without its old data.
    for start in range(0, len(asset_paths), 40):
        command_retry([
            "gh", "release", "upload", tag,
            *[str(path) for path in asset_paths[start:start + 40]],
            "--repo", repo, "--clobber",
        ])
    keep = {path.name for path in asset_paths}
    for old_name in old_assets or []:
        if old_name not in keep:
            command_retry(["gh", "release", "delete-asset", tag, old_name, "--repo", repo, "--yes"])


def central_supported(path: str, name: str) -> bool:
    """Legacy workflow_run publishing is disabled; producers publish directly."""
    return False

def check() -> int:
    path, name = get("SOURCE_WORKFLOW_PATH"), get("SOURCE_WORKFLOW_NAME")
    enabled = central_supported(path, name)
    print(f"Central Release publishing enabled={enabled}: {path or name}")
    if get("GITHUB_OUTPUT"):
        with open(get("GITHUB_OUTPUT"), "a", encoding="utf-8") as stream:
            stream.write(f"enabled={'true' if enabled else 'false'}\n")
    return 0


def expand_json_gzip(files: list[tuple[Path, str]], work_dir: Path) -> list[tuple[Path, str]]:
    """Preserve .json.gz and add a plain .json twin for direct browser JSON parsing."""
    result = list(files)
    existing = {logical for _, logical in files}
    work_dir.mkdir(parents=True, exist_ok=True)
    for source, logical in files:
        if not logical.lower().endswith(".json.gz"):
            continue
        plain_logical = logical[:-3]
        if plain_logical in existing:
            continue
        target = work_dir / Path(plain_logical)
        target.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(source, "rb") as reader, target.open("wb") as writer:
            shutil.copyfileobj(reader, writer, length=4 * 1024 * 1024)
        result.append((target, plain_logical))
        existing.add(plain_logical)
    return sorted(result, key=lambda item: item[1])


def release_tag_for_index(root_tag: str, index: int) -> str:
    if index == 0:
        return root_tag
    return f"{root_tag.removesuffix('-latest')}-part-{index + 1:03d}"


def group_release_assets(asset_paths: list[Path]) -> list[list[Path]]:
    return [asset_paths[start:start + MAX_RELEASE_ASSETS]
            for start in range(0, len(asset_paths), MAX_RELEASE_ASSETS)]


def group_raw_assets(asset_paths: list[Path]) -> list[list[Path]]:
    max_files = env_int("RAW_BRANCH_MAX_FILES", MAX_RAW_BRANCH_FILES)
    groups: list[list[Path]] = []
    current: list[Path] = []
    current_bytes = 0
    for asset in asset_paths:
        size = asset.stat().st_size
        if current and (
            current_bytes + size > MAX_RAW_BRANCH_BYTES
            or len(current) >= max_files
        ):
            groups.append(current)
            current, current_bytes = [], 0
        current.append(asset)
        current_bytes += size
    if current:
        groups.append(current)
    return groups


def cleanup_stale_release_shards(repo: str, root_tag: str, keep_tags: set[str]) -> None:
    prefix = f"{root_tag.removesuffix('-latest')}-part-"
    result = subprocess.run(
        ["gh", "release", "list", "--repo", repo, "--limit", "1000", "--json", "tagName"],
        text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if result.returncode != 0:
        print(f"::warning::Could not list old Release shards: {result.stderr.strip()}")
        return
    for item in json.loads(result.stdout):
        tag = str(item.get("tagName", ""))
        if tag.startswith(prefix) and tag not in keep_tags:
            command(["gh", "release", "delete", tag, "--repo", repo, "--cleanup-tag", "--yes"])


def cleanup_stale_raw_shards(repo: str, root_branch: str, keep_branches: set[str]) -> None:
    prefix = f"refs/heads/{root_branch}-raw-"
    result = subprocess.run(
        ["git", "ls-remote", "--heads", f"https://github.com/{repo}.git", f"{prefix}*"],
        text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if result.returncode != 0:
        print(f"::warning::Could not list old raw branches: {result.stderr.strip()}")
        return
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) != 2:
            continue
        branch = fields[1].removeprefix("refs/heads/")
        if branch.startswith(f"{root_branch}-raw-") and branch not in keep_branches:
            command(["git", "push", f"https://github.com/{repo}.git", "--delete", branch])


def cleanup_live_branches(repo: str, root_branch: str) -> None:
    """Remove as branches da publicação parcial (publish_partial_release.py); a final as substitui."""
    prefix = f"{root_branch}-live-"
    result = subprocess.run(
        ["git", "ls-remote", "--heads", f"https://github.com/{repo}.git", f"refs/heads/{prefix}*"],
        text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if result.returncode != 0:
        print(f"::warning::Could not list partial (live) branches: {result.stderr.strip()}")
        return
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[1].removeprefix("refs/heads/").startswith(prefix):
            subprocess.run(["git", "push", f"https://github.com/{repo}.git", "--delete",
                            fields[1].removeprefix("refs/heads/")])


def run() -> int:
    repo = get("SOURCE_REPOSITORY", get("GITHUB_REPOSITORY"))
    run_id = get("SOURCE_RUN_ID")
    path, name = get("SOURCE_WORKFLOW_PATH"), get("SOURCE_WORKFLOW_NAME")
    if not repo or not run_id:
        raise RuntimeError("SOURCE_REPOSITORY and SOURCE_RUN_ID are required.")
    if not supported(path, name):
        print(f"Skipping non-model workflow: {path or name}")
        return 0

    source_branch = get("SOURCE_BRANCH", get("GITHUB_REF_NAME"))
    if source_branch and source_branch != "main":
        print(f"Skipping Release publication outside main: {source_branch}")
        return 0

    artifacts_root = Path(get("SOURCE_ARTIFACTS_DIR", "model-artifacts")).resolve()
    files = collect(artifacts_root)
    if not files:
        raise RuntimeError(
            f"No final product files found for {path or name}; refusing to report a successful Release."
        )

    output = Path(get("RELEASE_ASSETS_DIR", "release-assets")).resolve()
    if output.exists():
        shutil.rmtree(output)
    (output / "assets").mkdir(parents=True)
    # Produtos com muitos arquivos (Global NWP) desligam as cópias .json: elas
    # dobram o volume e o número de arquivos; o navegador usa DecompressionStream.
    json_twins = env_flag("PUBLISH_JSON_TWINS", True)
    # Cada ativo de Release é uma requisição de criação de conteúdo na API do
    # GitHub (limite secundário ~500/hora). Com milhares de arquivos, a
    # publicação não termina; esses produtos servem dados só pelas branches raw
    # e a Release leva apenas o manifesto.
    release_data = env_flag("PUBLISH_DATA_TO_RELEASE", True)
    if json_twins:
        files = expand_json_gzip(files, output.parent / "expanded-json")

    json_products = [
        logical for _, logical in files
        if Path(logical).suffix.lower() in {".json", ".geojson"}
        or logical.lower().endswith(".json.gz")
    ]
    if not json_products:
        raise RuntimeError(
            f"No JSON products found for {path or name}; refusing to publish a data-only Release."
        )
    for source, logical in files:
        lower = logical.lower()
        if lower.endswith(".json.gz"):
            try:
                with gzip.open(source, "rt", encoding="utf-8") as stream:
                    json.load(stream)
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise RuntimeError(f"Invalid gzip JSON product: {logical}: {exc}") from exc
        elif Path(logical).suffix.lower() in {".json", ".geojson"}:
            try:
                with source.open("r", encoding="utf-8") as stream:
                    json.load(stream)
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise RuntimeError(f"Invalid JSON product: {logical}: {exc}") from exc
    print(f"Validated {len(json_products)} browser-readable JSON product(s) among {len(files)} final files.")

    key = product_key(path, name)
    tag = f"sideral-data-{key}-latest"
    title = f"SIDERAL DATA | {key} | latest"
    branch = tag

    records: list[dict] = []
    release_assets: list[Path] = []
    for source, logical in files:
        parts, record = split_file(source, logical, output / "assets")
        records.append(record)
        release_assets.extend(output / "assets" / part["name"] for part in parts)
    if not release_assets:
        raise RuntimeError("No data assets prepared for Release or browser mirror.")

    release_groups = group_release_assets(release_assets) if release_data else [[]]
    release_shards = [
        {
            "index": index + 1,
            "tag": release_tag_for_index(tag, index),
            "url": f"https://github.com/{repo}/releases/tag/{release_tag_for_index(tag, index)}",
            "assetCount": len(group),
        }
        for index, group in enumerate(release_groups)
    ]
    release_map: dict[str, dict] = {}
    for index, group in enumerate(release_groups):
        shard_tag = release_tag_for_index(tag, index)
        release_base = f"https://github.com/{repo}/releases/download/{shard_tag}"
        for asset in group:
            release_map[asset.name] = {
                "tag": shard_tag,
                "url": f"{release_base}/{quote(asset.name)}",
            }

    raw_groups = group_raw_assets(release_assets)
    raw_shards: list[dict] = []
    raw_branch_map: dict[str, str] = {}
    for index, group in enumerate(raw_groups):
        raw_branch = branch if index == 0 else f"{branch}-raw-{index + 1:03d}"
        raw_shards.append({
            "index": index + 1,
            "branch": raw_branch,
            "manifestUrl": f"https://raw.githubusercontent.com/{repo}/{raw_branch}/manifest.json",
            "assetCount": len(group),
            "bytes": sum(item.stat().st_size for item in group),
        })
        for asset in group:
            raw_branch_map[asset.name] = raw_branch

    release_meta_by_name = {
        part["name"]: part for record in records for part in record["parts"]
    }
    if len(release_meta_by_name) != len(release_assets):
        raise RuntimeError("Duplicate asset names generated; refusing an ambiguous manifest.")

    for asset in release_assets:
        part = release_meta_by_name[asset.name]
        shard_release = release_map.get(asset.name)
        raw_branch = raw_branch_map[asset.name]
        raw_base = f"https://raw.githubusercontent.com/{repo}/{raw_branch}"
        if shard_release:
            part["releaseTag"] = shard_release["tag"]
            part["releaseUrl"] = shard_release["url"]
        part["rawBranch"] = raw_branch
        part["url"] = f"{raw_base}/assets/{quote(asset.name)}"

    manifest = {
        "schema": "sideral-model-release-v1",
        "publisherVersion": 2,
        "productId": key,
        "releaseTag": tag,
        "releaseUrl": f"https://github.com/{repo}/releases/tag/{tag}",
        "releaseApiUrl": f"https://api.github.com/repos/{repo}/releases/tags/{tag}",
        "rawBranch": branch,
        "rawManifestUrl": f"https://raw.githubusercontent.com/{repo}/{branch}/manifest.json",
        "manifestUrl": f"https://raw.githubusercontent.com/{repo}/{branch}/manifest.json",
        "rawBaseUrl": f"https://raw.githubusercontent.com/{repo}/{branch}",
        "storage": "raw.githubusercontent.com",
        "releaseShards": release_shards,
        "rawShards": raw_shards,
        "workflow": {
            "name": name,
            "path": path,
            "runId": run_id,
            "runUrl": get("SOURCE_RUN_URL"),
            "branch": get("SOURCE_BRANCH"),
            "commit": get("SOURCE_COMMIT_SHA"),
            "completedAt": get("SOURCE_COMPLETED_AT"),
        },
        "publishedAt": datetime.now(timezone.utc).isoformat(),
        "fileCount": len(records),
        "assetCount": len(release_assets),
        "files": records,
        "notes": [
            "Cada arquivo final é listado individualmente com SHA-256, tamanho, MIME type e partes.",
            (
                "Arquivos .json.gz são preservados e também publicados como .json sem compressão para leitura direta no navegador."
                if json_twins else
                "Arquivos .json.gz são publicados só comprimidos; descompacte no navegador com DecompressionStream('gzip')."
            ),
            "Arquivos grandes são divididos em partes de até 45 MiB, descritas em parts.",
            (
                "Os ativos são distribuídos em várias Releases quando necessário; consulte releaseShards."
                if release_data else
                "Os dados ficam só nas branches raw (parts[].url); a Release contém apenas este manifesto."
            ),
            "O espelho raw usa branches limitadas por volume; parts[].url aponta para a branch que contém cada parte.",
            "O publicador preserva os outros arquivos de dados sem modificar o conteúdo meteorológico.",
        ],
    }
    manifest_path = output / "manifest.json"
    write_json(manifest_path, manifest)
    raw_manifest_url = manifest["rawManifestUrl"]

    keep_raw_branches = {item["branch"] for item in raw_shards}
    for index, group in enumerate(raw_groups):
        shard_branch = raw_shards[index]["branch"]
        publish_raw_branch(repo, shard_branch, group, manifest)

    notes = output / "release-notes.md"
    keep_release_tags = set()
    for index, group in enumerate(release_groups):
        shard_tag = release_tag_for_index(tag, index)
        keep_release_tags.add(shard_tag)
        shard_title = title if index == 0 else f"{title} | parte {index + 1:03d}"
        notes.write_text(
            "\n".join([
                f"# {shard_title}", "",
                "Publicação automática dos produtos finais do Sideral Meteorologia.", "",
                f"- Workflow: {name}",
                f"- Execução: {get('SOURCE_RUN_URL')}",
                f"- Commit: {get('SOURCE_COMMIT_SHA')}",
                f"- Arquivos lógicos: {len(records)}",
                f"- Ativos nesta Release: {len(group) + (1 if index == 0 else 0)}",
                *([] if release_data else [
                    "- Dados servidos só pelas branches raw; esta Release leva apenas o manifesto.",
                ]),
                f"- Manifesto para navegador: {raw_manifest_url}",
                f"- Release principal: https://github.com/{repo}/releases/tag/{tag}",
                f"- Releases adicionais: {len(release_groups) - 1}",
                f"- Branches raw de dados: {len(raw_groups)}",
                "",
                "Use o manifesto principal para localizar todos os arquivos e URLs públicas CORS.",
            ]) + "\n",
            encoding="utf-8",
        )
        assets = list(group)
        if index == 0:
            assets.append(manifest_path)
        publish_release(repo, shard_tag, shard_title, notes, assets, get("SOURCE_COMMIT_SHA"))

    cleanup_stale_release_shards(repo, tag, keep_release_tags)
    cleanup_stale_raw_shards(repo, branch, keep_raw_branches)
    cleanup_live_branches(repo, branch)

    print(
        f"Published {key}: {len(records)} logical files, {len(release_assets)} assets, "
        f"{len(release_groups)} Releases, {len(raw_groups)} raw branches, manifest={raw_manifest_url}"
    )
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in {"check", "publish"}:
        raise SystemExit("Usage: publish_model_release.py check|publish")
    try:
        raise SystemExit(check() if sys.argv[1] == "check" else run())
    except Exception as exc:
        print(f"Release publisher failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
