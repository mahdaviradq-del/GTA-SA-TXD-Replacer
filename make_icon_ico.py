from pathlib import Path
import struct

# Build a real Windows multi-image ICO. Every size is an independent, size-optimized render derived from
# the original high-resolution artwork (icon_source.png).
SIZES = [16, 20, 24, 28, 32, 40, 48, 56, 64, 72, 80, 96, 128, 256]
ROOT = Path(__file__).resolve().parent
OUT = ROOT / "icon.ico"

entries = []
images = []
offset = 6 + 16 * len(SIZES)

for size in SIZES:
    path = ROOT / f"icon_{size}.png"
    if not path.exists():
        raise FileNotFoundError(path)
    data = path.read_bytes()
    width_byte = 0 if size == 256 else size
    height_byte = 0 if size == 256 else size
    entries.append(struct.pack(
        "<BBBBHHII",
        width_byte, height_byte, 0, 0,
        1, 32, len(data), offset
    ))
    images.append(data)
    offset += len(data)

with OUT.open("wb") as f:
    f.write(struct.pack("<HHH", 0, 1, len(SIZES)))
    for entry in entries:
        f.write(entry)
    for data in images:
        f.write(data)

print(f"Created {OUT.name} with {len(SIZES)} original-artwork sizes: {', '.join(map(str, SIZES))}")
