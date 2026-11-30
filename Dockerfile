FROM python:3.12-slim

# uv installs the dependencies from the lockfile. The binary comes from
# its own image, so nothing lands in the runtime beyond the project's set
COPY --from=ghcr.io/astral-sh/uv:0.11.28 /uv /usr/local/bin/uv

# ffmpeg and opus are for voice playback later, cheap to bake in now
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libopus0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# the dependencies go in a layer of their own, before the source: the
# lock changes far less often than the code, so most builds reuse it
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-cache
COPY scarlet ./scarlet
RUN uv sync --locked --no-dev --no-editable --no-cache
# the venv's python is the one every later command means
ENV PATH="/app/.venv/bin:$PATH"

# /app/data holds the sqlite db, mounted as a volume in compose
RUN useradd --create-home scarlet \
    && mkdir /app/data \
    && chown scarlet:scarlet /app/data
USER scarlet

# The commit this image was built from, for the version she reports at
# runtime. Declared here rather than higher up because a build arg
# invalidates every layer below it, and the sha changes on every commit
# while the dependency install above it almost never does.
ARG GIT_SHA=""
ARG GIT_DATE=""
ENV GIT_SHA=$GIT_SHA GIT_DATE=$GIT_DATE

# healthy == connected to the gateway. the Health cog stamps a heartbeat file
# while the bot is ready; this fails once it goes stale. start-period covers
# login and the first gateway connect before failures start counting
HEALTHCHECK --interval=30s --timeout=5s --start-period=45s --retries=3 \
    CMD ["python", "-m", "scarlet.health"]

CMD ["python", "-m", "scarlet"]
