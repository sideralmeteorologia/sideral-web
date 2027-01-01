#!/usr/bin/env python3
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np


class WRFSegmentMergeIntegrationTest(unittest.TestCase):
    def _profile(self, runner: Path) -> dict[str, str]:
        values: dict[str, str] = {}
        for line in (runner / "profile.env").read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key] = value.strip().strip("'\"")
        return values

    def test_complete_forecast_merge_deduplicates_restart_boundaries(self) -> None:
        source_runner = Path(__file__).resolve().parents[1]
        product = source_runner.name
        variant = "wrf2" if product.endswith("-wrf2") else "wrf"
        profile = self._profile(source_runner)
        forecast_hours = int(profile["WRF_FORECAST_HOURS"])
        resolution = int(profile["WRF_TARGET_RESOLUTION_KM"])
        e_we = int(profile["WRF_E_WE"])
        e_sn = int(profile["WRF_E_SN"])
        dx = int(profile["WRF_DX_METERS"])
        dy = int(profile["WRF_DY_METERS"])
        model_key = profile["WRF_PRODUCT_KEY_WRF2" if variant == "wrf2" else "WRF_PRODUCT_KEY"]
        model = profile["WRF_PRODUCT_MODEL_WRF2" if variant == "wrf2" else "WRF_PRODUCT_MODEL"]

        helper = json.loads((source_runner / "shared" / "severe_diagnostics_catalog.json").read_text(encoding="utf-8"))
        severe_ids = [item["id"] for item in helper["fields"]]
        seg_h = int(profile.get("WRF_SEGMENT_HOURS") or 3)
        expected_segments = (forecast_hours + seg_h - 1) // seg_h
        expected_frames = forecast_hours + 1
        base_time = dt.datetime(2026, 11, 30, 0, 0, 0, tzinfo=dt.timezone.utc)

        with tempfile.TemporaryDirectory(prefix="wrf-merge-test-") as directory:
            root = Path(directory)
            temp_runner = root / "runners" / "pilot_rebuild" / product
            (temp_runner / "catalogs").mkdir(parents=True)
            shutil.copy2(source_runner / "profile.env", temp_runner / "profile.env")
            shutil.copy2(source_runner / "catalogs" / f"{variant}.json", temp_runner / "catalogs" / f"{variant}.json")

            artifacts = root / "artifacts"
            artifacts.mkdir()
            for segment in range(expected_segments):
                start_hour = segment * seg_h
                end_hour = min(start_hour + seg_h, forecast_hours)
                segment_root = artifacts / f"segment-{segment:02d}"
                products_dir = segment_root / f"{product}_products_{segment}"
                products_dir.mkdir(parents=True)
                segment_frames = []

                for hour in range(start_hour, end_hour + 1):
                    valid = base_time + dt.timedelta(hours=hour)
                    stamp = valid.strftime("%Y-%m-%d_%H:%M:%S")
                    product_name = f"frame_{hour:03d}.npz"
                    np.savez_compressed(products_dir / product_name, fixture=np.asarray([hour], dtype=np.int32))
                    # Sondagem do horário no mesmo formato de sounding_extract.write_hour.
                    snd = products_dir / "soundings"
                    snd.mkdir(exist_ok=True)
                    npts, nz = 6, 4
                    np.savez_compressed(
                        snd / (valid.strftime("%Y%m%dT%H%M%SZ") + ".npz"),
                        lat=np.linspace(-26, -25, npts).astype(np.float32),
                        lon=np.linspace(-50, -49, npts).astype(np.float32),
                        valid_time=np.asarray(valid.strftime("%Y-%m-%dT%H:%M:%SZ")),
                        stride=np.asarray(3), shape=np.asarray([2, 3]),
                        lv_p=np.tile(np.asarray([9500, 8500, 5000, 900], np.int16)[:, None], (1, npts)),
                        lv_z=np.tile(np.asarray([500, 1500, 5800, 17000], np.int16)[:, None], (1, npts)),
                        lv_t=np.full((nz, npts), hour * 10, np.int16),
                        lv_td=np.full((nz, npts), -100, np.int16),
                        lv_u=np.full((nz, npts), 50, np.int16),
                        lv_v=np.full((nz, npts), -20, np.int16),
                        sf_ps=np.full(npts, 9600, np.int16), sf_zs=np.full(npts, 400, np.int16),
                    )
                    # Volume 3D (opcional): só os horários pares, para conferir que a falta não atrapalha.
                    if hour % 2 == 0:
                        (products_dir / "cells3d").mkdir(exist_ok=True)
                        (products_dir / "cells3d" / f"frame_{hour:03d}.bin").write_bytes(b"C3D1" + bytes([hour]))
                    segment_frames.append({
                        "file": f"wrfout_d01_{stamp}",
                        "time": stamp,
                        "product": product_name,
                        "shape": [e_sn - 1, e_we - 1],
                        "variables": ["reflectivity_native_dbz"],
                        "severeDiagnostics": {"available": severe_ids, "unavailable": []},
                    })

                severe_frames = [
                    {"time": frame["time"], "available": severe_ids, "unavailable": [], "inputs": {}}
                    for frame in segment_frames
                ]
                severe_fields = {
                    name: {
                        "status": "available",
                        "availableFrames": len(segment_frames),
                        "totalFrames": len(segment_frames),
                        "method": "synthetic fixture",
                    }
                    for name in severe_ids
                }
                metadata = {
                    "model": model,
                    "modelKey": model_key,
                    "modelVariant": variant,
                    "resolutionKm": resolution,
                    "sourceModel": "ICON",
                    "nativeReflectivity": "REFL_10CM",
                    "domain": {"e_we": e_we, "e_sn": e_sn, "dx_m": dx, "dy_m": dy},
                    "frames": segment_frames,
                    "severeDiagnostics": {
                        "fields": severe_fields,
                        "methods": {name: "synthetic fixture" for name in severe_ids},
                        "frames": severe_frames,
                    },
                    "products": {"reflectivity_native_dbz": "native REFL_10CM"},
                }
                (segment_root / f"{product}-products-{segment}.json").write_text(
                    json.dumps(metadata), encoding="utf-8"
                )

                if segment == 0:
                    (products_dir / "grid.json").write_text(
                        json.dumps({"shape": [e_sn - 1, e_we - 1], "modelKey": model_key}),
                        encoding="utf-8",
                    )
                    np.savez_compressed(products_dir / "vertical-f000.npz", pressure_pa=np.asarray([100000.0]))

            output = root / "merged"
            env = os.environ.copy()
            env["GITHUB_WORKSPACE"] = str(root)
            env["WRF_PRODUCT_ID"] = product
            script = source_runner / "shared" / "merge_products.py"
            subprocess.run(
                [sys.executable, str(script), "--artifacts-root", str(artifacts), "--output-dir", str(output)],
                check=True,
                env=env,
                capture_output=True,
                text=True,
            )

            manifest = json.loads((output / "metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["model"], model)
            self.assertEqual(manifest["modelKey"], model_key)
            self.assertEqual(manifest["modelVariant"], variant)
            self.assertEqual(manifest["frameCount"], expected_frames)
            self.assertEqual(len(manifest["frames"]), expected_frames)
            self.assertEqual(len({frame["time"] for frame in manifest["frames"]}), expected_frames)
            self.assertEqual(len(list((output / "frames").glob("*.npz"))), expected_frames)
            self.assertEqual(manifest["severeDiagnostics"]["fields"]["stp"]["availableFrames"], expected_frames)
            self.assertEqual(manifest["severeDiagnostics"]["fields"]["stp"]["totalFrames"], expected_frames)
            self.assertEqual(len(manifest["severeDiagnostics"]["frames"]), expected_frames)
            self.assertEqual(len(manifest["severeDiagnostics"]["fields"]), 46)
            self.assertTrue((output / "grid.json").is_file())
            self.assertTrue((output / "vertical-f000.npz").is_file())
            self.assertTrue((output / "variable_catalog.json").is_file())
            volumes = manifest["cells3d"]["frames"]
            self.assertEqual(manifest["cells3d"]["format"], "C3D1")
            self.assertEqual(len(volumes), len(range(0, expected_frames, 2)))
            self.assertEqual((output / volumes[1]["file"]).read_bytes(), b"C3D1" + bytes([2]))
            self.assertTrue((output / "soundings.bin").is_file())
            self.assertEqual(manifest["soundings"]["hours"], list(range(expected_frames)))
            self.assertEqual(manifest["soundings"]["npoints"], 6)
            self.assertEqual(manifest["soundings"]["nlev"], 4)
            sys.path.insert(0, str(source_runner / "shared"))
            import sounding_pack
            _, record = sounding_pack.read_point(output / "soundings.bin", 2)
            t_col = len(sounding_pack.SFC_VARS) + 2 * 4
            self.assertEqual([int(v) for v in record[:, t_col]], [h * 10 for h in range(expected_frames)])


if __name__ == "__main__":
    unittest.main(verbosity=2)
