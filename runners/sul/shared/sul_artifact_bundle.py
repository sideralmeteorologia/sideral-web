#!/usr/bin/env python3
"""Package WRF artifacts so GitHub Actions never sees colon-bearing file paths.

WRF's native timestamps use HH:MM:SS in filenames. GitHub Actions artifact v4
rejects ':' in uploaded paths, so this module stores the original paths inside
a TAR archive whose own filename is portable.
"""
from __future__ import annotations

import argparse
import fnmatch
import sys
import tarfile
from pathlib import Path, PurePosixPath


CHECKPOINT_ARCHIVE = "sul-checkpoint-f003.tar"
DIAGNOSTICS_ARCHIVE = "sul-diagnostics-failure.tar"
CHECKPOINT_FIXED_FILES = (
    "sul-namelist.input",
    "sul-boundary-4km-wrfbdy_d01",
    "sul-run.env",
)
DIAGNOSTIC_DIRS = (
    "sul_diagnostics",
    "wrf_work",
    "sul_segment_output",
    "sul_restart_work",
)
DIAGNOSTIC_SUFFIXES = {".log", ".stdout", ".txt", ".input", ".env"}
MAX_DIAGNOSTIC_FILE_BYTES = 8 * 1024 * 1024


def _is_diagnostic_text(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    try:
        if path.stat().st_size > MAX_DIAGNOSTIC_FILE_BYTES:
            return False
    except OSError:
        return False
    name = path.name.lower()
    return (
        path.suffix.lower() in DIAGNOSTIC_SUFFIXES
        or name.startswith(("rsl.error.", "rsl.out."))
        or name in {"namelist.wps", "namelist.input", "namelist.restart.input"}
    )


def _add_files(root: Path, paths: list[Path], archive_path: Path) -> None:
    archive_path.unlink(missing_ok=True)
    with tarfile.open(archive_path, mode="w", format=tarfile.PAX_FORMAT) as tf:
        for path in paths:
            tf.add(path, arcname=path.relative_to(root).as_posix(), recursive=True)
    with tarfile.open(archive_path, mode="r:") as tf:
        members = tf.getmembers()
        if not members:
            raise RuntimeError(f"Arquivo TAR vazio: {archive_path}")
        for member in members:
            name = PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts:
                raise RuntimeError(f"Caminho inseguro dentro do TAR: {member.name!r}")


def build_checkpoint(root: Path) -> Path:
    root = root.resolve()
    restarts = sorted(
        p for p in root.glob("sul-restart-3-wrfrst_d01_*")
        if p.is_file() and p.stat().st_size > 0
    )
    if len(restarts) != 1:
        raise RuntimeError(
            "Checkpoint F003 deve conter exatamente um restart nativo "
            f"nao vazio; encontrados: {len(restarts)}"
        )
    fixed = [root / name for name in CHECKPOINT_FIXED_FILES]
    missing = [p.name for p in fixed if not p.is_file() or p.stat().st_size == 0]
    if missing:
        raise RuntimeError("Arquivos obrigatorios do checkpoint ausentes/vazios: " + ", ".join(missing))
    output = root / CHECKPOINT_ARCHIVE
    _add_files(root, [restarts[0], *fixed], output)
    print(f"Checkpoint F003 empacotado: {output.name}; restart={restarts[0].name}")
    return output


def extract_checkpoint(root: Path) -> list[Path]:
    root = root.resolve()
    archive_path = root / CHECKPOINT_ARCHIVE
    if not archive_path.is_file() or archive_path.stat().st_size == 0:
        raise RuntimeError(f"Arquivo de checkpoint ausente/vazio: {archive_path}")
    extracted: list[Path] = []
    with tarfile.open(archive_path, mode="r:") as tf:
        members = tf.getmembers()
        names = [m.name for m in members]
        restarts = [n for n in names if fnmatch.fnmatch(n, "sul-restart-3-wrfrst_d01_*")]
        expected = set(CHECKPOINT_FIXED_FILES)
        if len(restarts) != 1 or not expected.issubset(names):
            raise RuntimeError(
                "Conteudo do checkpoint TAR invalido; esperado 1 restart F003, "
                "namelist, boundary e sul-run.env"
            )
        if len(names) != len(set(names)):
            raise RuntimeError("Checkpoint TAR contem nomes duplicados")
        allowed = expected | set(restarts)
        if set(names) != allowed:
            raise RuntimeError("Checkpoint TAR contem caminhos inesperados: " + ", ".join(sorted(set(names) - allowed)))
        for member in members:
            name = PurePosixPath(member.name)
            if name.is_absolute() or len(name.parts) != 1 or ".." in name.parts or not member.isfile():
                raise RuntimeError(f"Entrada invalida no checkpoint TAR: {member.name!r}")
            source = tf.extractfile(member)
            if source is None:
                raise RuntimeError(f"Nao foi possivel ler membro do checkpoint: {member.name}")
            destination = root / member.name
            with source, destination.open("wb") as target:
                target.write(source.read())
            if destination.stat().st_size == 0:
                raise RuntimeError(f"Arquivo extraido vazio: {destination.name}")
            extracted.append(destination)
    print("Checkpoint F003 restaurado com nomes WRF originais:")
    for path in extracted:
        print(f"  {path.name}")
    return extracted


def build_diagnostics(root: Path) -> Path | None:
    root = root.resolve()
    paths = [root / name for name in DIAGNOSTIC_DIRS if (root / name).is_dir()]
    if not paths:
        print("Nenhuma pasta de diagnosticos encontrada; nada para empacotar.")
        return None
    text_files = sorted(
        candidate
        for directory in paths
        for candidate in directory.rglob("*")
        if _is_diagnostic_text(candidate)
    )
    if not text_files:
        print("Nenhum log/namelist pequeno disponível; diagnósticos não empacotados.")
        return None
    output = root / DIAGNOSTICS_ARCHIVE
    _add_files(root, text_files, output)
    print(f"Diagnosticos de texto empacotados em {output.name}: {len(text_files)} arquivo(s)")
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("checkpoint", "extract-checkpoint", "diagnostics"))
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args()
    try:
        if args.action == "checkpoint":
            build_checkpoint(args.root)
        elif args.action == "extract-checkpoint":
            extract_checkpoint(args.root)
        else:
            build_diagnostics(args.root)
    except (OSError, RuntimeError, tarfile.TarError) as exc:
        print(f"ERRO EMPACOTADOR WRF: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
