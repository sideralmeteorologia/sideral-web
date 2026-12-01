from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
from pathlib import Path
from typing import Any

import numpy as np
import xarray as xr
from scipy.interpolate import RegularGridInterpolator
from scipy.spatial import cKDTree

from sideral_multimodels_025.core import (
    AGREEMENT_SCALES, FIELD_NAMES, FIELD_UNITS, MODEL_IDS, combine_arrays,
    icon_grid_path, make_target_grid, raw_path,
)

LOG = logging.getLogger("sideral_multimodels_025.process")

ALIASES = {
    "t2m": {"t2m", "2t", "tmp_2m", "temperature_2m"},
    "d2m": {"d2m", "2d", "td_2m", "dewpoint_2m"},
    "u10": {"u10", "10u", "u_10m", "u-component_of_wind_10m"},
    "v10": {"v10", "10v", "v_10m", "v-component_of_wind_10m"},
    "msl": {"msl", "prmsl", "mslet", "pmsl", "mean_sea_level_pressure"},
    "tp": {"tp", "apcp", "tot_prec", "total_precipitation", "precipitation"},
}
FIELD_ORDER = tuple(ALIASES.keys())


def _key(value: Any) -> str:
    return str(value or "").strip().lower().replace(" ", "_")


def _canonical_field(name: str, attrs: dict[str, Any]) -> str | None:
    candidates = [_key(name), _key(attrs.get("GRIB_shortName")), _key(attrs.get("shortName"))]
    for canonical, aliases in ALIASES.items():
        if any(candidate in aliases for candidate in candidates):
            return canonical
    return None

def _coord(da: xr.DataArray, names: tuple[str, ...]) -> np.ndarray | None:
    for name in names:
        if name in da.coords:
            try:
                return np.asarray(da.coords[name].values, dtype=np.float64)
            except (TypeError, ValueError):
                continue
    return None


def _step_value(attrs: dict[str, Any], key: str) -> float | None:
    value = attrs.get(key)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _precip_steps(attrs: dict[str, Any], lead: int) -> tuple[float | None, float | None]:
    start = _step_value(attrs, "GRIB_startStep")
    end = _step_value(attrs, "GRIB_endStep")
    raw = attrs.get("GRIB_stepRange") or attrs.get("stepRange")
    if (start is None or end is None) and raw is not None:
        match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*[-:]\s*(\d+(?:\.\d+)?)\s*", str(raw))
        if match:
            start, end = float(match.group(1)), float(match.group(2))
    if end is None:
        end = float(lead)
    return start, end


def _to_canonical_units(values: np.ndarray, field: str, units: str | None) -> np.ndarray:
    result = np.array(values, dtype=np.float32, copy=True)
    unit = (units or "").strip().lower().replace(" ", "")
    if field in {"t2m", "d2m"}:
        if unit in {"k", "kelvin", "degrees_k", "degk"} or "kelvin" in unit:
            result = result - np.float32(273.15)
    elif field == "msl":
        if unit in {"pa", "pascal", "pascals", "n/m2", "nm-2"} or unit.startswith("pa{"):
            result = result / np.float32(100.0)
        elif unit in {"hpa", "mbar", "millibar"}:
            pass
    elif field == "tp":
        # 1 kg m-2 de água líquida equivale a 1 mm de precipitação.
        if unit in {"m", "metre", "meter", "mofwater"}:
            result = result * np.float32(1000.0)
    result[~np.isfinite(result)] = np.nan
    return result


