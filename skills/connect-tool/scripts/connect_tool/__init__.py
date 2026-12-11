"""connect-tool: your tools through their REST API or official CLI, without an MCP server."""
from .api import Service, service
from .core import VERSION, ApiError, Fail

__version__ = VERSION
__all__ = ["service", "Service", "ApiError", "Fail", "__version__"]
