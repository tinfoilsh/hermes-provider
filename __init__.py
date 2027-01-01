"""Tinfoil for Hermes Agent: private inference in hardware enclaves that the plugin verifies before sending."""

import logging
from pathlib import Path

from pm.plugin_declarations import manifest_version_error, read_native_manifest
from providers import register_provider

from .provider import PROFILE

# Model-provider discovery can import a manually installed plugin without running the installer.
_manifest = read_native_manifest(Path(__file__).with_name("plugin.yaml"))
if _error := manifest_version_error(_manifest, PROFILE.name):
    raise ImportError(_error)

register_provider(PROFILE)

# Max sign-in relies on a Hermes-internal module; if a Hermes release moves it, keep the API-key provider.
try:
    from .subscription import SUBSCRIPTION_PROFILE
except ImportError as err:
    logging.getLogger("tinfoil.hermes").warning("tinfoil: browser sign-in is unavailable: %s", err)
else:
    register_provider(SUBSCRIPTION_PROFILE)
