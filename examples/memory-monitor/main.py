"""Server memory monitor: hourly check + fake mail alert."""

import asyncio

from angel_claw import Agent
from angel_claw.cron import Job, JobPayload, JobSchedule

agent = Agent()

MAIL_TO = "ops@example.com"


def ensure_hourly_memory_check():
    """Register the hourly cron job once (persisted under .angelclaw/cron)."""
    cron = agent.cron
    if "memory_check_hourly" in cron.jobs:
        return
    cron.save_job(
        Job(
            name="memory_check_hourly",
            schedule=JobSchedule(kind="cron", value="0 * * * *"),  # top of every hour
            payload=JobPayload(
                kind="skill",
                skill_name="check_memory",
                args={"to": MAIL_TO, "threshold_percent": 85.0},
            ),
            session_id="ops",
            user_id="local",
        )
    )


if __name__ == "__main__":
    ensure_hourly_memory_check()
    asyncio.run(agent.start(web=False))  # headless: cron only
