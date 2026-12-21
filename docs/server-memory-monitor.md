# Tutorial: Deploy a Server Memory Monitor Agent

This tutorial builds a headless agent that:

- runs on a server (systemd, no web dashboard),
- checks memory usage **every hour** with a cron schedule,
- sends an email report through a **fake `send_mail` function**
  (you can swap in real SMTP/API mail later).

A complete copy of the finished project lives in
[`examples/memory-monitor/`](../examples/memory-monitor/).

---

## 1. Create the agent directory

```bash
# On the server (or locally first, then copy the directory)
angel-claw init memory-monitor --template minimal
cd memory-monitor
cp .env.example .env
```

If you already have the repository checked out, you can instead use the
example directly:

```bash
cd examples/memory-monitor
```

The scaffold gives you:

```
memory-monitor/
├── pyproject.toml
├── main.py
├── skills/example.py
├── .env
├── .env.example
├── .gitignore
└── SOUL.md
```

## 2. Add the memory check + fake mail skills

Create `skills/monitor.py`:

```python
"""Hourly memory check + fake mail sender."""


def _read_meminfo() -> dict:
    info = {}
    with open("/proc/meminfo") as f:
        for line in f:
            key, value = line.split(":", 1)
            info[key.strip()] = int(value.strip().split()[0]) * 1024
    return info


@skill
def send_mail(to: str, subject: str, body: str) -> str:
    """Fake mail sender (prints the email instead of sending it)."""
    print(
        f"\n[FAKE MAIL]\nTo: {to}\nSubject: {subject}\n\n{body}\n",
        flush=True,
    )
    return f"Fake mail sent to {to}"


@skill
def check_memory(to: str = "ops@example.com", threshold_percent: float = 85.0) -> str:
    """Check server memory usage and send a report mail."""
    info = _read_meminfo()
    total = info["MemTotal"]
    available = info.get("MemAvailable", info.get("MemFree", 0))
    used = total - available
    percent = (used / total) * 100
    status = "OK" if percent < threshold_percent else "HIGH"
    gib = 1024 ** 3
    body = (
        f"Memory usage: {percent:.1f}% ({used / gib:.2f} GiB used of "
        f"{total / gib:.2f} GiB, threshold {threshold_percent:.0f}%)\n"
        f"Status: {status}\n"
    )
    return send_mail(to, f"[memory-monitor] Memory usage {status} ({percent:.1f}%)", body)
```

Notes:

- No imports are needed for `@skill`: the skill loader injects it.
- The agent's own `skills/` modules are exposed to the model eagerly.
- `send_mail` is deliberately fake (`print`) so the tutorial has no SMTP setup.
  The rest of the agent does not care how mail is sent — replace its body with
  `smtplib` or an API call later (see §7).
- `/proc/meminfo` is Linux-only; appropriate for a server deployment.

## 3. Register the hourly cron job in `main.py`

Replace `main.py` with:

```python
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
```

What this does:

- `agent = Agent()` discovers the agent directory from `pyproject.toml` and
  puts runtime data in `memory-monitor/.angelclaw/`.
- `schedule.kind = "cron", value = "0 * * * *"` fires at minute 0 of every hour
  (`every`/`at`/`in` schedules also work).
- `payload.kind = "skill"` calls `check_memory` with the given `args` and the
  job's `session_id`/`user_id`; it goes through the normal skill registry
  (timeouts, output sanitization, optional sandboxing/policy).
- The job is saved as `.angelclaw/cron/memory_check_hourly.json`, so it
  survives restarts and is not duplicated on the next launch.
- `agent.start(web=False)` runs APScheduler + skills headless; no port is
  opened.

## 4. Configure and run

`.env` needs only the LLM defaults required by the runtime (the cron skill
itself does not call the model, but `Agent` loads settings for its model):

```env
MODEL=openai/gpt-4o-mini
MODEL_KEY=your_api_key_here
```

Install and run:

```bash
uv sync
uv run python main.py
```

On the first start you should see logging that the cron worker started. At the
top of the next hour, `check_memory` runs and prints something like:

