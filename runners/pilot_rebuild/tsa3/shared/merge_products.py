#!/usr/bin/env python3
from __future__ import annotations
import argparse, json, os, shutil, sys
from pathlib import Path

def cfg():
    product=os.environ["WRF_PRODUCT_ID"]
    root=Path(os.environ.get("GITHUB_WORKSPACE",Path.cwd())).resolve()
    runner=root/"runners"/"pilot_rebuild"/product
    values={}
    for line in (runner/"profile.env").read_text(encoding="utf-8").splitlines():
        line=line.strip()
        if not line or line.startswith("#") or "=" not in line: continue
        k,v=line.split("=",1); values[k]=v.strip().strip("'\"")
    return root,product,values,runner

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--artifacts-root",required=True)
    ap.add_argument("--output-dir",default="model-products")
    ap.add_argument("--partial",action="store_true",
                    help="Aceita só os segmentos já prontos (0..k, contíguos) para publicação parcial")
    ap.add_argument("--allow-incomplete-last",action="store_true",
                    help="Com --partial: o último segmento pode estar no meio (publicação hora a hora)")
    args=ap.parse_args()
    root,p,c,runner=cfg()
    artifacts=Path(args.artifacts_root).resolve()
    out=Path(args.output_dir).resolve()
    if out.exists(): shutil.rmtree(out)
    frames_dir=out/"frames"; frames_dir.mkdir(parents=True)
    res=int(c["WRF_TARGET_RESOLUTION_KM"]); e_we=int(c["WRF_E_WE"]); e_sn=int(c["WRF_E_SN"])
    dx=int(c["WRF_DX_METERS"]); dy=int(c["WRF_DY_METERS"])
    expected_count=int(c["WRF_FORECAST_HOURS"])+1
    seg_h=int(c.get("WRF_SEGMENT_HOURS") or 3)
    expected_segments=(int(c["WRF_FORECAST_HOURS"])+seg_h-1)//seg_h
    metas=sorted(artifacts.rglob(f"{p}-products-*.json"))
    total_segments=expected_segments
    if args.partial:
        indices=sorted(int(m.stem.rsplit("-",1)[-1]) for m in metas)
        if not indices or indices!=list(range(len(indices))):
            raise SystemExit(f"{p}: segmentos parciais devem ser contíguos a partir do 0; encontrados {indices}")
        expected_segments=len(indices)
        expected_count=min(seg_h*expected_segments,int(c["WRF_FORECAST_HOURS"]))+1
    if len(metas)!=expected_segments:
        raise SystemExit(f"{p}: esperados {expected_segments} JSONs de segmento; encontrados {len(metas)}")
    frames=[]; seen=set(); severe_methods={}; severe_frames_by_time={}; severe_available_times={}; severe_field_names=set(); products={}; cells3d=[]
    model=key=variant=source=None; vertical_copied=False
    for meta_path in metas:
        meta=json.loads(meta_path.read_text(encoding="utf-8"))
        if int(meta.get("resolutionKm",-1))!=res: raise SystemExit(f"Resolução divergente em {meta_path}")
        d=meta.get("domain") or {}
        if (int(d.get("e_we",-1)),int(d.get("e_sn",-1)),int(d.get("dx_m",-1)),int(d.get("dy_m",-1)))!=(e_we,e_sn,dx,dy):
            raise SystemExit(f"Domínio divergente em {meta_path}: {d}")
        if meta.get("nativeReflectivity")!="REFL_10CM": raise SystemExit(f"REFL_10CM nativo ausente em {meta_path}")
        model=model or meta.get("model"); key=key or meta.get("modelKey")
        variant=variant or meta.get("modelVariant"); source=source or meta.get("sourceModel")
        if (meta.get("model"),meta.get("modelKey"),meta.get("modelVariant"),meta.get("sourceModel"))!=(model,key,variant,source):
            raise SystemExit("Metadados misturam modelos, fontes ou variantes")
        idx=meta_path.stem.rsplit("-",1)[-1]
        folder=meta_path.parent/(p+"_products_"+idx)
        if not folder.is_dir():
            folder=next((parent/(p+"_products_"+idx) for parent in meta_path.parents if (parent/(p+"_products_"+idx)).is_dir()),None)
        if folder is None or not folder.is_dir(): raise SystemExit(f"Pasta NPZ não encontrada para {meta_path.name}")
        for frame in meta.get("frames") or []:
            stamp=str(frame.get("time","")); name=str(frame.get("product",""))
            if not stamp or not name: raise SystemExit(f"Frame malformado em {meta_path.name}")
            src=folder/name
            if not src.is_file() or src.stat().st_size==0: raise SystemExit(f"NPZ ausente: {src}")
            if list(frame.get("shape") or []) != [e_sn-1,e_we-1]:
                raise SystemExit(f"Grade de massa inválida no frame {stamp}: {frame.get('shape')}")
            if stamp in seen: continue
            seen.add(stamp)
            target=frames_dir/src.name
            if target.exists(): raise SystemExit(f"Colisão de NPZ: {target.name}")
            if args.partial:
                try: os.link(src,target)  # parcial: sem duplicar NPZ no disco do runner
                except OSError: shutil.copy2(src,target)
            else:
                shutil.copy2(src,target)
            item=dict(frame); item["product"]="frames/"+target.name
            # volume 3D das tempestades (opcional): vai junto do quadro que foi aproveitado
            volume=folder/"cells3d"/(src.stem+".bin")
            try:
                if volume.is_file() and volume.stat().st_size:
                    (out/"cells3d").mkdir(exist_ok=True)
                    shutil.copy2(volume,out/"cells3d"/volume.name)
                    cells3d.append({"time":stamp,"file":"cells3d/"+volume.name,"bytes":volume.stat().st_size})
            except OSError as exc:
                print(f"::warning::{p}: volume 3D de {stamp} não copiado: {exc}")
            frames.append(item)
        severe=meta.get("severeDiagnostics") or {}
        severe_fields=severe.get("fields") or {}
        severe_field_names.update(severe_fields)
        severe_methods.update(severe.get("methods") or {})
        frame_diagnostics={str(item.get("time","")):item for item in (severe.get("frames") or [])}
        if len(frame_diagnostics) != len(meta.get("frames") or []):
            raise SystemExit(f"Diagnósticos severos incompletos em {meta_path.name}")
        for frame in meta.get("frames") or []:
            stamp=str(frame.get("time",""))
            diagnostic=frame_diagnostics.get(stamp)
            if diagnostic is None:
                raise SystemExit(f"Diagnóstico severo ausente para {stamp} em {meta_path.name}")
            severe_frames_by_time.setdefault(stamp,diagnostic)
            for field in diagnostic.get("available") or []:
                severe_available_times.setdefault(field,set()).add(stamp)
        products.update(meta.get("products") or {})
        if idx=="0" and not vertical_copied:
            for asset in ("grid.json","vertical-f000.npz"):
                src=folder/asset
                if not src.is_file() or src.stat().st_size==0: raise SystemExit(f"Perfil vertical/grade F000 ausente: {src}")
                shutil.copy2(src,out/asset)
            vertical_copied=True
    frames.sort(key=lambda x:x["time"])
    if args.partial and args.allow_incomplete_last:
        # Segmento em andamento: exige só horários de hora em hora, sem buraco, desde o F000.
        from datetime import datetime, timedelta
        stamps=[datetime.strptime(f["time"][:19],"%Y-%m-%d_%H:%M:%S") for f in frames]
        gaps=[a for a,b in zip(stamps,stamps[1:]) if b-a!=timedelta(hours=1)]
        if not frames or gaps or len(frames)>expected_count or len(frames)<=seg_h*(expected_segments-1):
            raise SystemExit(f"{p}: horários parciais inválidos ({len(frames)}; buracos após {gaps[:3]})")
        expected_count=len(frames)
    if len(frames)!=expected_count: raise SystemExit(f"{p}: esperados {expected_count} horários únicos; encontrados {len(frames)}")
    # Sondagens por ponto (Skew-T click-to-point no navegador). Opcional: qualquer falha
    # só deixa a rodada sem soundings.bin, nunca impede a publicação.
    soundings=None
    hour_files=sorted(artifacts.rglob(f"{p}_products_*/soundings/*.npz"))
    if hour_files:
        try:
            sys.path.insert(0,str(Path(__file__).resolve().parent))
            from sounding_extract import build_file
            info=build_file(hour_files,out/"soundings.bin",{"product":key,"model":model,"modelKey":key,
                            "modelVariant":variant,"sourceModel":source,"resolutionKm":res})
            soundings={"file":"soundings.bin","format":"sideral-sounding-v1","npoints":info["npoints"],
                       "nlev":info["nlev"],"hours":info["hours"],"bytes":info["bytes"]}
            print(f"{p}: soundings.bin {info['bytes']/1e6:.1f} MB, {info['npoints']} pontos, {len(info['hours'])} horários")
        except Exception as exc:
            print(f"::warning::{p}: sondagens por ponto não geradas: {exc}")
            (out/"soundings.bin").unlink(missing_ok=True)
    catalog=runner/"catalogs"/(variant+".json")
    if not catalog.is_file(): raise SystemExit(f"Catálogo da variante ausente: {catalog}")
    shutil.copy2(catalog,out/"variable_catalog.json")
    severe_counts={name:len(severe_available_times.get(name,set())) for name in severe_field_names}
    severe={"status":"available" if any(severe_counts.values()) else "unavailable",
            "fields":{
                name:{"status":"available" if count else "unavailable","availableFrames":count,
                      "totalFrames":len(frames),"method":severe_methods.get(name)}
                for name,count in sorted(severe_counts.items())},
            "methods":severe_methods,
            "frames":[severe_frames_by_time[stamp] for stamp in sorted(severe_frames_by_time)],
            "note":"Diagnósticos severos contados por horário único após remover fronteiras repetidas entre segmentos. Ausências não são convertidas em zero; GUST/WINDGUST é distinto de WSPD10MAX."}
    domain={"e_we":e_we,"e_sn":e_sn,"dx_m":dx,"dy_m":dy,
            "massGrid":{"west_east":e_we-1,"south_north":e_sn-1},
            "staggeredGrid":{"west_east_stag":e_we,"south_north_stag":e_sn},
            "approxLon":[float(c["WRF_APPROX_LON_MIN"]),float(c["WRF_APPROX_LON_MAX"])],
            "approxLat":[float(c["WRF_APPROX_LAT_MIN"]),float(c["WRF_APPROX_LAT_MAX"])],
            "centerLat":float(c["WRF_REF_LAT"]),"centerLon":float(c["WRF_REF_LON"])}
    final={"model":model,"modelKey":key,"modelVariant":variant,"resolutionKm":res,
           "sourceModel":source,"projection":"WRF Lambert","nativeGrid":True,
           "nativeReflectivity":"REFL_10CM","reflectivitySource":"REFL_10CM",
           "temporalResolutionMinutes":60,"forecastHours":int(c["WRF_FORECAST_HOURS"]),
           "frameCount":len(frames),"frames":frames,"domain":domain,
           "severeDiagnostics":severe,"products":products,
           "verticalProfile":{"file":"vertical-f000.npz","grid":"grid.json","forecastHour":0,"levels":"all native WRF mass levels"}}
    if cells3d: final["cells3d"]={"format":"C3D1","frames":sorted(cells3d,key=lambda x:x["time"])}
    if soundings: final["soundings"]=soundings
    if args.partial and (expected_segments<total_segments or args.allow_incomplete_last):
        final["partial"]=True
        final["availableForecastHours"]=expected_count-1
        final["segmentsAvailable"]=expected_segments
        final["segmentsTotal"]=total_segments
    (out/"metadata.json").write_text(json.dumps(final,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(f"{p}: {len(frames)} horários, {expected_segments} segmentos, grade {e_we}x{e_sn}, Release pronta em {out}")
if __name__=="__main__": main()
