"""Error surface for direct Meta Muse transport."""


class MuseDirectError(RuntimeError):
    """A transport or protocol failure while talking to Meta Muse."""

class MuseAuthError(MuseDirectError):
    """The stored Muse cookie is missing, expired or rejected."""

class MuseRateLimitError(MuseDirectError):
    """Meta 返回 429 限流：保留 Cookie/登录状态，稍后重试。"""

class MuseChallengeError(MuseDirectError):
    """Meta/Cloudflare 返回验证挑战或非预期 HTML：保留 Cookie/登录状态。"""

class MuseTimeoutError(MuseDirectError):
    """No reply arrived within the idle/absolute wait budget.

    The Muse session may still be working in the background, so callers
    must not resend the prompt or report the run as failed.
    """


class MuseCancelledError(MuseDirectError):
    """The active generation run was manually cancelled by the operator."""

class MuseMailDisabledError(MuseDirectError):
    """Meta has not enabled Muse Mail for this account."""

class MuseMailMissingError(MuseDirectError):
    """Muse Mail is enabled for the account but no mailbox was created yet."""


__all__ = [
    "MuseDirectError",
    "MuseAuthError",
    "MuseRateLimitError",
    "MuseChallengeError",
    "MuseCancelledError",
    "MuseTimeoutError",
    "MuseMailDisabledError",
    "MuseMailMissingError",
]
