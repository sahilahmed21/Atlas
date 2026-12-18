"""Gateway hardening: body cap, model listing, RPM headers, admin metrics, prefix bound."""

from pathlib import Path

from fastapi.testclient import TestClient

MODEL = "Qwen/Qwen2.5-0.5B-Instruct"


class FakeWorker:
    async def chat_completions(self, payload, stats):
        stats.update(
            request_id="chatcmpl-up",
            ttft_ms=1.0,
            completion_ms=2.0,
            status="ok",
            tokens_per_s=None,
        )
        return {
            "id": "chatcmpl-up",
            "object": "chat.completion",
            "choices": [{"message": {"role": "assistant", "content": "hi"}}],
        }

    async def stream_chat_completions(self, payload, stats):
        yield 'data: {"id":"x","choices":[]}\n\n'
        yield "data: [DONE]\n\n"


def _tenant_yaml(admin: bool = False, rpm: int = 60) -> str:
    return (
        "tenants:\n"
        "  - id: demo\n"
        "    api_key: sk-atlas-demo-key\n"
        f"    rpm_limit: {rpm}\n"
        f"    admin: {str(admin).lower()}\n"
        "    allowed_models:\n"
        f"      - {MODEL}\n"
    )


def _client(
    tmp_path: Path,
    *,
    admin: bool = False,
    rpm: int = 60,
    prefix_owners: dict[str, str] | None = None,
    max_body_bytes: int = 1024 * 1024,
) -> TestClient:
    from app import create_app

    tenants = tmp_path / "tenants.yaml"
    tenants.write_text(_tenant_yaml(admin=admin, rpm=rpm), encoding="utf-8")
    workers = tmp_path / "workers.yaml"
    workers.write_text(
        "workers:\n"
        "  - id: worker-a\n"
        f"    model: {MODEL}\n"
        "    base_url: http://fake/v1\n",
        encoding="utf-8",
    )
    return TestClient(
        create_app(
            tenants_path=tenants,
            workers_path=workers,
            worker_client_factory=lambda _url: FakeWorker(),
            prefix_owners=prefix_owners,
            max_body_bytes=max_body_bytes,
        )
    )


AUTH = {"Authorization": "Bearer sk-atlas-demo-key"}
BODY = {"model": MODEL, "messages": [{"role": "user", "content": "hi"}]}


def test_body_over_cap_is_413(tmp_path: Path):
    client = _client(tmp_path, max_body_bytes=64)
    body = {**BODY, "messages": [{"role": "user", "content": "x" * 256}]}

    res = client.post("/v1/chat/completions", headers=AUTH, json=body)

    assert res.status_code == 413
    assert res.json()["error"]["type"] == "request_too_large"


def test_models_lists_only_tenant_allowed_models(tmp_path: Path):
    res = _client(tmp_path).get("/v1/models", headers=AUTH)

    assert res.status_code == 200
    assert [m["id"] for m in res.json()["data"]] == [MODEL]
    assert res.json()["data"][0]["object"] == "model"


def test_models_requires_auth(tmp_path: Path):
    assert _client(tmp_path).get("/v1/models").status_code == 401


def test_rate_limit_response_has_retry_and_limit_headers(tmp_path: Path):
    client = _client(tmp_path, rpm=1)
    assert client.post("/v1/chat/completions", headers=AUTH, json=BODY).status_code == 200

    res = client.post("/v1/chat/completions", headers=AUTH, json=BODY)

    assert res.status_code == 429
    assert int(res.headers["retry-after"]) >= 1
    assert res.headers["x-ratelimit-limit"] == "1"
    assert res.headers["x-ratelimit-remaining"] == "0"


def test_metrics_requires_admin_scope(tmp_path: Path):
    res = _client(tmp_path, admin=False).get("/metrics", headers=AUTH)

    assert res.status_code == 403
    assert res.json()["error"]["type"] == "permission_error"


def test_prefix_owner_map_is_bounded(tmp_path: Path):
    import app as gateway_app

    owners = {f"k{i}": "worker-a" for i in range(gateway_app.MAX_PREFIX_OWNERS + 10)}
    client = _client(tmp_path, prefix_owners=owners)

    assert client.post("/v1/chat/completions", headers=AUTH, json=BODY).status_code == 200
    assert len(client.app.state.prefix_owners) <= gateway_app.MAX_PREFIX_OWNERS
