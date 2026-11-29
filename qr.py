"""Small QR Code generator (byte mode, error correction M, versions 1 to 5). Standard library only.

Enough for a short link such as http://192.168.1.20:8000/s/AbCdEfGhIjKl (up to 84 bytes).
"""

# version: (total codewords, ec codewords per block, blocks)
_VERSIONS = {1: (26, 10, 1), 2: (44, 16, 1), 3: (70, 26, 1), 4: (100, 18, 2), 5: (134, 24, 2)}

_MASKS = [
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (x // 3 + y // 2) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
]


def _mul(x, y):
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree):
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _mul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _mul(root, 2)
    return result


def _rs_remainder(data, divisor):
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _mul(coef, factor)
    return result


def _codewords(payload, version):
    total, ec, blocks = _VERSIONS[version]
    n_data = total - ec * blocks
    bits = [0, 1, 0, 0] + [(len(payload) >> i) & 1 for i in range(7, -1, -1)]
    for b in payload:
        bits += [(b >> i) & 1 for i in range(7, -1, -1)]
    bits += [0] * min(4, n_data * 8 - len(bits))
    bits += [0] * (-len(bits) % 8)
    data = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(data) < n_data:
        data.append(pad)
        pad ^= 0xEC ^ 0x11
    size = n_data // blocks
    divisor = _rs_divisor(ec)
    dblocks = [data[i * size:(i + 1) * size] for i in range(blocks)]
    eblocks = [_rs_remainder(b, divisor) for b in dblocks]
    out = [blk[i] for i in range(size) for blk in dblocks]
    out += [blk[i] for i in range(ec) for blk in eblocks]
    return out


def matrix(text):
    """Return a square list of rows of booleans (True = dark)."""
    payload = text.encode("utf-8")
    version = next((v for v in sorted(_VERSIONS)
                    if len(payload) <= _VERSIONS[v][0] - _VERSIONS[v][1] * _VERSIONS[v][2] - 2), None)
    if version is None:
        raise ValueError("text too long for this QR generator (max 84 bytes)")
    size = 17 + 4 * version
    mod = [[False] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    def put(x, y, dark):
        mod[y][x] = bool(dark)
        func[y][x] = True

    for i in range(size):                      # timing patterns
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):   # finders and separators
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < size and 0 <= y < size:
                    put(x, y, max(abs(dx), abs(dy)) not in (2, 4))
    if version >= 2:                           # single alignment pattern
        c = size - 7
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                put(c + dx, c + dy, max(abs(dx), abs(dy)) != 1)

    def draw_format(mask):
        data = mask                            # error correction level M has format bits 00
        rem = data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = ((data << 10) | rem) ^ 0x5412
        bit = lambda i: (bits >> i) & 1
        for i in range(0, 6):
            put(8, i, bit(i))
        put(8, 7, bit(6)); put(8, 8, bit(7)); put(7, 8, bit(8))
        for i in range(9, 15):
            put(14 - i, 8, bit(i))
        for i in range(0, 8):
            put(size - 1 - i, 8, bit(i))
        for i in range(8, 15):
            put(8, size - 15 + i, bit(i))
        put(8, size - 8, True)

    draw_format(0)
    words = _codewords(payload, version)
    i = 0
    right = size - 1
    while right >= 1:                          # zigzag placement of data bits
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                upward = ((right + 1) & 2) == 0
                y = (size - 1 - vert) if upward else vert
                if not func[y][x] and i < len(words) * 8:
                    mod[y][x] = bool((words[i >> 3] >> (7 - (i & 7))) & 1)
                    i += 1
        right -= 2

    def apply(mask):
        f = _MASKS[mask]
        for y in range(size):
            for x in range(size):
                if not func[y][x] and f(x, y):
                    mod[y][x] = not mod[y][x]

    def penalty():
        p = 0
        for lines in (mod, list(zip(*mod))):
            for line in lines:
                run = 1
                for a, b in zip(line, line[1:]):
                    run = run + 1 if a == b else 1
                    if run == 5:
                        p += 3
                    elif run > 5:
                        p += 1
        dark = sum(map(sum, mod))
        return p + abs(dark * 20 // (size * size) - 10) * 10

    best, best_p = 0, None
    for m in range(8):
        apply(m)
        draw_format(m)
        p = penalty()
        if best_p is None or p < best_p:
            best, best_p = m, p
        apply(m)                               # undo
    apply(best)
    draw_format(best)
    return mod


def svg(text, scale=6, border=4):
    m = matrix(text)
    n = len(m) + border * 2
    d = "".join("M%d,%dh1v1h-1z" % (x + border, y + border)
                for y, row in enumerate(m) for x, dark in enumerate(row) if dark)
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" '
            'shape-rendering="crispEdges" role="img" aria-label="QR code">'
            '<rect width="100%%" height="100%%" fill="#fff"/><path d="%s" fill="#000"/></svg>'
            % (n, n, n * scale, n * scale, d))
