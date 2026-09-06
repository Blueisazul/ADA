"""
ADA Developer CLI Interface (Phase 12.7)
Provides a clean, decoupled CLI for interacting with ADA Service Runtime
via the Transport Client Layer.
"""

import sys
import os
import time
import argparse
from typing import Optional, List, Dict, Any

from ada.transport.client import create_cli_client, HTTPTransportClient, DirectTransportClient
from ada.service.events import ServiceEvent, ServiceEventType


VERSION = "0.2.0"
SERVICE_CONTRACT_VERSION = "0.2.0"

# Exit Codes
EXIT_SUCCESS = 0
EXIT_FAILURE = 1
EXIT_INVALID_USAGE = 2
EXIT_NOT_FOUND = 3
EXIT_CANCELLED = 4
EXIT_BLOCKED = 5


def format_event(evt: ServiceEvent) -> str:
    """Formats technical ServiceEvents into clean, readable CLI output."""
    etype = evt.event_type
    seq = evt.sequence
    ts = evt.timestamp
    payload = evt.payload or {}
    
    if etype == ServiceEventType.REQUEST_ACCEPTED:
        return f"[+] [SEQ {seq}] Request accepted ({ts})"
    elif etype == ServiceEventType.PLANNING_STARTED:
        return f"[>] [SEQ {seq}] Planning project..."
    elif etype == ServiceEventType.PLAN_CREATED:
        task_count = payload.get("task_count", "?")
        return f"[+] [SEQ {seq}] Plan created ({task_count} tasks)"
    elif etype == ServiceEventType.TASK_STARTED:
        tid = evt.task_id or payload.get("task_id", "unknown")
        title = payload.get("title", "")
        desc = f" - {title}" if title else ""
        return f"[>] [SEQ {seq}] Task started: {tid}{desc}"
    elif etype == ServiceEventType.TASK_COMPLETED:
        tid = evt.task_id or payload.get("task_id", "unknown")
        duration = payload.get("duration_ms", 0)
        return f"[+] [SEQ {seq}] Task completed: {tid} ({duration}ms)"
    elif etype == ServiceEventType.TASK_FAILED:
        tid = evt.task_id or payload.get("task_id", "unknown")
        err = payload.get("error", "Unknown error")
        return f"[!] [SEQ {seq}] Task failed: {tid} ({err})"
    elif etype == ServiceEventType.VERIFICATION_STARTED:
        return f"[>] [SEQ {seq}] Verification started"
    elif etype == ServiceEventType.VERIFICATION_PASSED:
        return f"[+] [SEQ {seq}] Verification passed"
    elif etype == ServiceEventType.VERIFICATION_FAILED:
        return f"[!] [SEQ {seq}] Verification failed"
    elif etype == ServiceEventType.REQUEST_CANCEL_REQUESTED:
        return f"[-] [SEQ {seq}] Cancellation requested by user..."
    elif etype == ServiceEventType.REQUEST_CANCELLED:
        return f"[-] [SEQ {seq}] Request cancelled successfully ({ts})"
    elif etype == ServiceEventType.PROJECT_COMPLETED:
        return f"[+] [SEQ {seq}] Project execution completed successfully"
    elif etype == ServiceEventType.REQUEST_FAILED:
        err = payload.get("error", "Execution failed")
        return f"[!] [SEQ {seq}] Request failed: {err}"
    else:
        val = etype.value if hasattr(etype, "value") else str(etype)
        return f"[*] [SEQ {seq}] {val} ({ts})"


