#!/usr/bin/env python3
"""Validate the independent pilot-clone WRF architecture."""
from __future__ import annotations

import json
import py_compile
import shlex
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
BASE = ROOT / "runners" / "pilot_rebuild"
RUNNERS = ROOT / "runners"

PROFILES = {
    "cbr4": ("cbr-wrf-4km-icon.yml", 42, 4, 4000, 401, 501, 20),
    "tarc3": ("tarc-wrf-3km-icon.yml", 48, 3, 3000, 361, 445, 18),
    "sudeste4": ("sudeste-wrf-4km-icon.yml", 48, 4, 4000, 337, 501, 20),
    "sudeste5": ("sudeste-wrf-5km-icon.yml", 48, 5, 5000, 269, 401, 24),
    "metbr4": ("metbr-wrf-4km-icon.yml", 42, 4, 4000, 301, 361, 20),
    "cim4": ("cim-wrf-4km-icon.yml", 42, 4, 4000, 559, 469, 20),
    "cim5": ("cim-wrf-5km-icon.yml", 42, 5, 5000, 447, 375, 25),
    "cim8": ("cim-wrf-8km-icon.yml", 42, 8, 8000, 280, 235, 30),
}
EXPECTED_BOUNDS = {
    "cbr4": (-50.1, -29.9, -21.2, 0.9),
    "tarc3": (-59.0, -48.0, -34.0, -22.0),
    "sudeste4": (-52.95, -38.05, -31.75, -13.17),
    "sudeste5": (-52.95, -38.05, -31.75, -13.17),
    "metbr4": (-65.0, -42.0, -38.0, -18.0),
    "cim4": (-63.6, -41.8, -35.6, -19.4),
    "cim5": (-63.6, -41.8, -35.6, -19.4),
    "cim8": (-63.6, -41.8, -35.6, -19.4),
}
REQUIRED_FILES = (
    "README.md",
    "profile.env",
    "icon/run_icon_wrf.sh",
    "icon/fetch_icon_wrf_step.py",
    "icon/select_icon_run.py",
    "icon/Vtable.ICONp",
    "shared/run_segment.sh",
    "shared/run_wrf_with_source.sh",
    "shared/run_restart_segment.sh",
    "shared/postprocess.py",
    "shared/artifact_bundle.py",
    "shared/merge_products.py",
    "shared/grid.py",
    "shared/ensure_eccodes_tools.sh",
    "shared/ensure_wrf_runtime.sh",
    "shared/fetch_gfs_land_support.py",
    "shared/Vtable.GFS_SOIL",
    "shared/wrf_vertical_profile.py",
    "shared/extract_wrf_severe_core.py",
    "shared/severe_diagnostics_catalog.json",
    "shared/test_wrf_vertical_profile.py",
    "shared/test_artifact_bundle.py",
    "shared/test_wrf_postprocess.py",
    "shared/test_merge_products.py",
    "shared/validate_runner.py",
    "catalogs/wrf.json",
    "catalogs/wrf2.json",
)
LEGACY_MARKERS = (
    "restore_wrf_runtime.py",
    "runners/sul/",
    "runners/shared/",
    "runners/cbr/",
    "runners/tarc/",
    "runners/sudeste/",
    "runners/metbr/",
    "runners/cim4/",
    "runners/cim5/",
    "runners/cim8/",
)

def parse_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        parsed = shlex.split(value)
        values[key] = parsed[0] if parsed else ""
    return values

