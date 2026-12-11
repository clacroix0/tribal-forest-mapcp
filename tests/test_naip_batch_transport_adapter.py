from copy import deepcopy
from hashlib import sha256
import json
import httpx
import geopandas as gpd
import numpy as np
import rasterio
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

import naip_batch_transport_adapter as adapter

import pytest
from shapely.geometry import box

from naip_batch_transport_adapter import check_arizona_batch_transport
from naip_export import draft_arizona_naip_batch, plan_grid
from naip_tile_probe import NaipProbeError
from naip_tile_probe_executor import MAX_BODY_BYTES_PER_TILE


@pytest.fixture
def transport_case(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    run_dir = root / "transport-check"
    run_dir.mkdir()
    plan = plan_grid(
        box(0, 0, 4, 1),
        pixel_size=1,
        service_max_width=1,
        service_max_height=1,
        bands=4,
        bytes_per_sample=1,
        max_requested_bytes=16,
    )
    review = draft_arizona_naip_batch(
        plan,
        boundary_filename="synthetic.geojson",
        boundary_sha256="a" * 64,
        reviewed_boundary_sha256="a" * 64,
        reviewed_grid={
            "output_crs": "EPSG:3857",
            "pixel_size_map_m": 1,
            "origin_west_north": [0, 1],
            "width_px": 4,
            "height_px": 1,
        },
        tile_ids=[f"r0_c{col}" for col in range(4)],
        max_requests=4,
        max_requested_bytes=16,
        proposed_run_dir=run_dir,
    )

    boundary = gpd.GeoSeries([box(0, 0, 4, 1)], crs="EPSG:3857")
    monkeypatch.setattr(
        adapter, "_load_boundary", lambda root, filename: (boundary, "a" * 64)
    )

    calls = []
    starts = []
    now = 0.0
    responses = {}

    def clock():
        return now

    def wait(seconds):
        nonlocal now
        now += seconds

    for request in review["draft"]["requests"]:
        responses[request["query"]["bbox"]] = request

    def make_body(col, *, valid=True):
        with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True), MemoryFile() as memory:
            with memory.open(
                driver="GTiff",
                width=1,
                height=1,
                count=4,
                dtype="uint8",
                crs="EPSG:3857",
                transform=from_origin(col, 1, 1, 1),
                photometric="MINISBLACK",
            ) as dst:
                dst.write(np.full((4, 1, 1), 17, dtype=np.uint8))
                dst.write_mask(np.array([[255 if valid else 0]], dtype=np.uint8))
            return memory.read()

    def fake_fetch(url, query, max_bytes):
        request = responses[query["bbox"]]
        tile_id = request["tile_id"]
        marker = root / f".{run_dir.name}.{tile_id}.attempt"
        assert marker.read_text(encoding="utf-8") == (
            f"{review['draft_sha256']} {tile_id}\n"
        )
        calls.append((url, dict(query), max_bytes))
        starts.append(clock())
        wait(0.5)
        return make_body(request["request_window"]["col_off"])

    return {
        "run_dir": run_dir,
        "test_root": root,
        "boundary_root": root,
        "reviewed_draft": review["draft"],
        "expected_draft_sha256": review["draft_sha256"],
        "fake_fetch": fake_fetch,
        "clock": clock,
        "wait": wait,
    }, calls, starts, make_body

def test_transport_receives_exact_reviewed_requests_in_order(transport_case):
    args, calls, starts, _ = transport_case
    requests = args["reviewed_draft"]["requests"]
    tile_ids = [request["tile_id"] for request in requests]
    expected = [
        (request["url"], deepcopy(request["query"]), MAX_BODY_BYTES_PER_TILE)
        for request in requests
    ]

    result = check_arizona_batch_transport(**args)

    assert calls == expected
    assert starts == [0.0, 2.0, 4.0, 6.0]
    assert result["written_tile_ids"] == tile_ids
    assert result["reused_tile_ids"] == []

    resumed = check_arizona_batch_transport(**args)
    assert resumed["reused_tile_ids"] == tile_ids
    assert resumed["written_tile_ids"] == []
    assert calls == expected

def test_transport_rejects_changed_boundary_before_any_call(
    transport_case, monkeypatch
):
    args, calls, _, _ = transport_case
    monkeypatch.setattr(
        adapter, "_load_boundary", lambda root, filename: (None, "b" * 64)
    )

    with pytest.raises(NaipProbeError, match="Boundary fingerprint"):
        check_arizona_batch_transport(**args)

    assert calls == []
    assert list(args["run_dir"].iterdir()) == []
    assert set(args["test_root"].iterdir()) == {args["run_dir"]}


