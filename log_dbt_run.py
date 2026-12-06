import os
import json
import sys
from datetime import datetime, timezone, timedelta
from pipeline_logger import (
    log_pipeline_run,
    record_bq_scheduled_query_snapshots,
    detect_trigger_type,
    _get_bq_client,
)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_RESULTS_PATH = os.path.join(SCRIPT_DIR, "dbt_strava", "target", "run_results.json")


def log_dbt_build(results_path: str = DEFAULT_RESULTS_PATH, job_status: str = None):
    """
    Parses dbt's `target/run_results.json` artifact and logs run telemetry
    to BigQuery `strava_data.pipeline_run_logs`.
    """
    now_utc = datetime.now(timezone.utc)
    started_at = now_utc
    finished_at = now_utc

    total_nodes = 0
    passed_nodes = 0
    failed_nodes = 0
    models_passed = 0
    tests_passed = 0
    failed_names = []
    status = "FAILED"
    error_message = None

    if os.path.exists(results_path):
        try:
            with open(results_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            elapsed_sec = float(data.get("elapsed_time") or 0.0)
            gen_ts_str = data.get("metadata", {}).get("generated_at")
            if gen_ts_str:
                finished_at = datetime.fromisoformat(gen_ts_str.replace("Z", "+00:00"))
                started_at = finished_at - timedelta(seconds=elapsed_sec)
            else:
                started_at = now_utc - timedelta(seconds=elapsed_sec)

            results = data.get("results", [])
            total_nodes = len(results)
            for item in results:
                node_id = item.get("unique_id", "")
                res_status = (item.get("status") or "").lower()
                is_test = node_id.startswith("test.")
                is_model = node_id.startswith("model.")

                if res_status in ("pass", "success"):
                    passed_nodes += 1
                    if is_model:
                        models_passed += 1
                    elif is_test:
                        tests_passed += 1
                elif res_status in ("fail", "error"):
                    failed_nodes += 1
                    failed_names.append(f"{node_id} ({res_status})")

            if failed_nodes == 0 and (job_status is None or job_status.lower() == "success"):
                status = "SUCCESS"
            else:
                status = "FAILED"
                if failed_names:
                    error_message = f"Failed dbt nodes: {', '.join(failed_names[:5])}"
        except Exception as e:
            error_message = f"Could not parse run_results.json: {e}"
            status = "FAILED"
    else:
        error_message = f"dbt run_results.json not found (step status: {job_status})"
        status = "FAILED"

    metadata = {
        "models_passed": models_passed,
        "tests_passed": tests_passed,
        "failed_nodes": failed_nodes,
        "dbt_target": os.getenv("DBT_TARGET", "dev"),
    }
    if os.getenv("GITHUB_RUN_ID"):
        repo = os.getenv("GITHUB_REPOSITORY", "notoriousclay/strava-fitness-analytics")
        metadata["github_run_url"] = f"https://github.com/{repo}/actions/runs/{os.getenv('GITHUB_RUN_ID')}"
        metadata["git_sha"] = os.getenv("GITHUB_SHA", "")[:7]

    bq_client, proj_id = _get_bq_client()
    log_pipeline_run(
        pipeline_name="dbt_analytics_build",
        source_name="dbt Core",
        layer="Transformation",
        trigger_type=detect_trigger_type(),
        status=status,
        started_at=started_at,
        finished_at=finished_at,
        records_fetched=total_nodes,
        records_loaded=passed_nodes,
        error_message=error_message,
        metadata=metadata,
        bq_client=bq_client,
        project_id=proj_id,
    )
    record_bq_scheduled_query_snapshots(bq_client=bq_client, project_id=proj_id)


if __name__ == "__main__":
    outcome = sys.argv[1] if len(sys.argv) > 1 else None
    log_dbt_build(job_status=outcome)
