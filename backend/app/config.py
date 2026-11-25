import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    db_path: Path
    invoke_url: str = ""
    api_key: str = ""
    workflow_version: str = ""
    model_id: str = ""
    timeout_seconds: float = 30
    # Where the read-only replay ledger lives. Overridable so tests can point the
    # endpoint at a scratch copy without moving the rest of the data directory.
    replay_dir: Path = ROOT / "data" / "replay"

    @property
    def cloud_configured(self) -> bool:
        return bool(self.invoke_url and self.api_key and self.workflow_version and self.model_id)


def load_settings() -> Settings:
    load_dotenv(ROOT / ".env", override=False)
    db_path = Path(os.getenv("ROAD_ICE_DB", "runtime/road-ice.sqlite3"))
    return Settings(
        db_path=db_path if db_path.is_absolute() else ROOT / db_path,
        invoke_url=os.getenv("AGENTARTS_INVOKE_URL", "").strip(),
        api_key=os.getenv("AGENTARTS_API_KEY", "").strip(),
        workflow_version=os.getenv("AGENTARTS_WORKFLOW_VERSION", "").strip(),
        model_id=os.getenv("AGENTARTS_MODEL_ID", "").strip(),
        timeout_seconds=max(1, float(os.getenv("AGENTARTS_TIMEOUT_SECONDS", "30"))),
    )
