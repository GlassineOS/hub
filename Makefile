# SPDX-License-Identifier: GPL-2.0-or-later
# `make check` uses .venv when `make test-env` has made one, else the system Python.
PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)
NODE ?= node

.PHONY: check test-env
check:
	$(NODE) --check app/hub/static/app.js
	$(PYTHON) -m pytest -q

# The tests' tools, in .venv (git ignores it; it can always be made again).
test-env:
	python3 -m venv .venv
	.venv/bin/pip install --quiet --upgrade pip
	.venv/bin/pip install --quiet -e '.[dev]'
