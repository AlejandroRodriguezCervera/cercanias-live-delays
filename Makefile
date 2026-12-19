.PHONY: install test lint static collect build train dashboard pull

install:
	uv pip install -e ".[dev,ml,dashboard,hub]"

test:
	pytest -q

lint:
	ruff check . && ruff format --check .

static:
	cercanias static

collect:
	cercanias collect --build --flush-every 120

build:
	cercanias build

train:
	cercanias train

dashboard:
	streamlit run dashboard/app.py

# reproduce the analysis from the published dataset
pull:
	cercanias pull && cercanias build
