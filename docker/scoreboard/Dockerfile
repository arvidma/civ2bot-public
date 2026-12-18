# civ2-scoreboard: the spectators' scoreboard (python -m civ2arena.scoreboard). Python, Pillow, the DejaVu fonts
# and the civ2bot and civ2arena packages; no pip once built. Built with the repo root as context:
#   docker build -f docker/scoreboard/Dockerfile -t civ2-scoreboard .
#
# What keeps it in is how the arena runs it (civ2arena.arena.compose_spec): read-only root, no capabilities, a
# network shared with vncgrid alone, the match's log folder mounted read-only.
FROM docker.io/library/python:3.13-slim@sha256:7c61056e61ac89e852de05f3dc6fa51a6dd2181797bceed46aa725dd7cb2cd3b

# Pillow (MIT-CMU) from PyPI; DejaVu (Bitstream Vera licence and public domain) from Debian, its copyright kept
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-dejavu-core=2.37-8 \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /licenses && cp /usr/share/doc/fonts-dejavu-core/copyright /licenses/fonts-dejavu-core \
    && pip install --no-cache-dir --root-user-action=ignore --disable-pip-version-check Pillow==12.0.0 \
    && rm -rf /usr/local/lib/python3.13/site-packages/pip* /usr/local/bin/pip*
COPY python/civ2bot/civ2bot /usr/local/lib/python3.13/site-packages/civ2bot
COPY python/civ2arena/civ2arena /usr/local/lib/python3.13/site-packages/civ2arena

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
USER 65534:65534
WORKDIR /tmp
EXPOSE 5900
ENTRYPOINT ["python", "-m", "civ2arena.scoreboard"]
