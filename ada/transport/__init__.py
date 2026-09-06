"""
ADA Transport Layer Package
Exposes framework-agnostic TransportAdapters, serializers, streaming generators, and HTTP transport interfaces.
"""

from ada.transport.errors import TransportError, TransportErrorCode
from ada.transport.serialization import (
    serialize_to_json,
    parse_json_body,
    transport_request_to_service_request,
)
from ada.transport.base import TransportRequest, TransportResponse, TransportAdapter
from ada.transport.stream import EventStreamGenerator
from ada.transport.http import HTTPTransportAdapter, create_fastapi_app
from ada.transport.client import HTTPTransportClient

__all__ = [
    "TransportError",
    "TransportErrorCode",
    "serialize_to_json",
    "parse_json_body",
    "transport_request_to_service_request",
    "TransportRequest",
    "TransportResponse",
    "TransportAdapter",
    "EventStreamGenerator",
    "HTTPTransportAdapter",
    "create_fastapi_app",
    "HTTPTransportClient",
]
