# Build the two C probes (bin/probe, bin/qprobe) against libpq and run the unit tests.
# The Cloudflare tool is pinned here (and in README.md): `npx wrangler@$(WRANGLER_VERSION)`; no package.json or lock file.
WRANGLER_VERSION := 4.121.0
PGINC ?= $(shell pg_config --includedir)
PGLIB ?= $(shell pg_config --libdir)
CFLAGS ?= -O2 -Wall -Wextra -Wno-unused-function
.PHONY: all clean test edge-test wrangler-version
all: bin/probe bin/qprobe
bin/probe: cold/probe.c lib/bench.h
	@mkdir -p bin; $(CC) $(CFLAGS) -I$(PGINC) -o $@ cold/probe.c -L$(PGLIB) -Wl,-rpath,$(PGLIB) -lpq
bin/qprobe: isolation/qprobe.c isolation/qlist.h isolation/qsample.h lib/bench.h
	@mkdir -p bin; $(CC) $(CFLAGS) -I$(PGINC) -o $@ isolation/qprobe.c -L$(PGLIB) -Wl,-rpath,$(PGLIB) -lpq -lm
clean:
	rm -rf bin
# unit tests: percentiles, rounding, verdicts, IDLE slope, a synthetic run end to end, and the public-tree scan
test:
	PYTHONDONTWRITEBYTECODE=1 python3 test/test_summarize.py -v
wrangler-version:
	@echo $(WRANGLER_VERSION)
# edge Worker tests in a local workerd; run on a throwaway Linux machine (test/edge-box.sh)
edge-test:
	WRANGLER_VERSION=$(WRANGLER_VERSION) bash test/edge-box.sh
