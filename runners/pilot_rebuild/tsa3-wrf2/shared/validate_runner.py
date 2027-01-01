#!/usr/bin/env python3
from __future__ import annotations
import json, py_compile, shlex, subprocess
from pathlib import Path

BASE=Path(__file__).resolve().parents[1]
REQUIRED=[
 "profile.env","icon/run_icon_wrf.sh","ecmwf/ecmwf_levels.py","shared/test_ecmwf_levels.py","icon/icon_model_levels.py","shared/test_icon_model_levels.py","icon/select_icon_run.py","icon/Vtable.ICONp",
 "shared/run_segment.sh","shared/run_wrf_with_source.sh","shared/run_restart_segment.sh","shared/postprocess.py",
 "shared/artifact_bundle.py","shared/merge_products.py","shared/grid.py","shared/ensure_eccodes_tools.sh",
 "shared/ensure_wrf_runtime.sh","shared/fetch_gfs_land_support.py","shared/Vtable.GFS_SOIL",
 "shared/wrf_vertical_profile.py","shared/extract_wrf_severe_core.py","shared/severe_diagnostics_catalog.json",
 "shared/test_wrf_vertical_profile.py","shared/test_artifact_bundle.py","shared/test_wrf_postprocess.py","shared/test_merge_products.py",
 "shared/cells3d.py","shared/test_cells3d.py","shared/severe_parcel.py","shared/test_severe_parcel.py","shared/check_products.py","shared/resource_watch.sh","shared/ensure_swap.sh","shared/bench_microphysics.sh",
 "catalogs/wrf.json","catalogs/wrf2.json"
]
def read_env():
    result={}
    for line in (BASE/"profile.env").read_text(encoding="utf-8").splitlines():
        line=line.strip()
        if not line or line.startswith("#") or "=" not in line: continue
        key,value=line.split("=",1)
        parsed=shlex.split(value)
        result[key]=parsed[0] if parsed else ""
    return result
def main():
    missing=[name for name in REQUIRED if not (BASE/name).is_file() or (BASE/name).stat().st_size==0]
    if missing: raise SystemExit("Arquivos do piloto ausentes: "+", ".join(missing))
    env=read_env()
    required=("WRF_PRODUCT_MODEL","WRF_PRODUCT_MODEL_WRF2","WRF_PRODUCT_KEY","WRF_PRODUCT_KEY_WRF2",
              "WRF_TARGET_RESOLUTION_KM","WRF_DX_METERS","WRF_E_WE","WRF_E_SN","WRF_TIME_STEP",
              "WRF_MPI_PROCS","WRF_FORECAST_HOURS","ICON_SOURCE_XSIZE","ICON_SOURCE_YSIZE")
    for key in required:
        if not env.get(key): raise SystemExit("Configuração ausente: "+key)
    if int(env["WRF_FORECAST_HOURS"])%3: raise SystemExit("Horizonte WRF deve ser divisível em segmentos de 3h")
    try:
        xsize=int(env["ICON_SOURCE_XSIZE"]); ysize=int(env["ICON_SOURCE_YSIZE"])
        xfirst=float(env["ICON_SOURCE_XFIRST"]); yfirst=float(env["ICON_SOURCE_YFIRST"])
        xinc=float(env["ICON_SOURCE_XINC"]); yinc=float(env["ICON_SOURCE_YINC"])
        lon_min=float(env["WRF_APPROX_LON_MIN"]); lon_max=float(env["WRF_APPROX_LON_MAX"])
        lat_min=float(env["WRF_APPROX_LAT_MIN"]); lat_max=float(env["WRF_APPROX_LAT_MAX"])
        xlast=xfirst+(xsize-1)*xinc; ylast=yfirst+(ysize-1)*yinc
        if xsize<2 or ysize<2 or xinc<=0 or yinc<=0:
            raise ValueError("dimensões/incrementos inválidos")
        if xfirst>lon_min or xlast<lon_max or yfirst>lat_min or ylast<lat_max:
            raise SystemExit(
                f"Grade ICON [{xfirst}, {xlast}] x [{yfirst}, {ylast}] não cobre "
                f"domínio WRF [{lon_min}, {lon_max}] x [{lat_min}, {lat_max}]"
            )
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(f"Janela ICON/domínio WRF inválidos: {exc}") from exc
    for variant in ("wrf","wrf2"):
        cat=json.loads((BASE/"catalogs"/(variant+".json")).read_text(encoding="utf-8"))
        model=env["WRF_PRODUCT_MODEL" if variant=="wrf" else "WRF_PRODUCT_MODEL_WRF2"]
        key=env["WRF_PRODUCT_KEY" if variant=="wrf" else "WRF_PRODUCT_KEY_WRF2"]
        if cat.get("model")!=model or cat.get("modelKey")!=key:
            raise SystemExit(f"Catálogo {variant} incompatível: model={cat.get('model')}, key={cat.get('modelKey')}")
        severe=cat.get("severe_diagnostics") or cat.get("severeDiagnostics") or []
        helper=json.loads((BASE/"shared"/"severe_diagnostics_catalog.json").read_text(encoding="utf-8"))
        expected_fields={item["id"] for item in helper.get("fields",[])}
        actual_fields={item if isinstance(item,str) else item.get("id") for item in severe}
        if actual_fields != expected_fields:
            missing=sorted(expected_fields-actual_fields)
            extra=sorted(actual_fields-expected_fields)
            raise SystemExit(f"Catálogo {variant} divergente; ausentes={missing}; extras={extra}")
    for path in BASE.rglob("*.py"):
        py_compile.compile(str(path),doraise=True)
    for path in BASE.rglob("*.sh"):
        subprocess.run(["bash","-n",str(path)],check=True)
        content=path.read_text(encoding="utf-8")
        if ("restore_" + "wrf_runtime.py") in content or ("runners/" + "shared/") in content:
            raise SystemExit(f"Dependência da arquitetura antiga detectada: {path}")
    print(f"PILOT CLONE OK: {BASE.name} | {env['WRF_TARGET_RESOLUTION_KM']} km | "
          f"{env['WRF_E_WE']}x{env['WRF_E_SN']} | ICON | WRF1/WRF2 | "
          f"F000-F{env['WRF_FORECAST_HOURS']}")
if __name__=="__main__": main()
