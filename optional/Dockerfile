FROM rust:1-bookworm AS builder
RUN apt-get update && apt-get install -y --no-install-recommends cmake
WORKDIR /src
COPY . .
ENV CARGO_BUILD_JOBS=2 CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0
RUN cargo build --locked -p edge-control -p edge-proxy

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/* && mkdir /data && chown 10001 /data
COPY --from=builder /src/target/debug/edge-control /src/target/debug/edge-proxy /usr/local/bin/
USER 10001
