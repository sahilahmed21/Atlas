"""Phase 5: gateway maintains prefix_owners + in-flight loads (AC-003–005)."""

from pathlib import Path

from fastapi.testclient import TestClient

MODEL = "Qwen/Qwen2.5-0.5B-Instruct"
SYSTEM = "You are a helpful Atlas assistant."


def _tenants_yaml(path: Path) -> Path:
    path.write_text(
        "tenants:\n"
        "  - id: demo\n"
        "    api_key: sk-atlas-demo-key\n"
        "    rpm_limit: 600\n"
        "    allowed_models:\n"
        f"      - {MODEL}\n",
        encoding="utf-8",
    )
    return path


def _workers_yaml(path: Path) -> Path:
    path.write_text(
        "workers:\n"
        "  - id: worker-a\n"
        f"    model: {MODEL}\n"
        "    base_url: http://fake-worker/v1\n"
        "  - id: worker-b\n"
        f"    model: {MODEL}\n"
        "    base_url: http://fake-worker-b/v1\n",
        encoding="utf-8",
    )
    return path


class FakeWorkerClient:
    def __init__(self):
        self.calls: list[dict] = []

    async def chat_completions(self, payload: dict, stats: dict) -> dict:
        self.calls.append(payload)
        stats.update(
            request_id="chatcmpl-fake", ttft_ms=None, completion_ms=1.0,
            status="ok", tokens_per_s=None,
        )
        return {
            "id": "chatcmpl-fake",
            "object": "chat.completion",
            "model": payload.get("model", MODEL),
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "ok"},
                    "finish_reason": "stop",
                }
            ],
        }

    async def stream_chat_completions(self, payload: dict, stats: dict):
        self.calls.append(payload)
        yield (
            'data: {"id":"chatcmpl-fake","object":"chat.completion.chunk",'
            '"choices":[{"index":0,"delta":{"content":"ok"},'
            '"finish_reason":"stop"}]}\n\n'
        )
        yield "data: [DONE]\n\n"
        stats.update(
            request_id="chatcmpl-fake", ttft_ms=1.0, completion_ms=2.0,
            status="ok", tokens_per_s=None,
        )


def _app(
    tmp_path: Path,
    strategy: str,
    fake: FakeWorkerClient | None = None,
    *,
    load_margin: int = 0,
):
    from app import create_app

    fake = fake or FakeWorkerClient()
    app = create_app(
        tenants_path=_tenants_yaml(tmp_path / "tenants.yaml"),
        workers_path=_workers_yaml(tmp_path / "workers.yaml"),
        strategy=strategy,
        worker_client_factory=lambda _url: fake,
        load_margin=load_margin,
    )
    return app, fake


def _chat(client: TestClient, user: str, *, stream: bool = False):
    return client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer sk-atlas-demo-key"},
        json={
            "model": MODEL,
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": user},
            ],
            "stream": stream,
        },
    )


def test_prefix_aware_owner_writeback_and_hit(tmp_path: Path):
    app, _fake = _app(tmp_path, "prefix_aware")
    client = TestClient(app)

    r1 = _chat(client, "question about cats")
    r2 = _chat(client, "question about dogs")

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.headers["x-atlas-cache-signal"] == "miss"
    assert r2.headers["x-atlas-cache-signal"] == "hit"
    assert r1.headers["x-atlas-worker-id"] == r2.headers["x-atlas-worker-id"]
    assert app.state.prefix_owners, "owner map must be claimed after miss"


def test_load_gate_ignores_requests_that_already_finished(tmp_path: Path):
    """The gate's load is in-flight requests only, so sequential traffic stays sticky."""
    app, _fake = _app(tmp_path, "prefix_aware", load_margin=1)
    client = TestClient(app)

    signals = [_chat(client, f"q{i}").headers["x-atlas-cache-signal"] for i in range(4)]

    assert signals == ["miss", "hit", "hit", "hit"]


def test_load_gate_breaks_sticky_while_owner_has_a_request_in_flight(tmp_path: Path):
    app, _fake = _app(tmp_path, "prefix_aware", load_margin=1)
    client = TestClient(app)
    owner = _chat(client, "q1").headers["x-atlas-worker-id"]
    app.state.loads[owner] = 1  # one request still running on the owner

    res = _chat(client, "q2")

    assert res.headers["x-atlas-cache-signal"] == "hit_broken"
    assert res.headers["x-atlas-worker-id"] != owner
    reason = res.headers["x-atlas-route-reason"].lower()
    assert "gate" in reason and "sticky break" in reason


def test_create_app_keeps_the_callers_empty_loads_dict(tmp_path: Path):
    from app import create_app

    loads: dict[str, int] = {}
    app = create_app(
        tenants_path=_tenants_yaml(tmp_path / "tenants.yaml"),
        workers_path=_workers_yaml(tmp_path / "workers.yaml"),
        worker_client_factory=lambda _url: FakeWorkerClient(),
        loads=loads,
    )

    assert app.state.loads is loads


def test_loads_return_to_zero_after_non_stream(tmp_path: Path):
    app, _fake = _app(tmp_path, "least_load")
    client = TestClient(app)

    res = _chat(client, "hello")
    assert res.status_code == 200
    assert all(v == 0 for v in app.state.loads.values()) or app.state.loads == {}


def test_stream_path_decrements_load(tmp_path: Path):
    app, _fake = _app(tmp_path, "least_load")
    client = TestClient(app)

    with client.stream(
        "POST",
        "/v1/chat/completions",
        headers={"Authorization": "Bearer sk-atlas-demo-key"},
        json={
            "model": MODEL,
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": "stream me"},
            ],
            "stream": True,
        },
    ) as res:
        assert res.status_code == 200
        _ = "".join(res.iter_text())

    assert all(v == 0 for v in app.state.loads.values()) or app.state.loads == {}


def test_in_flight_load_visible_during_slow_upstream(tmp_path: Path):
    """While upstream runs, loads[worker] >= 1 so least_load can see pressure."""
    from app import create_app

    seen: dict[str, int] = {}

    class SlowFake:
        async def chat_completions(self, payload: dict, stats: dict) -> dict:
            # Capture loads mid-request via closure on app — set after create
            seen.update(dict(app.state.loads))
            stats.update(
                request_id="chatcmpl-slow", ttft_ms=None, completion_ms=1.0,
                status="ok", tokens_per_s=None,
            )
            return {
                "id": "chatcmpl-slow",
                "object": "chat.completion",
                "model": MODEL,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
            }

    app = create_app(
        tenants_path=_tenants_yaml(tmp_path / "tenants.yaml"),
        workers_path=_workers_yaml(tmp_path / "workers.yaml"),
        strategy="least_load",
        worker_client_factory=lambda _url: SlowFake(),
    )
    client = TestClient(app)
    res = _chat(client, "probe")
    assert res.status_code == 200
    assert any(v >= 1 for v in seen.values()), f"expected in-flight load, got {seen}"
    assert all(v == 0 for v in app.state.loads.values()) or app.state.loads == {}
