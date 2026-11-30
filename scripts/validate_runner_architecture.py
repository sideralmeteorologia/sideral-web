#!/usr/bin/env python3
"""Validate the versioned ICON-only WRF1/WRF2 runtime architecture."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
RUNNERS = ROOT / "runners"
ACTIVE = set(["cbr-wrf-4km-icon.yml","cbr-wrf-4km-wrf2-icon.yml","tarc-wrf-3km-icon.yml","tarc-wrf-3km-wrf2-icon.yml","sudeste-wrf-4km-icon.yml","sudeste-wrf-4km-wrf2-icon.yml","sudeste-wrf-5km-icon.yml","sudeste-wrf-5km-wrf2-icon.yml","metbr-wrf-4km-icon.yml","metbr-wrf-4km-wrf2-icon.yml","cim-wrf-4km-icon.yml","cim-wrf-4km-wrf2-icon.yml","cim-wrf-5km-icon.yml","cim-wrf-5km-wrf2-icon.yml","cim-wrf-8km-icon.yml","cim-wrf-8km-wrf2-icon.yml","teste-wrf.yml"])
SEVERE_FIELDS = set(["stp","scp","srh01","srh03","bulkShear06","effectiveBulkShear","lclHeight","cin","sbcape","mlcape","mucapeWrf2","pwat","thetaE850","thetaEAdvection","wind850","wind500","vorticity500","omega700","mslp","thickness","dewpoint2m","kIndex","totalTotals","wind10mMax","windGust10m","updraftHelicityMax","updraftVelocityMax","downdraftVelocityMax","columnMeanVerticalVelocity","hourlyMeanVerticalVelocity","graupelColumnMax","graupelColumnIntegral","hailDiameterLowestLevelMax","hailDiameterColumnMax","reflectivityColumnMax"])
PROFILES = ("cbr", "tarc", "sudeste", "metbr", "cim4", "cim5", "cim8")
errors: list[str] = []

actual = {p.name for p in WORKFLOWS.glob("*.yml") if "wrf" in p.name.lower()}
if actual != ACTIVE:
    errors.append(
        f"workflows WRF ativos divergentes: ausentes={sorted(ACTIVE-actual)}, "
        f"extras={sorted(actual-ACTIVE)}"
    )

for name in sorted(ACTIVE):
    path = WORKFLOWS / name
    if not path.is_file():
        continue
    content = path.read_text(encoding="utf-8")
    if name != "teste-wrf.yml" and ".github/scripts/restore_wrf_runtime.py" not in content:
        errors.append(f"{name}: não restaura o runtime isolado com dependências validadas")
    if "numpy>=2" in content or "numpy==2" in content:
        errors.append(f"{name}: instalação de NumPy 2 não permitida no runtime WRF fixado")
    if name.startswith("metbr-"):
        if "WRF_SKIP_PYTHON_DEP_INSTALL: '1'" not in content:
            errors.append(f"{name}: METBR deve adiar instalação até setup-python")
        if "-r runners/requirements-wrf.txt" not in content:
            errors.append(f"{name}: extrator final não instala o manifesto de dependências")
    if name.startswith("cbr-") and "-r runners/requirements-wrf.txt" not in content:
        errors.append(f"{name}: agregador CBR não instala o manifesto de dependências")
    if name.startswith(("cim-", "tarc-", "sudeste-")) and 'import numpy, netCDF4, xarray, requests' not in content:
        errors.append(f"{name}: não testa os imports científicos após restaurar o runtime")
    try:
        cfg = yaml.load(content, Loader=yaml.BaseLoader) or {}
    except yaml.YAMLError as exc:
        errors.append(f"{name}: YAML inválido: {exc}")
        continue
    env = cfg.get("env", {})
    variant = "wrf2" if "wrf2-icon" in name else "wrf"
    expected_tomorrow = "1" if variant == "wrf2" else "0"
    for key, expected in (
        ("SOURCE_MODEL", "icon"),
        ("MODEL_VARIANT", variant),
        ("WRF2_TOMORROW", expected_tomorrow),
    ):
        if str(env.get(key, "")).lower() != expected:
            errors.append(f"{name}: {key} deveria ser {expected!r}, veio {env.get(key)!r}")
    if name.startswith(("tarc-", "sudeste-")):
        for asset in ("tarc_products/grid.json", "tarc_products/vertical-f000.npz"):
            if asset not in content:
                errors.append(f"{name}: não valida o asset nativo {asset}")
    if name.startswith(("cbr-", "cim-")):
        for asset in ("grid.json", "vertical-f000.npz"):
            if asset not in content:
                errors.append(f"{name}: não reúne o asset F000 {asset}")
    if name.startswith("metbr-"):
        for asset in ("metbr_products/grid.json", "metbr_products/vertical-f000.npz"):
            if asset not in content:
                errors.append(f"{name}: não valida o asset nativo {asset}")
        metbr_expected = {
            "WRF_TARGET_RESOLUTION_KM": "4",
            "WRF_DX_METERS": "4000",
            "WRF_DY_METERS": "4000",
            "WRF_E_WE": "301",
            "WRF_E_SN": "361",
            "WRF_TIME_STEP": "20",
            "WRF_HISTORY_INTERVAL_MINUTES": "60",
        }
        for key, expected in metbr_expected.items():
            if str(env.get(key, "")) != expected:
                errors.append(f"{name}: {key} deveria ser {expected!r}, veio {env.get(key)!r}")
    if re.search(r"run_[a-z0-9_]*(?:ecmwf|gfs)_wrf\.sh|run_metbr_gfs_segment\.sh|fetch_ecmwf_wrf_input\.py", content, re.I):
        errors.append(f"{name}: executor atmosférico ECMWF/GFS antigo referenciado")
    if "ecmwf-opendata" in content.lower():
        errors.append(f"{name}: instalação do cliente ECMWF sem uso")

core = RUNNERS / "shared" / "extract_wrf_severe_core.py"
vertical_profile = RUNNERS / "shared" / "wrf_vertical_profile.py"
catalog_path = RUNNERS / "shared" / "severe_diagnostics_catalog.json"
if not core.is_file():
    errors.append("Núcleo severo comum ausente em runners/shared/")
if not vertical_profile.is_file():
    errors.append("Exportador comum de perfil vertical/Skew-T ausente em runners/shared/")
else:
    try:
        compile(vertical_profile.read_text(encoding="utf-8"), str(vertical_profile), "exec")
    except SyntaxError as exc:
        errors.append(f"Exportador de perfil vertical com sintaxe inválida: {exc}")
if not catalog_path.is_file():
    errors.append("Catálogo severo comum ausente em runners/shared/")
else:
    try:
        severe_catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        declared = {item["id"] for item in severe_catalog.get("fields", [])}
        if declared != SEVERE_FIELDS:
            errors.append(
                f"Catálogo severo divergente: ausentes={sorted(SEVERE_FIELDS-declared)}, "
                f"extras={sorted(declared-SEVERE_FIELDS)}"
            )
    except Exception as exc:
        errors.append(f"Catálogo severo inválido: {exc}")

for profile in PROFILES:
    base = RUNNERS / profile
    for folder in ("icon", "shared", "wrf2"):
        if not (base / folder).is_dir():
            errors.append(f"{profile}: camada obrigatória ausente: {folder}/")
    for obsolete in ("gfs", "ecmwf"):
        if (base / obsolete).exists():
            errors.append(f"{profile}: diretório atmosférico legado permanece: {obsolete}/")

for catalog_path in RUNNERS.rglob("*catalog*.json"):
    try:
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    except Exception as exc:
        errors.append(f"{catalog_path.relative_to(ROOT)}: JSON inválido: {exc}")
        continue
    relative = catalog_path.relative_to(RUNNERS)
    if (
        relative.parts[0] in PROFILES
        and len(relative.parts) >= 3
        and relative.parts[-2] in {"shared", "wrf2"}
    ):
        declared = set(catalog.get("severe_diagnostics", []))
        if declared != SEVERE_FIELDS:
            errors.append(
                f"{catalog_path.relative_to(ROOT)}: catálogo severo divergente: "
                f"ausentes={sorted(SEVERE_FIELDS-declared)}, extras={sorted(declared-SEVERE_FIELDS)}"
            )

parameter_profiles = {
    "cbr.env": {"WRF_TARGET_RESOLUTION_KM", "WRF_DX_METERS", "WRF_DY_METERS", "WRF_E_WE", "WRF_E_SN"},
    "tarc.env": {"WRF_TARGET_RESOLUTION_KM", "WRF_DX_METERS", "WRF_DY_METERS", "WRF_E_WE", "WRF_E_SN"},
    "sudeste-4km.env": {"WRF_TARGET_RESOLUTION_KM", "WRF_DX_METERS", "WRF_DY_METERS", "WRF_E_WE", "WRF_E_SN"},
    "sudeste-5km.env": {"WRF_TARGET_RESOLUTION_KM", "WRF_DX_METERS", "WRF_DY_METERS", "WRF_E_WE", "WRF_E_SN"},
    "metbr.env": {"WRF_TARGET_RESOLUTION_KM", "WRF_DX_METERS", "WRF_DY_METERS", "WRF_E_WE", "WRF_E_SN"},
    "cim4.env": {"WRF_TARGET_RESOLUTION_KM", "WRF_DX_METERS", "WRF_DY_METERS", "WRF_E_WE", "WRF_E_SN"},
    "cim5.env": {"WRF_TARGET_RESOLUTION_KM", "WRF_DX_METERS", "WRF_DY_METERS", "WRF_E_WE", "WRF_E_SN"},
    "cim8.env": {"WRF_TARGET_RESOLUTION_KM", "WRF_DX_METERS", "WRF_DY_METERS", "WRF_E_WE", "WRF_E_SN"},
}
for filename, required in parameter_profiles.items():
    path = RUNNERS / "parameters" / filename
    if not path.is_file():
        errors.append(f"Perfil de parâmetros ausente: {path.relative_to(ROOT)}")
        continue
    present = {
        line.split("=", 1)[0]
        for line in path.read_text(encoding="utf-8").splitlines()
        if line and not line.lstrip().startswith("#") and "=" in line
    }
    missing = sorted(required - present)
    if missing:
        errors.append(f"{filename}: parâmetros ausentes: {', '.join(missing)}")

requirements_path = RUNNERS / "requirements-wrf.txt"
if not requirements_path.is_file():
    errors.append("requirements-wrf.txt ausente: dependências WRF não são reproduzíveis")
else:
    requirements = {
        line.strip().split("#", 1)[0].strip()
        for line in requirements_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    for dependency in (
        "numpy==1.26.4",
        "netCDF4==1.7.5.1.post1",
        "xarray==2026.9.0",
        "requests==2.32.5",
    ):
        if dependency not in requirements:
            errors.append(f"requirements-wrf.txt: dependência obrigatória ausente: {dependency}")
restore_runtime = ROOT / ".github" / "scripts" / "restore_wrf_runtime.py"
if restore_runtime.is_file():
    restore_source = restore_runtime.read_text(encoding="utf-8")
    if "install_python_dependencies()" not in restore_source or "requirements-wrf.txt" not in restore_source:
        errors.append("restore_wrf_runtime.py não instala a lista central de dependências WRF")

for relative in (
    "cbr/shared/run_cbr_checkpoint_segment.sh",
    "cim4/shared/run_cim4_checkpoint_segment.sh",
    "cim5/shared/run_cim4_checkpoint_segment.sh",
    "cim8/shared/run_cim4_checkpoint_segment.sh",
    "tarc/shared/run_tarc_checkpoint_segment.sh",
    "sudeste/shared/run_tarc_checkpoint_segment.sh",
    "sul/shared/run_sul_checkpoint_segment.sh",
):
    script = RUNNERS / relative
    if not script.is_file():
        errors.append(f"executor de segmento ausente: {relative}")
        continue
    source = script.read_text(encoding="utf-8")
    if "pip install" in source:
        errors.append(f"{relative}: instalação Python avulsa/não fixada dentro do executor")
    if "import numpy, netCDF4, xarray, requests" not in source:
        errors.append(f"{relative}: não testa os imports científicos antes do pós-processamento")

for relative in (
    "metbr/shared/run_wrf_with_source.sh",
    "metbr/shared/run_metbr_checkpoint_segment.sh",
):
    runner = RUNNERS / relative
    if runner.is_file():
        source = runner.read_text(encoding="utf-8")
        if 'WRF_E_WE:-301' not in source or 'WRF_E_SN:-361' not in source:
            errors.append(f"{relative}: defaults não preservam a grade escalonada 301x361")

metbr_parameters = RUNNERS / "parameters" / "metbr.env"
if metbr_parameters.is_file():
    settings = {}
    for line in metbr_parameters.read_text(encoding="utf-8").splitlines():
        if line and not line.lstrip().startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            settings[key.strip()] = value.strip()
    if (settings.get("WRF_E_WE"), settings.get("WRF_E_SN")) != ("301", "361"):
        errors.append("METBR: e_we/e_sn devem ser 301x361 para produzir 300x360 pontos de massa")
for relative in (
    "metbr/shared/metbr_variable_catalog.json",
    "metbr/wrf2/metbr_variable_catalog.json",
):
    path = RUNNERS / relative
    if path.is_file():
        try:
            domain = json.loads(path.read_text(encoding="utf-8")).get("domain", {})
            if (domain.get("e_we"), domain.get("e_sn")) != (301, 361):
                errors.append(f"{relative}: dimensão escalonada deve ser 301x361")
            if domain.get("massGrid") != {"west_east": 300, "south_north": 360}:
                errors.append(f"{relative}: massGrid deve ser 300x360")
        except Exception as exc:
            errors.append(f"{relative}: não foi possível validar geometria: {exc}")

for relative in (
    "cbr/shared/cbr_postprocess.py",
    "tarc/shared/tarc_postprocess.py",
    "cim4/shared/cim4_postprocess.py",
    "metbr/shared/metbr_extract_json.py",
):
    path = RUNNERS / relative
    if not path.is_file():
        errors.append(f"pós-processador WRF ausente: {relative}")
    elif "write_profile_outputs" not in path.read_text(encoding="utf-8"):
        errors.append(f"{relative}: não exporta o perfil vertical F000 comum")

pilot_workflow = WORKFLOWS / "teste-wrf.yml"
if pilot_workflow.is_file() and "runners/requirements-wrf.txt" not in pilot_workflow.read_text(encoding="utf-8"):
    errors.append("teste-wrf.yml: piloto SUL não usa requirements-wrf.txt")

for script in sorted(RUNNERS.rglob("*wrf_with_source.sh")):
    source = script.read_text(encoding="utf-8", errors="replace")
    if not re.search(r"(?im)^\s*nwp_diagnostics\s*=\s*1\s*,?", source):
        errors.append(f"{script.relative_to(ROOT)}: namelist.input sem nwp_diagnostics=1")
    if not re.search(r"(?im)^\s*do_radar_ref\s*=\s*1\s*,?", source):
        errors.append(f"{script.relative_to(ROOT)}: namelist.input sem do_radar_ref=1")

# Parse every versioned Python source in every active and shared runner.
# A hand-maintained allowlist previously missed the Sudeste copy of tarc_postprocess.py.
python_files = sorted(RUNNERS.rglob("*.py"))
if not python_files:
    errors.append("Nenhum script Python foi encontrado em runners/")
for script in python_files:
    try:
        source = script.read_text(encoding="utf-8")
        compile(source, str(script.relative_to(ROOT)), "exec")
    except (OSError, UnicodeError, SyntaxError) as exc:
        errors.append(
            f"{script.relative_to(ROOT)}: Python inválido ou ilegível: {exc}"
        )

required_python_runtime = (
    "shared/extract_wrf_severe_core.py",
    "shared/wrf_vertical_profile.py",
    "shared/test_wrf_vertical_profile.py",
    "cbr/shared/cbr_postprocess.py",
    "cbr/shared/cbr_extract_json.py",
    "tarc/shared/tarc_postprocess.py",
    "sudeste/shared/tarc_postprocess.py",
    "cim4/shared/cim4_postprocess.py",
    "cim5/shared/cim4_postprocess.py",
    "cim8/shared/cim4_postprocess.py",
    "metbr/shared/metbr_extract_json.py",
)
for relative in required_python_runtime:
    if not (RUNNERS / relative).is_file():
        errors.append(f"script Python requerido ausente: runners/{relative}")

for script in sorted(RUNNERS.rglob("*.sh")):
    result = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    if result.returncode:
        errors.append(f"{script.relative_to(ROOT)}: sintaxe Bash inválida: {result.stderr.strip()[:300]}")

if (ROOT / "wrf").exists():
    errors.append("diretório raiz wrf/ ainda versionado; o runtime deve ser gerado de runners/")

if errors:
    print("\n".join(f"ERROR: {item}" for item in errors))
    sys.exit(1)
print(f"OK: {len(ACTIVE)} workflows ICON, WRF1/WRF2 isolados, {len(SEVERE_FIELDS)} diagnósticos e runtime único.")
