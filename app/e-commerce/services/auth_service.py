# Copyright (C) 2026 Mohammadhossein Borazjani
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""Authentication and phone OTP business logic.

Handles:
- Iranian mobile number normalization and masking
- Cryptographic OTP generation (secrets module)
- HMAC-SHA256 code hashing (keyed with the app SECRET_KEY) and
  constant-time comparison (hmac.compare_digest)
- Rate limiting and cooldown enforcement
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from core import cache as cache_module
from core.cache import RedisClientProtocol
from core.security import get_secret_key
from services.sms_service import send_otp_sms, send_otp_sync

logger = logging.getLogger("bandeh.otp")

# Persian (۰-۹) and Arabic (٠-٩) digits mapped to standard ASCII 0-9
_PERSIAN_DIGITS = "۰۱۲۳۴۵۶۷۸۹"
_ARABIC_DIGITS = "٠١٢٣٤٥٦٧٨٩"

_PHONE_RE = re.compile(r"^09\d{9}$")


def to_ascii_digits(text: str) -> str:
    """Convert Persian and Arabic digit characters to ASCII 0-9."""
    out = text
    for i in range(10):
        out = out.replace(_PERSIAN_DIGITS[i], str(i))
        out = out.replace(_ARABIC_DIGITS[i], str(i))
    return out


def normalize_phone(raw: str) -> str:
    """Normalize any standard Iranian phone number format into canonical 09xxxxxxxxx.

    Supports: 0912..., +98912..., 0098912..., 98912..., Persian/Arabic digits,
    and formats with spaces or hyphens.
    """
    digits = to_ascii_digits(raw or "").replace(" ", "").replace("-", "")

    if digits.startswith("+98"):
        digits = "0" + digits[3:]
    elif digits.startswith("0098"):
        digits = "0" + digits[4:]
    elif digits.startswith("98") and len(digits) == 12:
        digits = "0" + digits[2:]

    if not _PHONE_RE.match(digits):
        raise ValueError("شماره موبایل معتبر نیست. مثال: 09123456789")
    return digits


def mask_phone(phone: str) -> str:
    """Mask phone number for safe display: e.g. 0912••• ••89."""
    return f"{phone[:4]} ••• ••{phone[-2:]}"


OTP_LENGTH = 5
OTP_TTL_SECONDS = 120
OTP_RESEND_COOLDOWN = 60
OTP_MAX_REQUESTS = 3
OTP_REQUEST_WINDOW = 600
OTP_MAX_ATTEMPTS = 5


class OtpError(Exception):
    """Domain exception raised when an OTP rule (rate limit, cooldown) is violated."""


@dataclass
class _OtpRecord:
    """Stored hash of an active OTP code."""

    code_hash: str
    expires_at: float
    attempts_left: int = OTP_MAX_ATTEMPTS


_otp_records: dict[str, _OtpRecord] = {}
_otp_request_times: dict[str, list[float]] = {}


def reset_auth_state() -> None:
    """Reset in-memory OTP records and rate limit histories (used for tests)."""
    _otp_records.clear()
    _otp_request_times.clear()


