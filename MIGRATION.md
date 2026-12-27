# 🚚 راهنمای جامع انتقال بات به سرور دیگر

این بسته همه‌چیز لازم برای انتقال بات از Botkeep (یا هر میزبان دیگری) به یک سرور جدید را دارد. بات هیچ وابستگی‌ای به Botkeep ندارد: فقط **پایتون ۳٫۱۰ یا بالاتر**، **اینترنت خروجی** (برای تلگرام، GitHub و Globalping) و **توکن بات** لازم است. چون بات با **long polling** کار می‌کند، به پورت ورودی، دامنه یا webhook نیازی نیست و روی ارزان‌ترین VPS یا پلن رایگان هم اجرا می‌شود.

> ⚠️ **مهم‌ترین قانون:** دو نسخه از بات با یک توکن را هم‌زمان روشن نگذارید. تلگرام اجازه نمی‌دهد دو نمونه هم‌زمان پیام‌ها را بگیرند (`Conflict: terminated by other getUpdates request`) و ممکن است پیام کاربران گم شود. **اول Botkeep را Stop کنید، بعد سرور جدید را روشن کنید.**

---

## 📦 ۱) در این بسته چه چیزهایی هست؟

بعد از استخراج، همهٔ فایل‌ها در پوشهٔ `mtproxy-bot/` هستند:

| فایل | کاربرد |
|---|---|
| `bot.py`، `proxies.py`، `mtprobe.py` | کد کامل بات (بازخورد جدا برای هر اتصال، `/share`، تست واقعی MTProto و ایران، تأیید تازه هنگام نمایش، پست تصویری ساعتی کانال) |
| `channel_banner.png` | بنر تصویری پست خودکار کانال (کنار `bot.py` بگذارید؛ اگر نباشد پست متنی می‌رود) |
| `requirements.txt` | وابستگی‌های پایتون (`python-telegram-bot`، `httpx`، `cryptography`) |
| `install-docker.sh` | **نصب خودکار با Docker** روی سرور لینوکسی: نصب Docker، پرسیدن توکن، ساخت `.env`، بالا آوردن کانتینر، نمایش لاگ |
| `install-systemd.sh` | **نصب خودکار بدون Docker** روی Ubuntu/Debian: venv، کاربر سیستمی `mtproxy`، سرویس systemd در `/opt/mtproxy-bot` |
| `docker-compose.yml` | اجرای دستی Docker (والیوم `./data` برای وضعیت و لاگ) |
| `Dockerfile` / `.dockerignore` | ساخت ایمیج Docker با کاربر غیر root |
| `mtproxy-bot.service` | نمونهٔ یونیت systemd برای نصب دستی |
| `Procfile` | اجرا روی Render / Railway / Koyeb و مشابه‌ها |
| `.env.example` | نمونهٔ متغیرهای محیطی (`BOT_TOKEN`، `CHANNEL_URL`، …) |
| `MIGRATION.md` | همین راهنما |
| `README.md` | مستندات کامل پروژه |
| `PROMO.md` | راهنمای معرفی و تبلیغ بات |
| `LICENSE` | مجوز MIT |

فایل‌های حساس مثل `.env`، `verified.json` و `crash.log` عمداً داخل زیپ نیستند (توکن و وضعیت مخصوص خود شماست و نباید جابه‌جا منتشر شود).

---

## ⚡ ۲) خلاصهٔ سریع (برای کسی که عجله دارد)

روی سرور جدید لینوکسی (Ubuntu 22.04/24.04 یا Debian 11/12) با دسترسی root:

```bash
# آپلود زیپ از سیستم خودتان به سرور (این دستور را روی سیستم خودتان بزنید):
#   scp mtproxy-bot-migration.zip root@SERVER_IP:/root/

ssh root@SERVER_IP
apt-get update && apt-get install -y unzip
unzip mtproxy-bot-migration.zip -d /opt
cd /opt/mtproxy-bot

# اگر verified.json را از Botkeep دارید، اول آن را کپی کنید (بخش ۵ را ببینید).

# یکی از این دو را انتخاب کنید:
sudo bash install-docker.sh      # گزینهٔ الف: با Docker
sudo bash install-systemd.sh     # گزینهٔ ب: بدون Docker (فقط Ubuntu/Debian)
```

