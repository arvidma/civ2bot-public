# build: cross-compiles 32-bit Windows DLLs (mingw-w64) for the game process.
#   podman build -t civ2-build docker/build
#   podman run --rm -v "$PWD:/src" civ2-build make -C native
FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc-mingw-w64-i686 make \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
