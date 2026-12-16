"""Sphinx configuration of the csorchestrator documentation (build: sphinx-build -W -n docs docs/_build/html)."""

project = "csorchestrator"

extensions = ["myst_parser"]
source_suffix = {".md": "markdown"}
root_doc = "index"
exclude_patterns = ["_build"]
# GitHub-style heading anchors: page.md#a-heading links work on GitHub and in the site
myst_heading_anchors = 3

# every reference must resolve
nitpicky = True

html_theme = "furo"
html_title = "csorchestrator"
html_show_copyright = False
html_logo = "../assets/csorchestrator-icon.svg"
html_favicon = "../assets/csorchestrator-icon-small.svg"
html_theme_options = {
    # "view / edit this page" links to the sources on GitHub
    "source_repository": "https://github.com/cscosine/csorchestrator/",
    "source_branch": "main",
    "source_directory": "docs/",
}
