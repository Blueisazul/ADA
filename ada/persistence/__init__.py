"""
ADA Persistence Package (Phase 12.8)
Provides local durable storage for Projects, Tasks, Plans, ServiceRequests,
ServiceResponses, and ServiceEvents across ADA restarts.
"""

from ada.persistence.base import (
    PersistenceStore,
    PersistenceError,
    IncompatibleSchemaError,
    PersistenceCorruptionError,
    SCHEMA_VERSION,
)
from ada.persistence.sqlite import SQLitePersistenceStore

__all__ = [
    "PersistenceStore",
    "SQLitePersistenceStore",
    "PersistenceError",
    "IncompatibleSchemaError",
    "PersistenceCorruptionError",
    "SCHEMA_VERSION",
]
