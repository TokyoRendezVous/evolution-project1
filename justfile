# Use the Command Line Tools compiler on macOS so full Xcode is not required.
export DEVELOPER_DIR := if os() == "macos" { env("DEVELOPER_DIR", "/Library/Developer/CommandLineTools") } else { "" }

# ASan binaries hang at startup with Command Line Tools clang 17 on macOS 27, so ASan runs in CI only.
sanitizers := if os() == "macos" { "undefined" } else { "address,undefined" }

cpp_sources := "$(find server/src server/tests -name '*.cpp' -o -name '*.hpp')"

# List available recipes
default:
    @just --list

# Build server and CLI
[parallel]
build: build-server build-cli

build-server:
    cmake -S server -B server/build/debug -G Ninja -DCMAKE_BUILD_TYPE=Debug
    cmake --build server/build/debug

build-cli:
    cargo build --locked --manifest-path cli/Cargo.toml

# Run all unit tests
[parallel]
test: test-server test-python test-cli test-hooks

test-server: build-server
    ctest --test-dir server/build/debug --output-on-failure

# Run server tests under sanitizers
test-sanitize:
    cmake -S server -B server/build/sanitize -G Ninja -DCMAKE_BUILD_TYPE=Debug -DTASKQ_SANITIZE={{sanitizers}}
    cmake --build server/build/sanitize
    ctest --test-dir server/build/sanitize --output-on-failure

test-python:
    cd sdk-python && uv run --locked pytest -q

test-cli:
    cargo test --locked --manifest-path cli/Cargo.toml

# Test the Claude Code hooks
test-hooks:
    python3 -m unittest discover -s .claude/hooks

# Check formatting and lints
[parallel]
lint: lint-server lint-python lint-cli

lint-server:
    clang-format --dry-run --Werror {{cpp_sources}}

lint-python:
    cd sdk-python && uv run --locked ruff check . && uv run --locked ruff format --check .
    cd tests/e2e && uv run --locked ruff check . && uv run --locked ruff format --check .
    cd sdk-python && uv run --locked ruff check --config pyproject.toml ../.claude/hooks
    cd sdk-python && uv run --locked ruff format --check --config pyproject.toml ../.claude/hooks

lint-cli:
    cargo fmt --check --manifest-path cli/Cargo.toml
    cargo clippy --locked --all-targets --manifest-path cli/Cargo.toml -- -D warnings

# Format all code in place
fmt:
    clang-format -i {{cpp_sources}}
    cd sdk-python && uv run --locked ruff format .
    cd tests/e2e && uv run --locked ruff format .
    cd sdk-python && uv run --locked ruff format --config pyproject.toml ../.claude/hooks
    cargo fmt --manifest-path cli/Cargo.toml

# Run end-to-end tests against real binaries
e2e: build
    cd tests/e2e && uv run --locked pytest -q

# Everything a PR must pass, except the sanitizer job
[parallel]
check: lint test e2e

# Start the server locally
run *args: build-server
    server/build/debug/taskq-server {{args}}
