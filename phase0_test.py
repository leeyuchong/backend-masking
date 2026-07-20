from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, cast

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

THRESHOLD = 5
SEED_SQL_PATH = Path(__file__).with_name("phase0_seed.sql")
ENV_PATH = Path(__file__).with_name(".env")


load_dotenv(ENV_PATH)


def get_database_url() -> str:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise SystemExit(
            "Set DATABASE_URL in the environment or in .env before running this script."
        )
    return database_url


def load_seed_data(connection: psycopg.Connection[Any]) -> None:
    with connection.cursor() as cursor:
        cursor.execute(cast(Any, SEED_SQL_PATH.read_text()))


def query_masked_counts(
    connection: psycopg.Connection[Any],
    *,
    gender: str,
    min_date: str,
    level: str | None = None,
    threshold: int = THRESHOLD,
) -> list[dict[str, object]]:
    sql = """
        SELECT
          postal_code,
          CASE
                        WHEN COUNT(*) < %s THEN '<5'
            ELSE CAST(COUNT(*) AS TEXT)
          END AS count_display,
          MIN(x) AS x,
          MIN(y) AS y
        FROM person_events
        WHERE gender = %s
          AND event_date >= %s
    """
    params: list[object] = [threshold, gender, min_date]

    if level is not None:
        sql += "\n          AND level = %s"
        params.append(level)

    sql += "\n        GROUP BY postal_code\n        ORDER BY postal_code"

    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(sql, params)
        return list(cursor.fetchall())


def assert_phase_zero_behavior(
    filter_a_results: list[dict[str, object]],
    filter_b_results: list[dict[str, object]],
) -> None:
    by_postal_a = {row["postal_code"]: row for row in filter_a_results}
    by_postal_b = {row["postal_code"]: row for row in filter_b_results}

    assert by_postal_a["111111"]["count_display"] == "6"
    assert by_postal_b["111111"]["count_display"] == "<5"
    assert by_postal_a["333333"]["count_display"] == "5"
    assert by_postal_b["333333"]["count_display"] == "5"

    assert filter_a_results != filter_b_results

    masked_rows = [
        row
        for row in [*filter_a_results, *filter_b_results]
        if row["count_display"] == "<5"
    ]
    assert masked_rows, "expected at least one masked row"

    for row in masked_rows:
        assert row["count_display"] not in {"1", "2", "3", "4"}
        assert row["x"] is not None
        assert row["y"] is not None


def main() -> None:
    with psycopg.connect(get_database_url()) as connection:
        load_seed_data(connection)

        filter_a_results = query_masked_counts(
            connection,
            gender="F",
            min_date="2026-01-01",
        )
        filter_b_results = query_masked_counts(
            connection,
            gender="F",
            min_date="2026-01-01",
            level="S1",
        )

        assert_phase_zero_behavior(filter_a_results, filter_b_results)

    print("Filter A: gender = F, event_date >= 2026-01-01")
    print(json.dumps(filter_a_results, indent=2))
    print("\nFilter B: gender = F, level = S1, event_date >= 2026-01-01")
    print(json.dumps(filter_b_results, indent=2))


if __name__ == "__main__":
    main()
