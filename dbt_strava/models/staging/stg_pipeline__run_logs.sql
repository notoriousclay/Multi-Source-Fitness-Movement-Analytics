{{ config(materialized='view') }}

WITH raw_logs AS (
    SELECT
        run_id,
        pipeline_name,
        source_name,
        layer,
        trigger_type,
        UPPER(status) AS status,
        CAST(started_at AS TIMESTAMP) AS started_at_utc,
        CAST(finished_at AS TIMESTAMP) AS finished_at_utc,
        DATETIME(CAST(started_at AS TIMESTAMP), 'Asia/Hong_Kong') AS started_at_local,
        DATETIME(CAST(finished_at AS TIMESTAMP), 'Asia/Hong_Kong') AS finished_at_local,
        DATE(CAST(started_at AS TIMESTAMP), 'Asia/Hong_Kong') AS run_date,
        COALESCE(CAST(duration_sec AS FLOAT64), 0.0) AS duration_sec,
        COALESCE(CAST(records_fetched AS INT64), 0) AS records_fetched,
        COALESCE(CAST(records_loaded AS INT64), 0) AS records_loaded,
        error_message,
        metadata_json
    FROM {{ source('strava_raw', 'pipeline_run_logs') }}
    WHERE run_id IS NOT NULL
    QUALIFY ROW_NUMBER() OVER (PARTITION BY run_id ORDER BY finished_at DESC) = 1
)

SELECT * FROM raw_logs
