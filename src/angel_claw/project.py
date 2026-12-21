"""Agent project discovery and ``pyproject.toml`` ``[tool.angel-claw]`` parsing."""

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    import tomli as tomllib  # type: ignore

logger = logging.getLogger("angel-claw-project")

CONFIG_MARKER = "tool.angel-claw"


@dataclass
class AgentConfig:
    name: Optional[str] = None
    model: Optional[str] = None
    skills_dirs: List[str] = field(default_factory=lambda: ["skills"])
    data_dir: str = ".angelclaw"
    soul: str = "SOUL.md"
    auth_mode: Optional[str] = None
    web_host: str = "127.0.0.1"
    web_port: int = 5000
    web_enabled: bool = True
    policy_require_approval: List[str] = field(default_factory=list)
    policy_deny: List[str] = field(default_factory=list)
    raw: Dict[str, Any] = field(default_factory=dict)


def read_pyproject(path: Path) -> Dict[str, Any]:
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:
        logger.error(f"Could not parse {path}: {e}")
        return {}


def find_agent_root(start: Optional[Path] = None) -> Optional[Path]:
    """Walk up from ``start`` (default cwd) to find a directory with an agent config."""
    cur = (Path(start) if start else Path.cwd()).expanduser().resolve()
    for candidate in [cur, *cur.parents]:
        pp = candidate / "pyproject.toml"
        if pp.is_file():
            data = read_pyproject(pp)
            if CONFIG_MARKER in data.get("tool", {}):
                return candidate
        if (candidate / "main.py").is_file() and candidate == cur:
            return candidate
    return None


def load_agent_config(root: Path) -> AgentConfig:
    """Parse ``[tool.angel-claw]`` from ``<root>/pyproject.toml``.

    Returns defaults when the project has no such table.
    """
    root = Path(root).expanduser().resolve()
    data = read_pyproject(root / "pyproject.toml")
    raw = (data.get("tool") or {}).get("angel-claw") or {}
    web = raw.get("web") or {}
    policy = raw.get("policy") or {}

    def _str_list(value, default):
        if value is None:
            return list(default)
        if isinstance(value, str):
            return [value]
        return [str(v) for v in value]

    return AgentConfig(
        name=raw.get("name"),
        model=raw.get("model"),
        skills_dirs=_str_list(raw.get("skills_dirs"), ["skills"]),
        data_dir=str(raw.get("data_dir", ".angelclaw")),
        soul=str(raw.get("soul", "SOUL.md")),
        auth_mode=raw.get("auth_mode"),
        web_host=str(web.get("host", "127.0.0.1")),
        web_port=int(web.get("port", 5000)),
        web_enabled=bool(web.get("enabled", True)),
        policy_require_approval=_str_list(policy.get("require_approval"), []),
        policy_deny=_str_list(policy.get("deny"), []),
        raw=raw,
    )


def dotenv_keys(path: Path) -> set:
    """Keys present in an agent's ``.env`` so env/.env can outrank pyproject."""
    keys = set()
    try:
        with open(path, "r") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                keys.add(line.split("=", 1)[0].strip())
    except OSError:
        pass
    return keys


def settings_kwargs_for_agent(root: Path, config: AgentConfig, paths) -> Dict[str, Any]:
    """Map AgentConfig -> Settings init kwargs, letting env/.env win."""
    root = Path(root)
    env_file = root / ".env"
    file_keys = dotenv_keys(env_file)

    def env_wins(alias: str) -> bool:
        return alias in os.environ or alias in file_keys

    kwargs: Dict[str, Any] = {
        "agent_root": str(root),
        "agent_name": config.name,
        "agent_skills_dirs": [str((root / d).resolve()) for d in config.skills_dirs],
        "web_host": config.web_host,
        "web_port": config.web_port,
        "web_enabled": config.web_enabled,
        "policy_require_approval": list(config.policy_require_approval),
        "policy_deny": list(config.policy_deny),
    }
    if config.model and not env_wins("MODEL"):
        kwargs["model"] = config.model
    if config.auth_mode and not env_wins("ANGEL_CLAW_AUTH_MODE"):
        kwargs["auth_mode"] = config.auth_mode
    if not env_wins("USER_DATA_ROOT"):
        kwargs["user_data_root"] = str(paths.data_dir)
    return kwargs
