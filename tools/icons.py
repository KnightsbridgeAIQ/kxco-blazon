"""Rebuild python/kxco_blazon/icons.json.gz from the Phosphor icons.

    python tools/icons.py core-2.1.1.tgz

The archive is https://registry.npmjs.org/@phosphor-icons/core/-/core-2.1.1.tgz.
Logos of companies are left out: they are trademarks.
"""

import gzip
import hashlib
import json
import re
import sys
import tarfile
from pathlib import Path

SHA512 = "bf8011beb8a9e2a042226384e6b98f53294e10ae228840fd6722a372fcee7b3a8c6a24404821ca71122ebefc4bfedc2f2e991f9c438308e269e5d3387998a5c5"
STYLES = {"regular": "", "bold": "-bold", "fill": "-fill"}
OUT = Path(__file__).parents[1] / "python" / "kxco_blazon" / "icons.json.gz"
LICENCE = Path(__file__).parents[1] / "assets" / "LICENSE-Phosphor.txt"


def main() -> None:
    raw = Path(sys.argv[1]).read_bytes()
    if hashlib.sha512(raw).hexdigest() != SHA512:
        raise SystemExit("not the expected archive")
    with tarfile.open(sys.argv[1]) as archive:

        def read(name: str) -> str:
            member = archive.extractfile(f"package/{name}")
            assert member
            return member.read().decode("utf-8")

        icons = {}
        entry = re.compile(r'name: "([a-z0-9-]+)",.*?categories: \[(.*?)\].*?tags: \[(.*?)\]', re.S)
        for name, kinds, tags in entry.findall(read("dist/index.mjs")):
            if "BRAND" in kinds or name.endswith("-logo"):
                continue
            words = [t for t in re.findall(r'"([^"]*)"', tags) if not t.startswith("*")]
            one = {"tags": words}
            for style, ending in STYLES.items():
                svg = read(f"assets/{style}/{name}{ending}.svg")
                paths = re.findall(r'<path d="([^"]+)"/>', svg)
                plain = re.sub(r'<path d="M[^"]+"/>', "", svg)
                if 'viewBox="0 0 256 256"' not in svg or not paths or plain.count("<") != 2:
                    raise SystemExit(f"{name}: not just paths")
                one[style] = "".join(paths)
            icons[name] = one
        LICENCE.write_text(read("LICENSE"), "utf-8", newline="\n")
    data = json.dumps(icons, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    OUT.write_bytes(gzip.compress(data, 9, mtime=0))
    print(f"{len(icons)} icons, {OUT.stat().st_size >> 10} KB")


if __name__ == "__main__":
    main()
