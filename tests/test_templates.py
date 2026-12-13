"""New Project from Mallard's own case templates: listed by `mallard list templates --format json`, created by
`mallard new`; a blank project too, and only that from a Mallard without the listing."""

from __future__ import annotations

import asyncio
import itertools
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from trame.app import get_server

from mallard_gui.mallard import Mallard, MallardError
from mallard_gui.session import Session
from mallard_gui.ui.app import App

from .conftest import FIXTURES, FakeMallard, fixture_json

_names = itertools.count()


def fake_mallard(tmp_path: Path, listing: str, new_status: int = 0) -> tuple[Mallard, Path]:
    """A `mallard` that prints `listing` for `list templates` and records the arguments of `new`."""
    log = tmp_path / "args"
    exe = tmp_path / "mallard"
    exe.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = list ]; then cat "{listing}"; exit 0; fi\n'
        f'echo "$PWD" "$@" > "{log}"\n'
        f'if [ {new_status} -ne 0 ]; then echo "error E-USAGE: mallard new: no template named $2" >&2; '
        f"exit {new_status}; fi\n"
        'mkdir -p "$3" && echo "[mesh]" > "$3/input.toml"\n'
    )
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return Mallard(exe), log


def test_templates_are_read_from_the_builds_listing(tmp_path: Path) -> None:
    mallard, _ = fake_mallard(tmp_path, str(FIXTURES / "templates.json"))
    data = mallard.templates()
    assert data is not None
    assert [g["name"] for g in data["groups"]][:2] == ["shocks", "axisymmetric"]
    sod = next(t for t in data["templates"] if t["name"] == "sod")
    assert (sod["dim"], sod["group"]) == (2, "shocks")


def test_a_build_without_the_listing_has_no_templates(tmp_path: Path) -> None:
    text = tmp_path / "text"
    text.write_text("Templates (mallard new <template> [directory]):\n  sod  2D  Sod shock tube\n")
    assert fake_mallard(tmp_path, str(text))[0].templates() is None


def test_a_case_is_made_by_mallard_new_in_the_chosen_directory(tmp_path: Path) -> None:
    mallard, log = fake_mallard(tmp_path, str(FIXTURES / "templates.json"))
    target = tmp_path / "cases" / "tube"
    target.parent.mkdir()
    assert mallard.new_case("sod", target, quick=True) == target / "input.toml"
    assert log.read_text().split() == [str(target.parent.resolve()), "new", "sod", "tube", "--quick"]
    assert (target / "input.toml").is_file()


def test_mallard_new_failing_says_why(tmp_path: Path) -> None:
    mallard, _ = fake_mallard(tmp_path, str(FIXTURES / "templates.json"), new_status=2)
    with pytest.raises(MallardError, match="no template named nope"):
        mallard.new_case("nope", tmp_path / "x")


def test_a_real_mallard_lists_its_templates_and_makes_one(real_mallard: Mallard, tmp_path: Path) -> None:
    data = real_mallard.templates()
    if data is None:
        pytest.skip("a mallard without list templates --format json")
    assert any(t["name"] == "sod" for t in data["templates"])
    path = real_mallard.new_case("sod", tmp_path / "tube", quick=True)
    assert path == tmp_path / "tube" / "input.toml" and "[physics]" in path.read_text()
    assert (tmp_path / "tube" / "run.sh").is_file()


# The New Project dialog


class TemplateMallard(FakeMallard):
    def __init__(self, listing: bool = True) -> None:
        super().__init__()
        self.listing = listing
        self.made: list[tuple[str, Path, bool]] = []

    def templates(self) -> dict[str, Any] | None:
        return fixture if self.listing else None

    def new_case(self, template: str, directory: Path, quick: bool = False) -> Path:
        self.made.append((template, directory, quick))
        directory.mkdir(parents=True)
        (directory / "input.toml").write_text("[mesh]\n")
        return directory / "input.toml"


fixture: dict[str, Any] = fixture_json("templates.json")


