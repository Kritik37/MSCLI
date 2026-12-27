"""Вторая подпись, которую может поставить только человек.

Из кодовой фразы (scrypt) получается закрытый ключ Ed25519. В проекте лежит только
открытый ключ: проверить подпись может кто угодно, поставить может лишь тот, кто
помнит фразу. Фраза нигде не сохраняется. Алгоритм: RFC 8032, без внешних пакетов.
"""

from __future__ import annotations

import hashlib
import os

from .util import canon

P = 2**255 - 19
L = 2**252 + 27742317777372353535851937790883648493
D = -121665 * pow(121666, P - 2, P) % P
I = pow(2, (P - 1) // 4, P)


def _recover_x(y: int, odd: int):
    if y >= P:
        return None
    x2 = (y * y - 1) * pow(D * y * y + 1, P - 2, P) % P
    if x2 == 0:
        return None if odd else 0
    x = pow(x2, (P + 3) // 8, P)
    if (x * x - x2) % P:
        x = x * I % P
    if (x * x - x2) % P:
        return None
    return P - x if (x & 1) != odd else x


_GY = 4 * pow(5, P - 2, P) % P
_GX = _recover_x(_GY, 0)
G = (_GX, _GY, 1, _GX * _GY % P)


def _add(p, q):
    a, b = (p[1] - p[0]) * (q[1] - q[0]) % P, (p[1] + p[0]) * (q[1] + q[0]) % P
    c, d = 2 * p[3] * q[3] * D % P, 2 * p[2] * q[2] % P
    e, f, g, h = b - a, d - c, d + c, b + a
    return e * f % P, g * h % P, f * g % P, e * h % P


def _mul(s: int, p):
    q = (0, 1, 1, 0)
    while s:
        if s & 1:
            q = _add(q, p)
        p = _add(p, p)
        s >>= 1
    return q


def _pack(p) -> bytes:
    z = pow(p[2], P - 2, P)
    x, y = p[0] * z % P, p[1] * z % P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _unpack(b: bytes):
    if len(b) != 32:
        return None
    y = int.from_bytes(b, "little")
    odd, y = y >> 255, y & ((1 << 255) - 1)
    x = _recover_x(y, odd)
    return None if x is None else (x, y, 1, x * y % P)


def _expand(seed: bytes):
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little") & ((1 << 254) - 8) | (1 << 254)
    return a, h[32:]


def _h(*parts: bytes) -> int:
    return int.from_bytes(hashlib.sha512(b"".join(parts)).digest(), "little") % L


def public(seed: bytes) -> bytes:
    return _pack(_mul(_expand(seed)[0], G))


def sign_bytes(seed: bytes, msg: bytes) -> bytes:
    a, prefix = _expand(seed)
    pub = _pack(_mul(a, G))
    r = _h(prefix, msg)
    big_r = _pack(_mul(r, G))
    s = (r + _h(big_r, pub, msg) * a) % L
    return big_r + s.to_bytes(32, "little")


def verify_bytes(pub: bytes, msg: bytes, sig: bytes) -> bool:
    if len(sig) != 64:
        return False
    a, r, s = _unpack(pub), _unpack(sig[:32]), int.from_bytes(sig[32:], "little")
    if a is None or r is None or s >= L:
        return False
    left, right = _mul(s, G), _add(r, _mul(_h(sig[:32], pub, msg), a))
    return (left[0] * right[2] - right[0] * left[2]) % P == 0 and \
           (left[1] * right[2] - right[1] * left[2]) % P == 0


MIN_PHRASE = 10


def seed_from(phrase: str, salt_hex: str) -> bytes:
    return hashlib.scrypt(phrase.strip().encode("utf-8"), salt=bytes.fromhex(salt_hex),
                          n=2**15, r=8, p=1, maxmem=2**27, dklen=32)


def new_key(phrase: str) -> dict:
    salt = os.urandom(16).hex()
    return {"salt": salt, "public": public(seed_from(phrase, salt)).hex()}


def right_phrase(phrase: str, key: dict) -> bool:
    return public(seed_from(phrase, key["salt"])).hex() == key["public"]


def sign(phrase: str, key: dict, obj: dict) -> str:
    return sign_bytes(seed_from(phrase, key["salt"]), canon(obj)).hex()


def verify(key: dict, obj: dict, sig: str) -> bool:
    try:
        return verify_bytes(bytes.fromhex(key["public"]), canon(obj), bytes.fromhex(sig))
    except (ValueError, KeyError, TypeError):
        return False
