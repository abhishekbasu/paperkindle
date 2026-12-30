OUT ?= out

.DEFAULT_GOAL := help
.PHONY: help install convert test check build clean

help: ## List the targets
	@awk -F ':.*## ' '/^[a-z]+:.*## / {printf "  %-9s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

install: ## Install everything, including the PDF extra
	uv sync --extra pdf

convert: ## Convert one paper: make convert PAPER=1706.03762 [OUT=books]
	@test -n "$(PAPER)" || { echo "usage: make convert PAPER=<pdf, arXiv ID or URL> [OUT=dir]" >&2; exit 2; }
	uv run paperkindle "$(PAPER)" -o "$(OUT)"

test: ## Run the tests
	uv run pytest

check: ## Validate the EPUBs in OUT with epubcheck
	@# epubcheck needs java on the PATH; jdk4py (a dev dependency) ships one
	java=$$(uv run python -c 'import jdk4py; print(jdk4py.JAVA)') && \
	PATH="$$(dirname "$$java"):$$PATH" uv run epubcheck "$(OUT)"

build: ## Build the wheel and sdist into dist/
	uv build

clean: ## Remove build and test leftovers (keeps OUT and .venv)
	rm -rf dist .pytest_cache
	find src tests -type d -name __pycache__ -prune -exec rm -rf {} +