def validate_runner(product_id: str, base_profile: str, variant: str) -> list[str]:
    errors: list[str] = []
    root = BASE / product_id
    missing = [name for name in REQUIRED_FILES if not (root / name).is_file() or (root / name).stat().st_size == 0]
    if missing:
        return [f"{product_id}: arquivos ausentes: {', '.join(missing)}"]

    config = parse_env(root / "profile.env")
    _, hours, resolution, dx, e_we, e_sn, time_step = PROFILES[base_profile]
    expected = {
        "WRF_TARGET_RESOLUTION_KM": str(resolution),
        "WRF_DX_METERS": str(dx),
        "WRF_DY_METERS": str(dx),
        "WRF_E_WE": str(e_we),
        "WRF_E_SN": str(e_sn),
        "WRF_TIME_STEP": str(time_step),
        "WRF_MPI_PROCS": "4",
        "WRF_HISTORY_INTERVAL_MINUTES": "60",
        "WRF_FORECAST_HOURS": str(hours),
    }
    for key, value in expected.items():
        if config.get(key) != value:
            errors.append(f"{product_id}: {key} deveria ser {value}, recebido {config.get(key)!r}")

    bound_keys = ("WRF_APPROX_LON_MIN", "WRF_APPROX_LON_MAX", "WRF_APPROX_LAT_MIN", "WRF_APPROX_LAT_MAX")
    expected_bounds = EXPECTED_BOUNDS[base_profile]
    actual_bounds: list[float] = []
    for key, value in zip(bound_keys, expected_bounds):
        try:
            actual = float(config[key])
        except (KeyError, TypeError, ValueError):
            errors.append(f"{product_id}: limite geográfico inválido/ausente: {key}")
            continue
        actual_bounds.append(actual)
        if abs(actual - value) > 1e-6:
            errors.append(f"{product_id}: {key} deveria ser {value}, recebido {actual}")

    try:
        xsize = int(config["ICON_SOURCE_XSIZE"])
        ysize = int(config["ICON_SOURCE_YSIZE"])
        xfirst = float(config["ICON_SOURCE_XFIRST"])
        yfirst = float(config["ICON_SOURCE_YFIRST"])
        xinc = float(config["ICON_SOURCE_XINC"])
        yinc = float(config["ICON_SOURCE_YINC"])
        if xsize < 2 or ysize < 2 or xinc <= 0 or yinc <= 0:
            raise ValueError("dimensões/incrementos devem ser positivos")
        xlast = xfirst + (xsize - 1) * xinc
        ylast = yfirst + (ysize - 1) * yinc
        lon_min, lon_max, lat_min, lat_max = expected_bounds
        if xfirst > lon_min or xlast < lon_max or yfirst > lat_min or ylast < lat_max:
            errors.append(
                f"{product_id}: grade regular ICON [{xfirst}, {xlast}] x [{yfirst}, {ylast}] "
                f"não cobre o domínio WRF [{lon_min}, {lon_max}] x [{lat_min}, {lat_max}]"
            )
    except (KeyError, TypeError, ValueError) as exc:
        errors.append(f"{product_id}: parâmetros da grade ICON inválidos: {exc}")

    for kind in ("wrf", "wrf2"):
        catalog_path = root / "catalogs" / f"{kind}.json"
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        model_key = "WRF_PRODUCT_MODEL" if kind == "wrf" else "WRF_PRODUCT_MODEL_WRF2"
        key_key = "WRF_PRODUCT_KEY" if kind == "wrf" else "WRF_PRODUCT_KEY_WRF2"
        if catalog.get("model") != config.get(model_key):
            errors.append(f"{product_id}: catálogo {kind} contém model={catalog.get('model')!r}, esperado {config.get(model_key)!r}")
        if catalog.get("modelKey") != config.get(key_key):
            errors.append(f"{product_id}: catálogo {kind} contém modelKey={catalog.get('modelKey')!r}, esperado {config.get(key_key)!r}")
        severe = catalog.get("severe_diagnostics") or catalog.get("severeDiagnostics") or []
        helper = json.loads((root / "shared" / "severe_diagnostics_catalog.json").read_text(encoding="utf-8"))
        expected_fields = {item["id"] for item in helper.get("fields", [])}
        actual_fields = {item if isinstance(item, str) else item.get("id") for item in severe}
        if actual_fields != expected_fields:
            errors.append(
                f"{product_id}: catálogo {kind} divergente; "
                f"ausentes={sorted(expected_fields-actual_fields)}, extras={sorted(actual_fields-expected_fields)}"
            )
        local_catalog = catalog.get("severe_diagnostics_catalog")
        expected_catalog = f"runners/pilot_rebuild/{product_id}/shared/severe_diagnostics_catalog.json"
        if local_catalog != expected_catalog:
            errors.append(f"{product_id}: catálogo {kind} aponta fora do clone: {local_catalog!r}")

    for path in [*root.rglob("*.py"), *root.rglob("*.sh")]:
        content = path.read_text(encoding="utf-8")
        for marker in LEGACY_MARKERS:
            if marker in content:
                errors.append(f"{product_id}: dependência antiga {marker!r} em {path.relative_to(root)}")
        if path.suffix == ".py":
            try:
                py_compile.compile(str(path), doraise=True)
            except py_compile.PyCompileError as exc:
                errors.append(f"{product_id}: Python inválido em {path.relative_to(root)}: {exc}")
        else:
            result = subprocess.run(["bash", "-n", str(path)], text=True, capture_output=True)
            if result.returncode:
                errors.append(f"{product_id}: Bash inválido em {path.relative_to(root)}: {result.stderr.strip()}")

    wps_runner = (root / "shared" / "run_wrf_with_source.sh").read_text(encoding="utf-8")
    restart_runner = (root / "shared" / "run_restart_segment.sh").read_text(encoding="utf-8")
    if '-e WRF_PRODUCT_ID="$WRF_PRODUCT_ID"' not in wps_runner:
        errors.append(f"{product_id}: WPS/REAL container não recebe WRF_PRODUCT_ID")
    if '-e WRF_PRODUCT_ID="$WRF_PRODUCT_ID"' not in restart_runner:
        errors.append(f"{product_id}: restart container não recebe WRF_PRODUCT_ID")

    post = (root / "shared" / "postprocess.py").read_text(encoding="utf-8")
    for marker in ("write_profile_outputs", "compute_severe", "validate_wrf_grid", "REFL_10CM"):
        if marker not in post:
            errors.append(f"{product_id}: pós-processador sem {marker}")
    segment = (root / "shared" / "run_segment.sh").read_text(encoding="utf-8")
    for marker in ("run_icon_wrf.sh", "run_restart_segment.sh", "artifact_bundle.py", "postprocess.py",
                   "WRF_ICON_VALIDATE_END_HOUR", "ICON_SOURCE_DATE=%s", "ICON_SOURCE_CYCLE=%s",
                   "ICON_OFFSET_HOURS=%s"):
        if marker not in segment:
            errors.append(f"{product_id}: orquestrador/checkpoint sem {marker}")

    icon_runner = (root / "icon" / "run_icon_wrf.sh").read_text(encoding="utf-8")
    for marker in ("WRF_ICON_VALIDATE_END_HOUR", "ICON_SOURCE_DATE", "ICON_SOURCE_CYCLE",
                   "ICON_OFFSET_HOURS", '--date "$ICON_SOURCE_DATE" --cycle "$ICON_SOURCE_CYCLE"',
                   '--end-hour "$((ICON_VALIDATE_END_HOUR+SOURCE_OFFSET))"',
                   "--allow-fallback"):
        if marker not in icon_runner:
            errors.append(f"{product_id}: seleção/lock de rodada ICON sem {marker}")
    return errors

