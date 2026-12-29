FROM python:3.13-slim
WORKDIR /opt/casework
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PFL_CONTAINER=1 HOME=/tmp
RUN --mount=type=bind,target=/build \
    if [ -d /build/wheels ]; then set -- --no-index --find-links=/build/wheels; fi && \
    python -m pip install --no-cache-dir --disable-pip-version-check --only-binary=:all: \
        --require-hashes -r /build/runtime.lock "$@" && python -m pip check
RUN mkdir /state /evidence /custom && chown 10001:10001 /state /evidence
COPY app ./app
COPY labhost.py .
USER 10001:10001
RUN python -I -B -c "import ssl, zoneinfo, cryptography, lxml.etree, PIL.WebPImagePlugin, fastapi, sqlalchemy, pypdfium2, uvicorn; zoneinfo.ZoneInfo('America/New_York')"
ENTRYPOINT ["python","-I","-B","-u","labhost.py"]
CMD ["serve"]
