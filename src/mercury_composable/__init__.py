"""
Mercury Composable — polyglot functions for Python.

A lightweight Event-over-HTTP function host and client: write decoupled
functions in Python and let Java/Rust Mercury engines orchestrate them from
Event Script flows and MiniGraph knowledge graphs through the declarative
``yaml.event.over.http`` routing map, or serve them to the world through the
engines' REST automation (``rest.yaml``). Orchestration stays in the engines;
this package provides functions, the HTTP edge and the minimalist utilities
(configuration, logging, telemetry) shared with the engine style.
"""

from .async_http_request import AsyncHttpRequest, UploadedFile
from .client import PostOffice
from .config import AppConfig, app_config, load_config
from .envelope import Body, EventEnvelope, iso_utc
from .event_stream import EventStreamWriter
from .exceptions import AppException, CompactFormatError
from .log import add_log_filter, get_logger, mask_url
from .registry import FunctionRegistry, Handler, default_registry, preload
from .server import EventApiServer, Platform, platform
from .trace import TraceInfo, annotate_trace, get_trace, trace_context, update_context
from .version import __version__

__all__ = [
    "AppConfig",
    "AppException",
    "AsyncHttpRequest",
    "Body",
    "CompactFormatError",
    "EventApiServer",
    "EventEnvelope",
    "EventStreamWriter",
    "FunctionRegistry",
    "Handler",
    "Platform",
    "PostOffice",
    "TraceInfo",
    "UploadedFile",
    "__version__",
    "add_log_filter",
    "annotate_trace",
    "app_config",
    "default_registry",
    "get_logger",
    "get_trace",
    "iso_utc",
    "load_config",
    "mask_url",
    "platform",
    "preload",
    "trace_context",
    "update_context",
]
