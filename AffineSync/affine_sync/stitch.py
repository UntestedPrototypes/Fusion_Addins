"""Put several viewport pictures side by side in one PNG (standard library only).

Fusion's viewport.saveAsImageFile writes .tif as 8-bit RGB(A) strips,
deflate-compressed, usually with TIFF predictor 2 (horizontal differencing).
That predictor is byte-for-byte PNG's "Sub" row filter, so a stitched row is
the views' rows joined together. Only the first pixel of each view in a row
has to be re-based on the pixel to its left, which takes a per-channel
`sum()` instead of a per-pixel Python loop.
"""
import struct
import zlib

_TYPES = {1: ('B', 1), 3: ('H', 2), 4: ('I', 4)}


def _tags(data):
    order = {b'II': '<', b'MM': '>'}.get(data[:2])
    if order is None or struct.unpack(order + 'H', data[2:4])[0] != 42:
        raise ValueError('not a TIFF file')
    off = struct.unpack(order + 'I', data[4:8])[0]
    n = struct.unpack(order + 'H', data[off:off + 2])[0]
    tags = {}
    for i in range(n):
        e = off + 2 + 12 * i
        tag, typ, count = struct.unpack(order + 'HHI', data[e:e + 8])
        if typ not in _TYPES:
            continue
        fmt, size = _TYPES[typ]
        raw = data[e + 8:e + 12] if size * count <= 4 else \
            data[struct.unpack(order + 'I', data[e + 8:e + 12])[0]:][:size * count]
        tags[tag] = list(struct.unpack(order + fmt * count, raw[:size * count]))
    return tags


def read_tiff(path):
    """Return (width, height, samples, predictor, rows) where rows are the
    still-differenced (or raw, predictor 1) bytes of every image row."""
    with open(path, 'rb') as f:
        data = f.read()
    t = _tags(data)
    w, h = t[256][0], t[257][0]
    spp = t.get(277, [1])[0]
    if any(b != 8 for b in t.get(258, [8])) or spp not in (3, 4):
        raise ValueError('only 8-bit RGB/RGBA TIFFs are supported')
    if t.get(284, [1])[0] != 1:
        raise ValueError('planar TIFFs are not supported')
    comp, pred = t.get(259, [1])[0], t.get(317, [1])[0]
    if comp not in (1, 8, 32946) or pred not in (1, 2):
        raise ValueError(f'TIFF compression {comp} / predictor {pred} not supported')
    pix = bytearray()
    for o, n in zip(t[273], t[279]):
        chunk = data[o:o + n]
        pix += zlib.decompress(chunk) if comp != 1 else chunk
    stride = w * spp
    if len(pix) < stride * h:
        raise ValueError('TIFF image data is short')
    return w, h, spp, pred, [bytes(pix[r * stride:(r + 1) * stride]) for r in range(h)]


def _to_rgba(row, spp, pred):
    """RGB rows get an opaque alpha byte per pixel (differenced alpha is 0
    after the first pixel, raw alpha is always 255)."""
    if spp == 4:
        return row
    w = len(row) // 3
    out = bytearray(w * 4)
    out[0::4], out[1::4], out[2::4] = row[0::3], row[1::3], row[2::3]
    out[3::4] = bytes([255]) * w if pred == 1 else bytes([255]) + bytes(w - 1)
    return bytes(out)


def _png(path, w, h, rows):
    def chunk(tag, body):
        return struct.pack('>I', len(body)) + tag + body + \
            struct.pack('>I', zlib.crc32(tag + body) & 0xffffffff)
    with open(path, 'wb') as f:
        f.write(b'\x89PNG\r\n\x1a\n'
                + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0))
                + chunk(b'IDAT', zlib.compress(b''.join(rows), 6))
                + chunk(b'IEND', b''))


def stitch(tiff_paths, out_png, gap=24):
    """Join the TIFFs left to right (top-aligned, transparent gap between
    them) into one RGBA PNG. Raises ValueError for TIFFs it can't read."""
    views = [read_tiff(p) for p in tiff_paths]
    if not views:
        raise ValueError('no images')
    height = max(v[1] for v in views)
    sub = views[0][3] == 2                   # differenced: write PNG "Sub" rows
    if any((v[3] == 2) != sub for v in views):
        raise ValueError('TIFFs mix predictors')
    gap = max(1, int(gap)) if len(views) > 1 else 0
    width = sum(v[0] for v in views) + gap * (len(views) - 1)
    blank = {}
    out_rows = []
    for r in range(height):
        parts = []
        last = (0, 0, 0, 0)                   # raw pixel left of the next segment
        for i, (w, h, spp, pred, rows) in enumerate(views):
            if i:
                g = gap * 4
                if sub:
                    first = bytes((-c) & 255 for c in last)   # step to transparent
                    parts.append(first + bytes(g - 4))
                else:
                    parts.append(bytes(g))
                last = (0, 0, 0, 0)
            seg = _to_rgba(rows[r], spp, pred) if r < h else blank.setdefault(w, bytes(w * 4))
            if sub and r < h:
                # This row's first pixel is stored raw; make it relative to `last`.
                seg = bytes((seg[c] - last[c]) & 255 for c in range(4)) + seg[4:]
                raw_end = tuple((last[c] + sum(seg[c::4])) & 255 for c in range(4))
            elif sub:                                 # padding below a shorter view
                seg = bytes((-c) & 255 for c in last) + seg[4:]
                raw_end = (0, 0, 0, 0)
            else:
                raw_end = tuple(seg[-4:])
            parts.append(seg)
            last = raw_end
        out_rows.append((b'\x01' if sub else b'\x00') + b''.join(parts))
    _png(out_png, width, height, out_rows)
    return width, height
