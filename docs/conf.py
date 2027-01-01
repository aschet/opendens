# SPDX-FileCopyrightText: 2026 Thomas Ascher <thomas.ascher@gmx.at>
#
# SPDX-License-Identifier: MIT

"""Configuration of the Sphinx documentation."""

from __future__ import annotations

import opendensity

project = "opendensity"
author = "Thomas Ascher"
copyright = "2026 Thomas Ascher"
release = version = opendensity.__version__

extensions = [
    "myst_parser",
    "sphinx.ext.autodoc",
    "sphinx.ext.intersphinx",
    "sphinx.ext.napoleon",
    "sphinxarg.ext",
]
intersphinx_mapping = {
    "python": ("https://docs.python.org/3", None),
    "bleak": ("https://bleak.readthedocs.io/en/latest/", None),
}
myst_heading_anchors = 3
exclude_patterns = ["_build"]
html_theme = "furo"
# Keeps the two hyphens of the command-line options in running text.
smartquotes = False
html_title = f"opendensity {release}"
