"""Angel Claw — agent runtime library + CLI."""

__all__ = ["Agent", "get_active_agent"]


def __getattr__(name):
    # Lazy so `import angel_claw` stays side-effect free and fast.
    if name in ("Agent", "get_active_agent"):
        from .agent import Agent, get_active_agent

        return {"Agent": Agent, "get_active_agent": get_active_agent}[name]
    raise AttributeError(name)
