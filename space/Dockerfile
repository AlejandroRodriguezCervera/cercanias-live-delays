# Hugging Face Space (Docker SDK) serving the dashboard on port 7860.
FROM python:3.12-slim

RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user \
    PATH=/home/user/.local/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    CERCANIAS_DATA_DIR=/home/user/data \
    CERCANIAS_HF_DATASET=Alexro454/cercanias-gtfs-rt
WORKDIR /home/user/app

COPY --chown=user pyproject.toml README.md ./
COPY --chown=user src ./src
COPY --chown=user dashboard ./dashboard
COPY --chown=user start.sh ./
COPY --chown=user .streamlit ./.streamlit
RUN pip install --no-cache-dir --user ".[dashboard,hub]"

EXPOSE 7860
CMD ["bash", "start.sh"]
