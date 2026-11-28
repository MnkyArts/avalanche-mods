# The mod browser's indexer. The game's checker and the game's data are not in this image: the server mounts them
# read-only (docker-compose.yaml). Nothing of the game is ever in this repository.
FROM python:3.13-slim-bookworm

# The checker's helpers link the system's sound, device and (ssx-shader-check, through the engine) Wayland libraries,
# as the game's own builds do; none of them opens a window or a device here.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates libasound2 libudev1 libwayland-client0 libcap2 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10010 indexer \
    && useradd --system --uid 10010 --gid 10010 --home-dir /state --shell /usr/sbin/nologin indexer \
    && install -d -o indexer -g indexer -m 0750 /state

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --only-binary=:all: -r /app/requirements.txt
COPY indexer /app/indexer

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
USER indexer
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD ["python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=5)"]
STOPSIGNAL SIGTERM
ENTRYPOINT ["python3", "-m", "indexer"]
CMD ["serve"]
