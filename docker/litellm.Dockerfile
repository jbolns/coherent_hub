# Coherent Hub LiteLLM proxy image.
#
# Extends the upstream proxy image with the single dependency the Coherent Hub
# telemetry callback needs: psycopg. The upstream image is uv-built and ships without
# pip, so pip is bootstrapped from the stdlib before installing.
#
# The `coherent_hub` package itself is deliberately NOT baked in — docker-compose mounts
# ./src/coherent_hub at /app/coherent_hub so telemetry changes apply on a container
# restart rather than an image rebuild. LiteLLM resolves
# `litellm_settings.callbacks: coherent_hub.telemetry.coherent_hub_logger` against the
# config directory, i.e. /app/coherent_hub/telemetry.py.
FROM ghcr.io/berriai/litellm:latest

# Pinned to match uv.lock so host-side and proxy-side psycopg stay in step.
ARG PSYCOPG_VERSION=3.3.5

RUN python -m ensurepip --upgrade \
    && python -m pip install --no-cache-dir "psycopg[binary]==${PSYCOPG_VERSION}" \
    && python -c "import psycopg; print('coherent-hub image: psycopg', psycopg.__version__)"
