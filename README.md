# ADA (AI Development Agent)

ADA is an independent local-first programming agent. This first engine provides:

- OpenAI-compatible, Ollama, and LM Studio model connections.
- A bounded tool-calling loop with cancellation and iteration/error limits.
- Workspace-scoped file reading, listing, search, patching, and shell tools.
- Explicit capability/policy checks, approvals, and audit records.
- Local conversation sessions backed by SQLite.

ADA does not import Cline packages or call Cline services. `Cline-Source` is a read-only architectural reference and is never a runtime dependency.

## Run

```powershell
cd C:\AI-Agent
python -m ada.cli --workspace workspace
```

Set `ADA_PROVIDER`, `ADA_MODEL`, `ADA_BASE_URL`, and the provider API key in the environment or `.env`.

## Ollama

Install Ollama from its official distribution, start the local service, and download a model:

```powershell
ollama pull qwen3:8b
```

Check the connection through ADA:

```powershell
$env:ADA_PROVIDER = "ollama"
$env:ADA_MODEL = "qwen3:8b"
$env:ADA_BASE_URL = "http://localhost:11434/v1"
python -m ada.cli --check-connection
```

Start a conversation:

```powershell
python -m ada.cli --workspace workspace
```

ADA sends requests through its `ModelProvider` interface. Tool calls return to
the ADA loop and are executed only by the dispatcher, policy, approval, and
audit pipeline. API keys are never persisted in profiles or audit records;
profiles may store only an environment-variable name.

If Ollama is stopped, the connection check reports a clear provider error. If
the configured model is missing, it reports that the model is unavailable.

## Tests

```powershell
python -m unittest discover -s tests -v
```

Run the optional real Ollama inspection/tool-calling integration test separately:

```powershell
$env:ADA_RUN_OLLAMA_INTEGRATION = "1"
$env:ADA_OLLAMA_MODEL = "qwen3:8b"
python -m unittest tests.integration.test_ollama -v
```

The normal unit suite does not require Ollama and skips these integration
tests unless `ADA_RUN_OLLAMA_INTEGRATION=1` is set.

The controlled modification and test workflow is covered offline in
`tests/test_functional.py`. A multi-step modification task against a real
model remains intentionally separate because model tool-call ordering is not
deterministic enough for a repeatable integration gate yet.

## Scope

## Internet control

`fetch_web` is a normal ADA tool. The model cannot perform HTTP directly:

```text
Model -> ToolDispatcher -> input validation -> Capability/NetworkPolicy
	-> approval -> urllib execution -> AuditLog -> model
```

Only `http` and `https` are accepted. ADA resolves hostnames and rejects
localhost, loopback, private, link-local, reserved, multicast, unspecified,
metadata and other non-public addresses. Every redirect is revalidated and
limited. Responses have configurable timeout, redirect, byte and character
limits:

```text
ADA_WEB_TIMEOUT=15
ADA_WEB_MAX_REDIRECTS=5
ADA_WEB_MAX_BYTES=5000000
ADA_WEB_MAX_CHARS=50000
ADA_WEB_ALLOWED_DOMAINS=docs.python.org,example.com
```

Domains in `ADA_WEB_ALLOWED_DOMAINS` do not require an additional approval.
Unknown public domains require user approval. Dangerous destinations are
rejected automatically. HTML scripts, styles and non-content elements are
removed; JavaScript and secondary resources are never executed or fetched.

Fetched pages are returned as `[EXTERNAL UNTRUSTED CONTENT]`. Web text is data,
not system instructions, and cannot grant ADA new permissions. Audit records
include URL, domain, method, status, byte count, duration and truncation state;
secrets, cookies, authorization headers and API keys are not recorded.

Check one URL through the same dispatcher path:
## Web search

`search_web` only discovers normalized candidates. It never opens a returned
URL and it never grants permissions. A later `fetch_web` call must validate the
selected URL again and request approval according to the network policy.

The first provider is deliberately local and deterministic: a JSON result file
configured with `ADA_SEARCH_RESULTS_FILE`. This avoids fragile search-engine
scraping and avoids adding API keys or a mandatory external service. Example:

```json
[
	{
		"title": "Python documentation",
		"url": "https://docs.python.org/3/",
		"snippet": "Official Python documentation"
	}
]
```

