# Deploying Agents from a Directory

An Angel Claw agent is a normal Python project directory:

```
my-agent/
├── pyproject.toml      # project deps + [tool.angel-claw]
├── main.py             # entry point: imports angel_claw, creates Agent
├── skills/             # agent-specific skills (auto-discovered)
├── .env                # secrets (gitignored)
├── .env.example
├── SOUL.md             # optional persona
└── .angelclaw/         # runtime data: DB, vaults, cron jobs (gitignored)
```

`angel-claw` is installed as a library/runtime, and each agent directory is the
unit of configuration, code, and data. Two agent directories on the same
machine do not share skills, databases, cron jobs, or settings.

## 1. Quick start

```bash
# Install the CLI/runtime (or use uv add inside the project)
uv add angel-claw

# Scaffold a new agent directory
angel-claw init my-agent --template minimal

cd my-agent
cp .env.example .env        # add MODEL_KEY
uv sync
uv run python main.py
```

`--template` options:

| Template | Shape | `main.py` runs |
|---|---|---|
| `minimal` (default) | headless services | `asyncio.run(agent.start(web=False))` |
| `web` | dashboard + services | `agent.run()` |
| `watcher` | headless + watcher/webhook/alert stubs + tool policy example | `asyncio.run(agent.start(web=False))` |

Or scaffold from the CLI:

```bash
angel-claw init my-agent --template web
angel-claw run my-agent --port 5000
angel-claw chat my-agent
angel-claw serve my-agent --port 5000
```

`angel-claw init` never overwrites existing files, so it is safe to run in an
existing project.

## 2. `pyproject.toml`

Standard PEP 621 project with an optional `[tool.angel-claw]` table:

```toml
[project]
name = "my-agent"
version = "0.1.0"
requires-python = ">=3.10"
dependencies = [
    "angel-claw",
    # skill/project dependencies here
]

[tool.angel-claw]
name = "My Agent"
model = "openai/gpt-4o-mini"
skills_dirs = ["skills"]       # relative to the agent root
data_dir = ".angelclaw"        # DB, vaults, cron, bridges
soul = "SOUL.md"
auth_mode = "shopyo"           # or "none" for single-user local
web = { host = "127.0.0.1", port = 5000, enabled = true }

# Optional: gate side-effecting tools
[tool.angel-claw.policy]
require_approval = ["block_ip"]
deny = []
```

Config precedence (highest first):

1. Process environment / `.env` in the agent root (`MODEL`, `MODEL_KEY`,
   `WEBHOOK_KEY`, `USER_DATA_ROOT`, ...).
2. `[tool.angel-claw]` in `pyproject.toml`.
3. Library defaults.

Keep secrets in `.env`, never in `pyproject.toml`. `.env` and `.angelclaw/`
are gitignored by the scaffold.

The CLI/Agent discovers the agent root from the directory with
`[tool.angel-claw]`, or the directory passed explicitly (`Agent(root=...)`,
`angel-claw run <dir>`). Without an agent project it falls back to legacy
`~/.angelclaw` behaviour.

## 3. `main.py` and the `Agent` API

Minimal dashboard agent:

```python
from angel_claw import Agent

agent = Agent()


if __name__ == "__main__":
    agent.run()   # dashboard + cron + enabled bridges, blocks until Ctrl+C
```

Headless server agent (watchers, webhooks, alerts):

```python
import asyncio
from angel_claw import Agent

agent = Agent()


@agent.watcher(interval=60)
async def poll_source():
    # events = await fetch_events()
    # for event in events:
    #     await agent.emit("log_line", event)
    return


@agent.on_event("webhook")
async def on_webhook(payload):
    response = await agent.handle(f"Investigate: {payload}", session_id="events")
    content = getattr(response, "content", None)
    if content:
        await agent.notify(content, session_id="events")
    return content


@agent.on_proactive
def send_alert(message, user_id, session_id):
    print(f"[ALERT {user_id}/{session_id}] {message}", flush=True)


if __name__ == "__main__":
    asyncio.run(agent.start(web=False))
```

Common methods:

| Call | Purpose |
|---|---|
| `agent.handle(message, session_id=...)` | One engine turn, no process lifecycle |
| `agent.emit(event_type, payload)` | Dispatch to `on_event` handlers, else engine prompt |
| `@agent.watcher(interval=...)` | Async task owned by `start()/stop()`; failures logged and retried with backoff |
| `@agent.on_event(type)` | Async handler for `emit()` and `POST /events/<type>` |
| `@agent.on_proactive` / `agent.notify()` | Alert/output sink (webhook, Telegram, etc.) |
| `agent.start(web=False)` / `agent.stop()` | Headless lifecycle: cron, watchers, queue workers, enabled bridges |
| `agent.serve(port=...)` | Dashboard only |
| `agent.chat()` | Terminal chat loop |
| `agent.run()` | Services + dashboard (or headless when `web.enabled = false`) |
| `agent.approve_tool(name)` | Approve a tool under `policy.require_approval` |

The engine is created lazily. Importing `angel_claw` or an agent module creates
no DB, scheduler, or files.

## 4. `skills/`

Every `.py` file in `skills/` is a skill module. Functions decorated with
`@skill` become tools:

```python
@skill
def check_disk(target: str = "/") -> str:
    """Return disk usage for a path."""
    import shutil
    usage = shutil.disk_usage(target)
    return f"{target}: {usage.free // (1024**3)} GiB free"
```

Agent-local skill modules are exposed to the model eagerly. Skills stay
request/response tools (30s timeout); long-running loops (tail logs, poll an
API) belong in `main.py` watchers, which call `agent.emit()` / `agent.handle()`.

