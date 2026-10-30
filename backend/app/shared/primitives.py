import json, secrets, hashlib, hmac
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def uid(prefix=""):
    return prefix + secrets.token_hex(16)


def dumps(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"))


def dec(x):
    try:
        q = Decimal(str(x))
    except (InvalidOperation, ValueError):
        raise ValueError("Некорректное количество")
    if not q.is_finite() or abs(q) > Decimal("1000000000") or q.as_tuple().exponent < -6:
        raise ValueError("Количество вне допустимого диапазона")
    return q


def qty(x):
    return format(dec(x).normalize(), "f")


def password_hash(password):
    salt = secrets.token_hex(16)
    key = hashlib.scrypt(password.encode(), salt=salt.encode(), n=16384, r=8, p=1)
    return salt + ":" + key.hex()


def password_ok(password, encoded):
    try:
        salt, key = encoded.split(":")
        return hmac.compare_digest(
            hashlib.scrypt(password.encode(), salt=salt.encode(), n=16384, r=8, p=1).hex(),
            key,
        )
    except ValueError:
        return False
