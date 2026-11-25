"""Contract tests for the read-only replay endpoint.

The endpoint exists so a reviewer can see how the published alert counts were
computed, so these tests pin the numbers against the committed experiment tables
rather than against whatever the ledger happens to produce. If the ledger and
`experiments/results/iem-alert-quality-profile/alert-quality.csv` ever disagree,
that is a defect, not a rebuild.
"""

import csv
import gzip
import hashlib
import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.config import ROOT, Settings
from backend.app.main import create_app
from backend.app.replay import LedgerUnavailable, load_dataset, quantile


REPLAY_DIR = ROOT / "data" / "replay"
PROFILE_DIR = ROOT / "experiments" / "results" / "iem-alert-quality-profile"

# (tasks, events_hit, verified_false, unverified) from the committed profile.
MICHIGAN_EXPECTED = {
    "baseline": (739, 27, 321, 391),
    "controller": (955, 36, 407, 512),
    "matched": (954, 35),
    "events": 469,
    "issuances": 201489,
}

needs_ledger = pytest.mark.skipif(
    not (REPLAY_DIR / "ledger-mi.csv.gz").exists(),
    reason="replay ledger not distributed with this checkout",
)


@pytest.fixture
def replay_client(tmp_path):
    with TestClient(create_app(Settings(db_path=tmp_path / "replay.sqlite3"))) as instance:
        yield instance


def _profile_rows():
    with (PROFILE_DIR / "alert-quality.csv").open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


@needs_ledger
def test_michigan_matches_committed_profile(replay_client):
    response = replay_client.get("/api/replay/ice-warning?dataset=mi")
    assert response.status_code == 200
    body = response.json()

    baseline = body["baseline"]["metrics"]
    controller = body["controller"]["metrics"]
    matched = body["matched_workload_static"]
    assert (baseline["tasks"], baseline["events_hit"], baseline["verified_false_tasks"],
            baseline["unverified_tasks"]) == MICHIGAN_EXPECTED["baseline"]
    assert (controller["tasks"], controller["events_hit"],
            controller["verified_false_tasks"],
            controller["unverified_tasks"]) == MICHIGAN_EXPECTED["controller"]
    assert (matched["tasks"], matched["events_hit"]) == MICHIGAN_EXPECTED["matched"]
    assert body["source"]["events"] == MICHIGAN_EXPECTED["events"]
    assert body["source"]["issuances"] == MICHIGAN_EXPECTED["issuances"]


@needs_ledger
def test_michigan_matches_alert_quality_csv(replay_client):
    """Cross-check every shared cell against the P0-B profile, not just the headline."""
    rows = {(row["split"], row["model"], row["policy"]): row
            for row in _profile_rows()}
    expected_baseline = rows[("held_out_michigan", "local_thermal", "prior_calibration")]
    expected_controller = rows[("held_out_michigan", "local_thermal", "alert_rate_aci")]

    body = replay_client.get("/api/replay/ice-warning?dataset=mi").json()
    for key, expected in (("baseline", expected_baseline),
                          ("controller", expected_controller)):
        metrics = body[key]["metrics"]
        assert metrics["tasks"] == int(expected["tasks"])
        assert metrics["events_hit"] == int(expected["events_hit"])
        assert metrics["verified_false_tasks"] == int(expected["verified_false_tasks"])
        assert metrics["unverified_tasks"] == int(expected["unverified_tasks"])
        assert metrics["task_precision"] == pytest.approx(
            float(expected["task_precision"]), rel=1e-9)
        assert metrics["detection_rate"] == pytest.approx(
            float(expected["detection_rate"]), rel=1e-9)
        assert metrics["lead_minutes"]["p50"] == pytest.approx(
            float(expected["lead_p50_minutes"]), rel=1e-9)
        assert metrics["lead_minutes"]["p90"] == pytest.approx(
            float(expected["lead_p90_minutes"]), rel=1e-9)


@needs_ledger
def test_indiana_shape_is_complete_with_nulls(replay_client):
    """`dataset=in` has no committed controller; the keys must exist and be null."""
    response = replay_client.get("/api/replay/ice-warning?dataset=in")
    assert response.status_code == 200
    body = response.json()

    assert body["dataset"] == "in"
    assert body["simulated"] is True
    assert body["data_mode"] == "offline_replay"
    assert body["source"]["events"] == 14
    assert body["baseline"]["metrics"]["tasks"] == 5
    assert body["baseline"]["metrics"]["events_hit"] == 0
    # Present but explicitly null, so the frontend never has to guess.
    assert "controller" in body and body["controller"] is None
    assert "matched_workload_static" in body and body["matched_workload_static"] is None
    assert body["baseline"]["metrics"]["lead_minutes"] is None
    assert body["disclaimer"]["must_show_in_ui"] is True


