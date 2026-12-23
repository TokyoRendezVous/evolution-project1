cmake_minimum_required(VERSION 3.24)
project(taskq_server LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

option(TASKQ_BUILD_TESTS "Build unit tests" ON)
set(TASKQ_SANITIZE "" CACHE STRING "Sanitizers to enable, e.g. address,undefined")

if(TASKQ_SANITIZE)
  if(APPLE)
    # Without optimization, instrumented json::dump() needs about 5 KiB of stack per nesting level.
    # The 100 levels the API allows then overflow the 512 KiB thread stacks of macOS.
    add_compile_options(-O1)
  endif()
  add_compile_options(-fsanitize=${TASKQ_SANITIZE} -fno-omit-frame-pointer
                      -fno-sanitize-recover=all)
  add_link_options(-fsanitize=${TASKQ_SANITIZE})
endif()

include(FetchContent)

# Plain HTTP only: avoid picking up optional libraries from the host.
foreach(lib OPENSSL ZLIB BROTLI ZSTD)
  set(HTTPLIB_USE_${lib}_IF_AVAILABLE OFF CACHE BOOL "" FORCE)
endforeach()
FetchContent_Declare(httplib
  URL https://github.com/yhirose/cpp-httplib/archive/refs/tags/v0.72.0.tar.gz
  URL_HASH SHA256=9de44ef21c61ed0ab09d2f3d3ee31fb3d51b7c2926c6da4623f409df8ba2f510
  SYSTEM)
FetchContent_Declare(nlohmann_json
  URL https://github.com/nlohmann/json/releases/download/v3.12.0/json.tar.xz
  URL_HASH SHA256=42f6e95cad6ec532fd372391373363b62a14af6d771056dbfc86160e6dfff7aa
  SYSTEM)
FetchContent_MakeAvailable(httplib nlohmann_json)

add_library(taskq_options INTERFACE)
target_compile_options(taskq_options INTERFACE -Wall -Wextra -Wpedantic -Werror)

# Queue logic. Must not depend on HTTP or JSON.
add_library(taskq_core src/core/job.cpp src/core/job_id.cpp src/core/job_queue.cpp)
target_include_directories(taskq_core PUBLIC src)
target_link_libraries(taskq_core PRIVATE taskq_options)

add_library(taskq_http src/http/routes.cpp)
target_link_libraries(taskq_http
  PUBLIC taskq_core httplib::httplib
  PRIVATE nlohmann_json::nlohmann_json taskq_options)

add_executable(taskq-server src/main.cpp)
target_link_libraries(taskq-server PRIVATE taskq_http taskq_options)

if(TASKQ_BUILD_TESTS)
  FetchContent_Declare(googletest
    URL https://github.com/google/googletest/archive/refs/tags/v1.18.0.tar.gz
    URL_HASH SHA256=6e3191c1455468b3fc35a417fb565c1c5071aee1b7e7f85e30cf48a98d37d8b5
    SYSTEM)
  set(INSTALL_GTEST OFF CACHE BOOL "" FORCE)
  FetchContent_MakeAvailable(googletest)

  enable_testing()
  include(GoogleTest)
  add_executable(taskq_tests
    tests/allocation_failure.cpp tests/job_id_test.cpp tests/job_queue_test.cpp tests/job_test.cpp
    tests/routes_test.cpp)
  target_link_libraries(taskq_tests PRIVATE
    taskq_http nlohmann_json::nlohmann_json GTest::gtest_main taskq_options)
  gtest_discover_tests(taskq_tests)
endif()
