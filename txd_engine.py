import os
import shutil
import struct
from dataclasses import dataclass
from pathlib import Path

from PIL import Image
import numpy as np


class TxdError(Exception):
    pass


def u32(b, o):
    return struct.unpack_from("<I", b, o)[0]


def u16(b, o):
    return struct.unpack_from("<H", b, o)[0]


def p32(v):
    return struct.pack("<I", v)


STRUCT = 0x01
TEXTURE_NATIVE = 0x15
TEXTURE_DICTIONARY = 0x16
EXTENSION = 0x03
RW_VERSION = 0x1803FFFF


@dataclass
class Chunk:
    type: int
    version: int
    data: bytes

    def encode(self):
        return p32(self.type) + p32(len(self.data)) + p32(self.version) + self.data


def parse_chunks(data):
    out = []
    pos = 0
    n = len(data)
    while pos + 12 <= n:
        typ, size, version = struct.unpack_from("<III", data, pos)
        end = pos + 12 + size
        if end > n:
            raise TxdError(f"Invalid RenderWare chunk at 0x{pos:X}.")
        out.append(Chunk(typ, version, data[pos + 12:end]))
        pos = end
    if pos != n:
        raise TxdError("Trailing bytes found outside RenderWare chunks.")
    return out


def encode_chunks(chunks):
    return b"".join(c.encode() for c in chunks)


def read_native(c):
    children = parse_chunks(c.data)
    struct_chunk = next((x for x in children if x.type == STRUCT), None)
    if struct_chunk is None or len(struct_chunk.data) < 88:
        raise TxdError("Texture Native has no valid 88-byte GTA SA D3D9 header.")

    d = struct_chunk.data
    return {
        "children": children,
        "struct": struct_chunk,
        "raw": d,
        "platform": u32(d, 0),
        "filter_flags": u32(d, 4),
        "name": d[8:40].split(b"\0", 1)[0].decode("latin1", "replace"),
        "alpha_name": d[40:72].split(b"\0", 1)[0].decode("latin1", "replace"),
        "raster_format": u32(d, 72),
        "d3d_format": u32(d, 76),
        "width": u16(d, 80),
        "height": u16(d, 82),
        "depth": d[84],
        "levels": max(1, d[85]),
        "raster_type": d[86],
        "compression": d[87],
    }


def mip_dims(w, h, levels):
    for level in range(levels):
        yield max(1, w >> level), max(1, h >> level)


