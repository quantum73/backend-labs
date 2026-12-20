.PHONY: install fmt lint typecheck test check pre-pr openapi mutation

install:
	uv sync --all-packages
	uv run pre-commit install --hook-type pre-commit --hook-type pre-push

fmt:
	uv run ruff format
	uv run ruff check --fix

lint:
	uv run ruff format --check
	uv run ruff check
	uv run lint-imports

typecheck:
	uv run mypy libs/*/src labs/*/src
	uv run mypy labs/04-checkout/checkout_tests/unit/fakes.py

# -n 4, а не auto: столько vCPU у раннера ubuntu-24.04, и локально прогон такой же, как в CI.
# Каждый воркер поднимает свои PostgreSQL (до 3 на воркер), auto на 18 ядрах — 30+ контейнеров без выигрыша.
# Одиночные тесты и отладку (-s, --pdb) запускай без xdist: uv run pytest <путь>.
test:
	uv run pytest -n 4

openapi:
	uv run python labs/03-orders/scripts/export_openapi.py

check: lint typecheck test
pre-pr: fmt lint typecheck openapi

mutation:
	cd labs/05-loyalty && uv run mutmut run; uv run mutmut results
