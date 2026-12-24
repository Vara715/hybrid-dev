"""`hybrid` CLI. Talks to the same SQLite store as the daemon/API (single authoritative state)."""
from __future__ import annotations

import asyncio
import json
import platform
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from hybriddev import __version__
from hybriddev.analytics import stats as pstats
from hybriddev.config.settings import ConfigError, data_dir, load_config
from hybriddev.core.models import Plan
from hybriddev.core.plan import PlanError, parse_plan_text
from hybriddev.core.service import open_store, plan_for_prompt, submit_plan
from hybriddev.orchestration.orchestrator import Orchestrator
from hybriddev.providers.registry import Registry

app = typer.Typer(help="HybridDev: quota-aware multi-agent development orchestrator", no_args_is_help=True)
memory_app = typer.Typer(help="Project/global memory")
models_app = typer.Typer(help="Model catalogue, enablement and qualification")
app.add_typer(memory_app, name="memory")
app.add_typer(models_app, name="models")
out = Console()

EXIT_OK, EXIT_FAIL, EXIT_USAGE, EXIT_WAITING = 0, 1, 2, 3


def _cfg(root: Path | None = None):
    try:
        return load_config(root)
    except ConfigError as e:
        out.print(f"[red]configuration error:[/red] {e}")
        raise typer.Exit(EXIT_USAGE)


def _emit(obj, as_json: bool, table: Table | None = None) -> None:
    if as_json:
        print(json.dumps(obj, indent=2, default=str))
    elif table is not None:
        out.print(table)


@app.command()
def doctor(json_out: bool = typer.Option(False, "--json")) -> None:
    """Report environment, provider capabilities (as actually detected) and database health."""
    import shutil
    cfg = _cfg()
    caps = asyncio.run(Registry(cfg).discover_all())
    store = open_store()
    integrity = store.q("PRAGMA integrity_check")[0][0]
    daemon_hb = store.meta_get("daemon_heartbeat")
    import time
    info = {
        "version": __version__, "os": platform.platform(), "python": sys.version.split()[0],
        "python_ok": sys.version_info >= (3, 12), "git": shutil.which("git"), "data_dir": str(data_dir()),
        "database": {"integrity": integrity, "path": str(store.path)},
        "daemon_running": bool(daemon_hb and time.time() - float(daemon_hb) < 15),
        "additional_paid_usage": cfg.budget.additional_paid_usage,
        "providers": {k: v.model_dump() for k, v in caps.items()},
    }
    if json_out:
        return _emit(info, True)
    t = Table("provider", "installed", "version", "execution", "auth", "status", "notes")
    for k, v in caps.items():
        t.add_row(k, str(v.installed), v.version or "-", v.execution, str(v.authenticated), v.status, "; ".join(v.notes))
    out.print(f"HybridDev {__version__} | {info['os']} | python {info['python']} | git: {info['git'] or 'MISSING'}")
    out.print(f"database: {integrity} ({store.path}) | daemon: {'running' if info['daemon_running'] else 'not running'}")
    out.print(t)
    out.print("[dim]Auth 'None' = could not be determined without a verified status command; secrets are never read.[/dim]")


@app.command()
def init(path: Path = typer.Argument(Path(".")), git_init: bool = typer.Option(False, "--git", help="initialize an empty Git history for worktree isolation")) -> None:
    """Register a project and write a starter project config."""
    path = path.resolve()
    path.mkdir(parents=True, exist_ok=True)
    if git_init:
        from hybriddev.workspace.manager import GIT_ID, git, is_git_with_head
        async def initialize():
            if await is_git_with_head(path):
                return
            if not (path / ".git").exists():
                rc, _, err = await git(path, "init", "-q")
                if rc:
                    raise typer.BadParameter(err)
            rc, _, err = await git(path, *GIT_ID, "commit", "--only", "--allow-empty", "-qm", "Initialize HybridDev workspace")
            if rc:
                raise typer.BadParameter(err)
        asyncio.run(initialize())
    cfgdir = path / ".hybriddev"
    cfgdir.mkdir(exist_ok=True)
    f = cfgdir / "config.yaml"
    if not f.exists():
        f.write_text("version: 1\noptimization:\n  profile: balanced\n", encoding="utf-8")
    pid = open_store().add_project(path)
    out.print(f"project registered: {pid} ({path})")


def _parse_inputs(pairs: list[str]) -> dict[str, str]:
    out_: dict[str, str] = {}
    for p in pairs:
        if "=" not in p:
            out.print(f"[red]--input must be NAME=VALUE, got {p!r}[/red]")
            raise typer.Exit(EXIT_USAGE)
        k, v = p.split("=", 1)
        out_[k] = v
    return out_


def _mock_only(cfg) -> None:
    for name, provider in cfg.providers.items():
        provider.enabled = name == "mock"


@app.command()
def checks(project: Path = typer.Option(Path(".")), json_out: bool = typer.Option(False, "--json")) -> None:
    """List verification commands detected from project manifests."""
    from hybriddev.verification.discovery import discover_checks
    commands = discover_checks(project.resolve())
    if json_out:
        _emit(commands, True)
    else:
        for argv in commands:
            typer.echo(json.dumps(argv))


