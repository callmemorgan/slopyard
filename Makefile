SLOP_DIR ?= $(CURDIR)/.toolchain/sloplang
SLOP_PIN := $(shell cat slop.version)
CC ?= cc
CFLAGS ?= -O2
PKG_CONFIG ?= pkg-config
PYTHON ?= $(or $(wildcard /usr/bin/python3),python3)
CRYPTO_CFLAGS ?= $(shell $(PKG_CONFIG) --cflags libcrypto)
CRYPTO_LIBS ?= $(shell $(PKG_CONFIG) --libs libcrypto)
CRYPTO_LIBDIR ?= $(shell $(PKG_CONFIG) --variable=libdir libcrypto)
CRYPTO_RPATH = $(if $(CRYPTO_LIBDIR),-Wl$(comma)-rpath$(comma)$(CRYPTO_LIBDIR))
comma := ,

.PHONY: all toolchain check check-snapshots check-agents check-stores check-v1 check-git check-dev bootstrap clean FORCE
all: yard yard-io yard-recover yard-run

# Network access is restricted to this explicit opt-in step.
toolchain:
	@set -eu; dest="$(SLOP_DIR)"; \
	if [ ! -e "$$dest" ]; then \
	  mkdir -p "$$(dirname "$$dest")"; \
	  tmp=$$(mktemp -d "$$dest.XXXXXX"); trap 'rm -rf "$$tmp"' EXIT; \
	  git -C "$$tmp" init -q; \
	  git -C "$$tmp" fetch -q --depth=1 https://github.com/callmemorgan/sloplang.git "$(SLOP_PIN)"; \
	  git -C "$$tmp" checkout -q --detach FETCH_HEAD; \
	  mv -T "$$tmp" "$$dest"; \
	fi; \
	test "$$(git -C "$$dest" rev-parse HEAD)" = "$(SLOP_PIN)" || { echo 'unexpected Slop version' >&2; exit 1; }; \
	$(MAKE) -C "$$dest" check

# Slop resolves imports inside a single root. Stage just the source modules.
# Always rebuild when a different compiler is selected, even an older one.
yard: FORCE
	@set -eu; \
	test -x "$(SLOP_DIR)/build/slopc" || { echo 'Run make toolchain or set SLOP_DIR to a built Slop checkout.' >&2; exit 1; }; \
	mkdir -p build; stage=$$(mktemp -d build/modules.XXXXXX); \
	trap 'rm -rf "$$stage"' EXIT; \
	cp -R "$(SLOP_DIR)/std" "$$stage/"; cp src/*.slop "$$stage/"; \
	"$(SLOP_DIR)/slop" build --root "$$stage" "$$stage/yard.slop" -o "$@"

yard-io: native/io.c native/recover.c native/dirs.h
	$(CC) -std=c11 -Wall -Wextra $(CPPFLAGS) $(CRYPTO_CFLAGS) $(CFLAGS) -DYARD_WRITER $(filter %.c,$^) $(LDFLAGS) $(CRYPTO_RPATH) $(CRYPTO_LIBS) -o $@

yard-recover: native/recover.c
	$(CC) -std=c11 -Wall -Wextra $(CPPFLAGS) $(CRYPTO_CFLAGS) $(CFLAGS) $< $(LDFLAGS) $(CRYPTO_RPATH) $(CRYPTO_LIBS) -o $@

yard-run: native/run.c native/session.c native/check.c native/dirs.h native/run.h
	$(CC) -std=c11 -Wall -Wextra $(CPPFLAGS) $(CRYPTO_CFLAGS) $(CFLAGS) $(filter %.c,$^) $(LDFLAGS) $(CRYPTO_RPATH) $(CRYPTO_LIBS) -o $@

check: check-snapshots check-agents

# Each group can run independently in a fresh Yard verifier directory.
check-snapshots: all check-stores
	$(PYTHON) tests/roundtrip.py
	$(PYTHON) tests/queries.py
	$(PYTHON) tests/handoff.py
	$(PYTHON) tests/composition.py

check-agents: all
	$(PYTHON) tests/attempts.py
	$(PYTHON) tests/runner.py
	$(PYTHON) tests/adoption.py
	PYTHON="$(PYTHON)" bash tests/slop-attempts.sh "$(SLOP_DIR)"

# Exercise the same Slop capture code with two implementations of store.
# Only the temporary test stage can see the in-memory implementation.
check-stores: all
	@set -eu; stage=$$(mktemp -d build/stores.XXXXXX); \
	trap 'rm -rf "$$stage"' EXIT; \
	cp -R "$(SLOP_DIR)/std" "$$stage/"; \
	cp src/*.slop tests/contract.slop tests/disk.slop tests/driver.slop "$$stage/"; \
	ln -s ../../yard-io ../../yard-recover "$$stage/"; \
	"$(SLOP_DIR)/slop" build --root "$$stage" "$$stage/disk.slop" -o "$$stage/disk"; \
	cp tests/memory.slop "$$stage/store.slop"; \
	cp tests/files.slop "$$stage/"; \
	"$(SLOP_DIR)/slop" build --root "$$stage" "$$stage/driver.slop" -o "$$stage/memory"; \
	$(PYTHON) tests/storage.py "$$stage"

check-git: all
	bash tests/git-boundary.sh

check-dev: all
	$(PYTHON) tests/dev.py

# Only preparation needs project history. Exercise the original single-file
# reader against new saves with no Git, Slop or other tools on PATH.
check-v1: all
	@set -eu; stage=$$(mktemp -d build/original.XXXXXX); \
	trap 'rm -rf "$$stage"' EXIT; \
	git show 961e0f11a62c38dac0d3b82a00cae88a44a8c969:native/recover.c > "$$stage/recover.c"; \
	$(CC) -std=c11 -Wall -Wextra $(CPPFLAGS) $(CRYPTO_CFLAGS) $(CFLAGS) "$$stage/recover.c" \
	  $(LDFLAGS) $(CRYPTO_RPATH) $(CRYPTO_LIBS) -o "$$stage/reader"; \
	python=$$(command -v "$(PYTHON)"); \
	PATH= YARD_V1_READER="$$stage/reader" "$$python" tests/roundtrip.py

bootstrap: all
	bash tests/bootstrap.sh "$(SLOP_DIR)"

clean:
	rm -f yard yard-io yard-recover yard-run
