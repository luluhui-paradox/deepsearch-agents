"""Shared SQLAlchemy declarative base for business models."""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Base class for all application business tables."""
