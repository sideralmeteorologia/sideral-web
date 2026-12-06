from __future__ import annotations

import bz2
import gzip
import json
import logging
import os
import re
import shutil
import time
import zipfile
from datetime import datetime
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote

import requests

from sideral_multimodels_025.core import MODEL_IDS, icon_grid_path, native_forecast_horizon, raw_path

LOG = logging.getLogger("sideral_multimodels_025.download")
USER_AGENT = "Sideral-MultiModels-0.25/0.1 (meteorological research; contact: sideralmeteorologia@gmail.com)"
TIMEOUT = (20, 180)

# DWD Open Data v1: um GRIB2 descomprimido por parâmetro e passo, em
# https://opendata.dwd.de/weather/nwp/v1/m/icon/p/<PARAM>/r/<AAAA-MM-DDTHH:00>/s/PT<hhh>H00M.grib2.
# A árvore antiga /weather/nwp/icon/grib/<ciclo>/ foi retirada pelo DWD em dez/2026
# (404 desde 2026-12-04). GRIB2 permite várias mensagens por arquivo, então os
# campos de cada passo são concatenados.
ICON_V1_BASE = "https://opendata.dwd.de/weather/nwp/v1/m/icon/p"
ICON_FIELDS = {
    "t2m": "T_2M",
    "d2m": "TD_2M",
    "u10": "U_10M",
    "v10": "V_10M",
    "msl": "PMSL",
    "tp6h": "TOT_PREC",
}

# O ICON global é publicado na grade icosaédrica nativa, e o GRIB2 de cada campo
# não traz latitude/longitude (ecCodes não resolve coordenadas para
# gridType='unstructured_grid'). O DWD publica, por rodada, os campos invariantes
# CLAT e CLON (passo PT000H00M) com as coordenadas de cada célula da malha nativa.
ICON_GRID_FIELDS = ("CLAT", "CLON")


def icon_v1_step_dir(param: str, date: str, cycle: str) -> str:
    return f"{ICON_V1_BASE}/{param}/r/{date[:4]}-{date[4:6]}-{date[6:8]}T{cycle}%3A00/s/"


def icon_v1_url(param: str, date: str, cycle: str, lead: int) -> str:
    return f"{icon_v1_step_dir(param, date, cycle)}PT{lead:03d}H00M.grib2"


def _session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    return session


def _get(session: requests.Session, url: str, *, params=None, headers=None, attempts=4) -> requests.Response:
    last_error = None
    for attempt in range(attempts):
        try:
            response = session.get(url, params=params, headers=headers, timeout=TIMEOUT)
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            last_error = exc
            status = getattr(getattr(exc, "response", None), "status_code", None)
            # A 404/403/410 é uma resposta definitiva para o recurso solicitado;
            # repetir só atrasa a descoberta de ciclos alternativos do ICON.
            if status is not None and 400 <= status < 500 and status not in {408, 429}:
                raise RuntimeError(f"HTTP {status} ao obter {url}: {exc}") from exc
            if attempt + 1 < attempts:
                wait = min(4 * (attempt + 1), 20)
                LOG.warning("Falha HTTP em %s (%s/%s): %s; nova tentativa em %ss", url, attempt + 1, attempts, exc, wait)
                time.sleep(wait)
    raise RuntimeError(f"Não foi possível obter {url}: {last_error}")


def _write_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".part")
    temp.write_bytes(content)
    if temp.stat().st_size < 100:
        temp.unlink(missing_ok=True)
        raise RuntimeError(f"Arquivo de dados vazio ou pequeno demais: {path}")
    temp.replace(path)


def _decompress(content: bytes, url: str) -> bytes:
    low = url.lower()
    try:
        if low.endswith(".bz2") or content.startswith(b"BZh"):
            return bz2.decompress(content)
        if low.endswith(".gz") or content.startswith(b"\x1f\x8b"):
            return gzip.decompress(content)
        if low.endswith(".zip") or content.startswith(b"PK\x03\x04"):
            with zipfile.ZipFile(BytesIO(content)) as archive:
                members = [name for name in archive.namelist() if not name.endswith("/")]
                grib_members = [name for name in members if "grib" in name.lower() or name.lower().endswith((".grb", ".grb2"))]
                selected = grib_members or members
                if not selected:
                    raise RuntimeError("O ZIP não contém arquivos")
                return b"".join(archive.read(name) for name in selected)
    except (OSError, EOFError, zipfile.BadZipFile) as exc:
        raise RuntimeError(f"Falha ao descomprimir resposta de {url}: {exc}") from exc
    return content


