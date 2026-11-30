#!/usr/bin/env python3
from __future__ import annotations
import argparse
import json
import shutil
from pathlib import Path

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    args = parser.parse_args()
    root = Path(args.root).resolve()
    merged_dir = root / "merged"
    merged_dir.mkdir(parents=True, exist_ok=True)
    frames_out = []
    seen = set()
    summaries = []
    products = {}
    severe_methods = {}
    severe_counts = {}
    severe_total_frames = 0
    source_models = set()
    variants = set()
    for index in (0, 1):
        folder = root / f"segment-{index:02d}"
        metadata_path = folder / f"sul-products-{index}.json"
        data_dir = folder / f"sul_products_{index}"
        if not metadata_path.is_file() or metadata_path.stat().st_size == 0: raise SystemExit("Metadata do segmento ausente: " + str(metadata_path))
        if not data_dir.is_dir(): raise SystemExit("Diretorio de produtos ausente: " + str(data_dir))
        meta = json.loads(metadata_path.read_text(encoding="utf-8"))
        if int(meta.get("resolutionKm",-1)) != 4: raise SystemExit("Segmento " + str(index) + ": resolucao diferente de 4 km")
        domain = meta.get("domain") or {}
        if (int(domain.get("e_we",-1)), int(domain.get("e_sn",-1))) != (271,335): raise SystemExit("Segmento " + str(index) + ": grade escalonada incorreta: " + repr(domain))
        mass_grid = domain.get("massGrid") or {}
        staggered_grid = domain.get("staggeredGrid") or {}
        if (int(mass_grid.get("west_east",-1)), int(mass_grid.get("south_north",-1))) != (270,334): raise SystemExit("Segmento " + str(index) + ": grade de massa incorreta: " + repr(mass_grid))
        if (int(staggered_grid.get("west_east_stag",-1)), int(staggered_grid.get("south_north_stag",-1))) != (271,335): raise SystemExit("Segmento " + str(index) + ": grade escalonada incorreta: " + repr(staggered_grid))
        source_models.add(str(meta.get("sourceModel", "ICON")).upper())
        variants.add(str(meta.get("modelVariant", "wrf")).lower())
        severe = meta.get("severeDiagnostics") or {}
        severe_total_frames += len(meta.get("frames") or [])
        severe_methods.update(severe.get("methods") or {})
        for field, status in (severe.get("fields") or {}).items():
            entry = severe_counts.setdefault(field, {"availableFrames": 0, "method": status.get("method")})
            entry["availableFrames"] += int(status.get("availableFrames", 0))
        frames = meta.get("frames")
        if not isinstance(frames,list) or not frames: raise SystemExit("Segmento " + str(index) + ": frames ausentes")
        for frame in frames:
            stamp = str(frame.get("time",""))
            name = str(frame.get("product",""))
            if not stamp or not name: raise SystemExit("Frame malformado no segmento " + str(index) + ": " + repr(frame))
            source = data_dir / name
            if not source.is_file() or source.stat().st_size == 0: raise SystemExit("NPZ ausente/vazio: " + str(source))
            if list(frame.get("shape") or []) != [334,270]: raise SystemExit("Frame " + stamp + ": grade de massa invalida; esperado [334,270], recebido " + repr(frame.get("shape")))
            frame_grid = frame.get("grid") or {}
            if (int(frame_grid.get("mass_nx",-1)), int(frame_grid.get("mass_ny",-1))) != (270,334): raise SystemExit("Frame " + stamp + ": dimensoes da grade de massa invalidas: " + repr(frame_grid))
            if (int(frame_grid.get("staggered_nx",-1)), int(frame_grid.get("staggered_ny",-1))) != (271,335): raise SystemExit("Frame " + stamp + ": dimensoes escalonadas invalidas: " + repr(frame_grid))
            if (int(frame_grid.get("dx_m",-1)), int(frame_grid.get("dy_m",-1))) != (4000,4000): raise SystemExit("Frame " + stamp + ": resolucao fisica invalida: " + repr(frame_grid))
            if stamp in seen: continue
            seen.add(stamp)
            target = merged_dir / source.name
            if target.exists(): raise SystemExit("Colisao de nome de produto: " + target.name)
            shutil.copy2(source,target)
            item = dict(frame)
            item["product"] = "merged/" + target.name
            frames_out.append(item)
        summaries.append({"segment":index,"frameCount":len(frames)})
        products.update(meta.get("products") or {})
    if len(frames_out) < 5: raise SystemExit("Poucos frames publicados: " + str(len(frames_out)))
    frames_out.sort(key=lambda item: str(item["time"]))
    if source_models != {"ICON"}:
        raise SystemExit("Fonte atmosférica inesperada nos segmentos SUL: " + repr(sorted(source_models)))
    if len(variants) != 1:
        raise SystemExit("Variantes WRF divergentes nos segmentos SUL: " + repr(sorted(variants)))
    variant = next(iter(variants))
    severe_metadata = {
        "status": "available" if any(v["availableFrames"] for v in severe_counts.values()) else "unavailable",
        "fields": {
            name: {
                "status": "available" if data["availableFrames"] else "unavailable",
                "availableFrames": data["availableFrames"],
                "totalFrames": severe_total_frames,
                "method": data.get("method"),
            } for name, data in severe_counts.items()
        },
        "methods": severe_methods,
        "note": "Diagnósticos calculados somente onde os campos-fonte 3D existem; ausências não são convertidas em zero. GUST/WINDGUST permanece distinto de WSPD10MAX."
    }
    data = {"model":"WRF SIDERAL SUL 4 KM" + (" WRF2" if variant == "wrf2" else ""),"modelKey":"sideral_wrf2_4km_sul" if variant == "wrf2" else "sideral_wrf_4km_sul","modelVariant":variant,"resolutionKm":4,"sourceModel":"ICON","projection":"WRF Lambert","nativeReflectivity":"REFL_10CM","reflectivitySource":"REFL_10CM","nativeGrid":True,"temporalResolutionMinutes":60,"forecastHours":6,"frameCount":len(frames_out),"frames":frames_out,"segments":summaries,"domain":{"e_we":271,"e_sn":335,"dx_m":4000,"dy_m":4000,"massGrid":{"west_east":270,"south_north":334},"staggeredGrid":{"west_east_stag":271,"south_north_stag":335},"approxLon":[-59,-48],"approxLat":[-34,-22],"centerLat":-28,"centerLon":-53.5},"products":products,"severeDiagnostics":severe_metadata}
    (root / "metadata.json").write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("JSON consolidado: " + str(len(frames_out)) + " frames, grade de massa 270x334, escalonada 271x335, DX/DY=4000 m")

if __name__ == "__main__": main()
