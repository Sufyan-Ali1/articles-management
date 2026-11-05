"""Synchronize shared SEO configuration: python scripts/sync_publication.py PATH [--check]."""

import json
import sys
from pathlib import Path

source = Path(__file__).parents[1] / "app/publication.json"
target = Path(sys.argv[1]) / "src/lib/publication.json"
if "--check" in sys.argv:
    if json.loads(source.read_text()) != json.loads(target.read_text()):
        raise SystemExit("Publication configurations differ")
else:
    target.write_text(source.read_text())
