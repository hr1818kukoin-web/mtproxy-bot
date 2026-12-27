"""واکشی، اعتبارسنجی و رتبه‌بندی پروکسی‌های MTProxy برای تلگرام.

جریان کار:
1. لیست‌ها از منابع عمومی گرفته می‌شود؛ همهٔ این منابع پروکسی‌ها را با تست واقعی
   MTProto (نه فقط باز بودن پورت) تأیید کرده‌اند. لیست پروکسی‌های میزبانِ ایران هم
   از منبع جداگانه خوانده و علامت‌گذاری می‌شود.
2. یک حلقهٔ پس‌زمینه اتصال TCP هر پروکسی را از سرور بات می‌سنجد.
3. پروکسی‌های سالم از سرور بات با هندشیک واقعی MTProxy + MTProto (ارسال
   ``req_pq_multi`` و انتظار برای ``resPQ`` از تلگرام) آزمایش می‌شوند تا پروکسی‌هایی
   که «وصل می‌شوند ولی پیام رد و بدل نمی‌کنند» کنار گذاشته شوند.
4. سپس پروکسی‌های سالم، از نودهای ایرانیِ سرویس Globalping (شبکه‌های کاربران
   خانگی/ISP در تهران) تست می‌شوند: فقط پروکسی‌هایی که از ایران قابل اتصال‌اند در
   بات نمایش داده می‌شوند و تأخیر نمایش‌داده‌شده همان تأخیر از ایران است.
5. کاربر می‌تواند بازخورد بدهد: «هیچ‌کدام وصل نشد»، «وصل شد ولی پیام نیامد» یا
   «این‌ها خوب بودند»؛ بازخورد در رتبه‌بندی و حذف موقت پروکسی‌ها اعمال می‌شود.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qs

import httpx

import mtprobe

logger = logging.getLogger(__name__)

# (نام سازمان، آدرس) — این منابع پروکسی‌ها را با هندشیک واقعی MTProto تأیید می‌کنند.
SOURCES: list[tuple[str, str]] = [
    (
        "tgmtproxy",
        "https://raw.githubusercontent.com/tgmtproxy/telegram-mtproto-proxy-list/main/proxies.txt",
    ),
    (
        "dubblebyte",
        "https://raw.githubusercontent.com/dubblebyte/free-mtproto-proxies/main/all_proxies.txt",
    ),
    (
        "radikal",
        "https://raw.githubusercontent.com/0xRadikal/Free-Telegram-Proxy/main/top100.txt",
    ),
    (
        "solispirit",
        "https://raw.githubusercontent.com/SoliSpirit/mtproto/master/verified.txt",
    ),
    (
        "iwizard7",
        "https://iwizard7.github.io/MTProxy_list/stable.txt",
    ),
]

# پروکسی‌هایی که سرورشان داخل ایران است (تأییدشده توسط همان منبع radikal).
IRAN_HOSTED_SOURCES: list[tuple[str, str]] = [
    (
        "radikal",
        "https://raw.githubusercontent.com/0xRadikal/Free-Telegram-Proxy/main/countries/IR.txt",
    ),
]

SOURCES_TTL = 600  # ثانیه؛ هر ۱۰ دقیقه لیست منابع تازه می‌شود
RECHECK_AFTER = 900  # ثانیه؛ هر پروکسی هر ۱۵ دقیقه از سرور بات دوباره تست می‌شود
CONNECT_TIMEOUT = 2.5  # ثانیه
BATCH_SIZE = 60
CONCURRENCY = 16
SERVE_POOL = 30
KEEP_MAX = 80
BATCH_PAUSE = 15

# --- تست از ایران (Globalping؛ نودهای ایرانی) ---
GLOBALPING_URL = "https://api.globalping.io/v1"
IRAN_PROBES = 3  # تعداد نود ایرانی در هر اندازه‌گیری
IRAN_POOL = 40  # فقط این تعداد پروکسی برتر برای تست ایران انتخاب می‌شوند
IRAN_BATCH = 5  # تعداد پروکسی در هر دور تست ایران
IRAN_BATCH_INTERVAL = 240  # حداقل فاصله بین دو دور (سقف Globalping: ۲۵۰ اعتبار در ساعت)
IRAN_WARMUP_INTERVAL = 25  # فاصله بین دورها تا وقتی پروکسی تست‌نشده در استخر برتر باقی است
IRAN_SUBMIT_GAP = 0.8  # فاصله بین ثبت اندازه‌گیری‌ها
IRAN_RESULT_TIMEOUT = 28  # حداکثر انتظار برای نتیجه (ثانیه)
IRAN_RECHECK = 2700  # هر پروکسی هر ~۴۵ دقیقه از ایران دوباره تست می‌شود
IRAN_ACTIVE_TTL = 2700  # اگر تست ایران در این مدت نتیجه داده باشد، شرط «از ایران در دسترس» فعال است
IRAN_BACKOFF = 300  # اگر سرویس خطا داد، این مدت صبر می‌کنیم
IRAN_BACKOFF_LONG = 1200

BAD_TTL = 6 * 3600  # پروکسیِ گزارش‌شدهٔ «هیچ‌کدام وصل نشد»، ۶ ساعت کنار گذاشته می‌شود
SOFT_TTL = 24 * 3600  # «وصل شد ولی پیام نیامد»: ۲۴ ساعت کنار گذاشته می‌شود

# --- تست کامل MTProto (هندشیک واقعی از سرور بات) ---
MT_RECHECK = 1200  # هر پروکسی هر ۲۰ دقیقه دوباره با هندشیک واقعی تست می‌شود
MT_BATCH = 24  # تعداد پروکسی در هر دور تست MTProto
MT_CONCURRENCY = 12  # اتصال هم‌زمان
MT_TIMEOUT = 6.0  # مهلت هر تست (ثانیه)
MT_STRICT_MIN = 10  # اگر این تعداد پروکسی تست کامل را پاس کرده باشند، ناموفق‌ها حذف می‌شوند

# --- تست تازه هنگام نمایش (تا پروکسیِ مرده به کاربر نشان داده نشود) ---
FRESH_CACHE = 45  # ثانیه؛ اگر هندشیک واقعی این مورد کمتر از این مدت پیش موفق بوده، دوباره تست نمی‌شود
FRESH_TIMEOUT = 3.0  # مهلت هر هندشیک هنگام نمایش (ثانیه)
FRESH_EXTRA = 6  # چند کاندید اضافه در هر دور، برای جبران مواردی که همین حالا جواب نمی‌دهند
FRESH_CONCURRENCY = 12  # اتصال هم‌زمان
FRESH_RETRY = 120  # ثانیه؛ موردی که در تست تازه رد شد، بعد از این مدت زودتر از موعد عادی دوباره تست می‌شود


def _env_state_file() -> str:
    """مسیر فایل وضعیت از متغیر محیطی STATE_FILE؛ پیش‌فرض: verified.json کنار همین فایل.

    هنگام ساخت ProxyPool صدا زده می‌شود (نه فقط هنگام import) تا STATE_FILE
    نوشته‌شده در فایل .env هم که کمی بعد از import بارگذاری می‌شود اعمال شود.
    """
    return (
        os.path.expanduser(os.environ.get("STATE_FILE", "").strip())
        or os.path.join(os.path.dirname(os.path.abspath(__file__)), "verified.json")
    )


STATE_FILE = _env_state_file()

_LINK_RE = re.compile(r"(?:tg://proxy|https?://t\.me/proxy)\?([A-Za-z0-9_=&%.\-]+)")
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")
_HOST_RE = re.compile(r"^[A-Za-z0-9.\-_]+$")

Key = tuple[str, int, str]


@dataclass(frozen=True)
class Proxy:
    server: str
    port: int
    secret: str

    @property
    def link(self) -> str:
        return f"https://t.me/proxy?server={self.server}&port={self.port}&secret={self.secret}"

    @property
    def key(self) -> Key:
        return (self.server.lower(), self.port, self.secret.lower())

    @property
    def hostport(self) -> str:
        return f"{self.server}:{self.port}"

    @property
    def fake_tls(self) -> bool:
        """secret از نوع fake-TLS (dd) یا secure (ee) است؛ ترافیک شبیه TLS می‌شود."""
        return self.secret.lower()[:2] in ("dd", "ee")


@dataclass
class VerifiedProxy:
    proxy: Proxy
    trust: int  # تعداد منابع تأییدکننده
    latency_ms: float  # تأخیر اتصال TCP از سرور بات
    checked_at: float
    session_ok: bool = True  # آیا در همین اجرای بات از سرور بات تست شده است
    iran_hosted: bool = False  # سرور پروکسی داخل ایران است
    iran_ok_nodes: int = 0  # چند نود ایرانی به آن وصل شدند
    iran_nodes_total: int = 0  # چند نود ایرانی تست شدند
    iran_latency_ms: float | None = None  # بهترین تأخیر از نودهای ایرانی
    iran_checked_at: float = 0.0
    mt_ok: bool = False  # هندشیک واقعی MTProto (req_pq_multi → resPQ) موفق بود
    tg_latency_ms: float | None = None  # تأخیر هندشیک واقعی تا تلگرام
    mt_checked_at: float = 0.0
    user_good: int = 0  # تعداد گزارش‌های «این‌ها خوب بودند»
    user_bad: int = 0  # تعداد گزارش‌های منفی کاربر


@dataclass
class IranResult:
    ok_nodes: int
    total_nodes: int
    latency_ms: float | None


def parse_links(text: str) -> list[Proxy]:
    """استخراج پروکسی‌های معتبر از متن (لینک‌های tg://proxy یا t.me/proxy)."""
    found: dict[Key, Proxy] = {}
    for match in _LINK_RE.finditer(text):
        query = parse_qs(match.group(1))
        server = (query.get("server") or [""])[0].strip()
        port_raw = (query.get("port") or [""])[0].strip()
        secret = (query.get("secret") or [""])[0].strip()
        if not server or not _HOST_RE.match(server):
            continue
        if not port_raw.isdigit() or not (0 < int(port_raw) < 65536):
            continue
        if len(secret) < 32 or not _HEX_RE.match(secret):
            continue
        proxy = Proxy(server=server, port=int(port_raw), secret=secret)
        found.setdefault(proxy.key, proxy)
    return list(found.values())


async def _fetch_source(
    client: httpx.AsyncClient, org: str, url: str, *, quiet: bool = False
) -> tuple[str, list[Proxy]]:
    try:
        response = await client.get(url)
        response.raise_for_status()
        return org, parse_links(response.text)
    except Exception:
        if quiet:
            logger.info("optional source unavailable: %s", url)
        else:
            logger.warning("failed to fetch source %s", url, exc_info=True)
        return org, []


async def _fetch_catalog() -> tuple[dict[Key, tuple[Proxy, frozenset[str]]], set[Key]]:
    """همهٔ منابع را می‌خواند؛ برای هر پروکسی سازمان‌های تأییدکننده و پرچم میزبان‌ایران را برمی‌گرداند."""
    headers = {"User-Agent": "mtproxy-bot/3.0 (+telegram)"}
    async with httpx.AsyncClient(timeout=25, follow_redirects=True, headers=headers) as client:
        results = await asyncio.gather(
            *(_fetch_source(client, org, url) for org, url in SOURCES),
            *(_fetch_source(client, org, url, quiet=True) for org, url in IRAN_HOSTED_SOURCES),
        )
    main_results = results[: len(SOURCES)]
    iran_results = results[len(SOURCES) :]

    catalog: dict[Key, tuple[Proxy, set[str]]] = {}
    for org, proxies in main_results:
        logger.info("source %s: %d proxies", org, len(proxies))
        for proxy in proxies:
            if proxy.key in catalog:
                catalog[proxy.key][1].add(org)
            else:
                catalog[proxy.key] = (proxy, {org})

    iran_keys: set[Key] = set()
    for org, proxies in iran_results:
        logger.info("iran-hosted source: %d proxies", len(proxies))
        for proxy in proxies:
            iran_keys.add(proxy.key)
            if proxy.key in catalog:
                catalog[proxy.key][1].add(org)
            else:
                catalog[proxy.key] = (proxy, {org})

    return {key: (proxy, frozenset(orgs)) for key, (proxy, orgs) in catalog.items()}, iran_keys


async def measure_latency(proxy: Proxy, timeout: float = CONNECT_TIMEOUT) -> float | None:
    """زمان برقراری اتصال TCP از سرور بات را بر حسب میلی‌ثانیه برمی‌گرداند (None = در دسترس نیست)."""
    start = time.perf_counter()
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(proxy.server, proxy.port), timeout
        )
    except Exception:
        return None
    elapsed_ms = (time.perf_counter() - start) * 1000
    writer.close()
    try:
        await writer.wait_closed()
    except Exception:
        pass
    return elapsed_ms


