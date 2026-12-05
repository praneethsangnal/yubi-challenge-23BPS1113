IMAGE ?= bondpx
SEED  ?=
PY    := .venv/bin/python

export PYTHONPATH := src
export GLIBC_TUNABLES := glibc.cpu.hwcaps=-AVX2,-FMA

.PHONY: run serve local test fuzz bench parity

## One command: build the image (runs the test suite) and the end-to-end demo.
run:
	docker build -t $(IMAGE) .
	docker run --rm $(IMAGE) demo $(if $(SEED),--seed $(SEED))

## Web console on http://localhost:8080
serve:
	docker build -t $(IMAGE) .
	docker run --rm -p 127.0.0.1:8080:8080 $(IMAGE) serve --host 0.0.0.0

.venv/ready: requirements-test.lock
	python3 -m venv .venv
	.venv/bin/pip install -q --only-binary=:all: --require-hashes -r requirements-test.lock
	touch $@

## Same demo with a local Python 3.12+, no Docker.
local: .venv/ready
	$(PY) -m bondpx demo --out out $(if $(SEED),--seed $(SEED))

test: .venv/ready
	$(PY) -m pytest

## Longer property-based run with new random examples.
fuzz: .venv/ready
	FUZZ_EXAMPLES=50000 $(PY) -m pytest tests/test_properties.py

bench: .venv/ready
	$(PY) -m bondpx bench -n 20000 --rounds 5

## Fresh out-of-sample comparison against QuantLib.
parity: .venv/ready
	python3 -m venv .venv-parity && .venv-parity/bin/pip install -q -r tests/parity/requirements.txt
	mkdir -p out
	.venv-parity/bin/python tests/parity/generate.py --seed $(if $(SEED),$(SEED),987654) --count 30000 --out out/parity.json
	PARITY_FILE=$(CURDIR)/out/parity.json $(PY) -m pytest tests/test_parity.py
