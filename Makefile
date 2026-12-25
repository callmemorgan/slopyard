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

.PHONY: all toolchain check check-snapshots check-agents check-stores check-inspect check-loss check-backup check-incremental check-v1 check-git check-dev check-local bootstrap clean FORCE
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

# Resolve std.* from the pinned compiler, independently of the project.
# Publish one complete set of executables. Active processes still resolve
# /proc/self/exe and their matching helpers after a later build.
yard: FORCE yard-io yard-recover yard-run
	@set -eu; \
	test -x "$(SLOP_DIR)/build/slopc" || { echo 'Run make toolchain or set SLOP_DIR to a built Slop checkout.' >&2; exit 1; }; \
	mkdir -p build/runners; stage=$$(mktemp -d build/modules.XXXXXX); \
	trap 'rm -rf "$$stage"' EXIT; \
	mkdir "$$stage/bin"; cp yard-io yard-recover yard-run "$$stage/bin/"; \
	"$(SLOP_DIR)/slop" build --root src --std-root "$(SLOP_DIR)/std" src/yard.slop -o "$$stage/bin/yard"; \
	(cd "$$stage/bin" && sha256sum yard yard-io yard-recover yard-run) > "$$stage/sums"; \
	sum=$$(sha256sum "$$stage/sums"); dest=build/runners/$${sum%% *}; \
	if [ ! -d "$$dest" ]; then mv -Tn "$$stage/bin" "$$dest" || test -d "$$dest"; fi; \
	(cd "$$dest" && sha256sum -c - >/dev/null) < "$$stage/sums"; \
	ln -s "$$dest/yard" "$$stage/entry"; mv -Tf "$$stage/entry" "$@"

# A concurrent bundler must never copy a half-linked native executable.
define link_native
	@set -eu; mkdir -p build; stage=$$(mktemp -d build/native.XXXXXX); \
	trap 'rm -rf "$$stage"' EXIT; \
	$(CC) -std=c11 -Wall -Wextra $(CPPFLAGS) $(CRYPTO_CFLAGS) $(CFLAGS) $(1) \
	  $(filter %.c,$^) $(LDFLAGS) $(CRYPTO_RPATH) $(CRYPTO_LIBS) $(2) -o "$$stage/$@"; \
	mv -Tf "$$stage/$@" "$@"
endef

yard-io: native/io.c native/backup.c native/backup.h native/pool.c native/private.c native/recover.c native/dirs.h
	$(call link_native,-DYARD_WRITER,-lrt)

yard-recover: native/recover.c
	$(call link_native)

yard-run: native/run.c native/session.c native/check.c native/dirs.h native/run.h
	$(call link_native)

check: check-snapshots check-agents check-loss check-backup

# Both verifier directories build their own runner. Split the independent
# suites across the worker slots in tests/check-{snapshots,agents}. Each
# takes about 20 seconds on an idle machine. The helper allows 180.
.PHONY: check-files check-inventory check-runner check-transfers check-portable check-decisions check-usage
check-snapshots: check-stores check-files check-usage
check-usage: all
	$(PYTHON) tests/usage.py

check-files: check-inventory
	$(PYTHON) tests/roundtrip.py
	$(PYTHON) tests/queries.py
	$(PYTHON) tests/extract.py
	$(PYTHON) tests/handoff.py
	$(PYTHON) tests/links.py
	$(PYTHON) tests/templates.py
	$(PYTHON) tests/private.py

# Encryption is optional for ordinary builds. Require real age tools for
# the release test, including a complete disposable Git publication.
.PHONY: check-private
check-private: all
	@command -v age >/dev/null && command -v age-keygen >/dev/null || { echo 'Install age and age-keygen for check-private.' >&2; exit 1; }
	$(PYTHON) tests/private.py
	$(PYTHON) tests/github.py GitHub.test_private_version_is_absent_from_publication_and_runner_backups
	$(PYTHON) tests/projects.py ExternalProject.test_private_profile_offline_compose_and_source_rollback

check-agents: check-runner check-transfers check-decisions
check-runner: all
	$(PYTHON) tests/attempts.py
	CC="$(CC)" YARD_TEST_CFLAGS="$(CPPFLAGS) $(CRYPTO_CFLAGS) $(CFLAGS)" \
	  YARD_TEST_LDFLAGS="$(LDFLAGS) $(CRYPTO_RPATH) $(CRYPTO_LIBS)" $(PYTHON) tests/runner.py
	$(PYTHON) tests/adoption.py
	$(PYTHON) tests/live_queue.py
	$(PYTHON) tests/preview.py

check-transfers: check-portable
	$(PYTHON) tests/composition.py
	$(PYTHON) tests/combine.py
	$(PYTHON) tests/offer.py
	PYTHON="$(PYTHON)" bash tests/slop-attempts.sh "$(SLOP_DIR)"

