"""A body that fails to arrive is the client's failure, not the server's."""

import asyncio
from typing import List, Optional

import pytest
import soyokaze

from akikaze import Akikaze, Body, Form, Handler, HTTPException, PlainTextResponse, Request, RequestBodyError, Response, Serving

MALFORMED = {
    # RFC 9112 §7.1: chunk-size is 1*HEXDIG.
    "chunk size": b"Transfer-Encoding: chunked\r\n\r\nzz\r\nab\r\n0\r\n\r\n",
    # RFC 9112 §7.1: chunk-data is followed by CRLF.
    "chunk end": b"Transfer-Encoding: chunked\r\n\r\n2\r\nabXX\r\n0\r\n\r\n",
    # RFC 9112 §8: a chunked message without its last chunk is incomplete.
    "cut short": b"Transfer-Encoding: chunked\r\n\r\n5\r\nab",
}

def application() -> Akikaze:
    app = Akikaze()

    @app.post("/json")
    def as_json(value: List[int] = Body()) -> int:
        return sum(value)

    @app.post("/form")
    def as_form(value: str = Form()) -> str:
        return value

    @app.post("/bytes")
    async def as_bytes(request: Request) -> int:
        return len(await request.bytes())

    @app.post("/text")
    async def as_text(request: Request) -> str:
        return await request.text()

    @app.post("/pieces")
    async def as_pieces(request: Request) -> int:
        length = 0
        while (piece := await request.chunk()) is not None:
            length += len(piece)
        return length

    return app

def status(app: Akikaze, path: str, content_type: str, tail: bytes) -> int:
    async def scenario() -> int:
        async with await Serving.start(app, ["tcp://127.0.0.1:0"]) as serving:
            reader, writer = await asyncio.open_connection("127.0.0.1", serving.bound()[0].port)
            writer.write(f"POST {path} HTTP/1.1\r\nHost: x\r\nContent-Type: {content_type}\r\nConnection: close\r\n".encode() + tail)
            await writer.drain()
            # The client has nothing more to send.
            writer.write_eof()
            line = await asyncio.wait_for(reader.readline(), 10)
            writer.close()
            return int(line.split()[1])

    return asyncio.run(scenario())

PATHS = [("/json", "application/json"), ("/form", "application/x-www-form-urlencoded"), ("/bytes", "text/plain"), ("/text", "text/plain"), ("/pieces", "text/plain")]

class TestRequestBody:
    @pytest.mark.parametrize("tail", MALFORMED.values(), ids=MALFORMED.keys())
    @pytest.mark.parametrize(("path", "content_type"), PATHS)
    def test_a_body_that_cannot_be_read_is_400(self, path: str, content_type: str, tail: bytes, capfd: pytest.CaptureFixture[str]) -> None:
        # RFC 9110 §15.5.1: a client error is 4xx, and no traceback is due for one.
        assert status(application(), path, content_type, tail) == 400
        assert "Traceback" not in capfd.readouterr().err

    def test_a_chunked_body_past_the_limit_is_413(self) -> None:
        # RFC 9110 §15.5.14. One chunk larger than any default ceiling.
        assert status(application(), "/bytes", "text/plain", b"Transfer-Encoding: chunked\r\n\r\nffffffffff\r\n") == 413

    def test_a_middleware_that_reads_the_body(self) -> None:
        app = application()

        @app.middleware("http")
        async def read_first(request: Request, call_next: Handler) -> Response:
            await request.bytes()
            return await call_next(request)

        assert status(app, "/bytes", "text/plain", MALFORMED["chunk size"]) == 400

    def test_outer_middleware_sees_the_answer_to_an_inner_one(self) -> None:
        app = application()
        seen: List[int] = []

        @app.middleware("http")
        async def read_first(request: Request, call_next: Handler) -> Response:
            await request.bytes()
            return await call_next(request)

        @app.middleware("http")
        async def record(request: Request, call_next: Handler) -> Response:
            response = await call_next(request)
            seen.append(response.status_code)
            return response

        assert status(app, "/bytes", "text/plain", MALFORMED["chunk size"]) == 400
        assert seen == [400]

    def test_a_handler_registered_for_it(self) -> None:
        app = application()
        causes: List[Optional[BaseException]] = []

        @app.exception_handler(RequestBodyError)
        async def unreadable(request: Request, error: RequestBodyError) -> Response:
            causes.append(error.__cause__)
            return PlainTextResponse("unreadable", status_code=422)

        assert status(app, "/bytes", "text/plain", MALFORMED["chunk size"]) == 422
        assert len(causes) == 1 and isinstance(causes[0], soyokaze.ProtocolError)

    def test_a_failed_body_fails_again(self) -> None:
        app = Akikaze()
        failures: List[int] = []

        @app.post("/")
        async def twice(request: Request) -> str:
            for _ in range(2):
                try:
                    await request.bytes()
                except HTTPException as error:
                    failures.append(error.status_code)
            raise HTTPException(400)

        assert status(app, "/", "text/plain", MALFORMED["chunk size"]) == 400
        assert failures == [400, 400]

    def test_the_same_error_from_elsewhere_stays_a_500(self) -> None:
        # Only the request's body is the client's doing: an endpoint's own
        # request elsewhere may fail the same way.
        app = Akikaze()

        @app.post("/")
        async def upstream() -> None:
            raise soyokaze.ProtocolError("from somewhere else")

        assert status(app, "/", "text/plain", b"Content-Length: 0\r\n\r\n") == 500
