"""What public text must not hold, for the tests that check it. A home-folder path is always checked. Any other word is
read from a list kept outside the repository, in the file `$CHATLMP_PRIVATE_WORDS` names (one word or phrase per line,
`#` starts a comment), so no public file spells them; with the variable unset, only the path is checked."""
from __future__ import annotations

import os
import re
from pathlib import Path

HOME_PATH = re.compile(r"/(?:Users|home)/[A-Za-z0-9._-]+")


def private_words() -> tuple[str, ...]:
    """The words of the list `$CHATLMP_PRIVATE_WORDS` names, lower-cased; () when it is unset."""
    name = os.environ.get("CHATLMP_PRIVATE_WORDS", "").strip()
    if not name:
        return ()
    lines = Path(name).expanduser().read_text(encoding="utf-8").splitlines()
    return tuple(w.strip().lower() for w in lines if w.strip() and not w.lstrip().startswith("#"))


def leaks(text: str) -> list[str]:
    """What `text` holds that public text must not: home-folder paths, then any listed word."""
    low = text.lower()
    return HOME_PATH.findall(text) + [w for w in private_words() if w in low]
