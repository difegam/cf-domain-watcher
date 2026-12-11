set dotenv-load

[doc("Available recipes")]
[private]
default:
    @just --list

[doc("Install dependencies and git hooks")]
[group("development")]
init:
    uv sync --all-groups
    uv run prek install --prepare-hooks

[doc("Run the CLI, e.g. `just run info example.com`")]
[group("application")]
run *args:
    uv run cf-domain-watcher {{args}}

[doc("Fix lint issues and format the code")]
[group("code-quality")]
lint:
    uv run ruff check --fix
    uv run ruff format

[doc("Type-check with ty")]
[group("code-quality")]
type-check:
    uv run ty check

[doc("Run tests")]
[group("code-quality")]
test:
    uv run pytest --tb=short

[doc("Run every prek hook on all files")]
[group("code-quality")]
check:
    uv run prek run --all-files

[doc("Remove caches")]
[group("development")]
clean:
    rm -rf .pytest_cache .ruff_cache
    find . -type d -name "__pycache__" -not -path "./.venv/*" -exec rm -r {} +
