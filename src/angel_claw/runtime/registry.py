import os
import logging
import asyncio
import concurrent.futures
import inspect
import json
import subprocess
from datetime import datetime
from typing import List, Dict, Any, Callable, Optional
from ..skills.manager import SkillManager
from ..skills.defaults import (
    EAGER_MODULES,
    MODULE_DESCRIPTIONS,
    module_enabled,
    tool_enabled,
)
from ..models import UserContext
from ..mcp_manager import mcp_manager
from ..config import settings

logger = logging.getLogger("angel-claw-registry")

# These tools mutate this process's runtime (or describe it) and need the host's
# live registry; a Docker child has neither the user's runtime nor its loaded
# module set.
HOST_SIDE_TOOLS = frozenset({"list_skill_modules", "load_skill_tools"})


class TieredSkillRegistry:
    """Manages global and user-specific skills with execution sandboxing (Threads or Docker)."""

    def __init__(self, context: UserContext):
        self.context = context
        from ..utils import get_user_root

        self.user_root = get_user_root(context.user_id)

        internal_skills = os.path.join(
            os.path.dirname(os.path.dirname(__file__)), "skills"
        )
        agent_skills = list(getattr(settings, "agent_skills_dirs", []) or [])
        if agent_skills:
            skill_dirs = [internal_skills, *agent_skills]
        else:
            skill_dirs = [internal_skills, os.path.join(os.getcwd(), "skills")]
        # Modules shipped in the agent's own skills dirs are eager: they are
        # small, project-specific tools the agent is expected to use directly.
        self._agent_modules = set()
        for d in agent_skills:
            if os.path.isdir(d):
                for fn in os.listdir(d):
                    if fn.endswith(".py") and fn != "__init__.py":
                        self._agent_modules.add(fn[:-3])
        user_skills = self.user_root / "skills"
        user_skills.mkdir(parents=True, exist_ok=True)

        self.manager = SkillManager(skill_dirs + [str(user_skills)])
        self._config_cache: tuple[float, dict] | None = None
        # Modules whose tool schemas were requested with load_skill_tools.
        self._loaded_modules: set[str] = set()

        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=5, thread_name_prefix=f"user_{context.user_id}_sandbox"
        )

    def get_skill_config(self) -> dict:
        """The user's skill config, cached until the file changes."""
        path = self.user_root / "skill_config.json"
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return {}
        if self._config_cache and self._config_cache[0] == mtime:
            return self._config_cache[1]
        try:
            with open(path) as f:
                config = json.load(f)
            config = config if isinstance(config, dict) else {}
        except Exception as e:
            logger.error(f"Error reading skill config: {e}")
            # Keep enforcing the last valid config while the file is broken.
            # Do not cache the failure as an empty config.
            return self._config_cache[1] if self._config_cache else {}
        self._config_cache = (mtime, config)
        return config

    def _tool_enabled(self, name: str) -> bool:
        module = self.manager.skill_modules.get(name, name)
        if not tool_enabled(self.get_skill_config(), module, name):
            return False
        return (
            module in EAGER_MODULES
            or module in self._loaded_modules
            or module in self._agent_modules
        )

    def is_module_enabled(self, module: str) -> bool:
        return module_enabled(self.get_skill_config(), module)

    def is_module_loaded(self, module: str) -> bool:
        return (
            module in EAGER_MODULES
            or module in self._loaded_modules
            or module in self._agent_modules
        )

    def load_module(self, module: str) -> str:
        """Expose a lazily-loaded module's tools for later turns."""
        requested = (module or "").strip()
        modules = self.manager.get_modules()
        # Module keys are file-name stems and keep their case (e.g. MySkill).
        # Resolve the model's spelling back to the discovered key instead of
        # lowercasing a name that will be compared with those keys.
        module = next(
            (m for m in modules if m.lower() == requested.lower()), None
        )
        if module is None:
            known = ", ".join(sorted(modules))
            return f"Error: unknown skill module '{requested}'. Available: {known}."
        if not self.is_module_enabled(module):
            return (
                f"Error: '{module}' is disabled in Settings -> Skills. "
                "Enable it there first."
            )
        if self.is_module_loaded(module):
            return f"'{module}' tools are already loaded."
        self._loaded_modules.add(module)
        tools = ", ".join(sorted(modules[module]["functions"]))
        return (
            f"Loaded '{module}'. New tools available now: {tools}. "
            "Call them directly."
        )

    def describe_modules(self) -> str:
        """Human/model readable inventory for list_skill_modules."""
        modules = self.manager.get_modules()
        lines = []
        for module, info in sorted(modules.items()):
            if not self.is_module_enabled(module):
                status = "disabled in Settings"
            elif self.is_module_loaded(module):
                status = "loaded"
            else:
                status = "not loaded"
            description = MODULE_DESCRIPTIONS.get(module) or info.get("description") or ""
            lines.append(
                f"- {module}: {status} ({len(info['functions'])} tools) - {description}"
            )
        return "Skill modules:\n" + "\n".join(lines)

    async def get_tool_definitions(self) -> List[Dict[str, Any]]:
        denied = set(getattr(settings, "policy_deny", None) or [])
        local_tools = [
            tool
            for tool in self.manager.get_tool_definitions()
            if self._tool_enabled(tool["function"]["name"])
            and tool["function"]["name"] not in denied
        ]
        mcp_tools = await mcp_manager.get_tool_definitions()
        return local_tools + mcp_tools

    def _check_policy(self, name: str) -> Optional[str]:
        """Apply optional agent tool policy (deny / require approval)."""
        if name in (getattr(settings, "policy_deny", None) or []):
            return f"Error: Tool '{name}' is disabled by policy."
        if name in (getattr(settings, "policy_require_approval", None) or []):
            from ..agent import get_active_agent

            agent = get_active_agent()
            if not agent or not agent.is_tool_approved(name):
                return (
                    f"Approval required: tool '{name}' was not executed. "
                    "An operator must approve it first."
                )
        return None

    @property
    def skills(self) -> Dict[str, Callable]:
        sandboxed_skills = {}
        for name, func in self.manager.skills.items():
            if self._tool_enabled(name):
                sandboxed_skills[name] = self._make_sandboxed(func)
        return sandboxed_skills

    async def call_tool(
        self, name: str, arguments: Dict[str, Any], session_id: str
    ) -> str:
        """Unified, sandboxed tool caller for local and MCP tools."""
        if not isinstance(arguments, dict):
            arguments = {}

        if name in self.manager.skills:
            policy_error = self._check_policy(name)
            if policy_error:
                return policy_error
            if not self._tool_enabled(name):
                return f"Error: Tool '{name}' is disabled in Skills settings."
            func = self.manager.skills[name]

            sig = inspect.signature(func)

            if "session_id" in sig.parameters:
                if "session_id" not in arguments:
                    arguments["session_id"] = session_id

            if "user_id" in sig.parameters:
                if "user_id" not in arguments:
                    arguments["user_id"] = self.context.user_id

            if "email" in sig.parameters:
                if "email" not in arguments:
                    arguments["email"] = self.context.email

            if "roles" in sig.parameters:
                if "roles" not in arguments:
                    arguments["roles"] = self.context.roles

            if "is_admin" in sig.parameters:
                if "is_admin" not in arguments:
                    arguments["is_admin"] = self.context.is_admin

            if settings.docker_sandboxing_enabled and name not in HOST_SIDE_TOOLS:
                result = await self._call_in_docker(name, arguments)
            else:
                sandboxed_func = self._make_sandboxed(func)
                result = await sandboxed_func(**arguments)

            return self._sanitize_output(str(result))

        elif name in mcp_manager.tool_to_server:
            try:
                result = await asyncio.wait_for(
                    mcp_manager.call_tool(name, arguments), timeout=45
                )
                return self._sanitize_output(str(result))
            except asyncio.TimeoutError:
                return f"Error: MCP tool '{name}' timed out."
            except Exception as e:
                return f"Error executing MCP tool '{name}': {e}"
        else:
            return f"Error: Tool '{name}' not found."

    async def _call_in_docker(self, name: str, arguments: Dict[str, Any]) -> str:
        skill_file = None
        for d in self.manager.skills_dirs:
            if not os.path.exists(d):
                continue
            for f in os.listdir(d):
                if f.endswith(".py"):
                    with open(os.path.join(d, f), "r") as file_content:
                        if f"def {name}" in file_content.read():
                            skill_file = os.path.abspath(os.path.join(d, f))
                            break
            if skill_file:
                break

        if not skill_file:
            return f"Error: Could not locate source file for skill '{name}'"

        runner_path = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "container_runner.py")
        )

        cmd = [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--memory",
            "128m",
            "--cpus",
            "0.5",
            "--runtime",
            settings.docker_runtime,
            "-v",
            f"{skill_file}:/app/skill.py:ro",
            "-v",
            f"{runner_path}:/app/runner.py:ro",
            settings.docker_image,
            "python",
            "/app/runner.py",
            "/app/skill.py",
            name,
            json.dumps(arguments),
        ]

        try:
            process = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            stdout, stderr = await asyncio.wait_for(
                process.communicate(), timeout=settings.docker_timeout
            )

            if process.returncode != 0:
                logger.error(f"Docker execution failed: {stderr.decode()}")
                return f"Error: Sandbox execution failed: {stderr.decode()}"

            output = stdout.decode().strip()
            try:
                data = json.loads(output)
                if data["status"] == "success":
                    return data["result"]
                else:
                    return f"Error: {data['message']}"
            except json.JSONDecodeError:
                return f"Error: Invalid output from sandbox: {output}"

        except asyncio.TimeoutError:
            return "Error: Skill execution timed out in Docker sandbox."
        except Exception as e:
            logger.error(f"Docker sandbox error: {e}")
            return f"Error: Sandbox infrastructure failure: {e}"

    def _sanitize_output(self, output: str) -> str:
        max_len = 15000
        if len(output) > max_len:
            output = output[:max_len] + "... [TRUNCATED]"

        forbidden_prefixes = ["SYSTEM:", "ASSISTANT:", "USER:", "IMPORTANT:"]
        for prefix in forbidden_prefixes:
            if output.upper().startswith(prefix):
                output = "[SANITIZED] " + output
                break

        return output

    def _make_sandboxed(self, func: Callable) -> Callable:
        is_async = asyncio.iscoroutinefunction(func)

        async def sandboxed_wrapper(*args, **kwargs):
            try:
                if is_async:
                    result = await asyncio.wait_for(func(**kwargs), timeout=30)
                else:
                    import contextvars

                    loop = asyncio.get_event_loop()
                    ctx = contextvars.copy_context()
                    result = await asyncio.wait_for(
                        loop.run_in_executor(
                            self._executor, ctx.run, lambda: func(**kwargs)
                        ),
                        timeout=30,
                    )
                return result
            except asyncio.TimeoutError:
                return f"Error: Skill timed out after 30 seconds."
            except Exception as e:
                return f"Error: {str(e)}"

        return sandboxed_wrapper

    def reload(self):
        self.manager.load_skills()