How event/new-skill loading works:

- `skills/<name>.py` — module `<name>`, auto-discovered at agent startup.
- `@skill` functions are callable from chat, cron `skill` payloads, and event
  handlers.
- Built-in framework skills still come from the package; user-level skills
  live under `.angelclaw/users/<user_id>/skills/`.

Note: existing helper skills may need `session_id`/`user_id` parameters
injected by the runtime; declare them when required.

## 5. Events and alerting

Three ways input reaches an agent, all through the same runtime/history:

1. **Watchers** in `main.py` — async loops that call `agent.emit(...)` or
   `agent.handle(...)`.
2. **HTTP webhook** — `POST /events/<type>` when the dashboard is enabled.
   Requires header `X-Webhook-Key: <WEBHOOK_KEY>` (or `?key=...`):
   ```bash
   curl -X POST http://127.0.0.1:5000/events/webhook \
     -H "X-Webhook-Key: $WEBHOOK_KEY" \
     -H "Content-Type: application/json" \
     -d '{"source":"cron","message":"check host"}'
   ```
   If no `on_event` handler is registered for `<type>`, the payload is
   converted into an engine prompt.
3. **Scheduled jobs** — `schedule_task` skill or the dashboard, with
   `at` / `in` / `every` / `cron` schedules, persisted in the agent's data dir
   and run by APScheduler.

Alerts go out through `agent.notify(...)`, which fans out to registered
`on_proactive` handlers (print, webhook, Telegram, WhatsApp, internal
messages).

Health check without auth: `GET /healthz` returns status, agent name, started
flag, and watcher count.

## 6. Optional tool policy

Policy is off by default. Use it when an agent can act on the host:

```toml
[tool.angel-claw.policy]
require_approval = ["block_ip"]   # call returns "Approval required" until approved
deny = ["reboot_host"]            # hidden from tool definitions, rejected on call
```

Approval in code (e.g. a dashboard action or signal handler):

```python
agent.approve_tool("block_ip")
```

All policy-listed tools should be idempotent and safe to retry; the framework
only gates execution, it does not undo side effects.

## 7. Example: headless server agent

`examples/server-sentinel/` in this repo is the canonical smoke test:
a watcher stub, `POST /events/webhook` handler, proactive alert sink, and two
skills (`check_host_summary`, approval-gated `block_ip`).

```bash
cd examples/server-sentinel
cp ../../.env.example .env 2>/dev/null || true  # or create .env with MODEL_KEY
uv sync
uv run python main.py
```

Swap the watcher body for your real ingestion (journald, log tail, API poll),
replace `send_alert` with your alert channel, and implement the side-effecting
skills. This pattern covers monitoring/detection/response workloads without
any security-specific framework code.

For a complete step-by-step server tutorial (hourly memory check + fake `send_mail`), see [server-memory-monitor.md](server-memory-monitor.md).

## 8. Deploying on a server

### systemd

```ini
# /etc/systemd/system/my-agent.service
[Unit]
Description=My Angel Claw agent
After=network-online.target

[Service]
WorkingDirectory=/srv/agents/my-agent
ExecStart=/srv/agents/my-agent/.venv/bin/python main.py
Restart=always
RestartSec=5
EnvironmentFile=/srv/agents/my-agent/.env
User=angelclaw
Group=angelclaw

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now my-agent
journalctl -u my-agent -f
```

For a dashboard agent, put Nginx/Caddy in front of `web.host`/`web.port`.
For a headless agent, keep `web.enabled = false` and no inbound port is
opened except what your watchers/skills need.

### Docker

```dockerfile
FROM python:3.12-slim
RUN pip install --no-cache-dir uv
WORKDIR /app
COPY pyproject.toml uv.lock* main.py ./
COPY skills ./skills
RUN uv sync --frozen --no-dev || uv sync --no-dev
COPY . .
CMD [".venv/bin/python", "main.py"]
```

Mount a volume at `/app/.angelclaw` so DB, vaults, and cron jobs survive
redeploys. For dashboards, publish the configured port; for headless agents,
don't.

### Updates

```bash
git pull
uv sync
sudo systemctl restart my-agent
```

Runtime state stays in `.angelclaw/` (or the mounted volume).

## 9. Isolation guarantees

- Each agent has its own `settings` instance, `AgentPaths` (`data_dir`,
  `db_path`, vaults, cron persist dir), `SkillManager`, engine, scheduler, and
  watchers.
- The `[tool.angel-claw]` table sets the data root; `USER_DATA_ROOT` in the
  environment overrides it explicitly.
- Runtime context (`settings`, active `Agent`) is resolved per async task via
  contextvars, so two `Agent` objects in one test process do not bleed into
  each other.
- Legacy `angel-claw serve` without an agent project keeps using
  `~/.angelclaw`.

## 10. Troubleshooting

| Symptom | Fix |
|---|---|
| `No module named angel_claw` | Run `uv sync` / install the dependency in the agent dir |
| Model ignores agent skills | Confirm files are in `skills/` and end with `.py`; check startup logs |
| Webhook returns 401 | Set `WEBHOOK_KEY` in `.env` and send matching `X-Webhook-Key` |
| Webhook returns 404 | `POST /events/<type>` is mounted only when `Agent` is passed to `create_app` (i.e. `agent.serve()`/`agent.run()`) |
| Tool call says "disabled in Skills settings" | Module is lazy/disabled; call `load_skill_tools` or enable it in Settings -> Skills |
| Tool call says "Approval required" | Call `agent.approve_tool("<name>")` after operator approval |
| Cron job never fires | Check `.angelclaw/cron/` job file and the agent logs; triggers need a running loop (`agent.start/run`) |
