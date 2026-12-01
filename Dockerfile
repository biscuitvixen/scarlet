# syntax=docker/dockerfile:1.29.0@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# the tag says what each image is, the digest is what is pulled. Both
# images are named in FROM lines because that is the only place
# Dependabot looks for them
FROM ghcr.io/astral-sh/uv:0.11.28@sha256:0f36cb9361a3346885ca3677e3767016687b5a170c1a6b88465ec14aefec90aa AS uv
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# uv installs the dependencies from the lockfile. The binary comes from
# its own image, so nothing lands in the runtime beyond the project's set
COPY --from=uv /uv /usr/local/bin/uv

# ffmpeg and opus are for voice playback later, cheap to bake in now
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libopus0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# the dependencies go in a layer of their own, before the source: the
# lock changes far less often than the code, so most builds reuse it
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-cache
# The build context carries no git metadata, so the version setuptools-scm
# would read from the tag is handed in. CI passes the real one; a bare
# local build is 0.0.0, which is at least honest about being unversioned.
# Declared below the dependency layer because a build arg invalidates
# every layer after it, and this one changes with every commit
ARG VERSION=0.0.0
ENV SETUPTOOLS_SCM_PRETEND_VERSION_FOR_SCARLET=$VERSION
COPY scarlet ./scarlet
RUN uv sync --locked --no-dev --no-editable --no-cache
# the venv's python is the one every later command means
ENV PATH="/app/.venv/bin:$PATH"

# /app/data holds the sqlite db, mounted as a volume in compose. The
# user has a fixed uid so the volume's ownership is stable across
# rebuilds, and it is given as a number so anything checking for
# non-root from outside can read it without the image's passwd file.
# 65532 is the distroless nonroot convention, far from any host account
RUN groupadd --gid 65532 scarlet \
    && useradd --uid 65532 --gid 65532 --create-home scarlet \
    && mkdir /app/data \
    && chown 65532:65532 /app/data
USER 65532:65532

# The commit this image was built from, shown beside the version she
# reports at runtime. Declared this late for the same reason as VERSION
ARG GIT_SHA=""
ARG GIT_DATE=""
ENV GIT_SHA=$GIT_SHA GIT_DATE=$GIT_DATE

# healthy == connected to the gateway. the Health cog stamps a heartbeat file
# while the bot is ready; this fails once it goes stale. start-period covers
# login and the first gateway connect before failures start counting
HEALTHCHECK --interval=30s --timeout=5s --start-period=45s --retries=3 \
    CMD ["python", "-m", "scarlet.health"]

CMD ["python", "-m", "scarlet"]