@app.command()
def run(prompt: Optional[str] = typer.Argument(None), prompt_file: Optional[Path] = typer.Option(None, "--prompt"),
        plan_file: Optional[Path] = typer.Option(None, "--plan-file", help="JSON plan (validated strictly)"),
        workflow: Optional[str] = typer.Option(None, "--workflow", help="workflow name or YAML path"),
        input_: list[str] = typer.Option([], "--input", help="workflow input NAME=VALUE (repeatable)"),
        trust_commands: bool = typer.Option(False, "--trust-commands", help="approve the workflow identified by --review-id"),
        review_id: Optional[str] = typer.Option(None, "--review-id", help="workflow review ID printed with the expanded commands"),
        attach: list[Path] = typer.Option([], "--attach", help="document to attach: md/txt/pdf/docx/image (repeatable)"),
        allow_sensitive: bool = typer.Option(False, "--allow-sensitive", help="permit sending attachments that look sensitive to providers"),
        discover_checks_: bool = typer.Option(False, "--discover-checks", help="review manifest checks to add to each task"),
        ai_plan: bool = typer.Option(True, "--ai-plan/--no-ai-plan", help="use a lead agent to plan non-trivial prompts"),
        profile: Optional[str] = typer.Option(None), mock: bool = typer.Option(False, "--mock", help="use the mock provider only"),
        project: Path = typer.Option(Path(".")), json_out: bool = typer.Option(False, "--json")) -> None:
    """Create a run and execute it until no more progress is possible (waiting states are reported, not hidden)."""
    from hybriddev.workflows.engine import (
        REVIEW_COMMANDS_FROM,
        WorkflowError,
        instantiate,
        load_workflow,
        workflow_review_id,
    )
    root = project.resolve()
    overrides: dict = {"optimization": {"profile": profile}} if profile else {}
    text = prompt_file.read_text(encoding="utf-8") if prompt_file else prompt
    try:
        cfg = load_config(root, overrides)
        if mock:
            _mock_only(cfg)
        notes: list[str] = []
        review_commands = False
        approved_workflow = None
        if workflow:
            wf, origin = load_workflow(workflow, root)
            vals = _parse_inputs(input_)
            plan = instantiate(wf, vals)
            cmds = [cmd for task in plan.tasks for cmd in task.verify]
            current_review = workflow_review_id(root, wf.name, plan)
            if (cmds and origin in REVIEW_COMMANDS_FROM and not (trust_commands and review_id == current_review)) or (
                review_id is not None and review_id != current_review
            ):
                out.print(f"[yellow]workflow {wf.name!r} comes from an untrusted {origin} and would execute:[/yellow]")
                for c in cmds:
                    out.print(json.dumps(c), markup=False)
                typer.echo(f"After review, re-run with --trust-commands --review-id {current_review}")
                raise typer.Exit(EXIT_USAGE)
            if cmds and origin in REVIEW_COMMANDS_FROM:
                approved_workflow = wf.name
            text = text or f"workflow:{wf.name} {vals}"
        elif plan_file:
            plan = parse_plan_text(plan_file.read_text(encoding="utf-8"))
            text = text or f"plan:{plan_file}"
        elif text:
            plan, notes = _plan_prompt(cfg, root, text, ai_plan, quiet=json_out)
            review_commands = any(task.verify for task in plan.tasks)
        else:
            out.print("[red]provide a prompt, --prompt FILE, --plan-file or --workflow[/red]")
            raise typer.Exit(EXIT_USAGE)
        if discover_checks_:
            from hybriddev.verification.discovery import discover_checks
            detected = discover_checks(root)
            for task in plan.tasks:
                for argv in detected:
                    if argv not in task.verify:
                        task.verify.append(argv)
                        review_commands = True
        if review_commands:
            _review_planned_commands(plan)
    except (ConfigError, PlanError, WorkflowError) as e:
        out.print(f"[red]{e}[/red]")
        raise typer.Exit(EXIT_USAGE)
    for n in notes:
        out.print(f"[yellow]{n}[/yellow]")
    from hybriddev.ingest.documents import IngestError, ingest
    docs = []
    try:
        for a in attach:
            docs.append(ingest(a, cfg.ingest.max_file_mb, cfg.ingest.max_text_chars))
    except IngestError as e:
        out.print(f"[red]{e}[/red]")
        raise typer.Exit(EXIT_USAGE)
    flagged = [d for d in docs if d.sensitive]
    if flagged and not allow_sensitive:
        out.print("[yellow]these attachments look sensitive (credentials/secrets/keys) and would be sent to an external provider:[/yellow]")
        for d in flagged:
            out.print(f"  {d.meta.get('name')}")
        if not (sys.stdin.isatty() and typer.confirm("send them anyway?")):
            out.print("not sent; re-run with --allow-sensitive to confirm")
            raise typer.Exit(EXIT_USAGE)
    store = open_store()
    rid = submit_plan(store, cfg, root, text or "", plan, profile, tuple(docs), approved_workflow=approved_workflow, workflow_review_id=review_id,
                      approved_sensitive=frozenset(d.sha256 for d in flagged))

    async def go():
        orch = Orchestrator(store, cfg, Registry(cfg))
        await orch.start()
        return await orch.run_until_idle()
    asyncio.run(go())
    summary = {row["state"]: row["n"] for row in store.q(
        "SELECT state,COUNT(*) AS n FROM tasks WHERE run_id=? GROUP BY state", (rid,))}
    res = {"run": rid, "mode": plan.mode, "states": summary, "notes": notes,
           "plan_file": str(data_dir() / "plans" / f"{rid}.json")}
    _emit(res, json_out)
    if not json_out:
        out.print(f"run {rid} ({plan.mode} mode): {summary} (saved plan: {res['plan_file']})")
        if any(state in ("READY", "ASSIGNED", "RUNNING", "VERIFYING", "REVIEWING") for state in summary):
            out.print(
                f"[cyan]Run {rid} is active under another scheduler/daemon. "
                f"Track progress with `hybrid tasks --run {rid}` or `hybrid logs --run {rid}`.[/cyan]"
            )
    bad = summary.get("FAILED", 0) or summary.get("INTERRUPTED", 0)
    waiting = sum(count for state, count in summary.items() if state != "SUCCEEDED")
    raise typer.Exit(EXIT_FAIL if bad else EXIT_WAITING if waiting else EXIT_OK)


def _review_planned_commands(plan: Plan) -> None:
    """Review generated argv before persisting dispatchable tasks."""
    typer.echo("Review the proposed local verification commands.", err=True)
    for task in plan.tasks:
        for argv in task.verify:
            typer.echo(f"{task.id}  {json.dumps(argv, ensure_ascii=True)}", err=True)
    if sys.stdin.isatty():
        approved = typer.confirm("Allow these commands for this run?", default=False, err=True)
        if approved:
            open_store().audit("user", "plan.verification.approved",
                               json.dumps({task.id: task.verify for task in plan.tasks if task.verify}))
            return
    typer.echo("No run submitted. Save the plan from stdout, review it, "
               "then submit it with hybrid run --plan-file FILE.", err=True)
    typer.echo(json.dumps(plan.model_dump(), indent=2, ensure_ascii=True))
    raise typer.Exit(EXIT_WAITING)


