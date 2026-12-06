.PHONY: init-db test lint dev-api

init-db:
	cricwar-etl init-db

test:
	pytest

lint:
	ruff check backend etl

dev-api:
	uvicorn backend.app.main:app --reload --host 127.0.0.1 --port 8000
