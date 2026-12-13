"""Updates in the page: the check at launch and then daily (update.py decides when, and how this GUI was
installed), Check for Updates from the menu, the About box and Settings, and Restart to Update.

A check at launch says nothing unless it finds an update, which a card in the corner offers. A check the user
asks for always answers, in a dialog: up to date, the update and how it installs, or why it failed and the
command that updates by hand. The desktop app's frozen server asks the shell, whose updater replaces the app."""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any

from trame.widgets import html

from .. import __version__
from ..update import Status, Updater

if TYPE_CHECKING:
    from .app import App

LAUNCH_DELAY = 10.0  # after the page has loaded and checked its case
POLL = 3600.0  # due() allows one check a day; this is how often it is asked


def checked_text(when: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(when)) if when else "never"


class UpdatePanel:
    def __init__(self, app: App, updater: Updater | None = None) -> None:
        self.app = app
        self.state = app.state
        self.updater = updater or Updater(app.settings_page.settings)
        self.busy = False
        self.state.upd = self._summary()
        self.state.upd_dialog = {}
        self.state.upd_card = {}
        app.server.trigger("upd_check")(self.check_now)
        app.server.trigger("upd_restart")(self.restart)

    def _summary(self, **extra: Any) -> dict[str, Any]:
        kind = self.updater.channel.kind
        return {
            "version": f"Mallard GUI {__version__}" + (" (development build)" if kind == "development" else ""),
            "checked": checked_text(self.updater.last_checked()),
            "busy": self.busy,
            **extra,
        }

    @property
    def _desktop(self) -> bool:
        return self.updater.channel.kind == "desktop"

    # Checking

    def start(self) -> None:
        """The automatic check: after the launch has settled, then whenever a day has passed."""
        self._spawn(self._loop())

    async def _loop(self) -> None:
        await asyncio.sleep(LAUNCH_DELAY)
        while True:
            if self.updater.due() and not self.busy:
                await self.check(manual=False)
            await asyncio.sleep(POLL)

    def start_if_due(self) -> None:
        """Updates were turned on: check now if a day has passed."""
        if self.updater.due() and not self.busy:
            self._spawn(self.check(manual=False))

    def check_now(self) -> None:
        self._spawn(self.check(manual=True))

    async def check(self, manual: bool) -> None:
        if self.busy:
            return
        self._busy(True)
        if self._desktop:
            if not self.state.doc_shell:
                status = Status("error", message="This server updates with the desktop app it came with.", show=manual)
                self._busy(False)
                self.present(status, manual)
                return
            self.app.document.shell_call("checkUpdates", [manual], self.shell_checked, manual)
            return
        status = await asyncio.to_thread(self.updater.check, manual)
        self._busy(False)
        self.present(status, manual)

    def shell_checked(self, manual: bool, result: Any, error: str) -> None:
        """The desktop shell's answer: {status: current | available | error, version, message}."""
        self._busy(False)
        r = result if isinstance(result, dict) else {}
        kind, version = str(r.get("status") or "error"), str(r.get("version") or "")
        if kind in ("current", "available"):
            self.updater.record(version or __version__, requested=manual)
        if kind == "current":
            status = Status(kind, __version__, f"Mallard GUI {__version__} is up to date.", show=manual)
        elif kind == "available":
            status = Status(
                kind,
                version,
                f"Updating to Mallard GUI {version}… it installs when Mallard quits; restart to finish now.",
                can_install=True,
            )
        else:
            why = error or str(r.get("message") or "the desktop app did not answer")
            status = Status("error", message=f"Could not check for updates: {why}", show=manual)
        self.present(status, manual)

    def present(self, status: Status, manual: bool) -> None:
        with self.state:
            self.state.upd = self._summary(status=status.kind, message=status.message)
            by_hand = status.kind in ("error", "available") and not status.can_install
            if manual:
                self.state.upd_card = {}
                self.state.upd_dialog = {
                    "open": True,
                    "title": TITLES.get(status.kind, "Software Update"),
                    "body": status.message,
                    "command": status.command if by_hand else "",
                    "install": status.can_install,
                }
            elif status.show and status.can_install:
                self.state.upd_card = {"open": True, "title": f"Mallard GUI {status.version} is available"}

    # Installing

    def restart(self) -> None:
        """Restart to Update, once unsaved edits are saved or let go."""
        self.state.upd_dialog = {}
        self.state.upd_card = {}
        self.app.document.guard("update")

    def apply(self) -> None:
        if self._desktop:
            self.app.document.shell_call("restartToUpdate", [], self._restart_failed)
            return
        self._spawn(self._install())

    async def _install(self) -> None:
        self._busy(True)
        with self.state:
            self.state.doc_busy = "Installing the update…"
        status = await asyncio.to_thread(self.updater.install)
        with self.state:
            self.state.doc_busy = ""
        self._busy(False)
        if status.kind == "installed":
            self.app.document.reopen()
        else:
            self.present(status, manual=True)

    def _restart_failed(self, _: Any, result: Any, error: str) -> None:
        if error:
            self.present(Status("error", message=f"Could not update: {error}"), manual=True)

    def _busy(self, busy: bool) -> None:
        self.busy = busy
        with self.state:
            self.state.upd = {**self.state.upd, "busy": busy}

    def _spawn(self, coro: Any) -> None:
        future = asyncio.ensure_future(coro)
        self.app._tasks.add(future)
        future.add_done_callback(self.app._tasks.discard)

    # Layout

    def check_button(self, classes: str = "btn") -> None:
        html.Button(
            "{{ upd.busy ? 'Checking…' : 'Check for Updates' }}",
            classes=classes,
            disabled=("upd.busy",),
            click="trigger('upd_check')",
        )

    def layout(self) -> None:
        with html.Div(classes="modal-scrim upd-dialog", v_if="upd_dialog.open", click_self="upd_dialog = {}"):
            with html.Div(classes="modal doc-dialog", role="dialog", aria_label=("upd_dialog.title",)):
                with html.Div(classes="doc-dialog-body"):
                    html.Img(src="mallard_gui/logo@2x.png", alt="", classes="doc-dialog-icon")
                    with html.Div(classes="upd-text"):
                        html.Div("{{ upd_dialog.title }}", classes="doc-dialog-title")
                        html.Div("{{ upd_dialog.body }}", classes="upd-body")
                        with html.Template(v_if="upd_dialog.command"):
                            html.Div("Update by hand in a terminal:", classes="muted")
                            html.Code("{{ upd_dialog.command }}", classes="mono upd-command")
                with html.Div(classes="actions doc-dialog-actions"):
                    html.Button("Later", classes="btn", v_if="upd_dialog.install", click="upd_dialog = {}")
                    html.Button(
                        "Restart to Update",
                        classes="btn primary",
                        v_if="upd_dialog.install",
                        click="trigger('upd_restart')",
                    )
                    html.Button("OK", classes="btn primary", v_if="!upd_dialog.install", click="upd_dialog = {}")
        with html.Div(classes="upd-card", v_if="upd_card.open", role="status"):
            html.Img(src="mallard_gui/logo@2x.png", alt="", classes="upd-card-icon")
            with html.Div(classes="upd-card-text"):
                html.Div("{{ upd_card.title }}", classes="upd-card-title")
                html.Div("{{ upd.message }}", classes="upd-card-body")
                with html.Div(classes="upd-card-actions"):
                    html.Button("Later", classes="btn", click="upd_card = {}")
                    html.Button("Restart to Update", classes="btn primary", click="trigger('upd_restart')")


TITLES = {
    "current": "Mallard GUI is up to date",
    "available": "Software Update",
    "installed": "Software Update",
    "development": "Development build",
    "error": "Could not update",
}
