#!/usr/bin/env python3
from __future__ import annotations
import argparse, fnmatch, os, sys, tarfile
from pathlib import Path, PurePosixPath

def profile():
    product=os.environ["WRF_PRODUCT_ID"]
    root=Path(os.environ.get("GITHUB_WORKSPACE",Path.cwd())).resolve()
    runner=root/"runners"/"pilot_rebuild"/product
    values={}
    for line in (runner/"profile.env").read_text(encoding="utf-8").splitlines():
        line=line.strip()
        if not line or line.startswith("#") or "=" not in line: continue
        k,v=line.split("=",1); values[k]=v.strip().strip("'\"")
    return root,product,values

def safe_members(tf):
    members=tf.getmembers()
    names=[]
    for m in members:
        p=PurePosixPath(m.name)
        if p.is_absolute() or ".." in p.parts or not m.isfile():
            raise RuntimeError(f"membro TAR inseguro: {m.name!r}")
        names.append(m.name)
    if len(names)!=len(set(names)): raise RuntimeError("TAR contém caminhos duplicados")
    return members

def checkpoint(args):
    root,p,cfg=profile()
    end=args.end_hour
    res=cfg["WRF_TARGET_RESOLUTION_KM"]
    files=sorted(x for x in root.glob(f"{p}-restart-{end}-wrfrst_d01_*") if x.is_file() and x.stat().st_size>0)
    if len(files)!=1: raise RuntimeError(f"F{end}: esperado 1 restart; encontrados {len(files)}")
    fixed=[root/f"{p}-namelist.input",root/f"{p}-boundary-{res}km-wrfbdy_d01",root/f"{p}-run.env"]
    missing=[x.name for x in fixed if not x.is_file() or x.stat().st_size==0]
    if missing: raise RuntimeError("arquivos obrigatórios ausentes: "+", ".join(missing))
    out=root/f"{p}-checkpoint-f{end}.tar"
    with tarfile.open(out,"w",format=tarfile.PAX_FORMAT) as tf:
        for x in files+fixed: tf.add(x,arcname=x.name,recursive=False)
    with tarfile.open(out,"r:") as tf: safe_members(tf)
    print(f"Checkpoint portável criado: {out.name} ({out.stat().st_size} bytes)")

def extract(args):
    root,p,cfg=profile()
    archive=Path(args.archive).resolve()
    if not archive.is_file() or archive.stat().st_size==0: raise RuntimeError(f"checkpoint ausente: {archive}")
    end=args.end_hour
    res=cfg["WRF_TARGET_RESOLUTION_KM"]
    with tarfile.open(archive,"r:") as tf:
        members=safe_members(tf); names={m.name for m in members}
        restarts={n for n in names if fnmatch.fnmatch(n,f"{p}-restart-{end}-wrfrst_d01_*")}
        required={f"{p}-namelist.input",f"{p}-boundary-{res}km-wrfbdy_d01",f"{p}-run.env"}
        if len(restarts)!=1 or not required.issubset(names) or names!=required|restarts:
            raise RuntimeError(f"checkpoint F{end} incompleto: {sorted(names)}")
        target=root/f"{p}_restart_input"; target.mkdir(parents=True,exist_ok=True)
        for m in members:
            source=tf.extractfile(m)
            if source is None: raise RuntimeError(f"não foi possível ler {m.name}")
            dst=target/m.name
            with source,dst.open("wb") as out: out.write(source.read())
            if dst.stat().st_size==0: raise RuntimeError(f"arquivo extraído vazio: {dst.name}")
    print(f"Checkpoint F{end} restaurado em {target}")

DIAGNOSTIC_SUFFIXES={".log",".stdout",".txt",".input",".env"}
MAX_DIAGNOSTIC_FILE_BYTES=8*1024*1024
BINARY_PREFIXES=("wrfout_d","wrfrst_d","met_em.","geo_em.")
BINARY_SUFFIXES={".nc",".nc4",".grib",".grib2",".grb",".grb2",".npz",".npy",".tar",".gz",".bin"}

def is_diagnostic_text(path):
    if path.is_symlink() or not path.is_file(): return False
    name=path.name.lower()
    if name.startswith(BINARY_PREFIXES) or path.suffix.lower() in BINARY_SUFFIXES: return False
    try:
        if path.stat().st_size>MAX_DIAGNOSTIC_FILE_BYTES: return False
    except OSError:
        return False
    return path.suffix.lower() in DIAGNOSTIC_SUFFIXES or name.startswith(("rsl.error.","rsl.out.")) or name in {"namelist.wps","namelist.input","namelist.restart.input"}

def diagnostics(args):
    root,p,cfg=profile()
    dirs=[root/n for n in ("wrf_work",f"{p}_segment_output",f"{p}_diagnostics") if (root/n).is_dir()]
    if not dirs: print("Sem diretórios de diagnóstico para empacotar"); return
    out=root/f"{p}-diagnostics-failure.tar"
    out.unlink(missing_ok=True)
    count=0
    with tarfile.open(out,"w",format=tarfile.PAX_FORMAT) as tf:
        for directory in dirs:
            for candidate in sorted(directory.rglob("*")):
                if is_diagnostic_text(candidate):
                    tf.add(candidate,arcname=candidate.relative_to(root).as_posix(),recursive=False)
                    count+=1
    if count==0:
        out.unlink(missing_ok=True)
        print("Nenhum log/texto pequeno disponível; diagnósticos não empacotados")
        return
    with tarfile.open(out,"r:") as tf:
        for member in tf.getmembers():
            name=PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts:
                raise RuntimeError(f"caminho inseguro em diagnóstico: {member.name!r}")
    print(f"Diagnósticos de texto empacotados: {out.name} ({count} arquivos)")

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("action",choices=("checkpoint","extract-checkpoint","diagnostics"))
    ap.add_argument("--end-hour",type=int,default=3)
    ap.add_argument("--archive",default="")
    args=ap.parse_args()
    try:
        if args.action=="checkpoint": checkpoint(args)
        elif args.action=="extract-checkpoint":
            if not args.archive: raise RuntimeError("--archive é obrigatório")
            extract(args)
        else: diagnostics(args)
    except (OSError,RuntimeError,tarfile.TarError) as exc:
        print(f"ERRO CHECKPOINT PILOTO: {exc}",file=sys.stderr); return 2
    return 0
if __name__=="__main__": raise SystemExit(main())
