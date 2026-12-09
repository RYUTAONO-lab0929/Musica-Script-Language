"""Multi-role composition agent (issue #26).

historian -> theorist -> orchestrator -> sound designer -> performance designer -> composer
-> [compile -> theory validate -> render -> analyze] -> arranger -> [same] -> critic
-> (arranger revision, if the critic asks and the budget allows).

LLM roles only exchange JSON hand-offs and MusicaScript text. Compilation, theory validation,
rendering and audio analysis are deterministic. Compile/render errors go back to the role
that wrote the program. Hard caps on iterations, LLM calls, wall time and an estimated token
(and optional cost) budget stop the run with an explicit `stop_reason`. Every role's input
and output is stored in `report.json`.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from musicascript.analysis.evaluate import evaluate, objective_deficit
from musicascript.assets.loader import AssetError
from musicascript.ir.models import MusicIR
from musicascript.lang.compiler import compile_source
from musicascript.lang.diagnostics import MusicaError
from musicascript.runtime.standalone.renderer import (
    DEFAULT_MAX_RENDER_BYTES,
    AssetLoader,
    RenderError,
    RenderResult,
    check_render_budget,
    export,
    render,
)
from musicascript.theory import TheoryError, validate

from . import context as ctx
from .dossier import DOSSIER_ROLES, anti_copy_request, check_citations
from .loop import audio_checks, extract_code, language_guide
from .providers import Provider, ProviderError, get_provider
from .roles import (
    MAX_REPLY_CHARS,
    CodeNotes,
    Critique,
    HistorianBrief,
    OrchestrationPlan,
    PerformancePlan,
    SoundDesign,
    TheoryPlan,
    parse_output,
    render_prompt,
    role_spec,
)
from .stopping import TOKEN_ESTIMATE, StopPolicy, StopTracker, est_tokens

if TYPE_CHECKING:
    from .dossier import DossierContext

REPORT_VERSION = "0.2.0"

HARD_MAX_ITERATIONS = 8
HARD_MAX_CALLS = 30
HARD_MAX_WALL_S = 3600.0


@dataclass(frozen=True)
class Budget:
    """Caps for one run. Values above the hard limits are clamped."""

    max_iterations: int = 4  # MusicaScript versions written (composer + arranger, incl. fixes)
    max_llm_calls: int = 12
    max_wall_s: float = 900.0
    max_est_tokens: int = 400_000
    # Optional cost cap. Only applied when both prices are given (USD per million tokens);
    # with a subscription CLI provider there is no per-call price, so it stays None.
    max_est_cost_usd: float | None = None
    usd_per_mtok_in: float | None = None
    usd_per_mtok_out: float | None = None
    review_rounds: int = 1  # critic -> arranger revision rounds
    # Revise-loop stop criteria on the objective-check deficit (agent.stopping): stop the
    # critic -> arranger rounds once `patience` rendered versions in a row improved the best
    # deficit by less than `min_improvement` while some objective check still fails.
    min_improvement: float = 0.05
    patience: int = 2
    # Output tokens assumed for the next reply in the pre-call token/cost check. A single
    # reply can still overshoot it; the caps then stop the run before the following call.
    assumed_output_tokens: int = 4000

    def clamped(self) -> Budget:
        return dataclasses.replace(
            self,
            max_iterations=max(1, min(self.max_iterations, HARD_MAX_ITERATIONS)),
            max_llm_calls=max(1, min(self.max_llm_calls, HARD_MAX_CALLS)),
            max_wall_s=max(1.0, min(self.max_wall_s, HARD_MAX_WALL_S)),
            max_est_tokens=max(1, self.max_est_tokens),
            review_rounds=max(0, min(self.review_rounds, 3)),
            assumed_output_tokens=max(0, self.assumed_output_tokens),
            min_improvement=max(0.0, self.min_improvement),
            patience=max(1, self.patience),
        )


class Stop(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


@dataclass
class Version:
    n: int
    role: str
    source: str
    compiled: bool = False
    diagnostics: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    theory: dict[str, Any] | None = None
    render_error: str | None = None
    render_report: dict[str, Any] | None = None
    analysis: dict[str, Any] | None = None
    audio_problems: list[str] = field(default_factory=list)
    deficit: dict[str, Any] | None = None
    stop_decision: dict[str, Any] | None = None
    anti_copy: dict[str, Any] | None = None
    ir: MusicIR | None = field(default=None, repr=False)
    result: RenderResult | None = field(default=None, repr=False)

    @property
    def rendered(self) -> bool:
        return self.result is not None

    @property
    def flagged(self) -> bool:
        return bool(self.anti_copy and self.anti_copy.get("flagged"))

    def record(self) -> dict[str, Any]:
        return {
            "version": self.n,
            "role": self.role,
            "file": f"versions/v{self.n}.msc",
            "compiled": self.compiled,
            "diagnostics": self.diagnostics,
            "warnings": self.warnings,
            "ir_summary": ctx.ir_summary(self.ir) if self.ir is not None else None,
            "theory_report": self.theory,
            "render_error": self.render_error,
            "render_report": self.render_report,
            "analysis": self.analysis,
            "audio_problems": self.audio_problems,
            "objective_deficit": self.deficit,
            "stop_decision": self.stop_decision,
            "anti_copy": self.anti_copy,
        }


class TeamRun:
    def __init__(
        self,
        request: str,
        out_dir: Path,
        provider: Provider,
        budget: Budget,
        profiles: list[str],
        asset_search: ctx.AssetSearch | None,
        load_asset: AssetLoader | None,
        sr: int,
        dossier: DossierContext | None = None,
        max_render_bytes: int | None = None,
    ) -> None:
        self.request = request
        self.dossier = dossier
        self.cited: list[str] = []  # dossier item ids cited and found in the dossier
        self.rejected_items: list[str] = []
        self.anti_copy_revision: dict[str, Any] = {"requested": False}
        self.plans: dict[str, Any] = {}
        self.ruleset = "generic.ranges"
        self.out = out_dir
        self.prov = provider
        self.budget = budget.clamped()
        self.profiles = profiles
        self.asset_search = asset_search
        self.load_asset = load_asset
        # asset ids the roles were shown; only these may be rendered
        self.shown_assets: set[str] = set()
        self.sr = sr
        # #188: bounds each render with its evaluation, minus the renders kept so far
        self.max_render_bytes = (
            DEFAULT_MAX_RENDER_BYTES if max_render_bytes is None else max_render_bytes
        )
        self.t0 = time.monotonic()
        self.calls = 0
        self.tok_in = 0
        self.tok_out = 0
        self.role_log: list[dict[str, Any]] = []
        self.versions: list[Version] = []
        self.guide = language_guide()
        # Wall time, cost and iteration caps are enforced by `Budget`; the tracker only adds
        # the deficit-based criteria (target is None: passing checks never skips the critic).
        self.tracker = StopTracker(
            StopPolicy(
                max_iterations=HARD_MAX_ITERATIONS,
                min_improvement=self.budget.min_improvement,
                patience=self.budget.patience,
                target_deficit=None,
            )
        )

    # ------------------------------------------------------------------ budget & calls
    def elapsed(self) -> float:
        return time.monotonic() - self.t0

    def est_cost(self, extra_in: int = 0, extra_out: int = 0) -> float | None:
        b = self.budget
        if b.usd_per_mtok_in is None or b.usd_per_mtok_out is None:
            return None
        return (
            (self.tok_in + extra_in) * b.usd_per_mtok_in
            + (self.tok_out + extra_out) * b.usd_per_mtok_out
        ) / 1e6

    def _precheck(self, in_tokens: int) -> None:
        b = self.budget
        if self.calls >= b.max_llm_calls:
            raise Stop("max_llm_calls", f"{self.calls} calls made")
        if self.elapsed() >= b.max_wall_s:
            raise Stop("max_wall_time", f"{self.elapsed():.1f}s elapsed")
        out_tokens = b.assumed_output_tokens
        if self.tok_in + self.tok_out + in_tokens + out_tokens > b.max_est_tokens:
            raise Stop(
                "max_est_tokens",
                f"next prompt + assumed reply would exceed {b.max_est_tokens}",
            )
        cost = self.est_cost(in_tokens, out_tokens)
        if b.max_est_cost_usd is not None and cost is not None and cost > b.max_est_cost_usd:
            raise Stop("max_est_cost", f"estimated ${cost:.4f}")

    def _loader(self) -> AssetLoader | None:
        """Registry loader restricted to the asset ids found by the search (metadata only was
        shown to the roles; the runtime resolves registered ids, never role-given paths)."""
        inner = self.load_asset
        if inner is None:
            return None
        shown = frozenset(self.shown_assets)

        def load(asset_id: str, sr: int) -> Any:
            if asset_id not in shown:
                raise RenderError(f"asset '{asset_id}' was not among the searched assets")
            return inner(asset_id, sr)

        return load

    def _bounded_provider(self) -> Provider:
        """Never let one call outlive the remaining wall-time budget."""
        remaining = max(1, int(self.budget.max_wall_s - self.elapsed()))
        p = self.prov
        timeout = getattr(p, "timeout", None)
        if dataclasses.is_dataclass(p) and isinstance(timeout, int) and timeout > remaining:
            return dataclasses.replace(p, timeout=remaining)
        return p

    def prompt_for(self, role: str, data: dict[str, Any]) -> str:
        """The role's INPUT JSON; the dossier (historian, composer) follows as a separate
        fenced JSON block, so quoted reference text stays data."""
        if "reference_dossier" not in data or role not in DOSSIER_ROLES or self.dossier is None:
            return render_prompt(role, data)
        rest = {k: v for k, v in data.items() if k != "reference_dossier"}
        rest["reference_dossier"] = "quoted below as a fenced JSON block"
        return render_prompt(role, rest) + "\n" + self.dossier.prompt_block()

    def note_citations(self, ids: list[str]) -> dict[str, Any]:
        chk = check_citations(ids, self.dossier)
        self.cited += [i for i in chk["accepted"] if i not in self.cited]
        self.rejected_items += [
            i for i in chk["rejected_dossier_item_ids"] if i not in self.rejected_items
        ]
        return chk

    def call(self, role: str, data: dict[str, Any], prompt: str | None = None) -> dict[str, Any]:
        spec = role_spec(role, self.guide)
        prompt = prompt if prompt is not None else self.prompt_for(role, data)
        tin = est_tokens(spec.system) + est_tokens(prompt)
        self._precheck(tin)
        entry: dict[str, Any] = {
            "seq": len(self.role_log) + 1,
            "role": role,
            "system_prompt_sha256": hashlib.sha256(spec.system.encode()).hexdigest()[:16],
            "input": data,
            "prompt": prompt,
        }
        self.role_log.append(entry)
        self.calls += 1
        t = time.monotonic()
        try:
            reply = self._bounded_provider().complete(spec.system, prompt)
        except ProviderError as e:
            entry.update(error=str(e), seconds=round(time.monotonic() - t, 2), est_tokens_in=tin)
            self.tok_in += tin
            raise Stop("provider_error", str(e)) from None
        tout = est_tokens(reply)
        self.tok_in += tin
        self.tok_out += tout
        parsed, err = parse_output(role, reply)
        entry.update(
            seconds=round(time.monotonic() - t, 2),
            est_tokens_in=tin,
            est_tokens_out=tout,
            raw_output=reply[:MAX_REPLY_CHARS],
            raw_output_truncated=len(reply) > MAX_REPLY_CHARS,
            output=parsed.model_dump(mode="json") if parsed is not None else None,
            parse_error=err,
        )
        entry["_parsed"] = parsed
        entry["_reply"] = reply[:MAX_REPLY_CHARS]
        if self.elapsed() > self.budget.max_wall_s:
            raise Stop("max_wall_time", f"{self.elapsed():.1f}s elapsed after {role}")
        return entry

    def structured(self, role: str, data: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
        entry = self.call(role, data)
        return entry["_parsed"], entry

    # ------------------------------------------------------------- deterministic stage
    def evaluate(self, role: str, source: str, ruleset: str) -> Version:
        v = Version(len(self.versions) + 1, role, source)
        self.versions.append(v)
        vdir = self.out / "versions"
        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / f"v{v.n}.msc").write_text(source, encoding="utf-8")
        try:
            ir, warnings = compile_source(source)
        except MusicaError as e:
            v.diagnostics = [d.to_dict() for d in e.diagnostics]
            return v
        v.compiled, v.ir = True, ir
        v.warnings = [w.to_dict() for w in warnings]
        v.theory = run_theory(ir, ruleset)
        if self.dossier is not None:
            v.anti_copy = self.dossier.anti_copy(ir)
        try:
            budget = self.max_render_bytes - sum(
                x.result.nbytes for x in self.versions if x.result is not None
            )
            check_render_budget(ir, self.sr, True, budget, analysis=True)
            res = render(ir, sr=self.sr, load_asset=self._loader(), max_bytes=budget)
        except (RenderError, AssetError) as e:
            v.render_error = str(e)
            return v
        v.result = res
        v.render_report = res.report
        v.analysis = evaluate(res.mix, res.sr)
        v.audio_problems = audio_checks(v.analysis, ir.duration)
        v.deficit = objective_deficit(v.analysis, ir.duration)
        d = self.tracker.observe(v.deficit["deficit"], self.elapsed(), self.est_cost())
        v.stop_decision = d.to_dict()
        return v

    def write_code(self, role: str, data: dict[str, Any], ruleset: str) -> Version:
        """Ask a code role for a program; feed compile/render errors back until it renders
        or the iteration cap is reached."""
        prompt: str | None = None
        while True:
            if len(self.versions) >= self.budget.max_iterations:
                raise Stop("max_iterations", f"{len(self.versions)} program versions written")
            entry = self.call(role, data, prompt)
            notes = entry.get("_parsed")
            if isinstance(notes, CodeNotes) and (notes.dossier_items_cited or self.dossier):
                entry["checks"] = self.note_citations(list(notes.dossier_items_cited))
            source = program_text(reply_text(entry))
            v = self.evaluate(role, source, ruleset)
            entry["program_version"] = v.n
            if v.rendered:
                return v
            problem: dict[str, Any] = (
                {"compile_diagnostics": v.diagnostics}
                if not v.compiled
                else {"render_error": v.render_error}
            )
            entry["revision_needed"] = problem
            prompt = (
                self.prompt_for(role, data)
                + f"\nYour program:\n```musicascript\n{source}```\n"
                + "It failed deterministic checks (JSON):\n"
                + json.dumps(problem, indent=1)
                + "\nFix every error and return the full corrected program."
            )

    # -------------------------------------------------------------------------- run
    def run(self) -> dict[str, Any]:
        stop_reason, detail = "completed", ""
        try:
            stop_reason = self._pipeline()
        except Stop as s:
            stop_reason, detail = s.reason, s.detail
        return self._finish(stop_reason, detail)

    def _pipeline(self) -> str:
        reason, v = self._main()
        if not v.flagged or self.dossier is None:
            return reason
        # One revision request for a final version the anti-copy check flagged (#157),
        # within the same budget; if the budget is spent, the version stays flagged.
        ac = v.anti_copy or {}
        self.anti_copy_revision = {"requested": True, "from_version": v.n}
        data = self._arranger_input(self.plans, v, None)
        data["anti_copy"] = {
            "request": anti_copy_request(ac),
            "flagged_items": ac.get("flagged_items", []),
        }
        try:
            nv = self.write_code("arranger", data, self.ruleset)
        except Stop as s:
            self.anti_copy_revision["stopped"] = s.reason
            return reason
        self.anti_copy_revision["to_version"] = nv.n
        return reason

    def _main(self) -> tuple[str, Version]:
        req = self.request
        knowledge = ctx.knowledge_input(self.profiles)
        hist_in: dict[str, Any] = {"request": req, "knowledge": knowledge}
        if self.dossier is not None:
            hist_in["reference_dossier"] = self.dossier.rendering()
        brief, e = self.structured("historian", hist_in)
        if isinstance(brief, HistorianBrief):
            item_ids = self.dossier.item_ids if self.dossier is not None else set()
            cited = [u.item_id for u in brief.dossier_items_used]
            e["checks"] = ctx.check_brief(brief, knowledge, item_ids)
            self.note_citations(cited)
            e["output"] = brief.model_dump(mode="json")
        h = brief.model_dump(mode="json") if brief else None

        plan, e = self.structured(
            "theorist",
            {"request": req, "historian": h, "rulesets": ctx.rulesets_input()},
        )
        if isinstance(plan, TheoryPlan):
            e["checks"] = ctx.check_plan(plan)
            e["output"] = plan.model_dump(mode="json")
        else:
            plan = TheoryPlan()
        t = plan.model_dump(mode="json")

        assets = ctx.asset_input(self.asset_search, req)
        self.shown_assets = {r["id"] for r in assets["results"]}
        orch, e = self.structured(
            "orchestrator",
            {
                "request": req,
                "theory_plan": t,
                "instrument_kinds": sorted(
                    k for k in ctx.device_catalogue() if not k.startswith("fx.")
                ),
                "asset_search": assets,
            },
        )
        if isinstance(orch, OrchestrationPlan):
            e["checks"] = ctx.check_orchestration(orch, assets)
            e["output"] = orch.model_dump(mode="json")
        o = orch.model_dump(mode="json") if orch else None
        allowed_assets = orch.asset_ids if isinstance(orch, OrchestrationPlan) else []

        sd, e = self.structured(
            "sound_designer",
            {
                "request": req,
                "orchestration": o,
                "device_catalogue": ctx.device_catalogue(),
                "asset_metadata": [r for r in assets["results"] if r["id"] in allowed_assets],
            },
        )
        if isinstance(sd, SoundDesign):
            e["checks"] = ctx.check_sound_design(sd, allowed_assets)
            e["output"] = sd.model_dump(mode="json")
        s = sd.model_dump(mode="json") if sd else None

        perf, _ = self.structured(
            "performance_designer",
            {"request": req, "theory_plan": t, "orchestration": o, "sound_design": s},
        )
        p = perf.model_dump(mode="json") if isinstance(perf, PerformancePlan) else None

        plans = {
            "request": req,
            "historian": h,
            "theory_plan": t,
            "orchestration": o,
            "sound_design": s,
            "performance": p,
        }
        self.plans, self.ruleset = plans, plan.ruleset
        comp_in = dict(plans)
        if self.dossier is not None:
            comp_in["reference_dossier"] = self.dossier.rendering()
        v = self.write_code("composer", comp_in, plan.ruleset)
        v = self.write_code("arranger", self._arranger_input(plans, v, None), plan.ruleset)
        for _ in range(self.budget.review_rounds):
            if v.stop_decision is not None and v.stop_decision["reason"] == "no_improvement":
                return "no_improvement", v
            crit = self._critique(v)
            if crit is None or crit.verdict == "accept" or not crit.revision_requests:
                return ("critic_accepted" if crit is not None else "completed"), v
            v = self.write_code("arranger", self._arranger_input(plans, v, crit), plan.ruleset)
        return "completed", v

    def _arranger_input(
        self, plans: dict[str, Any], v: Version, crit: Critique | None
    ) -> dict[str, Any]:
        assert v.ir is not None and v.analysis is not None
        return {
            **plans,
            "current_program": v.source,
            "ir_summary": ctx.ir_summary(v.ir),
            "theory_report": ctx.theory_summary(v.theory),
            "audio_metrics": ctx.audio_metrics(v.analysis),
            "audio_problems": v.audio_problems,
            "critique": crit.model_dump(mode="json") if crit is not None else None,
        }

    def _critique(self, v: Version) -> Critique | None:
        assert v.ir is not None and v.analysis is not None
        data = {
            "request": self.request,
            "program_version": v.n,
            "ir_summary": ctx.ir_summary(v.ir),
            "theory_report": ctx.theory_summary(v.theory),
            "audio_metrics": ctx.audio_metrics(v.analysis),
            "audio_problems": v.audio_problems,
        }
        crit, e = self.structured("critic", data)
        if not isinstance(crit, Critique):
            return None
        keys = set(ctx.CRITIC_METRICS) | set(data) | {"counts", "violations", "passed"}
        e["checks"] = ctx.check_critique(crit, keys)
        return crit

    # ------------------------------------------------------------------------ report
    def _finish(self, stop_reason: str, detail: str) -> dict[str, Any]:
        rendered = [v for v in self.versions if v.rendered]
        # prefer versions the anti-copy check did not flag (all of them without a dossier)
        rendered = [v for v in rendered if not v.flagged] or rendered
        clean = [v for v in rendered if not v.audio_problems]
        final = clean[-1] if clean else _best_by_deficit(rendered)
        final_rec: dict[str, Any] | None = None
        if final is not None and final.result is not None and final.ir is not None:
            (self.out / "piece.msc").write_text(final.source, encoding="utf-8")
            (self.out / "piece.ir.json").write_text(final.ir.to_json(), encoding="utf-8")
            export(final.result, self.out / "piece.wav", self.out / "stems")
            final_rec = {
                "version": final.n,
                "role": final.role,
                "ir_summary": ctx.ir_summary(final.ir),
                "theory": ctx.theory_summary(final.theory),
                "analysis": final.analysis,
                "audio_problems": final.audio_problems,
                "midi_used": bool(final.render_report and final.render_report.get("midi_used")),
                "anti_copy_flagged": final.flagged,
            }
        files = sorted(str(p.relative_to(self.out)) for p in self.out.rglob("*") if p.is_file())
        report = {
            "report_version": REPORT_VERSION,
            "request": self.request,
            "provider": self.prov.name,
            "ai_generated": self.prov.is_ai,
            "ok": final_rec is not None
            and not final_rec["audio_problems"]
            and not final_rec["anti_copy_flagged"],
            "stop_reason": stop_reason,
            "stop_detail": detail,
            "budget": dataclasses.asdict(self.budget),
            "usage": {
                "llm_calls": self.calls,
                "program_versions": len(self.versions),
                "wall_s": round(self.elapsed(), 2),
                "est_tokens_in": self.tok_in,
                "est_tokens_out": self.tok_out,
                "est_cost_usd": self.est_cost(),
                "token_estimate_method": TOKEN_ESTIMATE,
            },
            "stopping": self.tracker.report(),
            "profiles": self.profiles,
            "roles": [{k: v for k, v in e.items() if not k.startswith("_")} for e in self.role_log],
            "versions": [v.record() for v in self.versions],
            "final": final_rec,
            "files": files + ["report.json"],
        }
        if self.dossier is not None:
            report.update(self._dossier_report(final))
        (self.out / "report.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False, default=float), encoding="utf-8"
        )
        return report

    def _dossier_report(self, final: Version | None) -> dict[str, Any]:
        from .dossier import result_fields

        assert self.dossier is not None
        final_ac = final.anti_copy if final is not None else None
        return result_fields(
            self.dossier, self.cited, self.rejected_items, final_ac, self.anti_copy_revision
        )


def _best_by_deficit(rendered: list[Version]) -> Version | None:
    """The rendered version with the lowest finite objective-check deficit (earliest on
    ties); the last rendered one if none has a finite deficit."""
    scored = [
        (v.deficit["deficit"], i, v)
        for i, v in enumerate(rendered)
        if v.deficit is not None and math.isfinite(v.deficit["deficit"])
    ]
    if scored:
        return min(scored, key=lambda t: (t[0], t[1]))[2]
    return rendered[-1] if rendered else None


_CODE_FENCE = re.compile(r"```(?:musicascript|msc)[ \t]*\n(.*?)```", re.S)


def program_text(reply: str) -> str:
    """The MusicaScript block of a code role's reply (which may also hold a JSON block)."""
    m = _CODE_FENCE.search(reply)
    return extract_code(f"```\n{m.group(1)}```" if m else _JSON_FENCE.sub("", reply))


