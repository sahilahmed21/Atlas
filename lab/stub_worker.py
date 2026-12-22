"""Stub vLLM replica for runner tests: constant latency, a block prefix cache, fake /metrics.

It measures nothing about routing; bundles made with it are always exploratory.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections import OrderedDict
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, StreamingResponse

BLOCK_SIZE = 16


def create_app(model: str, kv_blocks: int, version: str, ttft_ms: float,
               scripted=None) -> FastAPI:
    app = FastAPI()
    cache: OrderedDict[int, None] = OrderedDict()
    counters = {"queries": 0, "hits": 0}

    def admit(messages: list[dict]) -> tuple[int, int]:
        tokens = " ".join(f"{m['role']} {m['content']}" for m in messages).split()
        cached, miss = 0, False
        # As in vLLM, the last token is always computed, so a full hit is never total.
        for end in range(BLOCK_SIZE, len(tokens), BLOCK_SIZE):
            key = hash(tuple(tokens[:end]))
            if not miss and key in cache:
                cached = end
            else:
                miss = True
            cache[key] = None
            cache.move_to_end(key)
        while len(cache) > kv_blocks:
            cache.popitem(last=False)
        counters["queries"] += len(tokens)
        counters["hits"] += cached
        return len(tokens), cached

    @app.get("/health")
    def health():
        return {}

    @app.get("/version")
    def get_version():
        return {"version": version}

    @app.get("/metrics")
    def metrics():
        return PlainTextResponse(
            f'vllm:cache_config_info{{block_size="{BLOCK_SIZE}",'
            f'num_gpu_blocks_override="{kv_blocks}"}} 1.0\n'
            f'vllm:prefix_cache_queries_total{{engine="0"}} {counters["queries"]}\n'
            f'vllm:prefix_cache_hits_total{{engine="0"}} {counters["hits"]}\n'
        )

    @app.post("/reset_prefix_cache")
    def reset():
        cache.clear()
        return {}

    @app.post("/tokenize")
    async def tokenize(request: Request):
        return {"count": len((await request.json())["prompt"].split())}

    @app.get("/v1/models")
    def models():
        return {"data": [{"id": model}]}

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        if scripted is not None:
            return await scripted.chat_completions(body, {})
        prompt_tokens, cached = admit(body["messages"])
        n = int(body.get("max_tokens") or 4)
        usage = {"prompt_tokens": prompt_tokens, "completion_tokens": n,
                 "total_tokens": prompt_tokens + n,
                 "prompt_tokens_details": {"cached_tokens": cached}}
        # Not asyncio.sleep: on Windows its 15.6 ms tick would swamp the runner's A/A check.
        await asyncio.to_thread(time.sleep, ttft_ms / 1000)
        if not body.get("stream"):
            return {"id": "stub", "object": "chat.completion", "model": model, "usage": usage,
                    "choices": [{"index": 0, "finish_reason": "length",
                                 "message": {"role": "assistant", "content": "x " * n}}]}

        async def events():
            chunk = {"id": "stub", "object": "chat.completion.chunk",
                     "choices": [{"index": 0, "delta": {"content": "x"}}]}
            yield f"data: {json.dumps(chunk)}\n\n"
            yield f"data: {json.dumps({'id': 'stub', 'choices': [], 'usage': usage})}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--model", default="stub-model")
    parser.add_argument("--kv-blocks", type=int, default=1000)
    parser.add_argument("--version", default="0.26.0")
    parser.add_argument("--ttft-ms", type=float, default=50.0)
    parser.add_argument("--scripted-q", type=float,
                        help="answer eval tasks with evals/scripted_model.py")
    args = parser.parse_args()
    scripted = None
    if args.scripted_q is not None:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals"))
        from scripted_model import ScriptedModel

        scripted = ScriptedModel(q=args.scripted_q)
    uvicorn.run(create_app(args.model, args.kv_blocks, args.version, args.ttft_ms, scripted),
                host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
