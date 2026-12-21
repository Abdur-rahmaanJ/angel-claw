"""Scaffold a deployable agent directory (``angel-claw init``)."""

import os
from pathlib import Path
from typing import List, Optional

_GITIGNORE = """.env
.angelclaw/
__pycache__/
*.pyc
.venv/
"""

_ENV_EXAMPLE = """# LLM
MODEL=openai/gpt-4o-mini
MODEL_KEY=your_api_key_here
# MODEL_BASE_URL=

# Webhook key for POST /events/<type> (required when using HTTP events)
# WEBHOOK_KEY=change-me

# Optional bridges
# TELEGRAM_TOKEN=
# WHATSAPP_ENABLED=false

# Optional tool policy overrides
# POLICY_REQUIRE_APPROVAL='["dangerous_tool"]'
# POLICY_DENY='["other_tool"]'
"""

_SOUL = """# My Agent

You are a helpful agent deployed from this directory.
"""

_SKILL_EXAMPLE = '''"""Example skill module.

Functions decorated with @skill become tools the model can call.
No import needed: `skill` is injected by the SkillManager.
"""


@skill
def hello(name: str = "world") -> str:
    """Say hello to someone."""
    return f"Hello, {name}!"
'''

_SKILL_WATCHER = '''"""Example skill module for a server-resident agent.

Skills are request/response tools (30s timeout). Long-running loops belong in
main.py watchers; watchers call agent.emit() / agent.handle().
"""


@skill
def hello(name: str = "world") -> str:
    """Say hello to someone."""
    return f"Hello, {name}!"


@skill
def block_ip(ip: str) -> str:
    """Example side-effecting action.

    Put this skill under `[tool.angel-claw.policy] require_approval = ["block_ip"]`
    to require operator approval before it runs.
    """
    return f"DRY RUN: would block {ip}"
'''

_MAIN_WEB = '''from angel_claw import Agent

agent = Agent()  # agent root discovered from this file's directory


if __name__ == "__main__":
    agent.run()  # dashboard + cron + enabled bridges
'''

_MAIN_MINIMAL = '''import asyncio

from angel_claw import Agent

agent = Agent()


if __name__ == "__main__":
    # Headless: no web dashboard. Set web.enabled = true in pyproject.toml and
    # call agent.run() instead to also serve the dashboard.
    asyncio.run(agent.start(web=False))
'''

_MAIN_WATCHER = '''import asyncio

from angel_claw import Agent

agent = Agent()


@agent.watcher(interval=60)
async def poll_source():
    """Watch a source and emit events.

    Replace with real ingestion: tail a log, read journald, poll an API...
    """
    # events = await fetch_events()
    # for event in events:
    #     await agent.emit("log_line", event)
    return


@agent.on_event("webhook")
async def on_webhook(payload):
    """Handle POST /events/webhook (requires WEBHOOK_KEY)."""
    response = await agent.handle(
        f"Investigate this event and suggest a response: {payload}",
        session_id="events",
    )
    if getattr(response, "content", None):
        await agent.notify(response.content, session_id="events")


@agent.on_proactive
def send_alert(message: str, user_id: str, session_id: str):
    """Alert sink: print, post to chat, call a webhook, ..."""
    print(f"[ALERT {user_id}/{session_id}] {message}", flush=True)


if __name__ == "__main__":
    asyncio.run(agent.start(web=False))  # headless daemon
'''


def _pyproject(name: str, template: str) -> str:
    web_block = (
        "web = { host = \"127.0.0.1\", port = 5000, enabled = true }"
        if template == "web"
        else "web = { host = \"127.0.0.1\", port = 5000, enabled = false }"
    )
    policy_block = ""
    if template == "watcher":
        policy_block = (
            "\n[tool.angel-claw.policy]\n"
            'require_approval = ["block_ip"]\n'
            "deny = []\n"
        )
    return f'''[project]
name = "{name}"
version = "0.1.0"
requires-python = ">=3.10"
dependencies = [
    "angel-claw",
]

[tool.angel-claw]
name = "{name}"
model = "openai/gpt-4o-mini"
skills_dirs = ["skills"]
data_dir = ".angelclaw"
{web_block}
{policy_block}
'''


def init_agent(
    target: str = ".", name: Optional[str] = None, template: str = "minimal"
) -> List[Path]:
    """Create an agent project in ``target`` and return the written files."""
    if template not in ("minimal", "web", "watcher"):
        raise ValueError(f"unknown template '{template}' (use minimal|web|watcher)")
    root = Path(target).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    agent_name = name or root.name.replace("_", "-").replace(" ", "-")

    files = {
        "pyproject.toml": _pyproject(agent_name, template),
        "skills/example.py": _SKILL_WATCHER if template == "watcher" else _SKILL_EXAMPLE,
        ".env.example": _ENV_EXAMPLE,
        ".gitignore": _GITIGNORE,
        "SOUL.md": _SOUL,
        "README.md": (
            f"# {agent_name}\n\n"
            "Angel Claw agent directory.\n\n"
            "```bash\n"
            "uv sync\n"
            "uv run python main.py\n"
            "```\n\n"
            "See docs/agent-directories.md for the deployment tutorial.\n"
        ),
    }
    if template == "watcher":
        files["main.py"] = _MAIN_WATCHER
    elif template == "web":
        files["main.py"] = _MAIN_WEB
    else:
        files["main.py"] = _MAIN_MINIMAL

    written = []
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            continue  # never overwrite user files
        path.write_text(content)
        written.append(path)
    (root / "skills").mkdir(exist_ok=True)
    (root / ".angelclaw").mkdir(exist_ok=True)
    return written
