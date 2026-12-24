"""Textual dashboard. A thin view over the shared Store: no orchestration logic lives here."""
from __future__ import annotations

import asyncio
import json
import time

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import DataTable, Footer, Header, Input, RichLog, Static, TabbedContent, TabPane

from hybriddev.config.settings import Config
from hybriddev.core.proc import run_capture
from hybriddev.core.service import add_instruction, pause_task, reassign_task, unpause_task
from hybriddev.orchestration.orchestrator import Orchestrator
from hybriddev.storage.db import Store

STATE_STYLE = {"SUCCEEDED": "green", "FAILED": "bold red", "RUNNING": "cyan", "WAITING_APPROVAL": "yellow",
               "WAITING_QUOTA": "magenta", "PAUSED": "dim", "INTERRUPTED": "red", "CANCELLED": "dim", "READY": "white"}


class TextModal(ModalScreen[None]):
    BINDINGS = [Binding("escape,q", "dismiss", "Close")]

    def __init__(self, title: str, body: str):
        super().__init__()
        self.title_text, self.body = title, body

    def compose(self) -> ComposeResult:
        with Vertical(id="modal"):
            yield Static(self.title_text, id="modal-title")
            log = RichLog(wrap=False, highlight=False, id="modal-log")
            yield log

    def on_mount(self) -> None:
        self.query_one("#modal-log", RichLog).write(Text(self.body))


class InstructionModal(ModalScreen[str | None]):
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def compose(self) -> ComposeResult:
        with Vertical(id="modal"):
            yield Static("Instruction for the selected task (Enter to send, Esc to cancel)")
            yield Input(placeholder="e.g. use the existing logger instead of print", id="instr")

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Input.Submitted)
    def submit(self, ev: Input.Submitted) -> None:
        self.dismiss(ev.value.strip() or None)


