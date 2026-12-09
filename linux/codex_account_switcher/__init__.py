"""Linux port of Codex Account Switcher.

The port keeps the account registry, isolated credential snapshots, usage
cache, subscription cache, and reset log compatible with the Swift core.
Only the platform integration differs: Codex Desktop is not part of the
Linux target, so switching never terminates or relaunches a desktop app.
"""

__version__ = "0.1.0"

APP_NAME = "Codex Account Switcher"
APP_ID = "codex-account-switcher"


class SwitcherError(Exception):
    """Base class for errors that are safe to show to the user."""


class CredentialError(SwitcherError):
    pass


class StoreError(SwitcherError):
    pass


class SwitchError(SwitcherError):
    pass


class CodexUnavailableError(SwitcherError):
    pass


class UsageUnavailableError(SwitcherError):
    pass


class SubscriptionError(SwitcherError):
    pass
