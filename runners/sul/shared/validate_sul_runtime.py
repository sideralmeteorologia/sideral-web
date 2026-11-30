#!/usr/bin/env python3
from __future__ import annotations
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
REQUIRED = ("shared/ensure_eccodes_tools.sh","shared/ensure_wrf_runtime.sh","shared/run_sul_checkpoint_segment.sh","shared/run_sul_restart_segment.sh","shared/run_sul_wrf_with_source.sh","shared/sul_grid.py","shared/test_sul_grid.py","shared/sul_artifact_bundle.py","shared/test_sul_artifact_bundle.py","shared/sul_postprocess.py","shared/sul_variable_catalog.json","shared/merge_sul_products.py","icon/run_sul_icon_wrf.sh","icon/fetch_icon_wrf_step.py","icon/select_tarc_icon_run.py","icon/Vtable.ICONp","../shared/fetch_gfs_land_support.py","../shared/Vtable.GFS_SOIL")

def main() -> None:
    base = ROOT / "runners" / "sul"
    missing = [name for name in REQUIRED if not (base / name).is_file()]
    if missing: raise SystemExit("Arquivos obrigatorios ausentes: " + ", ".join(missing))
    catalog = json.loads((base / "shared/sul_variable_catalog.json").read_text(encoding="utf-8"))
    domain = catalog.get("domain", {})
    expected = (4, 271, 335, 4000, 4000, 270, 334)
    mass = domain.get("massGrid", {})
    actual = (int(catalog.get("resolutionKm",-1)), int(domain.get("e_we",-1)), int(domain.get("e_sn",-1)), int(domain.get("dx_m",-1)), int(domain.get("dy_m",-1)), int(mass.get("west_east",-1)), int(mass.get("south_north",-1)))
    if actual != expected: raise SystemExit(f"Grade WRF incorreta: esperado {expected}, recebido {actual}")
    scripts = [p for p in base.rglob("*") if p.is_file() and p.suffix in {".sh",".py",".json"} and p.name not in {"validate_sul_runtime.py","test_sul_grid.py"}]
    combined = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in scripts)
    forbidden = ("runners/tarc", "run_tarc", "3000", "361", "445")
    found = [term for term in forbidden if term in combined]
    if found: raise SystemExit("Referencias antigas detectadas: " + ", ".join(found))
    cp = (base / "shared/run_sul_checkpoint_segment.sh").read_text(encoding="utf-8")
    rs = (base / "shared/run_sul_restart_segment.sh").read_text(encoding="utf-8")
    wr = (base / "shared/run_sul_wrf_with_source.sh").read_text(encoding="utf-8")
    if "WRF_DX_METERS:-4000" not in cp or "WRF_E_WE:-271" not in cp or "WRF_E_SN:-335" not in cp: raise SystemExit("Orquestrador nao fixa a grade 4 km")
    if "SUCCESS COMPLETE WRF" not in rs or ".expected_next_restart" not in rs: raise SystemExit("Restart sem validacao de conclusao/saida")
    if "from sul_grid import validate_wrf_grid" not in (base / "shared/sul_postprocess.py").read_text(encoding="utf-8"): raise SystemExit("Pos-processador nao usa o validador de grade WRF")
    bundle = (base / "shared/sul_artifact_bundle.py").read_text(encoding="utf-8")
    if "sul-checkpoint-f003.tar" not in bundle or "sul-diagnostics-failure.tar" not in bundle: raise SystemExit("Empacotador de artefatos WRF incompleto")
    workflow = (ROOT / ".github/workflows/teste-wrf.yml").read_text(encoding="utf-8")
    if "path: sul-checkpoint-f003.tar" not in workflow or "extract-checkpoint" not in workflow: raise SystemExit("Checkpoint nao usa TAR portavel com restauracao")
    if "path: sul-diagnostics-failure.tar" not in workflow: raise SystemExit("Diagnosticos nao usam TAR portavel")
    if "/bin/bash /ensure_runtime.sh /work/run" not in wr: raise SystemExit("Runtime nao provisionado no cold start")
    if "WRF_BOUNDARY_ONLY" not in wr: raise SystemExit("Modo de preparacao de contorno ausente")
    print("PREFLIGHT OK: Teste Wrf | Sul | 4 km | 271x335 | ICON | restart segmentado | JSON Release")

if __name__ == "__main__": main()
