"""
Tests for Phase 4.2 Governed DuckDB Data Analytics & Local SVG Charts:
- CSV, XLSX, Parquet registration & profiling
- Read-only SELECT / WITH queries, row limits & truncation
- Security tests against SQL injection, stacked queries, DDL/DML,
  external file access (`read_csv`, `COPY`, `ATTACH`, `PRAGMA`), and workspace escape
- Local accessible SVG chart generation (bar, line, kpi) with XSS escaping
"""

from __future__ import annotations

from pathlib import Path
import pytest

from ada.knowledge.analytics import AnalyticsEngine, AnalyticsSecurityError, validate_readonly_sql
from ada.knowledge.charts import build_chart
from ada.knowledge.security import KnowledgeSecurityError
from ada.knowledge.store import KnowledgeStore


def test_register_and_query_csv_xlsx_parquet_and_build_svg_chart(tmp_path: Path):
    import openpyxl
    import pyarrow as pa
    import pyarrow.parquet as pq

    (tmp_path / "sales.csv").write_text(
        "region,revenue,units\nNorth,1200,10\nSouth,2400,20\nNorth,800,5\n",
        encoding="utf-8",
    )
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["region", "target"])
    ws.append(["North", 1500])
    ws.append(["South", 2000])
    wb.save(str(tmp_path / "targets.xlsx"))

    pq.write_table(pa.table({"region": ["North", "South"], "tier": ["A", "B"]}), str(tmp_path / "tiers.parquet"))

    store = KnowledgeStore(tmp_path / ".ada" / "knowledge" / "knowledge.sqlite3")
    engine = AnalyticsEngine(tmp_path, store)

    ds_csv = engine.register_dataset("sales.csv")
    ds_xlsx = engine.register_dataset("targets.xlsx")
    ds_pq = engine.register_dataset("tiers.parquet")

    assert ds_csv.name == "sales"
    assert ds_csv.row_count == 3
    assert ds_xlsx.row_count == 2
    assert ds_pq.row_count == 2

    # Analytical JOIN across CSV + XLSX + Parquet in DuckDB
    res = engine.query(
        """
        SELECT s.region, SUM(s.revenue) AS total_rev, t.target, p.tier
        FROM sales s
        JOIN targets t ON s.region = t.region
        JOIN tiers p ON s.region = p.region
        GROUP BY s.region, t.target, p.tier
        ORDER BY total_rev DESC
        """
    )
    assert res.columns == ["region", "total_rev", "target", "tier"]
    assert res.row_count == 2
    assert res.rows[0][0] == "South"
    assert res.rows[0][1] == 2400

    # Local SVG chart generation (bar, line, kpi)
    chart_bar = build_chart(res, chart_type="bar", x_field="region", y_field="total_rev", title="Revenue <by> Region")
    assert "<svg" in chart_bar.svg
    assert "Revenue &lt;by&gt; Region" in chart_bar.svg  # XSS escaped
    assert "South" in chart_bar.svg

    chart_line = build_chart(res, chart_type="line", x_field="region", y_field="total_rev")
    assert "<polyline" in chart_line.svg

    chart_kpi = build_chart(res, chart_type="kpi", x_field="region", y_field="total_rev")
    assert "2,400.00" in chart_kpi.svg


def test_analytics_enforces_row_truncation_limit(tmp_path: Path):
    rows = ["id,val"] + [f"{i},{i * 2}" for i in range(25)]
    (tmp_path / "nums.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")

    store = KnowledgeStore(tmp_path / ".ada" / "knowledge" / "knowledge.sqlite3")
    engine = AnalyticsEngine(tmp_path, store, max_rows=5)
    engine.register_dataset("nums.csv")

    res = engine.query("SELECT * FROM nums ORDER BY id")
    assert res.row_count == 5
    assert res.truncated is True


@pytest.mark.parametrize(
    "bad_sql",
    [
        "DROP TABLE sales",
        "DELETE FROM sales",
        "INSERT INTO sales VALUES ('X', 1, 1)",
        "UPDATE sales SET revenue = 0",
        "SELECT * FROM sales; DROP TABLE sales",
        "SELECT * FROM read_csv_auto('/etc/passwd')",
        "SELECT * FROM read_parquet('secret.parquet')",
        "COPY sales TO 'leak.csv'",
        "ATTACH 'other.db' AS o",
        "PRAGMA version",
        "INSTALL httpfs",
        "/* sneaky */ DROP TABLE sales",
    ],
)
def test_analytics_blocks_sql_injection_and_sandbox_escapes(bad_sql: str):
    with pytest.raises(AnalyticsSecurityError):
        validate_readonly_sql(bad_sql)


def test_analytics_blocks_sensitive_and_traversal_datasets(tmp_path: Path):
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    store = KnowledgeStore(tmp_path / ".ada" / "knowledge" / "knowledge.sqlite3")
    engine = AnalyticsEngine(tmp_path, store)

    with pytest.raises(KnowledgeSecurityError):
        engine.register_dataset("../outside.csv")

    with pytest.raises(KnowledgeSecurityError):
        engine.register_dataset(".env")
