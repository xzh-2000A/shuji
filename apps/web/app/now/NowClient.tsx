"use client";

import { useCallback, useEffect, useState } from "react";
import PageShell from "../../components/PageShell";
import { Card, StatGrid } from "../../components/blocks";
import { fetchJSON, ROUTES, fmtTime, type AnyRec } from "../../lib/api";

const COUNT_LABELS: [string, string][] = [
  ["observation", "观察"],
  ["experience", "经历"],
  ["appraisal", "情感评价"],
  ["goal", "目标"],
  ["memory", "记忆"],
  ["guess", "猜测"],
  ["action", "行动"],
  ["result", "结果"],
  ["counterexample", "反例"],
  ["revision", "修订"],
  ["skill", "技能"],
  ["continuity", "连续性"],
];

export default function NowClient() {
  const [selfState, setSelfState] = useState<AnyRec | null>(null);
  const [objects, setObjects] = useState<AnyRec | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    try {
      const [s, o] = await Promise.all([fetchJSON(ROUTES.self), fetchJSON(ROUTES.objects)]);
      setSelfState(s);
      setObjects(o);
      setError("");
    } catch (exc: any) {
      setError(exc?.message || "此刻状态暂不可读");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
  }, [load]);

  const sf = selfState?.feelings || {};
  const si = selfState?.intent || {};
  const sp = selfState?.personality || {};
  const sr = selfState?.reflection || {};
  const ss = selfState?.skills || {};
  const emotions: AnyRec[] = Array.isArray(sf.emotions) ? sf.emotions : [];
  const traits: AnyRec[] = Array.isArray(sp.traits) ? sp.traits : [];
  const counts: AnyRec = objects?.counts || {};

  if (loading && !selfState) {
    return (
      <PageShell current="/now" eyebrow="NOW · 此刻" title="此刻">
        <div className="loading">
          <div className="spinner" />
          <div>正在从枢机的持久账本读取此刻状态…</div>
        </div>
      </PageShell>
    );
  }

  return (
    <PageShell
      current="/now"
      eyebrow="NOW · 此刻"
      title="枢机现在是什么样子"
      description="此刻的自述、心情、想做的事与显出的倾向，都来自同一本 PostgreSQL 账本里的观察、评价、审议与反思；每 5 秒重新读取。"
      error={!!error}
      side={
        <>
          <span>自述生成于</span>
          <b>{fmtTime(selfState?.generated_at)}</b>
          <span className="mono">主体 self:huiji</span>
        </>
      }
    >
      {error && <div className="note error runtime-note">{error}。页面保留上次成功读到的自述，不伪造此刻。</div>}
      <div className="stack">
        <Card tag="此刻 · 自述" title="我现在是谁" badge={<span className="badge ok">随认知循环更新</span>}>
          <div className="autobiography-text" style={{ whiteSpace: "pre-wrap" }}>
            {selfState?.text || "认知循环还没有写出此刻的自述；等它完成下一轮后会出现在这里。"}
          </div>
          <div className="runtime-two" style={{ marginTop: 16 }}>
            <div className="runtime-panel">
              <div className="panel-title"><span>此刻的心情</span><span className="pill teal">{sf.mood_label || "—"}</span></div>
              <div className="small">{sf.drive || "此刻没有哪一种情绪特别涌上来。"}</div>
              <div className="evidence-chips">
                {emotions.map((e, i) => (
                  <span className="chip" key={i}>{e.word} · 强度 {e.intensity}</span>
                ))}
                {emotions.length === 0 && <span className="chip">情绪平稳</span>}
              </div>
            </div>
            <div className="runtime-panel">
              <div className="panel-title"><span>这一轮想做的事</span><span className="pill">{si.action || "—"}</span></div>
              <div className="small"><b>{si.goal_title || si.option_label || "尚无明确目标"}</b></div>
              <div className="small">理由：{si.rationale || "—"}</div>
              <div className="mono subtle">由 {si.selected_by || "—"} 选出{si.model_name ? ` · ${si.model_name}` : ""}</div>
            </div>
            <div className="runtime-panel">
              <div className="panel-title"><span>显出的性格倾向</span><span className="pill amber">来自行为记录</span></div>
              {traits.map((t, i) => (
                <div className="small" key={i}><b>{t.name}</b>：{t.label || t.value_label || "—"}</div>
              ))}
              {traits.length === 0 && <div className="small">还没有足够行为记录显出倾向。</div>}
            </div>
            <div className="runtime-panel">
              <div className="panel-title"><span>最近反思与技能</span><span className={`badge ${sr.discrepancy ? "warm" : "ok"}`}>{sr.discrepancy ? "发现偏差" : "一致"}</span></div>
              <div className="small">{sr.sentence || "尚无反思记录"}</div>
              <div className="small"><b>正在用的技能：</b>{ss.sentence || "尚无登记技能"}</div>
            </div>
          </div>
        </Card>

        <Card tag="十二类对象" title="账本里的认知构造" sub="观察、经历、评价、目标、记忆、猜测、行动、结果、反例、修订、技能与连续性的在册计数。">
          <StatGrid
            cols={6}
            items={COUNT_LABELS.map(([k, label]) => ({ label, value: counts[k] ?? 0, note: k }))}
          />
        </Card>
      </div>
    </PageShell>
  );
}
