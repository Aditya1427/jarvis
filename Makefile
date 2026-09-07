VENV := .venv
BIN  := $(VENV)/bin

.PHONY: install test run lint clean

install:  ## create venv + install all dependencies
	python3 -m venv $(VENV)
	$(BIN)/pip install --upgrade pip
	$(BIN)/pip install -r requirements-dev.txt

test:  ## run the test suite
	$(BIN)/pytest

run:  ## run the API locally with auto-reload (dev)
	$(BIN)/uvicorn services.core.app:create_app --factory --reload --port 8000

lint:  ## style + correctness check
	$(BIN)/ruff check services tests

clean:  ## remove venv, caches and local database files
	rm -rf $(VENV) .pytest_cache .ruff_cache data/*.db data/*.db-wal data/*.db-shm
