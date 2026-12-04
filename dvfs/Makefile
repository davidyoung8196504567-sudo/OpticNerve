# Builds dvfsmgr-rpi5, dvfs_hold and the core's tests with the QNX SDP (run `python sdp/check_sdp.py` first).
# Needs QNX_HOST and QNX_TARGET set, as the SDP's qnxsdp-env script sets them. Output goes to build/aarch64le/.
#
#   make            everything for the Pi 5
#   make host-test  the core's tests with the host's C compiler (cc), no SDP needed

QCC ?= qcc
ARCH ?= aarch64le
CFLAGS = -std=gnu11 -Wall -Wextra -Werror -O2 -Icore
CORE = core/dvfs_core.c core/dvfs_core.h

all: $(foreach a,$(ARCH),build/$(a)/dvfsmgr-rpi5 build/$(a)/dvfs_hold build/$(a)/dvfs_core_test)

build/%/dvfsmgr-rpi5: qnx/dvfsmgr.c $(CORE)
	mkdir -p $(dir $@)
	$(QCC) -Vgcc_nto$* $(CFLAGS) -o $@ qnx/dvfsmgr.c core/dvfs_core.c

build/%/dvfs_hold: qnx/dvfs_hold.c
	mkdir -p $(dir $@)
	$(QCC) -Vgcc_nto$* $(CFLAGS) -o $@ qnx/dvfs_hold.c

build/%/dvfs_core_test: tests/core_test.c $(CORE)
	mkdir -p $(dir $@)
	$(QCC) -Vgcc_nto$* $(CFLAGS) -o $@ tests/core_test.c core/dvfs_core.c

host-test:
	mkdir -p build/host
	cc -std=c11 -Wall -Wextra -O2 -Icore -o build/host/dvfs_core_test tests/core_test.c core/dvfs_core.c
	build/host/dvfs_core_test

clean:
	rm -rf build

.PHONY: all clean host-test
