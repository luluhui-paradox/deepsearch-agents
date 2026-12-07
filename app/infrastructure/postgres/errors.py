"""PostgreSQL connection errors."""


class PostgresConnectionError(RuntimeError):
    """Raised when PostgreSQL cannot be reached or authenticated."""
