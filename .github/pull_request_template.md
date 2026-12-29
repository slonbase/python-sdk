## What and why

<!-- What does this change, and what problem does it solve? Link the issue: "Fixes #1." -->

## How it was tested

## Checklist

- [ ] `uv run pytest`, `uv run mypy` and `uv run ruff check .` pass
- [ ] `uv run ruff format --check .` and `uv run python scripts/generate_sync.py --check` pass
- [ ] `uv run scripts/test_server.sh` passes against a real slonbase
- [ ] Each commit is signed off (`git commit -s`)
- [ ] Tests cover the change
- [ ] The documentation and `CHANGELOG.md` cover what users will notice
