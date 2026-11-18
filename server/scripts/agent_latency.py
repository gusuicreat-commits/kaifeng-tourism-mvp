"""Run from server: ../.venv/bin/python -m scripts.agent_latency (uses BL_DATABASE_URL)."""

import json
import os

from sqlalchemy import create_engine, text


HOURLY_LATENCY = text("""
    SELECT date_trunc('hour', call.started_at AT TIME ZONE 'UTC') AS hour_utc,
           count(*) AS calls,
           percentile_cont(ARRAY[0.5, 0.9, 0.95, 0.99]) WITHIN GROUP (ORDER BY call.first_token_ms) AS first_token_ms,
           percentile_cont(ARRAY[0.5, 0.9, 0.95, 0.99]) WITHIN GROUP (ORDER BY call.latency_ms) AS total_ms,
           count(*) FILTER (WHERE call.status IN ('first_token_timeout', 'stall_timeout')) AS timeouts,
           count(*) FILTER (WHERE call.status = 'budget_cut') AS budget_cuts,
           count(*) FILTER (WHERE call.status = 'output_cap') AS output_caps,
           count(*) FILTER (WHERE call.retry) AS retries
    FROM agent_turns
    CROSS JOIN LATERAL jsonb_to_recordset(agent_turns.model_calls)
        AS call(started_at timestamptz, first_token_ms integer, latency_ms integer, status text, retry boolean)
    GROUP BY hour_utc
    ORDER BY hour_utc
""")


def hourly_latency(connection):
    result = []
    for row in connection.execute(HOURLY_LATENCY).mappings():
        counts = dict(row)
        counts["hour_utc"] = counts["hour_utc"].isoformat() + "Z"
        for metric in ("first_token_ms", "total_ms"):
            counts[metric] = dict(zip(("p50", "p90", "p95", "p99"), row[metric], strict=True)) if row[metric] else None
        result.append(counts)
    return result


def main():
    database_url = os.environ.get("BL_DATABASE_URL")
    if not database_url:
        raise SystemExit("Set BL_DATABASE_URL to the database to inspect.")
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            print(json.dumps(hourly_latency(connection), indent=2))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