```
[FAKE MAIL]
To: ops@example.com
Subject: [memory-monitor] Memory usage OK (52.5%)

Memory usage: 52.5% (8.15 GiB used of 15.52 GiB, threshold 85%)
Status: OK
```

### Test without waiting an hour

Temporarily change the schedule to fire in a few seconds and restart:

```python
schedule=JobSchedule(kind="in", value="10s"),   # one-shot test
```

or run it via the agent chat:

```bash
uv run python -c "
import asyncio
from main import agent

async def main():
    result = await agent.skills.skills['check_memory'](to='ops@example.com')
    print(result)

asyncio.run(main())
"
```

Confirm `next_run` is populated for the hourly job:

```bash
cat .angelclaw/cron/memory_check_hourly.json
```

`next_run` should be the next top of the hour.

## 5. Deploy on the server with systemd

Copy or clone the agent directory to the server, e.g. `/srv/agents/memory-monitor`,
then:

```bash
cd /srv/agents/memory-monitor
uv sync
```

Create `/etc/systemd/system/memory-monitor.service`:

```ini
[Unit]
Description=Angel Claw memory monitor agent
After=network-online.target

[Service]
User=angelclaw
Group=angelclaw
WorkingDirectory=/srv/agents/memory-monitor
ExecStart=/srv/agents/memory-monitor/.venv/bin/python main.py
Restart=always
RestartSec=5
EnvironmentFile=/srv/agents/memory-monitor/.env

[Install]
WantedBy=multi-user.target
```

Enable and start:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now memory-monitor
journalctl -u memory-monitor -f
```

The fake mail appears in `journalctl` output. Runtime state (cron job file,
DB, vaults) lives in `/srv/agents/memory-monitor/.angelclaw/` and survives
updates.

To update:

```bash
cd /srv/agents/memory-monitor
git pull
uv sync
sudo systemctl restart memory-monitor
```

## 6. Optional: run with Docker

```dockerfile
FROM python:3.12-slim
RUN pip install --no-cache-dir uv
WORKDIR /app
COPY pyproject.toml uv.lock* main.py ./
COPY skills ./skills
RUN uv sync --no-dev
COPY . .
CMD [".venv/bin/python", "main.py"]
```

```bash
docker build -t memory-monitor .
docker run -d --name memory-monitor \
  --env-file .env \
  -v memory-monitor-data:/app/.angelclaw \
  memory-monitor
docker logs -f memory-monitor
```

## 7. Replacing the fake `send_mail`

Keep the function signature and swap the body. Example with SMTP:

```python
import os
import smtplib
from email.message import EmailMessage


@skill
def send_mail(to: str, subject: str, body: str) -> str:
    """Send mail via SMTP using env vars from .env."""
    msg = EmailMessage()
    msg["From"] = os.environ["SMTP_FROM"]
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)

    host = os.environ.get("SMTP_HOST", "localhost")
    port = int(os.environ.get("SMTP_PORT", "587"))
    user = os.environ.get("SMTP_USER")
    password = os.environ.get("SMTP_PASSWORD")

    with smtplib.SMTP(host, port, timeout=30) as smtp:
        if port != 25:
            smtp.starttls()
        if user and password:
            smtp.login(user, password)
        smtp.send_message(msg)
    return f"Mail sent to {to}"
```

Add the matching values to `.env` (`SMTP_HOST`, `SMTP_PORT`, `SMTP_FROM`,
`SMTP_USER`, `SMTP_PASSWORD`) and restart the service. Because skills run with
a 30-second timeout inside the agent runtime, the SMTP timeout should stay
below that.

## 8. Troubleshooting

| Symptom | Check |
|---|---|
| No mail at the top of the hour | `journalctl -u memory-monitor` — look for "Cron worker started" and any job errors; check `next_run` in `.angelclaw/cron/memory_check_hourly.json` |
| Job runs twice | Duplicate job file or two agent processes using the same `.angelclaw/`; run only one service instance |
| `check_memory` not found | File must be `skills/monitor.py` and function decorated with `@skill` |
| `send_mail` errors | For real SMTP, check `.env`, server egress on the SMTP port, and TLS/port combination |
| Job disappeared after restart | `.angelclaw/` is gitignored — make sure it is on persistent storage/volume, not wiped by deploy |
