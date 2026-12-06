import os
import json
import uuid
from datetime import datetime, timezone
from google.cloud import bigquery
from google.oauth2 import service_account

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

PIPELINE_SCHEDULES = {
    "ai_session_summary_results": ("bq_scheduled_ai_session", "BigQuery Scheduled Query", "In-Warehouse AI"),
    "ai_weekly_summary_results": ("bq_scheduled_ai_weekly", "BigQuery Scheduled Query", "In-Warehouse AI"),
    "ai_monthly_summary_results": ("bq_scheduled_ai_monthly", "BigQuery Scheduled Query", "In-Warehouse AI"),
    "ai_predictive_coaching_prescription": ("bq_scheduled_ai_predictive", "BigQuery Scheduled Query", "In-Warehouse AI"),
}


def _get_bq_client():
    """Initializes a BigQuery client using local credentials.json or Cloud ADC."""
    creds_path = os.path.join(SCRIPT_DIR, "credentials.json")
    if os.path.exists(creds_path):
        creds = service_account.Credentials.from_service_account_file(creds_path)
        return bigquery.Client(credentials=creds, project=creds.project_id), creds.project_id
    proj_id = os.getenv("GCP_PROJECT_ID", "strava-sync-505308")
    return bigquery.Client(project=proj_id), proj_id


def detect_trigger_type(default="manual_cli"):
    """Infers execution trigger context from runtime environment variables."""
    if os.getenv("K_SERVICE") or os.getenv("FUNCTION_TARGET"):
        return "cloud_scheduler"
    if os.getenv("GITHUB_ACTIONS") == "true":
        event = os.getenv("GITHUB_EVENT_NAME", "")
        if event == "schedule":
            return "github_actions_cron"
        if event == "workflow_dispatch":
            return "github_actions_manual"
        return f"github_actions_{event}" if event else "github_actions_ci"
    return default


def ensure_pipeline_logs_table(bq_client, project_id):
    """Creates strava_data.pipeline_run_logs if it does not already exist."""
    table_id = f"{project_id}.strava_data.pipeline_run_logs"
    ddl = f"""
    CREATE TABLE IF NOT EXISTS `{table_id}` (
        run_id STRING NOT NULL,
        pipeline_name STRING NOT NULL,
        source_name STRING NOT NULL,
        layer STRING NOT NULL,
        trigger_type STRING NOT NULL,
        status STRING NOT NULL,
        started_at TIMESTAMP NOT NULL,
        finished_at TIMESTAMP NOT NULL,
        duration_sec FLOAT64,
        records_fetched INT64,
        records_loaded INT64,
        error_message STRING,
        metadata_json STRING
    )
    PARTITION BY DATE(started_at)
    CLUSTER BY source_name, pipeline_name, status;
    """
    bq_client.query(ddl).result()
    return table_id


def _to_utc_iso(dt):
    if dt is None:
        return datetime.now(timezone.utc).isoformat()
    if isinstance(dt, str):
        return dt
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat()


def log_pipeline_run(
    pipeline_name: str,
    source_name: str,
    layer: str,
    status: str,
    started_at: datetime,
    finished_at: datetime = None,
    trigger_type: str = None,
    records_fetched: int = 0,
    records_loaded: int = 0,
    error_message: str = None,
    metadata: dict = None,
    run_id: str = None,
    bq_client=None,
    project_id: str = None,
):
    """
    Inserts an execution telemetry record into BigQuery `strava_data.pipeline_run_logs`.
    Wrapped defensively so observability errors never disrupt core pipelines.
    """
    try:
        if bq_client is None or project_id is None:
            bq_client, project_id = _get_bq_client()

        table_id = ensure_pipeline_logs_table(bq_client, project_id)
        finished_dt = finished_at or datetime.now(timezone.utc)
        started_dt = started_at.replace(tzinfo=timezone.utc) if started_at.tzinfo is None else started_at.astimezone(timezone.utc)
        finished_utc = finished_dt.replace(tzinfo=timezone.utc) if finished_dt.tzinfo is None else finished_dt.astimezone(timezone.utc)
        duration_sec = round(max(0.0, (finished_utc - started_dt).total_seconds()), 2)

        uid = run_id or str(uuid.uuid4())
        row = [{
            "run_id": uid,
            "pipeline_name": pipeline_name,
            "source_name": source_name,
            "layer": layer,
            "trigger_type": trigger_type or detect_trigger_type(),
            "status": status,
            "started_at": _to_utc_iso(started_dt),
            "finished_at": _to_utc_iso(finished_utc),
            "duration_sec": duration_sec,
            "records_fetched": int(records_fetched) if records_fetched is not None else 0,
            "records_loaded": int(records_loaded) if records_loaded is not None else 0,
            "error_message": str(error_message)[:1000] if error_message else None,
            "metadata_json": json.dumps(metadata, default=str) if metadata else None,
        }]

        errors = bq_client.insert_rows_json(table_id, row, row_ids=[uid])
        if errors:
            print(f"⚠️ Pipeline log insert warning for {pipeline_name}: {errors}")
        else:
            print(f"📝 Logged pipeline run: {pipeline_name} [{status}] ({duration_sec}s)")
    except Exception as e:
        print(f"⚠️ Non-fatal pipeline logger error for {pipeline_name}: {e}")


