PYTHON ?= python3
export PYTHONPATH := runner

PROFILE ?= standard
RUN_ARGS ?=

.PHONY: help check test pull seed bench all site smoke clean clean-seed

help:
	@echo "Apache Syncope performance harness"
	@echo
	@echo "  make check       verify Docker, Java, Maven, Python and prebuilt images"
	@echo "  make test        run the Python unit tests"
	@echo "  make pull        pull the prebuilt images"
	@echo "  make seed        create the reusable PostgreSQL dumps (profile=$(PROFILE))"
	@echo "  make bench       run all configured variants, write results/"
	@echo "  make all         seed, bench and build the site"
	@echo "  make site        build build/site from results/"
	@echo "  make smoke       quick end-to-end run with a tiny dataset"
	@echo "  make clean       remove build output (keeps results and seed dumps)"
	@echo "  make clean-seed  remove cached seed dumps"
	@echo
	@echo "Override the profile with PROFILE=quick|standard|heavy."
	@echo "Pass extra runner options with RUN_ARGS='...'."

check:
	$(PYTHON) -m syncoperf check

test:
	$(PYTHON) -m unittest discover -s runner/tests -v

pull:
	$(PYTHON) -m syncoperf check --pull

seed:
	$(PYTHON) -m syncoperf seed --profile $(PROFILE)

bench:
	$(PYTHON) -m syncoperf run --profile $(PROFILE) $(RUN_ARGS)

all:
	$(PYTHON) -m syncoperf all --profile $(PROFILE) $(RUN_ARGS)

site:
	$(PYTHON) -m syncoperf site

smoke:
	$(PYTHON) -m syncoperf all --profile quick \
		--seed-users 500 --vus 6 --warmup-seconds 10 --measure-seconds 20 \
		--think-time-ms 50 --run-id smoke-$$(date -u +%Y%m%dT%H%M%SZ)

clean:
	rm -rf build _site gatling/target

clean-seed:
	rm -rf seed/*.dump seed/*.dump.json seed/logs seed/cache
