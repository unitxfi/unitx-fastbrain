FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN groupadd -g 65532 unitx && useradd -u 65532 -g 65532 -m -s /usr/sbin/nologin unitx

WORKDIR /app
COPY pyproject.toml LICENSE README.md AGENTS.md SKILL.md ./
COPY unitx_sdk ./unitx_sdk
COPY fastbrain ./fastbrain
COPY strategies ./strategies

RUN pip install --no-cache-dir . && chown -R 65532:65532 /app

USER 65532:65532
ENTRYPOINT ["unitx-fastbrain"]
CMD ["run", "--strategy", "/app/strategies/01_overnight_ratchet_shield.py"]