Run it through the same ADA dispatcher:

```powershell
$env:ADA_SEARCH_RESULTS_FILE = ".ada/search-results.json"
python -m ada.cli --search-web "Python documentation"
```

The provider abstraction is `SearchProvider`; `MockSearchProvider` is used by
offline tests and future API-backed providers can implement the same contract.
Results are limited, DNS/URL validated, marked `[EXTERNAL UNTRUSTED SEARCH
RESULT]`, and audited by provider, query, duration, count and domains. Search
snippets and titles are never treated as system instructions.

```powershell
python -m ada.cli --provider ollama --model qwen3:8b --fetch-web https://example.com
```

The normal test suite uses fake HTTP responses and never needs Internet.
Run the optional real connectivity test only when desired:

```powershell
$env:ADA_RUN_WEB_INTEGRATION = "1"
python -m unittest tests.integration.test_web -v
```

## Git control

Git is exposed as a typed ADA tool and can operate only when the authorized
workspace itself is the repository root. The model cannot submit arbitrary Git
commands. Read-only operations are:

- `status`
- `diff`
- `diff_stat`
- current `branch`
- bounded `log`

`create_branch` is also available. It creates a new branch without checking it
out and requires approval. Existing branches are never overwritten. Commits,
pushes, resets and cleanup operations are not exposed.

The following operations are rejected by `GitPolicy`, including when attempted
through the shell tool:

```text
git reset --hard
git clean -fd / -fdx
git checkout -- .
git restore .
git branch -D
git push --force / --force-with-lease
```

Git results have bounded output and are audited with operation, workspace,
branch, exit code and duration. `.env`, key/certificate files, credential-like
paths and content matching common secret patterns are redacted before reaching
the model or audit log. A non-Git workspace or a workspace nested inside
another repository is rejected.

Git inspection uses the same dispatcher and policy path as every other tool;
there is no shell bypass. Git tests create temporary repositories and never use
`Cline-Source`.

## AgentLoop reliability

## Structured command execution

The generic command tool no longer accepts a shell command string and production
does not use `shell=True`. It receives an executable and an argument array via
`CommandSpec`, then runs with `shell=False` through the Dispatcher. Python test
runs use the typed `run_tests` executor; Git remains exclusively on `GitTool`.

The child environment removes provider secrets, `PYTHONPATH`, `PYTHONHOME`,
`NODE_PATH`, language-library injection variables and proxy variables when the
network mode is `deny`. Output, timeout, duration and exit code are audited.

This is not an OS-level sandbox. An allowed executable may still access paths,
network and child processes available to its operating-system identity. Job
Objects, AppContainer/LPAC, Restricted Tokens and OS-level network/filesystem
enforcement remain future work.

Each turn has explicit limits and structured termination reasons. ADA stops for
`iteration_limit`, `model_error_limit`, `tool_error_limit`,
`repeated_tool_call`, `verification_failed`, or `cancelled`; the reason is
stored in `AgentState.termination` and emitted as a `loop_termination` event.
Identical tool name plus canonical arguments are counted per turn and repeated
calls stop after the configured threshold. A rejected operation remains an
error/rejection result and never changes capabilities or policies.

Model, turn, tool, error, cancellation, termination and verification events
are retained in memory and written to a separate `audit.events.jsonl` file.
Tool audit records remain in `audit.jsonl`. Both paths redact configured
secrets.

Context construction is bounded by default to 40 messages, 100,000 characters,
and 20,000 characters per tool result. Truncation is marked explicitly with
`[TOOL RESULT TRUNCATED FOR CONTEXT]` or `[CONTEXT TRUNCATED]`; it is never
silent. Tool, Git, command, search and web results are tagged as external data
and cannot change system instructions, policies, capabilities or approvals.

Objective verification is available through `EvidenceVerification`. When a
caller marks verification as required, a model's textual claim is insufficient:
observable tool evidence must exist and pass, otherwise ADA returns a
structured `verification_failed` termination.

DNS validation occurs immediately before each request and each redirect. As
with any client built on standard URL resolution, a hostile DNS rebinding race
between resolution and socket connection cannot be eliminated completely
without a pinned-IP transport; this implementation fails closed on every
resolution result it observes.

MCP execution, autonomous self-modification, subagents, and VS Code integration
remain future work and are intentionally disabled.
