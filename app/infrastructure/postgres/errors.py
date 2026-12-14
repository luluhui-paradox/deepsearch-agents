"""PostgreSQL connection errors."""


class PostgresConnectionError(RuntimeError):
    """Raised when PostgreSQL cannot be reached or authenticated."""


class PostgresCheckpointerError(RuntimeError):
    """Raised when the LangGraph PostgreSQL checkpointer is unavailable."""
