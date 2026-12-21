"""Tests for deployable agent directories (pyproject.toml + skills/ + main.py)."""

import asyncio
import os
import subprocess
import sys
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from angel_claw import Agent
from angel_claw.scaffold import init_agent


def _agent_dir(tmp_path, name="agent", template="watcher", **extra_toml):
    root = tmp_path / name
    init_agent(str(root), template=template)
    if extra_toml:
        pp = root / "pyproject.toml"
        extra = "\n".join(f"{k} = {v}" for k, v in extra_toml.items())
        pp.write_text(pp.read_text() + "\n" + extra + "\n")
    return root


def test_init_scaffold_creates_project(tmp_path):
    root = tmp_path / "my-agent"
    written = init_agent(str(root), template="minimal")
    names = {p.name for p in written}
    assert {"pyproject.toml", "main.py", "example.py", ".env.example"} <= names
    assert (root / "skills" / "example.py").is_file()
    assert "[tool.angel-claw]" in (root / "pyproject.toml").read_text()
    # init must not overwrite existing files
    count_before = len(init_agent(str(root), template="minimal"))
    assert count_before == 0


def test_agent_discovers_root_settings_and_paths(tmp_path, monkeypatch):
    root = _agent_dir(tmp_path, name="ops-agent")
    monkeypatch.chdir(root)
    agent = Agent()

    assert agent.root == root.resolve()
    assert agent.paths.data_dir == (root / ".angelclaw").resolve()
    assert agent.paths.db_path == (root / ".angelclaw" / "angelclaw.db").resolve()
    assert agent.settings.agent_name == "ops-agent"
    assert agent.settings.user_data_root == str((root / ".angelclaw").resolve())
    assert str((root / "skills").resolve()) in agent.settings.agent_skills_dirs


def test_settings_precedence_env_beats_pyproject(tmp_path, monkeypatch):
    root = _agent_dir(tmp_path, name="prec-agent")
    monkeypatch.setenv("MODEL", "env/model")
    agent = Agent(root=str(root))
    assert agent.settings.model == "env/model"


def test_two_agents_have_isolated_dirs_and_skills(tmp_path):
    a = _agent_dir(tmp_path, name="agent-a")
    b = _agent_dir(tmp_path, name="agent-b")
    (a / "skills" / "only_a.py").write_text(
        '@skill\ndef only_a() -> str:\n    """A only."""\n    return "a"\n'
    )
    (b / "skills" / "only_b.py").write_text(
        '@skill\ndef only_b() -> str:\n    """B only."""\n    return "b"\n'
    )
    agent_a = Agent(root=str(a))
    agent_b = Agent(root=str(b))

    assert agent_a.paths.data_dir != agent_b.paths.data_dir
    assert agent_a.paths.db_path != agent_b.paths.db_path
    assert agent_a.cron.persist_dir != agent_b.cron.persist_dir
    assert agent_a.cron.persist_dir.startswith(str(agent_a.paths.data_dir))
    assert agent_b.cron.persist_dir.startswith(str(agent_b.paths.data_dir))

    assert "only_a" in agent_a.skills.skills
    assert "only_a" not in agent_b.skills.skills
    assert "only_b" in agent_b.skills.skills


def test_policy_requires_approval_and_deny(tmp_path, monkeypatch):
    root = _agent_dir(tmp_path, name="policy-agent")
    pp = root / "pyproject.toml"
    pp.write_text(
        pp.read_text().split("[tool.angel-claw.policy]")[0]
        + '\n[tool.angel-claw.policy]\nrequire_approval = ["block_ip"]\ndeny = []\n'
    )
    agent = Agent(root=str(root))
    from angel_claw.models import UserContext
    from angel_claw.runtime.registry import TieredSkillRegistry

    ctx = UserContext(
        user_id="policy-user",
        email="p@example.com",
        roles=["admin"],
        channel_type="cli",
        channel_identifier="s",
        is_admin=True,
    )

    from angel_claw.config.settings import _current_settings

    token = _current_settings.set(agent.settings)
    agent_token = agent._use_agent()
    try:
        registry = TieredSkillRegistry(ctx)
        registry.manager.load_skills()
        # custom skill modules are lazily exposed
        registry.load_module("example")
        assert "block_ip" in registry.manager.skills
        res = asyncio.run(registry.call_tool("block_ip", {"ip": "1.2.3.4"}, "s"))
        assert "Approval required" in res
        agent.approve_tool("block_ip")
        res = asyncio.run(registry.call_tool("block_ip", {"ip": "1.2.3.4"}, "s"))
        assert "DRY RUN" in res
    finally:
        from angel_claw.agent import _current_agent

        _current_agent.reset(agent_token)
        _current_settings.reset(token)


