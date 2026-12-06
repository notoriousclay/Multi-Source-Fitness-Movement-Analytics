{{
    config(
        materialized='view'
    )
}}

WITH runs AS (
    SELECT * FROM {{ ref('fct_pipeline_runs') }}
),

agg_metrics AS (
    SELECT
        pipeline_name,
        ANY_VALUE(source_name) AS source_name,
        ANY_VALUE(layer) AS layer,
        COUNT(*) AS total_runs,
        SUM(is_success) AS successful_runs,
        SUM(is_failed) AS failed_runs,
        ROUND(SAFE_DIVIDE(SUM(is_success) * 100.0, COUNT(*)), 1) AS success_rate_pct,
        ROUND(AVG(duration_sec), 2) AS avg_duration_sec,
        SUM(records_fetched) AS total_records_fetched,
        SUM(records_loaded) AS total_records_loaded
    FROM runs
    GROUP BY pipeline_name
),

latest_run AS (
    SELECT
        pipeline_name,
        started_at_utc AS last_run_at_utc,
        started_at_local AS last_run_at_local,
        started_at_formatted AS last_run_formatted,
        status AS last_run_status,
        trigger_type AS last_trigger_type,
        duration_sec AS last_duration_sec,
        records_fetched AS last_records_fetched,
        records_loaded AS last_records_loaded,
        error_message AS last_error_message
    FROM runs
    QUALIFY ROW_NUMBER() OVER (PARTITION BY pipeline_name ORDER BY started_at_utc DESC) = 1
),

schedule_meta AS (
    SELECT 'strava_activities_sync' AS pipeline_name, 'Every 8 Hours (00:00, 08:00, 16:00 HKT)' AS expected_cadence, 10.0 AS max_healthy_hours UNION ALL
    SELECT 'google_fit_steps_sync', 'Every 8 Hours (00:00, 08:00, 16:00 HKT)', 10.0 UNION ALL
    SELECT 'dbt_analytics_build', 'Every 8 Hours (00:30, 08:30, 16:30 UTC)', 12.0 UNION ALL
    SELECT 'bq_scheduled_ai_session', 'Daily (16:00 UTC)', 28.0 UNION ALL
    SELECT 'bq_scheduled_ai_weekly', 'Weekly (Sun 16:00 UTC)', 176.0 UNION ALL
    SELECT 'bq_scheduled_ai_predictive', 'Weekly (Sun 16:30 UTC)', 176.0 UNION ALL
    SELECT 'bq_scheduled_ai_monthly', 'Monthly (Month-End 16:00 UTC)', 768.0 UNION ALL
    SELECT 'ai_coach_debrief', 'Event-Driven (Post-Run)', NULL UNION ALL
    SELECT 'ai_health_check', 'On-Demand / ACWR Alert', NULL UNION ALL
    SELECT 'telegram_webhook', 'Event-Driven (Webhook)', NULL
)

SELECT
    a.pipeline_name,
    a.source_name,
    a.layer,
    COALESCE(s.expected_cadence, 'Ad-hoc / Automated') AS expected_cadence,
    a.total_runs,
    a.successful_runs,
    a.failed_runs,
    a.success_rate_pct,
    a.avg_duration_sec,
    a.total_records_fetched,
    a.total_records_loaded,
    l.last_run_at_utc,
    l.last_run_at_local,
    l.last_run_formatted,
    l.last_run_status,
    l.last_trigger_type,
    l.last_duration_sec,
    l.last_records_fetched,
    l.last_records_loaded,
    l.last_error_message,
    ROUND(TIMESTAMP_DIFF(CURRENT_TIMESTAMP(), l.last_run_at_utc, MINUTE) / 60.0, 1) AS hours_since_last_run,
    CASE
        WHEN l.last_run_status = 'FAILED' THEN 'Critical (Last Run Failed)'
        WHEN s.max_healthy_hours IS NULL THEN 'Healthy (Event-Driven)'
        WHEN ROUND(TIMESTAMP_DIFF(CURRENT_TIMESTAMP(), l.last_run_at_utc, MINUTE) / 60.0, 1) <= s.max_healthy_hours THEN 'Healthy (On Schedule)'
        WHEN ROUND(TIMESTAMP_DIFF(CURRENT_TIMESTAMP(), l.last_run_at_utc, MINUTE) / 60.0, 1) <= s.max_healthy_hours * 1.5 THEN 'Warning (Delayed)'
        ELSE 'Stale (Missed Schedule)'
    END AS health_status
FROM agg_metrics a
LEFT JOIN latest_run l ON a.pipeline_name = l.pipeline_name
LEFT JOIN schedule_meta s ON a.pipeline_name = s.pipeline_name
ORDER BY l.last_run_at_utc DESC
