"""
ADA 0.4 Canonical HostController CLI (Phase 1.2-A).
Unified entry point for `ada`, `python -m ada`, and `python -m ada.cli`.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Optional, Sequence

from ada.agent.events import AgentEvent
from ada.config.loader import load_config
from ada.config.providers import ProviderConfigStore, ProviderProfile
from ada.core.controller import HostController, HostResult


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ada",
        description="ADA 0.4 — Adaptive Development Assistant (HostController CLI)",
    )
    parser.add_argument("--workspace", type=Path, default=None, help="Target workspace directory")
    parser.add_argument("--mode", choices=["ASK", "ARCHITECT", "CODE"], default="CODE", help="Initial governance mode")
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
    parser.add_argument("--serve", action="store_true", help="Start the local Developer Studio HTTP/SSE/WS server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host for --serve (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port for --serve (default: 8765)")
    parser.add_argument("--studio-token", default=None, help="Bearer token for --serve (or set ADA_STUDIO_TOKEN)")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    root = Path.cwd()
    if args.workspace:
        root = args.workspace.resolve().parent

    if args.provider:
        os.environ["ADA_PROVIDER"] = args.provider
    if args.model:
        os.environ["ADA_MODEL"] = args.model
    if args.base_url:
        os.environ["ADA_BASE_URL"] = args.base_url
    if args.profile:
        os.environ["ADA_PROVIDER_PROFILE"] = args.profile

    if args.save_profile:
        config = load_config(root)
        if not args.provider or not args.model:
            raise SystemExit("--save-profile requires --provider and --model")
        ProviderConfigStore(config.provider_config_path).save(
            ProviderProfile(args.save_profile, args.provider, args.model, args.base_url, args.api_key_env)
        )
        print(f"Saved provider profile: {args.save_profile}")
        return 0

    if args.serve:
        from ada.api.server import run_studio_server
        target_ws = args.workspace.resolve() if args.workspace else None
        return run_studio_server(
            workspace_path=target_ws,
            root_path=root,
            host=args.host,
            port=args.port,
            token=args.studio_token,
        )

    def approve(prompt: str) -> bool:
        answer = input(f"\n[APPROVAL] {prompt} [y/N] ")
        return answer.strip().lower() in {"y", "yes", "s", "si"}

    def show(event: AgentEvent) -> None:
        if event.type == "tool_start":
            print(f"\n[TOOL] {event.message}: {event.data}")
        elif event.type in {"tool_result", "tool_error", "error"}:
            print(f"\n[{event.type.upper()}] {event.message}")

    target_ws = args.workspace.resolve() if args.workspace else None
    controller = HostController(workspace_path=target_ws, approval_callback=approve, root_path=root)

    if args.check_connection:
        res = controller.check_connection()
        if res.get("status") != "ok":
            raise SystemExit(f"Provider connection failed: {res.get('error')}")
        print(f"Provider connection OK: {res.get('model')}")
        return 0

    if args.fetch_web:
        try:
            print(controller.fetch_web(args.fetch_web))
        except Exception as error:
            raise SystemExit(f"Web fetch failed: {error}") from error
        return 0

    if args.search_web:
        try:
            print(controller.search_web(args.search_web))
        except Exception as error:
            raise SystemExit(f"Web search failed: {error}") from error
        return 0

    if args.list_sessions:
        for session_id in controller.list_sessions():
            print(session_id)
        return 0

    req_session_id = None if args.new_session else args.session
    if args.session and not args.new_session:
        existing = controller.get_session(args.session)
        if existing is None:
            raise SystemExit(f"Session not found: {args.session}")

    session_state = controller.start_session(session_id=req_session_id, mode=args.mode)
    print(f"ADA lista. Workspace: {controller.workspace} | Modo: {session_state.active_mode}")
    print("Escribe 'salir' para terminar.")

    try:
        while True:
            try:
                prompt = input("\nTu > ")
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if prompt.strip().lower() in {"salir", "exit", "quit"}:
                break

            result: HostResult = controller.send_message(
                session_id=session_state.session_id,
                prompt=prompt,
                on_event=show,
            )
            print(f"\nADA > {result.output}")
    finally:
        controller.close_session(session_state.session_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
