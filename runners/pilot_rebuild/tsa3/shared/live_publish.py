#!/usr/bin/env python3
"""Publicação hora a hora durante a integração do WRF.

Roda em segundo plano enquanto o wrf.exe integra o segmento. Cada wrfout horário que
o WRF termina de gravar é extraído (postprocess.py, sem sondagens) e publicado no site
junto com os segmentos anteriores da mesma rodada, sem esperar o fim do segmento.

- Só trata os horários do meio do segmento: o primeiro já foi publicado pelo segmento
  anterior (no cold start, o F000 entra) e o último sai na publicação normal do fim
  do segmento, que continua igual e completa (com sondagens).
- As sondagens da parcial vêm só dos segmentos já fechados: o soundings.bin sai
  idêntico ao publicado e é reaproveitado pelo SHA-256, sem novo envio.
- Nunca derruba o segmento: qualquer falha vira aviso e o vigia segue ou sai.
- Roda com prioridade baixa (nice) para tirar o mínimo de CPU do WRF.

Uso: live_publish.py --watch-dir DIR --init YYYYMMDDHH --start-hour N --end-hour M
                     --segment-index K --work DIR [--prev-artifacts DIR]
                     [--include-start] [--dry-run]
O vigia termina quando o arquivo <work>/stop aparece (depois de concluir o que fazia).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
STABLE_SECONDS = 45
POLL_SECONDS = 20


def log(msg: str) -> None:
    print(f"[ao vivo] {msg}", flush=True)


def wrfout_time(path: Path) -> datetime | None:
    try:
        return datetime.strptime(path.name[len("wrfout_d01_"):][:19], "%Y-%m-%d_%H:%M:%S")
    except ValueError:
        return None


def readable(path: Path) -> bool:
    """O arquivo abre e tem Times e REFL_10CM legíveis (o WRF já fechou o arquivo)."""
    try:
        from netCDF4 import Dataset
        with Dataset(path) as ds:
            return "Times" in ds.variables and "REFL_10CM" in ds.variables and ds.variables["Times"].shape[0] >= 1
    except Exception:
        return False


def link_tree(src: Path, dst: Path) -> None:
    """Copia a árvore com hardlinks (mesmo disco do runner); cópia se não der."""
    for item in src.rglob("*"):
        target = dst / item.relative_to(src)
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            continue
        try:
            os.link(item, target)
        except OSError:
            shutil.copy2(item, target)


def combine_metadata(hour_metas: list[dict]) -> dict:
    """Junta os metadata.json de um horário cada no formato de um segmento."""
    base = json.loads(json.dumps(hour_metas[0]))
    frames, severe_frames, fields, methods, products = [], [], {}, {}, {}
    for meta in hour_metas:
        frames.extend(meta.get("frames") or [])
        severe = meta.get("severeDiagnostics") or {}
        severe_frames.extend(severe.get("frames") or [])
        for name, info in (severe.get("fields") or {}).items():
            old = fields.get(name)
            count = int((info or {}).get("availableFrames") or 0) + int((old or {}).get("availableFrames") or 0)
            fields[name] = {**(info or {}), "availableFrames": count,
                            "status": "available" if count else "unavailable"}
        methods.update(severe.get("methods") or {})
        products.update(meta.get("products") or {})
    order = sorted(range(len(frames)), key=lambda i: str(frames[i].get("time", "")))
    base["frames"] = [frames[i] for i in order]
    severe = base.setdefault("severeDiagnostics", {})
    severe["frames"] = sorted(severe_frames, key=lambda x: str(x.get("time", "")))
    for info in fields.values():
        info["totalFrames"] = len(frames)
    severe["fields"] = fields
    severe["methods"] = methods
    base["products"] = products
    return base


class Watcher:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.product = os.environ["WRF_PRODUCT_ID"]
        self.work = Path(args.work).resolve()
        self.hours_dir = self.work / "hours"
        self.hours_dir.mkdir(parents=True, exist_ok=True)
        init = datetime.strptime(args.init, "%Y%m%d%H")
        self.start = init + timedelta(hours=args.start_hour)
        self.end = init + timedelta(hours=args.end_hour)
        self.sizes: dict[Path, tuple[int, float]] = {}
        self.done: dict[datetime, Path] = {}
        self.failed: set[Path] = set()
        self.published = 0

    def wanted(self, t: datetime) -> bool:
        if t == self.start:
            return bool(self.args.include_start)
        return self.start < t < self.end

    def ready_files(self) -> list[tuple[datetime, Path]]:
        watch = Path(self.args.watch_dir)
        if not watch.is_dir():
            return []
        now = time.time()
        ready = []
        for path in sorted(watch.glob("wrfout_d01_*")):
            t = wrfout_time(path)
            if t is None or t in self.done or path in self.failed or not self.wanted(t):
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            previous = self.sizes.get(path)
            self.sizes[path] = (st.st_size, st.st_mtime)
            # Estável: mesmo tamanho na sondagem anterior e sem escrita há STABLE_SECONDS.
            if previous and previous[0] == st.st_size and st.st_size > 0 \
                    and now - st.st_mtime >= STABLE_SECONDS and readable(path):
                ready.append((t, path))
        return ready

    def extract(self, t: datetime, path: Path) -> bool:
        out = self.hours_dir / f"{t:%Y%m%d%H}"
        if out.exists():
            shutil.rmtree(out)
        env = dict(os.environ)
        env["WRF_POST_SKIP_SOUNDINGS"] = "1"
        # Grade e perfil vertical só do F000 (o merge os lê do segmento 0).
        env["WRF_POST_SKIP_VERTICAL"] = "0" if (self.args.include_start and t == self.start) else "1"
        command = ["nice", "-n", "19", sys.executable, str(HERE / "postprocess.py"), str(path), "--output-dir", str(out)]
        started = time.time()
        result = subprocess.run(command, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if result.returncode != 0 or not (out / "metadata.json").is_file():
            log(f"::warning::extração de {t:%d/%m %H}Z falhou ({result.returncode}): {result.stdout[-1500:]}")
            return False
        log(f"{t:%d/%m %H}Z extraído em {time.time() - started:.0f} s")
        return True

    def build_artifacts(self) -> Path:
        """Monta a árvore que merge_products.py espera: segmentos anteriores + o atual."""
        root = self.work / "artifacts"
        if root.exists():
            shutil.rmtree(root)
        root.mkdir(parents=True)
        prev = Path(self.args.prev_artifacts) if self.args.prev_artifacts else None
        if prev and prev.is_dir():
            link_tree(prev, root / "previous")
        idx = self.args.segment_index
        current = root / "current"
        folder = current / f"{self.product}_products_{idx}"
        folder.mkdir(parents=True)
        metas = []
        for t in sorted(self.done):
            hour = self.hours_dir / f"{t:%Y%m%d%H}"
            metas.append(json.loads((hour / "metadata.json").read_text(encoding="utf-8")))
            for item in hour.rglob("*"):
                if item.is_file() and item.name != "metadata.json":
                    target = folder / item.relative_to(hour)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if not target.exists():
                        os.link(item, target)
        catalog = HERE.parent / "catalogs" / f"{os.environ.get('MODEL_VARIANT', 'wrf')}.json"
        if catalog.is_file():
            shutil.copy2(catalog, folder / "variable_catalog.json")
        (current / f"{self.product}-products-{idx}.json").write_text(
            json.dumps(combine_metadata(metas), ensure_ascii=False), encoding="utf-8")
        return root

    def publish(self) -> None:
        artifacts = self.build_artifacts()
        merged = self.work / "merged"
        workspace = os.environ.get("GITHUB_WORKSPACE", str(HERE.parents[3]))
        merge = subprocess.run(
            ["nice", "-n", "19", sys.executable, str(HERE / "merge_products.py"), "--partial", "--allow-incomplete-last",
             "--artifacts-root", str(artifacts), "--output-dir", str(merged)],
            cwd=workspace, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        print(merge.stdout.strip(), flush=True)
        if merge.returncode != 0:
            log("::warning::merge parcial falhou; horário fica para o fim do segmento")
            return
        last = max(self.done)
        if self.args.dry_run:
            meta = json.loads((merged / "metadata.json").read_text(encoding="utf-8"))
            log(f"ensaio: publicaria {meta.get('frameCount')} horários até {last:%d/%m %H}Z "
                f"(sondagens: {(meta.get('soundings') or {}).get('hours', 'nenhuma')})")
            self.published += 1
            return
        env = dict(os.environ)
        env["PARTIAL_LIVE_LABEL"] = f"s{self.args.segment_index:02d}-h{last:%d%H}"
        env["RUNNER_TEMP"] = str(self.work / "tmp")
        Path(env["RUNNER_TEMP"]).mkdir(exist_ok=True)
        ref = env.get("SOURCE_WORKFLOW_REF", "")
        if ref and not env.get("SOURCE_WORKFLOW_PATH"):
            env["SOURCE_WORKFLOW_PATH"] = ref.split("/", 2)[-1].split("@", 1)[0]
        started = time.time()
        result = subprocess.run(
            ["nice", "-n", "10", sys.executable, os.path.join(workspace, ".github/scripts/publish_partial_release.py"), str(merged)],
            cwd=workspace, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        print(result.stdout.strip(), flush=True)
        if result.returncode == 0:
            self.published += 1
            log(f"site atualizado até {last:%d/%m %H}Z em {time.time() - started:.0f} s")
        else:
            log("::warning::publicação hora a hora falhou; o fim do segmento publica normalmente")
        shutil.rmtree(merged, ignore_errors=True)
        shutil.rmtree(Path(env["RUNNER_TEMP"]), ignore_errors=True)

    def stop_requested(self) -> bool:
        return (self.work / "stop").exists()

    def run(self) -> int:
        log(f"{self.product} seg{self.args.segment_index}: vigiando {self.args.watch_dir} "
            f"({self.start:%d/%m %H}Z-{self.end:%d/%m %H}Z){' em ensaio' if self.args.dry_run else ''}")
        while not self.stop_requested():
            fresh = False
            for t, path in self.ready_files():
                if self.stop_requested():
                    break
                if self.extract(t, path):
                    self.done[t] = path
                    fresh = True
                else:
                    self.failed.add(path)
            if fresh and not self.stop_requested():
                try:
                    self.publish()
                except Exception as exc:  # nunca derruba o segmento
                    log(f"::warning::publicação hora a hora com erro: {exc}")
            time.sleep(POLL_SECONDS)
        log(f"encerrado: {len(self.done)} horários extraídos, {self.published} publicações")
        return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--watch-dir", required=True)
    ap.add_argument("--init", required=True, help="YYYYMMDDHH da inicialização")
    ap.add_argument("--start-hour", type=int, required=True)
    ap.add_argument("--end-hour", type=int, required=True)
    ap.add_argument("--segment-index", type=int, required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--prev-artifacts", default="")
    ap.add_argument("--include-start", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    try:
        return Watcher(args).run()
    except Exception as exc:
        log(f"::warning::vigia encerrado com erro: {exc}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
