FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 CERCANIAS_DATA_DIR=/data
WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
COPY dashboard ./dashboard
RUN pip install --no-cache-dir ".[ml,dashboard,hub]"

VOLUME /data
ENTRYPOINT ["cercanias"]
CMD ["--help"]
