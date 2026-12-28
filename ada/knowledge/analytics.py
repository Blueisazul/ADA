"""
Governed Read-Only DuckDB Analytics Engine for ADA Data & Knowledge AI (Phase 4.2).
Enforces:
- Strictly read-only SQL (SELECT / WITH ... SELECT only; stacked statements blocked)
- Catalog-only dataset isolation (arbitrary file functions & external access disabled)
- DuckDB `SET enable_external_access = false` and `SET memory_limit` before user SQL
- Row limit, execution timeout via `conn.interrupt()`, and workspace PathPolicy confinement.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import hashlib
from pathlib import Path
import re
import threading
import time
from typing import Any, Dict, List, Optional

from ada.knowledge.models import DatasetRecord, QueryResult
from ada.knowledge.security import KnowledgeSecurityError, validate_knowledge_path
from ada.knowledge.store import KnowledgeStore

SUPPORTED_DATASET_EXTENSIONS = frozenset({".csv", ".xlsx", ".parquet", ".json"})

_FORBIDDEN_SQL_KEYWORDS = re.compile(
    r"\b("
    r"INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|TRUNCATE|"
    r"COPY|ATTACH|DETACH|INSTALL|LOAD|EXPORT|IMPORT|PRAGMA|"
    r"CALL|SET|RESET|EXEC|EXECUTE|VACUUM|CHECKPOINT|"
    r"READ_CSV|READ_CSV_AUTO|READ_PARQUET|READ_JSON|READ_JSON_AUTO|"
    r"READ_TEXT|READ_BLOB|GLOB|HTTPFS|SQLITE_SCAN|POSTGRES_SCAN|MYSQL_SCAN|"
    r"DUCKDB_SECRETS|CREATE_SECRET|SYSTEM|SHELL"
    r")\b",
    re.IGNORECASE,
)


class AnalyticsSecurityError(KnowledgeSecurityError):
    """Raised when a SQL query violates read-only or sandbox governance rules."""


def _strip_sql_comments(sql: str) -> str:
    no_block = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    no_line = re.sub(r"--[^\r\n]*", " ", no_block)
    return no_line.strip()


def validate_readonly_sql(sql: str) -> str:
    """
    Validates that `sql` is a single read-only SELECT / WITH query without
    mutating keywords, stacked queries, or external file-reading functions.
    """
    if not sql or not isinstance(sql, str) or not sql.strip():
        raise AnalyticsSecurityError("SQL query cannot be empty")

    cleaned = _strip_sql_comments(sql)
    if not cleaned:
        raise AnalyticsSecurityError("SQL query cannot be empty after stripping comments")

    # Allow at most one optional trailing semicolon; reject stacked statements
    body = cleaned[:-1].strip() if cleaned.endswith(";") else cleaned
    # Remove single-quoted string literals before checking for semicolons/keywords
    unquoted = re.sub(r"'(?:''|[^'])*'", "''", body)
    if ";" in unquoted:
        raise AnalyticsSecurityError("Multiple stacked SQL statements are prohibited")

    first_word_match = re.match(r"^\s*([A-Za-z]+)\b", unquoted)
    if not first_word_match or first_word_match.group(1).upper() not in ("SELECT", "WITH"):
        raise AnalyticsSecurityError("Only read-only SELECT or WITH queries are permitted")

    forbidden = _FORBIDDEN_SQL_KEYWORDS.search(unquoted)
    if forbidden:
        raise AnalyticsSecurityError(
            f"Prohibited SQL keyword/function '{forbidden.group(1).upper()}' rejected by read-only policy"
        )

    return body


def _sanitize_dataset_name(raw_name: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_]+", "_", (raw_name or "").strip().lower()).strip("_")
    if not clean:
        clean = "dataset"
    if clean[0].isdigit():
        clean = f"ds_{clean}"
    return clean[:63]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _json_safe_value(val: Any) -> Any:
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    return str(val)


def _load_file_into_duckdb(conn: Any, table_name: str, file_path: Path, fmt: str) -> None:
    """Loads a validated workspace file into an in-memory DuckDB table BEFORE locking external access."""
    safe_table = _sanitize_dataset_name(table_name)
    posix_path = str(file_path).replace("'", "''")

    if fmt == "csv":
        conn.execute(f"CREATE TABLE \"{safe_table}\" AS SELECT * FROM read_csv_auto('{posix_path}')")
    elif fmt == "parquet":
        conn.execute(f"CREATE TABLE \"{safe_table}\" AS SELECT * FROM read_parquet('{posix_path}')")
    elif fmt == "json":
        conn.execute(f"CREATE TABLE \"{safe_table}\" AS SELECT * FROM read_json_auto('{posix_path}')")
    elif fmt == "xlsx":
        import pandas as pd
        df = pd.read_excel(str(file_path), engine="openpyxl")
        conn.register("_ada_xlsx_tmp", df)
        conn.execute(f'CREATE TABLE "{safe_table}" AS SELECT * FROM _ada_xlsx_tmp')
        conn.unregister("_ada_xlsx_tmp")
    else:
        raise ValueError(f"Unsupported dataset format: {fmt}")


class AnalyticsEngine:
    """
    Governed DuckDB local analytics engine over cataloged workspace datasets.
    """

    def __init__(
        self,
        workspace_root: Path,
        store: KnowledgeStore,
        *,
        memory_limit: str = "256MB",
        max_rows: int = 1000,
        timeout_seconds: float = 10.0,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.store = store
        self.memory_limit = memory_limit
        self.max_rows = max_rows
        self.timeout_seconds = timeout_seconds

    @staticmethod
    def _import_duckdb() -> Any:
        try:
            import duckdb
            return duckdb
        except ImportError as err:
            raise RuntimeError(
                "DuckDB analytics requires optional `[data]` dependencies. "
                "Install with: pip install -e '.[data]'"
            ) from err

    def register_dataset(self, path: str, *, name: Optional[str] = None) -> DatasetRecord:
        """
        Validates, profiles, and registers a workspace CSV/XLSX/Parquet/JSON file
        in the governed dataset catalog.
        """
        resolved = validate_knowledge_path(self.workspace_root, path, must_exist=True)
        ext = resolved.suffix.lower()
        if ext not in SUPPORTED_DATASET_EXTENSIONS:
            raise ValueError(
                f"Unsupported dataset extension '{ext}'. Supported: {sorted(SUPPORTED_DATASET_EXTENSIONS)}"
            )
        fmt = ext.lstrip(".")
        rel_path = resolved.relative_to(self.workspace_root).as_posix()
        ds_name = _sanitize_dataset_name(name or resolved.stem)
        ds_id = f"ds_{hashlib.sha256(rel_path.encode('utf-8')).hexdigest()[:10]}"
        file_sha = _sha256_file(resolved)

        duckdb = self._import_duckdb()
        conn = duckdb.connect(":memory:")
        try:
            _load_file_into_duckdb(conn, ds_name, resolved, fmt)
            row_count = int(conn.execute(f'SELECT COUNT(*) FROM "{ds_name}"').fetchone()[0])
            desc_rows = conn.execute(f'DESCRIBE "{ds_name}"').fetchall()
            columns: List[Dict[str, Any]] = []
            col_profiles: Dict[str, Any] = {}
            for col_info in desc_rows:
                col_name = str(col_info[0])
                col_type = str(col_info[1])
                safe_col = col_name.replace('"', '""')
                stats = conn.execute(
                    f'SELECT COUNT(*) - COUNT("{safe_col}"), COUNT(DISTINCT "{safe_col}"), '
                    f'MIN("{safe_col}"), MAX("{safe_col}") FROM "{ds_name}"'
                ).fetchone()
                null_count = int(stats[0]) if stats[0] is not None else 0
                distinct_count = int(stats[1]) if stats[1] is not None else 0
                col_entry = {
                    "name": col_name,
                    "type": col_type,
                    "null_count": null_count,
                    "distinct_count": distinct_count,
                    "min": _json_safe_value(stats[2]),
                    "max": _json_safe_value(stats[3]),
                }
                columns.append(col_entry)
                col_profiles[col_name] = col_entry

            sample_cur = conn.execute(f'SELECT * FROM "{ds_name}" LIMIT 5')
            sample_rows = [[_json_safe_value(v) for v in r] for r in sample_cur.fetchall()]
        finally:
            conn.close()

        record = DatasetRecord(
            dataset_id=ds_id,
            name=ds_name,
            source_path=rel_path,
            sha256=file_sha,
            format=fmt,
            row_count=row_count,
            columns=columns,
            profile={"columns": col_profiles, "sample_rows": sample_rows},
            created_at=time.time(),
        )
        self.store.upsert_dataset(record)
        return record

    def query(
        self,
        sql: str,
        *,
        max_rows: Optional[int] = None,
        timeout_seconds: Optional[float] = None,
    ) -> QueryResult:
        """
        Executes a strictly read-only SQL query over cataloged workspace datasets only.
        Locks DuckDB with `SET enable_external_access = false` before running user SQL.
        """
        clean_sql = validate_readonly_sql(sql)
        eff_max_rows = max(1, min(int(max_rows or self.max_rows), 5000))
        eff_timeout = max(0.2, min(float(timeout_seconds or self.timeout_seconds), 60.0))

        datasets = self.store.list_datasets()
        if not datasets:
            raise ValueError("No datasets are registered in the analytics catalog.")

        duckdb = self._import_duckdb()
        conn = duckdb.connect(":memory:")
        started = time.monotonic()
        timer: Optional[threading.Timer] = None
        loaded_names: List[str] = []

        try:
            conn.execute(f"SET memory_limit='{self.memory_limit}'")
            conn.execute("SET threads=2")

            # Load ONLY cataloged, workspace-confined datasets into memory
            for ds in datasets:
                resolved = validate_knowledge_path(self.workspace_root, ds.source_path, must_exist=True)
                _load_file_into_duckdb(conn, ds.name, resolved, ds.format)
                loaded_names.append(ds.name)

            # Lock down DuckDB engine before executing any user-supplied SQL
            conn.execute("SET enable_external_access=false")

            timer = threading.Timer(eff_timeout, conn.interrupt)
            timer.daemon = True
            timer.start()

            cursor = conn.execute(clean_sql)
            columns = [desc[0] for desc in (cursor.description or [])]
            fetched = cursor.fetchmany(eff_max_rows + 1)
            truncated = len(fetched) > eff_max_rows
            rows = [[_json_safe_value(v) for v in r] for r in fetched[:eff_max_rows]]
            duration_ms = (time.monotonic() - started) * 1000.0

            return QueryResult(
                sql=clean_sql,
                columns=columns,
                rows=rows,
                row_count=len(rows),
                truncated=truncated,
                duration_ms=duration_ms,
                dataset_names=loaded_names,
            )
        except Exception as err:
            msg = str(err)
            if "interrupt" in msg.lower():
                raise TimeoutError(f"SQL query exceeded timeout of {eff_timeout:g}s") from err
            raise
        finally:
            if timer is not None:
                timer.cancel()
            conn.close()
