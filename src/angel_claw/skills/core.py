import os
import shutil
import subprocess
import httpx
import zipfile
import io
import json
from datetime import datetime, timedelta
from angel_claw.skills.manager import skill
from angel_claw.cron import cron_manager, Job, JobSchedule, JobPayload
from angel_claw.chat_logger import chat_logger
from angel_claw.config import settings


def _parse_date(date_str: str) -> datetime:
    """Parse date string to datetime."""
    if date_str.lower() == "today":
        return datetime.now()
    elif date_str.lower() == "yesterday":
        return datetime.now() - timedelta(days=1)
    return datetime.strptime(date_str, "%Y-%m-%d")


def _filter_by_session(chats: str, session_filter: str) -> str:
    """Filter chat logs by session ID."""
    lines = chats.split("\n")
    filtered = []
    include = False
    for line in lines:
        if "Session:" in line:
            include = session_filter in line
        if include:
            filtered.append(line)
    return "\n".join(filtered)


def _user_skills_dir(user_id: str) -> str:
    """Skills this user owns; never the shared package working directory."""
    from angel_claw.utils import get_user_root

    skills_dir = get_user_root(user_id) / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    return str(skills_dir)


@skill
def create_skill(
    name: str,
    code: str,
    is_admin: bool = False,
    user_id: str = None,
) -> str:
    """
    Creates a new Python skill for Angel Claw.
    'name' should be the filename (without .py).
    'code' should be the full Python code, including the @skill decorator and necessary imports.
    - is_admin: Whether the user has admin privileges (automatically injected).
    """
    if not is_admin:
        return "Error: Only administrators can create skills."
    if not user_id:
        return "Error: Could not determine the user for this skill."

    from werkzeug.utils import secure_filename

    safe_name = secure_filename(name or "").removesuffix(".py")
    if not safe_name:
        return "Error: Invalid skill name."

    try:
        skills_dir = _user_skills_dir(user_id)
        file_path = os.path.join(skills_dir, f"{safe_name}.py")
        if os.path.dirname(os.path.abspath(file_path)) != os.path.abspath(skills_dir):
            return "Error: Invalid skill name."
        with open(file_path, "w") as f:
            f.write(code)
        return f"Skill '{safe_name}' created successfully at {file_path}."
    except Exception as e:
        return f"Error creating skill: {e}"


def _validate_repo_url(repo_url: str) -> str:
    """Only plain https git URLs: ext:: and other transports can run commands."""
    url = (repo_url or "").strip()
    if url.startswith("-") or "::" in url:
        raise ValueError("unsupported repository URL")
    if not url.startswith("https://"):
        raise ValueError("only https:// repository URLs are allowed")
    return url


@skill
def install_skill_from_github(
    repo_url: str,
    is_admin: bool = False,
    user_id: str = None,
) -> str:
    """
    Installs skills from a GitHub repository.
    The repo should contain .py files with skills.
    - is_admin: Whether the user has admin privileges (automatically injected).
    """
    if not is_admin:
        return "Error: Only administrators can install skills from GitHub."
    if not user_id:
        return "Error: Could not determine the user for this skill."

    import tempfile
    from werkzeug.utils import secure_filename

    try:
        url = _validate_repo_url(repo_url)
    except ValueError as e:
        return f"Error: {e}."

    skills_dir = _user_skills_dir(user_id)
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")

    with tempfile.TemporaryDirectory() as temp_dir:
        try:
            subprocess.run(
                ["git", "clone", "--depth", "1", "--", url, temp_dir],
                check=True,
                capture_output=True,
                timeout=120,
                env=env,
            )
        except Exception as e:
            return f"Error installing skill from GitHub: {e}"

        installed_files = []
        for root, dirs, files in os.walk(temp_dir):
            for file in files:
                if not file.endswith(".py") or file == "__init__.py":
                    continue
                safe_file = secure_filename(file)
                if not safe_file:
                    continue
                shutil.copy(os.path.join(root, file), os.path.join(skills_dir, safe_file))
                installed_files.append(safe_file)

        if not installed_files:
            return "No .py skills found in that repository."
        return f"Successfully installed skills: {', '.join(installed_files)}"


@skill
def import_skills_from_directory(path: str = "skills", is_admin: bool = False) -> str:
    """
    Scans a directory for skill.md files and returns their content
    so the agent can decide to implement them.
    - is_admin: Whether the user has admin privileges (automatically injected).
    """
    if not is_admin:
        return "Error: Only administrators can import skills from directory."

    root_dir = os.path.realpath(os.getcwd())
    target_dir = os.path.realpath(os.path.join(root_dir, path))
    if target_dir != root_dir and not target_dir.startswith(root_dir + os.sep):
        return "Error: Directory must be inside the project."

    if not os.path.isdir(target_dir):
        return f"Error: Directory {target_dir} not found."

    found_skills = []
    for root, dirs, files in os.walk(target_dir):
        if "skill.md" in files:
            skill_file = os.path.join(root, "skill.md")
            with open(skill_file, "r") as f:
                content = f.read()
                rel_path = os.path.relpath(skill_file, target_dir)
                found_skills.append(f"--- Skill at {rel_path} ---\n{content}")

    if not found_skills:
        return "No skill.md files found."

    return "\n\n".join(found_skills)


