# The only external inputs: this base image, pinned by version and digest, and
# the Python packages in the two lock files, pinned by version and hash.
FROM python:3.13.7-slim-bookworm@sha256:adafcc17694d715c905b4c7bebd96907a1fd5cf183395f0ebc4d3428bd22d92d AS base
# GLIBC_TUNABLES pins libm to one code path, so that output bits do not depend
# on whether the host CPU has FMA.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src GLIBC_TUNABLES=glibc.cpu.hwcaps=-AVX2,-FMA
WORKDIR /app
COPY requirements.lock ./
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r requirements.lock

FROM base AS test
COPY requirements-test.lock pyproject.toml ./
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r requirements-test.lock
COPY src ./src
COPY data ./data
COPY tests ./tests
# A failing invariant fails the image.
RUN python -m pytest && touch /tmp/tests-passed

FROM base AS runtime
# Copying the marker makes the build depend on the test stage.
COPY --from=test /tmp/tests-passed /app/.tests-passed
COPY src ./src
COPY data ./data
USER 65532:65532
EXPOSE 8080
ENTRYPOINT ["python", "-m", "bondpx"]
CMD ["demo"]
