"""Filesystem layout for an agent directory."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AgentPaths:
    root: Path              # agent dir
    config_file: Path       # root/pyproject.toml
    skills_dir: Path        # root/skills (or configured first dir)
    data_dir: Path          # root/.angelclaw (or env/override)
    db_path: Path           # data_dir/angelclaw.db
    vaults_dir: Path        # data_dir/vaults
    bridges_dir: Path       # data_dir/bridges
    users_dir: Path         # data_dir/users


def build_paths(root: Path, data_dir: str = ".angelclaw", skills_dir: str = "skills") -> AgentPaths:
    root = Path(root).expanduser().resolve()
    data = (root / data_dir).expanduser().resolve()
    skills = (root / skills_dir).expanduser().resolve()
    return AgentPaths(
        root=root,
        config_file=root / "pyproject.toml",
        skills_dir=skills,
        data_dir=data,
        db_path=data / "angelclaw.db",
        vaults_dir=data / "vaults",
        bridges_dir=data / "bridges",
        users_dir=data / "users",
    )
