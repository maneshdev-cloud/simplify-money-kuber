.PHONY: run test lint verify docker

PYTHON ?= $(if $(wildcard .venv/Scripts/python.exe),.venv/Scripts/python.exe,$(if $(wildcard .venv/bin/python),.venv/bin/python,python3))

run:
	$(PYTHON) -m uvicorn app.main:app --host 0.0.0.0 --port 8000

test:
	$(PYTHON) -m pytest -v

lint:
	$(PYTHON) -m ruff check app tests scripts

verify:
	$(PYTHON) scripts/verify.py --base-url http://127.0.0.1:8000

docker:
	docker compose up --build
