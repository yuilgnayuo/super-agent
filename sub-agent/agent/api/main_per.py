"""Legacy import path. HTTP routes and session state belong to agent.api.main."""
from .main import (
    app, sessions, plans, per_orchestrators, intent_recognizer, mode_selector,
    CreateSessionRequest, ApprovePlanRequest, create_session, get_session,
    get_per_stats, stream_session, approve_plan, cancel_session, list_tools, root,
    PEROrchestrator, run_session, get_llm_client, session_tools,
)
from ..tools import create_default_tool_registry

# Legacy Python callers can still customize a private registry.
tool_registry = create_default_tool_registry()


async def run_session_with_per(session, streamer):
    return await run_session(session, streamer, registry=tool_registry,
                             tools_factory=session_tools, client_factory=get_llm_client)
