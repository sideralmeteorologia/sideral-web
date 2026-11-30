#!/usr/bin/env python3
"""Rebuild an isolated ICON-only WRF runtime from versioned runner profiles."""
from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNNERS = ROOT / "runners"
WRF = ROOT / "wrf"


def detect_profile() -> str:
    family = os.getenv("FAMILY", "").strip().lower()
    workflow = os.getenv("GITHUB_WORKFLOW", "").lower()
    resolution = (
        os.getenv("RESOLUTION_KM")
        or os.getenv("CIM_RESOLUTION_KM")
        or os.getenv("WRF_TARGET_RESOLUTION_KM")
        or os.getenv("WRF_EXPECTED_RESOLUTION_KM")
        or ""
    ).strip()

    if family == "cim":
        if resolution == "4":
            return "cim4"
        if resolution == "8":
            return "cim8"
        if resolution == "5":
            return "cim5"
        raise SystemExit(f"Resolução CIM inválida/ausente: {resolution!r}")

    if family in {"sudeste", "sideral-sudeste"} or "sudeste" in workflow:
        return "sudeste"
    if family in {"cbr", "metbr", "tarc"}:
        return family
    if family == "sul" or "teste wrf" in workflow:
        return "sul"
    if "metbr" in workflow:
        return "metbr"
    if "cbr" in workflow:
        return "cbr"
    if "cim" in workflow:
        if resolution == "4":
            return "cim4"
        if resolution == "8" or "8 km" in workflow:
            return "cim8"
        return "cim5"
    if "tarc" in workflow:
        return "tarc"
    raise SystemExit(
        "Não foi possível identificar o perfil WRF. "
        f"FAMILY={family!r}; GITHUB_WORKFLOW={workflow!r}; RESOLUTION_KM={resolution!r}"
    )


def install_python_dependencies() -> None:
    """Install and import-check the exact scientific Python stack before WRF runs."""
    requirements = RUNNERS / "requirements-wrf.txt"
    if not requirements.is_file():
        raise SystemExit(f"Arquivo de dependências WRF ausente: {requirements}")
    command = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--user",
        "--disable-pip-version-check",
        "--requirement",
        str(requirements),
    ]
    print("Instalando runtime Python WRF:", " ".join(command), flush=True)
    subprocess.run(command, cwd=ROOT, check=True)
    for module in ("numpy", "netCDF4", "xarray", "requests"):
        importlib.import_module(module)
    print("Dependências WRF importadas: numpy, netCDF4, xarray, requests", flush=True)


def copy_flat(source: Path, destination: Path) -> int:
    if not source.is_dir():
        return 0
    count = 0
    for item in sorted(source.iterdir()):
        target = destination / item.name
        if item.is_file():
            shutil.copy2(item, target)
            count += 1
        elif item.is_dir() and item.name == "bin":
            shutil.copytree(item, target, dirs_exist_ok=True)
            count += sum(1 for x in item.rglob("*") if x.is_file())
    return count


def main() -> None:
    if os.getenv("WRF_SKIP_PYTHON_DEP_INSTALL", "").strip() == "1":
        print("WRF_SKIP_PYTHON_DEP_INSTALL=1: dependências serão instaladas após setup-python.", flush=True)
    else:
        install_python_dependencies()
    profile = detect_profile()
    source_model = (
        os.getenv("SOURCE_MODEL")
        or os.getenv("METBR_SOURCE_MODEL")
        or "icon"
    ).strip().lower()
    variant = os.getenv("MODEL_VARIANT", "wrf").strip().lower()
    if source_model != "icon":
        raise SystemExit(
            f"Fonte atmosférica não permitida: {source_model!r}; os runners ativos usam somente ICON."
        )
    if variant not in {"wrf", "wrf2"}:
        raise SystemExit(f"MODEL_VARIANT inválida: {variant!r}")

    base = RUNNERS / profile
    for required_dir in (base / "shared", base / "icon"):
        if not required_dir.is_dir():
            raise SystemExit(f"Diretório obrigatório ausente: {required_dir}")
    if variant == "wrf2" and not (base / "wrf2").is_dir():
        raise SystemExit(f"Runner WRF2 não versionado para {profile}: {base / 'wrf2'}")

    # Never inherit scripts from a prior run or from the retired root wrf/ tree.
    shutil.rmtree(WRF, ignore_errors=True)
    WRF.mkdir(parents=True, exist_ok=True)
    copied = copy_flat(base / "shared", WRF)
    copied += copy_flat(base / "icon", WRF)
    if variant == "wrf2":
        copied += copy_flat(base / "wrf2", WRF)

    # This directory is the single source of truth for cross-domain helpers.
    # Copy it last so regional duplicates cannot override the shared engine.
    copied += copy_flat(RUNNERS / "shared", WRF)

    required = (
        "Vtable.ICONp",
        "Vtable.GFS_SOIL",  # ancillary land-surface fields only; never atmospheric fallback
        "extract_wrf_severe.py",
        "extract_wrf_severe_core.py",
        "wrf_vertical_profile.py",
        "severe_diagnostics_catalog.json",
        "ensure_eccodes_tools.sh",
    )
    missing = [name for name in required if not (WRF / name).is_file()]
    if missing:
        raise SystemExit(
            f"Runtime incompleto para {profile}/{variant}: " + ", ".join(missing)
        )

    print(
        f"WRF runtime restaurado: profile={profile}, source=ICON, "
        f"variant={variant}, copied_files={copied}"
    )


if __name__ == "__main__":
    main()
