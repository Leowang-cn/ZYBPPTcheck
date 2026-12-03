from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app


def test_builtin_prompt_crud_health_and_safe_model_config(tmp_path) -> None:
    settings = Settings.from_env(
        {
            "DATA_DIR": str(tmp_path / "data"),
            "DATABASE_URL": f"sqlite:///{tmp_path / 'data' / 'app.sqlite'}",
            "STORAGE_PROVIDER": "local",
            "LLM_API_KEY": "provider-secret-marker",
            "LLM_MODELS": (
                '[{"name":"test-model","role":"review",'
                '"api_key":"model-secret-marker"}]'
            ),
        },
        tmp_path / "missing.env",
    )
    with TestClient(create_app(settings)) as client:
        templates = client.get("/api/prompt-templates").json()["items"]
        assert {item["name"] for item in templates} == {
            "通用审校",
            "学科知识审核",
            "题目与答案一致性",
            "全面审核",
        }
        builtin_id = next(
            item["id"] for item in templates if item["is_builtin"]
        )
        assert (
            client.delete(f"/api/prompt-templates/{builtin_id}").status_code
            == 409
        )

        created = client.post(
            "/api/prompt-templates",
            json={"name": "自定义模板", "content": "自定义审核要求"},
        )
        assert created.status_code == 200
        template_id = created.json()["id"]
        updated = client.put(
            f"/api/prompt-templates/{template_id}",
            json={"content": "更新后的要求"},
        )
        assert updated.json()["content"] == "更新后的要求"
        assert (
            client.delete(f"/api/prompt-templates/{template_id}").status_code
            == 200
        )

        model_response = client.get("/api/config/models")
        assert model_response.json() == {
            "max_upload_mb": 200,
            "default_ocr_model": "fake-ocr",
            "default_review_model": "fake-review",
            "second_review_model": "qwen3.7-max",
            "second_review_enabled": True,
            "models": [
                {"name": "test-model", "role": "review"},
            ],
        }
        assert "provider-secret-marker" not in model_response.text
        assert "model-secret-marker" not in model_response.text

        health = client.get("/api/health").json()
        assert health["db"] is True
        assert health["redis"] is False
        assert health["storage"] == "local"