def record_bq_scheduled_query_snapshots(bq_client=None, project_id: str = None):
    """
    Inspects BigQuery `__TABLES__` metadata for native BigQuery Scheduled Query output tables
    and logs any newly detected scheduled query execution into `pipeline_run_logs`.
    Uses deterministic run_id (`<pipeline_name>_<last_modified_ms>`) to avoid duplicates.
    """
    try:
        if bq_client is None or project_id is None:
            bq_client, project_id = _get_bq_client()

        table_id = ensure_pipeline_logs_table(bq_client, project_id)

        meta_query = f"""
        SELECT
            table_id,
            row_count,
            last_modified_time
        FROM `{project_id}.strava_data.__TABLES__`
        WHERE table_id IN UNNEST(@target_tables)
        """
        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ArrayQueryParameter("target_tables", "STRING", list(PIPELINE_SCHEDULES.keys()))
            ]
        )
        meta_rows = list(bq_client.query(meta_query, job_config=job_config).result())
        if not meta_rows:
            return

        candidate_ids = []
        candidates = []
        for r in meta_rows:
            pipeline_name, source_name, layer = PIPELINE_SCHEDULES[r.table_id]
            run_id = f"{pipeline_name}_{r.last_modified_time}"
            candidate_ids.append(run_id)
            mod_ts = datetime.fromtimestamp(r.last_modified_time / 1000.0, tz=timezone.utc)
            candidates.append((run_id, pipeline_name, source_name, layer, r.table_id, r.row_count, mod_ts))

        existing_query = f"""
        SELECT DISTINCT run_id
        FROM `{table_id}`
        WHERE run_id IN UNNEST(@candidate_ids)
        """
        existing_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ArrayQueryParameter("candidate_ids", "STRING", candidate_ids)
            ]
        )
        existing_ids = {row.run_id for row in bq_client.query(existing_query, job_config=existing_config).result()}

        to_insert = []
        row_ids = []
        for run_id, pipeline_name, source_name, layer, bq_table, row_count, mod_ts in candidates:
            if run_id in existing_ids:
                continue
            ts_iso = _to_utc_iso(mod_ts)
            to_insert.append({
                "run_id": run_id,
                "pipeline_name": pipeline_name,
                "source_name": source_name,
                "layer": layer,
                "trigger_type": "bq_scheduled_query",
                "status": "SUCCESS",
                "started_at": ts_iso,
                "finished_at": ts_iso,
                "duration_sec": 0.0,
                "records_fetched": int(row_count),
                "records_loaded": int(row_count),
                "error_message": None,
                "metadata_json": json.dumps({"destination_table": f"strava_data.{bq_table}", "snapshot_source": "__TABLES__"}),
            })
            row_ids.append(run_id)

        if to_insert:
            errors = bq_client.insert_rows_json(table_id, to_insert, row_ids=row_ids)
            if errors:
                print(f"⚠️ Warning logging BQ scheduled query snapshots: {errors}")
            else:
                print(f"📝 Recorded {len(to_insert)} new BigQuery Scheduled Query execution snapshot(s).")
    except Exception as e:
        print(f"⚠️ Non-fatal BQ snapshot logger error: {e}")
