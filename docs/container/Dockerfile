# Telegram Reader with everything it needs, so that a container that is made again still starts.
# Build, from the folder of the repository:  docker build -t telegram-reader docs/container
# No secret goes into the image: the sign-in and its password are made on the volume.
FROM debian:bookworm-slim

ARG READER_VERSION=1.19.2

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates dbus gnome-keyring tini \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /uvx /usr/local/bin/

# The reader, its Python and the compiled bytecode, in the image: a start downloads nothing
# and a new container does not compile again.
ENV UV_PYTHON_INSTALL_DIR=/opt/uv/python \
    UV_TOOL_DIR=/opt/uv/tools \
    UV_TOOL_BIN_DIR=/usr/local/bin
RUN uv tool install --compile-bytecode --python 3.13 "telegram-reader==${READER_VERSION}"

COPY tg-reader-container.sh /usr/local/bin/tg-reader-container
RUN chmod 755 /usr/local/bin/tg-reader-container

# Put a volume on /home/reader: the sign-in, the lists and the call log are there.
RUN useradd --create-home --uid 1000 reader
USER reader
WORKDIR /home/reader

# Stay up; the reader is started with `docker exec`. Each start leaves a keyring process behind
# when it ends: `tini`, as the first process, collects it.
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["sleep", "infinity"]
