# اجرای بات روی هر ماشینی که Docker دارد (VPS، Render، Railway، Koyeb و…).
# اجرا:
#   docker build -t mtproxy-bot .
#   docker run -d --name mtproxy-bot --restart unless-stopped \
#     -e BOT_TOKEN=<توکن> -e CHANNEL_URL=https://t.me/your_channel \
#     -v mtproxy-data:/data mtproxy-bot
# فایل وضعیت و لاگ داخل والیوم /data می‌مانند و با بازسازی کانتینر پاک نمی‌شوند.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    STATE_FILE=/data/verified.json \
    LOG_FILE=/data/crash.log

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py proxies.py mtprobe.py channel_banner.png ./

# کاربر غیر root و پوشهٔ داده با دسترسی نوشتن
RUN useradd --create-home --uid 10001 bot \
    && mkdir -p /data \
    && chown -R bot:bot /data /app
USER bot

VOLUME ["/data"]

# long polling است؛ پورتی باز نمی‌شود و لازم نیست publish شود.
CMD ["python", "bot.py"]
