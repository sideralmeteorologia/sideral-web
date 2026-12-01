import gzip
import importlib.util
import json
from pathlib import Path


PUBLISHER_PATH = (
    Path(__file__).resolve().parents[2]
    / ".github"
    / "scripts"
    / "publish_model_release.py"
)
SPEC = importlib.util.spec_from_file_location("sideral_release_publisher", PUBLISHER_PATH)
assert SPEC is not None and SPEC.loader is not None
PUBLISHER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PUBLISHER)


def test_release_asset_groups_never_exceed_limit(tmp_path):
    assets = []
    for index in range(851):
        path = tmp_path / f"field-{index:04d}.json"
        path.write_text("{}", encoding="utf-8")
        assets.append(path)

    groups = PUBLISHER.group_release_assets(assets)

    assert [len(group) for group in groups] == [850, 1]
    assert sum(len(group) for group in groups) == len(assets)


def test_raw_asset_groups_respect_bytes_and_file_count(tmp_path, monkeypatch):
    monkeypatch.setattr(PUBLISHER, "MAX_RAW_BRANCH_BYTES", 10)
    monkeypatch.setattr(PUBLISHER, "MAX_RAW_BRANCH_FILES", 2)
    assets = []
    for name, content in (("a", b"123456"), ("b", b"abcdef"), ("c", b"x")):
        path = tmp_path / name
        path.write_bytes(content)
        assets.append(path)

    groups = PUBLISHER.group_raw_assets(assets)

    assert [[item.name for item in group] for group in groups] == [["a"], ["b", "c"]]
    assert all(sum(item.stat().st_size for item in group) <= 10 for group in groups)
    assert all(len(group) <= 2 for group in groups)


def test_gzip_json_is_preserved_and_expanded_for_browser(tmp_path):
    source = tmp_path / "source.json.gz"
    expected = {"field": "t2m", "values": [18.25, None]}
    with gzip.open(source, "wt", encoding="utf-8") as stream:
        json.dump(expected, stream)

    expanded = PUBLISHER.expand_json_gzip(
        [(source, "fields/t2m.json.gz")],
        tmp_path / "expanded",
    )

    assert len(expanded) == 2
    assert expanded[0][1] == "fields/t2m.json"
    assert expanded[1] == (source, "fields/t2m.json.gz")
    assert json.loads(expanded[0][0].read_text(encoding="utf-8")) == expected


def test_release_part_tag_is_stable():
    root = "sideral-data-global-nwp-latest"
    assert PUBLISHER.release_tag_for_index(root, 0) == root
    assert PUBLISHER.release_tag_for_index(root, 1) == "sideral-data-global-nwp-part-002"
    assert PUBLISHER.release_tag_for_index(root, 2) == "sideral-data-global-nwp-part-003"
