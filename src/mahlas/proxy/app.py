"""Routes, endpoint policy and error shaping (ARCHITECTURE §5)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Coroutine, Sequence
from contextlib import asynccontextmanager
from typing import Any

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

from mahlas.config import ProxyConfig
from mahlas.proxy.errors import ProxyError, error_response, sse_error_event
from mahlas.proxy.pipeline import IdentityPipeline, Pipeline, RequestContext
from mahlas.proxy.recorder import Exchange, Recorder, redact_headers
from mahlas.proxy.upstream import make_client, request_headers, response_headers

log = logging.getLogger("mahlas.proxy")

TRANSFORM_ROUTES = {
    "/v1/messages": "messages",
    "/v1/messages/count_tokens": "count_tokens",
}


def classify(method: str, path: str) -> str:
    """Return ``transform:<route>``, ``passthrough`` or ``unknown``."""
    if method == "POST" and path in TRANSFORM_ROUTES:
        return "transform:" + TRANSFORM_ROUTES[path]
    if method == "GET" and (path == "/v1/models" or path.startswith("/v1/models/")):
        return "passthrough"
    return "unknown"


def create_app(
    config: ProxyConfig,
    *,
    pipeline: Pipeline | None = None,
    recorder: Recorder | None = None,
    client: httpx.AsyncClient | None = None,
    background: Sequence[Callable[[], Coroutine[Any, Any, None]]] = (),
) -> Starlette:
    pipe: Pipeline = pipeline or IdentityPipeline()
    state: dict[str, httpx.AsyncClient] = {}

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        state["client"] = client or make_client(config.upstream)
        tasks: list[asyncio.Task[None]] = [asyncio.create_task(job()) for job in background]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if client is None:
                await state["client"].aclose()

    def get_client() -> httpx.AsyncClient:
        if "client" not in state:  # app used without lifespan (tests)
            state["client"] = client or make_client(config.upstream)
        return state["client"]

    async def handle(request: Request) -> Response:
        path = request.url.path
        kind = classify(request.method, path)
        body = await request.body()

        if kind == "unknown":
            if config.unknown_endpoint_policy == "passthrough-if-no-body" and not body:
                log.warning("unknown endpoint passed through: %s %s", request.method, path)
                kind = "passthrough"
            else:
                log.warning("unknown endpoint blocked: %s %s", request.method, path)
                return error_response(
                    f"endpoint {request.method} {path} is blocked", "not_found_error"
                )

        try:
            if kind.startswith("transform:"):
                ctx: RequestContext = pipe.prepare(kind.split(":", 1)[1], body)
            else:
                ctx = IdentityPipeline().prepare("passthrough", body)
        except ProxyError as e:
            return error_response(e.message, e.error_type)
        except Exception:
            log.exception("request transform failed")
            return error_response("internal error while transforming the request", "api_error")

        fwd_headers = request_headers(request.headers.items())
        ex = (
            Exchange(
                request.method,
                str(request.url.path) + (f"?{request.url.query}" if request.url.query else ""),
                redact_headers(fwd_headers),
                body,
            )
            if recorder
            else None
        )
        if ex:
            ex.egress_body = ctx.egress

        cl = get_client()
        upstream_req = cl.build_request(
            request.method,
            path,
            params=httpx.QueryParams(request.url.query),
            headers=fwd_headers,
            content=ctx.egress if ctx.egress else None,
        )
        try:
            resp = await cl.send(upstream_req, stream=True)
        except httpx.HTTPError as e:
            log.error("upstream error: %s", type(e).__name__)
            return error_response(f"upstream unreachable ({type(e).__name__})", "api_error")

        out_headers = response_headers(resp.headers)
        if ex:
            ex.status = resp.status_code
            ex.response_headers = dict(out_headers)

        if resp.headers.get("content-type", "").startswith("text/event-stream"):
            return StreamingResponse(
                _stream(resp, ctx, ex, recorder),
                status_code=resp.status_code,
                headers=out_headers,
            )

        try:
            raw = await resp.aread()
        finally:
            await resp.aclose()
        if ex and recorder:
            ex.response_body.extend(raw)
            recorder.save(ex)
        try:
            out = ctx.reverse_body(raw, resp.status_code)
        except Exception:
            log.exception("response reverse failed")
            return error_response("internal error while reversing the response", "api_error")
        return Response(out, status_code=resp.status_code, headers=out_headers)

    routes = [Route("/{path:path}", handle, methods=["GET", "POST", "PUT", "PATCH", "DELETE"])]
    return Starlette(routes=routes, lifespan=lifespan)


async def _stream(
    resp: httpx.Response,
    ctx: RequestContext,
    ex: Exchange | None,
    recorder: Recorder | None,
) -> AsyncIterator[bytes]:
    reverser = ctx.stream_reverser()
    try:
        async for chunk in resp.aiter_bytes():
            if ex:
                ex.response_body.extend(chunk)
            out = reverser.feed(chunk)
            if out:
                yield out
        tail = reverser.close()
        if tail:
            yield tail
    except Exception:
        log.exception("stream reverse failed")
        yield sse_error_event("internal error while reversing the stream")
    finally:
        await resp.aclose()
        if ex and recorder:
            recorder.save(ex)
