"""okt: an org knowledge graph (standard library only).

Attribute access on the package resolves through the submodules at call time, so `okt_lib.ROOT`
always reflects core.set_root() and every public function is reachable as `okt_lib.<name>`.
"""
from importlib import import_module

_MODULES = ("core", "actions", "manifest", "sync", "graph", "query", "local", "cli", "standard")


def __getattr__(name):
    for m in _MODULES:
        mod = import_module(f"{__name__}.{m}")
        if hasattr(mod, name):
            return getattr(mod, name)
    raise AttributeError(name)
