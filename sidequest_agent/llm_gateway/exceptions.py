class ProviderError(Exception):
    """Base exception for all provider-related errors."""
    pass

class RetryableError(ProviderError):
    """Errors that allow the gateway to trigger a failover/fallback (e.g., rate limits, connection drops)."""
    pass

class NonRetryableError(ProviderError):
    """Permanent or client-side errors that should fail fast without fallback (e.g., invalid API keys, bad requests)."""
    pass