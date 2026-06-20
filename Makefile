.PHONY: run-api run-worker test lint

EXECUTE_REMOTE_ACTIONS ?=

run-api:
	AUTOPR_EXECUTE_REMOTE_ACTIONS=$${AUTOPR_EXECUTE_REMOTE_ACTIONS:-$(EXECUTE_REMOTE_ACTIONS)} uvicorn apps.api.main:app --reload --port 8000

run-worker:
	AUTOPR_EXECUTE_REMOTE_ACTIONS=$${AUTOPR_EXECUTE_REMOTE_ACTIONS:-$(EXECUTE_REMOTE_ACTIONS)} python apps/worker/main.py

test:
	pytest -q

lint:
	python -m compileall .
