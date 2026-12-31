"""The ``tinfoil-oauth`` profile: subscription sign-in through the same verified transport as ``tinfoil``."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from hermes_cli.auth_oauth_pkce_plugin import OAuthPKCEConfig, pkce_auth_handler, pkce_refresh_credential

from .guard import GUARD
from .provider import TinfoilProfile, print_status, shared_settings

DISPLAY_NAME = "Sign in with Tinfoil"
PROVIDER = "tinfoil-oauth"
BILLING_CHOICE = {"billing": "choose"}
API_KEY_PREFIX = "tk_"
TOKEN_ENV = ("TINFOIL_OAUTH_ACCESS_TOKEN",)
PROACTIVE_REFRESH_MARGIN_SECONDS = 600

# Sign-in and renewal talk to api.tinfoil.sh directly; requests made with the token use the verified transport.
SUBSCRIPTION_OAUTH = OAuthPKCEConfig(
    client_id="oauthc_tinfoil_hermes",
    authorize_url="https://dash.tinfoil.sh/oauth/authorize",
    token_url="https://api.tinfoil.sh/oauth/token",
    allowed_hosts=("api.tinfoil.sh",),
    redirect_path="/oauth/callback",
    scopes=("inference:api", "offline_access"),
    extra_authorize_params=BILLING_CHOICE,
    extra_token_params=BILLING_CHOICE,
    label="Tinfoil",
)
_subscription_pkce = pkce_auth_handler(SUBSCRIPTION_OAUTH)


def subscription_auth(action: str, args: Any) -> bool:
    """Hermes handles subscription sign-in, renewal and logout. ``status`` also verifies the enclave."""
    if action == "add":
        from agent.credential_pool import load_pool
        from hermes_cli.auth_constants import AuthError

        if load_pool(PROVIDER).entries():
            raise AuthError(
                f"Run `hermes auth logout {PROVIDER}` before switching billing methods.",
                provider=PROVIDER,
                code="already_connected",
            )
    handled = _subscription_pkce(action, args)
    if action == "status":
        print_status(GUARD.verify_now())
        return True
    return handled


@dataclass
class TinfoilSubscriptionProfile(TinfoilProfile):
    def get_usage_cost(self, model: str, usage: Any) -> Any | None:
        from agent.usage_pricing import CostResult
        from hermes_cli.auth import read_credential_pool

        if any((row.get("access_token") or "").startswith(API_KEY_PREFIX) for row in read_credential_pool(self.name)):
            return super().get_usage_cost(model, usage)

        return CostResult(amount_usd=Decimal(0), status="included", source="none", label="included")


# Its own profile, not a second credential on `tinfoil`: Hermes rotates within a pool, so an ended Max sign-in
# would silently switch to the API key's billing. Not `tinfoil-max`, which the proxy-based Max plugin registers.
SUBSCRIPTION_PROFILE = TinfoilSubscriptionProfile(
    name=PROVIDER,
    display_name=DISPLAY_NAME,
    description="Use API credits or your subscription in verified Tinfoil enclaves",
    # An empty pool then fails resolution. Never TINFOIL_API_KEY, which would seed an API key into this pool.
    env_vars=TOKEN_ENV,
    auth_type="oauth_external",
    registry_auth_type="api_key",
    auth_handler=subscription_auth,
    refresh_credential=pkce_refresh_credential(SUBSCRIPTION_OAUTH),
    picker_after="tinfoil",
    registry_after="tinfoil",
    **shared_settings(),
)
# Set after construction because Hermes 0.23 has none of these fields. Tinfoil rotates the refresh token on
# every renewal.
SUBSCRIPTION_PROFILE.strict_client = True
SUBSCRIPTION_PROFILE.secret_env_vars = TOKEN_ENV
SUBSCRIPTION_PROFILE.single_use_refresh_token = True
SUBSCRIPTION_PROFILE.proactive_refresh_margin_seconds = PROACTIVE_REFRESH_MARGIN_SECONDS
