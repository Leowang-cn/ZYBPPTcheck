"""Serve built frontend files while preserving the API namespace."""

from importlib import import_module

from fastapi.testclient import TestClient


def test_frontend_assets_and_api_priority(monkeypatch, tmp_path):
    main = import_module("backend.main")
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text(
        '<html><script src="/assets/app.js"></script></html>',
        encoding="utf-8",
    )
    (assets / "app.js").write_text("window.loaded = true;", encoding="utf-8")
    monkeypatch.setattr(main, "FRONTEND_DIST", dist)
    client = TestClient(main.create_app())
    home = client.get("/")
    assert home.status_code == 200
    assert "text/html" in home.headers["content-type"]
    assert "/assets/app.js" in home.text
    assert client.get("/assets/app.js").text == "window.loaded = true;"
    assert client.get("/jobs/example").text == home.text
    assert client.get("/api/missing").status_code == 404
    assert client.get("/api/missing").json() == {"detail": "资源不存在"}
    assert client.get("/assets/missing.js").status_code == 404
    # A known API route still wins over the SPA, even without app startup.
    assert client.get("/api/jobs?limit=0").status_code == 400


def test_missing_build_has_clear_status_and_preserves_api(
    monkeypatch, tmp_path
):
    main = import_module("backend.main")
    monkeypatch.setattr(main, "FRONTEND_DIST", tmp_path / "not-built")
    client = TestClient(main.create_app())
    assert client.get("/").status_code == 503
    assert client.get("/").json() == {"detail": "前端尚未构建"}
    assert client.get("/api/unknown").status_code == 404
