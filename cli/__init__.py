"""RoleMule command-line interface."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("rolemule")
except PackageNotFoundError:  # Running from a checkout without an install.
    __version__ = "0.0.0"

__all__ = ["__version__"]
