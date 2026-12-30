"use client";

import { useCallback, useEffect, useState } from "react";
import PageShell from "../../components/PageShell";
import { Card, StatGrid, EntryList } from "../../components/blocks";
import { fetchJSON, ROUTES, fmtTime, fmt, statusTone, type AnyRec } from "../../lib/api";

export default function DecisionsClient() {
  const [data, setData] = useState<AnyRec | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    try {
      const body = await fetchJSON(ROUTES.runtimeState);
      setData(body);
      setError("");
    } catch (exc: any) {
      setError(exc?.message || "决定记录暂不可读");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
  }, [load]);

  const cog: AnyRec = data?.cognition || {};
  const decisions: AnyRec[] = Array.isArray(cog.decisions) ? cog.decisions : [];
  const reflections: AnyRec[] = Array.isArray(cog.reflections) ? cog.reflections : [];
  const attention: AnyRec[] = Array.isArray(cog.attention) ? cog.attention : [];
  const counts = cog.counts || {};

  if (loading && !data) {
    return (
      <PageShell current="/decisions" eyebrow="DECISIONS · 决定" title="决定记录">
        <div className="loading">
          <div className="spinner" />
          <div>正在从枢机的持久账本读取审议与决定…</div>
        </div>
      </PageShell>
    );
  }

  return (
    <PageShell
      current="/decisions"
      eyebrow="DECISIONS · 决定"
      title="从注意、审议到决定"
      description="每条决定保留候选选择、理由、置信度与由谁选出；反思比对预期与观察，注意记录选中目标与落选理由。全部来自同一本 PostgreSQL 账本。"
      error={!!error}
      side={
        <>
          <span>权威事件</span>
          <b>{fmt(data?.total_events)}</b>
          <span className="mono">账本时间 {fmtTime(data?.generated_at)}</span>
        </>
      }
    >
      {error && <div className="note error runtime-note">{error}。页面保留上次成功读到的记录，不伪造当前状态。</div>}
      <div className="stack">
        <Card tag="闭环计数" tagTone="teal">
          <StatGrid
            cols={4}
            items={[
              { label: "审议", value: counts.deliberations, note: "LangGraph + 模型" },
              { label: "决定", value: counts.decisions, note: "写入账本" },
              { label: "反思", value: counts.reflections, note: "预期比对" },
              { label: "注意", value: counts.attention, note: "候选选择" },
            ]}
          />
        </Card>

        <Card tag="决定记录" title="最近决定" sub="模型真实参与审议时标注 model_deliberation；脚本替身如实标注。">
          <EntryList
            items={decisions}
            empty="本工作区暂未找到决定记录。"
            render={(d) => (
              <>
                <div className="hi-top">
                  <span>{d.action || d.model_choice || "—"}{d.goal_id ? ` · ${d.goal_id}` : ""}</span>
                  <span className={`badge ${statusTone(d.selected_by)}`}>{d.selected_by || "—"}</span>
                </div>
                <div className="hi-sub">{d.rationale || "—"}</div>
                <div className="hi-sub">
                  <span className="mono">{d.decision_id || "—"}</span> · 置信度 {fmt(d.confidence)}
                  {d.model_name ? ` · ${d.model_name}` : ""} · {fmtTime(d.created_at)}
                </div>
              </>
            )}
          />
        </Card>

        <Card tag="反思" title="最近反思" sub="预期与观察是否一致；偏差触发候选修订，回写下一轮注意。">
          <EntryList
            items={reflections}
            empty="本工作区暂未找到反思记录。"
            render={(r) => (
              <>
                <div className="hi-top">
                  <span>预期 {r.expected || "—"} · 观察 {r.observed || "—"}</span>
                  <span className={`badge ${r.discrepancy ? "warm" : "ok"}`}>{r.discrepancy ? "发现偏差" : "一致"}</span>
                </div>
                <div className="hi-sub">候选修订：{r.revision_candidate || "—"} · <span className="mono">{r.reflection_id || "—"}</span> · {fmtTime(r.created_at)}</div>
              </>
            )}
          />
        </Card>

        <Card tag="注意选择" title="最近一轮候选" sub="选中目标与落选候选及其理由，保留在账本中。">
          <EntryList
            items={attention}
            empty="本工作区暂未找到注意记录。"
            render={(a) => (
              <>
                <div className="hi-top">
                  <span>选中 <span className="mono">{a.selected || "—"}</span></span>
                  <span className="mono">{a.attention_id || "—"}</span>
                </div>
                <div className="evidence-chips">
                  {(a.candidates || []).map((c: AnyRec, i: number) => (
                    <span className="chip" key={i}>
                      {c.title || c.candidate_id || "候选"} · 得分 {fmt(c.score)}
                      {c.reason ? ` · ${c.reason}` : ""}
                    </span>
                  ))}
                  {(a.candidates || []).length === 0 && <span className="chip">无候选明细</span>}
                </div>
                <div className="hi-sub subtle">{fmtTime(a.created_at)}</div>
              </>
            )}
          />
        </Card>
        {data?.boundary && <div className="note runtime-note">{data.boundary}</div>}
      </div>
    </PageShell>
  );
}
