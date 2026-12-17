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

.PHONY: all toolchain check bootstrap clean FORCE
all: yard yard-io yard-recover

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

yard-io: native/io.c
	$(CC) -std=c11 -Wall -Wextra $(CPPFLAGS) $(CRYPTO_CFLAGS) $(CFLAGS) $< $(LDFLAGS) $(CRYPTO_RPATH) $(CRYPTO_LIBS) -o $@

yard-recover: native/recover.c
	$(CC) -std=c11 -Wall -Wextra $(CPPFLAGS) $(CRYPTO_CFLAGS) $(CFLAGS) $< $(LDFLAGS) $(CRYPTO_RPATH) $(CRYPTO_LIBS) -o $@

check: all
	$(PYTHON) tests/roundtrip.py
	$(PYTHON) tests/queries.py

bootstrap: all
	bash tests/bootstrap.sh "$(SLOP_DIR)"

clean:
	rm -f yard yard-io yard-recover