def _plan_prompt(cfg, root: Path, text: str, ai_plan: bool, *, quiet: bool = False) -> tuple[Plan, list[str]]:
    """Direct prompts skip planning entirely. Larger ones are planned by a lead agent (validated); on any
    failure we fall back to ONE task and say so - we never pretend a plan exists."""
    from hybriddev.core.plan import classify
    mode = classify(text)
    if mode == "direct" or not ai_plan:
        return plan_for_prompt(text, mode), ([] if mode == "direct" else [f"{mode} request without AI planning: running as a single task"])
    from hybriddev.orchestration.planner import PlanningUnavailable, plan_with_agent
    if not quiet:
        typer.echo(f"Planning {mode} request with lead agent...", err=True)

    async def go():
        orch = Orchestrator(open_store(), cfg, Registry(cfg))
        orch.caps = await orch.registry.discover_all()
        return await plan_with_agent(orch, root, text, mode)
    try:
        return asyncio.run(go()), []
    except PlanningUnavailable as e:
        return plan_for_prompt(text, mode), [f"AI planning unavailable ({e}); running as a single task"]


docs_app = typer.Typer(help="Attached documents")
app.add_typer(docs_app, name="docs")


@docs_app.command("list")
def docs_list(run: Optional[str] = typer.Option(None, "--run")) -> None:
    t = Table("id", "run", "kind", "size", "sensitive", "source")
    for r in open_store().q("SELECT * FROM documents" + (" WHERE run_id=?" if run else "") + " ORDER BY created_at DESC", (run,) if run else ()):
        t.add_row(r["id"], r["run_id"] or "-", r["kind"], str(r["size"]), "yes" if r["sensitive"] else "no", r["source"])
    out.print(t)


wf_app = typer.Typer(help="Reusable declarative workflows")
app.add_typer(wf_app, name="workflow")


@wf_app.command("list")
def wf_list(project: Path = typer.Option(Path(".")), json_out: bool = typer.Option(False, "--json")) -> None:
    from hybriddev.workflows.engine import list_workflows
    data = list_workflows(project.resolve())
    t = Table("name", "origin", "stages", "inputs", "description")
    for k, v in data.items():
        t.add_row(k, v["origin"], str(v.get("stages", "-")), ",".join(v.get("inputs", {})), v.get("description") or v.get("error", ""))
    _emit(data, json_out, t)


@wf_app.command("show")
def wf_show(name: str, project: Path = typer.Option(Path("."))) -> None:
    from hybriddev.workflows.engine import commands_in, load_workflow
    wf, origin = load_workflow(name, project.resolve())
    out.print(f"[bold]{wf.name}[/bold] ({origin}, {wf.mode}): {wf.description}")
    for s in wf.stages:
        out.print(f"  {s.id}  <- {','.join(s.depends_on) or '-'}  [{s.complexity}/{s.risk}]{' [approval gate]' if s.approval_gate else ''}  {s.title}")
    out.print("verification commands: " + (str(commands_in(wf)) if commands_in(wf) else "none (supply a command-type input such as test_command)"))


@wf_app.command("validate")
def wf_validate(file: Path) -> None:
    from hybriddev.workflows.engine import WorkflowError, parse_workflow
    try:
        wf = parse_workflow(file.read_text(encoding="utf-8"))
    except WorkflowError as e:
        out.print(f"[red]{e}[/red]")
        raise typer.Exit(EXIT_USAGE)
    out.print(f"ok: {wf.name} ({len(wf.stages)} stages)")


@wf_app.command("import")
def wf_import(file: Path, yes: bool = typer.Option(False, "--yes", help="confirm you reviewed the commands it can run")) -> None:
    """Install a workflow into your user library. Importing is the trust decision for any commands it contains."""
    from hybriddev.workflows.engine import WorkflowError, commands_in, import_workflow, parse_workflow
    text = file.read_text(encoding="utf-8")
    try:
        cmds = commands_in(parse_workflow(text))
    except WorkflowError as e:
        out.print(f"[red]{e}[/red]")
        raise typer.Exit(EXIT_USAGE)
    if cmds and not yes:
        out.print("[yellow]this workflow can execute these commands in your projects:[/yellow]")
        for c in cmds:
            out.print("  " + " ".join(c))
        out.print("re-run with --yes to import")
        raise typer.Exit(EXIT_USAGE)
    out.print(f"imported {import_workflow(text).name}")


@wf_app.command("export")
def wf_export(name: str, dest: Path) -> None:
    from hybriddev.workflows.engine import list_workflows
    info = list_workflows(Path(".").resolve()).get(name)
    if not info:
        out.print(f"[red]unknown workflow {name}[/red]")
        raise typer.Exit(EXIT_USAGE)
    dest.write_text(Path(info["path"]).read_text(encoding="utf-8"), encoding="utf-8")
    out.print(f"exported to {dest}")


@app.command()
def status(json_out: bool = typer.Option(False, "--json")) -> None:
    store = open_store()
    rows = store.q("SELECT r.id, p.name, r.mode, r.profile, r.state, r.created_at FROM runs r JOIN projects p ON p.id=r.project_id ORDER BY r.created_at DESC LIMIT 20")
    data = []
    for r in rows:
        c = {x["state"]: x["n"] for x in store.q("SELECT state, COUNT(*) n FROM tasks WHERE run_id=? GROUP BY state", (r["id"],))}
        data.append({"run": r["id"], "project": r["name"], "mode": r["mode"], "profile": r["profile"], "state": r["state"], "tasks": c})
    t = Table("run", "project", "mode", "profile", "state", "tasks")
    for d in data:
        t.add_row(d["run"], d["project"], d["mode"], d["profile"], d["state"], str(d["tasks"]))
    _emit(data, json_out, t)


@app.command()
def runs(project: Optional[str] = typer.Option(None, "--project", help="filter by project ID"),
         limit: int = typer.Option(50, "--limit", min=1, max=500),
         json_out: bool = typer.Option(False, "--json")) -> None:
    """List runs with state and task summary counts."""
    store = open_store()
    sql = "SELECT r.id, r.project_id, p.name, r.prompt, r.mode, r.profile, r.state, r.created_at FROM runs r JOIN projects p ON p.id=r.project_id"
    args: tuple = (limit,)
    if project:
        sql += " WHERE r.project_id=?"
        args = (project, limit)
    rows = store.q(sql + " ORDER BY r.created_at DESC LIMIT ?", args)
    data = []
    for r in rows:
        counts = {x["state"]: x["n"] for x in store.q("SELECT state, COUNT(*) n FROM tasks WHERE run_id=? GROUP BY state", (r["id"],))}
        data.append({"id": r["id"], "project_id": r["project_id"], "project": r["name"], "mode": r["mode"],
                     "profile": r["profile"], "state": r["state"], "tasks": counts, "prompt": r["prompt"]})
    t = Table("run", "project", "state", "mode", "tasks", "prompt")
    for d in data:
        t.add_row(d["id"], d["project"], d["state"], d["mode"], str(d["tasks"]), (d["prompt"] or "")[:50])
    _emit(data, json_out, t)


