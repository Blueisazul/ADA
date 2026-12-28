"""
[DEPRECATED — Legacy ADA 0.2/0.3 Service CLI]
Retained temporarily for legacy service consumers; canonical ADA 0.4 CLI is `ada.cli.host_cli` (`ada.cli:main`).
ADA vNext — Developer CLI Interface
Command-line interface for submitting objectives, querying status, streaming events, getting results and requesting process cancellation.
"""

import argparse
import sys
import os

from ada.service.runtime import ADAServiceRuntime
from ada.transport.client import DirectTransportClient

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ada", description="ADA Developer CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # run command
    p_run = subparsers.add_parser("run", help="Submit a new objective")
    p_run.add_argument("--objective", "-o", required=True, help="Human objective description")
    p_run.add_argument("--workspace", "-w", required=True, help="Workspace directory path")
    p_run.add_argument("--request-id", "-r", help="Optional request ID")
    p_run.add_argument("--db-path", help="SQLite database path", default=".ada/ada.db")

    # status command
    p_status = subparsers.add_parser("status", help="Get status of a request")
    p_status.add_argument("request_id", help="Request ID")
    p_status.add_argument("--db-path", help="SQLite database path", default=".ada/ada.db")

    # events command
    p_events = subparsers.add_parser("events", help="Get events for a request")
    p_events.add_argument("request_id", help="Request ID")
    p_events.add_argument("--after-sequence", type=int, help="Optional sequence offset")
    p_events.add_argument("--db-path", help="SQLite database path", default=".ada/ada.db")

    # result command
    p_result = subparsers.add_parser("result", help="Get result of a request")
    p_result.add_argument("request_id", help="Request ID")
    p_result.add_argument("--db-path", help="SQLite database path", default=".ada/ada.db")

    # cancel command
    p_cancel = subparsers.add_parser("cancel", help="Cancel an active request")
    p_cancel.add_argument("request_id", help="Request ID")
    p_cancel.add_argument("--db-path", help="SQLite database path", default=".ada/ada.db")

    return parser

def main(args=None) -> int:
    parser = build_parser()
    parsed = parser.parse_args(args)

    from ada.persistence.store import SQLitePersistenceStore
    store = SQLitePersistenceStore(parsed.db_path)
    runtime = ADAServiceRuntime(persistence_store=store)
    client = DirectTransportClient(runtime=runtime, credential="dev-token-a")

    try:
        if parsed.command == "run":
            res = client.submit(objective=parsed.objective, workspace=parsed.workspace, request_id=parsed.request_id)
            print(f"Request submitted successfully. ID: {res.get('request_id')} | Status: {res.get('status')}")
            for evt in client.stream_events(res["request_id"]):
                print(f"  [EVENT {evt.sequence}] {evt.event_type.value} - Task: {evt.task_id or 'N/A'}")
            st = client.get_status(res["request_id"])
            print(f"Final Status: {st.get('status')}")
            return 0

        elif parsed.command == "status":
            st = client.get_status(parsed.request_id)
            print(f"Request '{parsed.request_id}' status: {st.get('status')}")
            return 0

        elif parsed.command == "events":
            evts_res = client.get_events(parsed.request_id, after_sequence=parsed.after_sequence)
            print(f"Events for '{parsed.request_id}' ({evts_res.get('count', 0)} total):")
            for e in evts_res.get("events", []):
                print(f"  [{e['sequence']}] {e['event_type']} - {e.get('timestamp')}")
            return 0

        elif parsed.command == "result":
            res_obj = client.get_result(parsed.request_id)
            print(f"Result for '{parsed.request_id}': status={res_obj.get('status')}")
            import json
            print(json.dumps(res_obj.get("result", res_obj), indent=2))
            return 0

        elif parsed.command == "cancel":
            c_res = client.cancel(parsed.request_id)
            print(f"Cancel request result: {c_res}")
            return 0

    finally:
        runtime.shutdown()
        store.close()

    return 0

if __name__ == "__main__":
    sys.exit(main())