def test_policy_deny_hides_tool(tmp_path):
    root = _agent_dir(tmp_path, name="deny-agent")
    pp = root / "pyproject.toml"
    pp.write_text(
        pp.read_text().split("[tool.angel-claw.policy]")[0]
        + '\n[tool.angel-claw.policy]\nrequire_approval = []\ndeny = ["block_ip"]\n'
    )
    agent = Agent(root=str(root))
    from angel_claw.models import UserContext
    from angel_claw.runtime.registry import TieredSkillRegistry

    ctx = UserContext(
        user_id="deny-user",
        email="d@example.com",
        roles=["admin"],
        channel_type="cli",
        channel_identifier="s",
        is_admin=True,
    )
    from angel_claw.config.settings import _current_settings

    token = _current_settings.set(agent.settings)
    try:
        registry = TieredSkillRegistry(ctx)
        registry.manager.load_skills()
        registry.load_module("example")
        definitions = asyncio.run(registry.get_tool_definitions())
        names = {t["function"]["name"] for t in definitions}
        assert "block_ip" not in names
        res = asyncio.run(registry.call_tool("block_ip", {"ip": "1.2.3.4"}, "s"))
        assert "disabled by policy" in res
    finally:
        _current_settings.reset(token)


def test_import_has_no_side_effects(tmp_path):
    env = os.environ.copy()
    env["HOME"] = str(tmp_path)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    result = subprocess.run(
        [sys.executable, "-c", "import angel_claw; print(angel_claw.Agent)"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "Agent" in result.stdout
    assert not (tmp_path / ".angelclaw").exists()
    assert not (tmp_path / "skills").exists()


@pytest.mark.asyncio
async def test_headless_lifecycle_watcher_emit_notify(tmp_path):
    root = _agent_dir(tmp_path, name="runtime-agent")
    agent = Agent(root=str(root))

    seen = asyncio.Event()
    alerts = []
    ticks = {"n": 0}

    @agent.watcher(interval=0.05)
    async def ticker():
        ticks["n"] += 1
        if ticks["n"] == 1:
            await agent.emit("ping", {"value": 42})

    @agent.on_event("ping")
    async def on_ping(payload):
        seen.set()
        await agent.notify(f"got {payload['value']}", session_id="ops")
        return "handled"

    agent.on_proactive(lambda msg, uid, sid: alerts.append((msg, uid, sid)))

    task = asyncio.create_task(agent.start(web=False))
    try:
        await asyncio.wait_for(seen.wait(), timeout=10)
    finally:
        await agent.stop()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    assert ticks["n"] >= 1
    assert alerts and alerts[0][0] == "got 42"
    assert alerts[0][2] == "ops"


@pytest.mark.asyncio
async def test_handle_uses_agent_context_and_engine(tmp_path, monkeypatch):
    root = _agent_dir(tmp_path, name="handle-agent")
    agent = Agent(root=str(root))
    captured = {}

    async def fake_execute(ctx, message):
        from angel_claw.config import settings

        captured["message"] = message
        captured["data_root"] = settings.user_data_root
        from angel_claw.models import EngineResponse

        return EngineResponse(content="pong")

    agent._engine = type("FakeEngine", (), {"execute": staticmethod(fake_execute)})()
    response = await agent.handle("ping", session_id="s1")
    assert response.content == "pong"
    assert captured["message"] == "ping"
    assert captured["data_root"] == str(agent.paths.data_dir)


def test_webhook_and_healthz_routes(tmp_path, monkeypatch):
    from init import db

    root = _agent_dir(tmp_path, name="web-agent")
    agent = Agent(root=str(root), config_overrides={"webhook_key": "secret-key"})
    db_file = f"testing_{uuid.uuid4().hex}.db"
    monkeypatch.setenv("SQLALCHEMY_DATABASE_URI", f"sqlite:///{os.path.abspath(db_file)}")
    from app import create_app

    app = create_app("testing", agent=agent)
    with app.app_context():
        import modules.agent.models  # noqa

        db.create_all()
        client = app.test_client()
        health = client.get("/healthz")
        assert health.status_code == 200
        assert health.get_json()["agent"] == "web-agent"

        # missing/wrong key rejected
        assert client.post("/events/webhook", json={"x": 1}).status_code == 401
        assert (
            client.post(
                "/events/webhook", json={"x": 1}, headers={"X-Webhook-Key": "nope"}
            ).status_code
            == 401
        )

        async def fake_emit(event_type, payload=None, **kw):
            return f"event:{event_type}"

        monkeypatch.setattr(agent, "emit", fake_emit)
        res = client.post(
            "/events/webhook",
            json={"x": 1},
            headers={"X-Webhook-Key": "secret-key"},
        )
        assert res.status_code == 200
        assert res.get_json()["result"] == "event:webhook"

        db.session.remove()
        db.drop_all()
    if os.path.exists(db_file):
        os.remove(db_file)