@app.command()
def tasks(run_id: str | None = typer.Option(None, "--run"), json_out: bool = typer.Option(False, "--json")) -> None:
    store = open_store()
    rows = store.q("SELECT * FROM tasks" + (" WHERE run_id=?" if run_id else "") + " ORDER BY run_id, seq", (run_id,) if run_id else ())
    data = [{"id": r["id"], "key": r["key"], "state": r["state"], "provider": r["assigned_provider"], "model": r["assigned_model"], "attempts": r["attempts"],
             "branch": r["branch"], "deps": [store.task(d)["key"] for d in store.deps(r["id"])]} for r in rows]
    t = Table("id", "key", "state", "provider", "model", "attempts", "deps")
    for d in data:
        t.add_row(d["id"], d["key"], d["state"], d["provider"] or "-", d["model"] or "-", str(d["attempts"]), ",".join(d["deps"]))
    _emit(data, json_out, t)


@app.command()
def why(task_id: str) -> None:
    """Show the recorded routing explanation and state history for a task."""
    store = open_store()
    for r in store.q("SELECT provider, model, explanation FROM routing_decisions WHERE task_id=? ORDER BY id", (task_id,)):
        out.print(f"[bold]route -> {r['provider']} ({r['model'] or 'default'})[/bold]")
        for line in json.loads(r["explanation"]):
            out.print(f"  {line}")
    for r in store.q("SELECT from_state,to_state,reason FROM transitions WHERE task_id=? ORDER BY id", (task_id,)):
        out.print(f"{r['from_state']} -> {r['to_state']}: {r['reason']}")


@app.command()
def providers(json_out: bool = typer.Option(False, "--json")) -> None:
    cfg = _cfg()
    caps = asyncio.run(Registry(cfg).discover_all())
    t = Table("provider", "installed", "execution", "status", "roles")
    for k, v in caps.items():
        t.add_row(k, str(v.installed), v.execution, v.status, ",".join(cfg.providers[k].roles))
    _emit({k: v.model_dump() for k, v in caps.items()}, json_out, t)


def _model_caps(cfg, records: list[dict]) -> dict:
    from hybriddev.providers.base import Capabilities

    caps = {}
    for name, pcfg in cfg.providers.items():
        rows = [r for r in records if r["provider"] == name]
        available = [r for r in rows if r["catalogued"] and r["available"] and r["enabled"]]
        installed = bool(available) and pcfg.enabled
        auth = None if not rows else (True if available else False)
        caps[name] = Capabilities(installed=installed, authenticated=auth,
                                  execution="automated" if installed else "unavailable",
                                  status="implemented" if installed else "planned",
                                  models=[r["model"] for r in rows])
    return caps


def _models_payload(cfg, store, provider: str | None = None) -> dict:
    from hybriddev.model_registry.catalog import list_models
    from hybriddev.orchestration.router import active_brain
    from hybriddev.quota.manager import QuotaManager

    records = list_models(store, provider)
    caps = _model_caps(cfg, records)
    return {
        "preferred_brain": cfg.routing.preferred_lead,
        "active_brain": active_brain(store, cfg, caps, QuotaManager(store)),
        "models": records,
    }


def _print_models(payload: dict) -> None:
    brain = payload["active_brain"]
    out.print(f"preferred brain: {payload['preferred_brain']} | active: {brain['provider'] or 'none'} "
              f"({brain['model'] or brain['reason']})")
    table = Table("provider", "model", "pricing", "free", "qualified", "experimental", "enabled", "available",
                  "tool", "reason", "context", "reliability", "cooldown")
    for r in payload["models"]:
        until = r["rate_limited_until"]
        cooldown = "-" if not until or until < __import__("time").time() else f"{int(until - __import__('time').time())}s"
        table.add_row(
            r["provider"], r["model"], r["pricing_status"], "yes" if r["free"] else "no",
            "yes" if r["qualified"] else "no", "yes" if r["experimental"] else "no",
            "yes" if r["enabled"] else "no", "yes" if r["available"] else "no",
            r["tool_calling"], r["reasoning"], str(r["context_limit"] or "unknown"),
            "-" if r["reliability"] is None else f"{r['reliability']:.2f}", cooldown,
        )
    if payload["models"]:
        out.print(table)
    else:
        out.print("[dim]No models in the registry yet. Run `hybrid models discover`.[/dim]")


@models_app.callback(invoke_without_command=True)
def models(ctx: typer.Context, provider: Optional[str] = typer.Option(None, "--provider"),
           json_out: bool = typer.Option(False, "--json")) -> None:
    """Show registry models with pricing, qualification, availability and observed reliability."""
    if ctx.invoked_subcommand is not None:
        return
    cfg = _cfg()
    payload = _models_payload(cfg, open_store(), provider)
    if json_out:
        _emit(payload, True)
    else:
        _print_models(payload)


@models_app.command("discover")
def models_discover(provider: Optional[str] = typer.Option(None, "--provider"),
                    json_out: bool = typer.Option(False, "--json")) -> None:
    """Discover provider catalogues and merge metadata into the persistent model registry."""
    from hybriddev.model_registry.catalog import sync_discovery

    cfg = _cfg()
    if provider is not None and provider not in cfg.providers:
        out.print(f"[red]unknown provider: {provider}[/red]")
        raise typer.Exit(EXIT_USAGE)
    reg_cfg = cfg
    if provider is not None:
        reg_cfg = cfg.model_copy(deep=True)
        for name, pcfg in reg_cfg.providers.items():
            pcfg.enabled = name == provider
        reg_cfg.providers[provider].enabled = True
    store = open_store()
    caps = asyncio.run(Registry(reg_cfg).discover_all())
    changed = sync_discovery(store, cfg, caps)
    payload = _models_payload(cfg, store, provider)
    payload["changed"] = changed
    payload["providers"] = {name: cap.model_dump() for name, cap in caps.items()}
    if json_out:
        _emit(payload, True)
    else:
        out.print(f"discovered {changed} model record(s)")
        _print_models(payload)


