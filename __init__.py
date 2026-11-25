"""Tinfoil for Hermes Agent: private inference in hardware enclaves that the plugin verifies before sending."""

from providers import register_provider

from .provider import PROFILE

register_provider(PROFILE)