class IranCheckError(Exception):
    pass


class IranChecker:
    """تست اتصال TCP پروکسی‌ها از نودهای ایرانیِ سرویس Globalping.

    برای هر پروکسی یک اندازه‌گیری HTTP روی همان پورت انجام می‌شود؛ چون MTProxy به
    درخواست HTTP پاسخ نمی‌دهد، معیار دسترسی همان «تکمیل‌شدن هندشیک TCP» است
    (timings.tcp مقدار دارد) و همان مقدار به‌عنوان تأخیر از ایران گزارش می‌شود.
    نودها با برچسب eyeball-network انتخاب می‌شوند تا به شبکهٔ کاربران خانگی/ISP
    نزدیک‌تر باشند.
    """

    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None
        self.rate_remaining: int | None = None  # اعتبار باقی‌ماندهٔ ساعتی Globalping
        self.rate_reset: int | None = None  # ثانیه تا ریست شدن سقف

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=25,
                follow_redirects=True,
                headers={
                    "User-Agent": "mtproxy-bot/3.0 (+telegram)",
                    "Accept": "application/json",
                },
            )
        return self._client

    def _note_rate(self, response: httpx.Response) -> None:
        remaining = response.headers.get("x-ratelimit-remaining")
        reset = response.headers.get("x-ratelimit-reset")
        try:
            if remaining is not None:
                self.rate_remaining = int(remaining)
            if reset is not None:
                self.rate_reset = int(reset)
        except ValueError:
            pass

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    async def _create(
        self, client: httpx.AsyncClient, host: str, port: int
    ) -> dict[str, object] | None:
        """یک اندازه‌گیری می‌سازد؛ اگر هدف نامعتبر باشد None برمی‌گرداند."""
        payload = {
            "type": "http",
            "target": host,
            "locations": [{"country": "IR", "tags": ["eyeball-network"], "limit": IRAN_PROBES}],
            "measurementOptions": {
                "protocol": "HTTP",
                "port": port,
                "request": {"method": "GET", "path": "/"},
            },
        }
        response = await client.post(f"{GLOBALPING_URL}/measurements", json=payload)
        self._note_rate(response)
        if response.status_code == 429:
            raise IranCheckError("globalping rate limited (HTTP 429)")
        if response.status_code in (400, 422):
            logger.info(
                "iran check: target rejected %s:%s: %s", host, port, response.text[:120]
            )
            return None
        if response.status_code not in (200, 202):
            raise IranCheckError(
                f"globalping HTTP {response.status_code}: {response.text[:120]!r}"
            )
        data = response.json()
        request_id = data.get("id")
        if not request_id:
            raise IranCheckError(f"globalping returned no id: {str(data)[:120]}")
        return {"id": str(request_id), "probes": int(data.get("probesCount") or 0)}

    async def _result(self, client: httpx.AsyncClient, request_id: str) -> dict:
        response = await client.get(f"{GLOBALPING_URL}/measurements/{request_id}")
        if response.status_code == 429:
            raise IranCheckError("globalping rate limited (HTTP 429)")
        response.raise_for_status()
        data = response.json()
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _parse(data: dict) -> IranResult:
        rows = data.get("results") or []
        ok = 0
        best: float | None = None
        for row in rows:
            result = (row or {}).get("result") or {}
            tcp = (result.get("timings") or {}).get("tcp")
            if isinstance(tcp, (int, float)):
                ok += 1
                best = float(tcp) if best is None else min(best, float(tcp))
        return IranResult(ok_nodes=ok, total_nodes=len(rows), latency_ms=best)

    async def check_many(self, targets: list[str]) -> dict[str, IranResult]:
        """چند هدف host:port را از چند نود ایرانی تست می‌کند و نتیجهٔ هر کدام را برمی‌گرداند."""
        client = await self._get_client()
        tickets: dict[str, dict[str, object]] = {}
        results: dict[str, IranResult] = {}
        for target in targets:
            host, sep, port_raw = target.rpartition(":")
            if not sep or not port_raw.isdigit():
                continue
            try:
                ticket = await self._create(client, host, int(port_raw))
            except IranCheckError:
                raise
            except httpx.HTTPError as exc:
                logger.info(
                    "iran check: could not submit %s: %s", target, type(exc).__name__
                )
                continue
            if ticket is not None:
                tickets[target] = ticket
            await asyncio.sleep(IRAN_SUBMIT_GAP)
        if not tickets:
            raise IranCheckError("globalping: no measurement could be submitted")

        pending = dict(tickets)
        deadline = time.time() + IRAN_RESULT_TIMEOUT
        while pending and time.time() < deadline:
            await asyncio.sleep(1.5)
            for target in list(pending):
                try:
                    data = await self._result(client, str(pending[target]["id"]))
                except IranCheckError:
                    raise
                except Exception:
                    continue
                if data.get("status") != "finished":
                    continue
                parsed = self._parse(data)
                if parsed.total_nodes == 0:
                    continue
                results[target] = parsed
                pending.pop(target)
        for target, ticket in pending.items():
            results[target] = IranResult(
                ok_nodes=0, total_nodes=int(ticket.get("probes") or 0), latency_ms=None
            )
        return results


