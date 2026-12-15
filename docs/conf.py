"""Sphinx configuration for blockparty docs."""

import sys
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _package_version
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

project = "blockparty"
copyright = "2026, blockparty contributors"
author = "DefiDebauchery"

# The version comes from the installed package, which hatch-vcs derives from
# the git tag (e.g. "0.9.1", or "0.9.2.dev3+g1a2b3c4" between releases).
# Read the Docs and CI install the package; a bare local build may not.
try:
    release = _package_version("blockparty")
except PackageNotFoundError:
    release = "unknown"
version = ".".join(release.split(".")[:2])

extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.napoleon",
    "sphinx.ext.intersphinx",
    "sphinx_autodoc_typehints",
]

# Theme
html_theme = "furo"
html_title = "blockparty"

# Autodoc
autodoc_member_order = "bysource"
autodoc_typehints = "description"
autodoc_class_signature = "separated"

# Napoleon (Google-style docstrings)
napoleon_google_docstring = True
napoleon_numpy_docstring = False
napoleon_attr_annotations = True

# Intersphinx (link to Python/Pydantic docs)
intersphinx_mapping = {
    "python": ("https://docs.python.org/3", None),
    "pydantic": ("https://docs.pydantic.dev/latest/", None),
    "aiohttp": ("https://docs.aiohttp.org/en/stable/", None),
}

# Suppress noisy warnings from Pydantic model fields
nitpicky = False
