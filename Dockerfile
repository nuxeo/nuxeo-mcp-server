# Base images are pinned by tag and digest. Docker Hardened Images need a
# Docker account: `docker login dhi.io`, or point BASE_REGISTRY at a proxy of it,
# such as packages.nuxeo.com/docker-dhi.
ARG BASE_REGISTRY=dhi.io

FROM ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f AS uv

# Runtime base: no shell, no package manager.
FROM ${BASE_REGISTRY}/python:3.15.2-alpine@sha256:fff1764de805358395a5a9162d6845943d1f46c1c63c8f396cf26f4141826d0b AS runtime-base

# Build stage: the -dev variant of the runtime image, with a shell and the same
# interpreter at the same path, which the virtual environment links to.
FROM ${BASE_REGISTRY}/python:3.15.2-alpine-dev@sha256:c70949774c501bb61a1f9ca1e72051cf4161a227112ee64d4e2422ffbc23bbf9 AS build

WORKDIR /app

# UV_LINK_MODE=copy required since hardlinks don't work across Docker layers.
# The image's interpreter only: a downloaded one would be missing at runtime.
ENV UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

# Copy dependency manifests and install dependencies without the project.
# Keeping this layer separate from the source allows Docker to cache it and skip
# dependency installation when only application source changes.
COPY pyproject.toml uv.lock ./
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# Copy application source and install the project.
# jwt 1.4.0 (python-jwt) and pyjwt both install to the jwt/ namespace;
# nuxeo[oauth2] needs jwt 1.4.0's JWT/jwk_from_dict; force it to win.
COPY src ./src/
# Declared in pyproject.toml license-files: the build fails without them.
COPY LICENSE NOTICE ./
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev && \
    uv pip install "jwt==1.4.0" --force-reinstall --no-deps

# The runtime image has no useradd: add the nuxeo user to its own passwd here.
COPY --from=runtime-base /etc/passwd /tmp/passwd
RUN echo 'nuxeo:x:1200:0:nuxeo:/app:/usr/sbin/nologin' >> /tmp/passwd

FROM runtime-base

ARG SCM_REF=unknown
ARG VERSION=0.1.0
LABEL org.opencontainers.image.title="Nuxeo MCP Server" \
      org.opencontainers.image.description="MCP server for Nuxeo Content Repository" \
      org.opencontainers.image.url="https://github.com/nuxeo/nuxeo-mcp-server" \
      org.opencontainers.image.source="https://github.com/nuxeo/nuxeo-mcp-server" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.revision=$SCM_REF \
      org.opencontainers.image.version=$VERSION

# Group 0 owns the files so the image also runs under a random uid (OpenShift).
COPY --from=build /tmp/passwd /etc/passwd
COPY --from=build --chown=nuxeo:0 /app /app
USER nuxeo
WORKDIR /app

# Add the virtual environment to PATH (uv is not present in the final image)
ENV PATH="/app/.venv/bin:$PATH"

# Expose the HTTP port
EXPOSE 8181

# Set environment variables
ENV PYTHONUNBUFFERED=1
ENV MCP_PORT=8181
ENV MCP_HOST=0.0.0.0

# Add healthcheck
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
  CMD ["python", "-c", "import os, urllib.request; opener = urllib.request.build_opener(urllib.request.ProxyHandler({})); opener.open('http://localhost:' + os.environ['MCP_PORT'] + '/health', timeout=5).close()"]

# nuxeo-mcp reads MCP_PORT and MCP_HOST, and rejects a removed MCP_MODE.
ENTRYPOINT ["nuxeo-mcp", "--http"]