check-decisions: all
	$(PYTHON) tests/reconcile.py

check-inspect: check-inventory check-portable
check-inventory: all
	$(PYTHON) tests/inspect_runner.py
	$(PYTHON) tests/verification.py
check-portable: all
	$(PYTHON) tests/portable.py
	$(PYTHON) tests/inputs.py

# The multi-page loss drill runs outside the verifier deadline.
check-loss: all
	$(PYTHON) tests/inspect_loss.py

check-backup: all check-incremental check-disk-full
	$(PYTHON) tests/backup.py
	CC="$(CC)" YARD_TEST_CFLAGS="$(CPPFLAGS) $(CRYPTO_CFLAGS) $(CFLAGS)" \
	  YARD_TEST_LDFLAGS="$(LDFLAGS) $(CRYPTO_RPATH) $(CRYPTO_LIBS)" $(PYTHON) tests/backup_sync.py

check-incremental: all
	$(PYTHON) tests/incremental.py
	$(PYTHON) tests/vault_copy.py
	$(PYTHON) tests/pack.py
	$(PYTHON) tests/backup_crash.py

# Use small private filesystems. Hosts without user namespaces skip this.
.PHONY: check-disk-full
check-disk-full: all
	$(PYTHON) tests/disk_full.py

# Exercise the same Slop capture code with two implementations of store.
# Only the temporary test stage can see the in-memory implementation.
check-stores: all
	@set -eu; stage=$$(mktemp -d build/stores.XXXXXX); \
	trap 'rm -rf "$$stage"' EXIT; \
	cp src/*.slop tests/contract.slop tests/disk.slop tests/driver.slop "$$stage/"; \
	ln -s ../../yard-io ../../yard-recover "$$stage/"; \
	"$(SLOP_DIR)/slop" build --root "$$stage" --std-root "$(SLOP_DIR)/std" "$$stage/disk.slop" -o "$$stage/disk"; \
	cp tests/memory.slop "$$stage/store.slop"; \
	cp tests/files.slop "$$stage/"; \
	"$(SLOP_DIR)/slop" build --root "$$stage" --std-root "$(SLOP_DIR)/std" "$$stage/driver.slop" -o "$$stage/memory"; \
	$(PYTHON) tests/storage.py "$$stage"

check-git: all
	bash tests/git-boundary.sh

check-local: all
	$(PYTHON) tests/doctor.py
	$(PYTHON) tests/yard_first.py
	$(PYTHON) tests/signatures.py

.PHONY: check-signatures
check-signatures: all
	@command -v ssh-keygen >/dev/null || { echo 'Install ssh-keygen for check-signatures.' >&2; exit 1; }
	$(PYTHON) tests/signatures.py

check-dev: all check-local
	$(PYTHON) tests/dev.py
	$(PYTHON) tests/github.py
	$(PYTHON) tests/projects.py

# Execute the trusted guides with temporary projects and disposable keys.
.PHONY: check-guides
check-guides: all
	$(PYTHON) tests/guides.py

# Rehearse the inter-machine protocol locally with a disposable identity.
# Set SLOP_SOURCE to a clean tree to run without a seeded Yard checkout.
.PHONY: check-drill
check-drill: all
	@set -eu; tmp=$$(mktemp -d); trap 'rm -rf -- "$$tmp"' EXIT; \
	src="$(SLOP_SOURCE)"; \
	if test -z "$$src"; then \
	  src="$$tmp/compiler"; ./dev compiler restore "$$src" >/dev/null; \
	fi; \
	$(PYTHON) tests/host_recovery.py rehearse --compiler "$$src" --compiler-id "$$(cat slop.snapshot)"

# Only preparation needs project history. Exercise the original single-file
# reader against new saves with no Git, Slop or other tools on PATH.
check-v1: all
	@set -eu; stage=$$(mktemp -d build/original.XXXXXX); \
	trap 'rm -rf "$$stage"' EXIT; \
	git show 961e0f11a62c38dac0d3b82a00cae88a44a8c969:native/recover.c > "$$stage/recover.c"; \
	$(CC) -std=c11 -Wall -Wextra $(CPPFLAGS) $(CRYPTO_CFLAGS) $(CFLAGS) "$$stage/recover.c" \
	  $(LDFLAGS) $(CRYPTO_RPATH) $(CRYPTO_LIBS) -o "$$stage/reader"; \
	python=$$(command -v "$(PYTHON)"); \
	PATH= YARD_V1_READER="$$stage/reader" "$$python" tests/roundtrip.py; \
	PATH= YARD_V1_READER="$$stage/reader" "$$python" tests/links.py

bootstrap: all
	bash tests/bootstrap.sh "$(SLOP_DIR)"

clean:
	rm -f yard yard-io yard-recover yard-run
	rm -rf build/runners
