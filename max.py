"""The ``tinfoil-oauth`` profile: Tinfoil Max sign-in, served through the same verified transport as ``tinfoil``."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from hermes_cli.auth_oauth_pkce_plugin import OAuthPKCEConfig, pkce_auth_handler, pkce_refresh_credential

from .guard import GUARD
from .provider import TinfoilProfile, print_status, shared_settings

# Sign-in and renewal talk to api.tinfoil.sh directly; requests made with the token use the verified transport.
MAX_OAUTH = OAuthPKCEConfig(
    client_id="oauthc_tinfoil_hermes",
    authorize_url="https://dash.tinfoil.sh/oauth/authorize",
    token_url="https://api.tinfoil.sh/oauth/token",
    allowed_hosts=("api.tinfoil.sh",),
    redirect_path="/oauth/callback",
    scopes=("inference:api", "offline_access"),
    label="Tinfoil Max",
)
_max_pkce = pkce_auth_handler(MAX_OAUTH)


def max_auth(action: str, args: Any) -> bool:
    """Tinfoil Max sign-in, renewal and logout are Hermes's PKCE flow; ``status`` also verifies the enclave."""
    handled = _max_pkce(action, args)
    if action == "status":
        print_status(GUARD.verify_now())
        return True
    return handled


@dataclass
class TinfoilMaxProfile(TinfoilProfile):
    def get_usage_cost(self, model: str, usage: Any) -> Any | None:
        from agent.usage_pricing import CostResult

        return CostResult(amount_usd=Decimal(0), status="included", source="none", label="included")


# Its own profile, not a second credential on `tinfoil`: Hermes rotates within a pool, so an ended Max sign-in
# would silently switch to the API key's billing. Not `tinfoil-max`, which the proxy-based Max plugin registers.
MAX_PROFILE = TinfoilMaxProfile(
    name="tinfoil-oauth",
    display_name="Tinfoil Max",
    description="Tinfoil Max — your subscription, in verified hardware enclaves",
    # An empty pool then fails resolution. Never TINFOIL_API_KEY, which would seed an API key into this pool.
    env_vars=("TINFOIL_MAX_ACCESS_TOKEN",),
    auth_type="oauth_external",
    registry_auth_type="api_key",
    auth_handler=max_auth,
    refresh_credential=pkce_refresh_credential(MAX_OAUTH),
    picker_after="tinfoil",
    registry_after="tinfoil",
    **shared_settings(),
)
# Set after construction because Hermes 0.23 has none of these fields. Tinfoil rotates the refresh token on
# every renewal.
MAX_PROFILE.strict_client = True
MAX_PROFILE.secret_env_vars = ("TINFOIL_MAX_ACCESS_TOKEN",)
MAX_PROFILE.single_use_refresh_token = True