_JSON_FENCE = re.compile(r"```json\s*\n.*?```", re.S)


def reply_text(entry: dict[str, Any]) -> str:
    return str(entry.get("_reply", entry.get("raw_output", "")))


def run_theory(ir: MusicIR, ruleset: str) -> dict[str, Any]:
    """Validate with the planned ruleset; on a scope mismatch fall back to generic.ranges and
    record why."""
    try:
        return validate(ir, ruleset)
    except TheoryError as e:
        if ruleset == "generic.ranges":
            return {"error": str(e), "ruleset": ruleset}
        rep = run_theory(ir, "generic.ranges")
        rep["fallback_from"] = {"ruleset": ruleset, "reason": str(e)}
        return rep


def compose_team(
    request: str,
    out_dir: Path,
    provider: str | Provider = "scripted-fake",
    budget: Budget | None = None,
    profiles: list[str] | None = None,
    asset_search: ctx.AssetSearch | None | bool = True,
    sr: int = 48000,
    load_asset: AssetLoader | None = None,
    dossier: DossierContext | None = None,
    max_render_bytes: int | None = None,
) -> dict[str, Any]:
    """Run the multi-role agent.

    `provider` defaults to the non-AI `scripted-fake`: a real LLM is only used when named
    explicitly. `asset_search=True` searches the local registry if it exists; pass a callable
    to inject one, or None/False to skip it. With a search, `load_asset` defaults to the
    registry loader (`musicascript.assets.load_asset`, registered ids only, read-only); the
    render may only load ids that the search returned.

    `dossier` (#157): the historian and composer receive its bounded rendering, cited item
    ids are checked against it, every compiled version gets the anti-copy check, and a
    flagged final version earns one arranger revision within the budget. The report adds
    `dossier` (provenance), `anti_copy` and `warnings`."""
    prov = get_provider(provider) if isinstance(provider, str) else provider
    out_dir.mkdir(parents=True, exist_ok=True)
    search = ctx.default_asset_search() if asset_search is True else (asset_search or None)
    loader: AssetLoader | None = None
    if search is not None:
        loader = load_asset if load_asset is not None else _registry_loader
    return TeamRun(
        request,
        out_dir,
        prov,
        budget or Budget(),
        list(profiles or []),
        search,
        loader,
        sr,
        dossier=dossier,
        max_render_bytes=max_render_bytes,
    ).run()


def _registry_loader(asset_id: str, sr: int) -> Any:
    from musicascript.assets import load_asset

    return load_asset(asset_id, sr)
