"""The verified transport: every Tinfoil request goes through the SDK's attested router client or not at all."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import openai
from tinfoil import RouterHTTPClient, TinfoilError

logger = logging.getLogger("tinfoil.hermes")

# Unresolvable on purpose: a client Hermes builds without this plugin's transport fails at DNS instead of
# reaching Tinfoil over plain TLS. Only the guarded transport maps it onto the verified router.
SENTINEL_HOST = "enclave.tinfoil.invalid"
SENTINEL_BASE_URL = f"https://{SENTINEL_HOST}/v1"

FAILURE_COOLDOWN_S = 30.0


class TinfoilRefused(openai.OpenAIError):
    """A request this plugin refused to send. openai passes its own errors through without retrying them."""


def sentence(text: str) -> str:
    text = " ".join(str(text).split()).rstrip(".")
    return f"{text}." if text else ""


def describe(err: BaseException) -> str:
    category = getattr(err, "category", "")
    if category == "attestation":
        why = "Tinfoil's enclave failed verification"
    elif category == "network":
        why = "Couldn't reach Tinfoil to verify the enclave"
    else:
        why = "Couldn't verify Tinfoil's enclave"
    detail = sentence(str(err))
    return f"{why}, so nothing was sent." + (f" {detail}" if detail else "")


class Guard:
    """One router client per process. Verification runs one attempt at a time; after a failure every request is
    refused until the cooldown ends, so Hermes's retries don't hammer attestation."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._router: RouterHTTPClient | None = None
        self._failure: tuple[str, float] | None = None

    def router(self) -> RouterHTTPClient:
        with self._lock:
            if self._failure is not None:
                message, at = self._failure
                left = FAILURE_COOLDOWN_S - (time.monotonic() - at)
                if left > 0:
                    raise TinfoilRefused(f"{message} Try again in {int(left) + 1}s.")
            try:
                # The constructor verifies too, so it belongs inside the try.
                if self._router is None:
                    self._router = RouterHTTPClient()
                self._router.ensure_verified()
            except TinfoilError as err:
                raise self._record(err) from err
            self._failure = None
            return self._router

    def fail(self, err: TinfoilError) -> TinfoilRefused:
        with self._lock:
            return self._record(err)

    def forget(self, router: RouterHTTPClient) -> None:
        """Rediscover on the next request: the client only re-verifies the router it first found, so one that went
        away would otherwise fail every request until Hermes restarts. Not closed, as other requests may still be
        streaming from it."""
        with self._lock:
            if self._router is router:
                self._router = None

    def _record(self, err: TinfoilError) -> TinfoilRefused:
        self._failure = (describe(err), time.monotonic())
        logger.warning("tinfoil: %s", self._failure[0])
        if getattr(err, "category", "") == "network":
            self._router = None
        return TinfoilRefused(self._failure[0])

    def status(self) -> dict[str, Any]:
        """What the last verification proved, or why it failed. No network I/O."""
        with self._lock:
            router, failure = self._router, self._failure
        report = router.current_verification() if router is not None else None
        facts = report.verified_facts if report is not None else None
        if facts is None:
            return {"verified": False, "reason": failure[0] if failure else "Not verified yet."}
        return {
            "verified": True,
            "router": report.metadata.host,
            "code_tag": facts.code_tag,
            "code_digest": facts.code_digest,
            "config_repo": facts.config_repo,
            "tls_public_key_fp": facts.tls_public_key_fp,
            "verified_at": report.metadata.verified_at.isoformat(),
            "expires_at": facts.freshness_expires_at.isoformat() if facts.freshness_expires_at else None,
        }

    def verify_now(self) -> dict[str, Any]:
        with self._lock:
            self._failure = None
        try:
            self.router()
        except TinfoilRefused:
            pass
        return self.status()


GUARD = Guard()


def _retarget(request: httpx.Request, router: RouterHTTPClient, content: bytes | None = None) -> httpx.Request:
    if request.url.host != SENTINEL_HOST:
        raise TinfoilRefused(f"Refused a Tinfoil request to {request.url.host}: only the verified router is allowed.")
    origin = httpx.URL(router.base_url)
    url = request.url.copy_with(scheme=origin.scheme, host=origin.host, port=origin.port)
    headers = request.headers.copy()
    headers["Host"] = origin.netloc.decode("ascii")
    if content is not None:
        return httpx.Request(request.method, url, headers=headers, content=content, extensions=request.extensions)
    return httpx.Request(request.method, url, headers=headers, stream=request.stream, extensions=request.extensions)


class GuardedTransport(httpx.BaseTransport):
    def handle_request(self, request: httpx.Request) -> httpx.Response:
        router = GUARD.router()
        try:
            response = router.http_client.send(_retarget(request, router), stream=True)
        except TinfoilError as err:
            raise GUARD.fail(err) from err
        except httpx.ConnectError:
            GUARD.forget(router)
            raise
        return httpx.Response(
            response.status_code, headers=response.headers, stream=response.stream, extensions=response.extensions
        )


class _ThreadedStream(httpx.AsyncByteStream):
    def __init__(self, response: httpx.Response) -> None:
        self._response = response
        self._chunks: Iterator[bytes] = response.iter_raw()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while True:
            chunk = await asyncio.to_thread(next, self._chunks, None)
            if chunk is None:
                return
            yield chunk

    async def aclose(self) -> None:
        await asyncio.to_thread(self._response.close)


class AsyncGuardedTransport(httpx.AsyncBaseTransport):
    """The same router client, driven from a thread, so async callers share one verification."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        router = await asyncio.to_thread(GUARD.router)
        retargeted = _retarget(request, router, content=await request.aread())
        try:
            response = await asyncio.to_thread(router.http_client.send, retargeted, stream=True)
        except TinfoilError as err:
            raise GUARD.fail(err) from err
        except httpx.ConnectError:
            GUARD.forget(router)
            raise
        return httpx.Response(
            response.status_code,
            headers=response.headers,
            stream=_ThreadedStream(response),
            extensions=response.extensions,
        )


class _GuardedOpenAI(openai.OpenAI):
    @staticmethod
    def HERMES_ASYNC_CLIENT(client: openai.OpenAI) -> openai.AsyncOpenAI:
        return make_async_client(api_key=client.api_key, max_retries=0)


def make_client(*, api_key: str, **options: Any) -> openai.OpenAI:
    client = _GuardedOpenAI(
        api_key=api_key, base_url=SENTINEL_BASE_URL, http_client=httpx.Client(transport=GuardedTransport()), **options
    )
    client._tinfoil_guarded = True  # type: ignore[attr-defined]
    return client


def make_async_client(*, api_key: str, **options: Any) -> openai.AsyncOpenAI:
    return openai.AsyncOpenAI(
        api_key=api_key,
        base_url=SENTINEL_BASE_URL,
        http_client=httpx.AsyncClient(transport=AsyncGuardedTransport()),
        **options,
    )
