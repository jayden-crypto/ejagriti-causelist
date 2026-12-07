"""Error hierarchy.

The split matters for retries:

* ``NetworkError`` and ``ServerError`` (5xx) and ``RateLimited`` (429) are
  *retryable*: the request was fine, the network or the portal was not.
* ``ClientError`` (4xx) means *we* sent something wrong. Retrying would only
  repeat the mistake, so it is raised immediately.
* ``PortalRefused`` (403) is a 4xx the portal uses to block a client. It is
  never retried or worked around.
* ``SchemaError`` means the portal answered but not in the shape we know. Fail
  loudly rather than return half-parsed data.
"""

from __future__ import annotations


class EJagritiError(Exception):
    """Base class for everything this package raises."""


class RetryableError(EJagritiError):
    """A failure worth trying again."""


class NetworkError(RetryableError):
    """Connection failed, DNS failed, or the request timed out."""


class ServerError(RetryableError):
    """The portal returned 5xx."""

    def __init__(self, status: int, message: str = ""):
        super().__init__(f"portal returned HTTP {status}: {message}".rstrip(": "))
        self.status = status


class RateLimited(RetryableError):
    """The portal returned 429."""

    def __init__(self, retry_after: float | None = None):
        super().__init__("portal returned HTTP 429 (rate limited)")
        self.retry_after = retry_after


class ClientError(EJagritiError):
    """The portal rejected our request with 4xx: our fault, not retried."""

    def __init__(self, status: int, message: str):
        super().__init__(f"portal rejected the request (HTTP {status}): {message}")
        self.status = status
        self.portal_message = message


class PortalRefused(ClientError):
    """HTTP 403. The portal is refusing this client. We stop; we never evade."""

    def __init__(self, message: str = "403 Forbidden"):
        super().__init__(403, message)


class UnknownCommission(EJagritiError):
    """The commission id or name is not in the portal's directory."""


class SchemaError(EJagritiError):
    """The response did not have the shape this client was built against."""
