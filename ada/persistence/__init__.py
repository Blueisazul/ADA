# DEPRECATED (ADA 0.2/0.3 legacy persistence): canonical session persistence is `ada.sessions.sqlite.SQLiteSessionStore`.
from ada.persistence.store import (
    SCHEMA_VERSION, PersistenceError, IncompatibleSchemaError, PersistenceCorruptionError,
    SQLitePersistenceStore
)
