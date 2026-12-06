"""c2: the command-line tool for Cerebellum Cloud."""

__version__ = "0.1.0"

# The distribution's name on PyPI: `pip install cerebellum-cloud` installs the commands c2 and cerebellum-cloud, and
# `uvx cerebellum-cloud` runs c2 with nothing installed. Never `c2`: that name on PyPI belongs to another project.
# This is the one place to change it: `python scripts/set_dist_name.py NAME` rewrites every copy (pyproject.toml,
# the README, the skill, the docs), and tests/test_dist_name.py checks them.
__dist__ = "cerebellum-cloud"

# The public GitHub repository (owner/name) that holds c2, the skill and the Claude Code plugin. This is the one
# place to change it: `python scripts/set_repo_slug.py OWNER/NAME` rewrites every copy, and a test checks them.
__repo__ = "sahilmahendrakar/cerebellum-cloud-cli"
