from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.main import create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Settings(db_path=tmp_path / "demo.sqlite3"))) as instance:
        yield instance


def make_payload(temperature=1.0, wet=True, age=0, timestamp="2026-01-15T22:00:00Z"):
    stamp = datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()
    return {
        "roads": [{"road_id": "R01"}],
        "as_of": timestamp,
        "as_of_s": stamp,
        "observations": [{
            "id": "observation-1", "road_id": "R01", "observed_at": timestamp,
            "observed_at_s": stamp - age, "surface_temperature_c": temperature,
            "surface_wet": wet, "source_kind": "fixed", "source_label": "模拟测试来源", "simulated": True,
        }],
    }