def download_ecmwf(date: str, cycle: str, hours: list[int], root: Path) -> None:
    try:
        from ecmwf.opendata import Client
    except ImportError as exc:
        raise RuntimeError("Instale ecmwf-opendata: pip install ecmwf-opendata") from exc

    client = Client(source="ecmwf", model="ifs", resol="0p25")
    # No Open Data do ECMWF, as rodadas 06Z/18Z têm horizonte menor que 00Z/12Z.
    effective_max = 144 if cycle in {"06", "18"} else 168
    for lead in hours:
        if lead > effective_max:
            LOG.warning("ECMWF %sZ: F%03d fora do horizonte público esperado; pulando", cycle, lead)
            continue
        path = raw_path(root, "ecmwf", date, cycle, lead)
        if path.exists() and path.stat().st_size > 100:
            LOG.info("ECMWF F%03d já existe; mantendo cache", lead)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".grib2.part")
        try:
            LOG.info("ECMWF IFS: baixando rodada %s %sZ F%03d", date, cycle, lead)
            client.retrieve(
                date=date,
                time=int(cycle),
                stream="oper",
                type="fc",
                step=lead,
                param=["2t", "2d", "10u", "10v", "msl", "tp"],
                target=str(temp),
            )
            if not temp.exists() or temp.stat().st_size < 100:
                raise RuntimeError("ECMWF não retornou um GRIB2 válido")
            temp.replace(path)
        except Exception as exc:
            temp.unlink(missing_ok=True)
            raise RuntimeError(f"ECMWF falhou em {date} {cycle}Z F{lead:03d}: {exc}") from exc


def download_gfs(date: str, cycle: str, hours: list[int], root: Path) -> None:
    session = _session()
    delay = max(0.0, float(os.getenv("GFS_REQUEST_DELAY_SECONDS", "10")))
    base_url = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl"
    for index, lead in enumerate(hours):
        path = raw_path(root, "gfs", date, cycle, lead)
        if path.exists() and path.stat().st_size > 100:
            LOG.info("GFS F%03d já existe; mantendo cache", lead)
            continue
        filename = f"gfs.t{cycle}z.pgrb2.0p25.f{lead:03d}"
        params = {
            "file": filename,
            "dir": f"/gfs.{date}/{cycle}/atmos",
            "var_TMP": "on", "lev_2_m_above_ground": "on",
            "var_DPT": "on", "lev_2_m_above_ground": "on",
            "var_UGRD": "on", "lev_10_m_above_ground": "on",
            "var_VGRD": "on", "lev_10_m_above_ground": "on",
            "var_PRMSL": "on", "lev_mean_sea_level": "on",
            "var_APCP": "on", "lev_surface": "on",
        }
        LOG.info("NOAA GFS: baixando rodada %s %sZ F%03d", date, cycle, lead)
        response = _get(session, base_url, params=params)
        content = _decompress(response.content, response.url)
        if not content.startswith(b"GRIB"):
            preview = content[:160].decode("utf-8", "replace").replace("\n", " ")
            raise RuntimeError(f"NOMADS não retornou GRIB2 para F{lead:03d}; resposta: {preview}")
        _write_bytes(path, content)
        if index != len(hours) - 1 and delay:
            time.sleep(delay)


def _directory_files(session: requests.Session, directory_url: str) -> list[str]:
    response = _get(session, directory_url)
    # Índice Apache simples; usar HTML parser evitava dependência adicional, mas os hrefs
    # dos arquivos são URLs relativas e podem ser extraídos com regex.
    return re.findall(r'href=["\']([^"\']+)["\']', response.text, flags=re.IGNORECASE)


def _icon_v1_field(session: requests.Session, param: str, date: str, cycle: str, lead: int,
                   cache: dict[str, list[str]]) -> bytes:
    directory_url = icon_v1_step_dir(param, date, cycle)
    if directory_url not in cache:
        try:
            cache[directory_url] = _directory_files(session, directory_url)
        except RuntimeError as exc:
            raise RuntimeError(f"DWD ICON não publicou {param} para {date}{cycle}: {exc}") from exc
    name = f"PT{lead:03d}H00M.grib2"
    if name not in cache[directory_url]:
        raise RuntimeError(f"DWD ICON não publicou {param} para {date}{cycle} F{lead:03d}")
    url = icon_v1_url(param, date, cycle, lead)
    response = _get(session, url)
    raw = _decompress(response.content, response.url)
    if not raw.startswith(b"GRIB"):
        raise RuntimeError(f"Resposta ICON inesperada para {url}; não parece GRIB2")
    return raw


def _icon_grid_run_candidates(
    session: requests.Session,
    date: str,
    cycle: str,
    cache: dict[str, list[str]],
) -> list[tuple[str, str]]:
    """Retorna ciclos anteriores que publicaram CLAT e CLON em conjunto.

    CLAT/CLON são coordenadas invariantes da malha nativa. O DWD pode não
    republicá-las em todos os ciclos, embora publique os campos meteorológicos
    da rodada. Por isso, não se deve presumir que a grade esteja no mesmo ciclo
    do T_2M/TOT_PREC.
    """
    requested_run = datetime.strptime(date + cycle, "%Y%m%d%H")
    runs_by_field: list[set[datetime]] = []

    for param in ICON_GRID_FIELDS:
        root_url = f"{ICON_V1_BASE}/{param}/r/"
        if root_url not in cache:
            cache[root_url] = _directory_files(session, root_url)

        available: set[datetime] = set()
        for href in cache[root_url]:
            # Apache escapes the run-time colon as %3A in DWD href values.
            # Decode before matching so current cycles are not silently discarded.
            entry = unquote(href.split("?", 1)[0].split("#", 1)[0]).rstrip("/")
            entry = entry.rsplit("/", 1)[-1]
            match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})T(\d{2}):00", entry)
            if not match:
                continue
            try:
                run_time = datetime.strptime(
                    match.group(1) + match.group(2), "%Y-%m-%d%H"
                )
            except ValueError:
                continue
            # Nunca usar uma grade publicada depois da rodada meteorológica.
            if run_time <= requested_run:
                available.add(run_time)
        runs_by_field.append(available)

    common_runs = set.intersection(*runs_by_field) if runs_by_field else set()
    return [
        (run.strftime("%Y%m%d"), run.strftime("%H"))
        for run in sorted(common_runs, reverse=True)
    ]


