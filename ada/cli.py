import argparse
import uuid
from pathlib import Path

from ada.agent.events import AgentEvent
from ada.agent.state import AgentState
from ada.application import build_orchestrated_application
from ada.config.loader import load_config
from ada.config.providers import ProviderConfigStore, ProviderProfile
from ada.orchestrator import format_orchestrator_result
from ada.planning.policy import should_plan
from ada.sessions.models import Session
from ada.sessions.sqlite import SQLiteSessionStore


def main() -> None:
    parser = argparse.ArgumentParser(description="ADA independent AI Development Agent")
    parser.add_argument("--workspace", type=Path, default=None)
    parser.add_argument("--provider", help="Provider override for this run")
    parser.add_argument("--model", help="Model override for this run")
    parser.add_argument("--base-url", help="OpenAI-compatible base URL override")
    parser.add_argument("--profile", help="Saved provider profile name")
    parser.add_argument("--session", help="Continue an existing session")
    parser.add_argument("--new-session", action="store_true", help="Start a fresh session")
    parser.add_argument("--list-sessions", action="store_true", help="List local session ids and exit")
    parser.add_argument("--save-profile", metavar="NAME", help="Persist a provider profile and exit")
    parser.add_argument("--api-key-env", help="Environment variable name for a provider API key")
    parser.add_argument("--check-connection", action="store_true", help="Check the configured model provider and model")
    parser.add_argument("--fetch-web", help="Fetch one URL through ADA network policy")
    parser.add_argument("--search-web", help="Search the configured ADA search provider")
    args = parser.parse_args()
    root = Path.cwd()
    if args.workspace:
        root = args.workspace.resolve().parent
    if args.provider:
        import os
        os.environ["ADA_PROVIDER"] = args.provider
    if args.model:
        import os
        os.environ["ADA_MODEL"] = args.model
    if args.base_url:
        import os
        os.environ["ADA_BASE_URL"] = args.base_url
    if args.profile:
        import os
        os.environ["ADA_PROVIDER_PROFILE"] = args.profile
    if args.save_profile:
        config = load_config(root)
        if not args.provider or not args.model:
            raise SystemExit("--save-profile requires --provider and --model")
        ProviderConfigStore(config.provider_config_path).save(
            ProviderProfile(args.save_profile, args.provider, args.model, args.base_url, args.api_key_env)
        )
        print(f"Saved provider profile: {args.save_profile}")
        return
    def approve(prompt: str) -> bool:
        answer = input(f"\n[APPROVAL] {prompt} [y/N] ")
        return answer.strip().lower() in {"y", "yes", "s", "si"}
    def show(event: AgentEvent) -> None:
        if event.type == "tool_start":
            print(f"\n[TOOL] {event.message}: {event.data}")
        elif event.type in {"tool_result", "tool_error", "error"}:
            print(f"\n[{event.type.upper()}] {event.message}")
    orchestrator, loop, workspace = build_orchestrated_application(root, approve, args.workspace.resolve() if args.workspace else None)
    if args.check_connection:
        try:
            loop.model.check_connection()
        except Exception as error:
            raise SystemExit(f"Provider connection failed: {error}") from error
        print(f"Provider connection OK: {getattr(loop.model, 'model', 'configured model')}")
        return
    if args.fetch_web:
        try:
            print(loop.dispatcher.dispatch("fetch_web", {"url": args.fetch_web, "purpose": "CLI connectivity check"}))
        except Exception as error:
            raise SystemExit(f"Web fetch failed: {error}") from error
        return
    if args.search_web:
        try:
            print(loop.dispatcher.dispatch("search_web", {"query": args.search_web}))
        except Exception as error:
            raise SystemExit(f"Web search failed: {error}") from error
        return
    state = AgentState()
    session_store = SQLiteSessionStore(root / ".ada/sessions.sqlite3")
    if args.list_sessions:
        for session_id in session_store.list_ids():
            print(session_id)
        return
    existing = None if args.new_session or not args.session else session_store.load(args.session)
    if args.session and existing is None:
        raise SystemExit(f"Session not found: {args.session}")
    session = existing or Session(uuid.uuid4().hex, state.messages)
    state.messages = list(session.messages)
    print(f"ADA lista. Workspace: {workspace}")
    print("Escribe 'salir' para terminar.")
    while True:
        try:
            prompt = input("\nTu > ")
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if prompt.strip().lower() in {"salir", "exit", "quit"}:
            break
        loop.on_event = show
        if should_plan(prompt):
            print(f"\n[MODO] Tarea planificada -> Orchestrator")
            res = orchestrator.run_planned_task(prompt, state=state)
            print(f"\nADA > {format_orchestrator_result(res)}")
        else:
            print(f"\n[MODO] Conversación directa -> AgentLoop")
            print(f"\nADA > {loop.run(prompt, state)}")
        session.messages = state.messages
        session_store.save(session)


if __name__ == "__main__":
    main()