@models_app.command("enable")
def models_enable(provider: str, model: str, json_out: bool = typer.Option(False, "--json")) -> None:
    """Enable a discovered model for routing."""
    _set_model_enabled(provider, model, True, json_out)


@models_app.command("disable")
def models_disable(provider: str, model: str, json_out: bool = typer.Option(False, "--json")) -> None:
    """Disable a model without deleting its qualification or performance history."""
    _set_model_enabled(provider, model, False, json_out)


def _set_model_enabled(provider: str, model: str, enabled: bool, json_out: bool) -> None:
    from hybriddev.model_registry.catalog import set_model_enabled

    cfg = _cfg()
    if provider not in cfg.providers:
        out.print(f"[red]unknown provider: {provider}[/red]")
        raise typer.Exit(EXIT_USAGE)
    try:
        record = set_model_enabled(open_store(), provider, model, enabled)
    except KeyError as exc:
        out.print(f"[red]{exc}[/red]")
        raise typer.Exit(EXIT_USAGE)
    _emit(record, json_out)
    if not json_out:
        out.print(f"{provider}/{model}: {'enabled' if enabled else 'disabled'}")


@models_app.command("reset")
def models_reset(provider: str, model: Optional[str] = typer.Argument(None),
                 stats: bool = typer.Option(False, "--stats", help="also clear learned performance history"),
                 json_out: bool = typer.Option(False, "--json")) -> None:
    """Clear temporary model cooldown (and optionally learned statistics)."""
    from hybriddev.model_registry.catalog import reset_model_state

    cfg = _cfg()
    if provider not in cfg.providers:
        out.print(f"[red]unknown provider: {provider}[/red]")
        raise typer.Exit(EXIT_USAGE)
    try:
        updated = reset_model_state(open_store(), provider, model, stats=stats)
    except KeyError as exc:
        out.print(f"[red]{exc}[/red]")
        raise typer.Exit(EXIT_USAGE)
    payload = {"provider": provider, "model": model, "stats": stats, "updated": updated}
    _emit(payload, json_out)
    if not json_out:
        out.print(f"cleared {updated} model record(s)")


@models_app.command("qualify")
def models_qualify(provider: str, model: str, suite: str = typer.Option("standard", "--suite"),
                   json_out: bool = typer.Option(False, "--json")) -> None:
    """Run the isolated qualification suite for a discovered model (explicit operator action)."""
    _qualify(provider, model, suite, json_out)


@app.command("qualify")
def qualify_command(provider: str, model: str, suite: str = typer.Option("standard", "--suite"),
                    json_out: bool = typer.Option(False, "--json")) -> None:
    """Alias for `hybrid models qualify`."""
    _qualify(provider, model, suite, json_out)


def _qualify(provider: str, model: str, suite: str, json_out: bool) -> None:
    from hybriddev.model_registry.catalog import get_model, sync_discovery
    from hybriddev.model_registry.qualification import run_qualification

    cfg = _cfg()
    if provider not in cfg.providers:
        out.print(f"[red]unknown provider: {provider}[/red]")
        raise typer.Exit(EXIT_USAGE)
    store = open_store()
    record = get_model(store, provider, model)
    if record is None:
        # Refresh only discovery metadata for this provider if it is already recorded nowhere.
        reg_cfg = cfg.model_copy(deep=True)
        for name, pcfg in reg_cfg.providers.items():
            pcfg.enabled = name == provider
        reg_cfg.providers[provider].enabled = True
        caps = asyncio.run(Registry(reg_cfg).discover_all())
        if provider in caps:
            sync_discovery(store, cfg, {provider: caps[provider]})
        record = get_model(store, provider, model)
    if record is None:
        out.print(f"[red]unknown model {provider}/{model}; run `hybrid models discover`[/red]")
        raise typer.Exit(EXIT_USAGE)
    pcfg = cfg.providers[provider]
    if (pcfg.requires_free_model or pcfg.tier == "free") and not cfg.budget.additional_paid_usage:
        if not (record["free"] and record["pricing_status"] == "verified_free"):
            out.print("[red]zero-paid policy: qualification requires a verified free model[/red]")
            raise typer.Exit(EXIT_USAGE)
    result = asyncio.run(run_qualification(store, cfg, provider, model, suite=suite))
    if json_out:
        _emit(result, True)
    else:
        status = "PASSED" if result["passed"] else "FAILED"
        out.print(f"{provider}/{model}: {status} ({result['score']:.0%}, required {result['min_pass_rate']:.0%})")
        table = Table("scenario", "passed", "state", "attempts", "duration")
        for s in result["scenarios"]:
            table.add_row(s["name"], "yes" if s["passed"] else "no", s["state"], str(s["attempts"]), f"{s['duration']}s")
        out.print(table)
        if result["failure"]:
            out.print(f"[red]{result['failure']}[/red]")
    if not result["passed"]:
        raise typer.Exit(EXIT_FAIL)


@app.command()
def projects(json_out: bool = typer.Option(False, "--json")) -> None:
    """List registered projects."""
    rows = [dict(r) for r in open_store().q("SELECT * FROM projects ORDER BY name,id")]
    table = Table("id", "name", "directory", "priority")
    for row in rows:
        table.add_row(row["id"], row["name"], row["root"], str(row["priority"]))
    _emit(rows, json_out, table)


@app.command("project-priority")
def project_priority(project_id: str, priority: int = typer.Argument(..., min=0, max=10)) -> None:
    """Set dispatch priority. Lower numbers go first among equally served projects."""
    from hybriddev.core.service import set_project_priority
    try:
        set_project_priority(open_store(), project_id, priority)
    except KeyError as exc:
        raise typer.BadParameter("unknown project") from exc
    typer.echo(f"{project_id} priority {priority}")


