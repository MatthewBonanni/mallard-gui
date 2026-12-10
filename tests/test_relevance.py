"""Only the keys that apply: one test (`Session.irrelevant`) every page's keys pass, from Mallard's catalog (the types
that read a key, the key it is an alternative to) and a marked fallback where the catalog says nothing yet. A key
that does not apply is left out unless the input sets it, then shown with why."""

from __future__ import annotations

from pathlib import Path

from .test_inspector import rows, session


def probe(project: Path, entry: dict[str, object]) -> dict[str, dict[str, object]]:
    s = session(project)  # the captured general catalog describes the probe keys
    new = s.add_entry("probes", values=entry)
    s.case_catalog = None  # the case's own catalog lists every key a probe could read
    return rows(s, f"el:{new}", new)


def test_a_point_probe_shows_its_keys_and_not_those_of_other_geometries(cylinder_project: Path) -> None:
    """It once listed boundary, boundary_type, end, start, copies, moment_center, n_points and pivot too."""
    shown = probe(cylinder_project, {"name": "p", "type": "point", "point": [2.0, 0.0], "fields": ["P"]})
    assert {"name", "type", "point", "fields", "interval"} <= set(shown)
    hidden = {"boundary", "boundary_type", "region", "start", "end", "copies", "moment_center", "n_points", "pivot"}
    hidden |= {"angles", "center", "radius"}
    assert not hidden & set(shown), hidden & set(shown)


def test_a_line_probe_shows_its_ends_and_samples(cylinder_project: Path) -> None:
    shown = probe(cylinder_project, {"name": "l", "type": "line", "start": [1.0, 0.0], "end": [2.0, 0.0]})
    assert {"start", "end", "n_points"} <= set(shown)
    assert not {"point", "boundary", "region"} & set(shown)


def test_a_key_that_does_not_apply_but_is_set_still_shows_with_why(cylinder_project: Path) -> None:
    shown = probe(cylinder_project, {"name": "p", "type": "point", "point": [2.0, 0.0], "start": [1.0, 0.0]})
    assert shown["start"]["unread"] == "not read by a point entry"
    assert "does not apply" in str(shown["start"]["error"])
