from __future__ import annotations

import tarfile
import tempfile
import unittest
from pathlib import Path

from sul_artifact_bundle import (
    CHECKPOINT_ARCHIVE,
    DIAGNOSTICS_ARCHIVE,
    build_checkpoint,
    build_diagnostics,
    extract_checkpoint,
)


class SulArtifactBundleTests(unittest.TestCase):
    def test_checkpoint_roundtrip_preserves_native_timestamp_colons(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            restart = root / "sul-restart-3-wrfrst_d01_2026-11-29_15:00:00"
            restart.write_bytes(b"wrf-restart")
            (root / "sul-namelist.input").write_text("&time_control\n/\n", encoding="utf-8")
            (root / "sul-boundary-4km-wrfbdy_d01").write_bytes(b"wrf-boundary")
            (root / "sul-run.env").write_text("RUN_DATE=20261129\nRUN_CYCLE=12\n", encoding="utf-8")

            archive = build_checkpoint(root)
            self.assertEqual(archive.name, CHECKPOINT_ARCHIVE)
            self.assertNotIn(":", archive.name)
            with tarfile.open(archive, "r:") as tf:
                self.assertIn(restart.name, tf.getnames())

            for name in (restart.name, "sul-namelist.input", "sul-boundary-4km-wrfbdy_d01", "sul-run.env"):
                (root / name).unlink()
            restored = extract_checkpoint(root)
            self.assertEqual({p.name for p in restored}, {
                restart.name, "sul-namelist.input", "sul-boundary-4km-wrfbdy_d01", "sul-run.env"
            })
            self.assertEqual((root / restart.name).read_bytes(), b"wrf-restart")

    def test_diagnostics_archive_contains_colon_paths_but_archive_name_is_portable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested = root / "wrf_work" / "SOIL:2026-11-29_12"
            nested.parent.mkdir(parents=True)
            nested.write_text("diagnostic", encoding="utf-8")

            archive = build_diagnostics(root)
            self.assertIsNotNone(archive)
            assert archive is not None
            self.assertEqual(archive.name, DIAGNOSTICS_ARCHIVE)
            self.assertNotIn(":", archive.name)
            with tarfile.open(archive, "r:") as tf:
                self.assertIn("wrf_work/SOIL:2026-11-29_12", tf.getnames())

    def test_diagnostics_without_directories_are_optional(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(build_diagnostics(Path(tmp)))


if __name__ == "__main__":
    unittest.main()