@needs_ledger
def test_unknown_dataset_is_rejected(replay_client):
    response = replay_client.get("/api/replay/ice-warning?dataset=zz")
    assert response.status_code == 400
    assert "mi" in response.json()["detail"]


@needs_ledger
def test_default_dataset_is_michigan(replay_client):
    body = replay_client.get("/api/replay/ice-warning").json()
    assert body["dataset"] == "mi"


@needs_ledger
def test_response_is_cacheable_and_declares_boundaries(replay_client):
    response = replay_client.get("/api/replay/ice-warning?dataset=mi")
    assert "max-age" in response.headers.get("cache-control", "")
    body = response.json()
    assert body["simulated"] is True
    assert body["data_mode"] == "offline_replay"
    assert "非中国公路实测" in body["disclaimer"]["zh"]
    assert body["ledger_sha256"] == json.loads(
        (REPLAY_DIR / "manifest.json").read_text(encoding="utf-8")
    )["datasets"]["mi"]["sha256"]


@needs_ledger
def test_policy_parameters_are_exposed_for_answering_how(replay_client):
    """The endpoint has to explain the computation, not just report it."""
    body = replay_client.get("/api/replay/ice-warning?dataset=mi").json()
    controller = body["controller"]
    assert controller["parameters"]["gamma"] == pytest.approx(0.01)
    assert controller["parameters"]["cooldown_minutes"] == 30
    assert "target_alert_rate" in controller["parameters"]
    assert "theta" in controller["rule"]
    assert body["baseline"]["parameters"]["cooldown_minutes"] == 30


def _write_ledger(path, rows):
    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["station", "issued_at", "score", "theta", "ice", "first_ice_at"])
        writer.writerows(rows)


@pytest.fixture
def isolated_replay_dir(tmp_path):
    """A private copy of the replay directory the app will read."""
    target = tmp_path / "replay"
    target.mkdir()
    shutil.copy(REPLAY_DIR / "ledger-in.csv.gz", target / "ledger-in.csv.gz")
    shutil.copy(REPLAY_DIR / "ledger-mi.csv.gz", target / "ledger-mi.csv.gz")
    manifest = json.loads((REPLAY_DIR / "manifest.json").read_text(encoding="utf-8"))
    (target / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    settings = Settings(db_path=tmp_path / "isolated.sqlite3", replay_dir=target)
    with TestClient(create_app(settings)) as instance:
        yield target, instance


@needs_ledger
def test_tampered_ledger_returns_503(isolated_replay_dir):
    """A ledger that does not match its manifest hash must not be served."""
    target, client = isolated_replay_dir
    _write_ledger(target / "ledger-mi.csv.gz",
                  [["MC001", "2026-02-15T00:00:05", "0.010000", "", "0", ""]])
    response = client.get("/api/replay/ice-warning?dataset=mi")
    assert response.status_code == 503
    assert "校验失败" in response.json()["detail"]


@needs_ledger
def test_missing_ledger_returns_503(isolated_replay_dir):
    target, client = isolated_replay_dir
    (target / "ledger-mi.csv.gz").unlink()
    response = client.get("/api/replay/ice-warning?dataset=mi")
    assert response.status_code == 503
    assert "缺失" in response.json()["detail"]


def test_missing_manifest_raises(tmp_path):
    with pytest.raises(LedgerUnavailable):
        load_dataset(tmp_path, "mi")


@needs_ledger
def test_manifest_covers_both_datasets():
    manifest = json.loads((REPLAY_DIR / "manifest.json").read_text(encoding="utf-8"))
    for key in ("mi", "in"):
        entry = manifest["datasets"][key]
        digest = hashlib.sha256((REPLAY_DIR / entry["file"]).read_bytes()).hexdigest()
        assert digest == entry["sha256"], f"{key} ledger hash drifted from manifest"
        assert entry["file"].endswith(".csv.gz")


@needs_ledger
def test_manifest_records_the_published_replay_check():
    manifest = json.loads((REPLAY_DIR / "manifest.json").read_text(encoding="utf-8"))
    check = manifest["datasets"]["mi"]["replay_check"]
    assert check["prior_calibration"] == list(MICHIGAN_EXPECTED["baseline"])
    assert check["alert_rate_aci"] == list(MICHIGAN_EXPECTED["controller"])


def test_quantile_matches_pandas_linear_interpolation():
    # pandas' default quantile interpolates linearly between order statistics.
    values = [0.0, 10.0, 20.0, 30.0]
    assert quantile(values, 0.5) == pytest.approx(15.0)
    assert quantile(values, 0.0) == pytest.approx(0.0)
    assert quantile(values, 1.0) == pytest.approx(30.0)
    assert quantile([], 0.5) is None