class HybridDashboard(App):
    TITLE = "HybridDev"
    CSS = """
    #left {width: 34; border: round $primary;}
    #center {border: round $primary;}
    #detail {height: 11; border: round $secondary; padding: 0 1;}
    #bottom {height: 14;}
    #modal {width: 90%; height: 80%; border: thick $primary; background: $surface; padding: 1;}
    #modal-log {height: 1fr;}
    DataTable {height: 1fr;}
    """
    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("a", "approve", "Approve"),
        Binding("r", "reject", "Reject"),
        Binding("p", "toggle_pause", "Pause/Resume"),
        Binding("c", "cancel", "Cancel"),
        Binding("g", "reassign", "Reassign"),
        Binding("d", "diff", "Diff"),
        Binding("i", "instruct", "Instruct"),
        Binding("l", "logs", "Logs"),
        Binding("s", "next_project", "Next project"),
    ]

    def __init__(self, store: Store, cfg: Config, orchestrator: Orchestrator | None = None, with_scheduler: bool = False):
        super().__init__()
        self.store, self.cfg, self.orch, self.with_scheduler = store, cfg, orchestrator, with_scheduler
        self.run_id: str | None = None
        self.project_filter: str | None = None
        self.last_seq = 0
        self.last_notif = 0
        self.status_line = ""
        self._booted = False

    # ---------- layout ----------
    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal():
            with Vertical(id="left"):
                yield Static("Runs", classes="title")
                yield DataTable(id="runs", cursor_type="row")
            with Vertical(id="center"):
                yield Static("Tasks", classes="title")
                yield DataTable(id="tasks", cursor_type="row")
                yield Static("", id="detail")
        with TabbedContent(id="bottom"):
            with TabPane("Live log", id="tab-log"):
                yield RichLog(id="log", wrap=True, max_lines=2000)
            with TabPane("Approvals", id="tab-appr"):
                yield DataTable(id="approvals", cursor_type="row")
            with TabPane("Providers", id="tab-prov"):
                yield DataTable(id="providers", cursor_type="row")
            with TabPane("Models", id="tab-models"):
                yield DataTable(id="models", cursor_type="row")
            with TabPane("Quota", id="tab-quota"):
                yield DataTable(id="quota", cursor_type="row")
            with TabPane("Analytics", id="tab-stats"):
                yield DataTable(id="stats", cursor_type="row")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#runs", DataTable).add_columns("run", "project", "mode", "progress")
        self.query_one("#tasks", DataTable).add_columns("key", "state", "provider", "try", "deps")
        self.query_one("#approvals", DataTable).add_columns("id", "task", "action", "risk", "status", "description")
        self.query_one("#providers", DataTable).add_columns("provider", "installed", "execution", "status", "notes")
        self.query_one("#models", DataTable).add_columns("provider", "model", "pricing", "qualified", "experimental", "enabled", "reliability", "cooldown")
        self.query_one("#quota", DataTable).add_columns("provider", "available", "reason", "confirmed by provider")
        self.query_one("#stats", DataTable).add_columns("provider", "category", "n", "weighted verified success", "avg s")
        self.refresh_all()
        self.set_interval(1.0, self.refresh_all)
        if self.with_scheduler and self.orch:
            self.run_scheduler()

    @work(exclusive=True, group="scheduler")
    async def run_scheduler(self) -> None:
        assert self.orch
        await self.orch.start()
        while True:
            await self.orch.tick()
            await asyncio.sleep(0.5)

    # ---------- data refresh ----------
    @staticmethod
    def _fill(table: DataTable, rows: list[tuple[str, tuple]]) -> None:
        cur_key = None
        if table.row_count and table.cursor_row is not None and table.cursor_row < table.row_count:
            try:
                cur_key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
            except Exception:
                cur_key = None
        table.clear()
        for key, cells in rows:
            table.add_row(*cells, key=key)
        if cur_key is not None:
            for i, (k, _) in enumerate(rows):
                if k == cur_key:
                    table.move_cursor(row=i)
                    break

    def refresh_all(self) -> None:
        st = self.store
        runs = []
        for r in st.q("SELECT r.id, p.name, p.id pid, r.mode FROM runs r JOIN projects p ON p.id=r.project_id ORDER BY r.created_at DESC LIMIT 50"):
            if self.project_filter and r["pid"] != self.project_filter:
                continue
            c = {x["state"]: x["n"] for x in st.q("SELECT state, COUNT(*) n FROM tasks WHERE run_id=? GROUP BY state", (r["id"],))}
            done, total = c.get("SUCCEEDED", 0), sum(c.values())
            runs.append((r["id"], (r["id"], r["name"], r["mode"], f"{done}/{total}")))
        self._fill(self.query_one("#runs", DataTable), runs)
        if self.run_id is None and runs:
            self.run_id = runs[0][0]
        trows = []
        if self.run_id:
            for t in st.q("SELECT * FROM tasks WHERE run_id=? ORDER BY seq", (self.run_id,)):
                deps = ",".join(st.task(d)["key"] for d in st.deps(t["id"]))
                trows.append((t["id"], (t["key"], Text(t["state"], style=STATE_STYLE.get(t["state"], "")),
                                        t["assigned_provider"] or "-", str(t["attempts"]), deps or "-")))
        self._fill(self.query_one("#tasks", DataTable), trows)
        self._fill(self.query_one("#approvals", DataTable), [
            (a["id"], (a["id"], a["task_id"] or "-", a["action"], a["risk"] or "-", a["status"], (a["description"] or "")[:70]))
            for a in st.q("SELECT * FROM approvals ORDER BY status='PENDING' DESC, created_at DESC LIMIT 50")])
        caps = self.orch.caps if self.orch else {}
        self._fill(self.query_one("#providers", DataTable), [
            (k, (k, str(v.installed), v.execution, v.status, "; ".join(v.notes)[:80])) for k, v in caps.items()])
        now = time.time()
        model_rows = []
        for m in st.q("SELECT * FROM model_registry ORDER BY provider, model"):
            until = m["rate_limited_until"]
            cooldown = "-" if not until or until <= now else f"{int(until - now)}s"
            model_rows.append((f"{m['provider']}/{m['model']}", (
                m["provider"], m["model"], m["pricing_status"], "yes" if m["qualified"] else "no",
                "yes" if m["experimental"] else "no", "yes" if m["enabled"] else "no",
                "-" if m["reliability"] is None else f"{m['reliability']:.2f}", cooldown)))
        self._fill(self.query_one("#models", DataTable), model_rows)
        from hybriddev.orchestration.router import active_brain
        from hybriddev.quota.manager import QuotaManager
        brain = active_brain(self.store, self.cfg, caps, self.orch.quota if self.orch else QuotaManager(self.store))
        qrows = []
        for r in st.q("SELECT provider, kind, until, MAX(id) FROM quota_obs GROUP BY provider"):
            avail = r["until"] is not None and r["until"] <= now and r["kind"] != "auth_required"
            qrows.append((r["provider"], (r["provider"], "yes (cooldown over)" if avail else "no", r["kind"], "no (local signal only)")))
        self._fill(self.query_one("#quota", DataTable), qrows)
        self._fill(self.query_one("#stats", DataTable), [
            (f"{r['provider']}/{r['category']}", (r["provider"], r["category"], str(r["n"]),
                                                   f"{r['success'] / r['total']:.2f}", f"{(r['avg_duration'] or 0):.1f}"))
            for r in st.q("SELECT * FROM provider_stats")])
        log = self.query_one("#log", RichLog)
        for e in st.events_after(self.last_seq, limit=200):
            self.last_seq = e["seq"]
            if e["kind"] == "task.state":
                p = e["payload"]
                log.write(f"[{e['seq']}] {e['task_id']}: {p['from']} -> {p['to']}  {p.get('reason', '')}")
            else:
                log.write(f"[{e['seq']}] {e['kind']} {e['task_id'] or ''} {json.dumps(e['payload'])[:140]}")
        for n in st.q("SELECT * FROM notifications WHERE id>? ORDER BY id", (self.last_notif,)):
            self.last_notif = n["id"]
            if self._booted:  # don't replay history as toasts on startup
                self.notify(n["title"], severity="warning" if n["kind"] in ("task_failed", "quota", "auth_required", "merge_conflict") else "information")
        self._booted = True
        self.update_detail()
        brain_label = brain["provider"] or "none"
        self.sub_title = (f"{len(runs)} runs | brain: {brain_label} | {time.strftime('%H:%M:%S')}"
                          + (f" | {self.status_line}" if self.status_line else ""))

    # ---------- selection helpers ----------
    def _selected(self, table_id: str) -> str | None:
        t = self.query_one(table_id, DataTable)
        if not t.row_count or t.cursor_row is None or t.cursor_row >= t.row_count:
            return None
        return t.coordinate_to_cell_key(t.cursor_coordinate).row_key.value

    @property
    def task_id(self) -> str | None:
        return self._selected("#tasks")

    def update_detail(self) -> None:
        d = self.query_one("#detail", Static)
        tid = self.task_id
        if not tid:
            d.update("No task selected")
            return
        t = self.store.task(tid)
        spec = json.loads(t["spec"])
        lines = [f"{spec['title']}  [{t['state']}]  risk={spec['risk']} complexity={spec['complexity']} scope={','.join(spec['write_scope'])}"]
        r = self.store.one("SELECT provider, explanation FROM routing_decisions WHERE task_id=? ORDER BY id DESC LIMIT 1", (tid,))
        if r:
            ex = json.loads(r["explanation"])
            lines.append("route: " + " | ".join(ex[-2:])[:200])
        for v in self.store.q("SELECT command,status FROM verification_results WHERE task_id=? ORDER BY id DESC LIMIT 3", (tid,)):
            lines.append(f"verify {v['status']}: {' '.join(json.loads(v['command']))}")
        rv = self.store.one("SELECT provider, verdict, findings FROM reviews WHERE task_id=? ORDER BY id DESC LIMIT 1", (tid,))
        if rv:
            fs = json.loads(rv["findings"] or "{}").get("findings", [])
            lines.append(f"review by {rv['provider'] or '-'}: {rv['verdict']}" + (f" - {fs[0][:90]}" if fs else ""))
        last = self.store.one("SELECT reason FROM transitions WHERE task_id=? ORDER BY id DESC LIMIT 1", (tid,))
        if last and last["reason"]:
            lines.append("last: " + last["reason"][:180])
        d.update("\n".join(lines))

    @on(DataTable.RowHighlighted, "#runs")
    def _run_hl(self, ev: DataTable.RowHighlighted) -> None:
        if ev.row_key and ev.row_key.value and ev.row_key.value != self.run_id:
            self.run_id = ev.row_key.value
            self.refresh_all()

    @on(DataTable.RowHighlighted, "#tasks")
    def _task_hl(self, ev: DataTable.RowHighlighted) -> None:
        self.update_detail()

    def _say(self, msg: str) -> None:
        self.status_line = msg
        self.notify(msg)
        self.refresh_all()

    # ---------- actions ----------
    def _decide(self, ok: bool) -> None:
        aid = self._selected("#approvals")
        if not aid:
            return self._say("no approval selected (open the Approvals tab)")
        try:
            self.store.decide_approval(aid, ok, "tui-user")
            self._say(f"{'approved' if ok else 'rejected'} {aid}")
        except ValueError as e:
            self._say(str(e))

    def action_approve(self) -> None:
        self._decide(True)

    def action_reject(self) -> None:
        self._decide(False)

    def action_toggle_pause(self) -> None:
        tid = self.task_id
        if not tid:
            return self._say("no task selected")
        self._say(unpause_task(self.store, tid) if self.store.task(tid)["state"] == "PAUSED" else pause_task(self.store, tid))

    async def action_cancel(self) -> None:
        tid = self.task_id
        if not tid:
            return self._say("no task selected")
        if self.orch:
            await self.orch.cancel_task(tid)
            self._say(f"cancel requested for {tid}")
        else:
            from hybriddev.core.models import TERMINAL, TaskState
            if TaskState(self.store.task(tid)["state"]) in TERMINAL:
                return self._say("task already finished")
            self.store.transition(tid, TaskState.CANCELLED, "cancelled from TUI")
            self._say(f"cancelled {tid}")

    def action_reassign(self) -> None:
        tid = self.task_id
        if not tid:
            return self._say("no task selected")
        names = [n for n, p in self.cfg.providers.items() if p.enabled] or list(self.cfg.providers)
        cur = json.loads(self.store.task(tid)["spec"]).get("preferred_provider")
        cycle = [None, *names]
        nxt = cycle[(cycle.index(cur) + 1) % len(cycle)] if cur in cycle else names[0]
        self._say(reassign_task(self.store, tid, nxt))

    @work
    async def action_diff(self) -> None:
        tid = self.task_id
        if not tid:
            return self._say("no task selected")
        t = self.store.task(tid)
        if not t["branch"] or not t["workspace"]:
            return self._say("task has no git branch (in-place or not started)")
        root = self.store.one("SELECT root FROM projects WHERE id=?", (t["project_id"],))["root"]
        rc, out, err = await run_capture(["git", "diff", f"{t['base_commit']}..{t['branch']}"], cwd=root)
        await self.push_screen(TextModal(f"diff {t['branch']}", out or err or "(no committed changes)"))

    async def action_instruct(self) -> None:
        tid = self.task_id
        if not tid:
            return self._say("no task selected")

        def done(text: str | None) -> None:
            if text:
                self._say(add_instruction(self.store, tid, text))
        await self.push_screen(InstructionModal(), done)

    def action_logs(self) -> None:
        self.query_one(TabbedContent).active = "tab-log"
        self.query_one("#log", RichLog).focus()

    def action_next_project(self) -> None:
        pids = [r["id"] for r in self.store.q("SELECT id FROM projects ORDER BY name")]
        if not pids:
            return
        cur = self.project_filter
        self.project_filter = None if cur == pids[-1] else (pids[0] if cur is None else pids[pids.index(cur) + 1])
        self.run_id = None
        name = self.store.one("SELECT name FROM projects WHERE id=?", (self.project_filter,))["name"] if self.project_filter else "all"
        self._say(f"project: {name}")
