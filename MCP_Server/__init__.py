"""Ableton Live integration through the Model Context Protocol."""

__version__ = "1.5.0+live9.1"


def __getattr__(name):
    if name in ("AbletonConnection", "get_ableton_connection"):
        from . import server
        return getattr(server, name)
    raise AttributeError(name)