def test_transport_stops_on_decoded_interior_nodata_and_blocks_restart(
    transport_case,
):
    args, calls, starts, make_body = transport_case
    requests = args["reviewed_draft"]["requests"]
    first, second, third, fourth = [request["tile_id"] for request in requests]
    second_bbox = requests[1]["query"]["bbox"]

    def fetch_with_gap(url, query, max_bytes):
        body = args["fake_fetch"](url, query, max_bytes)
        if query["bbox"] == second_bbox:
            return make_body(requests[1]["request_window"]["col_off"], valid=False)
        return body

    with pytest.raises(
        NaipProbeError, match=rf"{second}: 1 interior NoData pixels"
    ):
        check_arizona_batch_transport(**{**args, "fake_fetch": fetch_with_gap})

    assert [query["bbox"] for _, query, _ in calls] == [
        requests[0]["query"]["bbox"],
        second_bbox,
    ]
    assert starts == [0.0, 2.0]
    run_dir = args["run_dir"]
    root = args["test_root"]
    assert {path.name for path in run_dir.iterdir()} == {
        "plan.json",
        f"{first}.tif",
        f"{first}.complete.json",
    }
    assert (root / f".{run_dir.name}.{second}.attempt").is_file()
    for tile_id in (third, fourth):
        assert not (root / f".{run_dir.name}.{tile_id}.attempt").exists()

    def unexpected(*_):
        pytest.fail("An unresolved attempt must block every transport call.")

    with pytest.raises(NaipProbeError, match=rf"Unresolved .* attempt for {second}"):
        check_arizona_batch_transport(**{**args, "fake_fetch": unexpected})

@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("changed_query", "fingerprint"),
        ("changed_destination", "destination"),
        ("over_budget", "byte total"),
    ],
)
def test_transport_rejects_before_any_call(transport_case, case, message):
    args, calls, _, _ = transport_case
    args = dict(args)
    original_dir = args["run_dir"]

    if case == "changed_destination":
        args["run_dir"] = args["test_root"] / "other-valid-child"
        args["run_dir"].mkdir()
    else:
        draft = deepcopy(args["reviewed_draft"])
        args["reviewed_draft"] = draft

        if case == "changed_query":
            draft["requests"][0]["query"]["bbox"] = "0,0,9,9"
        else:
            draft["limits"]["max_requested_bytes"] = 15
            # Synthetic test only: reach the budget check, not the hash check.
            args["expected_draft_sha256"] = sha256(
                json.dumps(
                    draft, sort_keys=True, separators=(",", ":"), allow_nan=False
                ).encode("utf-8")
            ).hexdigest()

    def unexpected_fetch(*_):
        pytest.fail("A rejected draft reached transport.")

    with pytest.raises(NaipProbeError, match=message):
        check_arizona_batch_transport(**{**args, "fake_fetch": unexpected_fetch})

    assert calls == []
    assert set(args["test_root"].iterdir()) == {original_dir, args["run_dir"]}
    assert list(original_dir.iterdir()) == []
    assert list(args["run_dir"].iterdir()) == []

def _live_args(args):
    return {
        "run_dir": args["run_dir"],
        "scratch_root": args["test_root"],
        "boundary_root": args["boundary_root"],
        "reviewed_draft": args["reviewed_draft"],
        "expected_draft_sha256": args["expected_draft_sha256"],
        "min_start_interval_seconds": 3.0,  # Fake clock only; not a live rate.
        "clock": args["clock"],
        "wait": args["wait"],
    }