def dxt_size(w, h, fmt):
    blocks_w = max(1, (w + 3) // 4)
    blocks_h = max(1, (h + 3) // 4)
    return blocks_w * blocks_h * (8 if fmt == "DXT1" else 16)


def rgb565_to_rgb(v):
    v = int(v)
    return np.array([
        ((v >> 11) & 31) * 255.0 / 31.0,
        ((v >> 5) & 63) * 255.0 / 63.0,
        (v & 31) * 255.0 / 31.0,
    ], dtype=np.float64)


def rgb_to_565(rgb):
    r, g, b = [int(round(max(0.0, min(255.0, float(x))))) for x in rgb]
    return ((r * 31 // 255) << 11) | ((g * 63 // 255) << 5) | (b * 31 // 255)


def palette4(c0, c1):
    a = rgb565_to_rgb(c0)
    b = rgb565_to_rgb(c1)
    return np.array([a, b, (2.0 * a + b) / 3.0, (a + 2.0 * b) / 3.0], dtype=np.float64)


def palette4_float(a, b):
    return np.array([a, b, (2.0 * a + b) / 3.0, (a + 2.0 * b) / 3.0], dtype=np.float64)


def block_error(pixels, pal, indices):
    diff = pixels - pal[indices]
    return float(np.sum(diff * diff))


def initial_endpoint_candidates(pixels):
    candidates = []
    mn = pixels.min(axis=0)
    mx = pixels.max(axis=0)
    candidates.append((mx, mn))

    mean = pixels.mean(axis=0)
    centered = pixels - mean
    cov = centered.T @ centered
    try:
        vals, vecs = np.linalg.eigh(cov)
        direction = vecs[:, int(np.argmax(vals))]
        proj = centered @ direction
        candidates.append((mean + direction * proj.max(), mean + direction * proj.min()))
    except np.linalg.LinAlgError:
        pass

    a = pixels[np.argmin(np.sum((pixels - mn) ** 2, axis=1))]
    b = pixels[np.argmax(np.sum((pixels - mx) ** 2, axis=1))]
    for _ in range(4):
        da = np.sum((pixels - a) ** 2, axis=1)
        db = np.sum((pixels - b) ** 2, axis=1)
        mask = da <= db
        if mask.any():
            a = pixels[mask].mean(axis=0)
        if (~mask).any():
            b = pixels[~mask].mean(axis=0)
    candidates.append((a, b))

    axis = mx - mn
    length = float(np.linalg.norm(axis))
    if length > 1e-6:
        axis /= length
        candidates.append((mean + axis * (np.max(centered @ axis)), mean + axis * (np.min(centered @ axis))))
    return candidates


def refine_dxt1_pair(pixels, c0, c1, iterations=4):
    for _ in range(iterations):
        pal = palette4_float(c0, c1)
        diff = pixels[:, None, :] - pal[None, :, :]
        idx = np.argmin(np.sum(diff * diff, axis=2), axis=1)
        coeff = np.array([[1.0, 0.0], [0.0, 1.0], [2.0 / 3.0, 1.0 / 3.0], [1.0 / 3.0, 2.0 / 3.0]])
        A = coeff[idx]
        try:
            solved = np.linalg.solve(A.T @ A + np.eye(2) * 1e-8, A.T @ pixels)
            nc0, nc1 = solved[0], solved[1]
        except np.linalg.LinAlgError:
            nc0, nc1 = c0, c1
        if np.linalg.norm(nc0 - c0) + np.linalg.norm(nc1 - c1) < 0.01:
            c0, c1 = nc0, nc1
            break
        c0, c1 = nc0, nc1

    q0 = rgb_to_565(c0)
    q1 = rgb_to_565(c1)
    if q0 == q1:
        if q1 > 0:
            q1 -= 1
        else:
            q0 = min(0xFFFF, q0 + 1)
    if q0 < q1:
        q0, q1 = q1, q0
    pal = palette4(q0, q1)
    diff = pixels[:, None, :] - pal[None, :, :]
    idx = np.argmin(np.sum(diff * diff, axis=2), axis=1).astype(np.uint8)
    err = block_error(pixels, pal, idx)
    return err, q0, q1, idx


def compress_dxt1(img):
    px = np.asarray(img.convert("RGB"), dtype=np.float64)
    h, w, _ = px.shape
    out = bytearray()
    for by in range(0, h, 4):
        for bx in range(0, w, 4):
            block = np.empty((16, 3), dtype=np.float64)
            k = 0
            for y in range(4):
                yy = min(by + y, h - 1)
                for x in range(4):
                    xx = min(bx + x, w - 1)
                    block[k] = px[yy, xx]
                    k += 1
            best = None
            for e0, e1 in initial_endpoint_candidates(block):
                result = refine_dxt1_pair(block, e0, e1)
                if best is None or result[0] < best[0]:
                    best = result
            _, c0, c1, indices = best
            bits = 0
            for i, idx in enumerate(indices):
                bits |= int(idx) << (2 * i)
            out += struct.pack("<HHI", c0, c1, bits)
    return bytes(out)



def compress_dxt1_fast(img):
    """Faster DXT1 path for standalone PNG->TXD.

    Uses the same endpoint-refinement core but evaluates a compact candidate
    set, making large 1024/2048 textures practical while keeping standard DXT1.
    The replacement path above continues to use the higher-quality encoder.
    """
    px = np.asarray(img.convert("RGB"), dtype=np.float64)
    h, w, _ = px.shape
    out = bytearray()
    for by in range(0, h, 4):
        for bx in range(0, w, 4):
            block = np.empty((16, 3), dtype=np.float64)
            k = 0
            for y in range(4):
                yy = min(by + y, h - 1)
                for x in range(4):
                    xx = min(bx + x, w - 1)
                    block[k] = px[yy, xx]
                    k += 1
            mn = block.min(axis=0)
            mx = block.max(axis=0)
            mean = block.mean(axis=0)
            centered = block - mean
            try:
                cov = centered.T @ centered
                vals, vecs = np.linalg.eigh(cov)
                direction = vecs[:, int(np.argmax(vals))]
                proj = centered @ direction
                a = mean + direction * proj.max()
                b = mean + direction * proj.min()
            except np.linalg.LinAlgError:
                a, b = mx, mn
            r1 = refine_dxt1_pair(block, a, b, iterations=2)
            r2 = refine_dxt1_pair(block, mx, mn, iterations=2)
            best = r1 if r1[0] <= r2[0] else r2
            _, c0, c1, indices = best
            bits = 0
            for i, idx in enumerate(indices):
                bits |= int(idx) << (2 * i)
            out += struct.pack("<HHI", c0, c1, bits)
    return bytes(out)

def compress_dxt3(img, fast=False):
    px = img.convert("RGBA")
    w, h = px.size
    data = px.load()
    out = bytearray()
    for by in range(0, h, 4):
        for bx in range(0, w, 4):
            alpha_bits = 0
            block = []
            for y in range(4):
                for x in range(4):
                    xx = min(bx + x, w - 1); yy = min(by + y, h - 1)
                    r, g, b, a = data[xx, yy]
                    alpha_bits |= (a * 15 // 255) << (4 * (y * 4 + x))
                    block.append((r, g, b, a))
            out += alpha_bits.to_bytes(8, "little")
            rgb_img = Image.new("RGBA", (4, 4)); rgb_img.putdata(block)
            out += (compress_dxt1_fast(rgb_img) if fast else compress_dxt1(rgb_img))
    return bytes(out)


def compress_dxt5(img, fast=False):
    px = img.convert("RGBA")
    w, h = px.size
    data = px.load()
    out = bytearray()
    for by in range(0, h, 4):
        for bx in range(0, w, 4):
            block = []
            for y in range(4):
                for x in range(4):
                    xx = min(bx + x, w - 1); yy = min(by + y, h - 1)
                    block.append(data[xx, yy])
            amin = min(p[3] for p in block); amax = max(p[3] for p in block)
            if amax == amin: amax = min(255, amin + 1)
            ap = [amax, amin, (6*amax + amin)//7, (5*amax + 2*amin)//7, (4*amax + 3*amin)//7,
                  (3*amax + 4*amin)//7, (2*amax + 5*amin)//7, (amax + 6*amin)//7]
            bits = 0
            for i, p in enumerate(block):
                idx = min(range(8), key=lambda j: abs(p[3] - ap[j]))
                bits |= idx << (3 * i)
            out += bytes([amax, amin]) + bits.to_bytes(6, "little")
            rgb_img = Image.new("RGBA", (4, 4)); rgb_img.putdata(block)
            out += (compress_dxt1_fast(rgb_img) if fast else compress_dxt1(rgb_img))
    return bytes(out)


def encode_uncompressed(img, fmt):
    rgba = img.convert("RGBA")
    w, h = rgba.size; px = rgba.load(); out = bytearray()
    for y in range(h):
        for x in range(w):
            r, g, b, a = px[x, y]
            if fmt == "8888": out += bytes((b, g, r, a))
            elif fmt == "888": out += bytes((b, g, r))
            elif fmt == "565": out += struct.pack("<H", rgb_to_565((r, g, b)))
            elif fmt == "1555":
                v = ((1 if a >= 128 else 0) << 15) | ((r * 31 // 255) << 10) | ((g * 31 // 255) << 5) | (b * 31 // 255)
                out += struct.pack("<H", v)
            elif fmt == "4444":
                v = ((a * 15 // 255) << 12) | ((r * 15 // 255) << 8) | ((g * 15 // 255) << 4) | (b * 15 // 255)
                out += struct.pack("<H", v)
            else: raise TxdError(f"Unsupported uncompressed format {fmt}.")
    return bytes(out)


def encode_level(img, fmt):
    if fmt == "DXT1": return compress_dxt1(img)
    if fmt == "DXT3": return compress_dxt3(img)
    if fmt == "DXT5": return compress_dxt5(img)
    return encode_uncompressed(img, fmt)



def encode_level_fast(img, fmt):
    if fmt == "DXT1": return compress_dxt1_fast(img)
    if fmt == "DXT3": return compress_dxt3(img, fast=True)
    if fmt == "DXT5": return compress_dxt5(img, fast=True)
    return encode_uncompressed(img, fmt)


def format_from_native(n):
    f = n["d3d_format"]
    if f == 0x31545844: return "DXT1"
    if f in (0x33545844, 0x32545844): return "DXT3"
    if f in (0x35545844, 0x34545844): return "DXT5"
    base = n["raster_format"] & 0x0F00
    return {0x0500: "8888", 0x0600: "888", 0x0200: "565", 0x0100: "1555", 0x0300: "4444"}.get(base)


def resize_for_destination(image, width, height):
    if image.size == (width, height): return image.copy()
    return image.resize((width, height), Image.Resampling.LANCZOS)


def make_levels(image, count):
    levels = [image.copy()]
    if count <= 1: return levels
    for i in range(1, count):
        w = max(1, image.width >> i); h = max(1, image.height >> i)
        levels.append(image.resize((w, h), Image.Resampling.LANCZOS))
    return levels


def _expected_level_size(w, h, fmt):
    if fmt.startswith("DXT"): return dxt_size(w, h, fmt)
    return w * h * {"8888": 4, "888": 3, "565": 2, "1555": 2, "4444": 2}[fmt]


def replace_native(native_chunk, png_map, generate_mipmaps):
    n = read_native(native_chunk)
    key = n["name"].strip().lower()
    if key not in png_map: return native_chunk, False, None
    fmt = format_from_native(n)
    if fmt is None: raise TxdError(f"{n['name']}: unsupported D3D9 raster format 0x{n['d3d_format']:08X}.")
    if n["raster_format"] & 0x6000: raise TxdError(f"{n['name']}: paletted TXD textures are not supported for PNG replacement.")

    with Image.open(png_map[key]) as source: img = source.convert("RGBA")
    target_w, target_h = n["width"], n["height"]
    levels_count = n["levels"] if generate_mipmaps else 1
    img = resize_for_destination(img, target_w, target_h)
    levels = make_levels(img, levels_count)
    # Large textures are the main replacement bottleneck. Keep the exact
    # destination dimensions, format, mip count and Native structure, but use
    # the existing optimized DXT path for 512px+ textures. Small textures keep
    # the HQ encoder, so radar-sized replacements remain unchanged.
    use_fast_dxt = max(target_w, target_h) >= 512 and fmt.startswith("DXT")
    encoder = encode_level_fast if use_fast_dxt else encode_level
    encoded = [encoder(level, fmt) for level in levels]
    for (w, h), blob in zip(mip_dims(target_w, target_h, levels_count), encoded):
        expected = _expected_level_size(w, h, fmt)
        if len(blob) != expected: raise TxdError(f"{n['name']}: invalid encoded mip size {len(blob)} != {expected} for {w}x{h}.")

    raw = bytearray(n["raw"])
    payload = b"".join(p32(len(blob)) + blob for blob in encoded)
    new_struct = bytes(raw[:88]) + payload
    new_children = [Chunk(STRUCT, ch.version, new_struct) if ch.type == STRUCT else ch for ch in n["children"]]
    rebuilt = Chunk(TEXTURE_NATIVE, native_chunk.version, encode_chunks(new_children))
    detail = f"{n['name']} ({fmt}, {target_w}x{target_h}, {levels_count} mip level(s), HQ DXT encoder)"
    return rebuilt, True, detail


def _replace_in_chunks(chunks, png_map, generate_mipmaps, log=None):
    replaced = missing = errors = 0; rebuilt = []
    for c in chunks:
        if c.type == TEXTURE_NATIVE:
            try:
                n = read_native(c); key = n["name"].strip().lower()
                if key not in png_map:
                    missing += 1; rebuilt.append(c); continue
                nc, changed, desc = replace_native(c, png_map, generate_mipmaps)
                rebuilt.append(nc)
                if changed:
                    replaced += 1
                    if log: log(f"  [REPLACED] {desc} <- {png_map[key].name}")
            except Exception as e:
                errors += 1; rebuilt.append(c)
                if log:
                    name = ""
                    try: name = read_native(c)["name"]
                    except Exception: pass
                    log(f"  [SKIPPED] {name}: {e}")
            continue
        try: children = parse_chunks(c.data)
        except TxdError:
            rebuilt.append(c); continue
        if children:
            new_children, r, m, e = _replace_in_chunks(children, png_map, generate_mipmaps, log)
            rebuilt.append(Chunk(c.type, c.version, encode_chunks(new_children)))
            replaced += r; missing += m; errors += e
        else: rebuilt.append(c)
    return rebuilt, replaced, missing, errors


def replace_matching_textures(txd_path, png_files, output_path, backup_existing=True, generate_mipmaps=True, log=None):
    png_map = {p.stem.strip().lower(): p for p in png_files}
    data = Path(txd_path).read_bytes()
    chunks = parse_chunks(data)
    new_top, replaced, missing, errors = _replace_in_chunks(chunks, png_map, generate_mipmaps, log)
    output_path = Path(output_path); output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists() and backup_existing: shutil.copy2(output_path, output_path.with_suffix(output_path.suffix + ".bak"))
    output_path.write_bytes(encode_chunks(new_top))
    if log: log(f"  -> {output_path.name}: {replaced} replaced, {missing} not found, {errors} errors")
    return {"replaced": replaced, "missing": missing, "errors": errors}


def _next_pot(v):
    v = max(1, int(v))
    return 1 << (v - 1).bit_length()


def choose_safe_dimensions(w, h, max_size=2048):
    """Pick GTA-SA-friendly power-of-two dimensions, capped independently.
    For example, 1536x1536 becomes 2048x2048 rather than being reduced to 1024.
    """
    max_size = int(max_size)
    if max_size < 1 or (max_size & (max_size - 1)) != 0:
        raise TxdError("Maximum output size must be a power of two.")
    return min(_next_pot(w), max_size), min(_next_pot(h), max_size)


def _pad_texture_name(name):
    raw = name.encode("latin1", "replace")[:31]
    return raw + b"\0" * (32 - len(raw))


def _build_native_header(name, width, height, fmt, levels, filter_flags=None):
    d3d = {"DXT1": 0x31545844, "DXT3": 0x33545844, "DXT5": 0x35545844}[fmt]
    # GTA SA PC D3D9 raster format values used by shipped textures.
    # GTA SA PC uses the high 0x8000 raster-format bit when mipmaps are
    # physically stored in the native texture. This is critical: the game
    # expects the raster format to agree with the mip chain.
    base_raster = {"DXT1": 0x0200, "DXT3": 0x0300, "DXT5": 0x0500}[fmt]
    raster = base_raster | (0x8000 if levels > 1 else 0x0000)
    # Compression byte: bit0=alpha, bit3=compressed.
    compression = 0x08 | (0x01 if fmt in ("DXT3", "DXT5") else 0x00)
    # A stored mip chain must use a mip-aware filter mode. Otherwise tools
    # correctly report an invalid filtering mode because the sampler says not
    # to use the mip levels that are actually stored in the TXD.
    if filter_flags is None:
        # Match GTA SA PC shipped TXDs: linear filtering + wrap U/V for
        # stored mip chains; nearest + wrap U/V is also valid for 1-level
        # textures. Most importantly, do not claim a mip-aware sampler for
        # a texture that has no mip chain.
        filter_flags = 0x1102 if levels > 1 else 0x1101
    h = bytearray(88)
    struct.pack_into("<I", h, 0, 9)
    struct.pack_into("<I", h, 4, filter_flags)
    h[8:40] = _pad_texture_name(name)
    h[40:72] = b"\0" * 32
    struct.pack_into("<I", h, 72, raster)
    struct.pack_into("<I", h, 76, d3d)
    struct.pack_into("<H", h, 80, width)
    struct.pack_into("<H", h, 82, height)
    h[84] = 16
    h[85] = levels
    h[86] = 4
    h[87] = compression
    return bytes(h)


def create_txd_from_png(png_path, output_path, fmt="AUTO", max_size=2048, generate_mipmaps=True, log=None):
    """Create a standalone GTA SA PC TXD containing one PNG texture.

    AUTO uses DXT1 for fully opaque images and DXT5 when alpha is present.
    Dimensions are rounded up to power-of-two, capped at max_size. Full mip
    chain is generated by default.
    """
    png_path = Path(png_path); output_path = Path(output_path)
    if png_path.suffix.lower() != ".png": raise TxdError("Input file must be a PNG.")
    with Image.open(png_path) as src:
        rgba = src.convert("RGBA")
    has_alpha = np.asarray(rgba.getchannel("A")).min() < 255
    if fmt == "AUTO": fmt = "DXT5" if has_alpha else "DXT1"
    fmt = fmt.upper()
    if fmt not in ("DXT1", "DXT3", "DXT5"): raise TxdError("Standalone TXD format must be AUTO, DXT1, DXT3 or DXT5.")

    width, height = choose_safe_dimensions(*rgba.size, max_size=max_size)
    # Never create a zero-sized or non-POT texture.
    base = resize_for_destination(rgba, width, height)
    levels = make_levels(base, 1 + max(0, int(np.floor(np.log2(max(width, height))))) if generate_mipmaps else 1)
    blobs = [encode_level_fast(level, fmt) for level in levels]
    for (w, h), blob in zip(mip_dims(width, height, len(levels)), blobs):
        expected = dxt_size(w, h, fmt)
        if len(blob) != expected: raise TxdError(f"Encoded mip size mismatch at {w}x{h}: {len(blob)} != {expected}.")

    name = png_path.stem
    header = _build_native_header(name, width, height, fmt, len(levels))
    native_struct = header + b"".join(p32(len(blob)) + blob for blob in blobs)
    native = Chunk(TEXTURE_NATIVE, RW_VERSION, encode_chunks([
        Chunk(STRUCT, RW_VERSION, native_struct),
        Chunk(EXTENSION, RW_VERSION, b"")
    ]))
    txd_struct = Chunk(STRUCT, RW_VERSION, struct.pack("<HH", 1, 2))
    txd = Chunk(TEXTURE_DICTIONARY, RW_VERSION, encode_chunks([txd_struct, native, Chunk(EXTENSION, RW_VERSION, b"")]))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(txd.encode())

    # Parse back immediately to catch structural errors before the user gets it.
    verify = parse_chunks(output_path.read_bytes())
    if len(verify) != 1 or verify[0].type != TEXTURE_DICTIONARY:
        raise TxdError("Generated TXD failed structural verification.")
    natives = []
    def collect(chunks):
        for c in chunks:
            if c.type == TEXTURE_NATIVE: natives.append(read_native(c))
            try: children = parse_chunks(c.data)
            except TxdError: continue
            if children: collect(children)
    collect(verify)
    if len(natives) != 1 or natives[0]["name"].lower() != name.lower():
        raise TxdError("Generated TXD failed texture-name verification.")
    if log: log(f"[TXD CREATED] {output_path.name} | {name} | {fmt} | {width}x{height} | {len(levels)} mip(s)")
    return {"output": output_path, "name": name, "format": fmt, "width": width, "height": height, "levels": len(levels)}
