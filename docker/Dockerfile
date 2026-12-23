FROM debian:trixie-slim AS build
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates cmake g++ ninja-build \
    && rm -rf /var/lib/apt/lists/*
COPY server /src/server
RUN cmake -S /src/server -B /build -G Ninja -DCMAKE_BUILD_TYPE=Release -DTASKQ_BUILD_TESTS=OFF \
    && cmake --build /build

FROM debian:trixie-slim
RUN useradd --system --no-create-home taskq
COPY --from=build /build/taskq-server /usr/local/bin/taskq-server
USER taskq
EXPOSE 8080
ENTRYPOINT ["taskq-server"]
# Listen on all interfaces inside the container; publish to loopback on the host.
CMD ["--host", "0.0.0.0", "--port", "8080"]
