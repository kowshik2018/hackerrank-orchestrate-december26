"""Read-only SQLite repository layer.

All queries are parameterized. Connections are opened read-only.
Every returned record preserves its actual source IDs.
"""
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from code.config import DATASET_DIR

DB_FILES = {
    "case_scopes": "case_scopes.sqlite",
    "ad_limits": "ad_limits.sqlite",
    "ads": "ads.sqlite",
    "delivery": "delivery_report.sqlite",
    "outcome": "outcome_reports.sqlite",
    "secondary": "secondary_reports.sqlite",
    "ab_tests": "ab_tests.sqlite",
    "video_segments": "video_segment_metrics.sqlite",
}


class RepositoryError(Exception):
    pass


class Repository:
    def __init__(self, dataset_dir: Path = DATASET_DIR):
        self.dataset_dir = Path(dataset_dir)
        self._checked = False

    def _uri(self, name: str) -> str:
        fname = DB_FILES.get(name)
        if not fname:
            raise RepositoryError(f"Unknown database: {name}")
        path = self.dataset_dir / fname
        if not path.exists():
            raise RepositoryError(f"Database file missing: {path}")
        return f"file:{path.as_posix()}?mode=ro"

    @contextmanager
    def connect(self, name: str):
        try:
            conn = sqlite3.connect(self._uri(name), uri=True)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
            finally:
                conn.close()
        except sqlite3.Error as e:
            raise RepositoryError(f"SQLite error in {name}: {e}") from e

    def query(self, name: str, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        with self.connect(name) as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def query_one(self, name: str, sql: str, params: tuple = ()) -> dict[str, Any] | None:
        rows = self.query(name, sql, params)
        return rows[0] if rows else None

    def verify_schema(self) -> dict[str, list[str]]:
        """Return table -> columns for every database. Call once at startup."""
        result = {}
        for name in DB_FILES:
            tables = self.query(
                name,
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'",
            )
            cols = {}
            for t in tables:
                info = self.query(name, f"PRAGMA table_info({t['name']})")
                cols[t["name"]] = [c["name"] for c in info]
            result[name] = list(cols.keys())
        self._checked = True
        return result

    # ---- typed accessors -------------------------------------------------

    def get_request_context(self, case_id: str) -> dict | None:
        return self.query_one("case_scopes", "SELECT * FROM case_scopes WHERE case_id = ?", (case_id,))

    def get_case_scopes(self, case_id: str) -> list[dict]:
        return self.query("case_scopes", "SELECT * FROM case_scopes WHERE case_id = ? ORDER BY scope_id", (case_id,))

    def get_ads(self, campaign_id: str) -> list[dict]:
        return self.query("ads", "SELECT * FROM ads WHERE campaign_id = ? ORDER BY ad_id", (campaign_id,))

    def get_ad(self, ad_id: str) -> dict | None:
        return self.query_one("ads", "SELECT * FROM ads WHERE ad_id = ?", (ad_id,))

    def get_deliveries_for_scopes(self, scope_ids: list[str]) -> list[dict]:
        if not scope_ids:
            return []
        ph = ",".join("?" * len(scope_ids))
        return self.query(
            "delivery",
            f"SELECT * FROM delivery_report WHERE scope_id IN ({ph}) ORDER BY scope_id, delivery_date, delivery_id",
            tuple(scope_ids),
        )

    def get_delivery(self, delivery_id: str) -> dict | None:
        return self.query_one("delivery", "SELECT * FROM delivery_report WHERE delivery_id = ?", (delivery_id,))

    def get_outcomes_for_deliveries(self, delivery_ids: list[str]) -> list[dict]:
        if not delivery_ids:
            return []
        ph = ",".join("?" * len(delivery_ids))
        return self.query(
            "outcome",
            f"SELECT * FROM outcome_reports WHERE delivery_id IN ({ph}) ORDER BY delivery_id, event, reported_on, report_id",
            tuple(delivery_ids),
        )

    def get_secondary_for_deliveries(self, delivery_ids: list[str]) -> list[dict]:
        if not delivery_ids:
            return []
        ph = ",".join("?" * len(delivery_ids))
        return self.query(
            "secondary",
            f"SELECT * FROM secondary_reports WHERE delivery_id IN ({ph}) ORDER BY delivery_id, metric, reported_on, report_id",
            tuple(delivery_ids),
        )

    def get_ad_limits(self, scope_ids: list[str], ad_ids: list[str] | None = None) -> list[dict]:
        if not scope_ids:
            return []
        ph = ",".join("?" * len(scope_ids))
        sql = f"SELECT * FROM ad_limits WHERE scope_id IN ({ph})"
        params: list = list(scope_ids)
        if ad_ids:
            ph2 = ",".join("?" * len(ad_ids))
            sql += f" AND ad_id IN ({ph2})"
            params += list(ad_ids)
        return self.query("ad_limits", sql + " ORDER BY limit_id", tuple(params))

    def get_ab_tests(self) -> list[dict]:
        return self.query("ab_tests", "SELECT * FROM ab_tests ORDER BY comparison_id, arm_id, delivery_id")

    def get_video_segments(self, delivery_ids: list[str]) -> list[dict]:
        if not delivery_ids:
            return []
        ph = ",".join("?" * len(delivery_ids))
        return self.query(
            "video_segments",
            f"SELECT * FROM video_segment_metrics WHERE delivery_id IN ({ph}) ORDER BY delivery_id, segment_start_ms",
            tuple(delivery_ids),
        )


repository = Repository()
