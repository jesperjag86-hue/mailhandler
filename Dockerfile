# The mail router in a container. Horizon builds and starts it with make up / make dev
# (MAILHANDLER_PROJECT_DIR in horizon/deploy/docker/.env).
#
#   docker build -t mail-router .
#   docker run --env-file .env -v "$PWD/data:/data" mail-router
#
# Everything it keeps (the mailbox, the Horizon outbox, kept attachments) is under
# /data. Keys such as GEMINI_API_KEY come from the environment, never from the image:
# .dockerignore leaves .env out.
FROM python:3.13-slim

# Tesseract: OCR for scanned PDFs (ParseParams.ocr, languages eng+dan).
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-dan \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY pyproject.toml README.md hyperparams.py ./
COPY src ./src
RUN pip install --no-cache-dir ".[ai]"

RUN useradd --uid 10001 --create-home app && mkdir -p /data && chown app:app /data
USER 10001
ENV LOCAL_MAILBOX_DIR=/data/mailbox \
    HORIZON_OUTBOX=/data/horizon_outbox.json \
    ATTACHMENT_DIR=/data/attachments \
    DEMO_MAILS_DIR=/data/demo_mails \
    HTTP_PORT=8004
VOLUME /data
EXPOSE 8004
HEALTHCHECK --interval=10s --timeout=5s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8004/health')"
CMD ["python", "-m", "mail_router", "run"]
