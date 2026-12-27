#!/usr/bin/env bash
# نصب و اجرای بات MTProxy با Docker روی سرور لینوکسی.
# اجرا از داخل پوشهٔ پروژه:  sudo bash install-docker.sh
#
# کارهایی که انجام می‌شود:
#   - اگر Docker نصب نباشد، با اسکریپت رسمی get.docker.com نصب می‌کند
#   - توکن بات را مخفیانه می‌پرسد و فایل .env (با دسترسی 600) می‌سازد
#   - پوشهٔ ./data را با دسترسی کاربر داخل کانتینر (uid 10001) آماده می‌کند
#   - اگر فایل verified.json کنار اسکریپت باشد، به ./data/ منتقل می‌کند
#   - ایمیج را می‌سازد، کانتینر را بالا می‌آورد و وضعیت/لاگ را نشان می‌دهد
set -euo pipefail
cd "$(dirname "$0")"
PROJECT_DIR="$(pwd)"

say() { printf '\n\033[1;36m%s\033[0m\n' "$*"; }
die() { printf '\n\033[1;31mخطا: %s\033[0m\n' "$*" >&2; exit 1; }

if [ "$(id -u)" -ne 0 ]; then
  die "این اسکریپت را با sudo یا به‌عنوان root اجرا کنید:  sudo bash install-docker.sh"
fi

# ---------- ۱) Docker و Docker Compose ----------
if ! command -v docker >/dev/null 2>&1; then
  say "Docker نصب نیست؛ نصب خودکار با اسکریپت رسمی get.docker.com ..."
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL https://get.docker.com | sh
  elif command -v wget >/dev/null 2>&1; then
    wget -qO- https://get.docker.com | sh
  else
    die "curl یا wget پیدا نشد. Docker را دستی نصب کنید و دوباره اجرا کنید."
  fi
fi
if docker compose version >/dev/null 2>&1; then
  COMPOSE="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
  COMPOSE="docker-compose"
else
  die "Docker Compose پیدا نشد. پلاگین docker-compose-plugin را نصب کنید و دوباره اجرا کنید."
fi

# ---------- ۲) فایل .env ----------
if [ ! -f .env ]; then
  say "تنظیمات اولیه (.env)"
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
  } > .env
  umask 022
  chmod 600 .env
  echo "فایل .env ساخته شد (فقط root به آن دسترسی دارد)."
else
  echo "فایل .env از قبل وجود دارد؛ تغییر داده نشد."
fi
[ -s .env ] || die "فایل .env خالی است؛ حداقل BOT_TOKEN لازم است."

# ---------- ۳) پوشهٔ داده (وضعیت و لاگ) ----------
mkdir -p data
chown 10001:10001 data
chmod 700 data
if [ -f verified.json ]; then
  echo "فایل verified.json کنار اسکریپت پیدا شد؛ به data/ منتقل می‌شود."
  mv -f verified.json data/verified.json
  chown 10001:10001 data/verified.json
  chmod 600 data/verified.json
fi

# ---------- ۴) ساخت و اجرا ----------
say "ساخت ایمیج و اجرای کانتینر ..."
$COMPOSE up -d --build

say "وضعیت:"
$COMPOSE ps || true

say "آخرین خطوط لاگ:"
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
  if $COMPOSE logs --no-color 2>/dev/null | grep -q "bot starting (long polling)"; then
    break
  fi
  sleep 2
done
$COMPOSE logs --no-color --tail=25 || true

if $COMPOSE logs --no-color 2>/dev/null | grep -q "bot starting (long polling)"; then
  echo
  printf '\033[1;32m✅ بات با موفقیت شروع شد.\033[0m\n'
else
  echo
  printf '\033[1;33m⚠️  هنوز خط «bot starting (long polling)» در لاگ نیست؛ چند لحظه صبر کنید و دوباره لاگ را ببینید.\033[0m\n'
fi

cat <<EOF

راهنمای سریع (از داخل پوشهٔ $PROJECT_DIR):
  لاگ زنده:        $COMPOSE logs -f --tail=50
  توقف تمیز:       $COMPOSE stop            # وضعیت در data/verified.json ذخیره می‌شود
  شروع دوباره:     $COMPOSE up -d
  به‌روزرسانی کد:   فایل‌های جدید bot.py / proxies.py / mtprobe.py / channel_banner.png را جایگزین کنید و بزنید: $COMPOSE up -d --build
  فایل وضعیت:      ./data/verified.json     # برای بکاپ یا انتقال به سرور بعدی
  فایل لاگ:        ./data/crash.log
  تنظیمات:         ./.env                   # توکن و کانال؛ هرگز آن را جایی منتشر نکنید
EOF
