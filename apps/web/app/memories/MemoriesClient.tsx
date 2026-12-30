"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import PageShell from "../../components/PageShell";
import { Card, StatGrid, EntryList } from "../../components/blocks";
import { fetchJSON, objectKind, fmtTime, statusTone, type AnyRec } from "../../lib/api";

const TYPE_LABELS: Record<string, string> = {
  experience: "经历",
  knowledge: "知识",
  interpretation: "解释",
};

export default function MemoriesClient() {
  const [data, setData] = useState<AnyRec | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    try {
      const body = await fetchJSON(objectKind("memory"));
      setData(body);
      setError("");
    } catch (exc: any) {
      setError(exc?.message || "记忆暂不可读");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
  }, [load]);

  const items: AnyRec[] = useMemo(() => (Array.isArray(data?.items) ? data.items : []), [data]);
  const groups = useMemo(() => {
    const map: Record<string, AnyRec[]> = {};
    for (const m of items) {
      const t = String(m.memory_type || "unknown");
      map[t] = map[t] || [];
      map[t].push(m);
    }
    return map;
  }, [items]);

  if (loading && !data) {
    return (
      <PageShell current="/memories" eyebrow="MEMORIES · 记忆" title="记忆">
        <div className="loading">
          <div className="spinner" />
          <div>正在从枢机的持久账本读取记忆…</div>
        </div>
      </PageShell>
    );
  }

  const typeKeys = Object.keys(groups);

  return (
    <PageShell
      current="/memories"
      eyebrow="MEMORIES · 记忆"
      title="经历、知识与解释"
      description="记忆来自 PostgreSQL 权威账本；每条保留来源、确定性与版本状态，经历不可变追加，解释与知识可被后续修订。"
      error={!!error}
      side={
        <>
          <span>记忆条目</span>
          <b>{items.length}</b>
          <span className="mono">账本时间 {fmtTime(data?.generated_at)}</span>
        </>
      }
    >
      {error && <div className="note error runtime-note">{error}。页面保留上次成功读到的记忆，不伪造当前状态。</div>}
      <div className="stack">
        <Card tag="记忆分类" tagTone="teal">
          <StatGrid
            cols={3}
            items={typeKeys.map((t) => ({
              label: TYPE_LABELS[t] || t,
              value: (groups[t] || []).length,
              note: `memory_type=${t}`,
            }))}
          />
        </Card>
        {typeKeys.map((t) => (
          <Card key={t} tag={TYPE_LABELS[t] || t} title={`${TYPE_LABELS[t] || t}（${(groups[t] || []).length}）`}>
            <EntryList
              items={groups[t] || []}
              empty="本类暂未找到记录。"
              render={(m) => (
                <>
                  <div className="hi-top">
                    <span>{m.content_excerpt || m.content || "—"}</span>
                    <span className={`badge ${statusTone(m.status)}`}>{m.certainty || m.status || "—"}</span>
                  </div>
                  <div className="hi-sub">
                    <span className="mono">{m.memory_id || "—"}</span>
                    {m.source ? ` · 来源 ${m.source}` : ""}
                    {m.status ? ` · 状态 ${m.status}` : ""}
                  </div>
                </>
              )}
            />
          </Card>
        ))}
        {data?.boundary && <div className="note runtime-note">{data.boundary}</div>}
      </div>
    </PageShell>
  );
}
