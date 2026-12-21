"""What an edit of the configuration file can fail with."""

from __future__ import annotations


class ConfigStoreError(ValueError):
    """The config file cannot be edited as asked."""


class ConfigConflictError(ConfigStoreError):
    """The file changed since it was read."""
