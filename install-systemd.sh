#!/usr/bin/env bash
# نصب بات MTProxy روی سرور لینوکسی (Ubuntu/Debian) به‌صورت سرویس systemd با venv — بدون Docker.
# اجرا از داخل پوشهٔ پروژه:  sudo bash install-systemd.sh
#
# کارهایی که انجام می‌شود:
#   - python3 / python3-venv را نصب می‌کند (اگر apt موجود باشد)
#   - کاربر سیستمی بدون لاگین mtproxy را می‌سازد
#   - کد و وابستگی‌ها را در /opt/mtproxy-bot می‌گذارد (venv جدا)
#   - توکن بات را مخفیانه می‌پرسد و /opt/mtproxy-bot/.env (دسترسی 600) می‌سازد
#   - اگر verified.json کنار اسکریپت باشد، به /opt/mtproxy-bot/ منتقل می‌کند
#   - سرویس systemd را نصب، فعال و اجرا می‌کند
set -euo pipefail
cd "$(dirname "$0")"
SRC_DIR="$(pwd)"
INSTALL_DIR="/opt/mtproxy-bot"
SERVICE_USER="mtproxy"
SERVICE_NAME="mtproxy-bot"

say() { printf '\n\033[1;36m%s\033[0m\n' "$*"; }
die() { printf '\n\033[1;31mخطا: %s\033[0m\n' "$*" >&2; exit 1; }

if [ "$(id -u)" -ne 0 ]; then
  die "این اسکریپت را با sudo یا به‌عنوان root اجرا کنید:  sudo bash install-systemd.sh"
fi
command -v systemctl >/dev/null 2>&1 || die "systemctl پیدا نشد؛ این اسکریپت برای سیستم‌های دارای systemd است. برای Docker از install-docker.sh استفاده کنید."

# ---------- ۱) پایتون ----------
if command -v apt-get >/dev/null 2>&1; then
  say "بررسی و نصب پیش‌نیازهای پایتون ..."
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y >/dev/null || true
  apt-get install -y python3 python3-venv python3-pip >/dev/null || true
fi
command -v python3 >/dev/null 2>&1 || die "python3 پیدا نشد. pkg را نصب کنید: apt-get install -y python3 python3-venv"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || die "پایتون ۳٫۱۰ یا بالاتر لازم است."

# ---------- ۲) کاربر سرویس ----------
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
  useradd --system --home-dir "$INSTALL_DIR" --shell /usr/sbin/nologin "$SERVICE_USER" 2>/dev/null \
    || useradd --system --home-dir "$INSTALL_DIR" --shell /sbin/nologin "$SERVICE_USER" \
    || die "ساخت کاربر $SERVICE_USER ممکن نشد."
fi

# ---------- ۳) کپی فایل‌ها ----------
say "کپی فایل‌ها به $INSTALL_DIR ..."
mkdir -p "$INSTALL_DIR"
for f in bot.py proxies.py mtprobe.py requirements.txt channel_banner.png; do
  [ -f "$SRC_DIR/$f" ] || die "فایل $f کنار اسکریپت پیدا نشد. زیپ را کامل استخراج کرده‌اید؟"
done
install -m 644 "$SRC_DIR/bot.py" "$SRC_DIR/proxies.py" "$SRC_DIR/mtprobe.py" "$SRC_DIR/requirements.txt" "$SRC_DIR/channel_banner.png" "$INSTALL_DIR/"
if [ -f "$SRC_DIR/README.md" ]; then install -m 644 "$SRC_DIR/README.md" "$INSTALL_DIR/"; fi
if [ -f "$SRC_DIR/PROMO.md" ]; then install -m 644 "$SRC_DIR/PROMO.md" "$INSTALL_DIR/"; fi

# ---------- ۴) virtualenv و وابستگی‌ها ----------
say "ساخت virtualenv و نصب وابستگی‌ها (چند لحظه طول می‌کشد) ..."
if [ ! -x "$INSTALL_DIR/.venv/bin/python" ]; then
  python3 -m venv "$INSTALL_DIR/.venv" || die "ساخت venv ممکن نشد (python3-venv نصب است؟)."
