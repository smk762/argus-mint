# syntax=docker/dockerfile:1
# argus-mint serve: the card workflow over HTTP (drafts, reviews, publishing) for
# argus-studio and argus-assay. Configure with ARGUS_MINT_* (see README "Running the service").
FROM python:3.13-slim

# Pin past the eMudhra/emSign incident (discuss.python.org/t/109576). A floating
# :latest tag can stay cached on a pre-0.13.4 digest.
COPY --from=ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff /uv /uvx /bin/

WORKDIR /app

# Distrust emSign ECC Root CA - G3 and the Comodo AAA cross-sign root, then
# replace the base image's pip. pip < 26.2.2 trusts its vendored bundle in
# addition to the system store.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && sed -i \
        -e 's|^mozilla/emSign_ECC_Root_CA_-_G3|!mozilla/emSign_ECC_Root_CA_-_G3|' \
        -e 's|^mozilla/Comodo_AAA|!mozilla/Comodo_AAA|' \
        /etc/ca-certificates.conf \
    && update-ca-certificates --fresh >/dev/null \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip install --no-cache-dir \
        "pip @ https://files.pythonhosted.org/packages/3f/06/3e4420302363fbb71be3c7f35ce042f54bfca330e3e66b3a2e3c4cca579f/pip-26.2.2-py3-none-any.whl#sha256=fd7f4dfa8190e014013b9f08f3e973f4e4c26ffd179a204895533a7254813a70"

# hatch-vcs would read the version from git; the image has no git and no .git, so the
# release job passes the tag's version in (a local build is 0.0.0+docker).
ARG VERSION=0.0.0+docker
ENV SETUPTOOLS_SCM_PRETEND_VERSION=${VERSION}
COPY . .

RUN uv pip install --system --no-cache "certifi>=2026.10.19" ".[server]"

# The example templates, frames and bios ship in /app; mount your own over them.
# Drafts (and their published vouchers), sample jobs and scene backgrounds live on a volume.
ENV ARGUS_MINT_TEMPLATES_DIR=/app/templates \
    ARGUS_MINT_FRAMES_DIR=/app/frames \
    ARGUS_MINT_BIOS_DIR=/app/bios \
    ARGUS_MINT_PROJECTS_DIR=/app/projects \
    ARGUS_MINT_DRAFTS_DIR=/data/drafts \
    ARGUS_MINT_SAMPLES_DIR=/data/samples \
    ARGUS_MINT_BACKGROUNDS_DIR=/data/backgrounds
# gpu-tenant.yaml is in /app (COPY . .), where argus-cortex looks for the GPU tenant manifest.
# .dockerignore keeps .git, .env files, keys and keystores out of the build context, so out of the image.

# Run unprivileged: uid/gid 1000, the usual first host user, so bind mounts stay writable without
# a chown. The service writes reviews and guard verdicts into the reviewed files (templates, frames,
# bios, projects), its default library/ and training/ under /app, and everything under /data, so
# the user owns those, chowned after the COPY so the copied files are included. /app itself, the
# code and gpu-tenant.yaml stay root-owned. The suite file's group (8120) comes from compose's
# group_add. /data is made and chowned before VOLUME, so a new volume starts owned by mint.
RUN groupadd --gid 1000 mint \
    && useradd --uid 1000 --gid 1000 --create-home --home-dir /home/mint --shell /usr/sbin/nologin mint \
    && mkdir -p /data /app/library /app/training \
    && chown mint:mint /data \
    && chown -R mint:mint /app/templates /app/frames /app/bios /app/projects /app/library /app/training
ENV HOME=/home/mint
USER mint

VOLUME /data
EXPOSE 8108
CMD ["argus-mint", "serve", "--host", "0.0.0.0", "--port", "8108"]
