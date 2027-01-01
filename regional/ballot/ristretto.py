"""The ristretto255 group of RFC 9496, in plain Python integers.

Only what checking a ballot needs: decode, encode, add, multiply and the one-way map from bytes
to a group element. The names follow the RFC section by section so the two can be read side by
side; ``regional/tests/test_ristretto.py`` runs the RFC's test vectors.

Not constant time, so it must never be given a secret key. The server never holds one: a voter
signs in the browser (``static/js/regional_ballot.js``) and the server only checks signatures,
which are public. ``regional.ballot.lsag.sign`` exists for the tests and the demo data alone.
"""

P = 2**255 - 19
#: The group order (RFC 9496 section 4).
ORDER = 2**252 + 27742317777372353535851937790883648493

# RFC 9496 section 4.1.
D = 37095705934669439343138083508754565189542113879843219016388785533085940283555
SQRT_M1 = 19681161376707505956807079304988542015446066515923890162744021073123829784752
SQRT_AD_MINUS_ONE = 25063068953384623474111414158702152701244531502492656460079210482610430750235
INVSQRT_A_MINUS_D = 54469307008909316920995813868745141605393597292927456921205312896311721017578
ONE_MINUS_D_SQ = 1159843021668779879193775521855586647937357759715417654439879720876111806838
D_MINUS_ONE_SQ = 40440834346308536858101042469323190826248399146238708352240133220865137265952

_D2 = 2 * D % P

#: A group element in extended coordinates (X, Y, Z, T) on -x^2 + y^2 = 1 + d x^2 y^2. Two tuples
#: can stand for the same element: compare with ``equals`` or by encoding, never with ``==``.
Point = tuple[int, int, int, int]

IDENTITY: Point = (0, 1, 1, 0)
_BASE_X = 15112221349535400772501151409588531511454012693041857206046113283949847762202
_BASE_Y = 46316835694926478169428394003475163141307993866256225615783033603165251855960
#: The canonical generator: the Curve25519 base point (RFC 9496 section 4).
BASE: Point = (_BASE_X, _BASE_Y, 1, _BASE_X * _BASE_Y % P)


def _abs(x: int) -> int:
    """CT_ABS: the nonnegative one of x and -x (negative means odd)."""
    return P - x if x & 1 else x


