"""The Claude Code plugin's metadata (`.claude-plugin/`) describes the public core, which is market-neutral: a market's
cases and commands come from a plug-in package (docs/extending.md "Plug-ins"), so neither file may describe the
product as one market's studio or tag it with a market. The author fields are not checked here."""
import json
import re
from pathlib import Path

COMPONENT = "product"  # tests/components.py
ROOT = Path(__file__).resolve().parents[1]
MARKETS = re.compile(r"\b(ercot|pjm|miso|spp|caiso|nyiso|ieso)\b", re.I)


def test_the_plugin_metadata_names_no_market():
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    texts = [plugin["description"], *plugin.get("keywords", []), market["metadata"]["description"]]
    for p in market["plugins"]:
        texts += [p["description"], *p.get("tags", [])]
    named = [t for t in texts if MARKETS.search(t)]
    assert not named, named
