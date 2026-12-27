"""بات تلگرام معرفی پروکسی‌های رایگان MTProxy.

اجرا:
    BOT_TOKEN=<توکن> python bot.py

این بات از long polling استفاده می‌کند و به پورت ورودی نیاز ندارد؛
بنابراین روی پلن رایگان Botkeep هم اجرا می‌شود.

پروکسی‌ها از منابع عمومیِ تأییدشده گرفته می‌شوند، اتصال آن‌ها از سرور بات و از
نودهای ایرانی سنجیده می‌شود و بات فقط پروکسی‌هایی را نشان می‌دهد که از ایران در
دسترس‌اند. هر بار «۵ پروکسی دیگر» یک پیام جدید با ۵ مورد بعدی می‌فرستد.
"""

from __future__ import annotations

import asyncio
import html
import logging
import logging.handlers
import os
import re
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQueryResultArticle,
    InputTextMessageContent,
    LinkPreviewOptions,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    InlineQueryHandler,
    MessageHandler,
    filters,
)

from proxies import ProxyPool, VerifiedProxy, verifier_loop

TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30))
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)

BTN_FREE = "🎁 پروکسی رایگان"
BTN_STATS = "📊 وضعیت لیست"
BTN_HELP = "ℹ️ راهنما"

BATCH_TTL = 6 * 3600  # دکمهٔ «هیچ‌کدام وصل نشد» تا ۶ ساعت معتبر است
BATCH_KEEP = 80
INLINE_RESULTS = 5  # چند پروکسی در حالت inline پیشنهاد شود
INLINE_CACHE_TIME = 30  # ثانیه؛ نتایج inline کوتاه‌مدت کش می‌شوند تا تازه بمانند
INLINE_FRESH_TIMEOUT = 5.0  # ثانیه؛ حداکثر انتظار برای تأیید تازهٔ پروکسی‌ها در حالت inline

CHANNEL_CAPTION_LIMIT = 1024  # سقف طول کپشن عکس در تلگرام

logger = logging.getLogger(__name__)


def main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [[BTN_FREE], [BTN_STATS, BTN_HELP]],
        resize_keyboard=True,
        input_field_placeholder="یکی از گزینه‌ها را انتخاب کنید",
    )


def _latency_text(item: VerifiedProxy, iran_active: bool) -> str:
    if iran_active and item.iran_latency_ms is not None:
        return f"⚡ {item.iran_latency_ms:.0f}ms"
    return f"⚡ {item.latency_ms:.0f}ms"


def _connect_label(index: int, item: VerifiedProxy, iran_active: bool) -> str:
    label = f"🔗 اتصال {index} — {_latency_text(item, iran_active)}"
    if item.tg_latency_ms is not None:
        label += f" — 📨 {item.tg_latency_ms:.0f}ms"
    return label


def _toggle_label(hosted_only: bool) -> str:
    return "🌍 نمایش همهٔ پروکسی‌ها" if hosted_only else "🇮🇷 فقط پروکسی‌های میزبان ایران"


# نشانه‌ای که بعد از ثبت بازخورد به دکمهٔ «اتصال» همان مورد اضافه می‌شود.
FEEDBACK_MARKERS = {"good": " ✅", "soft": " ⚠️", "bad": " 🚫"}
FEEDBACK_NAMES = {"good": "خوب بود", "soft": "وصل شد ولی پیام نیامد", "bad": "وصل نشد"}

SHARE_TEXT = (
    "🎁 پروکسی رایگان MTProxy تلگرام — این بات پروکسی‌های سالم رو از ایران تست می‌کنه و بهت پیشنهاد می‌ده:"
)


def _channel_url() -> str:
    """لینک کانال/گروه تبلیغاتی (اختیاری) از متغیر محیطی CHANNEL_URL."""
    return os.environ.get("CHANNEL_URL", "").strip()


def _share_url(bot_username: str | None) -> str | None:
    """لینک «ارسال به دوستان» تلگرام برای معرفی بات."""
    if not bot_username:
        return None
    return (
        f"https://t.me/share/url?url={quote('https://t.me/' + bot_username)}"
        f"&text={quote(SHARE_TEXT)}"
    )


async def _bot_username(context: ContextTypes.DEFAULT_TYPE) -> str | None:
    username = getattr(context.bot, "username", None)
    if not username:
        try:
            username = (await context.bot.get_me()).username
        except Exception:
            username = None
    return username


def _promo_row(share_url: str | None, channel_url: str | None) -> list[InlineKeyboardButton]:
    row: list[InlineKeyboardButton] = []
    if share_url:
        row.append(InlineKeyboardButton("📣 ارسال به دوستان", url=share_url))
    if channel_url:
        row.append(InlineKeyboardButton("📢 کانال ما", url=channel_url))
    return row


def batch_keyboard(
    batch: dict, batch_id: str | None, with_feedback: bool = True
) -> InlineKeyboardMarkup:
    """کیبورد یک پیام پروکسی‌ها.

    زیر هر دکمهٔ «اتصال» سه دکمهٔ بازخورد مخصوص همان مورد می‌آید (✅ / ⚠️ / 🚫).
    بعد از ثبت بازخورد یک مورد، دکمه‌های بازخورد همان مورد حذف و نشانه‌اش به دکمهٔ
    «اتصال» اضافه می‌شود. ``with_feedback=False`` نسخهٔ بدون دکمه‌های بازخورد است
    (برای پیام‌های قدیمی که دیگر نباید رویشان بازخورد ثبت شود).
    """
    rows: list[list[InlineKeyboardButton]] = []
    fed: dict = batch.get("fed") or {}
    for idx, (label, link) in enumerate(batch.get("buttons", [])):
        marker = FEEDBACK_MARKERS.get(fed.get(idx, ""), "")
        rows.append([InlineKeyboardButton(label + marker, url=link)])
        if with_feedback and batch_id and idx not in fed:
            number = idx + 1
            rows.append(
                [
                    InlineKeyboardButton(f"✅ {number}", callback_data=f"fb:good:{batch_id}:{idx}"),
                    InlineKeyboardButton(f"⚠️ {number}", callback_data=f"fb:soft:{batch_id}:{idx}"),
                    InlineKeyboardButton(f"🚫 {number}", callback_data=f"fb:bad:{batch_id}:{idx}"),
                ]
            )
    rows.append([InlineKeyboardButton("🔄 ۵ پروکسی دیگر", callback_data="more")])
    if with_feedback and batch_id:
        rows.append(
            [
                InlineKeyboardButton("🚫 هیچ‌کدام وصل نشد", callback_data=f"bad:{batch_id}"),
                InlineKeyboardButton("🔁 تست دوباره", callback_data=f"retry:{batch_id}"),
            ]
        )
    promo = _promo_row(batch.get("share_url"), batch.get("channel_url"))
    if promo:
        rows.append(promo)
    rows.append(
        [InlineKeyboardButton(_toggle_label(bool(batch.get("hosted_only", False))), callback_data="onlyir")]
    )
    return InlineKeyboardMarkup(rows)


