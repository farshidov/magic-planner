"""Rebuild with Python and fonttools[woff] 4.69.1. Ranges mirror fonts.css."""
from pathlib import Path
from fontTools import subset
from fontTools.ttLib import TTFont

base = Path(__file__).parent
source = base / "Estedad-Variable.woff2"
all_chars = set(TTFont(source).getBestCmap())
arabic = {c for c in all_chars if 0x600 <= c <= 0x8FF or 0x200C <= c <= 0x200F
          or 0xFB50 <= c <= 0xFDFF or 0xFE70 <= c <= 0xFEFF}
for name, chars in (("Arabic", arabic), ("Latin", all_chars - arabic)):
    target = base / f"Estedad-{name}.woff2"
    subset.main([str(source), "--flavor=woff2", "--layout-features=*",
                 "--unicodes=" + ",".join(f"{c:X}" for c in sorted(chars)),
                 "--output-file=" + str(target)])
    built = TTFont(target)
    assert set(built.getBestCmap()) == chars
    assert built["fvar"].axes[0].axisTag == "wght"
    assert target.stat().st_size < 80000
    print(name, len(chars), target.stat().st_size)
