"use client";

import { useCallback, useEffect, useState } from "react";
import PageShell from "../../components/PageShell";
import { Card, StatGrid, EntryList } from "../../components/blocks";
import { fetchJSON, ROUTES, fmtTime, statusTone, type AnyRec } from "../../lib/api";

export default function ActionsClient() {
  const [data, setData] = useState<AnyRec | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    try {
      const body = await fetchJSON(ROUTES.runtimeState);
      setData(body);
      setError("");
    } catch (exc: any) {
      setError(exc?.message || "行动记录暂不可读");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
  }, [load]);

  const actions: AnyRec = data?.actions || {};
  const recent: AnyRec[] = Array.isArray(actions.recent) ? actions.recent : [];
  const counts = actions.counts || {};

  if (loading && !data) {
    return (
      <PageShell current="/actions" eyebrow="ACTIONS · 行动" title="有授权的行动">
        <div className="loading">
          <div className="spinner" />
          <div>正在从枢机的持久账本读取行动与回读…</div>
        </div>
      </PageShell>
    );
  }

  return (
    <PageShell
      current="/actions"
      eyebrow="ACTIONS · 行动"
      title="行动、回执与独立回读"
      description="每条行动先经授权策略判断，执行后留回执、独立回读与对账；未结行动与失败也保留记录，不把演练颜色混成真实效果。"
      error={!!error}
      side={
        <>
          <span>行动总数</span>
          <b>{counts.total ?? recent.length}</b>
          <span className="mono">账本时间 {fmtTime(data?.generated_at)}</span>
        </>
      }
    >
      {error && <div className="note error runtime-note">{error}。页面保留上次成功读到的行动，不伪造当前状态。</div>}
      <div className="stack">
        <Card tag="行动状态" tagTone="teal">
          <StatGrid
            cols={4}
            items={[
              { label: "完成", value: counts.completed ?? 0, note: "回执 + 回读匹配" },
              { label: "失败", value: counts.failed ?? 0, note: "执行或回读未过" },
              { label: "未知", value: counts.unknown ?? 0, note: "尚未闭环" },
              { label: "总计", value: counts.total ?? recent.length, note: "G3 actions" },
            ]}
          />
        </Card>
        <Card tag="行动清单" title="最近行动" sub="授权效果、适配器、回执与回读对账均来自账本记录。">
          <EntryList
            items={recent}
            empty="本工作区暂未找到行动记录。"
            render={(a) => {
              const policy = a.policy || {};
              const receipt = a.receipt || {};
              const readback = a.readback || {};
              const recon = a.reconciliation || {};
              return (
                <>
                  <div className="hi-top">
                    <span>{a.kind || "—"} · {a.target || "—"}</span>
                    <span className={`badge ${statusTone(a.status)}`}>{a.status || "unknown"}</span>
                  </div>
                  <div className="hi-sub">
                    <span className="mono">{a.action_id || "—"}</span>
                    {a.adapter ? ` · 适配器 ${a.adapter}` : ""} · 授权 {policy.effect || "—"}
                    {policy.authorization_id ? ` · ${policy.authorization_id}` : ""}
                  </div>
                  <div className="evidence-chips">
                    <span className="chip">回执 {receipt.present ? "已留" : "无"}</span>
                    <span className="chip">回读 {readback.matched ? "匹配" : readback.observer || "未回读"}</span>
                    <span className="chip">对账 {recon.status || "—"}</span>
                  </div>
                  {a.error && <div className="hi-sub subtle">错误：{a.error}</div>}
                  <div className="hi-sub subtle">{fmtTime(a.created_at)}</div>
                </>
              );
            }}
          />
        </Card>
        {data?.boundary && <div className="note runtime-note">{data.boundary}</div>}
      </div>
    </PageShell>
  );
}
