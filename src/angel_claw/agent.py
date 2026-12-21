"""Agent facade: an agent project directory as a deployable runtime.

Usage (minimal)::

    from angel_claw import Agent

    agent = Agent()
    if __name__ == "__main__":
        agent.run()

Headless (server watcher)::

    agent = Agent()
    @agent.watcher(interval=5)
    async def poll():
        await agent.emit("log_line", await read_lines())

    asyncio.run(agent.start(web=False))
"""

import asyncio
import contextvars
import inspect
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .config.settings import Settings, settings as settings_proxy
from .paths import AgentPaths, build_paths
from .project import (
    AgentConfig,
    find_agent_root,
    load_agent_config,
    settings_kwargs_for_agent,
)

logger = logging.getLogger("angel-claw-agent")


# The agent currently executing (for policy checks and module-level singletons
# that resolve through contextvars).
_current_agent: contextvars.ContextVar["Agent | None"] = contextvars.ContextVar(
    "angel_claw_current_agent", default=None
)


def get_active_agent() -> Optional["Agent"]:
    return _current_agent.get()


class Agent:
    def __init__(
        self,
        root: Optional[str] = None,
        config_overrides: Optional[Dict[str, Any]] = None,
    ):
        explicit_root = root is not None
        if explicit_root:
            self.root = Path(root).expanduser().resolve()
            self.config = load_agent_config(self.root)
            self.is_agent_project = True
        else:
            found = find_agent_root()
            if found is not None:
                self.root = found
                self.config = load_agent_config(found)
                self.is_agent_project = True
            else:
                # Legacy mode: behave like the old single-install CLI.
                self.root = Path.cwd().resolve()
                self.config = AgentConfig(data_dir=str(Path.home() / ".angelclaw"))
                self.is_agent_project = False

        self.paths: AgentPaths = build_paths(
            self.root, data_dir=self.config.data_dir, skills_dir=self.config.skills_dirs[0]
        )

        env_file = self.root / ".env"
        kwargs = settings_kwargs_for_agent(self.root, self.config, self.paths)
        if not self.is_agent_project:
            # Do not pin a data root for legacy installs; keep Settings default.
            kwargs.pop("user_data_root", None)
        if config_overrides:
            kwargs.update(config_overrides)
        self.settings: Settings = Settings(
            _env_file=str(env_file) if env_file.exists() else None,
            **kwargs,
        )

        self._started = False
        self._stop_event: Optional[asyncio.Event] = None
        self._tasks: List[asyncio.Task] = []
        self._watchers: List[Dict[str, Any]] = []
        self._event_handlers: Dict[str, List[Callable]] = {}
        self._proactive_handlers: List[Callable] = []
        self._approved_tools: set = set()
        self._engine = None
        self._skills_registry = None
        self._task_counter = 0

    # -- context helpers -------------------------------------------------

    def _use_context(self):
        from .config.settings import _current_settings

        return _current_settings.set(self.settings)

    def _use_agent(self):
        return _current_agent.set(self)

    def _run_in_context(self, fn, *args, **kwargs):
        token = self._use_context()
        agent_token = self._use_agent()
        try:
            return fn(*args, **kwargs)
        finally:
            _current_agent.reset(agent_token)
            from .config.settings import _current_settings

            _current_settings.reset(token)

    # -- lazily built services ------------------------------------------

    @property
    def engine(self):
        if self._engine is None:
            from .engine import AngelClawEngine

            self._engine = self._run_in_context(AngelClawEngine)
        return self._engine

    @property
    def cron(self):
        from .cron import get_cron_manager

        token = self._use_context()
        try:
            return get_cron_manager()
        finally:
            from .config.settings import _current_settings

            _current_settings.reset(token)

    @property
    def skills(self):
        if self._skills_registry is None:
            from .models import UserContext
            from .runtime.registry import TieredSkillRegistry

            ctx = UserContext(
                user_id="local",
                email="local@agent.local",
                roles=["admin"],
                channel_type="cli",
                channel_identifier="local",
                is_admin=True,
            )
            self._skills_registry = self._run_in_context(TieredSkillRegistry, ctx)
        return self._skills_registry.manager

    def is_tool_approved(self, name: str) -> bool:
        return name in self._approved_tools

    def approve_tool(self, name: str):
        """Operator approval for a tool listed in ``policy.require_approval``."""
        self._approved_tools.add(name)

    # -- request / event handling ---------------------------------------

    async def handle(
        self,
        message: str,
        session_id: str = "default",
        user_id: str = "local",
        email: Optional[str] = None,
        is_admin: bool = True,
    ):
        """Handle one user message through the engine (no process lifecycle)."""
        from .models import UserContext

        ctx = UserContext(
            user_id=str(user_id),
            email=email or f"{user_id}@agent.local",
            roles=["admin"] if is_admin else ["user"],
            channel_type="cli",
            channel_identifier=session_id,
            is_admin=is_admin,
        )
        token = self._use_context()
        agent_token = self._use_agent()
        try:
            return await self.engine.execute(ctx, message)
        finally:
            _current_agent.reset(agent_token)
            from .config.settings import _current_settings

            _current_settings.reset(token)

    def on_event(self, event_type: str):
        """Decorator: register an async handler for ``agent.emit(event_type, ...)``."""

        def decorator(fn: Callable):
            self._event_handlers.setdefault(event_type, []).append(fn)
            return fn

        return decorator

    async def emit(
        self,
        event_type: str,
        payload: Any = None,
        session_id: str = "events",
        prompt: Optional[str] = None,
    ):
        """Feed a structured event (webhook, watcher, log line) to the agent.

        Dispatch: registered ``on_event`` handlers first; if none, the payload
        is turned into a prompt for the engine (``prompt`` / ``message`` field
        or JSON dump).
        """
        token = self._use_context()
        agent_token = self._use_agent()
        try:
            handlers = list(self._event_handlers.get(event_type, []))
            results = []
            for handler in handlers:
                try:
                    res = handler(payload)
                    if inspect.isawaitable(res):
                        res = await res
                    results.append(res)
                except Exception as e:
                    logger.error(f"Error in event handler for '{event_type}': {e}", exc_info=True)
            if handlers:
                return results

            text = prompt
            if text is None:
                if isinstance(payload, str):
                    text = payload
                elif isinstance(payload, dict):
                    text = payload.get("prompt") or payload.get("message")
                    if not text:
                        text = json.dumps(payload, default=str)
                else:
                    text = json.dumps(payload, default=str)
                text = f"[event:{event_type}] {text}"
            return await self.handle(text, session_id=session_id)
        finally:
            _current_agent.reset(agent_token)
            from .config.settings import _current_settings

            _current_settings.reset(token)

    # -- proactive / alerting -------------------------------------------

    def on_proactive(self, handler: Callable):
        """Register an alert/output sink: ``handler(message, user_id, session_id)``."""
        self._proactive_handlers.append(handler)
        return handler

    async def _cron_proactive_bridge(self, message: str, user_id: str, session_id: str):
        await self.notify(message, user_id=user_id, session_id=session_id)

    async def notify(self, message: str, user_id: str = "local", session_id: str = "default"):
        """Send a message through all registered proactive handlers."""
        for handler in list(self._proactive_handlers):
            try:
                res = handler(message, user_id, session_id)
                if inspect.isawaitable(res):
                    await res
            except Exception as e:
                logger.error(f"Error in proactive handler {handler}: {e}", exc_info=True)

    # -- watchers / background tasks ------------------------------------

    def watcher(self, interval: Optional[float] = None, name: Optional[str] = None):
        """Decorator: register an async task (optionally repeated every ``interval``s).

        A single failure is logged and retried with backoff; it never stops the
        rest of the agent. Without ``interval`` the coroutine runs once and is
        restarted with backoff if it raises.
        """

        def decorator(fn: Callable):
            self._watchers.append(
                {"fn": fn, "interval": interval, "name": name or getattr(fn, "__name__", "watcher")}
            )
            return fn

        return decorator

    def add_task(self, coro_fn: Callable, name: Optional[str] = None):
        """Register a long-running async callable owned by ``start()/stop()``."""
        self._watchers.append(
            {"fn": coro_fn, "interval": None, "name": name or getattr(coro_fn, "__name__", "task"), "once": True}
        )

    async def _watch_loop(self, spec: Dict[str, Any]):
        fn, interval, name = spec["fn"], spec["interval"], spec["name"]
        once = spec.get("once", False)
        backoff = 1.0
        while self._stop_event is not None and not self._stop_event.is_set():
            try:
                res = fn()
                if inspect.isawaitable(res):
                    await res
                backoff = 1.0
                if once:
                    return
                if interval:
                    try:
                        await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
                        return  # stop requested
                    except asyncio.TimeoutError:
                        pass
                else:
                    return
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"Watcher '{name}' failed: {e}", exc_info=True)
                if once:
                    return
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                    return
                except asyncio.TimeoutError:
                    backoff = min(backoff * 2, 60.0)

    # -- lifecycle -------------------------------------------------------

    async def start(self, web: bool = False):
        """Start headless services: cron, registered watchers, queue workers.

        Blocks until cancelled / ``stop()``. With ``web=True`` the dashboard is
        started in a background thread as well.
        """
        if self._started:
            return
        token = self._use_context()
        agent_token = self._use_agent()
        try:
            self._started = True
            self._stop_event = asyncio.Event()

            if web:
                import threading

                thread = threading.Thread(target=self._serve_blocking, daemon=True)
                thread.start()

            from .lane_queue.queue import lane_queue

            lane_queue.start_workers()

            cron = self.cron
            if self._cron_proactive_bridge not in cron.proactive_handlers:
                cron.register_proactive_handler(self._cron_proactive_bridge)
            self._tasks.append(asyncio.create_task(cron.run()))

            # Optional bridges when configured.
            if getattr(self.settings, "telegram_token", None):
                try:
                    from .telegram_bridge import telegram_bridge

                    self._tasks.append(asyncio.create_task(telegram_bridge.run()))
                except Exception as e:
                    logger.error(f"Could not start Telegram bridge: {e}")
            if getattr(self.settings, "whatsapp_enabled", False):
                try:
                    from .whatsapp_bridge import whatsapp_bridge

                    self._tasks.append(asyncio.create_task(whatsapp_bridge.run()))
                except Exception as e:
                    logger.error(f"Could not start WhatsApp bridge: {e}")

            loop = asyncio.get_running_loop()
            for spec in list(self._watchers):
                if spec.get("once") and spec.get("_running"):
                    continue
                spec["_running"] = True
                self._tasks.append(asyncio.create_task(self._watch_loop(spec)))

            logger.info(
                f"Agent '{self.settings.agent_name or self.root.name}' started "
                f"({len(self._tasks)} services)"
            )
            try:
                await self._stop_event.wait()
            except asyncio.CancelledError:
                raise
        finally:
            await self._shutdown_tasks()
            _current_agent.reset(agent_token)
            from .config.settings import _current_settings

            _current_settings.reset(token)

    async def _shutdown_tasks(self):
        if self._stop_event is not None:
            self._stop_event.set()
        current = asyncio.current_task()
        tasks = [t for t in self._tasks if t is not current]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks = []
        self._started = False
        for spec in self._watchers:
            spec["_running"] = False

    async def stop(self):
        await self._shutdown_tasks()

    # -- web / chat / run ------------------------------------------------

    def _serve_blocking(self, host: Optional[str] = None, port: Optional[int] = None):
        """Serve the dashboard for this agent (blocking)."""
        import sys

        port = int(port or self.settings.web_port or 5000)
        host = host or self.settings.web_host or "127.0.0.1"
        old_cwd = os.getcwd()
        old_env = os.environ.get("USER_DATA_ROOT")
        os.environ["USER_DATA_ROOT"] = str(self.paths.data_dir)
        os.chdir(self.root)
        try:
            app_dir = str(Path(__file__).resolve().parent / "app")
            if app_dir not in sys.path:
                sys.path.insert(0, app_dir)
            self.paths.data_dir.mkdir(parents=True, exist_ok=True)
            if not self.paths.db_path.exists():
                try:
                    from .cli import run_shopyo_command

                    run_shopyo_command(["initialise", "--no-clear-migration"], quiet=True)
                except Exception as e:
                    logger.warning(f"Could not initialise agent database: {e}")

            from app import create_app  # type: ignore

            config_name = (
                "development"
                if self.settings.debug
                else os.environ.get("FLASK_ENV", "production")
            )
            app = create_app(config_name, agent=self)
            app.config["AGENT_NAME"] = self.settings.agent_name or self.root.name
            app.run(
                host=host,
                port=port,
                debug=bool(self.settings.debug),
                use_reloader=False,
            )
        finally:
            os.chdir(old_cwd)
            if old_env is None:
                os.environ.pop("USER_DATA_ROOT", None)
            else:
                os.environ["USER_DATA_ROOT"] = old_env

    def serve(self, host: Optional[str] = None, port: Optional[int] = None):
        """Serve the web dashboard only (blocking)."""
        token = self._use_context()
        agent_token = self._use_agent()
        try:
            self._serve_blocking(host=host, port=port)
        finally:
            _current_agent.reset(agent_token)
            from .config.settings import _current_settings

            _current_settings.reset(token)

    async def chat(self, session_id: str = "cli-default"):
        """Interactive terminal chat loop."""
        print(f"Angel Claw chat ({self.settings.agent_name or self.root.name})")
        print("Type 'exit' or 'quit' to stop.\n")
        while True:
            try:
                user_input = await asyncio.to_thread(input, "You: ")
            except (EOFError, KeyboardInterrupt):
                break
            user_input = user_input.strip()
            if not user_input:
                continue
            if user_input.lower() in ("exit", "quit"):
                break
            response = await self.handle(user_input, session_id=session_id)
            print(f"Assistant: {getattr(response, 'content', response)}\n")

    def run(self):
        """Start services + dashboard and block until Ctrl+C.

        Headless agents should instead do ``asyncio.run(agent.start(web=False))``
        (or set ``[tool.angel-claw] web.enabled = false``).
        """
        if not self.settings.web_enabled:
            try:
                asyncio.run(self.start(web=False))
            except KeyboardInterrupt:
                pass
            return

        import threading

        loop = asyncio.new_event_loop()

        def _services():
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(self.start(web=False))
            except Exception as e:
                logger.error(f"Agent services stopped: {e}", exc_info=True)

        thread = threading.Thread(target=_services, daemon=True)
        thread.start()
        try:
            self.serve()
        except KeyboardInterrupt:
            pass
        finally:
            if loop.is_running():
                loop.call_soon_threadsafe(loop.stop)


def run_agent(root: Optional[str] = None, **kwargs):
    """Convenience: build an Agent and run it (web + services)."""
    return Agent(root=root, **kwargs).run()
