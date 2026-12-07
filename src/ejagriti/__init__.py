"""Typed client for e-Jagriti's public cause-list API (Indian consumer commissions)."""

from .client import DEFAULT_USER_AGENT, Client, tomorrow_ist
from .errors import (
    ClientError,
    EJagritiError,
    NetworkError,
    PortalRefused,
    RateLimited,
    RetryableError,
    SchemaError,
    ServerError,
    UnknownCommission,
)
from .models import CaseNumber, Commission, CourtCauseList, ListedCase, SearchResult

__all__ = [
    "DEFAULT_USER_AGENT",
    "CaseNumber",
    "Client",
    "ClientError",
    "Commission",
    "CourtCauseList",
    "EJagritiError",
    "ListedCase",
    "NetworkError",
    "PortalRefused",
    "RateLimited",
    "RetryableError",
    "SchemaError",
    "SearchResult",
    "ServerError",
    "UnknownCommission",
    "tomorrow_ist",
]
