CXX      ?= clang++
PYTHON   ?= $(shell for p in /opt/homebrew/bin/python3 /usr/local/bin/python3 python3.14 python3.13 python3.12 python3.11 python3.10 python3; do command -v $$p >/dev/null 2>&1 && $$p -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null && echo $$p && break; done)
UNAME_S  := $(shell uname -s)
UNAME_M  := $(shell uname -m)

BUILD_DIR := build
INCLUDES  := -Iproto -Iengine/include -Ibots_cpp/include
WARNINGS  := -Wall -Wextra -Wpedantic -Wconversion -Wsign-conversion -Wno-unused-parameter
BASE_CXX  := -std=c++20 $(WARNINGS) $(INCLUDES) -pthread

ifeq ($(UNAME_S),Darwin)
  ifeq ($(UNAME_M),arm64)
    ARCH_FLAGS := -mcpu=native
  else
    ARCH_FLAGS := -march=native
  endif
  RT_LIBS :=
else
  ARCH_FLAGS := -march=native
  RT_LIBS := -lrt
endif

RELEASE_FLAGS := -O3 -DNDEBUG $(ARCH_FLAGS)
DEBUG_FLAGS   := -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer

HEADERS := $(wildcard proto/*.hpp) \
           $(wildcard engine/include/swanpit/*.hpp) \
           $(wildcard bots_cpp/include/swanpit_bots/*.hpp)

.PHONY: all release debug test test-asan test-phase2 bench clean

all: release

$(BUILD_DIR):
	mkdir -p $(BUILD_DIR)

release: $(BUILD_DIR)/swanpit-exchange $(BUILD_DIR)/swanpit-bots $(BUILD_DIR)/swanpit-tests $(BUILD_DIR)/swanpit-bench

debug: $(BUILD_DIR)/swanpit-tests-asan

$(BUILD_DIR)/swanpit-exchange: engine/src/main.cpp $(HEADERS) | $(BUILD_DIR)
	$(CXX) $(BASE_CXX) $(RELEASE_FLAGS) $< -o $@ $(RT_LIBS)

$(BUILD_DIR)/swanpit-bots: bots_cpp/src/main.cpp $(HEADERS) | $(BUILD_DIR)
	$(CXX) $(BASE_CXX) $(RELEASE_FLAGS) $< -o $@ $(RT_LIBS)

$(BUILD_DIR)/swanpit-tests: engine/tests/test_main.cpp $(HEADERS) | $(BUILD_DIR)
	$(CXX) $(BASE_CXX) -O2 -g $< -o $@ $(RT_LIBS)

$(BUILD_DIR)/swanpit-tests-asan: engine/tests/test_main.cpp $(HEADERS) | $(BUILD_DIR)
	$(CXX) $(BASE_CXX) $(DEBUG_FLAGS) $< -o $@ $(RT_LIBS)

$(BUILD_DIR)/swanpit-bench: engine/benchmarks/bench_main.cpp $(HEADERS) | $(BUILD_DIR)
	$(CXX) $(BASE_CXX) $(RELEASE_FLAGS) $< -o $@ $(RT_LIBS)

test: $(BUILD_DIR)/swanpit-tests
	./$(BUILD_DIR)/swanpit-tests

test-asan: $(BUILD_DIR)/swanpit-tests-asan
	./$(BUILD_DIR)/swanpit-tests-asan

test-phase2: release
	$(if $(PYTHON),$(PYTHON),python3) -m unittest discover -s swarm/tests -p "test_*.py" -v

bench: $(BUILD_DIR)/swanpit-bench
	./$(BUILD_DIR)/swanpit-bench

clean:
	rm -rf $(BUILD_DIR)
