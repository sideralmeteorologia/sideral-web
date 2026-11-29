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
    for index in (0, 1):
        folder = root / f"segment-{index:02d}"
        metadata_path = folder / f"sul-products-{index}.json"
        data_dir = folder / f"sul_products_{index}"
        if not metadata_path.is_file() or metadata_path.stat().st_size == 0: raise SystemExit("Metadata do segmento ausente: " + str(metadata_path))
        if not data_dir.is_dir(): raise SystemExit("Diretorio de produtos ausente: " + str(data_dir))
        meta = json.loads(metadata_path.read_text(encoding="utf-8"))
        if int(meta.get("resolutionKm",-1)) != 4: raise SystemExit("Segmento " + str(index) + ": resolucao diferente de 4 km")
        domain = meta.get("domain") or {}
        if (int(domain.get("e_we",-1)), int(domain.get("e_sn",-1))) != (271,335): raise SystemExit("Segmento " + str(index) + ": grade incorreta: " + repr(domain))
        frames = meta.get("frames")
        if not isinstance(frames,list) or not frames: raise SystemExit("Segmento " + str(index) + ": frames ausentes")
        for frame in frames:
            stamp = str(frame.get("time",""))
            name = str(frame.get("product",""))
            if not stamp or not name: raise SystemExit("Frame malformado no segmento " + str(index) + ": " + repr(frame))
            source = data_dir / name
            if not source.is_file() or source.stat().st_size == 0: raise SystemExit("NPZ ausente/vazio: " + str(source))
            if list(frame.get("shape") or []) != [335,271]: raise SystemExit("Frame " + stamp + ": shape invalido: " + repr(frame.get("shape")))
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
    data = {"model":"WRF SIDERAL SUL 4 KM","modelKey":"sideral_wrf_4km_sul","resolutionKm":4,"sourceModel":"GFS","projection":"WRF Lambert","nativeReflectivity":"REFL_10CM","reflectivitySource":"REFL_10CM","nativeGrid":True,"temporalResolutionMinutes":60,"forecastHours":6,"frameCount":len(frames_out),"frames":frames_out,"segments":summaries,"domain":{"e_we":271,"e_sn":335,"dx_m":4000,"dy_m":4000,"approxLon":[-59,-48],"approxLat":[-34,-22],"centerLat":-28,"centerLon":-53.5},"products":products}
    (root / "metadata.json").write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("JSON consolidado: " + str(len(frames_out)) + " frames, grade 271x335, DX/DY=4000 m")

if __name__ == "__main__": main()