def format_proxies(items: list[VerifiedProxy], iran_active: bool, hosted_only: bool = False) -> str:
    if iran_active:
        lead = "این ۵ مورد به‌تازگی از شبکه‌های ایرانی (نودهای داخل ایران) تست شده و در دسترس‌اند:"
        legend_speed = "⚡ = تأخیر اتصال از ایران (هرچه کمتر، بهتر)"
        legend_iran = "🇮🇷 a/b = تعداد نودهای ایرانی که به پروکسی وصل شدند (بیشتر، بهتر)"
    else:
        lead = "این ۵ مورد همین الان از سرور بات تست شده و در دسترس‌اند:"
        legend_speed = "⚡ = تأخیر اتصال از سرور بات (هرچه کمتر، بهتر)"
        legend_iran = "🇮🇷 = تست از ایران موقتاً در دسترس نیست؛ به‌زودی دوباره فعال می‌شود"
    if hosted_only:
        lead += " (فقط پروکسی‌های میزبان ایران)"
    lines = ["<b>🌐 پروکسی‌های رایگان MTProxy</b>", "", lead, ""]
    for index, item in enumerate(items, start=1):
        parts = [f"<code>{html.escape(item.proxy.server)}:{item.proxy.port}</code>"]
        parts.append(_latency_text(item, iran_active))
        if item.tg_latency_ms is not None:
            parts.append(f"📨 {item.tg_latency_ms:.0f}ms")
        if item.iran_ok_nodes > 0:
            parts.append(f"🇮🇷 {item.iran_ok_nodes}/{item.iran_nodes_total}")
        if item.proxy.fake_tls:
            parts.append("🕊")
        if item.iran_hosted:
            parts.append("🏠")
        if item.user_good > 0:
            parts.append("⭐")
        if item.trust >= 2:
            parts.append("✅")
        lines.append(f"{index}. " + " — ".join(parts))
    lines += [
        "",
        f"{legend_speed} · 📨 = تأخیر واقعی هندشیک تلگرام (تست کامل MTProto)",
        "🕊 = fake-TLS · 🏠 = میزبان ایران · ⭐ = تأیید کاربران · ✅ = تأییدشده توسط چند منبع",
        legend_iran,
        "روی دکمهٔ «اتصال» بزنید تا تلگرام پروکسی را فعال کند.",
        "زیر هر اتصال ۳ دکمهٔ بازخورد مخصوص همان مورد است: ✅ = خوب بود · ⚠️ = وصل شد ولی پیام نیامد · 🚫 = وصل نشد.",
        "هر کدام را بزنید فقط همان مورد ثبت می‌شود؛ وقتی هر ۵ مورد بازخورد گرفتند، ۵ پروکسی تازه می‌فرستم.",
    ]
    return "\n".join(lines)


HELP_TEXT = (
    "<b>ℹ️ راهنمای استفاده</b>\n\n"
    "1️⃣ روی دکمهٔ <b>🎁 پروکسی رایگان</b> بزنید.\n"
    "2️⃣ یکی از دکمه‌های «اتصال» را لمس کنید؛ تلگرام پروکسی را فعال می‌کند.\n"
    "3️⃣ با هر بار زدن <b>🔄 ۵ پروکسی دیگر</b>، ۵ پروکسی بعدی در یک <b>پیام جدید</b> فرستاده می‌شود.\n"
    "4️⃣ زیر هر دکمهٔ «اتصال» سه دکمهٔ بازخورد مخصوص <b>همان مورد</b> است؛ هر کدام را بزنید فقط همان "
    "پروکسی ثبت می‌شود و نشانه‌اش به دکمهٔ اتصال اضافه می‌شود:\n"
    "    • <b>✅ n</b> = مورد n خوب بود: امتیاز مثبت می‌گیرد و بالاتر می‌آید.\n"
    "    • <b>⚠️ n</b> = مورد n وصل شد ولی پیام نیامد: ۲۴ ساعت کنار گذاشته می‌شود.\n"
    "    • <b>🚫 n</b> = مورد n وصل نشد: ۶ ساعت کنار گذاشته می‌شود.\n"
    "    وقتی هر ۵ مورد بازخورد گرفتند، همان پیام جمع می‌شود و ۵ پروکسی تازه در پیام جدید می‌آید. "
    "اگر می‌خواهید سریع‌تر رد شوید، دکمه‌های <b>🔄 ۵ پروکسی دیگر</b> یا <b>🚫 هیچ‌کدام وصل نشد</b> "
    "(همهٔ مواردِ بدون بازخورد را کنار می‌گذارد) را بزنید.\n"
    "    • <b>🔁 تست دوباره</b>: همان ۵ مورد زودتر از ایران و با هندشیک واقعی دوباره تست می‌شوند "
    "(حدود ۱–۲ دقیقه بعد نتیجه در لیست دیده می‌شود).\n"
    "5️⃣ با دکمهٔ <b>🇮🇷 فقط پروکسی‌های میزبان ایران</b> می‌توانید فقط پروکسی‌هایی را ببینید که "
    "سرورشان داخل ایران است؛ برای برگشت دوباره روی همان دکمه بزنید.\n"
    "6️⃣ <b>حالت inline:</b> در هر چت (خصوصی یا گروه) نام کاربری بات را با @ تایپ کن و بعد از آن یک کلمه "
    "(مثلاً «پروکسی») بنویس؛ فهرست پروکسی‌های پیشنهادی همان‌جا باز می‌شود و با انتخاب هر مورد، پیام آمادهٔ "
    "«اتصال» در همان چت فرستاده می‌شود.\n"
    "7️⃣ برای معرفی بات به دوستان، دستور /share را بفرست یا دکمهٔ <b>📣 ارسال به دوستان</b> زیر پیام‌ها را بزن.\n\n"
    "<b>پروکسی‌ها چطور انتخاب می‌شوند؟</b>\n"
    "• سرور بات اتصال هر پروکسی را می‌سنجد، بعد <b>هندشیک واقعی MTProxy + MTProto</b> انجام می‌دهد "
    "(ارسال درخواست به تلگرام و انتظار برای پاسخ)؛ پروکسی‌هایی که «وصل می‌شوند ولی پیام رد و بدل "
    "نمی‌کنند» کنار گذاشته می‌شوند.\n"
    "• سپس پروکسی‌های برتر از چند نود ایرانی (شبکه‌های کاربران در تهران) تست می‌شوند و فقط "
    "پروکسی‌هایی نمایش داده می‌شوند که از ایران قابل اتصال باشند.\n"
    "• ترتیب بر اساس تأیید کاربران (⭐)، تعداد شبکه‌های ایرانیِ موفق (🇮🇷)، تأخیر از ایران (⚡)، "
    "موفقیت در تست کامل (📨)، fake-TLS (🕊)، میزبان ایران (🏠) و تعداد منابع تأییدکننده (✅) است.\n\n"
    "<b>نکته‌ها:</b>\n"
    "• این پروکسی‌ها عمومی و متعلق به اشخاص ثالث‌اند؛ ممکن است هر لحظه از کار بیفتند.\n"
    "• تست از ایران از طریق نودهای ایرانیِ سرویس Globalping انجام می‌شود و ممکن است با "
    "شبکهٔ دقیق شما (همراه اول، ایرانسل، مخابرات) کمی تفاوت داشته باشد؛ دکمه‌های بازخورد "
    "همین تفاوت را جبران می‌کنند.\n"
    "• اپراتور پروکسی آی‌پی و اطلاعات اتصال شما را می‌بیند؛ برای کارهای حساس روی پروکسی ناشناس حساب نکنید.\n\n"
    "دستورها: /start /proxies /share /stats /help"
)