@pytest.fixture
def loop() -> Iterator[asyncio.AbstractEventLoop]:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    yield loop
    for task in asyncio.all_tasks(loop):
        task.cancel()
    loop.run_until_complete(asyncio.sleep(0))
    loop.close()
    asyncio.set_event_loop(None)


def make_app(project: Path, mallard: FakeMallard) -> tuple[App, list[Path]]:
    server = get_server(f"tmpl-{next(_names)}", client_type="vue3")
    app = App(Session(project, mallard), server)  # type: ignore[arg-type]
    app.ctrl.view_update = lambda: None
    opened: list[Path] = []
    app.document._leave_to = opened.append  # type: ignore[method-assign,assignment]
    return app, opened


def test_new_project_offers_a_blank_project_and_each_template_by_group(
    cylinder_project: Path, loop: asyncio.AbstractEventLoop
) -> None:
    app, _ = make_app(cylinder_project, TemplateMallard())
    app.document.command("new_project")
    dialog = app.state.doc_templates
    assert dialog["open"] and dialog["selected"] == ""
    assert dialog["groups"][0]["templates"][0]["name"] == ""  # Blank project, first and chosen
    titles = [g["title"] for g in dialog["groups"][1:]]
    assert titles[0] == "Shocks and compressible flow" and len(titles) == len(fixture["groups"])
    sod = dialog["groups"][1]["templates"][0]
    assert (sod["name"], sod["dim"], sod["cost"]) == ("sod", 2, "800 cells, about a second on 4 threads")
    three = next(t for g in dialog["groups"] for t in g["templates"] if t["name"] == "explosion_3d")
    assert "mallard3d" in three["note"]  # not installed next to this Mallard


def test_a_template_is_made_by_mallard_new_where_the_user_chooses(
    cylinder_project: Path, loop: asyncio.AbstractEventLoop, tmp_path_factory: pytest.TempPathFactory
) -> None:
    mallard = TemplateMallard()
    app, opened = make_app(cylinder_project, mallard)
    app.document.command("new_project")
    app.document.pick_template("sod", True)
    assert not app.state.doc_templates["open"]
    req = app.state.path_request
    assert (req["kind"], req["name"]) == ("new_project", "sod")
    target = tmp_path_factory.mktemp("cases") / "tube"
    app.paths.reply(req["seq"], str(target))
    assert mallard.made == [("sod", target, True)]
    assert opened == [target / "input.toml"]


def test_a_blank_project_is_still_written_by_the_gui(
    cylinder_project: Path, loop: asyncio.AbstractEventLoop, tmp_path_factory: pytest.TempPathFactory
) -> None:
    mallard = TemplateMallard()
    app, opened = make_app(cylinder_project, mallard)
    app.document.command("new_project")
    app.document.pick_template("", False)
    req = app.state.path_request
    assert req["name"] == "new-case"
    target = tmp_path_factory.mktemp("cases") / "blank"
    app.paths.reply(req["seq"], str(target))
    assert not mallard.made and opened == [target / "input.toml"]
    assert "[physics]" in (target / "input.toml").read_text()


def test_mallard_new_failing_shows_its_error(
    cylinder_project: Path, loop: asyncio.AbstractEventLoop, tmp_path_factory: pytest.TempPathFactory
) -> None:
    mallard = TemplateMallard()

    def fail(template: str, directory: Path, quick: bool = False) -> Path:
        raise MallardError(f"{directory}/ exists and is not empty")

    mallard.new_case = fail  # type: ignore[method-assign]
    app, opened = make_app(cylinder_project, mallard)
    app.document.command("new_project")
    app.document.pick_template("sod", False)
    app.paths.reply(app.state.path_request["seq"], str(tmp_path_factory.mktemp("cases")))
    assert not opened and "not empty" in app.state.doc_error


def test_a_mallard_without_templates_asks_for_the_directory_at_once(
    cylinder_project: Path, loop: asyncio.AbstractEventLoop
) -> None:
    app, _ = make_app(cylinder_project, TemplateMallard(listing=False))
    app.document.command("new_project")
    assert not app.state.doc_templates["open"]
    assert (app.state.path_request["kind"], app.state.path_request["name"]) == ("new_project", "new-case")
