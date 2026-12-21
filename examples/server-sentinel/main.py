"""Example server-resident agent: headless watcher + webhook + cron + alerts.

A server agent whose job is to watch a source, investigate events with the
model + skills, and alert/respond. This is a template pattern — replace the
watcher body and alert sink with your real ingestion/actions.
"""

import asyncio

from angel_claw import Agent

agent = Agent()


@agent.watcher(interval=60)
async def poll_source():
    """Periodic check (e.g. tail logs, read journald, poll an API)."""
    # events = await fetch_events()
    # for event in events:
    #     await agent.emit("log_line", event)
    return


@agent.on_event("webhook")
async def on_webhook(payload):
    """Handle POST /events/webhook (requires WEBHOOK_KEY on the dashboard)."""
    response = await agent.handle(
        f"An event arrived. Investigate it and say what to do: {payload}",
        session_id="events",
    )
    content = getattr(response, "content", None)
    if content:
        await agent.notify(content, session_id="events")
        return content


@agent.on_proactive
def send_alert(message: str, user_id: str, session_id: str):
    """Alert sink: print here; swap for Slack/Telegram/email/webhook."""
    print(f"[ALERT {user_id}/{session_id}] {message}", flush=True)


if __name__ == "__main__":
    asyncio.run(agent.start(web=False))
