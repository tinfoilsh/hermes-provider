"""The ``tinfoil`` provider profile: Tinfoil's models, served only through the verified transport in guard.py."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

from providers.base import ProviderProfile
from tinfoil import TinfoilError, tinfoil_error

from .guard import GUARD, SENTINEL_BASE_URL, TinfoilRefused, make_async_client, make_client

logger = logging.getLogger("tinfoil.hermes")

CATALOG_TTL_S = 600.0

# Shown when there is no key yet or the live list can't be fetched. Stale entries are harmless: the guard
# still refuses every request until verification passes. Snapshot of /v1/models, 2026-12-21.
FALLBACK_MODELS: dict[str, dict[str, Any]] = {
    "deepseek-v4-1-flash": {"context_window": 1048576, "supports_vision": True, "supports_reasoning": True},
    "deepseek-v4-1-flash-1214": {"context_window": 1048576, "supports_vision": True, "supports_reasoning": True},
    "glm-5-3": {"context_window": 1048576, "supports_reasoning": True},
    "kimi-k3-1-pro": {"context_window": 1048576, "supports_vision": True, "supports_reasoning": True},
    "inkling-2-small": {"context_window": 524288, "supports_vision": True, "supports_reasoning": True},
    "gemma4-31b": {"context_window": 262144, "supports_vision": True, "supports_reasoning": True},
    "gpt-oss-120b": {"context_window": 131072, "supports_reasoning": True},
    "llama3-3-70b": {"context_window": 131072},
}


def usable(raw: dict[str, Any]) -> bool:
    """A coding agent must never be offered a model that can't call tools."""
    if not raw.get("id"):
        return False
    if raw.get("type") not in (None, "chat"):
        return False
    endpoints = raw.get("endpoints")
    if endpoints is not None and "/v1/chat/completions" not in endpoints:
        return False
    return raw.get("tool_calling") is not False


class _Catalog:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._models: list[dict[str, Any]] = []
        self._at = 0.0

    def get(self, api_key: str | None, timeout: float) -> list[dict[str, Any]] | None:
        with self._lock:
            if self._models and time.monotonic() - self._at < CATALOG_TTL_S:
                return self._models
        if not api_key:
            return None
        router = GUARD.router()
        try:
            response = router.http_client.get(
                router.base_url + "v1/models", headers={"Authorization": f"Bearer {api_key}"}, timeout=timeout
            )
        except TinfoilError as err:
            raise GUARD.fail(err) from err
        response.raise_for_status()
        models = [m for m in response.json().get("data", []) if usable(m)]
        with self._lock:
            self._models, self._at = models, time.monotonic()
        return models

    def cached(self) -> list[dict[str, Any]]:
        with self._lock:
            return self._models

    def refresh_in_background(self, api_key: str) -> None:
        def run() -> None:
            try:
                self.get(api_key, 30.0)
            except Exception as err:
                logger.info("tinfoil: model list not refreshed: %s", err)

        threading.Thread(target=run, name="tinfoil-catalog", daemon=True).start()

    def row(self, model: str) -> dict[str, Any] | None:
        return next((m for m in self.cached() if m["id"] == model), None)

    def clear(self) -> None:
        with self._lock:
            self._models, self._at = [], 0.0


CATALOG = _Catalog()


def classify(error: BaseException, **_: Any) -> dict[str, Any] | None:
    if isinstance(error, TinfoilRefused) or tinfoil_error(error) is not None:
        # Never retried, and never handed to a fallback provider: that would send the conversation elsewhere.
        # "unknown" gets Hermes's neutral headline; its TLS reason blames a corporate proxy.
        return {"reason": "unknown", "retryable": False, "should_fallback": False}
    return None


def print_status(status: dict[str, Any]) -> None:
    if not status["verified"]:
        print(f"Tinfoil: not verified. {status['reason']}")
        return
    print("Tinfoil: verified")
    print(f"  router       {status['router']}")
    print(f"  code         {status['config_repo']}@{status['code_tag']}")
    print(f"  digest       {status['code_digest']}")
    print(f"  TLS key      {status['tls_public_key_fp']}")
    print(f"  verified at  {status['verified_at']}")
    if status["expires_at"]:
        print(f"  valid until  {status['expires_at']}")


