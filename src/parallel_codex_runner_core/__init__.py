"""PCR domain modules. Importing a worker should not initialize the CLI."""

from importlib import import_module as _import_module
from importlib.util import find_spec as _find_spec


def __getattr__(name: str):
    """Support old flat imports while keeping new module imports independent."""
    if name != "__all__":
        if name.startswith("_") or not name.isidentifier():
            raise AttributeError(name)
        # "from parallel_codex_runner_core import paths" also lands here.
        # Import failures inside a real submodule must reach its caller.
        if _find_spec(f"{__name__}.{name}") is not None:
            return _import_module(f".{name}", __name__)

    legacy = _import_module("._legacy_exports", __name__)
    exported = {key: value for key, value in vars(legacy).items() if not key.startswith("_")}
    globals().update(exported)
    if name == "__all__":
        return tuple(exported)
    if name in globals():
        return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
