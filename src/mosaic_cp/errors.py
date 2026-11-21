from __future__ import annotations


class MosaicError(Exception):
    code = "MOSAIC_ERROR"


class WriteDisabledError(MosaicError):
    """Raised by every code path that would change an ad account."""

    code = "WRITE_DISABLED"


class TenantScopeError(MosaicError):
    code = "TENANT_SCOPE"


class ConnectorError(MosaicError):
    """Base for errors coming back from an ads platform connector."""

    code = "CONNECTOR_ERROR"
    retryable = False


class RateLimitedError(ConnectorError):  # HTTP 429 / RESOURCE_EXHAUSTED
    code = "RATE_LIMITED"
    retryable = True


class AuthExpiredError(ConnectorError):  # expired / revoked OAuth credentials
    code = "AUTH_EXPIRED"
    retryable = False


class TransientUpstreamError(ConnectorError):  # 5xx / timeouts
    code = "UPSTREAM_UNAVAILABLE"
    retryable = True


class DataValidationError(MosaicError):
    code = "DATA_VALIDATION"