اسکریپت توکن را **مخفیانه** می‌پرسد (چیزی روی صفحه چاپ یا در تاریخچهٔ shell ذخیره نمی‌شود)، همه‌چیز را نصب می‌کند و در آخر وضعیت و لاگ را نشان می‌دهد. بعد در تلگرام `/start` را بزنید. 🎉

بقیهٔ این راهنما جزئیات، مسیرهای دستی، بکاپ و عیب‌یابی است.

---

## 🧰 ۳) پیش‌نیازها

- **سرور جدید:** هر VPS کوچک (۱ هستهٔ CPU و ۵۱۲ مگابایت رم تا ۱ گیگ کافی است) با Ubuntu 22.04/24.04 یا Debian 11/12. اگر Docker دارید، توزیع مهم نیست.
- **دسترسی root یا sudo.**
- **اینترنت خروجی** از سرور به `api.telegram.org`، `github.com` (منابع پروکسی)، `globalping.io` (تست ایران). پورت ورودی باز لازم نیست.
- **توکن بات:** همان توکنی که در Botkeep Secret بود، یا از [@BotFather](https://t.me/BotFather) → `/mybots` → بات شما → `API Token`. توکن را فقط در `.env` سرور جدید یا Secret پنل میزبان بگذارید؛ در چت، GitHub یا اسکرین‌شات نفرستید.
- **اختیاری — وضعیت قبلی:** فایل `verified.json` از Botkeep (پروکسی‌های تأییدشده، امتیازهای ✅/⚠️/🚫 کاربران و کنارگذاشته‌ها). نبودنش مشکلی نیست؛ بات از صفر شروع می‌کند و در چند دقیقه گرم می‌شود.
- **زمان سیستم:** ساعت سرور مهم نیست (بات به وقت تهران نمایش می‌دهد) ولی ساعت درست بهتر است: `timedatectl set-ntp true`.

---

## 📤 ۴) چیزهایی که باید از Botkeep بردارید

از پنل Botkeep وارد سرور `holo` شوید:

1. **کد (از قبل در این زیپ هست، ولی برای اطمینان):** تب **Files** → فایل‌های `bot.py`، `proxies.py`، `mtprobe.py`، `channel_banner.png`، `requirements.txt` را می‌بینید. اگر تغییری در پنل داده‌اید، دانلودشان کنید. راه دیگر: تب **Export/ZIP** در Botkeep (فایل‌های `.env` و `.botkeep` را صادر نمی‌کند که اشکالی ندارد) یا مخزن GitHub: `https://github.com/hr1818kukoin-web/mtproxy-bot`.
2. **فایل وضعیت `verified.json` (اختیاری ولی توصیه‌شده):** تب **Files** → روی `verified.json` کلیک کنید → دانلود کنید. این فایل حدود ۳۰ کیلوبایت است.
3. **توکن:** مقدار Secret به نام `BOT_TOKEN` در تب **Environment** است. اگر نمی‌توانید آن را ببینید، از @BotFather دوباره بگیرید (توکن عوض نمی‌شود و بات قبلی تا وقتی روشن باشد با همان کار می‌کند).
4. **لینک کانال (اختیاری):** اگر در Botkeep متغیر `CHANNEL_URL` گذاشته بودید، همان مقدار را در سرور جدید هم بگذارید.

> فایل `.env` Botkeep را کپی نکنید؛ مگر اینکه `STATE_FILE`/`LOG_FILE` سفارشی داشته باشید. اسکریپت‌های این بسته `.env` تازه و مخصوص سرور جدید می‌سازند.

---

## 🚀 ۵) نصب روی سرور جدید

### گزینهٔ الف) Docker — `install-docker.sh` (پیشنهادی)

1. زیپ را آپلود و استخراج کنید:
   ```bash
   scp mtproxy-bot-migration.zip root@SERVER_IP:/root/   # روی سیستم خودتان
   ssh root@SERVER_IP
   apt-get update && apt-get install -y unzip
   unzip mtproxy-bot-migration.zip -d /opt
   cd /opt/mtproxy-bot
   ```
2. اگر `verified.json` دارید، قبل از اجرای اسکریپت:
   ```bash
   mkdir -p data && chown 10001:10001 data
   # فایل verified.json را داخل data/ بگذارید (با scp یا هر روشی):
   # scp verified.json root@SERVER_IP:/opt/mtproxy-bot/data/
   chown 10001:10001 data/verified.json && chmod 600 data/verified.json
   ```
   اگر بعد از نصب این کار را کردید، `sudo docker compose restart` را بزنید.
3. اجرای نصب خودکار:
   ```bash
   sudo bash install-docker.sh
   ```
   اسکریپت این کارها را انجام می‌دهد: نصب Docker در صورت نبودن → پرسیدن مخفیانهٔ توکن → ساخت `.env` با دسترسی `600` → انتقال `verified.json` (اگر کنار اسکریپت باشد) به `data/` → `docker compose up -d --build` → انتظار برای خط `bot starting (long polling)` و نمایش لاگ.
4. دستورهای روزمره:
   ```bash
   cd /opt/mtproxy-bot
   docker compose logs -f --tail=50     # لاگ زنده
   docker compose stop                  # توقف تمیز (وضعیت ذخیره می‌شود)
   docker compose up -d                 # شروع دوباره
   docker compose ps                    # وضعیت
   ```
5. انتقال/بکاپ وضعیت: کل پوشهٔ `data/` را کپی کنید (`data/verified.json` و `data/crash.log`). برای سرور بعدی کافی است `verified.json` را در `data/` سرور جدید بگذارید.

#### اجرای دستی Docker (بدون اسکریپت)

```bash
cd /opt/mtproxy-bot
cp .env.example .env && nano .env        # BOT_TOKEN=... و اختیاری CHANNEL_URL=...
chmod 600 .env
mkdir -p data && chown 10001:10001 data   # کاربر داخل کانتینر uid 10001 است
docker compose up -d --build
docker compose logs -f --tail=50
```

> اگر Docker Desktop روی ویندوز/مک دارید هم همین `docker compose up -d --build` کار می‌کند؛ فقط دستور `chown` لازم نیست.

### گزینهٔ ب) VPS + systemd (بدون Docker) — `install-systemd.sh`

مناسب Ubuntu 22.04/24.04 یا Debian 11/12 با دسترسی root:

1. زیپ را آپلود و استخراج کنید (مثل بالا):
   ```bash
   scp mtproxy-bot-migration.zip root@SERVER_IP:/root/
   ssh root@SERVER_IP
   apt-get update && apt-get install -y unzip
   unzip mtproxy-bot-migration.zip -d /opt
   cd /opt/mtproxy-bot
   ```
2. اگر `verified.json` دارید، همان کنار اسکریپت (`/opt/mtproxy-bot/verified.json`) بگذارید؛ اسکریپت خودش به `/opt/mtproxy-bot/verified.json` (محل نصب) منتقلش می‌کند.
3. اجرای نصب خودکار:
   ```bash
   sudo bash install-systemd.sh
   ```
   اسکریپت: نصب `python3`/`python3-venv` → ساخت کاربر سیستمی `mtproxy` → کپی کد در `/opt/mtproxy-bot` → ساخت `.venv` و نصب وابستگی‌ها → پرسیدن مخفیانهٔ توکن و ساخت `/opt/mtproxy-bot/.env` → انتقال `verified.json` → ساخت و فعال‌سازی `/etc/systemd/system/mtproxy-bot.service` → اجرا و نمایش وضعیت/لاگ.
4. دستورهای روزمره:
   ```bash
   journalctl -u mtproxy-bot -f             # لاگ زنده
   systemctl status mtproxy-bot             # وضعیت
   systemctl stop mtproxy-bot               # توقف تمیز (وضعیت ذخیره می‌شود)
   systemctl restart mtproxy-bot            # شروع دوباره
   ```
   فایل وضعیت: `/opt/mtproxy-bot/verified.json` · فایل لاگ: `/opt/mtproxy-bot/crash.log` · تنظیمات: `/opt/mtproxy-bot/.env`.

#### نصب دستی systemd (بدون اسکریپت)

```bash
sudo mkdir -p /opt/mtproxy-bot && cd /opt/mtproxy-bot
# فایل‌های bot.py، proxies.py، mtprobe.py، channel_banner.png، requirements.txt، verified.json را اینجا کپی کنید
sudo useradd --system --home-dir /opt/mtproxy-bot --shell /usr/sbin/nologin mtproxy
sudo python3 -m venv .venv
sudo .venv/bin/pip install -r requirements.txt
sudo cp .env.example .env && sudo nano .env      # BOT_TOKEN=...
sudo chmod 600 .env
sudo chown -R mtproxy:mtproxy /opt/mtproxy-bot
# فایل mtproxy-bot.service را باز کنید و این دو خط را مطابق نصب تنظیم کنید:
#   User=mtproxy
#   ExecStart=/opt/mtproxy-bot/.venv/bin/python bot.py
sudo cp mtproxy-bot.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now mtproxy-bot
journalctl -u mtproxy-bot -f
```

### گزینهٔ ج) پلتفرم‌های ابری (Render / Railway / Koyeb / …)

1. مخزن GitHub یا یک زیپ از کد را وصل کنید (فقط فایل‌های کد و `requirements.txt` و `Procfile` لازم است).
2. Build: `pip install -r requirements.txt` — Start: `python bot.py` (`Procfile` هم دارد: `worker: python bot.py`).
3. Environment/Secrets: `BOT_TOKEN` (و اختیاری `CHANNEL_URL`).
4. ⚠️ فایل‌سیستم این پلتفرم‌ها موقت است؛ برای ماندگاری `verified.json` یک **Persistent Disk/Volume** روی `/data` وصل کنید و `STATE_FILE=/data/verified.json` و `LOG_FILE=/data/crash.log` را تنظیم کنید. بدون آن هم بات کار می‌کند ولی امتیاز کاربران بعد از هر ری‌استارت پاک می‌شود.
5. پلتفرم‌های رایگان ممکن است سرویس را در ساعات بی‌کاری بخوابانند؛ برای بات همیشه‌بیدار VPS یا Docker بهتر است.

---

## 🔄 ۶) ترتیب امن انتقال (بدون آسیب به بات)

1. **شناسایی چیزهایی که منتقل می‌شوند:** کد (در زیپ هست)، `verified.json` (اختیاری)، `BOT_TOKEN` (و `CHANNEL_URL`).
2. **آماده‌سازی سرور جدید تا مرحلهٔ قبل از اجرا:** زیپ استخراج شود، `verified.json` در جای خودش کپی شود (`/opt/mtproxy-bot/verified.json` برای systemd یا `/opt/mtproxy-bot/data/verified.json` برای Docker).
3. **توقف Botkeep:** در پنل Botkeep دکمهٔ **Stop** را بزنید (نه Delete، تا اگر لازم شد برگردید). صبر کنید وضعیت Offline/Stopped شود.
4. **اجرای اسکریپت نصب روی سرور جدید:** `sudo bash install-docker.sh` یا `sudo bash install-systemd.sh`. توکن را وارد کنید.
5. **بررسی لاگ:** باید این خط‌ها را ببینید:
   - `BOT_TOKEN present: True`
   - `bot starting (long polling)`
   - `Application started`
   - `catalog refreshed: N proxies` (یا `loaded N previously verified proxies (… flagged bad) from state file` اگر `verified.json` آورده‌اید)
   - بعد از حدود ۲۰–۳۰ ثانیه: `iran check: tested=5 ok=… iran_alive=… best_iran_ms=…`
   - بعد از حدود ۴۵ ثانیه: `mtproto check: tested=… ok=… full_alive=… best_tg_ms=…`
   - اگر کانال تنظیم شده باشد: `channel auto-post: enabled target=… schedule=hourly at :00 (Tehran)` و سر ساعت `channel post sent: … photo=True` (اگر عکس رد شود `photo=False` یا خطای `channel photo post failed … trying text post instead`).
   - اگر خط `WARNING`/`ERROR`/`Traceback` دیدید، بخش ۸ (عیب‌یابی) را ببینید.
6. **تست در تلگرام:**
   - `/start` → دکمه‌های «🎁 پروکسی رایگان»، «📊 وضعیت لیست»، «ℹ️ راهنما» بیاید.
   - «🎁 پروکسی رایگان» → ۵ پروکسی با دکمه‌های اتصال و بازخورد ✅/⚠️/🚫 بیاید.
   - یک بازخورد ✅ بزنید → نشانهٔ ✅ کنار همان مورد بیاید و در `verified.json` ذخیره شود.
   - `/share` → متن و دکمهٔ «📣 ارسال به دوستان» بیاید (و اگر `CHANNEL_URL` گذاشته‌اید، «📢 کانال ما»).
   - `/stats` → آمار لیست را نشان دهد.
7. **پاک‌سازی (فقط وقتی همه‌چیز روی سرور جدید خوب کار کرد):** در Botkeep می‌توانید سرور را Delete کنید. نام کاربری بات، لینک تلگرام و توکن هیچ تغییری نمی‌کنند و چیزی به Botkeep وابسته نیست.

> 💡 **اگر Botkeep ناگهان از دسترس خارج شد و `verified.json` نداشتید:** نگران نباشید. فقط کد را روی سرور جدید بالا بیاورید؛ بات خودش منابع را می‌گیرد و لیست را از نو می‌سازد. چند دقیقهٔ اول ممکن است پیام «هنوز در حال تست هستم» ببینید؛ طبیعی است.
>
> 💡 **بازگشت (Rollback):** اگر سرور جدید مشکل داشت، اول آن را Stop کنید (`docker compose stop` یا `systemctl stop mtproxy-bot`) بعد در Botkeep **Start** را بزنید؛ بات قدیمی همان‌جا با `verified.json` خودش برمی‌گردد.

---

## 🗂️ ۷) پشتیبان‌گیری و انتقال‌های بعدی

- **Docker:** کل پوشهٔ `data/` را دورهای کپی کنید:
  ```bash
  cd /opt/mtproxy-bot && tar czf backup-$(date +%F).tar.gz data/
  ```
- **systemd:** فایل وضعیت و لاگ (توکن را در بکاپ‌های عمومی نگذارید):
  ```bash
  sudo tar czf /root/mtproxy-state-$(date +%F).tar.gz -C /opt/mtproxy-bot verified.json crash.log
  ```
- برای بردن به سرور بعدی، فقط `verified.json` را در جای درست (`data/` یا `/opt/mtproxy-bot/`) بگذارید. اگر بات در حال اجراست، بعد از کپی یک‌بار ری‌استارت کنید تا فایل جدید خوانده شود. (بات هنگام توقف تمیز هم وضعیت را ذخیره می‌کند.)
- به‌روزرسانی کد: فایل‌های جدید `bot.py`/`proxies.py`/`mtprobe.py`/`channel_banner.png` را از GitHub یا زیپ جایگزین کنید؛ Docker: `docker compose up -d --build`؛ systemd: `chown + systemctl restart mtproxy-bot`.

---

## 🛠️ ۸) عیب‌یابی

| پیام / نشانه | علت و راه حل |
|---|---|
| `Conflict: terminated by other getUpdates request` | نسخهٔ دیگری از بات با همین توکن روشن است (Botkeep یا سرور دیگر). یکی را Stop کنید. |
| `BOT_TOKEN is not set` | `.env` کنار کد نیست یا خالی/غلط است. Docker: `cd /opt/mtproxy-bot && cat .env` (فقط وجود خط `BOT_TOKEN=` را ببینید، مقدار را جایی کپی نکنید). systemd: `/opt/mtproxy-bot/.env`. فایل باید مالک `mtproxy` و دسترسی `600` باشد. |
| `PermissionError` / `could not save state file` | پوشهٔ داده قابل نوشتن نیست. Docker: `chown 10001:10001 /opt/mtproxy-bot/data`؛ systemd: `chown -R mtproxy:mtproxy /opt/mtproxy-bot`. |
| `/proc/...` یا `python: command not found` | پایتون نصب نیست؛ اسکریپت systemd را دوباره اجرا کنید یا `apt-get install -y python3 python3-venv`. |
| `docker: command not found` | Docker نصب نشده؛ `sudo bash install-docker.sh` را دوباره اجرا کنید یا از گزینهٔ systemd استفاده کنید. |
| `unzip: command not found` | `apt-get install -y unzip` یا به‌جای آن `python3 -m zipfile -e mtproxy-bot-migration.zip /opt`. |
| بات بالا می‌آید ولی پروکسی نمی‌دهد | ۱–۳ دقیقهٔ اول طبیعی است (گرم‌کردن). اگر ماند، لاگ را ببینید: خط `iran check failed` یعنی Globalping موقتاً محدود/قطع است (بات خودش تلاش می‌کند و موقتاً از لیست سرور نمایش می‌دهد)؛ نبود `catalog refreshed` یعنی سرور به GitHub دسترسی ندارد. |
| `verified.json` آورده‌ام ولی در لاگ `loaded … from state file` نیست | مسیر اشتباه است. Docker: باید در `/opt/mtproxy-bot/data/verified.json` باشد؛ systemd: `/opt/mtproxy-bot/verified.json`. بعد از کپی، ری‌استارت کنید. |
| کانتینر مدام Restart می‌شود | `docker compose logs --tail=60` را ببینید؛ معمولاً `.env` یا دسترسی `data/` مشکل دارد. |
| `iran check failed (...): ... (HTTP 429)` یا `globalping rate limited` | سقف رایگان ساعتی Globalping؛ بات خودش صبر می‌کند و موقتاً با اولویت میزبان ایران نمایش می‌دهد. |
| زمان لاگ‌ها با تهران فرق دارد | لاگ سرور UTC است؛ خود بات ساعت‌های `/stats` را به وقت تهران (UTC+3:30) نشان می‌دهد. |
| نمی‌خواهم پورت باز کنم | لازم نیست! بات فقط اتصال خروجی (long polling) دارد. |

---

## 📋 ۹) چک‌لیست نهایی بعد از انتقال

- [ ] Botkeep در حالت Stop است (یا حذف شده).
- [ ] فقط یک نمونه از بات روشن است.
- [ ] در لاگ `BOT_TOKEN present: True`، `bot starting (long polling)`، `catalog refreshed` و `iran check` دیده می‌شود و خط `WARNING/ERROR` نیست.
- [ ] در تلگرام `/start`، «🎁 پروکسی رایگان»، یک بازخورد و `/share` کار می‌کنند.
- [ ] فایل `verified.json` در حال نوشته‌شدن است (بعد از چند دقیقه زمان فایل عوض می‌شود).
- [ ] `.env` دسترسی `600` دارد و در هیچ جای عمومی (GitHub، کانال، اسکرین‌شات) نیست.
- [ ] یک بکاپ از `verified.json` گرفته‌اید.
- [ ] (اختیاری) اگر کانال دارید، `CHANNEL_URL` در `.env` تنظیم و ری‌استارت شده است.

---

## ❓ پرسش‌های پرتکرار

**آیا نام کاربری یا لینک بات عوض می‌شود؟** نه. ربات همان ربات تلگرام است و فقط محل اجرایش عوض شده.

**آیا کاربران فعلی چیزی از دست می‌دهند؟** نه. تاریخچهٔ چت‌هایشان سر جای خود است. فقط دکمه‌های پیام‌های خیلی قدیمی (بیشتر از ۶ ساعت) منقضی می‌شوند؛ بقیه کار می‌کنند.

**اگر اینترنت سرور جدید به GitHub یا Globalping دسترسی نداشته باشد چه می‌شود؟** بات بالا می‌آید ولی لیست پروکسی خالی می‌ماند یا `iran check failed` می‌بینید. سرور دیگری انتخاب کنید یا `crash.log` را بفرستید تا بررسی شود.

**آیا می‌توانم روی چند سرور هم‌زمان اجرا کنم؟** نه با یک توکن. اگر می‌خواهید نسخهٔ آزمایشی داشته باشید، از @BotFather یک بات دوم با توکن دوم بسازید.

**اگر Botkeep منقضی شد چه؟** اگر کد را از قبل روی سرور جدید آورده باشید، هیچ اتفاقی برای بات نمی‌افتد. اگر نه، فقط کد را از این زیپ یا GitHub بردارید؛ فقط `verified.json` (امتیاز کاربران) از دست می‌رود که بات دوباره می‌سازد.