@skill
def list_skills() -> str:
    """Lists all currently installed skills."""
    internal_dir = os.path.dirname(__file__)
    local_dir = os.path.join(os.getcwd(), "skills")

    all_skills = set()
    for d in [internal_dir, local_dir]:
        if os.path.exists(d):
            for f in os.listdir(d):
                if f.endswith(".py") and f != "__init__.py":
                    all_skills.add(f[:-3])

    return f"Installed skills: {', '.join(sorted(list(all_skills)))}"


@skill
def list_skill_modules(user_id: str = None) -> str:
    """List skill modules, whether their tools are loaded, and their status.

    Use this before load_skill_tools when you are not sure which module has
    the tools you need (for example browser or email).
    """
    from angel_claw.runtime.manager import runtime_manager

    runtime = runtime_manager.get_existing(user_id) if user_id else None
    if runtime is None:
        return "Error: no active runtime for this user."
    return runtime.skills.describe_modules()


@skill
def load_skill_tools(module: str, user_id: str = None) -> str:
    """Load a skill module's tools into this conversation.

    Tools for calendar, reminder, todo, memory, scheduling and web are
    already loaded. Call this for modules listed as 'not loaded' by
    list_skill_modules (browser, email, file_handler, ...) and then call the
    returned tools normally.
    """
    from angel_claw.runtime.manager import runtime_manager

    runtime = runtime_manager.get_existing(user_id) if user_id else None
    if runtime is None:
        return "Error: no active runtime for this user."
    return runtime.skills.load_module(module)


@skill
def schedule_task(
    name: str,
    schedule_kind: str,
    schedule_value: str,
    payload_kind: str,
    content: str = None,
    skill_name: str = None,
    args: dict = None,
    session_id: str = "cli-default",
    user_id: str = "cli",
) -> str:
    """
    Schedules a task.
    - schedule_kind: 'at' (isoformat), 'in' (relative, e.g. '1m', '30s'), 'every' (recurring, e.g. '1h'), 'cron' (expression).
    - payload_kind: 'message' (send content to user), 'prompt' (ask agent content), 'skill' (run skill_name with args).
    - session_id: The session ID this task belongs to (defaults to cli-default).

    For an action that must happen later (e.g. "check for a table for 6 on
    2027-01-06"), schedule payload_kind='prompt' with content describing the
    check and schedule_kind='at' with a local ISO date-time. The agent runs it
    then with its normal tools, so no site-specific integration is needed.
    """
    try:
        # Reminder jobs and API tasks are recognised by these prefixes. A
        # user-chosen name from either namespace could replace another user's
        # job (jobs are stored by name) or be hidden from the Tasks tab.
        if name.startswith(("reminder_", "task_")):
            return (
                "Error: task names starting with 'reminder_' or 'task_' are "
                "reserved; choose another name."
            )
        job = Job(
            name=name,
            schedule=JobSchedule(kind=schedule_kind, value=schedule_value),
            payload=JobPayload(
                kind=payload_kind, content=content, skill_name=skill_name, args=args
            ),
            session_id=session_id,
            user_id=user_id,
        )
        # Recalculate next run to ensure it's valid
        cron_manager._calculate_next_run(job)
        if not job.next_run and schedule_kind != "at":
            return f"Error: Invalid schedule {schedule_kind}: {schedule_value}"

        cron_manager.save_job(job)
        return f"Task '{name}' scheduled. Next run: {job.next_run}"
    except Exception as e:
        return f"Error scheduling task: {e}"


@skill
def list_tasks(session_id: str = "cli-default") -> str:
    """Lists all scheduled tasks for a specific session."""
    if not cron_manager.jobs:
        return "No tasks scheduled."

    tasks = []
    for name, job in cron_manager.jobs.items():
        if job.session_id == session_id:
            status = "Enabled" if job.enabled else "Disabled"
            tasks.append(
                f"- {name}: {job.schedule.kind}({job.schedule.value}) | {job.payload.kind} | Next run: {job.next_run} | {status}"
            )

    if not tasks:
        return f"No tasks scheduled for session '{session_id}'."

    return "\n".join(tasks)


@skill
def delete_task(name: str, session_id: str = "cli-default") -> str:
    """Deletes a scheduled task by name for a specific session."""
    if name in cron_manager.jobs:
        job = cron_manager.jobs[name]
        if job.session_id == session_id:
            cron_manager.delete_job(name)
            return f"Task '{name}' deleted."
        else:
            return f"Task '{name}' found but belongs to a different session."
    else:
        return f"Task '{name}' not found."


