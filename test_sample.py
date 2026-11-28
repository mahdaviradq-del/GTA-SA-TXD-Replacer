from pathlib import Path
import tempfile
from txd_engine import replace_matching_textures, parse_chunks, read_native, TEXTURE_NATIVE, STRUCT

ROOT = Path(__file__).resolve().parent.parent.parent
txd = ROOT / "freeways3_sfse.txd"
png = ROOT / "ws_freeway3.png"

if not txd.exists() or not png.exists():
    print("Sample files not found next to the project archive.")
    raise SystemExit(0)

out = Path(tempfile.mkdtemp()) / "freeways3_sfse.txd"
res = replace_matching_textures(txd, [png], out, backup_existing=False, generate_mipmaps=True, log=print)
print(res)
print("Output:", out)