def _download_icon_grid(session: requests.Session, date: str, cycle: str, root: Path, cache: dict[str, list[str]]) -> None:
    """Baixa CLAT/CLON de um ciclo que realmente publicou os dois campos.

    A grade é invariante para a malha ICON; o DWD não precisa republicá-la em
    todos os ciclos. Preferimos a rodada solicitada e recuamos para o ciclo
    anterior mais recente que contenha CLAT e CLON juntos.
    """
    path = icon_grid_path(root, date, cycle)
    if path.exists() and path.stat().st_size > 100:
        LOG.info("ICON: grade nativa (CLAT/CLON) já existe; mantendo cache")
        return

    candidates = _icon_grid_run_candidates(session, date, cycle, cache)
    if not candidates:
        raise RuntimeError(
            f"DWD ICON não possui um ciclo comum CLAT/CLON até {date}{cycle}"
        )

    last_error: Exception | None = None
    for grid_date, grid_cycle in candidates:
        chunks: list[bytes] = []
        try:
            for code in ICON_GRID_FIELDS:
                LOG.info(
                    "DWD ICON: grade nativa %s usando ciclo %s %sZ",
                    code, grid_date, grid_cycle,
                )
                chunks.append(
                    _icon_v1_field(session, code, grid_date, grid_cycle, 0, cache)
                )
        except RuntimeError as exc:
            last_error = exc
            LOG.warning(
                "Grade ICON %s %sZ incompleta: %s; tentando ciclo anterior",
                grid_date, grid_cycle, exc,
            )
            continue

        _write_bytes(path, b"".join(chunks))
        if (grid_date, grid_cycle) != (date, cycle):
            LOG.info(
                "ICON: grade CLAT/CLON reutilizada de %s %sZ para a rodada %s %sZ",
                grid_date, grid_cycle, date, cycle,
            )
        return

    raise RuntimeError(
        f"Não foi possível obter CLAT/CLON para a grade ICON até {date}{cycle}: "
        f"{last_error}"
    )


def download_icon(date: str, cycle: str, hours: list[int], root: Path) -> None:
    session = _session()
    cache: dict[str, list[str]] = {}
    max_horizon = native_forecast_horizon("icon", cycle)
    eligible_hours = [lead for lead in hours if lead <= max_horizon]
    for lead in hours:
        if lead > max_horizon:
            LOG.warning(
                "DWD ICON %sZ: F%03d acima do horizonte nativo de F%03d; ignorando sem falhar o consenso",
                cycle, lead, max_horizon,
            )
    if eligible_hours:
        # As coordenadas da grade nativa não dependem do lead; baixamos uma vez por rodada.
        _download_icon_grid(session, date, cycle, root, cache)
    for lead in eligible_hours:
        path = raw_path(root, "icon", date, cycle, lead)
        if path.exists() and path.stat().st_size > 100:
            LOG.info("ICON F%03d já existe; mantendo cache", lead)
            continue
        chunks: list[bytes] = []
        for param in ICON_FIELDS.values():
            LOG.info("DWD ICON: %s F%03d", param, lead)
            chunks.append(_icon_v1_field(session, param, date, cycle, lead, cache))
        _write_bytes(path, b"".join(chunks))


def download_all(date: str, cycle: str, hours: list[int], root: str | Path, models: list[str] | None = None) -> None:
    root = Path(root)
    selected = models or list(MODEL_IDS)
    unknown = sorted(set(selected) - set(MODEL_IDS))
    if unknown:
        raise ValueError(f"Modelos desconhecidos: {', '.join(unknown)}")
    functions = {
        "ecmwf": download_ecmwf,
        "gfs": download_gfs,
        "icon": download_icon,
    }
    errors: list[str] = []
    for model in selected:
        try:
            LOG.info("Iniciando download: %s", model.upper())
            functions[model](date, cycle, hours, root)
            LOG.info("Download concluído: %s", model.upper())
        except Exception as exc:
            errors.append(f"{model.upper()}: {exc}")
            LOG.error("Falha no modelo %s: %s", model.upper(), exc)
    if errors:
        raise RuntimeError("Um ou mais modelos não foram obtidos; o consenso não foi publicado:\n- " + "\n- ".join(errors))
