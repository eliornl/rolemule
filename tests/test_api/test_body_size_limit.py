"""Tests for RequestBodySizeLimitMiddleware (main.py).

The middleware must cap the *actual* streamed body, not just the
Content-Length header: chunked bodies and headers that understate the
real size must still be rejected with 413.
"""

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from main import RequestBodySizeLimitMiddleware

LIMIT = 1024


async def _echo(request: Request) -> JSONResponse:
    body = await request.body()
    return JSONResponse({"length": len(body)})


def _client() -> TestClient:
    app = Starlette(routes=[Route("/echo", _echo, methods=["POST", "GET"])])
    app.add_middleware(RequestBodySizeLimitMiddleware, max_bytes=LIMIT)
    return TestClient(app, raise_server_exceptions=False)


def test_small_body_passes_through_untouched() -> None:
    resp = _client().post("/echo", content=b'{"hello": "world"}')
    assert resp.status_code == 200
    assert resp.json()["length"] == len(b'{"hello": "world"}')


def test_get_without_body_passes() -> None:
    resp = _client().get("/echo", params={"q": "1"})
    assert resp.status_code == 200
    assert resp.json()["length"] == 0


def test_oversized_content_length_rejected_413() -> None:
    resp = _client().post(
        "/echo", content=b"{}", headers={"Content-Length": str(LIMIT + 1)}
    )
    assert resp.status_code == 413


def test_chunked_oversized_body_rejected_413() -> None:
    def chunks():
        yield b"x" * 512
        yield b"x" * 512
        yield b"x" * 512  # crosses LIMIT only in the actual stream

    resp = _client().post("/echo", content=chunks())
    assert resp.status_code == 413


def test_lying_content_length_rejected_413() -> None:
    # Header claims 10 bytes; the real body is larger than the limit.
    resp = _client().post(
        "/echo", content=b"x" * (LIMIT + 1), headers={"Content-Length": "10"}
    )
    assert resp.status_code == 413


def test_invalid_content_length_rejected_400() -> None:
    resp = _client().post(
        "/echo", content=b"{}", headers={"Content-Length": "not-a-number"}
    )
    assert resp.status_code == 400
