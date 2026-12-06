{{
    config(
        materialized='view'
    )
}}

SELECT
    run_id,
    run_date,
    started_at_local,
    finished_at_local,
    FORMAT_DATETIME('%Y-%m-%d %H:%M:%S', started_at_local) AS started_at_formatted,
    started_at_utc,
    finished_at_utc,
    pipeline_name,
    source_name,
    layer,
    trigger_type,
    status,
    CASE WHEN status = 'SUCCESS' THEN 1 ELSE 0 END AS is_success,
    CASE WHEN status = 'FAILED' THEN 1 ELSE 0 END AS is_failed,
    duration_sec,
    records_fetched,
    records_loaded,
    error_message,
    metadata_json
FROM {{ ref('stg_pipeline__run_logs') }}
ORDER BY started_at_utc DESC
