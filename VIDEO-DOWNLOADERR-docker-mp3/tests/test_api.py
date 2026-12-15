import os

os.environ["API_KEYS"] = "test-key-1,test-key-2"

from types import SimpleNamespace

from fastapi.testclient import TestClient

import main
from download_manager import STORAGE_DIR, create_job, issue_download_token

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
        token, expires_at = issue_download_token(job["job_id"], file_path)
        response = client.get(f"/api/jobs/{job['job_id']}", headers=AUTH)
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


def test_public_routes_reject_missing_or_invalid_access():
    assert client.post("/api/analyze", json={"url": "https://example.com/v"}).status_code == 401
    assert client.post(
        "/api/analyze", json={"url": "https://example.com/v"},
        headers={"Authorization": "Bearer not-a-real-token"},
    ).status_code == 401
    assert client.post("/api/download", json={"url": "https://example.com/v"}).status_code == 401
    assert client.get("/api/jobs/anything").status_code == 401


def test_owner_private_key_works_without_turnstile(monkeypatch):
    monkeypatch.setattr(main, "TURNSTILE_SECRET_KEY", "")
    response = client.post(
        "/api/analyze", json={"url": "ftp://example.com/video"}, headers=AUTH
    )
    # 400 means auth succeeded and URL validation ran.
    assert response.status_code == 400


def test_wrong_owner_key_is_rejected():
    response = client.post(
        "/api/analyze", json={"url": "https://example.com/v"},
        headers={"X-API-Key": "wrong"},
    )
    assert response.status_code == 401


def test_second_owner_key_works():
    response = client.post(
        "/api/analyze", json={"url": "ftp://example.com/video"},
        headers={"X-API-Key": "test-key-2"},
    )
    assert response.status_code == 400


def test_turnstile_exchange_issues_bearer_access(monkeypatch):
    main._access_tokens.clear()
    monkeypatch.setattr(main, "TURNSTILE_SECRET_KEY", "test-secret")
    monkeypatch.setattr(main, "TURNSTILE_HOSTNAME", "devawebvid.blogspot.com")

    def fake_post(url, data, timeout):
        assert url == "https://challenges.cloudflare.com/turnstile/v0/siteverify"
        assert data == {"secret": "test-secret", "response": "one-use-captcha-token"}
        return SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"success": True, "hostname": "devawebvid.blogspot.com"},
        )

    monkeypatch.setattr(main.requests, "post", fake_post)
    verify = client.post("/api/access/verify", json={"token": "one-use-captcha-token"})
    assert verify.status_code == 200
    access = verify.json()
    assert access["expires_in"] == main.ACCESS_TOKEN_TTL_SECONDS
    assert access["access_token"]

    response = client.post(
        "/api/analyze", json={"url": "ftp://example.com/video"},
        headers={"Authorization": "Bearer " + access["access_token"]},
    )
    assert response.status_code == 400


def test_turnstile_rejects_wrong_hostname(monkeypatch):
    monkeypatch.setattr(main, "TURNSTILE_SECRET_KEY", "test-secret")
    monkeypatch.setattr(main, "TURNSTILE_HOSTNAME", "devawebvid.blogspot.com")
    monkeypatch.setattr(
        main.requests, "post",
        lambda *a, **k: SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"success": True, "hostname": "evil.example"},
        ),
    )
    response = client.post("/api/access/verify", json={"token": "captcha-token"})
    assert response.status_code == 403


def test_turnstile_rejects_failed_challenge(monkeypatch):
    monkeypatch.setattr(main, "TURNSTILE_SECRET_KEY", "test-secret")
    monkeypatch.setattr(
        main.requests, "post",
        lambda *a, **k: SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"success": False},
        ),
    )
    response = client.post("/api/access/verify", json={"token": "bad-token"})
    assert response.status_code == 403


def test_no_per_minute_api_quota_is_applied():
    # Repeated valid owner-key requests must not produce a 429 quota response.
    statuses = [
        client.post(
            "/api/analyze", json={"url": "ftp://example.com/video"}, headers=AUTH
        ).status_code
        for _ in range(30)
    ]
    assert statuses == [400] * 30


def test_docs_hidden_by_default():
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_cors_blocks_unlisted_origin():
    response = client.options(
        "/api/analyze",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert "access-control-allow-origin" not in response.headers