@app.command("extend")
def extend_run(run_id: str, plan_file: Path) -> None:
    """Append tasks from a reviewed JSON plan, including dependencies on existing task keys."""
    from pydantic import ValidationError

    from hybriddev.core.service import append_tasks

    try:
        plan = Plan.model_validate_json(plan_file.read_text(encoding="utf-8"))
        out.print(append_tasks(open_store(), run_id, plan.tasks, _cfg()))
    except (KeyError, OSError, PlanError, ValidationError) as error:
        raise typer.BadParameter(str(error)) from error


@app.command("replan")
def replan_run(run_id: str, prompt: str = typer.Option(..., "--prompt", help="incremental requirement or follow-up work"),
               plan_file: Optional[Path] = typer.Option(None, "--plan-file", help="reviewed JSON plan of new tasks to append"),
               mock: bool = typer.Option(False, "--mock", help="use the mock provider only"),
               json_out: bool = typer.Option(False, "--json")) -> None:
    """Incrementally append new tasks to an existing run without altering dispatched tasks."""
    from hybriddev.core.service import append_tasks
    from hybriddev.orchestration.planner import PlanningUnavailable, plan_with_agent

    store = open_store()
    run = store.one("SELECT r.*, p.root FROM runs r JOIN projects p ON p.id=r.project_id WHERE r.id=?", (run_id,))
    if not run:
        out.print(f"[red]unknown run {run_id}[/red]")
        raise typer.Exit(EXIT_USAGE)
    root = Path(run["root"])
    cfg = _cfg(root)
    if mock:
        _mock_only(cfg)
    try:
        existing = [
            {"key": r["key"], "state": r["state"], "title": json.loads(r["spec"]).get("title", "")}
            for r in store.q("SELECT key, state, spec FROM tasks WHERE run_id=? ORDER BY seq", (run_id,))
        ]
        existing_keys = {item["key"] for item in existing}
        if plan_file:
            plan = parse_plan_text(plan_file.read_text(encoding="utf-8"), extra_deps=existing_keys)
        else:

            async def go():
                orch = Orchestrator(store, cfg, Registry(cfg))
                orch.caps = await orch.registry.discover_all()
                return await plan_with_agent(orch, root, prompt, run["mode"], existing_tasks=existing)

            plan = asyncio.run(go())
            if any(task.verify for task in plan.tasks):
                _review_planned_commands(plan)
        added = append_tasks(store, run_id, plan.tasks, cfg)
    except (ConfigError, OSError, PlanError, PlanningUnavailable) as exc:
        out.print(f"[red]{exc}[/red]")
        raise typer.Exit(EXIT_USAGE)
    store.audit("cli-user", "run.replan", json.dumps({"run": run_id, "added": list(added)}))
    if json_out:
        _emit({"run_id": run_id, "tasks": added}, True)
    else:
        out.print(f"appended {len(added)} task(s) to {run_id}: {added}")


@app.command()
def chat(task_id: str, message: str) -> None:
    """Submit instructions at the next safe task boundary."""
    from hybriddev.core.service import add_instruction
    out.print(add_instruction(open_store(), task_id, message))


@app.command()
def review(task_id: str, json_out: bool = typer.Option(False, "--json")) -> None:
    """Inspect verification records and reviewer findings for a task."""
    store = open_store()
    if not store.one("SELECT id FROM tasks WHERE id=?", (task_id,)):
        raise typer.BadParameter("unknown task")
    data = {key: [dict(r) for r in store.q(f"SELECT * FROM {table} WHERE task_id=? ORDER BY id", (task_id,))]
            for key, table in (("verification", "verification_results"), ("reviews", "reviews"), ("approvals", "approvals"))}
    data["baseline"] = [dict(r) for r in store.q("SELECT * FROM verification_baselines WHERE task_id=?", (task_id,))]
    if json_out:
        _emit(data, True)
    else:
        out.print(data)


@app.command()
def quota(json_out: bool = typer.Option(False, "--json")) -> None:
    """Recent quota observations. These are LOCAL signals; no provider-confirmed balances are available."""
    store = open_store()
    rows = [dict(r) for r in store.q("SELECT provider,kind,detail,until,ts FROM quota_obs ORDER BY id DESC LIMIT 20")]
    t = Table("provider", "kind", "local retry-after (epoch)", "detail")
    for r in rows:
        t.add_row(r["provider"], r["kind"], str(r["until"]), (r["detail"] or "")[:60])
    from hybriddev.quota.manager import QuotaManager
    budgets = QuotaManager(store).budgets(_cfg())
    _emit({"confirmed_by_provider": None, "observations": rows, "budgets": budgets}, json_out, t)
    if not json_out:
        for name, budget in budgets.items():
            out.print(f"{name}: {budget['calls_last_24h']} local calls in 24h (limit {budget['max_calls_24h']})")
    if not json_out:
        out.print("[dim]Remaining credits and reset times are unknown unless a provider reports them.[/dim]")


@app.command("quota-reset")
def quota_reset(provider: str) -> None:
    """Clear a provider's local cooldown / auth-required state (e.g. after you logged in again). Picked up by the scheduler."""
    from hybriddev.quota.manager import QuotaManager
    QuotaManager(open_store()).request_reset(provider)
    out.print(f"reset requested for {provider}; paused tasks need `hybrid unpause TASK`")


@app.command()
def notifications(unread: bool = typer.Option(False, "--unread"), read_all: bool = typer.Option(False, "--read-all"),
                  json_out: bool = typer.Option(False, "--json")) -> None:
    store = open_store()
    if read_all:
        with store.tx() as c:
            c.execute("UPDATE notifications SET read=1")
    rows = [dict(r) for r in store.q("SELECT * FROM notifications" + (" WHERE read=0" if unread else "") + " ORDER BY id DESC LIMIT 50")]
    t = Table("id", "kind", "title", "x", "read")
    for r in rows:
        t.add_row(str(r["id"]), r["kind"], r["title"], str(r["count"]), "yes" if r["read"] else "no")
    _emit(rows, json_out, t)


@app.command()
def approvals(json_out: bool = typer.Option(False, "--json")) -> None:
    store = open_store()
    rows = [dict(r) for r in store.q("SELECT id,task_id,action,risk,status,description FROM approvals ORDER BY created_at DESC LIMIT 50")]
    t = Table("id", "task", "action", "risk", "status", "description")
    for r in rows:
        t.add_row(r["id"], r["task_id"] or "-", r["action"], r["risk"], r["status"], (r["description"] or "")[:60])
    _emit(rows, json_out, t)


