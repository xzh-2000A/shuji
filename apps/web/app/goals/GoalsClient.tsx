"use client";

import { useCallback, useEffect, useState } from "react";
import PageShell from "../../components/PageShell";
import { Card, StatGrid, EntryList } from "../../components/blocks";
import { fetchJSON, objectKind, fmtTime, fmt, statusTone, type AnyRec } from "../../lib/api";

export default function GoalsClient() {
  const [data, setData] = useState<AnyRec | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    try {
      const body = await fetchJSON(objectKind("goal"));
      setData(body);
      setError("");
    } catch (exc: any) {
      setError(exc?.message || "目标暂不可读");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
  }, [load]);

  const items: AnyRec[] = Array.isArray(data?.items) ? data.items : [];
  const active = items.filter((g) => String(g.status || "active") === "active").length;
  const byPriority = [...items].sort((a, b) => Number(b.priority ?? 0) - Number(a.priority ?? 0));

  if (loading && !data) {
    return (
      <PageShell current="/goals" eyebrow="GOALS · 目标" title="目标">
        <div className="loading">
          <div className="spinner" />
          <div>正在从枢机的持久账本读取目标…</div>
        </div>
      </PageShell>
    );
  }

  return (
    <PageShell
      current="/goals"
      eyebrow="GOALS · 目标"
      title="此刻登记的目标"
      description="目标来自同一本 PostgreSQL 权威账本的 g2.goal_registered 记录；保留优先级、期限与状态，过期与悬置也保留历史。"
      error={!!error}
      side={
        <>
          <span>在册目标</span>
          <b>{fmt(items.length)}</b>
          <span className="mono">账本时间 {fmtTime(data?.generated_at)}</span>
        </>
      }
    >
      {error && <div className="note error runtime-note">{error}。页面保留上次成功读到的目标，不伪造当前状态。</div>}
      <div className="stack">
        <Card tag="目标统计" tagTone="teal">
          <StatGrid
            cols={3}
            items={[
              { label: "在册目标", value: items.length, note: "g2.goal_registered" },
              { label: "进行中", value: active, note: "status=active" },
              { label: "其余状态", value: items.length - active, note: "悬置/完成/放弃" },
            ]}
          />
        </Card>
        <Card tag="目标清单" title="按优先级排序" sub="每条目标保留来源锚点；目标本身的状态与优先级以账本记录为准。">
          <EntryList
            items={byPriority}
            empty="本工作区暂未找到登记目标。"
            render={(g) => (
              <>
                <div className="hi-top">
                  <span>{g.title || "—"}</span>
                  <span className={`badge ${statusTone(g.status)}`}>{g.status || "active"}</span>
                </div>
                <div className="hi-sub">
                  <span className="mono">{g.goal_id || "—"}</span> · 优先级 {fmt(g.priority)}
                  {g.due_at ? ` · 期限 ${fmtTime(g.due_at)}` : " · 无固定期限"} · 登记于 {fmtTime(g.created_at)}
                </div>
                {g.source_ref && <div className="hi-sub subtle">来源：{g.source_ref}</div>}
              </>
            )}
          />
        </Card>
        {data?.boundary && <div className="note runtime-note">{data.boundary}</div>}
      </div>
    </PageShell>
  );
}
