import asyncio
import pytest
from pydantic import ValidationError
from api.body_limit import BodyLimitMiddleware
from api.config import Settings


@pytest.mark.parametrize("headers,chunks,expected", [
    ([(b"content-length", b"9")], [b"123456789"], 413),
    ([], [b"1234", b"56789"], 413),
    ([(b"content-length", b"bad")], [b""], 400),
    ([], [b"1234", b"5678"], 200),
    ([(b"content-length", b"2")], [b"12"], 200),
])
def test_body_limit(headers, chunks, expected):
    async def run():
        sent = []
        messages = iter([
            {"type": "http.request", "body": chunk,
             "more_body": i < len(chunks) - 1}
            for i, chunk in enumerate(chunks)
        ])

        async def receive():
            return next(messages)

        async def send(message):
            sent.append(message)

        async def app(scope, receive, send):
            message = await receive()
            assert message["body"] == b"".join(chunks)
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        await BodyLimitMiddleware(app, max_bytes=8)(
            {"type": "http", "headers": headers}, receive, send)
        assert sent[0]["status"] == expected

    asyncio.run(run())


@pytest.mark.parametrize("overrides", [
    {"refresh_interval_seconds": 0},
    {"refresh_batch_size": 0},
    {"scraper_timeout_seconds": -1},
    {"cache_ttl_seconds": -1},
    {"production_mode": True, "debug": True},
])
def test_invalid_settings(overrides):
    values = {"production_mode": False, "debug": False,
              "mongodb_uri": "mongodb://localhost",
              "redis_url": "redis://localhost",
              "collection_token": "a" * 32}
    values.update(overrides)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **values)
