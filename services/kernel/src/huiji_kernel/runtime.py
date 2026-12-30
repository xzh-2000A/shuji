from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable

from huiji_ledger import G1Store, HUIJI_ID

from .store import KernelEventStore
from .memory import SubjectMemory, public_memory
from .memory.experiences import list_experiences, record_experience as _record_experience
from .deliberation.epistemic import (
    list_counterexamples,
    list_guesses,
    record_counterexample as _record_counterexample,
    record_guess as _record_guess,
)
from .models import SUBJECT_ID, uid, iso, parse_time
from .clock import utc_now
from .interoception import sample_resources
from .goals import new_goal
from .attention import allocate
from .decisions import build_decision
from .reflection import reflect


class KernelError(RuntimeError):
    pass


FOCUS_REVISION_DELTA = -0.5


class CognitiveKernel:
    """G2 认知内核：目标/内感受/情绪评价衰减/注意/真实模型审议/决定/反思回写。"""

    def __init__(
        self,
        ledger: G1Store,
        *,
        now_fn: Callable[[], datetime] = utc_now,
        appraiser: Callable[[str], dict] | None = None,
        deliberator: Callable[[dict], dict] | None = None,
        adapter: Any | None = None,
        memory: Any | None = None,
    ) -> None:
        self.store = KernelEventStore(ledger)
        self.ledger = ledger
        self.now_fn = now_fn
        # 枢机真实登记的主体与材料（服务端 data/huiji.sqlite 的只读投影）；不是新造的记忆库。
        self.memory = memory if memory is not None else SubjectMemory()
        if appraiser is None:
            from integrations.affect_fatima.adapter import FatimaAdapter

            self._fatima = adapter or FatimaAdapter()
            self.appraiser = None
        else:
            self._fatima = None
            self.appraiser = appraiser
        self.deliberator = deliberator
        self.graph = None

    def _now(self) -> datetime:
        return self.now_fn().astimezone(timezone.utc)

    # ---- goals & interoception -------------------------------------------------
    def register_goal(
        self,
        title: str,
        *,
        priority: float = 0.5,
        due_at: str | None = None,
        required_memory_mb: float = 0.0,
        goal_id: str | None = None,
        idempotency_key: str | None = None,
        source_ref: str | None = None,
    ) -> dict:
        payload = new_goal(title=title, priority=priority, due_at=due_at, required_memory_mb=required_memory_mb, now=self._now(), goal_id=goal_id, source_ref=source_ref)
        e = self.store.append("g2.goal_registered", payload, idempotency_key=idempotency_key)
        payload["event_id"] = str(e.get("id", ""))
        return payload

    def goals(self) -> list[dict]:
        rows = {}
        for e in self.store.events("g2.goal_registered"):
            p = e.get("payload", {})
            rows[p.get("goal_id")] = p
        return list(rows.values())

    def record_resource_reading(self, resources: dict | None = None) -> dict:
        r = resources or sample_resources(self._now())
        r = dict(r)
        r["resource_id"] = uid("resources")
        r["recorded_at"] = iso(self._now())
        r["layer"] = "observation"
        r["subject_id"] = SUBJECT_ID
        self.store.append("g2.internal_state", r)
        return r

    def resources(self) -> dict:
        rows = self.store.events("g2.internal_state")
        return dict(rows[-1].get("payload", {})) if rows else self.record_resource_reading()

    # ---- layered records -------------------------------------------------------
    def record_observation(self, *, signal: str, content: str, source: str, goal_id: str | None = None, occurred_at: str | None = None) -> dict:
        if signal not in {"progress", "threat", "neutral"}:
            raise ValueError("signal must be progress, threat or neutral")
        record = {
            "record_id": uid("observation"),
            "event_id": "",
            "signal": signal,
            "content": content,
            "source": source,
            "goal_id": goal_id,
            "occurred_at": occurred_at or iso(self._now()),
            "recorded_at": iso(self._now()),
            "layer": "observation",
            "subject_id": SUBJECT_ID,
        }
        ev = self.store.append("g2.observation", record)
        record["event_id"] = str(ev.get("id", ""))
        return record

    def record_self_report(self, content: str, context: str | None = None) -> dict:
        rec = {"record_id": uid("self_report"), "content": content, "context": context, "source": SUBJECT_ID, "recorded_at": iso(self._now()), "layer": "self_report", "subject_id": SUBJECT_ID}
        ev = self.store.append("g2.self_report", rec)
        rec["event_id"] = str(ev.get("id", ""))
        return rec

    def record_candidate(self, kind: str, content: dict, source: str) -> dict:
        rec = {"record_id": uid("candidate"), "kind": kind, "content": content, "source": source, "recorded_at": iso(self._now()), "layer": "candidate", "subject_id": SUBJECT_ID}
        ev = self.store.append("g2.candidate", rec)
        rec["event_id"] = str(ev.get("id", ""))
        return rec

    def record_fact(self, content: str, *, verified_by: str, evidence: str) -> dict:
        if not verified_by or not evidence:
            raise ValueError("fact requires verified_by and evidence")
        rec = {"record_id": uid("fact"), "content": content, "verified_by": verified_by, "evidence": evidence, "recorded_at": iso(self._now()), "layer": "fact", "subject_id": SUBJECT_ID}
        ev = self.store.append("g2.fact", rec)
        rec["event_id"] = str(ev.get("id", ""))
        return rec

    # ---- R1 十二类对象的一等记录：经历 / 猜测 / 反例（领域模块实名实现，这里保留内核入口）---
    # 归位：经历→memory/experiences.py；猜测/反例→deliberation/epistemic.py。两类事件都走 KernelEventStore→G1 账本。
    def record_experience(
        self,
        *,
        content: str,
        source: str,
        certainty: str = "unverified",
        evidence_refs: list[str] | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        """经历：把一段亲历的经过追加为不可变 episodic 记忆（memory_type=experience）。"""
        return _record_experience(
            self.ledger,
            content=content,
            source=source,
            certainty=certainty,
            evidence_refs=evidence_refs,
            idempotency_key=idempotency_key,
        )

    def experiences(self) -> list[dict]:
        return list_experiences(self.ledger)

    def record_guess(
        self,
        *,
        content: str,
        expected_signal: str | None = None,
        about: str | None = None,
        goal_id: str | None = None,
        observation_id: str | None = None,
        source_decision_id: str | None = None,
        basis_refs: list[str] | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        """猜测：可错的预测或解释，layer=guess、epistemic_status=guessed，不是事实。"""
        return _record_guess(
            self.store,
            content=content,
            expected_signal=expected_signal,
            about=about,
            goal_id=goal_id,
            observation_id=observation_id,
            source_decision_id=source_decision_id,
            basis_refs=basis_refs,
            idempotency_key=idempotency_key,
            now_fn=lambda: iso(self._now()),
        )

    def record_counterexample(self, *, guess_id: str, description: str, evidence_refs: list[str], idempotency_key: str | None = None) -> dict:
        """反例：某条猜测被证据否定，追加记录；原猜测保留可查，不被删除或改写。"""
        return _record_counterexample(
            self.store,
            guess_id=guess_id,
            description=description,
            evidence_refs=evidence_refs,
            idempotency_key=idempotency_key,
            now_fn=lambda: iso(self._now()),
        )

    def counterexamples(self) -> list[dict]:
        return list_counterexamples(self.store)

    def guesses(self) -> list[dict]:
        return list_guesses(self.store)

    def events(self, event_type: str | None = None) -> list[dict]:
        return self.store.events(event_type)

    def latest_observation(self) -> dict | None:
        rows = self.store.events("g2.observation")
        return rows[-1].get("payload") if rows else None

    def _find_observation(self, record_id: str) -> dict:
        for e in self.store.events("g2.observation"):
            p = e.get("payload", {})
            if p.get("record_id") == record_id:
                return p
        raise KernelError(f"observation not found: {record_id}")

    # ---- affect ----------------------------------------------------------------
    def _appraise(self, observation: dict, now: datetime) -> tuple[dict, dict | None, int, str | None]:
        """Appraise with the real FAtiMA engine after decaying the persisted prior state."""
        signal = observation.get("signal", "neutral")
        prior_rows = self.store.events("g2.affect_state")
        prior: dict | None = None
        prior_recorded_at: str | None = None
        elapsed_ticks = 0
        if prior_rows:
            last = prior_rows[-1].get("payload", {})
            prior = {
                "mood": float(last.get("mood", 0.0) or 0.0),
                "emotions": [{"type": e.get("type"), "intensity": float(e.get("intensity", 0.0))} for e in last.get("emotions", []) or []],
            }
            prior_recorded_at = last.get("recorded_at")
            try:
                last_time = parse_time(prior_recorded_at or "")
            except Exception:
                last_time = now
            elapsed_ticks = max(0, int(round(max(0.0, (now - last_time).total_seconds()))))
        if self._fatima is not None:
            raw = self._fatima.step(signal, prior=prior, elapsed_ticks=elapsed_ticks)
        else:
            raw = dict(self.appraiser(signal))
            raw.setdefault("engine", "custom-appraiser")
            raw.setdefault("elapsed_ticks", 0)
            raw.setdefault("prior_decayed", None)
        raw["signal"] = raw.get("signal", signal)
        raw["elapsed_ticks"] = int(raw.get("elapsed_ticks", elapsed_ticks) or 0)
        raw["subject_id"] = SUBJECT_ID
        return raw, prior, elapsed_ticks, prior_recorded_at

    # ---- reflection revisions --------------------------------------------------
    def revision_retractions(self) -> list[dict]:
        """Append-only corrections that stop a prior misattributed revision applying to later cycles."""
        return [dict(e.get("payload", {})) for e in self.store.events("g2.focus_revision_retraction")]

    def active_revisions(self) -> list[dict]:
        retracted = {str(p.get("target_revision_id")) for p in self.revision_retractions() if p.get("status", "retracted") == "retracted"}
        return [
            dict(e.get("payload", {}))
            for e in self.store.events("g2.focus_revision")
            if e.get("payload", {}).get("status", "active") == "active" and str(e.get("payload", {}).get("revision_id")) not in retracted
        ]

    def reflections(self) -> list[dict]:
        return [dict(e.get("payload", {})) for e in self.store.events("g2.reflection")]

    def reflect_latest(self, observation_id: str | None = None, *, expected_signal: str | None = None) -> dict:
        rows = self.store.events("g2.decision")
        if not rows:
            raise KernelError("no decision to reflect")
        decision = rows[-1].get("payload", {})
        obs = self._find_observation(observation_id) if observation_id else self.latest_observation()
        if obs is None:
            raise KernelError("no observation")
        rec = reflect(decision, obs, now=self._now(), expected_signal=expected_signal)
        ev = self.store.append("g2.reflection", rec)
        rec["event_id"] = str(ev.get("id", ""))
        return rec

    def retract_focus_revision(self, revision_id: str, *, reason: str, evidence_refs: list[str]) -> dict:
        """Append a retraction; the original revision and reflection remain readable in the ledger."""
        original = next((dict(e.get("payload", {})) for e in self.store.events("g2.focus_revision") if e.get("payload", {}).get("revision_id") == revision_id), None)
        if original is None:
            raise KernelError(f"revision not found: {revision_id}")
        if not reason.strip() or not evidence_refs:
            raise ValueError("retraction requires a reason and evidence_refs")
        existing = next((p for p in self.revision_retractions() if p.get("target_revision_id") == revision_id and p.get("status", "retracted") == "retracted"), None)
        if existing is not None:
            return {**existing, "replayed": True}
        retraction = {
            "retraction_id": uid("retraction"),
            "target_revision_id": revision_id,
            "target_goal_id": original.get("goal_id"),
            "target_source_reflection_id": original.get("source_reflection_id"),
            "reason": reason,
            "evidence_refs": evidence_refs,
            "status": "retracted",
            "layer": "revision_correction",
            "subject_id": SUBJECT_ID,
            "created_at": iso(self._now()),
            "boundary": "撤回只阻止该错误修订在未来注意轮次中继续生效；原修订、原决定、原反思与历史影响均保留，不重写过去。",
        }
        ev = self.store.append("g2.focus_revision_retraction", retraction)
        retraction["event_id"] = str(ev.get("id", ""))
        return {**retraction, "replayed": False}

    def commit_reflection(self, reflection_id: str | None = None) -> dict:
        """Turn a candidate reflection into an explicit revision applied to later cycles only."""
        if not self.store.events("g2.reflection"):
            raise KernelError("no reflection to commit")
        rec = None
        if reflection_id:
            for e in self.store.events("g2.reflection"):
                p = e.get("payload", {})
                if p.get("reflection_id") == reflection_id:
                    rec = p
                    break
            if rec is None:
                raise KernelError(f"reflection not found: {reflection_id}")
        else:
            rec = self.store.events("g2.reflection")[-1].get("payload", {})
        now = self._now()
        if rec.get("revision_candidate") != "revise_focus":
            return {"committed": False, "reason": "no_revision_candidate", "reflection_id": rec.get("reflection_id"), "revision_candidate": rec.get("revision_candidate")}
        existing = [e.get("payload", {}) for e in self.store.events("g2.focus_revision") if e.get("payload", {}).get("source_reflection_id") == rec.get("reflection_id")]
        if existing:
            return {"committed": True, "replayed": True, **existing[-1]}
        decision = next((e.get("payload", {}) for e in self.store.events("g2.decision") if e.get("payload", {}).get("decision_id") == rec.get("decision_id")), None)
        if decision is None:
            raise KernelError(f"decision referenced by reflection not found: {rec.get('decision_id')}")
        goal_id = decision.get("goal_id")
        if not goal_id:
            return {"committed": False, "reason": "decision_without_goal", "reflection_id": rec.get("reflection_id")}
        revision = {
            "revision_id": uid("revision"),
            "kind": "priority_adjustment",
            "goal_id": goal_id,
            "priority_delta": FOCUS_REVISION_DELTA,
            "source_reflection_id": rec.get("reflection_id"),
            "source_decision_id": decision.get("decision_id"),
            "reason": f"reflection discrepancy: expected {rec.get('expected')} observed {rec.get('observed')}; demote focus priority for later cycles",
            "status": "active",
            "layer": "revision",
            "subject_id": SUBJECT_ID,
            "created_at": iso(now),
        }
        ev = self.store.append("g2.focus_revision", revision)
        revision["event_id"] = str(ev.get("id", ""))
        return {"committed": True, "replayed": False, **revision}

    # ---- cognitive cycle -------------------------------------------------------
    def _deliberate(self) -> Callable[[dict], dict]:
        if self.deliberator is None:
            # R1 直接接入 DSH：HUIJI_COGNITION_MODEL=dsh 时由 DSH 宿主当前默认模型经网关桥
            # 完成本轮真实审议；旧 Ollama 端点仅作为显式可选路径保留，不在 DSH 失败时自动顶替。
            # litellm 为库级统一路由可选路径，同样不顶替 DSH，未装库/未配置时显式报错。
            from .deliberation.model import (
                DshBridgeDeliberator,
                LiteLLMDeliberator,
                ModelDeliberator,
                cognition_model_mode,
            )

            mode = cognition_model_mode()
            if mode == "dsh":
                self.deliberator = DshBridgeDeliberator.from_settings().deliberate
            elif mode == "litellm":
                self.deliberator = LiteLLMDeliberator.from_settings().deliberate
            else:
                self.deliberator = ModelDeliberator.from_settings().deliberate
        return self.deliberator

    def appraise(self, observation_id: str | None = None) -> dict:
        """对一条观察做一次真实情感评价（FAtiMA/FAtiMA 适配器 + 前次情绪衰减），写 g2.appraisal 与 g2.affect_state。

        每条观察只评价一次：若该观察已有评价，直接返回已入账的原评价与当时情绪状态（replayed=True），
        不重复衰减、不覆盖。cycle() 与此方法共用同一评价入口，DSH 可经网关直接请求评价。
        """
        now = self._now()
        observation = self._find_observation(observation_id) if observation_id else self.latest_observation()
        if observation is None:
            raise KernelError("no observation to process")
        oid = observation.get("record_id")
        for e in self.store.events("g2.appraisal"):
            old = dict(e.get("payload", {}))
            if old.get("observation_id") == oid:
                affect = next(
                    (dict(se.get("payload", {})) for se in self.store.events("g2.affect_state") if se.get("payload", {}).get("appraisal_id") == old.get("appraisal_id")),
                    None,
                )
                return {"observation": observation, "appraisal": old, "affect_state": affect, "replayed": True}
        raw, prior, elapsed_ticks, prior_recorded_at = self._appraise(observation, now)
        appraisal = {
            "appraisal_id": uid("appraisal"),
            "recorded_at": iso(now),
            "observation_id": oid,
            "goal_id": observation.get("goal_id"),
            "layer": "appraisal",
            "subject_id": SUBJECT_ID,
            **raw,
        }
        ae = self.store.append("g2.appraisal", appraisal)
        appraisal["event_id"] = str(ae.get("id", ""))

        affect_state = {
            "state_id": uid("affect"),
            "recorded_at": iso(now),
            "observation_id": oid,
            "appraisal_id": appraisal["appraisal_id"],
            "engine": raw.get("engine"),
            "mood": raw.get("mood", 0.0),
            "emotions": raw.get("emotions", []) or [],
            "elapsed_ticks": int(raw.get("elapsed_ticks", elapsed_ticks) or 0),
            "decay": {
                "applied": bool(prior is not None and elapsed_ticks > 0),
                "elapsed_ticks": elapsed_ticks,
                "prior_recorded_at": prior_recorded_at,
                "prior_mood": prior["mood"] if prior else None,
                "prior_emotions": prior["emotions"] if prior else [],
                "prior_decayed": raw.get("prior_decayed"),
            },
            "layer": "affect_state",
            "subject_id": SUBJECT_ID,
        }
        se = self.store.append("g2.affect_state", affect_state)
        affect_state["event_id"] = str(se.get("id", ""))
        return {"observation": observation, "appraisal": appraisal, "affect_state": affect_state, "replayed": False}

    def cycle(self, observation_id: str | None = None) -> dict:
        now = self._now()
        observation = self._find_observation(observation_id) if observation_id else self.latest_observation()
        if observation is None:
            raise KernelError("no observation to process")
        resources = self.resources()
        goals = self.goals()
        ap = self.appraise(observation.get("record_id"))
        appraisal = dict(ap["appraisal"])
        affect_state = dict(ap["affect_state"] or {})

        revisions = self.active_revisions()
        attention = allocate(goals, observation.get("goal_id"), appraisal, resources, now, revisions=revisions)
        attention.update(
            {
                "attention_id": uid("attention"),
                "observation_id": observation.get("record_id"),
                "resource_id": resources.get("resource_id"),
                "created_at": iso(now),
                "layer": "attention",
                "subject_id": SUBJECT_ID,
            }
        )
        aa = self.store.append("g2.attention", attention)
        attention["event_id"] = str(aa.get("id", ""))

        # 检索枢机（self:huiji）已有的真实登记材料，作为本轮审议的背景输入；
        # 材料状态保持 registered_unverified，不是本轮事实层结论。
        subject_memory = self.memory.recall_for(observation, goals, selected_goal_id=attention.get("selected"))
        memorized = public_memory(subject_memory)

        deliberator = self._deliberate()
        if self.graph is None:
            from graph.langgraph.cognitive_cycle import build_cognitive_graph

            self.graph = build_cognitive_graph(deliberator)
        out = self.graph.invoke(
            {
                "observation": observation,
                "appraisal": appraisal,
                "attention": attention,
                "reflection_revisions": revisions,
                "subject_memory": subject_memory,
            }
        )
        deliberation = dict(out["deliberation"])
        deliberation.update(
            {
                "deliberation_id": uid("deliberation"),
                "observation_id": observation.get("record_id"),
                "attention_id": attention["attention_id"],
                "created_at": iso(now),
                "layer": "deliberation",
                "subject_id": SUBJECT_ID,
                "attention_revisions": [r.get("revision_id") for r in revisions],
                # 持久记录只留来源、命中 id 与哈希，全文摘录不进记录。
                "subject_memory": memorized,
            }
        )
        de = self.store.append("g2.deliberation", deliberation)
        deliberation["event_id"] = str(de.get("id", ""))

        decision = build_decision(attention, observation, appraisal, deliberation=deliberation, now=now)
        decision.update(
            {
                "layer": "decision",
                "subject_id": SUBJECT_ID,
                "appraisal_id": appraisal["appraisal_id"],
                "deliberation_id": deliberation["deliberation_id"],
                "resource_id": resources.get("resource_id"),
                "attention_revisions": [r.get("revision_id") for r in revisions],
            }
        )
        dec = self.store.append("g2.decision", decision)
        decision["event_id"] = str(dec.get("id", ""))
        return {
            "observation": observation,
            "resources": resources,
            "appraisal": appraisal,
            "affect_state": affect_state,
            "attention": attention,
            "deliberation": deliberation,
            "decision": decision,
            "reflection_revisions": revisions,
            # 返回给调用方的是带有限摘录的当轮检索上下文，便于核对材料确实进入了提示。
            "subject_memory": subject_memory,
        }