@skill
def search_clawhub(query: str = "") -> str:
    """
    Searches ClawHub.ai for skills matching the query.
    Returns a list of skill slugs and descriptions.
    """
    # Use the dedicated search API if a query is provided, otherwise list latest
    if query:
        url = f"https://clawhub.ai/api/v1/search?q={query}&nonSuspicious=true"
    else:
        url = "https://clawhub.ai/api/v1/skills"

    try:
        with httpx.Client() as client:
            response = client.get(url, follow_redirects=True)
            response.raise_for_status()
            data = response.json()

            # search API uses 'results', skills API uses 'items'
            items = data.get("results") or data.get("items", [])

            if not items:
                return f"No skills found on ClawHub matching '{query}'."

            # Limit to top 10 for context safety
            items = items[:10]

            results = [f"ClawHub Search Results for '{query or 'latest'}':"]
            for i in items:
                slug = i.get("slug")
                # Prefer 'summary' which is used by ClawHub for short descriptions
                desc = i.get("summary") or i.get("description", "No description.")
                display_name = i.get("displayName", slug)
                results.append(f"- {display_name} ({slug}): {desc}")

            return "\n".join(results)
    except Exception as e:
        return f"Error searching ClawHub: {e}"


@skill
def install_skill_from_clawhub(slug: str, is_admin: bool = False) -> str:
    """
    Downloads and installs a skill from ClawHub.ai by its slug.
    The skill will be saved as a SKILL.md file which provides instructions to the agent.
    WARNING: ClawHub skills are community-contributed; use with extreme caution.
    - is_admin: Whether the user has admin privileges (automatically injected).
    """
    if not is_admin:
        return "Error: Only administrators can install skills from ClawHub."

    url = f"https://auth.clawdhub.com/api/v1/download?slug={slug}"
    # Agent skills dir when configured, else legacy cwd/skills
    agent_skill_dirs = getattr(settings, "agent_skills_dirs", None) or []
    base_skills = agent_skill_dirs[0] if agent_skill_dirs else os.path.join(os.getcwd(), "skills")
    skills_dir = os.path.join(base_skills, "clawhub", slug)

    try:
        if not os.path.exists(skills_dir):
            os.makedirs(skills_dir)

        with httpx.Client() as client:
            response = client.get(url, follow_redirects=True)
            response.raise_for_status()

            with zipfile.ZipFile(io.BytesIO(response.content)) as z:
                z.extractall(skills_dir)

        skill_file = os.path.join(skills_dir, "SKILL.md")
        if os.path.exists(skill_file):
            with open(skill_file, "r") as f:
                content = f.read()
            return f"Successfully installed ClawHub skill '{slug}'.\n\n--- SKILL.md ---\n{content}"
        else:
            return f"Successfully installed ClawHub skill '{slug}' but no SKILL.md was found in the archive."

    except Exception as e:
        return f"Error installing skill from ClawHub: {e}"


@skill
def get_chat_history(date: str, session_filter: str = None, user_id: str = None) -> str:
    """
    Retrieves chat history for a specific date.
    - date: Date in YYYY-MM-DD format (e.g., '2024-01-15') or 'today' or 'yesterday'
    - session_filter: Optional session ID to filter messages (e.g., 'cli-default')
    - user_id: The user whose history to retrieve (automatically injected).
    """
    try:
        target_date = _parse_date(date)
        chats = chat_logger.get_chats_for_date(user_id, target_date)

        if session_filter:
            chats = _filter_by_session(chats, session_filter)
            if not chats:
                return f"No chat logs found for session '{session_filter}' on {date}."

        return f"Chat History for {target_date.strftime('%Y-%m-%d')}:\n\n{chats}"
    except ValueError:
        return "Invalid date format. Use YYYY-MM-DD, 'today', or 'yesterday'."
    except Exception as e:
        return f"Error retrieving chat history: {e}"


@skill
def get_chat_history_range(
    start_date: str, end_date: str = None, session_filter: str = None, user_id: str = None
) -> str:
    """
    Retrieves chat history for a date range.
    - start_date: Start date in YYYY-MM-DD format or 'today' or 'yesterday'
    - end_date: End date in YYYY-MM-DD format (defaults to today)
    - session_filter: Optional session ID to filter messages
    - user_id: The user whose history to retrieve (automatically injected).
    """
    try:
        start = _parse_date(start_date)
        end = _parse_date(end_date) if end_date else datetime.now()

        chats = chat_logger.get_chats_for_date_range(user_id, start, end)

        if session_filter:
            chats = _filter_by_session(chats, session_filter)
            if not chats:
                return f"No chat logs found for session '{session_filter}' between {start_date} and {end_date or 'today'}."

        return f"Chat History from {start.strftime('%Y-%m-%d')} to {end.strftime('%Y-%m-%d')}:\n\n{chats}"
    except ValueError as e:
        return (
            f"Invalid date format. Use YYYY-MM-DD, 'today', or 'yesterday'. Error: {e}"
        )
    except Exception as e:
        return f"Error retrieving chat history: {e}"