fi
"$INSTALL_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$INSTALL_DIR/.venv/bin/pip" install --quiet -r "$INSTALL_DIR/requirements.txt"

# ---------- ۵) فایل .env ----------
if [ ! -f "$INSTALL_DIR/.env" ]; then
  say "تنظیمات اولیه ($INSTALL_DIR/.env)"
  read -rsp "توکن بات از @BotFather را بچسبانید و Enter بزنید (نمایش داده نمی‌شود): " token
  echo
  token="$(printf '%s' "$token" | tr -d '[:space:]')"
  [ -n "$token" ] || die "توکن خالی است."
  read -rp "لینک کانال/گروه برای دکمهٔ «📢 کانال ما» (اختیاری، Enter = ندارم): " channel
  channel="$(printf '%s' "$channel" | tr -d '[:space:]')"
  umask 077
  {
    printf 'BOT_TOKEN=%s\n' "$token"
    if [ -n "$channel" ]; then
      printf 'CHANNEL_URL=%s\n' "$channel"
    fi
  } > "$INSTALL_DIR/.env"
  umask 022
else
  echo "فایل .env از قبل در $INSTALL_DIR وجود دارد؛ تغییر داده نشد."
fi
chmod 600 "$INSTALL_DIR/.env"

# ---------- ۶) وضعیت (اختیاری) ----------
if [ -f "$SRC_DIR/verified.json" ] && [ ! -f "$INSTALL_DIR/verified.json" ]; then
  echo "فایل verified.json کنار اسکریپت پیدا شد؛ به $INSTALL_DIR منتقل می‌شود."
  install -m 600 "$SRC_DIR/verified.json" "$INSTALL_DIR/verified.json"
fi

chown -R "$SERVICE_USER:$SERVICE_USER" "$INSTALL_DIR"

# ---------- ۷) سرویس systemd ----------
say "نصب سرویس systemd ..."
cat > "/etc/systemd/system/$SERVICE_NAME.service" <<EOF
[Unit]
Description=Telegram MTProxy list bot (long polling)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$SERVICE_USER
Group=$SERVICE_USER
WorkingDirectory=$INSTALL_DIR
ExecStart=$INSTALL_DIR/.venv/bin/python bot.py
Restart=always
RestartSec=5
StopSignal=SIGTERM
TimeoutStopSec=20
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "$SERVICE_NAME" >/dev/null 2>&1 || true
systemctl restart "$SERVICE_NAME"

say "وضعیت سرویس:"
systemctl --no-pager --lines=0 status "$SERVICE_NAME" || true

say "در حال بررسی لاگ برای خط «bot starting (long polling)» ..."
STARTED=0
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
  if journalctl -u "$SERVICE_NAME" -n 80 --no-pager -o cat 2>/dev/null | grep -q "bot starting (long polling)"; then
    STARTED=1
    break
  fi
  sleep 2
done
journalctl -u "$SERVICE_NAME" -n 20 --no-pager -o cat 2>/dev/null || true

echo
if [ "$STARTED" -eq 1 ]; then
  printf '\033[1;32m✅ بات با موفقیت شروع شد.\033[0m\n'
else
  printf '\033[1;33m⚠️  هنوز خط «bot starting (long polling)» در لاگ نیست؛ با journalctl -u %s -n 80 --no-pager ببینید.\033[0m\n' "$SERVICE_NAME"
fi

cat <<EOF

راهنمای سریع:
  لاگ زنده:        journalctl -u $SERVICE_NAME -f
  لاگ فایلی:       $INSTALL_DIR/crash.log
  فایل وضعیت:      $INSTALL_DIR/verified.json     # برای بکاپ یا انتقال به سرور بعدی
  تنظیمات:         $INSTALL_DIR/.env              # توکن و کانال؛ هرگز آن را منتشر نکنید
  شروع/توقف:       systemctl start|stop|restart $SERVICE_NAME
  وضعیت:           systemctl status $SERVICE_NAME
  به‌روزرسانی کد:   فایل‌های جدید bot.py / proxies.py / mtprobe.py / channel_banner.png را در $INSTALL_DIR جایگزین کنید،
                   سپس:  chown -R $SERVICE_USER:$SERVICE_USER $INSTALL_DIR && systemctl restart $SERVICE_NAME
EOF
