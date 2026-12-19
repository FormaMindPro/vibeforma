"""Connection facts a human copies into a local AI agent."""
from __future__ import annotations

import os

from . import api_engines


def endpoint(port: int) -> str:
    """The loopback endpoint the HTTP API publishes."""
    return f"http://127.0.0.1:{int(port)}"


def api_endpoint(port: int) -> str:
    """The common entry point: it follows the engine chosen in Settings."""
    return api_engines.api_base_url(port)


def channel_endpoint(port: int, engine_id: str) -> str:
    """The pinned entry point of one engine (``/whisper/v1``, ``/gigaam/v1``).

    The engine is the address's own; the model is still the one the settings
    hold for that engine.
    """
    return api_engines.engine_base_url(port, engine_id)


def mcp_command(install_dir: str) -> str:
    """The MCP launcher an AI client starts.

    The installer copies app/ to the target root, so the launcher sits
    beside main.py, not inside an app/ subfolder.
    """
    return os.path.join(install_dir, "mcp.cmd")