class ProxyPool:
    """مخزن پروکسی‌ها: منابع، تست دوره‌ای، رتبه‌بندی و انتخاب برای نمایش."""

    def __init__(self, state_file: str | None = None) -> None:
        self._state_file = state_file or _env_state_file()
        self._lock = asyncio.Lock()
        self._catalog: dict[Key, tuple[Proxy, int]] = {}
        self._iran_hosted_keys: set[Key] = set()
        self._sources_updated_at = 0.0
        self._verified: dict[Key, VerifiedProxy] = {}
        self._last_checked: dict[Key, float] = {}
        self._bad_until: dict[Key, float] = {}
        self._rotation: list[VerifiedProxy] = []
        self._rotation_pos = 0
        self._strict_ok = False  # آخرین نتیجهٔ _compute_strict (در هر بازسازی چرخش تازه می‌شود)
        self._first_batch = asyncio.Event()
        self._checker = IranChecker()
        self._last_iran_success = 0.0
        self._iran_failures = 0
        self._iran_backoff_until = 0.0
        self._iran_next_at = 0.0
        self._load_state()

    async def aclose(self) -> None:
        # قبل از خاموش‌شدن، آخرین وضعیت ذخیره می‌شود تا هنگام مهاجرت به سرور دیگر از دست نرود.
        try:
            self._save_state()
        except Exception:
            logger.warning("could not save state during shutdown", exc_info=True)
        await self._checker.close()

    # ---------- وضعیت ----------

    @property
    def catalog_size(self) -> int:
        return len(self._catalog)

    @property
    def sources_updated_at(self) -> float:
        return self._sources_updated_at

    @property
    def iran_active(self) -> bool:
        """آیا تست از ایران همین اواخر نتیجه داده و شرط «در دسترس از ایران» اعمال می‌شود؟"""
        return self._last_iran_success > 0 and (time.time() - self._last_iran_success) < IRAN_ACTIVE_TTL

    @property
    def last_iran_success(self) -> float:
        return self._last_iran_success

    def verified_count(self) -> int:
        return sum(
            1
            for item in self._verified.values()
            if item.session_ok and self._bad_until.get(item.proxy.key, 0) <= time.time()
        )

    def iran_verified_count(self) -> int:
        return sum(
            1
            for item in self._verified.values()
            if item.session_ok
            and item.iran_checked_at > 0
            and item.iran_ok_nodes > 0
            and self._bad_until.get(item.proxy.key, 0) <= time.time()
        )

    def mt_verified_count(self) -> int:
        """پروکسی‌هایی که هندشیک واقعی MTProto آن‌ها (از سرور بات) اخیراً موفق بوده است."""
        now = time.time()
        return sum(
            1
            for key, item in self._verified.items()
            if item.session_ok
            and item.mt_ok
            and item.mt_checked_at > 0
            and now - item.mt_checked_at < MT_RECHECK * 3
            and self._bad_until.get(key, 0) <= now
        )

    def best_latency(self) -> float | None:
        items = [
            item.latency_ms
            for item in self._verified.values()
            if item.session_ok and self._bad_until.get(item.proxy.key, 0) <= time.time()
        ]
        return min(items) if items else None

    def best_iran_latency(self) -> float | None:
        items = [
            item.iran_latency_ms
            for item in self._verified.values()
            if item.session_ok and item.iran_ok_nodes > 0 and item.iran_latency_ms is not None
        ]
        return min(items) if items else None

    # ---------- منابع ----------

    async def refresh_sources(self, force: bool = False) -> None:
        if (
            not force
            and self._catalog
            and time.time() - self._sources_updated_at < SOURCES_TTL
        ):
            return
        catalog, iran_keys = await _fetch_catalog()
        if not catalog:
            logger.warning("all sources failed; keeping previous catalog (%d proxies)", len(self._catalog))
            return
        async with self._lock:
            self._catalog = {key: (proxy, len(orgs)) for key, (proxy, orgs) in catalog.items()}
            self._iran_hosted_keys = iran_keys
            self._sources_updated_at = time.time()
            # پروکسی‌هایی که دیگر در هیچ منبعی نیستند از لیست تأییدشده‌ها حذف می‌شوند.
            for key in list(self._verified):
                if key in self._catalog:
                    self._verified[key].trust = self._catalog[key][1]
                    self._verified[key].iran_hosted = key in self._iran_hosted_keys
                else:
                    self._verified.pop(key, None)
            self._rebuild_rotation()
        logger.info(
            "catalog refreshed: %d proxies (%d iran-hosted flagged)",
            len(self._catalog),
            len(iran_keys),
        )

    def _next_batch(self, limit: int | None = None) -> list[tuple[Proxy, int]]:
        limit = limit or BATCH_SIZE
        now = time.time()
        stale: list[tuple[int, int, Proxy]] = []
        for key, (proxy, trust) in self._catalog.items():
            last = self._last_checked.get(key)
            if last is None:
                stale.append((0 if key in self._verified else 1, -trust, proxy))
            elif now - last >= RECHECK_AFTER:
                stale.append((2, -trust, proxy))
        stale.sort(key=lambda item: (item[0], item[1]))
        return [(proxy, -neg_trust) for _, neg_trust, proxy in stale[:limit]]

    async def run_batch(self) -> int:
        """یک دور تست اتصال از سرور بات اجرا می‌کند و تعداد پروکسی‌های تست‌شده را برمی‌گرداند."""
        batch = self._next_batch()
        if not batch:
            return 0
        semaphore = asyncio.Semaphore(CONCURRENCY)

        async def worker(proxy: Proxy) -> float | None:
            async with semaphore:
                return await measure_latency(proxy)

        latencies = await asyncio.gather(*(worker(proxy) for proxy, _ in batch))
        now = time.time()
        async with self._lock:
            for (proxy, trust), latency in zip(batch, latencies):
                self._last_checked[proxy.key] = now
                previous = self._verified.get(proxy.key)
                if latency is None:
                    self._verified.pop(proxy.key, None)
                    continue
                item = VerifiedProxy(
                    proxy=proxy,
                    trust=trust,
                    latency_ms=latency,
                    checked_at=now,
                    session_ok=True,
                    iran_hosted=proxy.key in self._iran_hosted_keys,
                )
                if previous is not None:
                    # نتیجهٔ تست ایران، تست MTProto و بازخورد کاربر را نگه می‌داریم.
                    item.iran_ok_nodes = previous.iran_ok_nodes
                    item.iran_nodes_total = previous.iran_nodes_total
                    item.iran_latency_ms = previous.iran_latency_ms
                    item.iran_checked_at = previous.iran_checked_at
                    item.mt_ok = previous.mt_ok
                    item.tg_latency_ms = previous.tg_latency_ms
                    item.mt_checked_at = previous.mt_checked_at
                    item.user_good = previous.user_good
                    item.user_bad = previous.user_bad
                self._verified[proxy.key] = item
            self._trim()
            self._rebuild_rotation()
            self._save_state()
            self._first_batch.set()
            ok_count = sum(1 for latency in latencies if latency is not None)
            best = self.best_latency()
            logger.info(
                "batch: tested=%d ok=%d alive=%d best_ms=%s",
                len(batch),
                ok_count,
                self.verified_count(),
                f"{best:.0f}" if best is not None else "-",
            )
        return len(batch)

    # ---------- تست کامل MTProto (از سرور بات) ----------

    def _mt_candidates(self, limit: int) -> list[VerifiedProxy]:
        now = time.time()
        out = [
            item
            for key, item in self._verified.items()
            if item.session_ok
            and self._bad_until.get(key, 0) <= now
            and (item.mt_checked_at == 0 or now - item.mt_checked_at >= MT_RECHECK)
        ]
        # تست‌نشده‌ها اول، بعد قدیمی‌ترین؛ در هر حالت اولویت با میزبان ایران و منابع بیشتر.
        out.sort(key=lambda item: (item.mt_checked_at, 0 if item.iran_hosted else 1, -item.trust, item.latency_ms))
        return out[:limit]

    async def run_mt_checks(self) -> int:
        """هندشیک واقعی MTProxy + MTProto را برای دسته‌ای از پروکسی‌ها آزمایش می‌کند."""
        candidates = self._mt_candidates(MT_BATCH)
        if not candidates:
            return 0
        semaphore = asyncio.Semaphore(MT_CONCURRENCY)

        async def worker(item: VerifiedProxy) -> float | None:
            async with semaphore:
                return await mtprobe.probe(
                    item.proxy.server, item.proxy.port, item.proxy.secret, timeout=MT_TIMEOUT
                )

        results = await asyncio.gather(*(worker(item) for item in candidates))
        now = time.time()
        async with self._lock:
            ok = 0
            for item, latency in zip(candidates, results):
                current = self._verified.get(item.proxy.key)
                if current is None:
                    continue
                current.mt_checked_at = now
                current.mt_ok = latency is not None
                current.tg_latency_ms = latency
                if latency is not None:
                    ok += 1
            self._rebuild_rotation()
            self._save_state()
            best = min(
                (c.tg_latency_ms for c in self._verified.values() if c.mt_ok and c.tg_latency_ms is not None),
                default=None,
            )
            logger.info(
                "mtproto check: tested=%d ok=%d full_alive=%d best_tg_ms=%s",
                len(candidates),
                ok,
                self.mt_verified_count(),
                f"{best:.0f}" if best is not None else "-",
            )
        return len(candidates)

    # ---------- تست از ایران ----------

    def _iran_candidates(self, limit: int) -> list[VerifiedProxy]:
        """از میان IRAN_POOL پروکسی برتر، قدیمی‌ترین تست‌های ایران (یا تست‌نشده‌ها) را برمی‌دارد."""
        now = time.time()
        pool: list[VerifiedProxy] = []
        for key, item in self._verified.items():
            if not item.session_ok or self._bad_until.get(key, 0) > now:
                continue
            pool.append(item)
        pool.sort(key=lambda item: (0 if item.iran_hosted else 1, -item.trust, item.latency_ms))
        stale = [
            item
            for item in pool[:IRAN_POOL]
            if not item.iran_checked_at or now - item.iran_checked_at >= IRAN_RECHECK
        ]
        # تست‌نشده‌ها (iran_checked_at == 0) اول، بعد قدیمی‌ترین تست‌ها.
        stale.sort(key=lambda item: item.iran_checked_at)
        return stale[:limit]

    async def run_iran_checks(self) -> int:
        """دسته‌ای از پروکسی‌ها را از نودهای ایرانی تست می‌کند؛ تعداد تست‌شده‌ها را برمی‌گرداند."""
        now = time.time()
        if now < self._iran_backoff_until or now < self._iran_next_at:
            return 0
        candidates = self._iran_candidates(IRAN_BATCH)
        if not candidates:
            return 0
        # ممکن است چند پروکسی یک host:port مشترک داشته باشند؛ هدف یکتا می‌فرستیم.
        targets: dict[str, list[Key]] = {}
        for item in candidates:
            targets.setdefault(item.proxy.hostport, []).append(item.proxy.key)
        try:
            results = await self._checker.check_many(list(targets))
            if not any(res.total_nodes > 0 for res in results.values()):
                raise IranCheckError("globalping returned no probe results")
        except Exception as exc:
            self._iran_failures += 1
            backoff = IRAN_BACKOFF if self._iran_failures < 4 else IRAN_BACKOFF_LONG
            self._iran_backoff_until = time.time() + backoff
            logger.warning(
                "iran check failed (%d in a row): %s: %s; next try in %ds",
                self._iran_failures,
                type(exc).__name__,
                str(exc)[:160],
                backoff,
            )
            return 0
        self._iran_failures = 0
        now = time.time()
        # فاز گرم‌کردن: تا وقتی پروکسی تست‌نشده در استخر برتر هست سریع‌تر پیش می‌رویم تا لیست زود پر شود.
        upcoming = self._iran_candidates(1)
        fast = bool(upcoming) and upcoming[0].iran_checked_at == 0
        delay = IRAN_WARMUP_INTERVAL if fast else IRAN_BATCH_INTERVAL
        remaining = self._checker.rate_remaining
        if remaining is not None and remaining < 2 * IRAN_BATCH * IRAN_PROBES:
            # اعتبار ساعتی Globalping در حال تمام‌شدن است؛ تا ریست شدن صبر می‌کنیم.
            delay = max(delay, int(self._checker.rate_reset or 0) + 10)
        self._iran_next_at = now + delay
        tested = 0
        ok = 0
        async with self._lock:
            for target, keys in targets.items():
                res = results.get(target)
                if res is None:
                    continue
                for key in keys:
                    item = self._verified.get(key)
                    if item is None:
                        continue
                    item.iran_ok_nodes = res.ok_nodes
                    item.iran_nodes_total = res.total_nodes
                    item.iran_latency_ms = res.latency_ms
                    item.iran_checked_at = now
                    tested += 1
                    if res.ok_nodes > 0:
                        ok += 1
            self._last_iran_success = now
            self._rebuild_rotation()
            self._save_state()
        best_ir = self.best_iran_latency()
        logger.info(
            "iran check: tested=%d ok=%d iran_alive=%d best_iran_ms=%s",
            tested,
            ok,
            self.iran_verified_count(),
            f"{best_ir:.0f}" if best_ir is not None else "-",
        )
        return tested

    # ---------- گزارش کاربر ----------

    def _mark_bad(self, keys: list[Key], ttl: float) -> int:
        until = time.time() + ttl
        count = 0
        for key in keys:
            key = tuple(key)  # type: ignore[assignment]
            self._bad_until[key] = until
            item = self._verified.get(key)
            if item is not None:
                item.user_bad += 1
                # بعد از پایان دورهٔ کنارگذاری باید دوباره از ایران و با هندشیک واقعی تأیید شود.
                item.iran_checked_at = 0.0
                item.mt_checked_at = 0.0
                item.mt_ok = False
                count += 1
        self._rebuild_rotation()
        self._save_state()
        return count

    def report_bad(self, keys: list[Key]) -> int:
        """«هیچ‌کدام وصل نشد»: پروکسی‌ها ۶ ساعت کنار گذاشته می‌شوند."""
        count = self._mark_bad(keys, BAD_TTL)
        logger.info("user reported %d proxies as not connecting", count)
        return count

    def report_soft(self, keys: list[Key]) -> int:
        """«وصل شد ولی پیام نیامد»: پروکسی‌ها ۲۴ ساعت کنار گذاشته می‌شوند."""
        count = self._mark_bad(keys, SOFT_TTL)
        logger.info("user reported %d proxies as connected-but-no-messages", count)
        return count

    def report_good(self, keys: list[Key]) -> int:
        """«این‌ها خوب بودند»: پروکسی‌ها امتیاز مثبت می‌گیرند و از حالت کنارگذاشته خارج می‌شوند."""
        count = 0
        for key in keys:
            key = tuple(key)  # type: ignore[assignment]
            self._bad_until.pop(key, None)
            item = self._verified.get(key)
            if item is not None:
                item.user_good += 1
                count += 1
        self._rebuild_rotation()
        self._save_state()
        logger.info("user reported %d proxies as working well", count)
        return count

    def request_recheck(self, keys: list[Key]) -> int:
        """تست‌های ایران و MTProto این پروکسی‌ها را باطل می‌کند تا زودتر دوباره تست شوند."""
        count = 0
        for key in keys:
            key = tuple(key)  # type: ignore[assignment]
            item = self._verified.get(key)
            if item is not None:
                item.iran_checked_at = 0.0
                item.mt_checked_at = 0.0
                count += 1
            self._bad_until.pop(key, None)
        # دور بعدی تست ایران بدون انتظار و بدون عقب‌نشینی اجرا شود.
        self._iran_next_at = 0.0
        self._iran_backoff_until = 0.0
        self._rebuild_rotation()
        self._save_state()
        logger.info("user requested recheck for %d proxies", count)
        return count

    # ---------- رتبه‌بندی و چرخش ----------

    def _bad(self, key: Key) -> bool:
        return self._bad_until.get(key, 0) > time.time()

    def _compute_strict(self) -> bool:
        """اگر تست کامل MTProto برای به‌اندازهٔ کافی پروکسی موفق بوده، ناموفق‌ها حذف می‌شوند."""
        now = time.time()
        good = 0
        for key, item in self._verified.items():
            if (
                item.session_ok
                and item.mt_ok
                and self._bad_until.get(key, 0) <= now
                and (not self.iran_active or item.iran_ok_nodes > 0)
            ):
                good += 1
                if good >= MT_STRICT_MIN:
                    return True
        return False

    def _eligible(self, item: VerifiedProxy, strict_mt: bool = True) -> bool:
        if not item.session_ok or self._bad(item.proxy.key):
            return False
        if self.iran_active and item.iran_ok_nodes <= 0:
            return False
        # پروکسی‌ای که هندشیک واقعی‌اش ناموفق بوده هرگز بالاتر از پروکسی تأییدشده نمایش داده نمی‌شود.
        if strict_mt and item.mt_checked_at > 0 and not item.mt_ok and (self._strict_ok or self.iran_active):
            return False
        return True

    def _rank_key(self, item: VerifiedProxy) -> tuple:
        tg = item.tg_latency_ms if item.tg_latency_ms is not None else 9999.0
        fake_tls = 0 if item.proxy.fake_tls else 1
        # امتیاز کاربران: هر گزارش «خوب بود» یک امتیاز مثبت و هر گزارش منفی یک امتیاز منفی است.
        feedback = item.user_bad - item.user_good
        if self.iran_active:
            return (
                feedback,
                0 if item.mt_ok else 1,
                -item.iran_ok_nodes,
                item.iran_latency_ms if item.iran_latency_ms is not None else 9999.0,
                tg,
                fake_tls,
                0 if item.iran_hosted else 1,
                -item.trust,
                item.latency_ms,
            )
        return (
            feedback,
            0 if item.mt_ok else 1,
            tg,
            fake_tls,
            0 if item.iran_hosted else 1,
            -item.trust,
            item.latency_ms,
        )

    def _trim(self) -> None:
        # پروکسی‌های گزارش‌شده و بی‌کیفیت‌تر حذف می‌شوند.
        if len(self._verified) <= KEEP_MAX:
            return
        ranked = sorted(self._verified.values(), key=lambda item: (self._bad(item.proxy.key), self._rank_key(item)))
        self._verified = {item.proxy.key: item for item in ranked[:KEEP_MAX]}

    def _rebuild_rotation(self) -> None:
        """لیست چرخشی از بهترین‌ها؛ ترتیب قبلی حفظ می‌شود تا «۵ پروکسی دیگر» تکراری ندهد."""
        self._strict_ok = self._compute_strict()
        ranked = sorted(
            (item for item in self._verified.values() if self._eligible(item)),
            key=self._rank_key,
        )[:SERVE_POOL]
        if not ranked:
            # اگر همهٔ مواردِ ایران‌تأییدشده در تست هندشیک واقعی رد شده‌اند، حداقل یک لیست جایگزین
            # (از میان همان‌ها) نگه می‌داریم تا کاربر پیام خالی نبیند؛ تست تازه هنگام نمایش سالم‌ها را جدا می‌کند.
            ranked = sorted(
                (item for item in self._verified.values() if self._eligible(item, strict_mt=False)),
                key=self._rank_key,
            )[:SERVE_POOL]
        if not ranked:
            self._rotation = []
            self._rotation_pos = 0
            return
        fresh_by_key = {item.proxy.key: item for item in ranked}
        kept: list[VerifiedProxy] = []
        for old in self._rotation:
            item = fresh_by_key.get(old.proxy.key)
            if item is not None:
                kept.append(item)
                fresh_by_key.pop(old.proxy.key, None)
        added = sorted(fresh_by_key.values(), key=self._rank_key)
        self._rotation = kept + added
        if self._rotation_pos > len(self._rotation):
            self._rotation_pos = 0

    # ---------- انتخاب برای نمایش ----------

    def _next_rotation_items(
        self, count: int, hosted_only: bool, skip: set[Key]
    ) -> list[VerifiedProxy]:
        """موارد بعدی لیست چرخشی را برمی‌گرداند و نوبت چرخش را جلو می‌برد."""
        result: list[VerifiedProxy] = []
        attempts = 0
        limit = min(count, len(self._rotation))
        while len(result) < limit and attempts < len(self._rotation) * 2:
            attempts += 1
            if self._rotation_pos >= len(self._rotation):
                self._rotation_pos = 0
            item = self._rotation[self._rotation_pos]
            self._rotation_pos += 1
            key = item.proxy.key
            if key in skip:
                continue
            current = self._verified.get(key)
            if current is None or not self._eligible(current, strict_mt=False):
                continue
            if hosted_only and not current.iran_hosted:
                continue
            skip.add(key)
            result.append(current)
        return result

    def pick(self, count: int = 5, hosted_only: bool = False) -> list[VerifiedProxy]:
        """بهترین پروکسی‌های تأییدشده را به‌صورت چرخشی برمی‌گرداند."""
        if count <= 0:
            return []
        if not self._rotation:
            self._rebuild_rotation()
        if not self._rotation:
            return []
        return self._next_rotation_items(count, hosted_only, set())

    def top(self, count: int = 5, hosted_only: bool = False) -> list[VerifiedProxy]:
        """بهترین پروکسی‌های فعلی بدون دست‌زدن به نوبت چرخش (برای حالت inline).

        برخلاف ``pick``، این متد ``_rotation_pos`` را جلو نمی‌برد تا نتایج inline
        با پیام‌های عادی «۵ پروکسی دیگر» تداخلی نداشته باشند.
        """
        if count <= 0:
            return []
        if not self._rotation:
            self._rebuild_rotation()
        base = [
            item
            for item in self._verified.values()
            if self._eligible(item, strict_mt=False) and (not hosted_only or item.iran_hosted)
        ]
        strict = [item for item in base if self._eligible(item)]
        candidates = strict or base
        candidates.sort(key=self._rank_key)
        return candidates[:count]

    # ---------- تأیید تازه هنگام نمایش ----------

    async def _fresh_probe(self, candidates: list[VerifiedProxy]) -> set[Key]:
        """هندشیک واقعی MTProto را همین حالا برای کاندیدها انجام می‌دهد؛ کلیدهای موفق را برمی‌گرداند.

        نتیجهٔ هر مورد در استخر ثبت می‌شود: موفق‌ها با تأخیر تازه، و ناموفق‌ها با
        ``mt_ok=False`` تا از لیست نمایش کنار بروند و زودتر (بعد از ``FRESH_RETRY`` ثانیه)
        دوباره در چرخهٔ تست MTProto آزمایش شوند.
        """
        now = time.time()
        to_probe = [item for item in candidates if now - item.mt_checked_at >= FRESH_CACHE]
        if to_probe:
            semaphore = asyncio.Semaphore(FRESH_CONCURRENCY)

            async def worker(item: VerifiedProxy) -> tuple[Key, float | None]:
                async with semaphore:
                    latency = await mtprobe.probe(
                        item.proxy.server, item.proxy.port, item.proxy.secret, timeout=FRESH_TIMEOUT
                    )
                return item.proxy.key, latency

            results = await asyncio.gather(*(worker(item) for item in to_probe))
            checked = time.time()
            async with self._lock:
                ok = 0
                for key, latency in results:
                    current = self._verified.get(key)
                    if current is None:
                        continue
                    current.mt_ok = latency is not None
                    current.tg_latency_ms = latency
                    if latency is not None:
                        current.mt_checked_at = checked
                        ok += 1
                    else:
                        # ناموفق‌ها به‌جای ۲۰ دقیقه، حدود ۲ دقیقهٔ بعد دوباره تست می‌شوند.
                        current.mt_checked_at = checked - MT_RECHECK + FRESH_RETRY
                self._rebuild_rotation()
                self._save_state()
            logger.info("fresh mtproto check: tested=%d ok=%d", len(to_probe), ok)
        oldest_ok = time.time() - MT_RECHECK * 3
        alive: set[Key] = set()
        for item in candidates:
            current = self._verified.get(item.proxy.key)
            if current is not None and current.mt_ok and current.mt_checked_at >= oldest_ok:
                alive.add(item.proxy.key)
        return alive

    async def pick_fresh(self, count: int = 5, hosted_only: bool = False) -> list[VerifiedProxy]:
        """مثل ``pick``، اما هر مورد پیش از نمایش با هندشیک واقعی MTProto همین لحظه تأیید می‌شود.

        اگر بعضی از کاندیدها همین حالا جواب ندهند، به‌جای آن‌ها کاندیدهای بعدی آزمایش و
        جایگزین می‌شوند تا پیام کاربر تا حد ممکن فقط پروکسی‌های سالمِ همین لحظه را داشته باشد.
        """
        if count <= 0:
            return []
        if not self._rotation:
            self._rebuild_rotation()
        if not self._rotation:
            return []
        result: list[VerifiedProxy] = []
        skip: set[Key] = set()
        for _ in range(4):
            need = count - len(result)
            if need <= 0:
                break
            batch = self._next_rotation_items(need + FRESH_EXTRA, hosted_only, skip)
            if not batch:
                break
            alive = await self._fresh_probe(batch)
            for item in batch:
                if item.proxy.key in alive:
                    current = self._verified.get(item.proxy.key, item)
                    result.append(current)
                    if len(result) >= count:
                        break
        return result[:count]

    async def top_fresh(self, count: int = 5, hosted_only: bool = False) -> list[VerifiedProxy]:
        """مثل ``top``، اما هندشیک واقعی MTProto همین حالا برای کاندیدها انجام می‌شود.

        برای پست‌های کانال و حالت inline استفاده می‌شود تا پروکسی مرده در پست نیاید.
        """
        if count <= 0:
            return []
        if not self._rotation:
            self._rebuild_rotation()
        result: list[VerifiedProxy] = []
        skip: set[Key] = set()
        for _ in range(3):
            need = count - len(result)
            if need <= 0:
                break
            batch = [item for item in self.top(count=need + FRESH_EXTRA, hosted_only=hosted_only) if item.proxy.key not in skip]
            if not batch:
                break
            skip.update(item.proxy.key for item in batch)
            alive = await self._fresh_probe(batch)
            for item in batch:
                if item.proxy.key in alive:
                    current = self._verified.get(item.proxy.key, item)
                    result.append(current)
                    if len(result) >= count:
                        break
        return result[:count]

    async def wait_ready(self, timeout: float = 8.0) -> None:
        """منتظر می‌ماند تا اولین دور تست کامل شود (حداکثر تا timeout)."""
        if self._rotation:
            return
        try:
            await asyncio.wait_for(self._first_batch.wait(), timeout)
        except asyncio.TimeoutError:
            pass

    # ---------- ذخیره/بازیابی وضعیت ----------

    def _load_state(self) -> None:
        try:
            with open(self._state_file, encoding="utf-8") as handle:
                data = json.load(handle)
        except (FileNotFoundError, ValueError, OSError):
            return
        if not isinstance(data, dict):
            return
        for raw in data.get("proxy", []):
            try:
                proxy = Proxy(server=raw["server"], port=int(raw["port"]), secret=raw["secret"])
                latency = raw.get("iran_latency_ms")
                self._verified[proxy.key] = VerifiedProxy(
                    proxy=proxy,
                    trust=int(raw.get("trust", 1)),
                    latency_ms=float(raw.get("latency_ms", 9999)),
                    checked_at=float(raw.get("checked_at", 0)),
                    session_ok=False,  # باید در همین اجرا دوباره تست شود
                    iran_hosted=bool(raw.get("iran_hosted", False)),
                    iran_ok_nodes=int(raw.get("iran_ok_nodes", 0)),
                    iran_nodes_total=int(raw.get("iran_nodes_total", 0)),
                    iran_latency_ms=float(latency) if latency is not None else None,
                    iran_checked_at=float(raw.get("iran_checked_at", 0)),
                    mt_ok=bool(raw.get("mt_ok", False)),
                    tg_latency_ms=float(raw.get("tg_latency_ms"))
                    if raw.get("tg_latency_ms") is not None
                    else None,
                    mt_checked_at=float(raw.get("mt_checked_at", 0)),
                    user_good=int(raw.get("user_good", 0)),
                    user_bad=int(raw.get("user_bad", 0)),
                )
            except (KeyError, TypeError, ValueError):
                continue
        now = time.time()
        for raw in data.get("bad", []):
            try:
                key = (str(raw["server"]).lower(), int(raw["port"]), str(raw["secret"]).lower())
                until = float(raw.get("until", 0))
            except (KeyError, TypeError, ValueError):
                continue
            if until > now:
                self._bad_until[key] = until
        logger.info(
            "loaded %d previously verified proxies (%d flagged bad) from state file",
            len(self._verified),
            len(self._bad_until),
        )

    def _save_state(self) -> None:
        ranked = sorted(
            self._verified.values(), key=lambda item: (self._bad(item.proxy.key), self._rank_key(item))
        )[:KEEP_MAX]
        now = time.time()
        payload = {
            "updated_at": now,
            "iran_active": self.iran_active,
            "proxy": [
                {
                    "server": item.proxy.server,
                    "port": item.proxy.port,
                    "secret": item.proxy.secret,
                    "trust": item.trust,
                    "latency_ms": round(item.latency_ms, 1),
                    "checked_at": item.checked_at,
                    "iran_hosted": item.iran_hosted,
                    "iran_ok_nodes": item.iran_ok_nodes,
                    "iran_nodes_total": item.iran_nodes_total,
                    "iran_latency_ms": round(item.iran_latency_ms, 1)
                    if item.iran_latency_ms is not None
                    else None,
                    "iran_checked_at": round(item.iran_checked_at, 1),
                    "mt_ok": item.mt_ok,
                    "tg_latency_ms": round(item.tg_latency_ms, 1)
                    if item.tg_latency_ms is not None
                    else None,
                    "mt_checked_at": round(item.mt_checked_at, 1),
                    "user_good": item.user_good,
                    "user_bad": item.user_bad,
                }
                for item in ranked
            ],
            "bad": [
                {"server": key[0], "port": key[1], "secret": key[2], "until": until}
                for key, until in self._bad_until.items()
                if until > now
            ],
        }
        try:
            directory = os.path.dirname(os.path.abspath(self._state_file))
            os.makedirs(directory, exist_ok=True)  # مثلاً STATE_FILE=/data/verified.json روی والیوم تازه
            tmp_path = self._state_file + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False)
            os.replace(tmp_path, self._state_file)
        except OSError:
            logger.warning("could not save state file", exc_info=True)


async def verifier_loop(pool: ProxyPool) -> None:
    """حلقهٔ پس‌زمینه: منابع + تست TCP + تست واقعی MTProto + تست از ایران. هرگز متوقف نمی‌شود."""
    while True:
        try:
            await pool.refresh_sources()
            tested = await pool.run_batch()
            mt_tested = await pool.run_mt_checks()
            iran_tested = await pool.run_iran_checks()
            if tested == 0 and mt_tested == 0 and iran_tested == 0:
                await asyncio.sleep(BATCH_PAUSE)
            else:
                await asyncio.sleep(2)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("verifier loop error")
            await asyncio.sleep(10)
