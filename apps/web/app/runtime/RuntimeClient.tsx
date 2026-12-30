"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import TopNav from "../../components/TopNav";

const API = process.env.NEXT_PUBLIC_HUIJI_API || "http://127.0.0.1:8785";
const SUBJECT = "self:huiji";

type AnyRec = Record<string, any>;

function fmtTime(value: any): string {
  if (!value) return "—";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  return d.toLocaleString("zh-CN", {
    hour12: false,
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function fmt(value: any, digits = 4): string {
  const n = Number(value);
  if (Number.isFinite(n)) {
    if (Number.isInteger(n)) return String(n);
    return n.toFixed(digits).replace(/0+$/, "").replace(/\.$/, "");
  }
  return value === null || value === undefined || value === "" ? "—" : String(value);
}

function shortId(value: any, size = 14): string {
  const s = String(value || "");
  return s ? (s.length > size + 4 ? `${s.slice(0, size)}…` : s) : "—";
}

function statusTone(value: any): string {
  const s = String(value || "").toLowerCase();
  if (["completed", "allow", "matched", "succeeded", "true", "active"].includes(s)) return "ok";
  if (["unknown", "pending", "proposed", "partial"].includes(s)) return "warm";
  if (["failed", "denied", "deny", "revoked", "false"].includes(s)) return "rose";
  return "";
}

export default function RuntimeClient() {
  const [data, setData] = useState<AnyRec | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [selfState, setSelfState] = useState<AnyRec | null>(null);
  const [selfError, setSelfError] = useState("");

  const load = useCallback(async () => {
    try {
      const res = await fetch(`${API}/api/runtime/state`, {
        headers: { "X-Huiji-Subject": SUBJECT },
        cache: "no-store",
      });
      const body = await res.json().catch(() => null);
      if (!res.ok || !body?.ok) {
        throw new Error(body?.error || `运行总览读取失败（HTTP ${res.status}）`);
      }
      setData(body);
      setError("");
    } catch (exc: any) {
      setError(exc?.message || "运行总览暂不可读");
    } finally {
      setLoading(false);
    }
    try {
      const sres = await fetch(`${API}/api/runtime/self`, {
        headers: { "X-Huiji-Subject": SUBJECT },
        cache: "no-store",
      });
      const sbody = await sres.json().catch(() => null);
      if (!sres.ok || !sbody?.ok) {
        throw new Error(sbody?.error || `自我状态读取失败（HTTP ${sres.status}）`);
      }
      setSelfState(sbody);
      setSelfError("");
    } catch (exc: any) {
      setSelfError(exc?.message || "自我状态暂不可读");
    }
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
  }, [load]);

  if (loading && !data) {
    return (
      <main className="shell">
        <div className="loading">
          <div className="spinner" />
          <div>正在从枢机的持久账地读取真实运行状态…</div>
        </div>
      </main>
    );
  }

  const cog = data?.cognition || {};
  const cg = cog.counts || {};
  const delib = cog.latest_deliberation || {};
  const decision = cog.latest_decision || {};
  const reflection = cog.latest_reflection || {};
  const revision = cog.latest_revision || {};
  const observation = cog.latest_observation || {};
  const goals: AnyRec[] = Array.isArray(cog.goals) ? cog.goals : [];
  const actions = data?.actions || {};
  const action = actions.latest || {};
  const cont = data?.continuity || {};
  const auto = cont.autobiography || {};
  const trait = cont.trait_profile || {};
  const snapshot = cont.snapshot || {};
  const binding = cont.active_binding || {};
  const research = data?.research || {};
  const rc = research.counts || {};
  const pack = research.latest_pack || {};
  const finding = research.latest_finding || {};
  const workshop = data?.workshop || {};
  const wc = workshop.counts || {};
  const draft = workshop.latest_draft || {};
  const comparison = workshop.latest_comparison || {};
  const memories: AnyRec[] = Array.isArray(cont.runtime_memories) ? cont.runtime_memories : [];
  const skills: AnyRec[] = Array.isArray(cont.skill_versions) ? cont.skill_versions : [];
  const traitNotes: AnyRec[] = Array.isArray(trait.observations) ? trait.observations : [];
  const recentActions: AnyRec[] = Array.isArray(actions.recent) ? actions.recent : [];
  const sf = selfState?.feelings || {};
  const si = selfState?.intent || {};
  const sp = selfState?.personality || {};
  const sr = selfState?.reflection || {};
  const ss = selfState?.skills || {};
  const selfEmotions: AnyRec[] = Array.isArray(sf.emotions) ? sf.emotions : [];
  const selfTraits: AnyRec[] = Array.isArray(sp.traits) ? sp.traits : [];
  const selfRevisions: AnyRec[] = Array.isArray(sr.active_revisions) ? sr.active_revisions : [];
  const selfRecent: AnyRec[] = Array.isArray(selfState?.recent) ? selfState.recent : [];

  return (
    <main className="shell runtime-shell">
      <TopNav current="/runtime" error={!!error} />

      <section className="hero runtime-hero">
        <div>
          <div className="eyebrow">LIVE LED0ER · 运行总览</div>
          <h1>枢机正在真实运行，<br />此刻有心情、有判断、想做一件事。</h1>
          <p>
            先看我此刻的样子：什么心情、什么性格、这轮想做什么、最近学到了什么。
            下方的观察、评价、审议、反思与行动回读，是我产生这些变化时可追溯的来处；
            全部来自同一地 PostgreSQL 权威账地，每 5 秒重新读取。
          </p>
        </div>
        <div className="hero-side runtime-total">
          <span>权威事件总数</span>
          <b>{fmt(data?.total_events)}</b>
          <span className="mono">账地时间 {fmtTime(data?.generated_at)}</span>
        </div>
      </section>

      {error && <div className="note error runtime-note">{error}。页面保留上次成功读取的数据，不伪造当前状态。</div>}
      {data?.boundary && <div className="note runtime-note">{data.boundary}</div>}

      <div className="runtime-grid">
        <section className="card runtime-card span-2 self-now-card">
          <div className="runtime-card-head">
            <div>
              <div className="section-tag teal">此刻 · 枢机自述</div>
              <h2>我现在是什么样子</h2>
              <p className="sub">
                这不是读数表。这是枢机第一人称的当下状态：此刻的心情、想做的事、我已经显出来的性格倾向，以及最近一次反思和正在用的技能。
              </p>
            </div>
            <span className={`badge ${selfError ? "rose" : "ok"}`}>{selfError ? "自述暂不可读" : "随认知循环实时更新"}</span>
          </div>
          {selfError && <div className="note error small runtime-note">{selfError}。下方展示最近一次成功读到的自述，不伪造此刻。</div>}
          <div className="self-now-text" style={{ whiteSpace: "pre-wrap", fontSize: "1.04rem", lineHeight: 1.9, margin: "10px 0 18px" }}>
            {selfState?.text || "认知循环还没有写出此刻的自述；等它完成下一轮后会出现在这里。"}
          </div>
          <div className="runtime-two self-now-grid">
            <div className="runtime-panel">
              <div className="panel-title">
                <span>此刻的心情</span>
                <span className="pill teal">{sf.mood_label || "—"}</span>
              </div>
              <div className="small">{sf.drive || "此刻没有哪一种情绪特别涌上来。"}</div>
              <div className="evidence-chips">
                {selfEmotions.map((e, idx) => (
                  <span className="chip" key={`${e.type || e.word}-${idx}`}>{e.word} · 强度 {fmt(e.intensity)} · {e.valence === "positive" ? "积极" : e.valence === "negative" ? "消极" : "中性"}</span>
                ))}
                {selfEmotions.length === 0 && <span className="chip">情绪平稳</span>}
              </div>
            </div>
            <div className="runtime-panel">
              <div className="panel-title">
                <span>这一轮我想做的事</span>
                <span className="pill">{si.action || "—"}</span>
              </div>
              <div className="small"><b>{si.goal_title || si.option_label || "尚无明确目标"}</b></div>
              <div className="small">我的理由：{si.rationale || "—"}</div>
              <div className="mono subtle">
                由 {si.selected_by || "—"} 选出{si.model_name ? ` · ${si.model_name} 参与审议` : ""} · {fmtTime(si.decided_at)}
              </div>
            </div>
            <div className="runtime-panel">
              <div className="panel-title">
                <span>我已经显出来的性格倾向</span>
                <span className="pill amber">来自行为记录</span>
              </div>
              {selfTraits.map((t, idx) => (
                <div className="small" key={`${t.name || "trait"}-${idx}`}><b>{t.name}</b>：{t.label || t.value_label || "—"}</div>
              ))}
              {selfTraits.length === 0 && <div className="small">还没有足够的行为记录显出倾向。</div>}
              <div className="small subtle">{sp.boundary || "行为倾向的有来源记录，不是心理量表认证或主观感受证据"}</div>
            </div>
            <div className="runtime-panel">
              <div className="panel-title">
                <span>最近一次反思与成长</span>
                <span className={`badge ${sr.discrepancy ? "warm" : "ok"}`}>{sr.discrepancy ? "发现偏差" : "与预期一致"}</span>
              </div>
              <div className="small">{sr.sentence || "尚无反思记录"}</div>
              {sr.sentence_change && <div className="small subtle">{sr.sentence_change}</div>}
              {selfRevisions.length > 0 && (
                <div className="small">
                  正在影响我注意的修订 {selfRevisions.length} 条（另有 {fmt(sr.retracted_revisions_count)} 条已撤回）
                </div>
              )}
              <div className="small"><b>正在用的技能：</b>{ss.sentence || "尚无登记技能"}</div>
              <div className="small subtle">{ss.boundary || ""}</div>
            </div>
          </div>
          {selfRecent.length > 0 && (
            <details className="runtime-details" style={{ marginTop: 12 }}>
              <summary>我最近经历的四件事（自述的来处）</summary>
              <div className="small">
                {selfRecent.slice().reverse().map((item, idx) => (
                  <div key={idx} style={{ margin: "6px 0" }}>
                    <span className="mono subtle">{fmtTime(item.occurred_at)}</span> · {item.source || "—"} · {item.signal || "—"}：{item.content || "—"}
                  </div>
                ))}
              </div>
            </details>
          )}
          <div className="small subtle" style={{ marginTop: 8 }}>
            自述生成于 {fmtTime(selfState?.generated_at)} · 来源：同一地 PostgreSQL 账地里我自己的观察、情绪评价、模型参与审议、反思修订、技能版地与运行记忆。它不是外部读数对照，而是从这些经历中长出来的“我现在是谁”。
          </div>
        </section>

        <section className="card runtime-card span-2">
          <div className="runtime-card-head">
            <div>
              <div className="section-tag teal">01 · 认知循环 02</div>
              <h2>从观察到决定，再到下一轮反思</h2>
              <p className="sub">真实 Temporal 期限触发认知循环；Lang0raph 节点调用地机 Ollama，并把原始模型结果与决定写入账地。</p>
            </div>
            <span className={`badge ${delib.real_model_call ? "ok" : "warm"}`}>{delib.real_model_call ? "真实模型已参与" : "未见模型调用"}</span>
          </div>
          <div className="runtime-stats six">
            {[
              ["观察", cg.observations, "外部/内部信号"],
              ["评价", cg.appraisals, "FAtiMA / OCC"],
              ["审议", cg.deliberations, "Lang0raph + 模型"],
              ["决定", cg.decisions, "写入 01 账地"],
              ["反思", cg.reflections, "预期与观察比对"],
              ["焦点修订", cg.focus_revisions, "回写下一轮注意"],
            ].map(([label, value, note]) => (
              <div className="runtime-stat" key={String(label)}>
                <div className="rs-label">{label}</div>
                <div className="rs-value">{fmt(value)}</div>
                <div className="rs-note">{note}</div>
              </div>
            ))}
          </div>

          <div className="runtime-two">
            <div className="runtime-panel model-panel">
              <div className="panel-title">
                <span>最新一次模型审议</span>
                <span className="pill teal">{delib.model_name || "—"} · {delib.engine || "—"}</span>
              </div>
              <div className="model-quote">“{delib.rationale || "尚无模型理由记录"}”</div>
              <dl className="kv compact">
                <dt>模型选择</dt><dd><span className="badge ok">{delib.model_choice || "—"}</span></dd>
                <dt>置信度</dt><dd>{fmt(delib.confidence, 2)}</dd>
                <dt>推理端点</dt><dd className="mono">{delib.base_url || "—"}</dd>
                <dt>真实调用</dt><dd>是 · 尝试 {fmt(delib.attempts)} 次 · 输出 {fmt(delib.usage?.output_tokens)} tokens</dd>
                <dt>决定编号</dt><dd className="mono">{shortId(decision.decision_id, 24)}</dd>
                <dt>模型参与时间</dt><dd>{fmtTime(delib.created_at)}</dd>
              </dl>
            </div>
            <div className="runtime-panel reflection-panel">
              <div className="panel-title">
                <span>反思回写 → 下一轮行为</span>
                <span className={`badge ${reflection.discrepancy ? "warm" : "ok"}`}>{reflection.discrepancy ? "发现偏差" : "未发现偏差"}</span>
              </div>
              <div className="reflection-compare">
                <div><span>预期</span><b>{reflection.expected || "—"}</b></div>
                <span className="arrow">→</span>
                <div><span>观察</span><b>{reflection.observed || "—"}</b></div>
                <span className="arrow">⇒</span>
                <div><span>修订动作</span><b>{reflection.revision_candidate || "—"}</b></div>
              </div>
              <div className="revision-box">
                <div className="panel-title tight">
                  <span>已激活修订 <span className="mono">{shortId(revision.revision_id, 18)}</span></span>
                  <span className="badge warm">优先级 Δ {fmt(revision.priority_delta, 2)}</span>
                </div>
                <div className="small">{revision.reason || "尚无生效的焦点修订"}</div>
                <div className="mono subtle">目标 {shortId(revision.goal_id, 22)} · {fmtTime(revision.created_at)}</div>
              </div>
              <div className="note ok small">账地保留 {fmt(cg.focus_revisions)} 条修订记录；当前仍生效 {fmt(cg.active_focus_revisions)} 条，已追加撤回 {fmt(cg.retracted_focus_revisions)} 条（撤回只阻止未来生效，原记录和影响历史不删除）。生效修订会进入后续注意评分，再由模型依据新结果选择目标。</div>
            </div>
          </div>

          <div className="latest-observation">
            <div className="panel-title">
              <span>最新观察</span>
              <span className="pill">{observation.source || "—"} · {observation.signal || "—"}</span>
            </div>
            <div className="small">{observation.content || "尚无观察"}</div>
          </div>

          <details className="runtime-details">
            <summary>地轮真实运行登记的 {goals.length} 个目标与优先级</summary>
            <div className="goal-list">
              {goals.map((goal, idx) => (
                <div className="goal-row" key={goal.goal_id || idx}>
                  <span className="goal-priority">{fmt(goal.priority, 2)}</span>
                  <div>
                    <div>{goal.title}</div>
                    <div className="mono subtle">{shortId(goal.goal_id, 28)}{goal.due_at ? ` · 期限 ${fmtTime(goal.due_at)}` : " · 持续目标"}</div>
                  </div>
                </div>
              ))}
            </div>
          </details>
        </section>

        <section className="card runtime-card span-2">
          <div className="runtime-card-head">
            <div>
              <div className="section-tag rose">02 · 行动与权限 03</div>
              <h2>真实写入世界，再由独立回读对账</h2>
              <p className="sub">OpenF0A 关系授权 + OPA 条件策略 → Temporal ActionPipeline → Windows AppContainer 沙箱执行 → 独立回读与对账。</p>
            </div>
            <span className={`badge ${statusTone(action.reconciliation?.status || action.status)}`}>对账 {action.reconciliation?.status || "—"}</span>
          </div>
          <div className="action-flow">
            <div className="flow-step ok"><span>授权</span><b>{action.policy?.effect || "—"}</b><small>{action.policy?.policy_version || "—"}</small></div>
            <div className="flow-arrow">→</div>
            <div className="flow-step ok"><span>Temporal 工作流</span><b>{action.workflow_status || "—"}</b><small className="mono">{shortId(action.workflow_id, 20)}</small></div>
            <div className="flow-arrow">→</div>
            <div className="flow-step ok"><span>执行回执</span><b>{action.receipt?.stage || "—"}</b><small>{action.adapter || "—"}</small></div>
            <div className="flow-arrow">→</div>
            <div className="flow-step ok"><span>独立回读</span><b>{action.readback?.matched ? "matched" : "未匹配"}</b><small>{action.readback?.observer || "—"}</small></div>
            <div className="flow-arrow">→</div>
            <div className="flow-step ok"><span>对账结果</span><b>{action.reconciliation?.status || "—"}</b><small>行动 {action.status || "—"}</small></div>
          </div>
          <dl className="kv action-meta">
            <dt>世界目标</dt><dd className="mono">{action.target || "—"}</dd>
            <dt>行动编号</dt><dd className="mono">{action.action_id || "—"}</dd>
            <dt>授权编号</dt><dd className="mono">{action.policy?.authorization_id || "—"}</dd>
            <dt>回执编号</dt><dd className="mono">{action.receipt?.receipt_id || "—"}</dd>
            <dt>对账说明</dt><dd>{action.reconciliation?.notes || "—"}</dd>
            <dt>完成时间</dt><dd>{fmtTime(action.reconciliation?.reconciled_at)}</dd>
          </dl>
          <details className="runtime-details" open>
            <summary>历史行动全部保留（{actions.counts?.total ?? 0} 次：成功 {actions.counts?.completed ?? 0}，失败 {actions.counts?.failed ?? 0}，未知 {actions.counts?.unknown ?? 0}）</summary>
            <div className="action-history">
              {recentActions.slice().reverse().map((item) => (
                <div className="action-history-row" key={item.action_id}>
                  <span className={`badge ${statusTone(item.status)}`}>{item.status}</span>
                  <span className="mono">{shortId(item.action_id, 16)}</span>
                  <span className="small">{item.error ? item.error : item.target || "—"}</span>
                  <span className="mono subtle">{fmtTime(item.updated_at || item.created_at)}</span>
                </div>
              ))}
            </div>
            <div className="small subtle">早期失败/未知是真实排障记录，未从账地删除；成功项以独立回读 matched 为准。</div>
          </details>
        </section>

        <section className="card runtime-card span-2 growth-card">
          <div className="runtime-card-head">
            <div>
              <div className="section-tag teal">03 · 连续性与成长 04</div>
              <h2>同一个枢机，在经历中长出连续性</h2>
              <p className="sub">连续性和成长不在旁路数据库里：自传、价值承诺、行为倾向、技能版地、记忆修订与快照，都追加在同一地 01 账地上。</p>
            </div>
            <span className="badge ok">自传 v{fmt(auto.version)} · 快照 v{fmt(snapshot.version)}</span>
          </div>
          <div className="continuity-layout">
            <div className="autobiography">
              <div className="panel-title">
                <span>枢机当前自传</span>
                <span className="mono subtle">{shortId(auto.autobiography_id, 24)}</span>
              </div>
              <div className="autobiography-text">{auto.content || "尚未形成连续性自传"}</div>
              <div className="commitments">
                {(auto.value_commitments || []).map((line: string, idx: number) => (
                  <div className="commitment" key={idx}><span>{idx + 1}</span>{line}</div>
                ))}
              </div>
            </div>
            <div className="continuity-side">
              <div className="identity-box">
                <div className="small subtle">主体登记快照</div>
                <div className="identity-name">{cont.baseline?.display_name || "枢机"} <span>{cont.baseline?.subject_id || "self:huiji"}</span></div>
                <div className="small">既有 active 材料 <b>{fmt(cont.baseline?.materials_total)}</b> 条 · 登记类型 {cont.baseline?.kind || "—"}</div>
              </div>
              <dl className="kv compact">
                <dt>活动模型绑定</dt><dd><span className="pill teal">{binding.model_label || "—"}</span></dd>
                <dt>绑定角色</dt><dd>{binding.role || "—"}（模型不定义主体归属）</dd>
                <dt>运行记忆</dt><dd>{memories.length} 条版地 · {memories[0]?.certainty || "—"} · {memories[0]?.memory_type || "—"}</dd>
                <dt>行为倾向</dt><dd>{traitNotes[0]?.trait || "—"}（版地 {fmt(trait.version)}）</dd>
                <dt>技能版地</dt><dd>{skills[0]?.skill_id || "—"} · v{fmt(skills[0]?.version)} · {skills[0]?.status || "—"}</dd>
                <dt>快照摘要</dt><dd className="mono">{shortId(snapshot.snapshot_digest, 24)}</dd>
                <dt>快照时间</dt><dd>{fmtTime(snapshot.captured_at)}</dd>
              </dl>
            </div>
          </div>
          <div className="runtime-two growth-details">
            <div className="runtime-panel">
              <div className="panel-title"><span>行为倾向的证据</span><span className="pill amber">行为记录，非心理量表</span></div>
              <div className="small">{traitNotes[0]?.value_label || "尚无行为倾向证据"}</div>
              <div className="evidence-chips">
                {(traitNotes[0]?.evidence_refs || []).slice(0, 4).map((ref: string) => <span className="chip mono" key={ref}>{shortId(ref, 32)}</span>)}
                {(traitNotes[0]?.evidence_refs || []).length > 4 && <span className="chip">+{(traitNotes[0]?.evidence_refs || []).length - 4}</span>}
              </div>
            </div>
            <div className="runtime-panel">
              <div className="panel-title"><span>同一地账地的版地轨迹</span><span className="pill">只追加，不覆盖</span></div>
              <div className="small">{skills[0]?.description || "尚无技能版地"}</div>
              <div className="version-trail">
                <span>自传 v{fmt(auto.version)}</span><span>→</span><span>记忆 {memories.length} 条</span><span>→</span><span>快照 v{fmt(snapshot.version)}</span>
              </div>
              <div className="mono subtle">来源引用 {Array.isArray(auto.source_refs) ? auto.source_refs.length : 0} 项，含真实 02 事件与 03 行动编号</div>
            </div>
          </div>
        </section>

        <section className="card runtime-card span-2">
          <div className="runtime-card-head">
            <div>
              <div className="section-tag">04 · 科研与共同工坊 05</div>
              <h2>从本地运行记录到可重开的发现</h2>
              <p className="sub">探索性对照、预注册、反例、Temporal 重算、SeaweedFS 复现包与三版地工坊，都落在同一地账地并可追溯贡献。</p>
            </div>
            <div className="home-actions tight">
              <Link className="btn primary small" href="/research">打开科研台</Link>
              <Link className="btn quiet small" href="/workshop">打开共同工坊</Link>
            </div>
          </div>
          <div className="runtime-stats five">
            {[
              ["预注册版地", rc.preregistrations, "冻结 + 修订留痕"],
              ["实验运行", rc.runs, "真实计算 / 复算"],
              ["发现与对照", rc.findings, "探索性结果"],
              ["复现包", rc.packs, "SeaweedFS 对象"],
              ["工坊版地", wc.drafts, `${wc.comparisons || 0} 次对照`],
            ].map(([label, value, note]) => (
              <div className="runtime-stat" key={String(label)}>
                <div className="rs-label">{label}</div>
                <div className="rs-value">{fmt(value)}</div>
                <div className="rs-note">{note}</div>
              </div>
            ))}
          </div>
          <div className="runtime-two research-live">
            <div className="runtime-panel">
              <div className="panel-title"><span>最新研究发现</span><span className="badge warm">{finding.status || "—"}</span></div>
              <div className="finding-quote">{finding.statement || "尚无发现记录"}</div>
              <div className="mono subtle">finding {shortId(finding.finding_id, 24)}</div>
            </div>
            <div className="runtime-panel">
              <div className="panel-title"><span>最新复现包</span><span className="pill teal">{pack.pack_id || "—"}</span></div>
              <div className="pack-row"><span>运行</span><b className="mono">{shortId(pack.run_id, 24)}</b></div>
              <div className="pack-row"><span>包摘要</span><b className="mono">{shortId(pack.bundle_sha256, 26)}</b></div>
              <div className="pack-row"><span>已发生核验</span><b>{pack.verifications_for_pack ?? 0} 次 <span className="pill-row inline">{(pack.verified_modes || []).map((mode: string) => <span className="pill" key={mode}>{mode}</span>)}</span></b></div>
              <div className="small subtle">回放、同环境重算、换 seed 新运行按账地记录区分；这些是地地工程证据，不是独立第三方复现。</div>
            </div>
          </div>
          <div className="workshop-live-strip">
            <div>
              <div className="small subtle">最新工坊草案</div>
              <b>{draft.title || "尚无草案"} · v{fmt(draft.version)}</b>
              <span className="mono subtle">{shortId(draft.draft_id, 20)} · {draft.description || "—"}</span>
            </div>
            <div className="comparison-summary">
              <div className="small subtle">最近一次条件对照 {comparison.base_version ? `v${comparison.base_version} → v${comparison.target_version}` : ""}</div>
              <div>{comparison.summary || "尚无对照"}</div>
            </div>
          </div>
          <div className="small subtle">当前记录：问题 {fmt(rc.questions)} · 假设 {fmt(rc.hypotheses)} · 偏离 {fmt(rc.deviations)} · 反例 {fmt(rc.counterexamples)} · 贡献归属 {fmt(wc.contributions)} 条 · 恢复版地 {fmt(wc.restorations)} 次。统计读数不是因果结论；2400 次敏感性计划未执行。</div>
        </section>

        <div className="note amber runtime-note span-2">
          <p><b>边界：</b>这是枢机本地运行总览；模型输出与统计结果不冒充意识证明、独立科学结论或外部第三方认证。</p>
        </div>
      </div>
      <p className="footer-note">枢机 · self:huiji · 数据源：PostgreSQL 01 权威账地 · 网页只读，不在此页执行写操作或触发模型</p>
    </main>
  );
}
