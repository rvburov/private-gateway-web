"""Части одного и того же файла: точные байты, сильный валидатор и закрытие дескриптора."""

import hashlib

import httpx
import pytest
from fastapi import FastAPI, Request

from app.services.downloads import file_response

PAYLOAD = b"0123456789abcdefghij"
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()


@pytest.fixture
def file_api(tmp_path):
    path = tmp_path / "installer.bin"
    path.write_bytes(PAYLOAD)
    app = FastAPI()
    opened = []

    @app.get("/file")
    async def download(request: Request):
        file = path.open("rb")
        opened.append(file)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return file_response(file, "installer.bin", path.stat().st_size, digest, request)

    return app, opened, path


@pytest.mark.parametrize(
    ("value", "start", "end"),
    [
        ("bytes=0-0", 0, 0),
        ("bytes=5-9", 5, 9),
        ("bytes=7-", 7, 19),
        ("bytes=-4", 16, 19),
        ("bytes=-99", 0, 19),
        ("bytes=18-99", 18, 19),
        ("BYTES=1-3", 1, 3),
    ],
)
async def test_single_byte_range_is_exact_and_closes_the_file(file_api, value, start, end):
    app, opened, _ = file_api
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as c:
        response = await c.get("/file", headers={"Range": value})
    assert response.status_code == 206
    assert response.content == PAYLOAD[start : end + 1]
    assert response.headers["content-length"] == str(end - start + 1)
    assert response.headers["content-range"] == f"bytes {start}-{end}/{len(PAYLOAD)}"
    assert response.headers["accept-ranges"] == "bytes"
    assert response.headers["etag"] == f'"{DIGEST}"'
    assert response.headers["x-checksum-sha256"] == DIGEST
    assert opened[-1].closed


@pytest.mark.parametrize("value", ["bytes=20-", "bytes=21-25", "bytes=-0"])
async def test_unsatisfiable_range_has_no_file_bytes_and_closes_the_file(file_api, value):
    app, opened, _ = file_api
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as c:
        response = await c.get("/file", headers={"Range": value})
    assert response.status_code == 416
    assert response.content == b""
    assert response.headers["content-length"] == "0"
    assert response.headers["content-range"] == "bytes */20"
    assert response.headers["etag"] == f'"{DIGEST}"'
    assert opened[-1].closed


@pytest.mark.parametrize(
    "value",
    [
        "items=0-3",
        "bytes=3-1",
        "bytes=0-1,3-4",
        "bytes=-",
        "bytes=xx-",
        "bytes=0-1;",
        "bytes=" + "9" * 300 + "-",
    ],
)
async def test_unsupported_or_malformed_range_falls_back_to_full_file(file_api, value):
    app, opened, _ = file_api
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as c:
        response = await c.get("/file", headers={"Range": value})
    assert response.status_code == 200
    assert response.content == PAYLOAD
    assert response.headers["content-length"] == str(len(PAYLOAD))
    assert "content-range" not in response.headers
    assert opened[-1].closed


@pytest.mark.parametrize(
    ("validator", "status"),
    [
        (f'"{DIGEST}"', 206),
        ('"other-file"', 200),
        (f'W/"{DIGEST}"', 200),
        ("Sun, 29 Nov 2026 12:00:00 GMT", 200),
    ],
)
async def test_if_range_requires_the_strong_validator_of_this_file(file_api, validator, status):
    app, opened, _ = file_api
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as c:
        response = await c.get("/file", headers={"Range": "bytes=4-", "If-Range": validator})
    assert response.status_code == status
    assert response.content == (PAYLOAD[4:] if status == 206 else PAYLOAD)
    assert ("content-range" in response.headers) == (status == 206)
    assert opened[-1].closed


async def test_empty_file_has_no_satisfiable_range(file_api):
    app, opened, path = file_api
    path.write_bytes(b"")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as c:
        full = await c.get("/file")
        part = await c.get("/file", headers={"Range": "bytes=0-"})
    assert full.status_code == 200 and full.content == b""
    assert part.status_code == 416 and part.headers["content-range"] == "bytes */0"
    assert all(file.closed for file in opened)


async def test_range_across_stream_blocks_stops_at_the_requested_end(file_api):
    app, opened, path = file_api
    payload = bytes(range(256)) * 10_000
    path.write_bytes(payload)
    start, end = 100, 1_200_100
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as c:
        response = await c.get("/file", headers={"Range": f"bytes={start}-{end}"})
    assert response.status_code == 206
    assert response.content == payload[start : end + 1]
    assert response.headers["content-length"] == str(end - start + 1)
    assert opened[-1].closed
