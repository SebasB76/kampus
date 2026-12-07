"""A student's university LMS (its Canvas or its Moodle) for any agent: a CLI and an MCP server."""

from kampus.core import (CATALOG_BUDGET, PAUSED_KEY, REFUSED_KEY, Campus, CanvasClient, CoreConfig, load_config,
                             token_fingerprint)

__version__ = "0.2.0"
__all__ = ["Campus", "CATALOG_BUDGET", "CanvasClient", "CoreConfig", "PAUSED_KEY", "REFUSED_KEY", "load_config",
           "token_fingerprint"]
