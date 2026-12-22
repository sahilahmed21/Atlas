"""A client that times out resends its step while the first attempt is still running."""

import asyncio

import httpx
import pytest
from test_gateway_record_replay import EchoUpstream, _body, _h, _make


class Slow(EchoUpstream):
    async def chat_completions(self, payload, stats):
        await asyncio.sleep(0.2)
        return await super().chat_completions(payload, stats)

    async def stream_chat_completions(self, payload, stats):
        self.calls += 1
        n = self.calls
        await asyncio.sleep(0.2)
        yield f'data: {{"id":"s{n}","choices":[{{"delta":{{"content":"x"}}}}]}}\n\n'
        yield "data: [DONE]\n\n"
        stats.update(status="ok", ttft_ms=1.0, completion_ms=1.0, tokens_per_s=None)


@pytest.mark.parametrize("stream", [False, True])
def test_a_resend_during_the_first_attempt_gets_the_recorded_bytes(tmp_path, stream):
    app, up, rec = _make(tmp_path, upstream=Slow())

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://t") as client:
            async def post():
                return await client.post(
                    "/v1/chat/completions", headers=_h(mode="record", run="r1", step=0),
                    json=_body(stream=stream))
            return await asyncio.gather(post(), post())

    first, resent = asyncio.run(asyncio.wait_for(go(), 10))
    rec.close()
    assert up.calls == 1
    assert first.status_code == resent.status_code == 200
    assert first.content == resent.content


def test_an_aborted_attempt_does_not_block_the_resend(tmp_path):
    class Dies(EchoUpstream):
        async def chat_completions(self, payload, stats):
            await asyncio.sleep(0.1)
            if not self.calls:
                self.calls = 1
                raise RuntimeError("boom")
            return await super().chat_completions(payload, stats)

    app, up, rec = _make(tmp_path, upstream=Dies())

    async def go():
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            async def post():
                return await client.post(
                    "/v1/chat/completions", headers=_h(mode="record", run="r1", step=0),
                    json=_body())
            return await asyncio.gather(post(), post())

    codes = sorted(r.status_code for r in asyncio.run(asyncio.wait_for(go(), 10)))
    rec.close()
    assert codes == [200, 500] and up.calls == 2
