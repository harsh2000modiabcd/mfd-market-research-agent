"""Smoke tests for the dashboard API (read endpoints + validation), using the sandbox data dir."""
import os

import pytest

os.environ.setdefault("MFD_DATA_DIR", os.path.join(os.getenv("LOCALAPPDATA", "."), "mfd_agent", "test"))
os.environ["MFD_DEMO"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from mfd_agent.web.server import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_index_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "Run Live Market Scan" in r.text
    assert client.get("/static/app.js").status_code == 200


@pytest.mark.parametrize("path", ["/api/status", "/api/rag-status", "/api/radar?hours=72", "/api/content/latest", "/api/jobs"])
def test_read_endpoints(client, path):
    r = client.get(path)
    assert r.status_code == 200, r.text


def test_status_never_exposes_key_values(client):
    cfg = client.get("/api/status").json()["config"]
    assert cfg["mode"] == "demo"
    assert all(set(k) == {"name", "purpose", "set"} for k in cfg["keys"])


def test_ingest_validation(client):
    assert client.post("/api/ingest", json={}).status_code == 400
    assert client.post("/api/ingest", json={"text": "too short"}).status_code == 400


def test_unknown_asset(client):
    assert client.get("/api/content/nope/download").status_code == 404
    assert client.post("/api/content/nope/decision", json={"decision": "approve", "by": "QA"}).status_code == 404