def _decide(approval_id: str, ok: bool) -> None:
    try:
        open_store().decide_approval(approval_id, ok, "cli-user")
    except (KeyError, ValueError) as e:
        out.print(f"[red]{e}[/red]")
        raise typer.Exit(EXIT_USAGE)
    out.print(f"{'approved' if ok else 'rejected'} {approval_id}; run `hybrid resume` (or the daemon) to apply it")


@app.command()
def approve(approval_id: str) -> None:
    _decide(approval_id, True)


@app.command()
def reject(approval_id: str) -> None:
    _decide(approval_id, False)


@app.command()
def rollback(task_id: str, json_out: bool = typer.Option(False, "--json")) -> None:
    """Restore a verified checkpoint in a fresh, detached recovery worktree."""
    from hybriddev.recovery.checkpoint import restore_checkpoint
    try:
        info = asyncio.run(restore_checkpoint(open_store(), task_id))
    except (ValueError, OSError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    if json_out:
        _emit(info, True)
    else:
        typer.echo(f"Restored {info['commit']} in {info['workspace']}")


@app.command()
def resume(task_id: str | None = typer.Argument(None), discard_changes: bool = typer.Option(False, "--discard-changes"),
           mock: bool = typer.Option(False, "--mock", help="continue using only the deterministic mock provider")) -> None:
    """Apply decided approvals and continue runnable work; with TASK_ID, reconcile an interrupted task first."""
    cfg, store = _cfg(), open_store()
    if mock:
        _mock_only(cfg)

    async def go():
        orch = Orchestrator(store, cfg, Registry(cfg))
        await orch.start()
        if task_id:
            out.print(await orch.resume_task(task_id, discard_changes))
        return await orch.run_until_idle()
    out.print(asyncio.run(go()))


@app.command()
def pause(task_id: str, run: bool = typer.Option(False, "--run", help="pause new dispatches for this run ID")) -> None:
    """Pause a queued task, or suspend new assignments for a run."""
    from hybriddev.core.service import pause_task, set_run_paused
    try:
        out.print(set_run_paused(open_store(), task_id, True) if run else pause_task(open_store(), task_id))
    except (ValueError, KeyError) as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command()
def unpause(task_id: str, run: bool = typer.Option(False, "--run", help="allow new dispatches for this run ID")) -> None:
    from hybriddev.core.service import set_run_paused, unpause_task
    try:
        out.print(set_run_paused(open_store(), task_id, False) if run else unpause_task(open_store(), task_id))
    except (ValueError, KeyError) as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command()
def reassign(task_id: str, provider: str | None = typer.Argument(None, help="omit to unpin")) -> None:
    """Pin a not-yet-started task to a provider."""
    from hybriddev.core.service import reassign_task
    out.print(reassign_task(open_store(), task_id, provider))


@app.command()
def retry(task_id: str, json_out: bool = typer.Option(False, "--json")) -> None:
    """Retry a FAILED task without re-planning and re-queue dependents that cascaded from it."""
    from hybriddev.core.service import retry_task

    try:
        res = retry_task(open_store(), task_id, actor="cli-user")
    except (KeyError, ValueError) as exc:
        out.print(f"[red]{exc}[/red]")
        raise typer.Exit(EXIT_USAGE)
    if json_out:
        _emit(res, True)
    else:
        out.print(f"retried {task_id} -> READY (re-queued {len(res['requeued_dependents'])} dependent task(s)); run `hybrid resume` if no daemon is running")


@app.command()
def cancel(task_id: str) -> None:
    store = open_store()
    cfg = _cfg()
    asyncio.run(Orchestrator(store, cfg, Registry(cfg)).cancel_task(task_id))
    out.print(f"{task_id}: {store.task(task_id)['state']} (cancellation requested)")


@app.command()
def logs(run_id: str | None = typer.Option(None, "--run"), after: int = 0, limit: int = 100) -> None:
    for e in open_store().events_after(after, run_id, limit):
        out.print(f"{e['seq']:>5} {e['kind']:<28} {e['task_id'] or '-'} {json.dumps(e['payload'])[:160]}")


@app.command()
def config(show: bool = typer.Option(True),
           validate: bool = typer.Option(False, "--validate", help="validate global (and optional project) config and exit"),
           path: bool = typer.Option(False, "--path", help="print resolved global config and data paths"),
           project: Optional[Path] = typer.Option(None, "--project", help="project directory to include when loading/validating")) -> None:
    """Print or validate the effective configuration."""
    from hybriddev.config.settings import global_config_path

    if path:
        print(json.dumps({"config_path": str(global_config_path()), "data_dir": str(data_dir())}, indent=2))
        return
    cfg = _cfg(project.resolve() if project else None)
    if validate:
        out.print("config ok")
        return
    print(cfg.model_dump_json(indent=2))


@app.command()
def analytics(reset: bool = typer.Option(False, "--reset-stats"),
              project: Optional[str] = typer.Option(None, "--project", help="filter metrics to a project ID"),
              fmt: str = typer.Option("table", "--format", help="output format: table, json, or csv"),
              json_out: bool = typer.Option(False, "--json")) -> None:
    store = open_store()
    if reset:
        pstats.reset(store)
        out.print("learned statistics reset")
        return
    if fmt not in ("table", "json", "csv"):
        raise typer.BadParameter("format must be table, json, or csv")
    if json_out or fmt == "json":
        _emit(pstats.report(store, project), True)
        return
    if fmt == "csv":
        typer.echo(pstats.to_csv(pstats.report(store, project)), nl=False)
        return
    data = pstats.report(store, project)
    t = Table("provider", "category", "n", "weighted verified success", "avg s")
    for r in data["provider_stats"]:
        rate = round(r["success"] / r["total"], 3) if r["total"] else 0.0
        avg = f"{r['avg_duration']:.1f}" if r["avg_duration"] is not None else "-"
        t.add_row(r["provider"], r["category"], str(r["n"]), str(rate), avg)
    out.print(t)
    if data["per_project"]:
        pt = Table("project", "tasks", "succeeded", "failed", "retries", "escalations")
        for p in data["per_project"]:
            pt.add_row(p["name"], str(p["tasks"] or 0), str(p["succeeded"] or 0), str(p["failed"] or 0),
                       str(p["retries"] or 0), str(p["escalations"] or 0))
        out.print(pt)
    out.print(f"[dim]{data['note']}[/dim]")


@memory_app.command("add")
def memory_add(key: str, value: str, scope: str = "global", project: str | None = None,
               use_in_context: bool = typer.Option(False, "--use-in-context")) -> None:
    from hybriddev.memory.entries import save
    try:
        out.print(asyncio.run(save(open_store(), key, value, scope, project, "cli", use_in_context)))
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error


@memory_app.command("edit")
def memory_edit(entry_id: str, value: str, use_in_context: bool | None = typer.Option(None, "--use-in-context/--local-only")) -> None:
    from hybriddev.memory.entries import save
    store = open_store()
    row = store.one("SELECT m.*, c.include_in_context FROM memory_entries m LEFT JOIN memory_context c ON c.entry_id=m.id WHERE m.id=?",
                    (entry_id,))
    if not row:
        raise typer.BadParameter("unknown memory entry")
    share = bool(row["include_in_context"]) if use_in_context is None else use_in_context
    try:
        out.print(asyncio.run(save(store, row["key"], value, row["scope"], row["project_id"], "cli", share, entry_id)))
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error


@memory_app.command("list")
def memory_list(scope: str | None = None) -> None:
    for r in open_store().q("SELECT * FROM memory_entries" + (" WHERE scope=?" if scope else ""), (scope,) if scope else ()):
        out.print(f"{r['id']} [{r['scope']}] {r['key']}: {r['value']}")


@memory_app.command("rm")
def memory_rm(entry_id: str) -> None:
    store = open_store()
    with store.tx() as c:
        c.execute("DELETE FROM memory_entries WHERE id=?", (entry_id,))


@app.command()
def dashboard(with_scheduler: bool = typer.Option(False, "--with-scheduler", help="also run the scheduler inside this TUI process")) -> None:
    """Interactive terminal dashboard (reads the same database as the CLI and daemon)."""
    from hybriddev.tui.app import HybridDashboard
    cfg, store = _cfg(), open_store()
    orch = Orchestrator(store, cfg, Registry(cfg))
    if not with_scheduler:  # viewer only: discover capabilities but do NOT run crash recovery or scheduling
        orch.caps = asyncio.run(orch.registry.discover_all())
    HybridDashboard(store, cfg, orch, with_scheduler).run()


@app.command()
def web(no_browser: bool = typer.Option(False, "--no-browser"), host: str | None = None, port: int | None = None) -> None:
    """Start the daemon and open the web dashboard (token is passed in the URL fragment, never sent to a server log)."""
    import threading
    import webbrowser

    import uvicorn

    from hybriddev.api.app import create_app, load_token
    cfg = _cfg()
    h, p = host or cfg.server.host, port or cfg.server.port
    url = f"http://{h}:{p}/#token={load_token()}"
    out.print(f"dashboard: {url}")
    if h not in ("127.0.0.1", "localhost", "::1"):
        out.print("[yellow]warning: bound beyond localhost. Use SSH tunnelling or a TLS reverse proxy; the token is a bearer secret.[/yellow]")
    if not no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(create_app(), host=h, port=p, log_level="warning", timeout_graceful_shutdown=3)


plugin_app = typer.Typer(help="Plugins (trusted, in-process Python)")
app.add_typer(plugin_app, name="plugin")


@plugin_app.command("list")
def plugin_list() -> None:
    from hybriddev.plugins import loader
    t = Table("name", "status", "path", "sha256")
    for k, v in loader.listing().items():
        t.add_row(k, v["status"], v["path"], v["sha256"][:12])
    out.print(t)


@plugin_app.command("install")
def plugin_install(path: Path, yes: bool = typer.Option(False, "--yes", help="I reviewed this code and trust it"),
                   sha256: str | None = typer.Option(None, "--sha256", help="expected digest of reviewed source")) -> None:
    """Trust a single plugin source file after reviewing its code."""
    from hybriddev.plugins import loader
    path = path.resolve()
    try:
        info = loader.inspect(path)
        if not yes:
            typer.echo(f"{info['name']}: {info['description']}\n{path}\nSHA-256 {info['sha256']}")
            typer.echo("Plugins execute with your account permissions. Review the file, then pass --yes and its --sha256.")
            raise typer.Exit(EXIT_USAGE)
        name = loader.trust(path, expected_digest=sha256 if sha256 is not None else info["sha256"])
    except (loader.PluginError, SyntaxError, OSError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(EXIT_USAGE)
    typer.echo(f"trusted {name}")


@plugin_app.command("remove")
def plugin_remove(name: str) -> None:
    from hybriddev.plugins import loader
    out.print("removed" if loader.remove(name) else "not installed")


db_app = typer.Typer(help="Database maintenance")
app.add_typer(db_app, name="db")


@db_app.command("version")
def db_version() -> None:
    from hybriddev.storage.migrations import LATEST, current_version
    out.print(f"schema version {current_version(open_store().path)} (latest {LATEST})")


@db_app.command("backup")
def db_backup(dest: Path = typer.Argument(..., help="destination file")) -> None:
    from hybriddev.storage.migrations import backup
    out.print(f"backup written to {backup(open_store(), dest)}")


@db_app.command("prune")
def db_prune(days: int = typer.Option(30, "--days", min=1, help="remove records older than this many days"),
             apply: bool = typer.Option(False, "--apply", help="delete matching records (default is dry-run)"),
             json_out: bool = typer.Option(False, "--json")) -> None:
    """Preview or prune old events, read notifications, and expired quota observations."""
    from hybriddev.storage.migrations import prune
    result = prune(open_store(), days, dry_run=not apply)
    if json_out:
        _emit(result, True)
    else:
        verb = "Would delete" if result["dry_run"] else "Deleted"
        out.print(f"{verb} events={result['events']} notifications={result['notifications']} quota_obs={result['quota_obs']} (older than {days}d)")


@app.command()
def daemon(host: str | None = None, port: int | None = None) -> None:
    """Run the authenticated local API + background scheduler (binds to localhost by default)."""
    import uvicorn

    from hybriddev.api.app import create_app
    cfg = _cfg()
    uvicorn.run(create_app(), host=host or cfg.server.host, port=port or cfg.server.port, log_level="info", timeout_graceful_shutdown=3)


if __name__ == "__main__":
    app()