def sqrt_ratio_m1(u: int, v: int) -> tuple[bool, int]:
    """RFC 9496 section 4.2."""
    u %= P
    v3 = v * v % P * v % P
    v7 = v3 * v3 % P * v % P
    r = u * v3 % P * pow(u * v7 % P, (P - 5) // 8, P) % P
    check = v * r % P * r % P
    minus_u = -u % P
    correct = check == u
    flipped = check == minus_u
    flipped_i = check == minus_u * SQRT_M1 % P
    if flipped or flipped_i:
        r = r * SQRT_M1 % P
    return correct or flipped, _abs(r)


def decode(data: bytes) -> Point:
    """RFC 9496 section 4.3.1. Raises ``ValueError`` for anything but a canonical encoding."""
    if len(data) != 32:
        raise ValueError("a group element is 32 bytes")
    s = int.from_bytes(data, "little")
    if s >= P or s & 1:
        raise ValueError("not a canonical encoding")
    ss = s * s % P
    u1 = (1 - ss) % P
    u2 = (1 + ss) % P
    u2_sqr = u2 * u2 % P
    v = (-(D * u1 % P * u1) - u2_sqr) % P
    was_square, invsqrt = sqrt_ratio_m1(1, v * u2_sqr % P)
    den_x = invsqrt * u2 % P
    den_y = invsqrt * den_x % P * v % P
    x = _abs(2 * s * den_x % P)
    y = u1 * den_y % P
    t = x * y % P
    if not was_square or t & 1 or y == 0:
        raise ValueError("not a group element")
    return (x, y, 1, t)


def encode(point: Point) -> bytes:
    """RFC 9496 section 4.3.2."""
    x0, y0, z0, t0 = point
    u1 = (z0 + y0) * (z0 - y0) % P
    u2 = x0 * y0 % P
    _, invsqrt = sqrt_ratio_m1(1, u1 * u2 % P * u2 % P)
    den1 = invsqrt * u1 % P
    den2 = invsqrt * u2 % P
    z_inv = den1 * den2 % P * t0 % P
    if (t0 * z_inv % P) & 1:
        x, y, den_inv = y0 * SQRT_M1 % P, x0 * SQRT_M1 % P, den1 * INVSQRT_A_MINUS_D % P
    else:
        x, y, den_inv = x0, y0, den2
    if (x * z_inv % P) & 1:
        y = -y % P
    return _abs(den_inv * (z0 - y) % P).to_bytes(32, "little")


def equals(a: Point, b: Point) -> bool:
    """RFC 9496 section 4.3.3."""
    x1, y1, _, _ = a
    x2, y2, _, _ = b
    return (x1 * y2 - y1 * x2) % P == 0 or (y1 * y2 - x1 * x2) % P == 0


def _map(data: bytes) -> Point:
    t = (int.from_bytes(data, "little") & ((1 << 255) - 1)) % P
    r = SQRT_M1 * t % P * t % P
    u = (r + 1) * ONE_MINUS_D_SQ % P
    v = (-1 - r * D) % P * ((r + D) % P) % P
    was_square, s = sqrt_ratio_m1(u, v)
    if was_square:
        c = P - 1
    else:
        s = -_abs(s * t % P) % P
        c = r
    n = (c * (r - 1) % P * D_MINUS_ONE_SQ - v) % P
    w0 = 2 * s * v % P
    w1 = n * SQRT_AD_MINUS_ONE % P
    w2 = (1 - s * s) % P
    w3 = (1 + s * s) % P
    return (w0 * w3 % P, w2 * w1 % P, w1 * w3 % P, w0 * w2 % P)


def from_uniform(data: bytes) -> Point:
    """RFC 9496 section 4.3.4: the element derived from 64 uniformly random bytes.

    Nobody learns a discrete logarithm of the result, which is what the per-election base of the
    ballot signature needs (``regional.ballot.lsag.election_base``).
    """
    if len(data) != 64:
        raise ValueError("element derivation takes 64 bytes")
    return add(_map(data[:32]), _map(data[32:]))


def add(a: Point, b: Point) -> Point:
    """Unified addition in extended coordinates (Hisil, Wong, Carter, Dawson 2008, a = -1)."""
    x1, y1, z1, t1 = a
    x2, y2, z2, t2 = b
    aa = (y1 - x1) * (y2 - x2) % P
    bb = (y1 + x1) * (y2 + x2) % P
    cc = t1 * _D2 % P * t2 % P
    dd = 2 * z1 * z2 % P
    e = bb - aa
    f = dd - cc
    g = dd + cc
    h = bb + aa
    return (e * f % P, g * h % P, f * g % P, e * h % P)


def double(a: Point) -> Point:
    x1, y1, z1, _ = a
    aa = x1 * x1 % P
    bb = y1 * y1 % P
    cc = 2 * z1 * z1 % P
    e = ((x1 + y1) * (x1 + y1) - aa - bb) % P
    g = bb - aa
    f = g - cc
    h = -aa - bb
    return (e * f % P, g * h % P, f * g % P, e * h % P)


def multiply(k: int, point: Point) -> Point:
    """``k`` times ``point``. Variable time: public values only."""
    return double_multiply(k, point, 0, IDENTITY)


def double_multiply(a: int, p: Point, b: int, q: Point) -> Point:
    """``a*p + b*q`` in one pass over the bits (Straus). Variable time: public values only."""
    a %= ORDER
    b %= ORDER
    both = add(p, q)
    acc = IDENTITY
    for bit in range(max(a.bit_length(), b.bit_length()) - 1, -1, -1):
        acc = double(acc)
        in_a = (a >> bit) & 1
        in_b = (b >> bit) & 1
        if in_a and in_b:
            acc = add(acc, both)
        elif in_a:
            acc = add(acc, p)
        elif in_b:
            acc = add(acc, q)
    return acc


def scalar_from_bytes(data: bytes) -> int:
    """A scalar from its 32-byte little-endian form; anything not below the order is refused."""
    if len(data) != 32:
        raise ValueError("a scalar is 32 bytes")
    value = int.from_bytes(data, "little")
    if value >= ORDER:
        raise ValueError("not a canonical scalar")
    return value


def scalar_to_bytes(value: int) -> bytes:
    return (value % ORDER).to_bytes(32, "little")
