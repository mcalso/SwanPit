cmake_minimum_required(VERSION 3.20)
project(SwanPit VERSION 0.4.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

option(SWANPIT_BUILD_TESTS "Build unit and integration tests" ON)
option(SWANPIT_BUILD_BENCHMARKS "Build performance benchmarks" ON)
option(SWANPIT_ENABLE_SANITIZERS "Enable ASan/UBSan in debug builds" OFF)
option(SWANPIT_NATIVE_ARCH "Optimize for host CPU architecture (-mcpu=native / -march=native)" ON)

find_package(Threads REQUIRED)

add_library(swanpit_warnings INTERFACE)
target_compile_options(swanpit_warnings INTERFACE
  -Wall -Wextra -Wpedantic -Wconversion -Wsign-conversion -Wno-unused-parameter
)

if(CMAKE_BUILD_TYPE STREQUAL "Release" OR CMAKE_BUILD_TYPE STREQUAL "RelWithDebInfo")
  target_compile_options(swanpit_warnings INTERFACE -O3)
  if(SWANPIT_NATIVE_ARCH)
    if(APPLE AND CMAKE_SYSTEM_PROCESSOR MATCHES "arm64")
      target_compile_options(swanpit_warnings INTERFACE -mcpu=native)
    else()
      target_compile_options(swanpit_warnings INTERFACE -march=native)
    endif()
  endif()
endif()

if(SWANPIT_ENABLE_SANITIZERS)
  target_compile_options(swanpit_warnings INTERFACE -fsanitize=address,undefined -fno-omit-frame-pointer)
  target_link_options(swanpit_warnings INTERFACE -fsanitize=address,undefined)
endif()

# Shared protocol + header-only engine core library
add_library(swanpit_core INTERFACE)
target_include_directories(swanpit_core INTERFACE
  ${CMAKE_CURRENT_SOURCE_DIR}/proto
  ${CMAKE_CURRENT_SOURCE_DIR}/engine/include
)
target_link_libraries(swanpit_core INTERFACE Threads::Threads swanpit_warnings)
if(UNIX AND NOT APPLE)
  target_link_libraries(swanpit_core INTERFACE rt)
endif()

# Process 1: swanpit-exchange standalone daemon
add_executable(swanpit-exchange
  engine/src/main.cpp
)
target_link_libraries(swanpit-exchange PRIVATE swanpit_core)

# Process 2: swanpit-bots algorithmic clients library + executable
add_library(swanpit_bots_lib INTERFACE)
target_include_directories(swanpit_bots_lib INTERFACE
  ${CMAKE_CURRENT_SOURCE_DIR}/bots_cpp/include
)
target_link_libraries(swanpit_bots_lib INTERFACE swanpit_core)

add_executable(swanpit-bots
  bots_cpp/src/main.cpp
)
target_link_libraries(swanpit-bots PRIVATE swanpit_bots_lib)

# Tests
if(SWANPIT_BUILD_TESTS)
  enable_testing()
  add_executable(swanpit-tests
    engine/tests/test_main.cpp
  )
  target_link_libraries(swanpit-tests PRIVATE swanpit_bots_lib)
  add_test(NAME swanpit_core_and_integration_tests COMMAND swanpit-tests)
endif()

# Benchmarks
if(SWANPIT_BUILD_BENCHMARKS)
  add_executable(swanpit-bench
    engine/benchmarks/bench_main.cpp
  )
  target_link_libraries(swanpit-bench PRIVATE swanpit_bots_lib)
endif()
