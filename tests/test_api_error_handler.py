# -*- coding: utf-8 -*-
"""Regression tests for the global API error handlers (网页「服务器内部错误」).

Context: when the backend process died (or a route raised), the Web UI surfaced
a generic "服务器内部错误". These tests pin the contract of
``api/middlewares/error_handler.py`` so the API always answers with a
structured JSON error body instead of a bare 500 or a serialization crash:

1. unhandled route exception -> 500 ``internal_error`` JSON (both middleware
   and exception-handler paths);
2. HTTPException with a pre-shaped dict detail is passed through unchanged;
3. non-finite floats echoed by validation errors serialize instead of
   raising a secondary failure inside the handler;
4. an exception whose ``str()`` itself explodes cannot break the 500 body.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api.middlewares.error_handler import ErrorHandlerMiddleware, add_error_handlers


def _build_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(ErrorHandlerMiddleware)
    add_error_handlers(app)

    @app.get("/boom")
    def boom():
        raise RuntimeError("provider exploded")

    @app.get("/weird")
    def weird():
        class Nasty(Exception):
            def __str__(self):  # str() must not be able to break the handler
                raise ValueError("unprintable")

        raise Nasty()

    @app.get("/http-dict")
    def http_dict():
        raise HTTPException(
            status_code=409,
            detail={"error": "conflict", "message": "任务已存在", "detail": None},
        )

    @app.get("/http-plain")
    def http_plain():
        raise HTTPException(status_code=404, detail="not found")

    from pydantic import BaseModel

    class StrictPayload(BaseModel):
        name: str

    @app.post("/validate")
    def validate(payload: StrictPayload):
        return {"ok": True}

    return app


@pytest.fixture()
def client():
    return TestClient(_build_app(), raise_server_exceptions=False)


def test_unhandled_exception_returns_structured_500(client):
    resp = client.get("/boom")
    assert resp.status_code == 500
    body = resp.json()
    assert body["error"] == "internal_error"
    assert "服务器内部错误" in body["message"]
    # detail must not leak internals unless DEBUG logging is enabled
    assert body["detail"] is None


def test_exception_with_unprintable_str_still_returns_500(client):
    resp = client.get("/weird")
    assert resp.status_code == 500
    assert resp.json()["error"] == "internal_error"


def test_http_exception_dict_detail_passthrough(client):
    resp = client.get("/http-dict")
    assert resp.status_code == 409
    assert resp.json() == {"error": "conflict", "message": "任务已存在", "detail": None}


def test_http_exception_plain_detail_wrapped(client):
    resp = client.get("/http-plain")
    assert resp.status_code == 404
    body = resp.json()
    assert body["error"] == "http_error"
    assert body["message"] == "not found"


def test_validation_error_with_infinite_float_serializes(client):
    # Non-finite JSON numbers are echoed by RequestValidationError; they used to
    # turn a rejected request into a secondary serialization failure inside the
    # handler (500 instead of the intended 422). Send raw bytes: strict JSON
    # clients refuse to serialize Infinity, so encode_json(json=...) never
    # reaches the server.
    resp = client.post(
        "/validate",
        content=b'{"name": Infinity}',
        headers={"content-type": "application/json"},
    )
    assert resp.status_code == 422
    body = resp.json()
    assert body["error"] == "validation_error"
    assert isinstance(body["detail"], list)
    # the echoed infinite input must be JSON-safe (never a raw Infinity token)
    assert "Infinity" not in resp.text


def test_debug_mode_excludes_detail_when_info_level(client):
    import logging

    app = _build_app()
    with patch("api.middlewares.error_handler.logger") as logger_mock:
        logger_mock.isEnabledFor.return_value = False
        c = TestClient(app, raise_server_exceptions=False)
        resp = c.get("/boom")
    assert resp.status_code == 500
    assert resp.json()["detail"] is None
    logger_mock.error.assert_called_once()
    logged = logger_mock.error.call_args[0][0]
    assert "provider exploded" in logged and "/boom" in logged
