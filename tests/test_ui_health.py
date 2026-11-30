"""Run health in a real browser, on run logs a Mallard that judges its own course wrote: its `W-HEALTH-*` warnings
with when, what it judged and the docs that explain them; and a run whose heartbeats stopped, shown as stalled."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest

from mallard_gui.project import Project, RunRecord

from .conftest import FIXTURES
from .test_ui import layout_problems, open_app
from .ui.world import make_world, serve

pytestmark = pytest.mark.ui
sync_api = pytest.importorskip("playwright.sync_api")

RECORDED = FIXTURES / "health_run.jsonl"  # a run of Mallard's main (see the fixture's start record)


def records() -> list[dict[str, Any]]:
    return [json.loads(line) for line in RECORDED.read_text().splitlines()]


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    project, env = make_world(tmp_path_factory.mktemp("health"))
    runs = Project.open(project)
    for name, lines in (("health-1", records()), ("hung-1", hung())):
        run = project / "runs" / name
        run.mkdir(parents=True)
        (run / "mallard.jsonl").write_text("".join(json.dumps(r) + "\n" for r in lines))
        runs.save_run(RunRecord(name, home={"remote": "local", "directory": f"runs/{name}"}))
    with serve(project, env) as u:
        yield u


def hung() -> list[dict[str, Any]]:
    """The recorded run as it was at its second heartbeat, with nothing after: a run that stopped stepping."""
    out, beats = [], 0
    for r in records():
        out.append(r)
        beats += r["type"] == "heartbeat"
        if beats == 2:
            return out
    raise AssertionError("the recorded run has fewer than two heartbeats")


@pytest.fixture(scope="module")
def page(url: str) -> Iterator[Any]:
    with sync_api.sync_playwright() as p:
        browser, pg = open_app(p, "chromium", url)
        pg.click(".rail button[aria-label='Runs']")
        yield pg
        browser.close()


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_health_warnings_say_when_what_mallard_judged_and_link_its_docs(page: Any, theme: str) -> None:
    pg = page
    pg.evaluate(f"document.documentElement.dataset.theme = '{theme}'")
    pg.locator(".run-row:visible", has_text="health-1").click()
    warning = next(r for r in records() if str(r.get("code", "")).startswith("W-HEALTH-CFL-LIMIT"))
    row = pg.locator(".health .alert", has_text="W-HEALTH-CFL-LIMIT")
    row.wait_for()
    assert f"step {warning['step']:,}" in row.locator(".alert-where").inner_text()
    judged = row.locator(".alert-values").inner_text()
    assert f"cfl {warning['values']['cfl']:.3g}" in judged
    assert f"cfl_limit {warning['values']['cfl_limit']:.3g}" in judged
    assert row.locator(".alert-docs").get_attribute("title") == f"Open {warning['docs']}"
    assert pg.locator(".health .alert", has_text="W-HEALTH-STALL").count() == 1
    problems = layout_problems(pg)
    assert not problems, problems


def test_a_run_whose_heartbeats_stopped_is_stalled(page: Any) -> None:
    pg = page
    pg.locator(".run-row:visible", has_text="hung-1").click()
    pg.wait_for_selector(".pill.stalled")
    row = pg.locator(".health .alert", has_text="Stalled")
    assert "no heartbeat for" in row.locator(".alert-text").inner_text()
    last = [r for r in hung() if r["type"] == "heartbeat"][-1]
    assert f"step {last['step']:,}" in row.locator(".alert-where").inner_text()