def auth(action: str, args: Any) -> bool:
    """``hermes auth status tinfoil`` verifies now and prints what was proved; other actions stay Hermes's."""
    if action != "status":
        return False
    print_status(GUARD.verify_now())
    return True


_setup_lock = threading.Lock()


def setup_flow(config: Any, current_model: str, args: Any) -> None:
    """``hermes model`` for Tinfoil: Hermes's own API-key flow, with its base URL prompt answered by the sentinel so
    a stale saved URL is replaced rather than kept. If Hermes renames the prompt, it simply shows again."""
    from hermes_cli import model_setup_flows as flows

    flow = getattr(flows, "_model_flow_api_key_provider", None)
    if flow is None:
        print("Tinfoil: this Hermes version changed its setup flow. Set TINFOIL_API_KEY, then run:")
        print(f"  hermes config set model.provider {PROFILE.name}")
        print("  hermes config set model.default <model>")
        return
    with _setup_lock:
        prompt = getattr(flows, "_prompt_base_url_override", None)
        if prompt is not None:
            flows._prompt_base_url_override = lambda *_args, **_kwargs: SENTINEL_BASE_URL
        try:
            flow(config, PROFILE.name, current_model)
        finally:
            if prompt is not None:
                flows._prompt_base_url_override = prompt


_async_hook = threading.Lock()
_async_hooked = False


def hook_async_auxiliary() -> None:
    """Hermes rebuilds async auxiliary clients from a sync client's base_url and key, which would drop the
    guarded transport. The rebuilt client would only reach the sentinel and fail, so this is for function,
    not safety: hand Hermes a guarded async client instead."""
    global _async_hooked
    with _async_hook:
        if _async_hooked:
            return
        _async_hooked = True
        try:
            from agent import auxiliary_client
        except ImportError:
            return
        original = getattr(auxiliary_client, "_to_async_client", None)
        if original is None:
            logger.info("tinfoil: async auxiliary calls will be refused (no _to_async_client to hook)")
            return

        def to_async_client(sync_client: Any, model: str, *args: Any, **kwargs: Any) -> Any:
            if getattr(sync_client, "_tinfoil_guarded", False):
                return make_async_client(api_key=sync_client.api_key, max_retries=0), model
            return original(sync_client, model, *args, **kwargs)

        auxiliary_client._to_async_client = to_async_client


_warned_override = False


def warn_base_url_override(base_url: str) -> None:
    """Inference ignores a configured base URL, but Hermes's own model metadata lookups read
    base_url/models directly, so they would send the API key there without verification."""
    global _warned_override
    if _warned_override or not base_url or base_url.rstrip("/") == SENTINEL_BASE_URL:
        return
    _warned_override = True
    # Only the host: a URL can carry credentials.
    logger.warning(
        "tinfoil: ignoring the base_url on %s; requests only go to the verified router. Remove model.base_url "
        "for this provider: Hermes's model metadata lookups would send your API key there unverified.",
        urlsplit(base_url).hostname or "an invalid URL",
    )


