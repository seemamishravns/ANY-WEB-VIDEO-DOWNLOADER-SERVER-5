
import os
from pathlib import Path

os.environ["API_KEYS"] = "test-key-1,test-key-2"
os.environ["RATE_LIMIT_PER_MIN"] = "1000"

import pytest
from fastapi.testclient import TestClient

import main
from download_manager import (
    STORAGE_DIR,
    create_job,
    issue_download_token,
)


client = TestClient(main.app)
AUTH = {"X-API-Key": "test-key-1"}


def test_health_endpoint():
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_download_status_unknown_job():
    response = client.get("/api/jobs/unknown-job-id", headers=AUTH)

    assert response.status_code == 404


def test_download_file_rejects_unknown_token():
    response = client.get("/api/files/invalid-token")

    assert response.status_code == 404


def test_completed_job_returns_temporary_link():
    job = create_job()
    file_path = STORAGE_DIR / f"{job['job_id']}.mp4"
    file_path.write_bytes(b"test video content")

    try:
        token, expires_at = issue_download_token(
            job["job_id"],
            file_path,
        )

        response = client.get(
            f"/api/jobs/{job['job_id']}", headers=AUTH
        )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "completed"
        assert data["download_url"] == f"/api/files/{token}"
        assert data["expires_at"] == expires_at

        file_response = client.get(f"/api/files/{token}")
        assert file_response.status_code == 200
        assert file_response.content == b"test video content"

    finally:
        file_path.unlink(missing_ok=True)


# ---- access control -------------------------------------------------------

def test_analyze_without_key_is_rejected():
    r = client.post("/api/analyze", json={"url": "https://example.com/v"})
    assert r.status_code == 401


def test_analyze_with_wrong_key_is_rejected():
    r = client.post(
        "/api/analyze", json={"url": "https://example.com/v"},
        headers={"X-API-Key": "wrong"},
    )
    assert r.status_code == 401


def test_download_without_key_is_rejected():
    r = client.post("/api/download", json={"url": "https://example.com/v"})
    assert r.status_code == 401


def test_job_status_without_key_is_rejected():
    assert client.get("/api/jobs/anything").status_code == 401


def test_valid_key_passes_auth_layer():
    # Bad URL scheme -> reaches validation (400), proving auth passed.
    r = client.post(
        "/api/analyze", json={"url": "ftp://example.com/video"}, headers=AUTH
    )
    assert r.status_code == 400


def test_second_key_also_works():
    r = client.post(
        "/api/analyze", json={"url": "ftp://example.com/video"},
        headers={"X-API-Key": "test-key-2"},
    )
    assert r.status_code == 400


def test_fails_closed_when_no_keys_configured(monkeypatch):
    monkeypatch.setenv("API_KEYS", "")
    r = client.post(
        "/api/analyze", json={"url": "https://example.com/v"}, headers=AUTH
    )
    assert r.status_code == 503


def test_rate_limit_returns_429(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_PER_MIN", "2")
    main._rate_hits.clear()
    hdr = {"X-API-Key": "test-key-2"}
    codes = [
        client.post("/api/analyze", json={"url": "ftp://x.example/v"}, headers=hdr).status_code
        for _ in range(3)
    ]
    assert codes == [400, 400, 429]
    main._rate_hits.clear()


def test_docs_hidden_by_default():
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_cors_blocks_unlisted_origin():
    r = client.options(
        "/api/analyze",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert "access-control-allow-origin" not in r.headers