def _hash_code(code: str) -> str:
    """Keyed HMAC-SHA256 of the OTP code (SECRET_KEY as the pepper).

    A plain SHA-256 of a 5-digit code can be reversed by enumerating
    the 100,000 possibilities if memory or a log leaks the hash.
    """
    return hmac.new(
        get_secret_key().encode("utf-8"),
        code.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _prune_request_times(phone: str, now: float) -> list[float]:
    """Filter out request timestamps older than the sliding window."""
    recent = [t for t in _otp_request_times.get(phone, []) if now - t < OTP_REQUEST_WINDOW]
    _otp_request_times[phone] = recent
    return recent


def _issue_otp(raw_phone: str) -> tuple[str, str]:
    """Validate, rate-limit, generate and store an OTP. Returns (phone, code)."""
    phone = normalize_phone(raw_phone)
    now = time.time()

    recent = _prune_request_times(phone, now)
    if recent and now - recent[-1] < OTP_RESEND_COOLDOWN:
        wait = int(OTP_RESEND_COOLDOWN - (now - recent[-1]))
        raise OtpError(f"کد ارسال شد؛ لطفاً {wait} ثانیه دیگر دوباره تلاش کن")
    if len(recent) >= OTP_MAX_REQUESTS:
        raise OtpError("تعداد درخواست کد زیاد شد؛ ده دقیقه دیگر تلاش کن")

    # Generate cryptographically secure random 5-digit code
    code = f"{secrets.randbelow(100000):05d}"
    _otp_records[phone] = _OtpRecord(
        code_hash=_hash_code(code),
        expires_at=now + OTP_TTL_SECONDS,
    )
    recent.append(now)
    return phone, code


def _discard_failed_otp(phone: str) -> None:
    """Undo ``_issue_otp`` when the SMS could not be sent.

    The user must not be stuck with a code they never received, nor
    burn the 60-second resend cooldown on a failed send.
    """
    _otp_records.pop(phone, None)
    times = _otp_request_times.get(phone)
    if times:
        times.pop()
        if not times:
            _otp_request_times.pop(phone, None)


@dataclass
class _IssuedOtp:
    """A freshly issued OTP plus what is needed to undo it on SMS failure."""

    phone: str
    code: str
    redis_member: str | None = None
    redis: RedisClientProtocol | None = None


def _record_key(phone: str) -> str:
    return f"bandeh:otp:record:{phone}"


def _cooldown_key(phone: str) -> str:
    return f"bandeh:otp:cooldown:{phone}"


def _requests_key(phone: str) -> str:
    return f"bandeh:otp:requests:{phone}"


async def _get_redis() -> RedisClientProtocol | None:
    """Return the shared Redis client, or None when running on memory."""
    try:
        return await cache_module.get_redis_client()
    except Exception:  # noqa: BLE001 - cache failures fall back to memory
        return None


async def _issue_otp_redis(redis: RedisClientProtocol, raw_phone: str) -> _IssuedOtp:
    """Atomic-ish issue path shared by every worker through Redis.

    The cooldown key is claimed with ``SET NX EX`` so two concurrent
    workers cannot both issue a code for the same phone; the request
    window is a sorted set. A too-many-requests rejection releases the
    cooldown claim so the next attempt gets the same answer.
    """
    phone = normalize_phone(raw_phone)
    now = time.time()
    cooldown_key = _cooldown_key(phone)
    claimed = await redis.set(
        cooldown_key, "1", ex=OTP_RESEND_COOLDOWN, nx=True
    )
    if not claimed:
        ttl = await redis.ttl(cooldown_key)
        wait = ttl if isinstance(ttl, int) and ttl > 0 else OTP_RESEND_COOLDOWN
        raise OtpError(f"کد ارسال شد؛ لطفاً {wait} ثانیه دیگر دوباره تلاش کن")

    requests_key = _requests_key(phone)
    await redis.zremrangebyscore(requests_key, "-inf", now - OTP_REQUEST_WINDOW)
    count = await redis.zcard(requests_key)
    if count >= OTP_MAX_REQUESTS:
        await redis.delete(cooldown_key)
        raise OtpError("تعداد درخواست کد زیاد شد؛ ده دقیقه دیگر تلاش کن")

    code = f"{secrets.randbelow(100000):05d}"
    record = _OtpRecord(
        code_hash=_hash_code(code),
        expires_at=now + OTP_TTL_SECONDS,
    )
    await redis.set(
        _record_key(phone),
        json.dumps(
            {
                "code_hash": record.code_hash,
                "expires_at": record.expires_at,
                "attempts_left": record.attempts_left,
            }
        ),
        ex=OTP_TTL_SECONDS,
    )
    member = f"{now:.6f}:{secrets.token_hex(4)}"
    await redis.zadd(requests_key, {member: now})
    await redis.expire(requests_key, OTP_REQUEST_WINDOW)
    return _IssuedOtp(phone=phone, code=code, redis_member=member, redis=redis)


async def _discard_failed_issue(issued: _IssuedOtp) -> None:
    """Undo a failed send in whichever backend issued the code."""
    if issued.redis is not None:
        redis = issued.redis
        await redis.delete(
            _record_key(issued.phone), _cooldown_key(issued.phone)
        )
        if issued.redis_member:
            await redis.zrem(_requests_key(issued.phone), issued.redis_member)
        return
    _discard_failed_otp(issued.phone)


async def _verify_otp_redis(
    redis: RedisClientProtocol, phone: str, code: str
) -> bool:
    raw = await redis.get(_record_key(phone))
    if raw is None:
        return False
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    try:
        data = json.loads(raw)
        record = _OtpRecord(
            code_hash=str(data["code_hash"]),
            expires_at=float(data["expires_at"]),
            attempts_left=int(data["attempts_left"]),
        )
    except (KeyError, TypeError, ValueError):
        await redis.delete(_record_key(phone))
        return False
    if time.time() > record.expires_at:
        await redis.delete(_record_key(phone))
        return False

    if hmac.compare_digest(record.code_hash, _hash_code(to_ascii_digits(code.strip()))):
        # DEL returns the number of removed keys: two racing verifies
        # both reading the code means only the one whose DEL wins is True.
        deleted = await redis.delete(_record_key(phone))
        return bool(deleted)

    record.attempts_left -= 1
    if record.attempts_left <= 0:
        await redis.delete(_record_key(phone))
    else:
        remaining = max(1, int(record.expires_at - time.time()))
        await redis.set(
            _record_key(phone),
            json.dumps(
                {
                    "code_hash": record.code_hash,
                    "expires_at": record.expires_at,
                    "attempts_left": record.attempts_left,
                }
            ),
            ex=remaining,
        )
    return False


def request_otp(raw_phone: str) -> str:
    """Sync entry point: generate and send an OTP via a private event loop.

    Kept for sync callers/tests (uses the in-process OTP store). The web
    route uses :func:`request_otp_async`, which shares state through
    Redis when it is available.
    """
    phone, code = _issue_otp(raw_phone)
    try:
        send_otp_sync(phone, code)
    except Exception:
        _discard_failed_otp(phone)
        raise
    return phone


async def request_otp_async(
    db: AsyncSession, raw_phone: str
) -> str:
    """Async entry point: generate and send an OTP on the request session.

    Uses Redis when available so every worker sees the same code,
    cooldown and request history; falls back to the in-process store
    when Redis is unreachable. The OTP SMS row is logged through
    ``send_otp_sms`` with the caller's AsyncSession.
    """
    issued: _IssuedOtp | None = None
    redis = await _get_redis()
    if redis is not None:
        try:
            issued = await _issue_otp_redis(redis, raw_phone)
        except OtpError:
            raise
        except Exception as exc:  # noqa: BLE001 - Redis failure -> memory
            logger.warning(
                "Redis OTP issue failed (%s); using per-process store",
                type(exc).__name__,
            )
            issued = None
    if issued is None:
        phone, code = _issue_otp(raw_phone)
        issued = _IssuedOtp(phone=phone, code=code)
    try:
        await send_otp_sms(db, issued.phone, issued.code)
    except Exception:
        try:
            await _discard_failed_issue(issued)
        except Exception as exc:  # noqa: BLE001 - best-effort rollback
            logger.warning(
                "Failed to roll back OTP after SMS error: %s",
                type(exc).__name__,
            )
        raise
    return issued.phone


def verify_otp(raw_phone: str, code: str) -> bool:
    """Sync verify (in-process store). Constant-time comparison."""
    try:
        phone = normalize_phone(raw_phone)
    except ValueError:
        return False

    record = _otp_records.get(phone)
    if record is None:
        return False
    if time.time() > record.expires_at:
        del _otp_records[phone]
        return False

    if hmac.compare_digest(record.code_hash, _hash_code(to_ascii_digits(code.strip()))):
        del _otp_records[phone]
        return True

    record.attempts_left -= 1
    if record.attempts_left <= 0:
        del _otp_records[phone]
    return False


async def verify_otp_async(raw_phone: str, code: str) -> bool:
    """Async verify used by the login route: shared Redis store first."""
    try:
        phone = normalize_phone(raw_phone)
    except ValueError:
        return False
    redis = await _get_redis()
    if redis is not None:
        try:
            return await _verify_otp_redis(redis, phone, code)
        except Exception as exc:  # noqa: BLE001 - Redis failure -> memory
            logger.warning(
                "Redis OTP verify failed (%s); using per-process store",
                type(exc).__name__,
            )
    return verify_otp(phone, code)


__all__ = [
    "OTP_LENGTH",
    "OTP_MAX_ATTEMPTS",
    "OTP_MAX_REQUESTS",
    "OTP_REQUEST_WINDOW",
    "OTP_RESEND_COOLDOWN",
    "OTP_TTL_SECONDS",
    "OtpError",
    "mask_phone",
    "normalize_phone",
    "request_otp",
    "request_otp_async",
    "reset_auth_state",
    "to_ascii_digits",
    "verify_otp",
    "verify_otp_async",
]