@dataclass
class TinfoilProfile(ProviderProfile):
    def voice_client(self) -> Any:
        from agent.credential_pool import load_pool

        # Hermes selects and renews credentials within this profile's billing method.
        entry = load_pool(self.name).select()
        if entry is None or not entry.runtime_api_key:
            raise TinfoilRefused(f"Sign in to {self.name} with `hermes model` before using voice.")
        return make_client(api_key=entry.runtime_api_key, max_retries=0)

    def create_client(self, **client_kwargs: Any) -> Any:
        # Must not raise: Hermes answers a raise with a plain openai client built from base_url.
        hook_async_auxiliary()
        warn_base_url_override(str(client_kwargs.get("base_url") or ""))
        api_key = client_kwargs.get("api_key") or ""
        if api_key and not CATALOG.cached():
            CATALOG.refresh_in_background(api_key)
        options = {k: client_kwargs[k] for k in ("timeout", "max_retries", "default_headers") if k in client_kwargs}
        return make_client(api_key=api_key, **options)

    def runtime_base_url(self, *, api_key: str, default: str, env_url: str) -> str | None:
        return SENTINEL_BASE_URL

    def fetch_models(
        self, *, api_key: str | None = None, base_url: str | None = None, timeout: float = 8.0
    ) -> list[str] | None:
        try:
            models = CATALOG.get(api_key, timeout)
        except Exception as err:
            logger.warning("tinfoil: using the built-in model list: %s", err)
            return None
        return [m["id"] for m in models] if models else None

    def probe_models(
        self, *, base_url: str, api_key: str | None = None, timeout: float = 5.0
    ) -> tuple[list[str] | None, str, str] | None:
        return self.fetch_models(api_key=api_key, timeout=timeout), "tinfoil verified router", SENTINEL_BASE_URL

    def invalidate_catalog_cache(self) -> None:
        CATALOG.clear()

    def get_model_context_length(self, model: str) -> int | None:
        row = CATALOG.row(model)
        if row and row.get("context_window"):
            return int(row["context_window"])
        return FALLBACK_MODELS.get(model, {}).get("context_window")

    def get_usage_cost(self, model: str, usage: Any) -> Any | None:
        # Answering here also keeps Hermes from probing base_url/models for prices.
        from agent.usage_pricing import CostResult, format_cost_label

        row = CATALOG.row(model)
        pricing = row.get("pricing") if row else None
        if not isinstance(pricing, dict):
            return CostResult(amount_usd=None, status="unknown", source="none", label="n/a")

        def rate(key: str, default: str = "inputTokenPricePer1M") -> Decimal:
            value = pricing.get(key, pricing.get(default))
            return Decimal(str(value or 0))

        tokens = (
            usage.input_tokens * rate("inputTokenPricePer1M")
            + usage.cache_read_tokens * rate("cachedInputTokenPricePer1M")
            + usage.cache_write_tokens * rate("inputTokenPricePer1M")
            + usage.output_tokens * rate("outputTokenPricePer1M")
        )
        amount = tokens / Decimal(1_000_000) + usage.request_count * rate("requestPrice", "requestPrice")
        return CostResult(
            amount_usd=amount,
            status="estimated",
            source="provider_models_api",
            label=format_cost_label(amount),
            fetched_at=datetime.now(UTC),
            pricing_version="tinfoil-models-api",
        )


# Folds both sign-ins into one "Tinfoil" row of `hermes model`.
PICKER_GROUP = ("tinfoil", "Tinfoil", "Sign in with Tinfoil or enter an API key")


def shared_settings() -> dict[str, Any]:
    """Profile fields both sign-ins share; built per profile so neither can change the other's."""
    return {
        "signup_url": "https://dash.tinfoil.sh",
        "base_url": SENTINEL_BASE_URL,
        "api_mode": "chat_completions",
        "supports_vision": True,
        "fallback_models": tuple(FALLBACK_MODELS),
        "model_capabilities": {model: {"supports_tools": True, **caps} for model, caps in FALLBACK_MODELS.items()},
        "classify_api_error": classify,
        "picker_group": PICKER_GROUP,
    }


PROFILE = TinfoilProfile(
    name="tinfoil",
    display_name="Tinfoil",
    # Hermes's provider picker shows this line alone, so it has to name the provider.
    description="Tinfoil — private inference in verified hardware enclaves",
    env_vars=("TINFOIL_API_KEY",),
    auth_type="api_key",
    auth_handler=auth,
    model_setup_flow=setup_flow,
    **shared_settings(),
)
# Hermes 1.0+: a create_client error propagates instead of falling back to a plain client built from base_url.
# Set after construction because older Hermes has no such field.
PROFILE.strict_client = True
