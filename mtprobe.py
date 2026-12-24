"""تست واقعی پروکسی MTProxy: هندشیک پروکسی + هندشیک MTProto با سرورهای تلگرام.

مراحل:
1. اتصال TCP به سرور پروکسی.
2. ساختن هدر ۶۴ بایتی obfuscated2 (مثل کاری که تلگرام/Telethon می‌کند) با کلید
   مشتق‌شده از secret پروکسی؛ برای secretهای fake-TLS (شروع با ``dd``) یا secure
   (شروع با ``ee``) از کدک «randomized intermediate» و برای بقیه از «abridged»
   استفاده می‌شود.
3. فرستادن پیام unencrypted متد ``req_pq_multi`` (پارامتر سازندهٔ 0xbe7e8ef1) داخل
   همان کانال رمزنگاری‌شده.
4. انتظار برای پاسخ ``resPQ`` (سازندهٔ 0x05162463) از سرور تلگرام؛ اگر پاسخ برسد
   یعنی پروکسی واقعاً زنده است، secret معتبر است و پروکسی به تلگرام دسترسی دارد.

خروجی ``probe`` تأخیر (میلی‌ثانیه) از لحظهٔ اتصال تا دریافت resPQ است؛ در صورت
هر خطا ``None`` برمی‌گردد. این ماژول فقط به ``cryptography`` نیاز دارد.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import struct
import time

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

REQ_PQ_MULTI = 0xBE7E8EF1
RES_PQ = 0x05162463
MSG_CONTAINER = 0x73F1F8DC
# هر DC تلگرام؛ برای تست فقط لازم است پاسخ برسد (شناسهٔ ۲: 149.154.167.50)
DC_ID = 2
HEADER_KEYWORDS = (b"PVrG", b"GET ", b"POST", b"\xee\xee\xee\xee")

MAX_PACKET = 65536


class _CTR:
    """AES-CTR با شمارندهٔ ۱۶ بایتی (big-endian) — همان طرح obfuscated2."""

    __slots__ = ("_ctx",)

    def __init__(self, key: bytes, iv: bytes) -> None:
        self._ctx = Cipher(algorithms.AES(key), modes.CTR(iv)).encryptor()

    def crypt(self, data: bytes) -> bytes:
        return self._ctx.update(data)


def parse_secret(secret: str) -> tuple[bytes, bool]:
    """secret هگز را به (کلید ۱۶ بایتی، آیا fake-TLS/secure است) تبدیل می‌کند."""
    text = secret.strip().lower()
    fake = False
    if text[:2] in ("dd", "ee"):
        fake = True
        text = text[2:]
    raw = bytes.fromhex(text[:32])
    if len(raw) != 16:
        raise ValueError("secret must encode 16 bytes")
    return raw, fake


def _build_header(secret: bytes, fake: bool) -> tuple[bytes, _CTR, _CTR]:
    tag = b"\xdd\xdd\xdd\xdd" if fake else b"\xef\xef\xef\xef"
    while True:
        rnd = bytearray(os.urandom(64))
        if (
            rnd[0] != 0xEF
            and bytes(rnd[:4]) not in HEADER_KEYWORDS
            and bytes(rnd[4:8]) != b"\0\0\0\0"
        ):
            break
    rev = bytes(rnd[55:7:-1])  # ۴۸ بایت معکوس (۸..۵۵)
    enc = _CTR(hashlib.sha256(bytes(rnd[8:40]) + secret).digest(), bytes(rnd[40:56]))
    dec = _CTR(hashlib.sha256(rev[:32] + secret).digest(), rev[32:48])
    rnd[56:60] = tag
    rnd[60:62] = DC_ID.to_bytes(2, "little", signed=True)
    rnd[56:64] = enc.crypt(bytes(rnd))[56:64]
    return bytes(rnd), enc, dec


def _pack_packet(payload: bytes, fake: bool) -> bytes:
    if fake:
        pad_len = (-len(payload)) % 4
        data = payload + os.urandom(pad_len)
        return struct.pack("<I", len(data)) + data
    length = len(payload) >> 2
    if length < 127:
        return bytes([length]) + payload
    return b"\x7f" + length.to_bytes(3, "little") + payload


def _unencrypted_message(body: bytes) -> bytes:
    # auth_key_id=0 → پیام unencrypted؛ message_id باید بر ۴ بخش‌پذیر و غیرصفر باشد.
    msg_id = (int(time.time()) << 32) | ((int.from_bytes(os.urandom(4), "little") & 0x3FFFFFFF) << 2)
    return b"\0" * 8 + struct.pack("<Q", msg_id) + struct.pack("<I", len(body)) + body


def _extract_packet(buf: bytes, fake: bool) -> bytes | None:
    """اگر یک بستهٔ کامل در بافر بود، payload آن را برمی‌گرداند."""
    if not buf:
        return None
    if fake:
        if len(buf) < 4:
            return None
        length = struct.unpack("<I", buf[:4])[0]
        if length <= 0 or length > MAX_PACKET or len(buf) < 4 + length:
            return None
        data = buf[4 : 4 + length]
        pad = len(data) % 4
        return data[:-pad] if pad else data
    first = buf[0]
    if first < 127:
        length, offset = first << 2, 1
    else:
        if len(buf) < 4:
            return None
        length, offset = int.from_bytes(buf[1:4], "little") << 2, 4
    if length <= 0 or length > MAX_PACKET or len(buf) < offset + length:
        return None
    return buf[offset : offset + length]


def _messages(payload: bytes) -> list[bytes]:
    """بدنهٔ پیام‌های MTProto داخل یک بسته (با پشتیبانی از msg_container)."""
    if len(payload) < 20:
        return []
    auth_key_id = payload[:8]
    if auth_key_id != b"\0" * 8:
        return []  # پاسخ غیرمنتظره (رمزنگاری‌شده) → نامعتبر
    msg_body = payload[20 : 20 + struct.unpack("<I", payload[16:20])[0]]
    if len(msg_body) < 4:
        return []
    constructor = struct.unpack("<I", msg_body[:4])[0]
    if constructor == MSG_CONTAINER:
        out: list[bytes] = []
        pos, end = 8, len(msg_body)
        while pos + 12 <= end:
            size = struct.unpack("<I", msg_body[pos + 8 : pos + 12])[0]
            if size < 0 or pos + 12 + size > end:
                break
            out.append(msg_body[pos + 12 : pos + 12 + size])
            pos += 12 + size
        return out
    return [msg_body]


def _is_res_pq(body: bytes, nonce: bytes) -> bool:
    if len(body) < 20 or struct.unpack("<I", body[:4])[0] != RES_PQ:
        return False
    return body[4:20] == nonce


async def probe(host: str, port: int, secret: str, timeout: float = 6.0) -> float | None:
    """تست کامل یک پروکسی MTProxy؛ تأخیر تا رسیدن resPQ (ms) یا None."""
    try:
        key, fake = parse_secret(secret)
    except ValueError:
        return None
    started = time.perf_counter()
    writer: asyncio.StreamWriter | None = None
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
        header, enc, dec = _build_header(key, fake)
        nonce = os.urandom(16)
        request = _unencrypted_message(struct.pack("<I", REQ_PQ_MULTI) + nonce)
        writer.write(header + enc.crypt(_pack_packet(request, fake)))
        await writer.drain()

        buf = b""
        deadline = started + timeout
        while True:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return None
            chunk = await asyncio.wait_for(reader.read(4096), remaining)
            if not chunk:
                return None
            buf += dec.crypt(chunk)
            payload = _extract_packet(buf, fake)
            if payload is None:
                if len(buf) > MAX_PACKET:
                    return None
                continue
            for body in _messages(payload):
                if _is_res_pq(body, nonce):
                    return (time.perf_counter() - started) * 1000.0
            return None  # پاسخ آمد ولی resPQ نبود → پروکسی سالم نیست
    except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, ValueError):
        return None
    finally:
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