@pytest.mark.parametrize("failure", [None, "http", "interior_nodata"])
def test_live_pilot_uses_exact_requests_and_stops(
    transport_case, monkeypatch, failure
):
    args, _, _, make_body = transport_case
    live_args = _live_args(args)
    run_dir = args["run_dir"]
    run_dir.rmdir()  # Fixture created an empty directory for the offline path.
    requests = args["reviewed_draft"]["requests"]

    real_fetch = adapter.fetch_naip_probe_tile
    calls = []
    starts = []
    caps = []

    def respond(request):
        index = len(calls)
        assert index < len(requests), "Unexpected HTTP request"
        expected = requests[index]
        assert request.method == "GET"
        assert str(request.url.copy_with(query=None)) == expected["url"]
        assert sorted(request.url.params.multi_items()) == sorted(
            expected["query"].items()
        )
        assert request.headers["Accept-Encoding"] == "identity"

        tile_id = expected["tile_id"]
        marker = args["test_root"] / f".{run_dir.name}.{tile_id}.attempt"
        assert marker.read_text(encoding="utf-8") == (
            f"{args['expected_draft_sha256']} {tile_id}\n"
        )
        calls.append(tile_id)
        starts.append(args["clock"]())
        if index == 1 and failure == "http":
            return httpx.Response(503)
        body = make_body(
            expected["request_window"]["col_off"],
            valid=not (index == 1 and failure == "interior_nodata"),
        )
        return httpx.Response(
            200,
            stream=httpx.ByteStream(body),
        )

    def fetch(url, query, max_bytes):
        caps.append(max_bytes)
        return real_fetch(
            url, query, max_bytes, transport=httpx.MockTransport(respond)
        )

    monkeypatch.setattr(adapter, "fetch_naip_probe_tile", fetch)
    if failure is None:
        result = adapter._run_live_arizona_naip_pilot(**live_args)
        assert result["written_tile_ids"] == [r["tile_id"] for r in requests]
        assert result["reused_tile_ids"] == []
        assert starts == [0.0, 3.0, 6.0, 9.0]
    else:
        message = "HTTP 503" if failure == "http" else "interior NoData"
        with pytest.raises(NaipProbeError, match=message):
            adapter._run_live_arizona_naip_pilot(**live_args)
        assert calls == [r["tile_id"] for r in requests[:2]]
        assert starts == [0.0, 3.0]
        first, second = calls
        assert {p.name for p in run_dir.iterdir()} == {
            "plan.json", f"{first}.tif", f"{first}.complete.json",
        }
        assert (args["test_root"] / f".{run_dir.name}.{second}.attempt").is_file()
        for request in requests[2:]:
            tile_id = request["tile_id"]
            assert not (args["test_root"] / f".{run_dir.name}.{tile_id}.attempt").exists()

    assert caps == [24 * 1024**2] * len(calls)
    spec = json.loads((run_dir / "plan.json").read_bytes())["run_spec"]
    assert spec["execution_mode"] == "live_arizona_pilot_v1"
    assert spec["draft_sha256"] == args["expected_draft_sha256"]
    assert spec["destination"] == str(run_dir)
    assert spec["min_start_interval_seconds"] == 3.0
    assert spec["max_response_bytes_per_request"] == 24 * 1024**2

    before = len(calls)
    with pytest.raises(NaipProbeError, match="fresh run directory"):
        adapter._run_live_arizona_naip_pilot(**live_args)
    assert len(calls) == before


def test_live_pilot_rejects_completed_synthetic_run(transport_case, monkeypatch):
    args, _, _, _ = transport_case
    check_arizona_batch_transport(**args)
    plan_path = args["run_dir"] / "plan.json"
    original_plan = plan_path.read_bytes()
    assert json.loads(original_plan)["run_spec"]["execution_mode"] == "offline_simulation"

    def unexpected_fetch(*args, **kwargs):
        pytest.fail("A synthetic run must not reach live transport.")

    monkeypatch.setattr(adapter, "fetch_naip_probe_tile", unexpected_fetch)
    with pytest.raises(NaipProbeError, match="fresh run directory"):
        adapter._run_live_arizona_naip_pilot(**_live_args(args))
    assert plan_path.read_bytes() == original_plan


@pytest.mark.parametrize("interval", [0, -1, float("inf"), float("nan"), True])
def test_live_pilot_rejects_invalid_pacing_before_writes(
    transport_case, monkeypatch, interval
):
    args, _, _, _ = transport_case
    args["run_dir"].rmdir()
    live_args = _live_args(args)
    live_args["min_start_interval_seconds"] = interval

    def unexpected_fetch(*args, **kwargs):
        pytest.fail("Invalid pacing must not reach live transport.")

    monkeypatch.setattr(adapter, "fetch_naip_probe_tile", unexpected_fetch)
    with pytest.raises(NaipProbeError, match="Invalid live pilot pacing"):
        adapter._run_live_arizona_naip_pilot(**live_args)
    assert not list(args["test_root"].iterdir())