def _sphere(lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    lat_r = np.deg2rad(lat.ravel())
    lon_r = np.deg2rad(lon.ravel())
    return np.column_stack((np.cos(lat_r) * np.cos(lon_r), np.cos(lat_r) * np.sin(lon_r), np.sin(lat_r)))


class Regridder:
    """Regrade para 0,25°. Grade regular: interpolação linear; grade irregular: vizinho mais próximo."""
    def __init__(self, resolution: float = 0.25):
        self.target_lat, self.target_lon = make_target_grid(resolution)
        self.lon_mesh, self.lat_mesh = np.meshgrid(self.target_lon, self.target_lat)
        self.target_points = _sphere(self.lat_mesh, self.lon_mesh)
        self._tree_indices: dict[str, np.ndarray] = {}
        self._tree_valid: dict[str, np.ndarray] = {}

    def apply(self, values: np.ndarray, latitude: np.ndarray, longitude: np.ndarray) -> np.ndarray:
        data = np.asarray(values, dtype=np.float32)
        lat = np.asarray(latitude, dtype=np.float64)
        lon = np.asarray(longitude, dtype=np.float64)
        data = np.squeeze(data)

        # Grade regular latitude x longitude.
        if lat.ndim == 1 and lon.ndim == 1 and lat.size != lon.size and data.ndim == 2:
            if data.shape == (lon.size, lat.size):
                data = data.T
            if data.shape != (lat.size, lon.size):
                raise ValueError(f"Campo regular incompatível com coordenadas: {data.shape}, lat={lat.size}, lon={lon.size}")
            lat_norm = lat.copy()
            lat_order = np.argsort(lat_norm)
            lat_norm = lat_norm[lat_order]
            data = data[lat_order, :]
            lon_norm = ((lon + 180.0) % 360.0) - 180.0
            lon_order = np.argsort(lon_norm)
            lon_norm = lon_norm[lon_order]
            data = data[:, lon_order]
            # Remove coordenadas repetidas, como -180 e 180 no mesmo arquivo.
            keep = np.ones(lon_norm.size, dtype=bool)
            keep[1:] = np.diff(lon_norm) > 1e-7
            lon_norm = lon_norm[keep]
            data = data[:, keep]
            if lon_norm.size >= 3 and lon_norm[-1] - lon_norm[0] > 300:
                lon_ext = np.concatenate(([lon_norm[-1] - 360.0], lon_norm, [lon_norm[0] + 360.0]))
                data_ext = np.concatenate((data[:, [-1]], data, data[:, [0]]), axis=1)
            else:
                lon_ext, data_ext = lon_norm, data
            interp = RegularGridInterpolator(
                (lat_norm, lon_ext), data_ext, method="linear", bounds_error=False, fill_value=np.nan
            )
            query = np.column_stack((self.lat_mesh.ravel(), self.lon_mesh.ravel()))
            return interp(query).reshape(self.lat_mesh.shape).astype(np.float32)

        # Grade irregular (por exemplo, a grade triangular/icosaédrica do ICON).
        if lat.shape == lon.shape and data.size == lat.size and lat.size > 100:
            signature = hashlib.sha1(lat.astype("float32").tobytes() + lon.astype("float32").tobytes()).hexdigest()
            indices = self._tree_indices.get(signature)
            if indices is None:
                tree = cKDTree(_sphere(lat, lon))
                distance, indices = tree.query(self.target_points, k=1, workers=-1)
                # Não extrapolar uma grade regional para o globo todo. 120 km deixa
                # margem para a grade global nativa e para a grade de destino de 0,5°.
                valid = distance <= (2.0 * np.sin((120.0 / 6371.0) / 2.0))
                indices = indices.astype(np.int64)
                indices[~valid] = -1
                self._tree_indices[signature] = indices
                self._tree_valid[signature] = valid
            valid = self._tree_valid[signature]
            flat = np.full(self.target_points.shape[0], np.nan, dtype=np.float32)
            flat[valid] = data.ravel()[indices[valid]]
            return flat.reshape(self.lat_mesh.shape)

        # Alguns arquivos apresentam uma malha 2D em coordenadas auxiliares.
        if lat.shape == lon.shape and lat.shape == data.shape and data.ndim == 2:
            signature = hashlib.sha1(lat.astype("float32").tobytes() + lon.astype("float32").tobytes()).hexdigest()
            indices = self._tree_indices.get(signature)
            if indices is None:
                tree = cKDTree(_sphere(lat, lon))
                distance, indices = tree.query(self.target_points, k=1, workers=-1)
                # Não extrapolar uma grade regional para o globo todo. 120 km deixa
                # margem para a grade global nativa e para a grade de destino de 0,5°.
                valid = distance <= (2.0 * np.sin((120.0 / 6371.0) / 2.0))
                indices = indices.astype(np.int64)
                indices[~valid] = -1
                self._tree_indices[signature] = indices
                self._tree_valid[signature] = valid
            valid = self._tree_valid[signature]
            flat = np.full(self.target_points.shape[0], np.nan, dtype=np.float32)
            flat[valid] = data.ravel()[indices[valid]]
            return flat.reshape(self.lat_mesh.shape)

        raise ValueError(f"Formato de grade GRIB não suportado: valores={data.shape}, lat={lat.shape}, lon={lon.shape}")


def _load_icon_grid(path: Path) -> tuple[np.ndarray, np.ndarray]:
    """Lê as coordenadas CLAT/CLON (grade icosaédrica nativa do ICON) de um GRIB2.

    O ICON global grava essas coordenadas em radianos no GRIB nativo; se algum
    dia vierem em graus (abrangência fora de [-pi, pi]), a conversão é pulada.
    """
    try:
        import cfgrib
        opened = cfgrib.open_datasets(str(path), backend_kwargs={"indexpath": ""})
    except Exception as exc:
        raise RuntimeError(f"Não foi possível ler a grade ICON (CLAT/CLON) em {path.name}: {exc}") from exc

    lat: np.ndarray | None = None
    lon: np.ndarray | None = None
    try:
        for ds in opened:
            for name, da in ds.data_vars.items():
                key = _key(name) or _key(da.attrs.get("GRIB_shortName"))
                values = np.asarray(da.values, dtype=np.float64).ravel()
                if values.size == 0:
                    continue
                if np.nanmax(np.abs(values)) <= (np.pi + 1e-6):
                    values = np.rad2deg(values)
                if key in {"clat", "tlat"}:
                    lat = values
                elif key in {"clon", "tlon"}:
                    lon = values
    finally:
        for ds in opened:
            try:
                ds.close()
            except Exception:
                pass
    if lat is None or lon is None or lat.size != lon.size:
        raise RuntimeError(f"Grade ICON (CLAT/CLON) inválida ou incompleta em {path.name}")
    lon = ((lon + 180.0) % 360.0) - 180.0
    return lat, lon


def _read_fields(
    path: Path,
    lead: int,
    regridder: Regridder,
    icon_grid: tuple[np.ndarray, np.ndarray] | None = None,
) -> dict[str, dict[str, Any]]:
    try:
        datasets = xr.backends.list_engines()
        if "cfgrib" not in datasets:
            raise RuntimeError("engine cfgrib não está instalado")
        import cfgrib
        opened = cfgrib.open_datasets(str(path), backend_kwargs={"indexpath": ""})
    except Exception as exc:
        raise RuntimeError(f"Não foi possível ler {path.name} como GRIB2: {exc}") from exc

    result: dict[str, dict[str, Any]] = {}
    try:
        for ds in opened:
            for name, da in ds.data_vars.items():
                attrs = dict(da.attrs)
                field = _canonical_field(name, attrs)
                if field is None or field in result:
                    continue
                lat = _coord(da, ("latitude", "lat"))
                lon = _coord(da, ("longitude", "lon"))
                values = np.asarray(da.values)
                values = np.squeeze(values)
                if (lat is None or lon is None) and icon_grid is not None and values.size == icon_grid[0].size:
                    # Grade icosaédrica nativa do ICON: o GRIB do campo não traz
                    # lat/lon (ecCodes não resolve coordenadas para
                    # gridType='unstructured_grid'); a ordenação das células é a
                    # mesma em todos os campos de uma mesma rodada/grade, então
                    # reaproveitamos CLAT/CLON baixados à parte.
                    lat, lon = icon_grid
                if lat is None or lon is None:
                    continue
                # Para malhas regulares com coordenadas como dimensões, garante que o eixo
                # vertical da matriz corresponde à latitude e o horizontal à longitude.
                lat_dim = da.coords["latitude"].dims[0] if "latitude" in da.coords and da.coords["latitude"].ndim == 1 else None
                lon_dim = da.coords["longitude"].dims[0] if "longitude" in da.coords and da.coords["longitude"].ndim == 1 else None
                if values.ndim == 2 and lat_dim and lon_dim and lat_dim != lon_dim and set((lat_dim, lon_dim)).issubset(da.dims):
                    values = np.asarray(da.transpose(lat_dim, lon_dim).values)
                else:
                    values = np.squeeze(values)
                canonical_unit_field = "tp" if field == "tp" else field
                values = _to_canonical_units(values, canonical_unit_field, attrs.get("units"))
                gridded = regridder.apply(values, lat, lon)
                start, end = _precip_steps(attrs, lead) if field == "tp" else (None, None)
                result[field] = {
                    "values": gridded,
                    "units": FIELD_UNITS.get("tp6h") if field == "tp" else FIELD_UNITS.get(field),
                    "start_step": start,
                    "end_step": end,
                    "raw_units": attrs.get("units", "unknown"),
                    "source_name": name,
                    "step_type": attrs.get("GRIB_stepType", attrs.get("stepType", "unknown")),
                }
        if not result:
            raise RuntimeError(f"Nenhuma variável reconhecida em {path.name}; verifique os shortName/níveis do GRIB")
        return result
    finally:
        for ds in opened:
            try:
                ds.close()
            except Exception:
                pass


def _precipitation_intervals(
    model: str,
    hours: list[int],
    fields_by_hour: dict[int, dict[str, dict[str, Any]]],
    default_mode: str = "cumulative",
    grid_shape: tuple[int, int] = (361, 720),
) -> dict[int, np.ndarray]:
    result: dict[int, np.ndarray] = {}
    previous_raw: np.ndarray | None = None
    previous_lead: int | None = None
    for lead in hours:
        entry = fields_by_hour.get(lead, {}).get("tp")
        if not entry:
            result[lead] = np.full(grid_shape, np.nan, dtype=np.float32)
            continue
        current = entry["values"].astype(np.float32)
        start = entry.get("start_step")
        end = entry.get("end_step")
        if lead == 0:
            result[lead] = np.zeros_like(current)
            previous_raw, previous_lead = current, lead
            continue

        mode = default_mode
        if start is not None and end is not None:
            if abs(float(start)) < 1e-5 and abs(float(end) - float(lead)) < 1e-5:
                mode = "cumulative"
            elif previous_lead is not None and abs(float(start) - float(previous_lead)) < 1e-5 and abs(float(end) - float(lead)) < 1e-5:
                mode = "interval"
            else:
                LOG.warning("%s F%03d: stepRange %s–%s não é um intervalo de 6 h claramente identificado", model.upper(), lead, start, end)
        if mode == "cumulative":
            if previous_raw is not None and previous_lead is not None and lead - previous_lead == 6:
                interval = current - previous_raw
                interval[interval < 0] = 0.0
                result[lead] = interval
            else:
                result[lead] = np.full_like(current, np.nan)
        elif mode == "interval":
            result[lead] = current
        else:
            result[lead] = np.full_like(current, np.nan)
        previous_raw, previous_lead = current, lead
    return result


def _write_matrix_json(stream, matrix: np.ndarray, integer: bool = False) -> None:
    """Write float32 values using their shortest round-trip JSON representation."""
    values = np.asarray(matrix)
    if values.ndim != 2:
        raise ValueError(f"Expected a 2-D matrix, received {values.shape}")
    stream.write("[")
    for row_index, row in enumerate(values):
        if row_index:
            stream.write(",")
        stream.write("[")
        for column_index, value in enumerate(row):
            if column_index:
                stream.write(",")
            if integer:
                stream.write(str(int(value)))
            elif not np.isfinite(value):
                stream.write("null")
            else:
                # NumPy's unique positional formatter emits the shortest decimal
                # that round-trips to this float32, unlike float(value)+json.dump
                # which promotes it and writes up to 17 significant digits.
                stream.write(np.format_float_positional(
                    np.float32(value), unique=True, trim="-"
                ))
        stream.write("]")
    stream.write("]")

def process_run(
    date: str,
    cycle: str,
    hours: list[int],
    raw_root: str | Path,
    output_dir: str | Path,
    resolution: float = 0.25,
    minimum_models: int = 2,
    models: list[str] | None = None,
    precipitation_modes: dict[str, str] | None = None,
) -> Path:
    """Process one model/lead at a time and stream field JSONs to disk."""
    raw_root = Path(raw_root)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    selected_models = models or list(MODEL_IDS)
    regridder = Regridder(resolution)

    # Regridded inputs are staged as NPY files; all validity grids are never
    # held in RAM together. Precipitation accumulation is the only per-model
    # multi-lead memory buffer required by the interval-difference algorithm.
    cache_dir = output_dir / ".regrid_cache"
    if cache_dir.exists():
        shutil.rmtree(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    model_paths: dict[str, dict[int, dict[str, Path]]] = {}

    for model in selected_models:
        model_paths[model] = {}
        model_cache = cache_dir / model
        model_cache.mkdir(parents=True, exist_ok=True)
        precipitation_inputs: dict[int, dict[str, dict[str, Any]]] = {}
        has_temperature = False
        icon_grid: tuple[np.ndarray, np.ndarray] | None = None

        if model == "icon":
            grid_path = icon_grid_path(raw_root, date, cycle)
            if grid_path.exists() and grid_path.stat().st_size > 100:
                icon_grid = _load_icon_grid(grid_path)
            else:
                raise FileNotFoundError(
                    f"Grade ICON CLAT/CLON ausente ou vazia: {grid_path}"
                )

        for lead in hours:
            source_path = raw_path(raw_root, model, date, cycle, lead)
            if not source_path.exists() or source_path.stat().st_size < 100:
                LOG.warning(
                    "Arquivo ausente para %s F%03d: %s",
                    model.upper(), lead, source_path,
                )
                continue

            fields = _read_fields(source_path, lead, regridder, icon_grid=icon_grid)
            model_paths[model][lead] = {}
            if "t2m" in fields:
                has_temperature = True
            if "tp" in fields:
                precipitation_inputs[lead] = {"tp": fields["tp"]}

            for field, entry in fields.items():
                npy_path = model_cache / f"f{lead:03d}_{field}.npy"
                np.save(
                    npy_path,
                    np.asarray(entry["values"], dtype=np.float32),
                    allow_pickle=False,
                )
                model_paths[model][lead][field] = npy_path
            del fields

        if not has_temperature:
            raise RuntimeError(
                f"Nenhum campo de temperatura a 2 m reconhecido para {model.upper()}; "
                "o produto exige os modelos selecionados"
            )

        mode = (precipitation_modes or {}).get(model, "cumulative")
        precipitation_6h = _precipitation_intervals(
            model,
            hours,
            precipitation_inputs,
            mode,
            (regridder.target_lat.size, regridder.target_lon.size),
        )
        for lead, values in precipitation_6h.items():
            raw_tp_path = model_paths[model].get(lead, {}).get("tp")
            if raw_tp_path is None:
                continue
            raw_tp_path.unlink(missing_ok=True)
            output_tp_path = model_cache / f"f{lead:03d}_tp6h.npy"
            np.save(output_tp_path, np.asarray(values, dtype=np.float32), allow_pickle=False)
            model_paths[model][lead].pop("tp", None)
            model_paths[model][lead]["tp6h"] = output_tp_path

        del precipitation_inputs, precipitation_6h, icon_grid

    target_lat, target_lon = make_target_grid(resolution)
    from datetime import datetime, timedelta, timezone

    init = datetime.strptime(date + cycle, "%Y%m%d%H").replace(tzinfo=timezone.utc)
    valid_times = [
        (init + timedelta(hours=lead)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for lead in hours
    ]
    grid_info = {
        "rows": int(target_lat.size),
        "columns": int(target_lon.size),
        "latitudeStart": float(target_lat[0]),
        "latitudeStep": float(resolution),
        "longitudeStart": float(target_lon[0]),
        "longitudeStep": float(resolution),
        "longitudeWrap": "[-180, 180)",
        "arrayOrder": "latitude-major; rows west-to-east",
    }

    fields_dir = output_dir / "fields"
    if fields_dir.exists():
        shutil.rmtree(fields_dir)
    fields_dir.mkdir(parents=True, exist_ok=True)

    qc: dict[str, dict[str, Any]] = {
        field: {"hours": {}, "available_models": []}
        for field in FIELD_NAMES
    }
    file_records: list[dict[str, Any]] = []

    # Each iteration reads only one lead's source matrices, combines them,
    # writes six independent field files, and releases those matrices.
    for hour_index, lead in enumerate(hours):
        for field in FIELD_NAMES:
            arrays: list[np.ndarray] = []
            contributing_models: list[str] = []

            for model in selected_models:
                npy_path = model_paths.get(model, {}).get(lead, {}).get(field)
                if npy_path is None or not npy_path.is_file():
                    continue
                arrays.append(np.load(npy_path, mmap_mode="r", allow_pickle=False))
                contributing_models.append(model)

            if arrays:
                combined = combine_arrays(
                    arrays, minimum_models, AGREEMENT_SCALES[field]
                )
            else:
                shape = (target_lat.size, target_lon.size)
                combined = {
                    "mean": np.full(shape, np.nan, dtype=np.float32),
                    "spread": np.full(shape, np.nan, dtype=np.float32),
                    "nmodels": np.zeros(shape, dtype=np.uint8),
                    "agreement": np.full(shape, np.nan, dtype=np.float32),
                }

            valid_cells = int(np.isfinite(combined["mean"]).sum())
            qc[field]["hours"][str(lead)] = {
                "contributing_models": len(contributing_models),
                "models": contributing_models,
                "finite_cells_per_source": [
                    int(np.isfinite(array).sum()) for array in arrays
                ],
                "cells_with_minimum_models": valid_cells,
            }
            for model in contributing_models:
                if model not in qc[field]["available_models"]:
                    qc[field]["available_models"].append(model)

            metadata = {
                "schema": "sideral-multimodels-field-v1",
                "product": "SIDERAL MULTIMODELS 0.25",
                "version": "1.0.0",
                "runDate": date,
                "runCycle": f"{cycle}Z",
                "initTime": init.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "forecastHour": int(lead),
                "validTime": valid_times[hour_index],
                "field": field,
                "units": FIELD_UNITS[field],
                "gridResolutionDegrees": float(resolution),
                "grid": grid_info,
                "models": contributing_models,
                "minimumModelsPerCell": int(minimum_models),
                "validCells": valid_cells,
                "qualityControl": qc[field]["hours"][str(lead)],
            }
            matrices = {
                "values": combined["mean"],
                "spread": combined["spread"],
                "nmodels": combined["nmodels"],
                "agreement": combined["agreement"],
            }
            output_path = fields_dir / f"{field}_f{lead:03d}.json"
            with output_path.open("w", encoding="utf-8", newline="\n") as stream:
                encoded = json.dumps(
                    metadata, ensure_ascii=False, separators=(",", ":"), allow_nan=False
                )
                stream.write(encoded[:-1])
                stream.write(',"arrays":{')
                for array_index, (array_name, matrix) in enumerate(matrices.items()):
                    if array_index:
                        stream.write(",")
                    stream.write(json.dumps(array_name) + ":")
                    _write_matrix_json(
                        stream, matrix, integer=(array_name == "nmodels")
                    )
                stream.write("}}")

            file_records.append({
                "path": f"fields/{output_path.name}",
                "field": field,
                "forecastHour": int(lead),
                "validTime": valid_times[hour_index],
                "units": FIELD_UNITS[field],
                "size": output_path.stat().st_size,
            })
            del arrays, combined, matrices

    manifest = {
        "schema": "sideral-multimodels-manifest-v1",
        "product": "SIDERAL MULTIMODELS 0.25",
        "productId": "multimodels-025",
        "version": "1.0.0",
        "status": "complete_with_qc",
        "runDate": date,
        "runCycle": f"{cycle}Z",
        "initTime": init.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "resolutionDegrees": float(resolution),
        "grid": grid_info,
        "forecastHours": [int(hour) for hour in hours],
        "models": selected_models,
        "minimumModelsPerCell": int(minimum_models),
        "variableNames": list(FIELD_NAMES),
        "fileCount": len(file_records),
        "files": file_records,
        "qualityControl": qc,
        "methodNotes": [
            "Um JSON independente é publicado por variável e horário de previsão.",
            "Cada matriz tem 721 x 1440 células na grade global de 0,25°.",
            "Grades regulares usam interpolação linear; a grade nativa irregular do ICON usa vizinho mais próximo.",
            "spread é o desvio padrão entre modelos; agreement é um índice descritivo, não uma probabilidade calibrada.",
            "Valores sem modelos suficientes são null; campos ausentes não são preenchidos com zero.",
            "tp6h só é calculado quando os metadados GRIB permitem identificar o intervalo temporal.",
            "As grades regradeadas são armazenadas temporariamente em NPY e processadas lead por lead.",
        ],
    }

    # Remove staging grids before a caller copies the directory to public artifacts.
    shutil.rmtree(cache_dir)
    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (output_dir / "qc.json").write_text(
        json.dumps(qc, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    LOG.info("Generated %d independent field JSON files in %s", len(file_records), fields_dir)
    return manifest_path
