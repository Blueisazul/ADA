READ_FILES = {"type": "object", "properties": {"paths": {"type": "array", "items": {"type": "string"}}}, "required": ["paths"], "additionalProperties": False}
LIST_FILES = {"type": "object", "properties": {"path": {"type": "string"}}, "required": [], "additionalProperties": False}
SEARCH = {"type": "object", "properties": {"query": {"type": "string"}, "path": {"type": "string"}}, "required": ["query"], "additionalProperties": False}
APPLY_PATCH = {
    "type": "object",
    "properties": {
        "path": {"type": "string"},
        "content": {"type": "string"},
        "expected_old": {"type": "string"},
        "hunks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"old": {"type": "string"}, "new": {"type": "string"}},
                "required": ["old", "new"],
                "additionalProperties": False,
            },
        },
        "dry_run": {"type": "boolean"},
    },
    "required": ["path"],
    "additionalProperties": False,
}
SHELL = {"type": "object", "properties": {"executable": {"type": "string"}, "arguments": {"type": "array", "items": {"type": "string"}}, "network_mode": {"type": "string", "enum": ["deny", "inherit"]}}, "required": ["executable", "arguments"], "additionalProperties": False}
RUN_TESTS = {"type": "object", "properties": {"arguments": {"type": "array", "items": {"type": "string"}}}, "required": [], "additionalProperties": False}
FETCH_WEB = {"type": "object", "properties": {"url": {"type": "string"}, "purpose": {"type": "string"}}, "required": ["url"], "additionalProperties": False}
SEARCH_WEB = {"type": "object", "properties": {"query": {"type": "string"}, "max_results": {"type": "integer"}}, "required": ["query"], "additionalProperties": False}
GIT = {
    "type": "object",
    "properties": {
        "operation": {"type": "string", "enum": ["status", "diff", "diff_stat", "branch", "log", "create_branch", "stage", "commit", "checkout"]},
        "limit": {"type": "integer"},
        "name": {"type": "string"},
        "paths": {"type": "array", "items": {"type": "string"}},
        "message": {"type": "string"},
    },
    "required": ["operation"],
    "additionalProperties": False,
}