def main() -> int:
    errors: list[str] = []
    product_workflows: set[str] = set()
    for base_id, (workflow, hours, *_rest) in PROFILES.items():
        for variant in ("wrf", "wrf2"):
            product_id = base_id + ("-wrf2" if variant == "wrf2" else "")
            path = WORKFLOWS / workflow.replace("-icon.yml", "-wrf2-icon.yml" if variant == "wrf2" else "-icon.yml")
            product_workflows.add(path.name)
            if not path.is_file():
                errors.append(f"workflow ausente: {path.name}")
                continue
            cfg = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader) or {}
            env = cfg.get("env", {})
            expected_tomorrow = "1" if variant == "wrf2" else "0"
            for key, value in (("SOURCE_MODEL", "icon"), ("MODEL_VARIANT", variant), ("WRF2_TOMORROW", expected_tomorrow), ("WRF_PRODUCT_ID", product_id)):
                if str(env.get(key, "")).lower() != value:
                    errors.append(f"{path.name}: {key} deveria ser {value!r}, recebido {env.get(key)!r}")
            if "workflow_dispatch" not in (cfg.get("on") or {}):
                errors.append(f"{path.name}: workflow_dispatch ausente")
            if (cfg.get("on") or {}).get("schedule"):
                errors.append(f"{path.name}: schedule automático inesperado")
            total = hours // 3
            jobs = cfg.get("jobs", {})
            expected_needs: set[str] = set()
            for index in range(total):
                job_id = f"seg{index:02d}"
                expected_needs.add(job_id)
                job = jobs.get(job_id, {})
                args = job.get("with", {})
                if job.get("uses") != "./.github/workflows/wrf-pilot-segment.yml":
                    errors.append(f"{path.name}: {job_id} não chama o segmento do piloto")
                for key, value in (
                    ("product_id", product_id),
                    ("model_variant", variant),
                    ("wrf2_tomorrow", expected_tomorrow),
                    ("start_hour", str(index * 3)),
                    ("end_hour", str(index * 3 + 3)),
                    ("segment_index", str(index)),
                    ("cold_start", "true" if index == 0 else "false"),
                    ("previous_hour", str(index * 3)),
                ):
                    if str(args.get(key, "")) != value:
                        errors.append(f"{path.name}: {job_id}.{key} deveria ser {value!r}, recebido {args.get(key)!r}")
                if index and job.get("needs") != f"seg{index-1:02d}":
                    errors.append(f"{path.name}: {job_id} não depende do segmento anterior")
            if set(jobs.get("publish", {}).get("needs", [])) != expected_needs:
                errors.append(f"{path.name}: publicação não depende de todos os segmentos")
            publish_steps = jobs.get("publish", {}).get("steps", [])
            if not any(".github/scripts/publish_model_release.py publish" in str(step.get("run", "")) for step in publish_steps):
                errors.append(f"{path.name}: workflow não publica JSON/NPZ em GitHub Release")
            if not any(str(step.get("uses", "")).startswith("actions/download-artifact@") for step in publish_steps):
                errors.append(f"{path.name}: publicação não consolida os produtos dos segmentos")
            errors.extend(validate_runner(product_id, base_id, variant))

    reusable_path = WORKFLOWS / "wrf-pilot-segment.yml"
    reusable = yaml.load(reusable_path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader) or {}
    inputs = (reusable.get("on") or {}).get("workflow_call", {}).get("inputs", {})
    if "artifact_run_id" not in inputs or str(inputs["artifact_run_id"].get("required")) != "false":
        errors.append("workflow de segmento não oferece artifact_run_id opcional para restart cross-run")

    artifact_input = inputs.get("artifact_run_id", {})
    if str(artifact_input.get("type")) != "string" or str(artifact_input.get("default")) != "0":
        errors.append("artifact_run_id deve ser string com default '0' para downloads cross-run")
    restart_smoke_path = WORKFLOWS / "wrf-pilot-smoke-restart.yml"
    if not restart_smoke_path.is_file():
        errors.append("workflow de smoke restart cross-run ausente")
    else:
        restart_smoke = yaml.load(restart_smoke_path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader) or {}
        restart_job = (restart_smoke.get("jobs") or {}).get("pilot-true-restart", {})
        run_id_expression = "$" + "{{ github.event.workflow_run.id }}"
        if restart_job.get("uses") != "./.github/workflows/wrf-pilot-segment.yml":
            errors.append("smoke restart não chama o executor reutilizável do piloto")
        if (restart_job.get("with") or {}).get("artifact_run_id") != run_id_expression:
            errors.append("smoke restart não baixa o checkpoint da execução cold start")
        if str((restart_job.get("with") or {}).get("cold_start")) != "false":
            errors.append("smoke restart está configurado como cold start")

    legacy_dirs = (
        "runners/cbr", "runners/tarc", "runners/sudeste",
        "runners/metbr", "runners/cim4", "runners/cim5", "runners/cim8",
    )
    for relative in legacy_dirs:
        directory = ROOT / relative
        if directory.is_dir():
            executable_or_config = [
                path.relative_to(ROOT).as_posix()
                for path in directory.rglob("*")
                if path.is_file() and path.suffix.lower() != ".json"
            ]
            if executable_or_config:
                errors.append(
                    f"{relative}: executores/parametros antigos não foram removidos: "
                    + ", ".join(executable_or_config)
                )

    obsolete_paths = (
        ".github/scripts/restore_wrf_runtime.py",
        ".github/scripts/wrf_artifact_bundle.py",
        "runners/parameters/cbr.env",
        "runners/parameters/tarc.env",
        "runners/parameters/sudeste-4km.env",
        "runners/parameters/sudeste-5km.env",
        "runners/parameters/metbr.env",
        "runners/parameters/cim4.env",
        "runners/parameters/cim5.env",
        "runners/parameters/cim8.env",
    )
    for relative in obsolete_paths:
        if (ROOT / relative).exists():
            errors.append(f"componente legado reapareceu: {relative}")
    if (ROOT / "wrf").exists():
        errors.append("a antiga pasta raiz wrf/ reapareceu")

    expected_active = product_workflows | {"teste-wrf.yml"}
    actual_active = {
        path.name for path in WORKFLOWS.glob("*.yml")
        if "wrf" in path.name.lower()
        and path.name not in {"wrf-pilot-segment.yml", "wrf-pilot-smoke-test.yml", "wrf-pilot-smoke-restart.yml"}
    }
    if actual_active != expected_active:
        errors.append(f"workflows ativos divergentes: ausentes={sorted(expected_active-actual_active)}, extras={sorted(actual_active-expected_active)}")

    retired_runner_dirs = ("cbr", "tarc", "sudeste", "metbr", "cim4", "cim5", "cim8")
    for name in retired_runner_dirs:
        path = RUNNERS / name
        if path.exists() and any(path.rglob("*")):
            errors.append(f"executor/catálogo regional legado deve permanecer removido: {path.relative_to(ROOT)}")
    retired_parameter_files = (
        "cbr.env", "tarc.env", "sudeste-4km.env", "sudeste-5km.env",
        "metbr.env", "cim4.env", "cim5.env", "cim8.env",
    )
    for name in retired_parameter_files:
        path = RUNNERS / "parameters" / name
        if path.exists():
            errors.append(f"parâmetro legado duplicado deve permanecer removido: {path.relative_to(ROOT)}")

    if errors:
        print("VALIDAÇÃO DE ARQUITETURA WRF FALHOU:")
        for error in errors:
            print(" - " + error)
        return 1
    print("ARQUITETURA WRF OK: 8 produtos, 16 clones independentes, WRF1/WRF2, ICON, MPI=4, segmentos de 3h, catálogos e perfil vertical.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
