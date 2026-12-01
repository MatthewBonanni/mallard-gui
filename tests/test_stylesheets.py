"""The app's stylesheets as text: a block pasted twice, or into the middle of another rule's selector (a merge that went
wrong in launch.css), styles nothing it should and breaks the rule it landed in, with no visible error."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest

SHEETS = sorted((Path(__file__).parents[1] / "src" / "mallard_gui" / "assets").glob("*.css"))


@pytest.mark.parametrize("sheet", SHEETS, ids=lambda p: p.name)
def test_no_rule_is_written_twice_or_split_by_a_comment(sheet: Path) -> None:
    text = sheet.read_text()
    split = [line for line in text.splitlines() if re.match(r"[^/]*[^;{}\s]\s*/\*", line)]
    assert not split, split
    flat = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    rules = Counter(
        (" ".join(sel.split()), " ".join(body.split())) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", flat)
    )
    assert not [rule for rule, n in rules.items() if n > 1]