EMPTY_TEXT = (
    "⏳ هنوز در حال تست پروکسی‌ها هستم و هنوز مورد تأییدشده‌ای ندارم.\n"
    "لطفاً چند لحظه بعد دوباره «🎁 پروکسی رایگان» را بزنید."
)
EMPTY_IRAN_TEXT = (
    "⏳ همین الان هیچ پروکسی‌ای از شبکه‌های ایران در دسترس نبود.\n"
    "سرور بات مدام در حال تست پروکسی‌های تازه است؛ لطفاً چند لحظه بعد دوباره امتحان کنید."
)
HOSTED_EMPTY_TEXT = (
    "⏳ همین الان پروکسیِ میزبان ایرانِ تأییدشده‌ای در دسترس نیست.\n"
    "با دکمهٔ «🌍 نمایش همهٔ پروکسی‌ها» می‌توانید همه را ببینید، یا چند لحظه بعد دوباره امتحان کنید."
)


def _prefs(context: ContextTypes.DEFAULT_TYPE) -> dict:
    return context.application.bot_data.setdefault("prefs", {})


def _hosted_pref(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> bool:
    return bool(_prefs(context).get(chat_id, False))


def _store_batch(
    context: ContextTypes.DEFAULT_TYPE,
    items: list[VerifiedProxy],
    iran_active: bool,
    hosted_only: bool = False,
    share_url: str | None = None,
    channel_url: str | None = None,
) -> str:
    """اطلاعات این ۵ مورد را نگه می‌دارد تا دکمه‌های بازخورد بتوانند روی آن‌ها عمل کنند."""
    app_data = context.application.bot_data
    seq = int(app_data.get("batch_seq", 0)) + 1
    app_data["batch_seq"] = seq
    batch_id = f"{int(time.time())}-{seq}"
    batches: dict = app_data.setdefault("batches", {})
    batches[batch_id] = {
        "created": time.time(),
        "keys": [item.proxy.key for item in items],
        "iran_active": iran_active,
        "hosted_only": hosted_only,
        "buttons": [
            (_connect_label(index, item, iran_active), item.proxy.link)
            for index, item in enumerate(items, start=1)
        ],
        "fed": {},  # ایندکس هر مورد → نوع بازخورد ثبت‌شده (good / soft / bad)
        "share_url": share_url,  # دکمهٔ «ارسال به دوستان»
        "channel_url": channel_url,  # دکمهٔ «کانال ما» (اختیاری)
    }
    if len(batches) > BATCH_KEEP:
        for old in sorted(batches, key=lambda key: batches[key]["created"])[: len(batches) - BATCH_KEEP]:
            batches.pop(old, None)
    return batch_id


SHARE_REMINDER = (
    "\n\n📣 اگر این بات به کارت می‌آید، با دکمهٔ «📣 ارسال به دوستان» یا دستور /share "
    "به یک دوست معرفی‌اش کن."
)


def _take_share_reminder(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> str | None:
    """یادآوری معرفی بات؛ برای هر چت فقط یک‌بار (در هر اجرای بات) برگردانده می‌شود."""
    reminded: set = context.application.bot_data.setdefault("share_reminded", set())
    if chat_id in reminded:
        return None
    reminded.add(chat_id)
    return SHARE_REMINDER


async def _send_proxies(context: ContextTypes.DEFAULT_TYPE, chat_id: int, pool: ProxyPool) -> None:
    """۵ پروکسی بعدی را در یک پیام جدید می‌فرستد."""
    await pool.wait_ready()
    iran_active = pool.iran_active
    hosted_only = _hosted_pref(context, chat_id)
    share_url = _share_url(await _bot_username(context))
    channel_url = _channel_url() or None
    # هر مورد پیش از نمایش با هندشیک واقعی MTProto همین لحظه تأیید می‌شود تا پروکسیِ مرده فرستاده نشود.
    items = await pool.pick_fresh(count=5, hosted_only=hosted_only)
    if not items:
        if hosted_only:
            text = HOSTED_EMPTY_TEXT
        else:
            text = EMPTY_IRAN_TEXT if iran_active else EMPTY_TEXT
        rows = [[InlineKeyboardButton("🔄 تلاش دوباره", callback_data="more")]]
        promo = _promo_row(share_url, channel_url)
        if promo:
            rows.append(promo)
        rows.append([InlineKeyboardButton(_toggle_label(hosted_only), callback_data="onlyir")])
        keyboard = InlineKeyboardMarkup(rows)
    else:
        batch_id = _store_batch(
            context, items, iran_active, hosted_only, share_url=share_url, channel_url=channel_url
        )
        text = format_proxies(items, iran_active, hosted_only)
        reminder = _take_share_reminder(context, chat_id)
        if reminder:
            text += reminder
        batch = context.application.bot_data["batches"][batch_id]
        keyboard = batch_keyboard(batch, batch_id, with_feedback=True)
    await context.bot.send_message(
        chat_id=chat_id,
        text=text,
        reply_markup=keyboard,
        parse_mode=ParseMode.HTML,
        link_preview_options=NO_PREVIEW,
    )


def _stats_text(pool: ProxyPool) -> str:
    if not pool.catalog_size:
        return "⏳ هنوز لیستی بارگذاری نشده است. لطفاً چند لحظه بعد دوباره امتحان کنید."
    updated = datetime.fromtimestamp(pool.sources_updated_at, TEHRAN_TZ) if pool.sources_updated_at else None
    updated_text = f"{updated:%H:%M}" if updated else "—"
    iran_tested = (
        datetime.fromtimestamp(pool.last_iran_success, TEHRAN_TZ) if pool.last_iran_success else None
    )
    iran_tested_text = f"{iran_tested:%H:%M}" if iran_tested else "—"
    best = pool.best_latency()
    best_text = f"{best:.0f}ms" if best is not None else "—"
    best_ir = pool.best_iran_latency()
    best_ir_text = f"{best_ir:.0f}ms" if best_ir is not None else "—"
    if pool.iran_active:
        iran_line = (
            f"در دسترس از ایران (تست‌شده): <b>{pool.iran_verified_count()}</b> · "
            f"بهترین تأخیر از ایران: <b>{best_ir_text}</b>"
        )
    else:
        iran_line = "تست از ایران: <b>موقتاً در دسترس نیست</b> (به‌زودی دوباره فعال می‌شود)"
    lines = [
        "<b>📊 وضعیت لیست</b>",
        "",
        f"پروکسی‌های موجود در منابع: <b>{pool.catalog_size}</b>",
        f"در دسترس از سرور بات: <b>{pool.verified_count()}</b> · بهترین تأخیر: <b>{best_text}</b>",
        f"تأییدشده با هندشیک واقعی MTProto (📨 تا تلگرام): <b>{pool.mt_verified_count()}</b>",
        iran_line,
        f"آخرین به‌روزرسانی منابع (به وقت تهران): <b>{updated_text}</b> · آخرین تست ایران: <b>{iran_tested_text}</b>",
        "",
        "منابع هر ۱۰ دقیقه و اتصال از سرور بات هر ۱۵ دقیقه تازه می‌شود؛ تست کامل MTProto و تست از ایران هم "
        "چرخشی‌اند: تست از ایران ۵ پروکسی هر ۴ دقیقه (هر پروکسی حدوداً هر ۴۵ دقیقه) و تست کامل MTProto "
        "۲۴ پروکسی در هر دور.",
    ]
    return "\n".join(lines)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    username = await _bot_username(context)
    inline_hint = ""
    if username:
        inline_hint = (
            f"\n\n💡 <b>در هر چت، بدون باز کردن بات:</b> نام کاربری <code>@{html.escape(username)}</code> را "
            "تایپ کن و بعد از آن یک کلمه بنویس (مثلاً «پروکسی») تا پروکسی‌های پیشنهادی همان‌جا بیایند."
        )
    await update.effective_message.reply_text(
        "<b>سلام! 👋</b>\n"
        "من پروکسی‌های رایگان MTProxy تلگرام را از منابع تأییدشده می‌گیرم، "
        "از شبکه‌های ایران تستشان می‌کنم و فقط آن‌هایی را می‌آورم که از ایران در دسترس‌اند.\n\n"
        "✅ <b>رایگان و بدون ثبت‌نام</b> · 🇮🇷 تست‌شده از ایران · 📨 با تست واقعی اتصال به تلگرام\n\n"
        "برای شروع روی <b>🎁 پروکسی رایگان</b> بزن یا دستور /proxies را بفرست. "
        "اگر وصل نشد هم با دکمه‌های ✅ / ⚠️ / 🚫 بازخورد بده تا لیست سالم‌تر شود."
        f"{inline_hint}\n\n"
        "📣 اگر این بات به کارت آمد، با /share یا دکمهٔ «📣 ارسال به دوستان» به یک دوست معرفی‌اش کن.",
        reply_markup=main_keyboard(),
        parse_mode=ParseMode.HTML,
        link_preview_options=NO_PREVIEW,
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        HELP_TEXT,
        reply_markup=main_keyboard(),
        parse_mode=ParseMode.HTML,
        link_preview_options=NO_PREVIEW,
    )


async def cmd_proxies(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _send_proxies(context, update.effective_chat.id, context.application.bot_data["pool"])


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = _stats_text(context.application.bot_data["pool"])
    await update.effective_message.reply_text(
        text, parse_mode=ParseMode.HTML, link_preview_options=NO_PREVIEW
    )


async def cmd_share(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """«/share»: متن و لینک آمادهٔ معرفی بات به دوستان."""
    username = await _bot_username(context)
    if not username:
        await update.effective_message.reply_text("الان نتوانستم نام کاربری بات را بخوانم؛ چند لحظه بعد دوباره /share را بفرست.")
        return
    link = f"https://t.me/{username}"
    share_url = _share_url(username)
    channel_url = _channel_url() or None
    text = (
        "<b>📣 معرفی بات به دوستان</b>\n\n"
        "این متن را برای دوستت بفرست یا در کانال/گروه بگذار:\n\n"
        f"<blockquote>{html.escape(SHARE_TEXT)}\n{link}</blockquote>\n"
        "یا فقط روی دکمهٔ زیر بزن تا تلگرام خودش پیام آماده را برای انتخاب دوستان باز کند."
    )
    rows: list[list[InlineKeyboardButton]] = []
    if share_url:
        rows.append([InlineKeyboardButton("📣 ارسال به دوستان", url=share_url)])
    if channel_url:
        rows.append([InlineKeyboardButton("📢 کانال ما", url=channel_url)])
    await update.effective_message.reply_text(
        text,
        reply_markup=InlineKeyboardMarkup(rows) if rows else None,
        parse_mode=ParseMode.HTML,
        link_preview_options=NO_PREVIEW,
    )


def _inline_text(index: int, item: VerifiedProxy, iran_active: bool, bot_username: str | None) -> str:
    """متن پیامی که با انتخاب هر نتیجه در حالت inline در چت فرستاده می‌شود."""
    parts = [f"<code>{html.escape(item.proxy.server)}:{item.proxy.port}</code>", _latency_text(item, iran_active)]
    if item.tg_latency_ms is not None:
        parts.append(f"📨 {item.tg_latency_ms:.0f}ms")
    if item.iran_ok_nodes > 0:
        parts.append(f"🇮🇷 {item.iran_ok_nodes}/{item.iran_nodes_total}")
    flags: list[str] = []
    if item.proxy.fake_tls:
        flags.append("🕊 fake-TLS")
    if item.iran_hosted:
        flags.append("🏠 میزبان ایران")
    if item.user_good > 0:
        flags.append(f"⭐ {item.user_good}")
    if item.trust >= 2:
        flags.append("✅ تأیید چند منبع")
    lines = [
        "<b>🌐 پروکسی رایگان MTProxy</b>",
        "",
        f"{index}. " + " — ".join(parts),
    ]
    if flags:
        lines.append(" · ".join(flags))
    lines += ["", "روی دکمهٔ «🔗 اتصال» بزن تا تلگرام پروکسی را فعال کند."]
    if bot_username:
        lines.append(f"🔗 پروکسی‌های بیشتر: @{html.escape(bot_username)}")
    return "\n".join(lines)


def _inline_description(item: VerifiedProxy) -> str:
    parts = ["پروکسی رایگان MTProxy — تست‌شده از ایران ✅"]
    if item.proxy.fake_tls:
        parts.append("🕊 fake-TLS")
    if item.iran_hosted:
        parts.append("🏠 میزبان ایران")
    if item.user_good > 0:
        parts.append(f"⭐ {item.user_good}")
    return " · ".join(parts)


async def on_inline(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """حالت inline: با تایپ @نام_بات در هر چت، بهترین پروکسی‌های فعلی پیشنهاد می‌شوند.

    از ``pool.top`` استفاده می‌کند تا نوبت چرخش پیام‌های عادی به هم نخورد. اگر هنوز
    پروکسی آماده‌ای نباشد، یک نتیجهٔ راهنما با دکمهٔ باز کردن بات برمی‌گرداند.
    """
    query = update.inline_query
    if query is None:
        return
    pool: ProxyPool = context.application.bot_data.get("pool")
    try:
        username = await _bot_username(context)
        bot_url = f"https://t.me/{username}" if username else None
        results: list[InlineQueryResultArticle] = []
        items: list[VerifiedProxy] = []
        iran_active = False
        if pool is not None:
            await pool.wait_ready(timeout=1.5)
            iran_active = pool.iran_active
            # تأیید تازه با هندشیک واقعی؛ اگر کند بود، نتایج عادی (تست‌شده در چرخهٔ پس‌زمینه) برمی‌گردد.
            try:
                items = await asyncio.wait_for(
                    pool.top_fresh(count=INLINE_RESULTS), timeout=INLINE_FRESH_TIMEOUT
                )
            except asyncio.TimeoutError:
                logger.info("inline fresh check timed out; falling back to regular top list")
                items = pool.top(count=INLINE_RESULTS)
        for index, item in enumerate(items, start=1):
            results.append(
                InlineQueryResultArticle(
                    id=f"p{index}-{item.proxy.hostport}"[:64],
                    title=_connect_label(index, item, iran_active),
                    description=_inline_description(item),
                    input_message_content=InputTextMessageContent(
                        message_text=_inline_text(index, item, iran_active, username),
                        parse_mode=ParseMode.HTML,
                        link_preview_options=NO_PREVIEW,
                    ),
                    reply_markup=InlineKeyboardMarkup(
                        [[InlineKeyboardButton("🔗 اتصال", url=item.proxy.link)]]
                    ),
                )
            )
        if not items:
            wait_text = EMPTY_IRAN_TEXT if iran_active else "⏳ هنوز پروکسی سالمی آماده نیست؛ چند لحظه بعد دوباره امتحان کن."
            results.append(
                InlineQueryResultArticle(
                    id="not-ready",
                    title="⏳ هنوز پروکسی سالمی آماده نیست",
                    description="چند لحظه بعد دوباره امتحان کن یا بات را باز کن",
                    input_message_content=InputTextMessageContent(
                        message_text="<b>🎁 پروکسی رایگان MTProxy تلگرام</b>\n\n" + html.escape(wait_text),
                        parse_mode=ParseMode.HTML,
                        link_preview_options=NO_PREVIEW,
                    ),
                    reply_markup=(
                        InlineKeyboardMarkup([[InlineKeyboardButton("🚀 باز کردن بات", url=bot_url)]])
                        if bot_url
                        else None
                    ),
                )
            )
        if bot_url and items:
            results.append(
                InlineQueryResultArticle(
                    id="open-bot",
                    title="🎁 دریافت ۵ پروکسی رایگان",
                    description="بات را باز کن و پروکسی‌های تازه را مستقیم بگیر",
                    input_message_content=InputTextMessageContent(
                        message_text=(
                            "<b>🎁 پروکسی رایگان MTProxy تلگرام</b>\n\n"
                            "پروکسی‌های سالم و تست‌شده از ایران را از بات بگیر؛ رایگان و بدون ثبت‌نام."
                        ),
                        parse_mode=ParseMode.HTML,
                        link_preview_options=NO_PREVIEW,
                    ),
                    reply_markup=InlineKeyboardMarkup(
                        [[InlineKeyboardButton("🚀 باز کردن بات", url=bot_url)]]
                    ),
                )
            )
        await query.answer(results, cache_time=INLINE_CACHE_TIME, is_personal=False)
    except Exception:
        logger.exception("inline query failed")
        try:
            await query.answer([], cache_time=0, is_personal=True)
        except Exception:
            logger.exception("inline query answer failed")


# ---------- پست خودکار کانال (هر ساعت / ساعت‌های دلخواه) ----------

DEFAULT_CHANNEL_POST_TIMES = "hourly"  # هر ساعت سر ساعت (HH:00) به وقت تهران


def _channel_target() -> str | None:
    """مقصد پست کانال: متغیر CHANNEL_ID (مثل @my_channel یا -100...) یا نام کاربری عمومی از CHANNEL_URL.

    لینک‌های دعوت خصوصی (t.me/+... یا t.me/joinchat/...) به‌عنوان مقصد پست قابل استفاده نیستند؛
    در آن صورت باید CHANNEL_ID (شناسهٔ عددی -100...) تنظیم شود.
    """
    target = os.environ.get("CHANNEL_ID", "").strip()
    if target:
        return target
    url = _channel_url()
    if not url:
        return None
    match = re.match(r"^(?:https?://)?(?:t\.me|telegram\.me)/([A-Za-z][A-Za-z0-9_]{3,31})/?$", url)
    return f"@{match.group(1)}" if match else None


def _channel_post_times() -> list[tuple[int, int]]:
    """ساعت‌های پست خودکار کانال به وقت تهران از متغیر CHANNEL_POST_TIMES.

    قالب‌ها:
    - ``hourly`` (پیش‌فرض): هر ساعت سر ساعت (HH:00)
    - ``hourly:30``: هر ساعت در دقیقهٔ ۳۰
    - فهرست ساعت‌ها مثل ``12:30,21:30``
    - ``off``: خاموش‌کردن پست خودکار
    """
    raw = os.environ.get("CHANNEL_POST_TIMES", DEFAULT_CHANNEL_POST_TIMES).strip()
    lowered = raw.lower()
    if lowered in {"off", "none", "no", "0", "disable", "disabled"}:
        return []
    if lowered.startswith("hourly"):
        rest = lowered[len("hourly"):].lstrip(" :")
        minute = 0
        if rest:
            if not re.fullmatch(r"\d{1,2}", rest) or not (0 <= int(rest) <= 59):
                logger.warning("ignoring invalid CHANNEL_POST_TIMES entry: %r", raw)
                return []
            minute = int(rest)
        return [(hour, minute) for hour in range(24)]
    times: list[tuple[int, int]] = []
    for part in raw.replace("،", ",").split(","):
        part = part.strip()
        if not part:
            continue
        match = re.fullmatch(r"(\d{1,2}):(\d{2})", part)
        if not match or not (0 <= int(match.group(1)) <= 23 and 0 <= int(match.group(2)) <= 59):
            logger.warning("ignoring invalid CHANNEL_POST_TIMES entry: %r", part)
            continue
        times.append((int(match.group(1)), int(match.group(2))))
    return sorted(set(times))


def _channel_schedule_label(times: list[tuple[int, int]]) -> str:
    """برچسب خوانا برای لاگ: «hourly at :00» یا فهرست ساعت‌ها."""
    if (
        len(times) == 24
        and [hour for hour, _ in times] == list(range(24))
        and len({minute for _, minute in times}) == 1
    ):
        return f"hourly at :{times[0][1]:02d}"
    return ", ".join(f"{hour:02d}:{minute:02d}" for hour, minute in times)


def _next_channel_slot(now: datetime, times: list[tuple[int, int]]) -> datetime | None:
    """نزدیک‌ترین نوبت پست بعدی (به وقت تهران)."""
    for day_offset in (0, 1):
        day = (now + timedelta(days=day_offset)).date()
        for hour, minute in times:
            slot = datetime(day.year, day.month, day.day, hour, minute, tzinfo=TEHRAN_TZ)
            if slot > now:
                return slot
    return None


def _channel_slot_key(slot: datetime) -> str:
    return f"{slot:%Y-%m-%d %H:%M}"


def _channel_banner_path() -> str:
    """مسیر بنر تصویری پست کانال (کنار bot.py). اگر فایل نباشد، پست متنی فرستاده می‌شود."""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "channel_banner.png")


def _channel_post_content(
    items: list[VerifiedProxy], iran_active: bool, bot_username: str | None
) -> tuple[str, InlineKeyboardMarkup] | None:
    """متن (کپشن) و دکمه‌های پست کانال «پروکسی‌های رایگان همین ساعت»؛ اگر items خالی باشد None.

    متن کوتاه نگه داشته می‌شود تا در سقف ۱۰۲۴ نویسه‌ای کپشن عکس تلگرام جا شود.
    """
    if not items:
        return None
    bot_url = f"https://t.me/{bot_username}" if bot_username else None
    lines = [
        "🔥 <b>پروکسی‌های رایگان MTProxy — همین ساعت</b>",
        "",
        "🇮🇷 تست‌شده از ایران · 📨 با اتصال واقعی به تلگرام · 🎁 رایگان و بدون ثبت‌نام"
        if iran_active
        else "✅ تست‌شده با اتصال واقعی به تلگرام · 🎁 رایگان و بدون ثبت‌نام",
        "",
    ]
    rows: list[list[InlineKeyboardButton]] = []
    for index, item in enumerate(items, start=1):
        parts = [f"<code>{html.escape(item.proxy.server)}:{item.proxy.port}</code>", _latency_text(item, iran_active)]
        if item.tg_latency_ms is not None:
            parts.append(f"📨 {item.tg_latency_ms:.0f}ms")
        if item.proxy.fake_tls:
            parts.append("🕊")
        if item.iran_hosted:
            parts.append("🏠")
        if item.user_good > 0:
            parts.append("⭐")
        lines.append(f"{index}️⃣ " + " — ".join(parts))
        rows.append([InlineKeyboardButton(_connect_label(index, item, iran_active), url=item.proxy.link)])
    lines += [
        "",
        "⚡ سرعت از ایران · 📨 سرعت اتصال به تلگرام · 🕊 fake-TLS · 🏠 میزبان ایران · ⭐ تأیید کاربران",
        "👆 روی دکمهٔ «اتصال» بزنید تا تلگرام پروکسی را فعال کند.",
    ]
    if bot_url and bot_username:
        # آدرس بات در پایین‌ترین خط پیام، به‌صورت تگ @username که لینک کلیک‌پذیر به بات است.
        tag = f'<a href="{html.escape(bot_url, quote=True)}">@{html.escape(bot_username)}</a>'
        lines += ["", f"🤖 <b>پروکسی‌های بیشتر و رایگان:</b> {tag}"]
        rows.append([InlineKeyboardButton("🤖 دریافت پروکسی رایگان از بات", url=bot_url)])
        share_url = _share_url(bot_username)
        if share_url:
            rows.append([InlineKeyboardButton("📣 ارسال به دوستان", url=share_url)])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


async def _post_to_channel(application: Application, target: str) -> bool:
    """یک پست «پروکسی‌های رایگان همین ساعت» به کانال می‌فرستد (با بنر تصویری اگر موجود باشد).

    بات باید در کانال ادمین/عضو با اجازهٔ ارسال باشد. پروکسی‌ها پیش از ارسال با
    هندشیک واقعی MTProto همین لحظه تأیید می‌شوند تا مورد مرده در پست نیاید.
    """
    pool: ProxyPool = application.bot_data["pool"]
    try:
        await pool.wait_ready(timeout=20.0)
    except Exception:
        logger.info("channel post: pool not ready yet, continuing", exc_info=True)
    username = getattr(application.bot, "username", None)
    if not username:
        try:
            username = (await application.bot.get_me()).username
        except Exception:
            username = None
    items = await pool.top_fresh(count=5)
    content = _channel_post_content(items, pool.iran_active, username)
    if content is None:
        logger.warning("channel post skipped: no verified proxy available right now (target=%s)", target)
        return False
    text, keyboard = content
    banner = _channel_banner_path()
    message = None
    used_photo = False
    error: Exception | None = None
    if os.path.isfile(banner) and len(text) <= CHANNEL_CAPTION_LIMIT:
        try:
            with open(banner, "rb") as photo:
                message = await application.bot.send_photo(
                    chat_id=target,
                    photo=photo,
                    caption=text,
                    reply_markup=keyboard,
                    parse_mode=ParseMode.HTML,
                )
            used_photo = True
            error = None
        except Exception as exc:
            error = exc
            message = None
            logger.warning(
                "channel photo post failed (target=%s): %s: %s; trying text post instead",
                target,
                type(exc).__name__,
                exc,
            )
    if message is None:
        try:
            message = await application.bot.send_message(
                chat_id=target,
                text=text,
                reply_markup=keyboard,
                parse_mode=ParseMode.HTML,
                link_preview_options=NO_PREVIEW,
            )
            error = None
        except Exception as exc:
            error = exc
    if error is not None:
        logger.warning(
            "channel post failed (target=%s): %s: %s — make sure the bot is an admin in the channel "
            "with permission to post messages",
            target,
            type(error).__name__,
            error,
        )
        return False
    logger.info(
        "channel post sent: chat=%s message_id=%s items=%d photo=%s",
        target,
        getattr(message, "message_id", "?"),
        len(items),
        used_photo,
    )
    return True


async def daily_channel_post_loop(application: Application) -> None:
    """در ساعت‌های CHANNEL_POST_TIMES (پیش‌فرض: هر ساعت سر ساعت، به وقت تهران) پست کانال را می‌فرستد."""
    target = _channel_target()
    times = _channel_post_times()
    if not target:
        logger.info("channel auto-post: disabled (CHANNEL_ID / CHANNEL_URL public link not set)")
        return
    if not times:
        logger.info("channel auto-post: disabled by CHANNEL_POST_TIMES=%r", os.environ.get("CHANNEL_POST_TIMES", ""))
        return
    schedule_text = _channel_schedule_label(times)
    logger.info("channel auto-post: enabled target=%s schedule=%s (Tehran)", target, schedule_text)
    posted: set[str] = application.bot_data.setdefault("channel_posted", set())
    while True:
        try:
            now = datetime.now(TEHRAN_TZ)
            due_slot: datetime | None = None
            for hour, minute in times:
                slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                delta = (now - slot).total_seconds()
                if 0 <= delta < 90 and _channel_slot_key(slot) not in posted:
                    due_slot = slot
                    break
            if due_slot is not None:
                key = _channel_slot_key(due_slot)
                posted.add(key)
                if len(posted) > 400:  # جلوگیری از رشد بی‌نهایت حافظه
                    posted.intersection_update(sorted(posted)[-200:])
                await _post_to_channel(application, target)
                await asyncio.sleep(5)
                continue
            upcoming = _next_channel_slot(now, times)
            if upcoming is None:
                await asyncio.sleep(60)
                continue
            wait = (upcoming - now).total_seconds()
            await asyncio.sleep(max(1.0, min(wait, 60.0)))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("daily channel post loop error")
            await asyncio.sleep(30)


def _admin_ids() -> set[str]:
    raw = os.environ.get("ADMIN_IDS", "")
    return {part.strip() for part in raw.replace("،", ",").split(",") if part.strip()}


async def cmd_channelpost(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """«/channelpost»: ارسال دستی همین حالای پست کانال — فقط برای شناسه‌های داخل ADMIN_IDS."""
    user_id = str(getattr(update.effective_user, "id", ""))
    if not _admin_ids() or user_id not in _admin_ids():
        await update.effective_message.reply_text("⛔ این دستور فقط برای مدیر بات فعال است.")
        return
    target = _channel_target()
    if not target:
        await update.effective_message.reply_text(
            "مقصد کانال تنظیم نشده؛ CHANNEL_ID (مثل @my_channel) یا CHANNEL_URL را در تنظیمات بگذارید."
        )
        return
    ok = await _post_to_channel(context.application, target)
    if ok:
        await update.effective_message.reply_text("✅ پست کانال فرستاده شد.")
    else:
        await update.effective_message.reply_text(
            "❌ ارسال پست به کانال ناموفق بود؛ جزئیات در crash.log است. "
            "مطمئن شوید بات در کانال ادمین با اجازهٔ «ارسال پیام» است و مقصد درست تنظیم شده."
        )


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (update.effective_message.text or "").strip()
    pool: ProxyPool = context.application.bot_data["pool"]
    if text == BTN_FREE:
        await _send_proxies(context, update.effective_chat.id, pool)
    elif text == BTN_STATS:
        await cmd_stats(update, context)
    elif text == BTN_HELP:
        await cmd_help(update, context)


async def on_more(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """«۵ پروکسی دیگر»: ۵ مورد تازه در یک پیام جدید."""
    query = update.callback_query
    logger.info("callback received: data=%r user=%s", query.data, query.from_user.id)
    await query.answer("در حال آماده‌سازی ۵ پروکسی تازه…")
    pool: ProxyPool = context.application.bot_data["pool"]
    try:
        await _send_proxies(context, query.message.chat_id, pool)
    except Exception:
        logger.exception("sending new proxies message failed")


def _clean_keyboard(batch: dict) -> InlineKeyboardMarkup:
    """کیبورد پیام قبلی بدون دکمه‌های بازخورد (با نشانهٔ مواردی که بازخورد گرفته‌اند)."""
    return batch_keyboard(batch, None, with_feedback=False)


def _pop_batch(query, context: ContextTypes.DEFAULT_TYPE) -> tuple[dict | None, str]:
    """دستهٔ مربوط به دکمه را برمی‌گرداند؛ اگر منقضی/ناموجود بود، همان‌جا به کاربر اطلاع می‌دهد."""
    data = query.data or ""
    batch_id = data.split(":", 1)[1] if ":" in data else ""
    batches: dict = context.application.bot_data.get("batches", {})
    batch = batches.get(batch_id)
    logger.info(
        "callback received: data=%r user=%s known_batch=%s",
        data,
        query.from_user.id,
        batch is not None,
    )
    if batch and time.time() - batch.get("created", 0) > BATCH_TTL:
        batches.pop(batch_id, None)
        batch = None
    return batch, batch_id


async def _stale_answer(query) -> None:
    await query.answer(
        "این دکمه دیگر معتبر نیست؛ از دکمهٔ «🎁 پروکسی رایگان» استفاده کنید.",
        show_alert=True,
    )


def _unfed_keys(batch: dict) -> list:
    """پروکسی‌هایی از این دسته که هنوز بازخورد جداگانه نگرفته‌اند (تا بازخورد گروهی روی «خوب»ها اثر نگذارد)."""
    fed: dict = batch.get("fed") or {}
    return [key for idx, key in enumerate(batch["keys"]) if idx not in fed]


async def _feedback_flow(update: Update, context: ContextTypes.DEFAULT_TYPE, kind: str) -> None:
    """بازخورد گروهی (bad / soft): دسته کنار گذاشته می‌شود، دکمه‌های گزارش حذف و ۵ مورد تازه فرستاده می‌شود."""
    query = update.callback_query
    batch, batch_id = _pop_batch(query, context)
    if not batch:
        await _stale_answer(query)
        return
    keys = _unfed_keys(batch)
    if not keys:
        context.application.bot_data.get("batches", {}).pop(batch_id, None)
        await query.answer("برای همهٔ این ۵ مورد قبلاً بازخورد ثبت شده بود؛ اگر موردی ماند، «🔄 ۵ پروکسی دیگر» را بزنید.", show_alert=True)
        try:
            await query.edit_message_reply_markup(reply_markup=_clean_keyboard(batch))
        except Exception:
            logger.info("could not update the reported message markup", exc_info=True)
        return
    if kind == "bad":
        toast = "باشد؛ این ۵ مورد کنار گذاشته شد و ۵ پروکسی تازه فرستاده می‌شود."
    else:
        toast = "ممنون؛ این ۵ مورد ۲۴ ساعت کنار گذاشته شد و ۵ پروکسی تازه فرستاده می‌شود."
    await query.answer(toast)
    pool: ProxyPool = context.application.bot_data["pool"]
    context.application.bot_data.get("batches", {}).pop(batch_id, None)
    if kind == "bad":
        count = pool.report_bad(keys)
        logger.info("reported bad: %d proxies from batch %s", count, batch_id)
    else:
        count = pool.report_soft(keys)
        logger.info("reported soft (connected, no messages): %d proxies from batch %s", count, batch_id)
    # دکمه‌های گزارش روی پیام قبلی حذف می‌شوند تا دوباره زده نشوند.
    try:
        await query.edit_message_reply_markup(reply_markup=_clean_keyboard(batch))
    except Exception:
        logger.info("could not update the reported message markup", exc_info=True)
    try:
        await _send_proxies(context, query.message.chat_id, pool)
    except Exception:
        logger.exception("sending replacement proxies message failed")


async def on_bad(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """«هیچ‌کدام وصل نشد»: این ۵ مورد ۶ ساعت کنار گذاشته می‌شوند و ۵ مورد تازه فرستاده می‌شود."""
    await _feedback_flow(update, context, "bad")


async def on_soft(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """«وصل شد ولی پیام نیامد»: این ۵ مورد ۲۴ ساعت کنار گذاشته می‌شوند و ۵ مورد تازه فرستاده می‌شود."""
    await _feedback_flow(update, context, "soft")


async def on_good(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """«این‌ها خوب بودند»: امتیاز مثبت می‌گیرند، دکمه‌های گزارش حذف و ۵ مورد تازه فرستاده می‌شود."""
    query = update.callback_query
    batch, batch_id = _pop_batch(query, context)
    if not batch:
        await _stale_answer(query)
        return
    await query.answer("ممنون! این ۵ مورد امتیاز مثبت گرفتند و بالاتر می‌آیند؛ ۵ پروکسی تازه هم می‌فرستم.")
    pool: ProxyPool = context.application.bot_data["pool"]
    context.application.bot_data.get("batches", {}).pop(batch_id, None)
    count = pool.report_good(_unfed_keys(batch))
    logger.info("reported good: %d proxies from batch %s", count, batch_id)
    try:
        await query.edit_message_reply_markup(reply_markup=_clean_keyboard(batch))
    except Exception:
        logger.info("could not update the reported message markup", exc_info=True)
    try:
        await _send_proxies(context, query.message.chat_id, pool)
    except Exception:
        logger.exception("sending replacement proxies message failed")


async def on_item_feedback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """بازخورد برای یک اتصال مشخص: fb:<good|soft|bad>:<batch_id>:<index>."""
    query = update.callback_query
    data = query.data or ""
    parts = data.split(":")
    if len(parts) != 4 or parts[1] not in FEEDBACK_MARKERS:
        await _stale_answer(query)
        return
    kind = parts[1]
    batch_id = parts[2]
    try:
        idx = int(parts[3])
    except ValueError:
        await _stale_answer(query)
        return
    batches: dict = context.application.bot_data.get("batches", {})
    batch = batches.get(batch_id)
    logger.info(
        "callback received: data=%r user=%s known_batch=%s",
        data,
        query.from_user.id,
        batch is not None,
    )
    if batch and time.time() - batch.get("created", 0) > BATCH_TTL:
        batches.pop(batch_id, None)
        batch = None
    if not batch or not (0 <= idx < len(batch["keys"])):
        await _stale_answer(query)
        return
    fed: dict = batch.setdefault("fed", {})
    number = idx + 1
    if idx in fed:
        await query.answer(f"برای مورد {number} قبلاً بازخورد ثبت شده است.")
        return
    key = batch["keys"][idx]
    pool: ProxyPool = context.application.bot_data["pool"]
    if kind == "good":
        count = pool.report_good([key])
        toast = f"✅ ثبت شد: مورد {number} خوب بود و امتیاز مثبت گرفت."
        logger.info("reported good: %d proxies from batch %s (item %d)", count, batch_id, number)
    elif kind == "soft":
        count = pool.report_soft([key])
        toast = f"⚠️ ثبت شد: مورد {number} ۲۴ ساعت کنار گذاشته شد."
        logger.info("reported soft (connected, no messages): %d proxies from batch %s (item %d)", count, batch_id, number)
    else:
        count = pool.report_bad([key])
        toast = f"🚫 ثبت شد: مورد {number} ۶ ساعت کنار گذاشته شد."
        logger.info("reported bad: %d proxies from batch %s (item %d)", count, batch_id, number)
    fed[idx] = kind
    all_rated = len(fed) >= len(batch["keys"])
    if not all_rated:
        await query.answer(toast)
        try:
            await query.edit_message_reply_markup(reply_markup=batch_keyboard(batch, batch_id, with_feedback=True))
        except Exception:
            logger.info("could not update item feedback markup", exc_info=True)
        return
    # همهٔ موارد بازخورد گرفتند: پیام قبلی جمع می‌شود و ۵ پروکسی تازه در پیام جدید می‌آید.
    batches.pop(batch_id, None)
    await query.answer(toast + " همهٔ موارد ثبت شد؛ ۵ پروکسی تازه می‌فرستم.")
    try:
        await query.edit_message_reply_markup(reply_markup=_clean_keyboard(batch))
    except Exception:
        logger.info("could not update the finished batch markup", exc_info=True)
    try:
        await _send_proxies(context, query.message.chat_id, pool)
    except Exception:
        logger.exception("sending replacement proxies message failed")


async def on_retry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """«تست دوباره»: همان ۵ مورد زودتر از ایران و با هندشیک واقعی دوباره تست می‌شوند (پیام تازه‌ای فرستاده نمی‌شود)."""
    query = update.callback_query
    batch, batch_id = _pop_batch(query, context)
    if not batch:
        await _stale_answer(query)
        return
    pool: ProxyPool = context.application.bot_data["pool"]
    count = pool.request_recheck(batch["keys"])
    logger.info("requested recheck: %d proxies from batch %s", count, batch_id)
    await query.answer(
        "🔁 همین ۵ مورد دوباره در صف تست قرار گرفتند؛ حدود ۱ تا ۲ دقیقه بعد نتیجه‌اش را دوباره ببینید."
    )


async def on_onlyir(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """تغییر حالت «فقط میزبان ایران» ↔ «همه» و فرستادن ۵ مورد تازه با حالت جدید."""
    query = update.callback_query
    chat_id = query.message.chat_id
    logger.info("callback received: data=%r user=%s", query.data, query.from_user.id)
    new_state = not _hosted_pref(context, chat_id)
    _prefs(context)[chat_id] = new_state
    if len(_prefs(context)) > 5000:  # جلوگیری از رشد بی‌نهایت حافظه
        for old in list(_prefs(context))[:1000]:
            if old != chat_id:
                _prefs(context).pop(old, None)
    await query.answer(
        "🇮🇷 از این به بعد فقط پروکسی‌های میزبان ایران نمایش داده می‌شوند."
        if new_state
        else "🌍 از این به بعد همهٔ پروکسی‌ها نمایش داده می‌شوند."
    )
    pool: ProxyPool = context.application.bot_data["pool"]
    try:
        await _send_proxies(context, chat_id, pool)
    except Exception:
        logger.exception("sending proxies message after toggle failed")


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("unhandled error while handling update", exc_info=context.error)


async def _post_init(application: Application) -> None:
    pool: ProxyPool = application.bot_data["pool"]
    task = asyncio.create_task(verifier_loop(pool), name="proxy-verifier")
    application.bot_data["verifier_task"] = task
    logger.info("verifier task started")
    channel_task = asyncio.create_task(daily_channel_post_loop(application), name="channel-daily-post")
    application.bot_data["channel_task"] = channel_task


async def _post_shutdown(application: Application) -> None:
    """حلقه‌های پس‌زمینه (تست پروکسی و پست روزانهٔ کانال) را هنگام خاموش‌شدن سرور تمیز متوقف می‌کند."""
    for key in ("channel_task", "verifier_task"):
        task: asyncio.Task | None = application.bot_data.pop(key, None)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.warning("%s ended with an error during shutdown", key, exc_info=True)
            logger.info("%s stopped", key)
    pool: ProxyPool | None = application.bot_data.get("pool")
    if pool is not None:
        await pool.aclose()


def _log_path() -> str:
    """مسیر فایل لاگ: با متغیر محیطی LOG_FILE قابل تغییر است؛ پیش‌فرض: crash.log کنار bot.py."""
    return os.environ.get("LOG_FILE", "").strip() or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "crash.log"
    )


LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "crash.log")


def _setup_logging() -> None:
    """لاگ هم در خروجی استاندارد و هم در crash.log نوشته می‌شود تا خطاهای استارت قابل بررسی باشد."""
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    try:
        log_file = _log_path()
        directory = os.path.dirname(os.path.abspath(log_file))
        if directory:
            os.makedirs(directory, exist_ok=True)
        # چرخش لاگ: حداکثر ~۱ مگابایت برای هر فایل و ۲ نسخهٔ قبلی تا crash.log بی‌نهایت بزرگ نشود.
        handlers.append(
            logging.handlers.RotatingFileHandler(
                log_file, maxBytes=1_000_000, backupCount=2, encoding="utf-8"
            )
        )
    except OSError:
        pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )
    # این دو لاگر آدرس درخواست‌ها (که شامل توکن ربات است) را چاپ می‌کنند؛ خاموش می‌مانند.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _write_crash_log(text: str) -> None:
    try:
        with open(_log_path(), "a", encoding="utf-8") as handle:
            handle.write("\n===== CRASH =====\n" + text + "\n")
    except OSError:
        pass


def _load_dotenv() -> dict:
    """بارگذاری متغیرهای فایل .env کنار همین اسکریپت (اگر Botkeep آن‌ها را در محیط نگذاشته باشد).

    اطلاعاتی فقط دربارهٔ نام کلیدها و مسیر فایل برمی‌گرداند (نه مقدارها) تا در لاگ بررسی شود.
    """
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    info: dict = {"path": path, "exists": os.path.exists(path), "keys": []}
    try:
        with open(path, encoding="utf-8") as handle:
            content = handle.read()
        for raw in content.splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[len("export "):]
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if not key:
                continue
            info["keys"].append(f"{key}(len={len(value)})")
            if key not in os.environ:
                os.environ[key] = value
    except FileNotFoundError:
        info["error"] = "FileNotFoundError"
    except OSError as exc:
        info["error"] = type(exc).__name__
    return info


def main() -> None:
    dotenv_info = _load_dotenv()  # قبل از تنظیم لاگ تا LOG_FILE داخل .env هم اعمال شود
    _setup_logging()
    logger.info("python %s; dotenv info: %s", sys.version.split()[0], dotenv_info)
    token = os.environ.get("BOT_TOKEN", "").strip()
    logger.info("BOT_TOKEN present: %s", bool(token))
    if not token:
        sys.exit(
            "BOT_TOKEN is not set. Put the token from @BotFather in an environment variable "
            "named BOT_TOKEN (Botkeep Secret, .env file next to bot.py, or your host's env settings)."
        )

    application = (
        Application.builder()
        .token(token)
        .concurrent_updates(True)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )
    application.bot_data["pool"] = ProxyPool()
    application.bot_data["batches"] = {}
    application.bot_data["batch_seq"] = 0
    application.bot_data["prefs"] = {}
    application.bot_data["share_reminded"] = set()

    application.add_handler(CommandHandler("start", cmd_start))
    application.add_handler(CommandHandler("help", cmd_help))
    application.add_handler(CommandHandler("proxies", cmd_proxies))
    application.add_handler(CommandHandler("share", cmd_share))
    application.add_handler(CommandHandler("stats", cmd_stats))
    application.add_handler(CommandHandler("channelpost", cmd_channelpost))
    application.add_handler(InlineQueryHandler(on_inline))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    application.add_handler(CallbackQueryHandler(on_more, pattern="^more$"))
    application.add_handler(CallbackQueryHandler(on_item_feedback, pattern="^fb:"))
    application.add_handler(CallbackQueryHandler(on_bad, pattern="^bad:"))
    # این دو فقط برای پیام‌های نسخهٔ قبل هستند (دکمه‌های گروهی «این‌ها خوب بودند» / «وصل شد ولی پیام نیامد»).
    application.add_handler(CallbackQueryHandler(on_soft, pattern="^soft:"))
    application.add_handler(CallbackQueryHandler(on_good, pattern="^good:"))
    application.add_handler(CallbackQueryHandler(on_retry, pattern="^retry:"))
    application.add_handler(CallbackQueryHandler(on_onlyir, pattern="^onlyir$"))
    application.add_error_handler(on_error)

    logger.info("bot starting (long polling)")
    application.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException:
        _write_crash_log(traceback.format_exc())
        raise
