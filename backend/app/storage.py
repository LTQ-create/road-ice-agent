import json
import sqlite3
from contextlib import closing
from pathlib import Path


class Store:
    def __init__(self, path: Path):
        self.path = path

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, state TEXT NOT NULL)")
            db.commit()

    def get(self, run_id: str):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT state FROM runs WHERE id = ?", (run_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def save(self, state: dict):
        # One JSON snapshot is the transaction boundary: observations, assessment,
        # history and events cannot refer to different committed evaluations.
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                "INSERT INTO runs(id, state) VALUES (?, ?) "
                "ON CONFLICT(id) DO UPDATE SET state = excluded.state",
                (state["run_id"], json.dumps(state, ensure_ascii=False, allow_nan=False)),
            )
            db.commit()
