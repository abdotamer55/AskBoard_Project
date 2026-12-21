# owner: A | package marker; reads the repository .env once, so every entry point sees it
"""AskBoard: answers a question over insight cards, with citations or a refusal."""

from askboard.env import load_env_file as _load_env_file

# serve, the eval, the tools and the tests all import this package, so one call
# here is enough. A missing .env is fine, and a real environment variable wins.
_load_env_file()
