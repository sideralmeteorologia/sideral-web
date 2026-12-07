from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path

from PIL import Image

from map_preview import render_map_preview

FIXTURE = Path(__file__).parent / "fixtures" / "legend.json"


def test_offline_map_preview_has_expected_dimensions_and_metadata(tmp_path):
    legend = json.loads(FIXTURE.read_text(encoding="utf-8"))
    first = legend["entries"][0]["color"]
    last = legend["entries"][-1]["color"]
    rgba = Image.new("RGBA", (24, 20), (0, 0, 0, 0))
    rgba.putpixel((8, 8), (int(first[1:3], 16), int(first[3:5], 16), int(first[5:7], 16), 255))
    rgba.putpixel((15, 11), (int(last[1:3], 16), int(last[3:5], 16), int(last[5:7], 16), 255))
    payload = BytesIO()
    rgba.save(payload, format="PNG")

    output = tmp_path / "preview.png"
    meta = render_map_preview(
        payload.getvalue(), legend, "202612071710", output, fetch_basemap=False
    )

    assert output.exists()
    assert meta["width"] == 1400
    assert meta["height"] == 815
    assert meta["georeferencing"] == "provisional_not_validated"
    assert meta["legendUnit"] == "unidade não informada"
    with Image.open(output) as rendered:
        assert rendered.size == (1400, 815)
        assert rendered.info["TimestampUTC"] == "202612071710"
        assert rendered.info["Georeferencing"].startswith("PROVISIONAL")
