"""Redis connection errors."""


class RedisConfigError(ValueError):
    """Raised when an invalid Redis DB index is requested."""


class RedisConnectionError(RuntimeError):
    """Raised when Redis cannot be reached or authenticated."""
