import os
import tempfile

import pytest

# Point the app at a throwaway SQLite file before any app module is imported.
_tmpdir = tempfile.mkdtemp(prefix="micdesk-test-")
os.environ["MIC_DB_PATH"] = os.path.join(_tmpdir, "test.db")
os.environ["SEED_SAMPLE"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app.database import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture
def client():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    db = SessionLocal()
    from app.database import Meta

    db.add(Meta(id=1, state_version=1))
    db.commit()
    db.close()
    with TestClient(app) as c:
        yield c