def build_parser() -> argparse.ArgumentParser:
    """Builds the main command-line argument parser."""
    parser = argparse.ArgumentParser(
        prog="ada",
        description="ADA AI Developer Agent CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    
    parser.add_argument("--server", type=str, default=None, help="ADA server URL for remote HTTP transport (e.g. http://127.0.0.1:8000)")
    parser.add_argument("--token", type=str, default="dev-token-a", help="Authentication token (default: dev-token-a)")
    parser.add_argument("--version", action="store_true", help="Display ADA CLI version information")
    
    subparsers = parser.add_subparsers(dest="command", help="Available subcommands")
    
    # run
    p_run = subparsers.add_parser("run", help="Submit an objective for ADA to execute")
    p_run.add_argument("objective", type=str, help="Objective or task description")
    p_run.add_argument("-w", "--workspace", type=str, default=os.getcwd(), help="Target workspace path (default: current directory)")
    p_run.add_argument("--request-id", type=str, default=None, help="Optional custom request ID")
    
    # status
    p_status = subparsers.add_parser("status", help="Get current status of a request")
    p_status.add_argument("request_id", type=str, help="Target request ID")
    
    # events
    p_events = subparsers.add_parser("events", help="List events produced by a request")
    p_events.add_argument("request_id", type=str, help="Target request ID")
    p_events.add_argument("--after", type=int, default=None, help="Sequence number to fetch events after")
    
    # result
    p_result = subparsers.add_parser("result", help="Get final result of a request")
    p_result.add_argument("request_id", type=str, help="Target request ID")
    
    # cancel
    p_cancel = subparsers.add_parser("cancel", help="Cancel an active request")
    p_cancel.add_argument("request_id", type=str, help="Target request ID")
    
    # version subcommand
    subparsers.add_parser("version", help="Display version information")
    
    return parser


def cmd_run(args, client) -> int:
    objective = (args.objective or "").strip()
    if not objective:
        print("ERROR: Objective cannot be empty.", file=sys.stderr)
        return EXIT_INVALID_USAGE
        
    workspace = os.path.abspath(args.workspace)
    if not os.path.exists(workspace):
        print(f"ERROR: Workspace directory '{workspace}' does not exist.", file=sys.stderr)
        return EXIT_INVALID_USAGE
        
    submit_res = client.submit(objective=objective, workspace=workspace, request_id=args.request_id)
    if "error" in submit_res and "status" not in submit_res:
        err = submit_res["error"]
        msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
        code = err.get("code", "SUBMIT_FAILED") if isinstance(err, dict) else "SUBMIT_FAILED"
        print(f"ADA ERROR [{code}]: {msg}", file=sys.stderr)
        return EXIT_FAILURE
        
    req_id = submit_res["request_id"]
    print("=" * 60)
    print("ADA Agent Execution")
    print("=" * 60)
    print(f"Request ID:  {req_id}")
    print(f"Workspace:   {workspace}")
    print(f"Objective:   {objective}")
    print("=" * 60)
    print()
    
    try:
        for evt in client.stream_events(req_id):
            print(format_event(evt))
            sys.stdout.flush()
    except KeyboardInterrupt:
        print("\n[!] Cancellation requested by user (Ctrl+C)...")
        client.cancel(req_id)
        print("[*] Waiting for process termination and cancellation confirmation...")
        for _ in range(50):
            st_data = client.get_status(req_id)
            if st_data.get("status") in ("CANCELLED", "FAILED", "COMPLETED", "BLOCKED"):
                break
            time.sleep(0.2)
        print("[-] Request cancelled.")
        return EXIT_CANCELLED

    print()
    print("=" * 60)
    result_res = client.get_result(req_id)
    status_str = result_res.get("status", "UNKNOWN")
    success = result_res.get("success", False)
    print(f"Final Status: {status_str} (Success: {success})")
    if result_res.get("error"):
        print(f"Error: {result_res['error']}")
    print("=" * 60)
    
    if status_str == "COMPLETED":
        return EXIT_SUCCESS
    elif status_str == "CANCELLED":
        return EXIT_CANCELLED
    elif status_str == "BLOCKED":
        return EXIT_BLOCKED
    else:
        return EXIT_FAILURE


def cmd_status(args, client) -> int:
    req_id = args.request_id
    res = client.get_status(req_id)
    if "error" in res and "status" not in res:
        err = res["error"]
        code = err.get("code", "ERROR") if isinstance(err, dict) else "ERROR"
        msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
        print(f"ADA ERROR [{code}]: {msg}", file=sys.stderr)
        return EXIT_NOT_FOUND if code == "REQUEST_NOT_FOUND" else EXIT_FAILURE
        
    print("ADA Request Status")
    print("-" * 50)
    print(f"Request ID:             {res.get('request_id', req_id)}")
    print(f"Status:                 {res.get('status', 'UNKNOWN')}")
    print(f"Workspace:              {res.get('workspace', 'N/A')}")
    print(f"Owner:                  {res.get('owner_principal_id', 'N/A')}")
    print(f"Cancellation Requested: {res.get('cancellation_requested', False)}")
    print("-" * 50)
    return EXIT_SUCCESS


def cmd_events(args, client) -> int:
    req_id = args.request_id
    res = client.get_events(req_id, after_sequence=args.after)
    if "error" in res and "events" not in res:
        err = res["error"]
        code = err.get("code", "ERROR") if isinstance(err, dict) else "ERROR"
        msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
        print(f"ADA ERROR [{code}]: {msg}", file=sys.stderr)
        return EXIT_NOT_FOUND if code == "REQUEST_NOT_FOUND" else EXIT_FAILURE
        
    events = res.get("events", [])
    print(f"ADA Request Events (Request ID: {req_id})")
    print("-" * 60)
    if not events:
        print("(No events found)")
    for e_dict in events:
        evt_type = ServiceEventType(e_dict["event_type"]) if e_dict.get("event_type") in ServiceEventType._value2member_map_ else ServiceEventType.REQUEST_ACCEPTED
        evt = ServiceEvent.create(
            request_id=e_dict["request_id"],
            sequence=e_dict["sequence"],
            event_type=evt_type,
            project_id=e_dict.get("project_id"),
            task_id=e_dict.get("task_id"),
            payload=e_dict.get("payload"),
        )
        print(format_event(evt))
    print("-" * 60)
    return EXIT_SUCCESS


def cmd_result(args, client) -> int:
    req_id = args.request_id
    res = client.get_result(req_id)
    if "error" in res and "status" not in res:
        err = res["error"]
        code = err.get("code", "ERROR") if isinstance(err, dict) else "ERROR"
        msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
        print(f"ADA ERROR [{code}]: {msg}", file=sys.stderr)
        return EXIT_NOT_FOUND if code == "REQUEST_NOT_FOUND" else EXIT_FAILURE
        
    status_str = res.get("status", "UNKNOWN")
    if status_str in ("RUNNING", "PLANNING", "ACCEPTED"):
        print(f"Request '{req_id}' is currently active (Status: {status_str}). Result pending.")
        return EXIT_SUCCESS
        
    print("ADA Execution Result")
    print("-" * 50)
    print(f"Request ID:  {req_id}")
    print(f"Status:      {status_str}")
    print(f"Success:     {res.get('success', False)}")
    if res.get("error"):
        print(f"Error:       {res.get('error')}")
    print("-" * 50)
    
    if status_str == "COMPLETED":
        return EXIT_SUCCESS
    elif status_str == "CANCELLED":
        return EXIT_CANCELLED
    elif status_str == "BLOCKED":
        return EXIT_BLOCKED
    else:
        return EXIT_FAILURE


def cmd_cancel(args, client) -> int:
    req_id = args.request_id
    res = client.cancel(req_id)
    if "error" in res and "cancellation_requested" not in res:
        err = res["error"]
        code = err.get("code", "ERROR") if isinstance(err, dict) else "ERROR"
        msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
        print(f"ADA ERROR [{code}]: {msg}", file=sys.stderr)
        return EXIT_NOT_FOUND if code == "REQUEST_NOT_FOUND" else EXIT_FAILURE
        
    print(f"Cancellation requested for request '{req_id}'.")
    return EXIT_SUCCESS


def cmd_version(args, client) -> int:
    print(f"ADA CLI v{VERSION} (Service Contract v{SERVICE_CONTRACT_VERSION})")
    return EXIT_SUCCESS


def main(argv: Optional[List[str]] = None) -> int:
    """CLI Entry Point."""
    parser = build_parser()
    args = parser.parse_args(argv)
    
    if args.version:
        print(f"ADA CLI v{VERSION} (Service Contract v{SERVICE_CONTRACT_VERSION})")
        return EXIT_SUCCESS
        
    if not args.command:
        parser.print_help()
        return EXIT_INVALID_USAGE
        
    client = create_cli_client(server_url=args.server, credential=args.token)
    
    if args.command == "run":
        return cmd_run(args, client)
    elif args.command == "status":
        return cmd_status(args, client)
    elif args.command == "events":
        return cmd_events(args, client)
    elif args.command == "result":
        return cmd_result(args, client)
    elif args.command == "cancel":
        return cmd_cancel(args, client)
    elif args.command == "version":
        return cmd_version(args, client)
    else:
        parser.print_help()
        return EXIT_INVALID_USAGE


if __name__ == "__main__":
    sys.exit(main())

