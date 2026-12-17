from __future__ import annotations

import io
import json
import logging

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings
from app.observability import AccessLogMiddleware, configure_logging


@pytest.fixture()
def log_output(monkeypatch):
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    level = root.level
    configure_logging(Settings(environment="test"))
    output = io.StringIO()
    handler = root.handlers[0]
    handler.setStream(output)
    try:
        yield output
    finally:
        root.setLevel(level)
        handler.close()


@pytest.mark.parametrize("with_exception", [False, True])
def test_json_logging_escapes_messages_and_exceptions(log_output, with_exception):
    logger = logging.getLogger("trustmcp.test.json")
    message = 'a "quoted" message\nwith a newline'
    if with_exception:
        try:
            raise ValueError('a "quoted" error\nwith a newline')
        except ValueError:
            logger.exception("message: %s", message)
    else:
        logger.info("message: %s", message)

    lines = log_output.getvalue().splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["msg"] == f"message: {message}"
    assert entry["logger"] == logger.name
    assert entry["level"] == ("ERROR" if with_exception else "INFO")
    assert "rid" not in entry
    if with_exception:
        assert 'ValueError: a "quoted" error\nwith a newline' in entry["exc_info"]
        assert "Traceback (most recent call last):" in entry["exc_info"]
    else:
        assert "exc_info" not in entry


@pytest.mark.asyncio
@pytest.mark.parametrize("supplied_id", [None, 'request-"123"'])
async def test_request_log_correlation_and_cleanup(log_output, supplied_id):
    app = FastAPI()
    app.add_middleware(AccessLogMiddleware)
    logger = logging.getLogger("trustmcp.test.handler")

    @app.get("/ok")
    def ok():
        logger.info("handler log")
        return {"ok": True}

    @app.get("/fail")
    async def fail():
        logger.error("failing handler log")
        raise ValueError("request failed")

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        headers = {"X-Request-Id": supplied_id} if supplied_id else {}
        response = await client.get("/ok", headers=headers)
        assert response.status_code == 200
        rid = response.headers["X-Request-Id"]
        assert rid
        if supplied_id:
            assert rid == supplied_id
        logger.info("outside success")

        failed = await client.get("/fail", headers={"X-Request-Id": "failed-request"})
        assert failed.status_code == 500
        logger.info("outside failure")

    entries = [json.loads(line) for line in log_output.getvalue().splitlines()]
    (handler_entry,) = [entry for entry in entries if entry["msg"] == "handler log"]
    (access_entry,) = [entry for entry in entries if entry["logger"] == "trustmcp.access"]
    assert handler_entry["rid"] == access_entry["rid"] == rid
    (failed_entry,) = [entry for entry in entries if entry["msg"] == "failing handler log"]
    assert failed_entry["rid"] == "failed-request"
    outside_entries = [entry for entry in entries if entry["msg"].startswith("outside ")]
    assert len(outside_entries) == 2
    assert all("rid" not in entry for entry in outside_entries)
