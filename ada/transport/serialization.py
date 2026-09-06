"""
ADA Transport Layer Serialization
Deterministic JSON serialization and deserialization for Service & Transport layer objects.
"""

import json
from enum import Enum
from pathlib import Path
from dataclasses import is_dataclass, asdict
from typing import Any, Dict, List, Union, Optional

from ada.service.contract import ServiceRequest, ServiceResponse, ServiceStatus
from ada.service.events import ServiceEvent, ServiceEventType
from ada.service.errors import ServiceError, ServiceErrorCategory

# Configuration payload limits
MAX_JSON_PAYLOAD_BYTES = 1 * 1024 * 1024  # 1 MB
MAX_OBJECTIVE_LENGTH = 64 * 1024          # 64 KB

class ServiceJSONEncoder(json.JSONEncoder):
    """Deterministic JSON encoder for Service Layer entities."""

    def default(self, obj: Any) -> Any:
        if isinstance(obj, Enum):
            return obj.value
        if isinstance(obj, Path):
            return str(obj)
        if hasattr(obj, "to_dict") and callable(obj.to_dict):
            return obj.to_dict()
        if is_dataclass(obj):
            return asdict(obj)
        return super().default(obj)

def serialize_to_json(data: Any) -> str:
    """Serializes data to a clean, deterministic JSON string."""
    return json.dumps(data, cls=ServiceJSONEncoder, indent=2, sort_keys=True)

def parse_json_body(raw_body: Union[str, bytes]) -> Dict[str, Any]:
    """
    Parses raw JSON request body into a dictionary.
    Enforces payload size limits and sanitized error handling.
    """
    if isinstance(raw_body, bytes):
        if len(raw_body) > MAX_JSON_PAYLOAD_BYTES:
            raise ValueError(f"Payload size ({len(raw_body)} bytes) exceeds limit of {MAX_JSON_PAYLOAD_BYTES} bytes.")
        raw_str = raw_body.decode("utf-8", errors="replace")
    else:
        raw_str = str(raw_body)
        if len(raw_str.encode("utf-8")) > MAX_JSON_PAYLOAD_BYTES:
            raise ValueError(f"Payload size exceeds limit of {MAX_JSON_PAYLOAD_BYTES} bytes.")

    if not raw_str.strip():
        return {}

    try:
        parsed = json.loads(raw_str)
        if not isinstance(parsed, dict):
            raise ValueError("JSON root must be an object/dictionary.")
        return parsed
    except json.JSONDecodeError as ex:
        raise ValueError(f"Malformed JSON body: {ex.msg}")

def transport_request_to_service_request(payload: Dict[str, Any]) -> ServiceRequest:
    """
    Validates and converts a transport JSON payload into a formal ServiceRequest object.
    Enforces input bounds and sanitized parameters.
    """
    objective = payload.get("objective")
    if not objective or not isinstance(objective, str) or not objective.strip():
        raise ValueError("Field 'objective' is required and must be a non-empty string.")

    if len(objective) > MAX_OBJECTIVE_LENGTH:
        raise ValueError(f"Field 'objective' length exceeds maximum allowed length of {MAX_OBJECTIVE_LENGTH} characters.")

    workspace = payload.get("workspace")
    if not workspace or not isinstance(workspace, str) or not workspace.strip():
        raise ValueError("Field 'workspace' is required and must be a non-empty string.")

    request_id = payload.get("request_id")
    if request_id is not None and not isinstance(request_id, str):
        raise ValueError("Field 'request_id', if provided, must be a string.")

    project_id = payload.get("project_id")
    if project_id is not None and not isinstance(project_id, str):
        raise ValueError("Field 'project_id', if provided, must be a string.")

    metadata = payload.get("metadata", {})
    if not isinstance(metadata, dict):
        raise ValueError("Field 'metadata', if provided, must be a dictionary.")

    options = payload.get("options", {})
    if not isinstance(options, dict):
        raise ValueError("Field 'options', if provided, must be a dictionary.")

    return ServiceRequest(
        objective=objective.strip(),
        workspace=workspace.strip(),
        request_id=request_id.strip() if request_id else "",
        project_id=project_id.strip() if project_id else None,
        metadata=metadata,
        options=options,
        owner_principal_id=payload.get('owner_principal_id'),
    )
