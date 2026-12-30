FROM node:22-bookworm-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3.11 python3.11-venv ca-certificates fonts-dejavu-core fonts-noto-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY bot/requirements.txt /tmp/bot-requirements.txt
RUN python3.11 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir -r /tmp/bot-requirements.txt \
    && /opt/venv/bin/pip check \
    && /opt/venv/bin/python -c "import aiogram, pydantic; from aiogram import Bot, Dispatcher, F; print('aiogram', aiogram.__version__, 'pydantic', pydantic.__version__)" \
    && test -x /usr/local/bin/node \
    && /usr/local/bin/node --version

COPY whatsapp_bridge/package*.json /app/whatsapp_bridge/
RUN cd /app/whatsapp_bridge && npm ci --omit=dev

COPY bot/app /app/bot/app
COPY whatsapp_bridge/src /app/whatsapp_bridge/src
COPY bot/data_seed /app/bot/data_seed

RUN mkdir -p /var/data /var/data/logs

WORKDIR /app/bot
EXPOSE 10000
CMD ["/opt/venv/bin/python", "-u", "-m", "app.main"]
