"""APScheduler cron wiring driven by config/schedule.yaml."""

from __future__ import annotations

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from desk.jobs import (
    JobContext,
    daily_report,
    heartbeat,
    manage_positions,
    run_signals,
    scan_market,
    weekly_research,
)
from desk.logging_setup import get_logger
from desk.risk import kill_switch

logger = get_logger("scheduler")

_JOB_FUNCS = {
    "scan_market": scan_market,
    "run_signals": run_signals,
    "manage_positions": manage_positions,
    "daily_report": daily_report,
    "weekly_research": weekly_research,
    "heartbeat": heartbeat,
}


def build_scheduler(ctx: JobContext) -> BlockingScheduler:
    """Construct a `BlockingScheduler` with every enabled job from
    `config/schedule.yaml` wired to a `CronTrigger`."""
    scheduler = BlockingScheduler(timezone="UTC")

    for job_name, job_cfg in ctx.config.schedule.items():
        if not job_cfg.enabled:
            continue
        func = _JOB_FUNCS.get(job_name)
        if func is None:
            logger.warning("unknown_scheduled_job", extra={"extra_fields": {"job_name": job_name}})
            continue
        trigger = CronTrigger(**job_cfg.cron)

        entry_blocking_jobs = {"scan_market", "run_signals"}

        def _make_runner(job_func, name, blocking=entry_blocking_jobs):  # type: ignore[no-untyped-def]
            def _runner() -> None:
                if name in blocking and kill_switch.is_active("control"):
                    logger.warning(
                        "job_skipped_kill_switch_active", extra={"extra_fields": {"job_name": name}}
                    )
                    return
                try:
                    job_func(ctx)
                except Exception as exc:  # noqa: BLE001
                    logger.error(
                        "scheduled_job_failed",
                        extra={"extra_fields": {"job_name": name, "error": str(exc)}},
                    )

            return _runner

        scheduler.add_job(
            _make_runner(func, job_name), trigger=trigger, id=job_name, name=job_cfg.description
        )
        logger.info(
            "job_scheduled", extra={"extra_fields": {"job_name": job_name, "cron": job_cfg.cron}}
        )

    return scheduler


def run_scheduler(ctx: JobContext) -> None:
    """Start the blocking scheduler loop. Long-running; intended for `desk run`."""
    scheduler = build_scheduler(ctx)
    logger.info("scheduler_starting")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("scheduler_stopped")
