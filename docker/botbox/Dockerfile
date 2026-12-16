# civ2-botbox: the sandbox that runs bot code (and the referee). Contains only Python and the civ2bot library
# (python/civ2bot/civ2bot): no arena and no Strategist - a bot's code, the Strategist's too, comes in its bot package.
# Built with the repo root as context:  docker build -f docker/botbox/Dockerfile -t civ2-botbox .
#
# The image itself gives no isolation – that comes from HOW the container is run (see docker/compose.yaml: read-only
# root, no capabilities, no network except its own game instance, limited memory/CPU/processes, bot code mounted :ro).
FROM python:3.13-slim

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin bot \
    && rm -rf /usr/local/lib/python3.13/site-packages/pip* /usr/local/bin/pip*
COPY python/civ2bot/civ2bot /usr/local/lib/python3.13/site-packages/civ2bot

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
USER 10001:10001
WORKDIR /tmp
ENTRYPOINT ["python", "-m", "civ2bot.run"]
