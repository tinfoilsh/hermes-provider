"""Tinfoil for Hermes Agent: private inference in hardware enclaves that the plugin verifies before sending."""

import logging

from providers import register_provider

from .provider import PROFILE

register_provider(PROFILE)

# Max sign-in relies on a Hermes-internal module; if a Hermes release moves it, keep the API-key provider.
try:
    from .subscription import SUBSCRIPTION_PROFILE
except ImportError as err:
    logging.getLogger("tinfoil.hermes").warning("tinfoil: subscription sign-in is unavailable: %s", err)
else:
    register_provider(SUBSCRIPTION_PROFILE)
