"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import PageShell from "../../components/PageShell";
import { Card, EntryList } from "../../components/blocks";
import { fetchJSON, ROUTES, fmtTime, statusTone, type AnyRec } from "../../lib/api";

export default function WorldClient() {
  const [data, setData] = useState<AnyRec | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    try {
      const body = await fetchJSON(ROUTES.runtimeState);
      setData(body);
      setError("");
    } catch (exc: any) {
      setError(exc?.message || "世界行动暂不可读");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
  }, [load]);

  const recent: AnyRec[] = useMemo(() => {
    const list: AnyRec[] = data?.actions?.recent || [];
    return list.filter((a) => {
      const kind = String(a.kind || "");
      const target = String(a.target || "");
      return kind.includes("world") || target.startsWith("world://") || kind.includes("device");
    });
  }, [data]);

  if (loading && !data) {
    return (
      <PageShell current="/world" eyebrow="WORLD · 世界" title="世界适配">
        <div className="loading">
          <div className="spinner" />
          <div>正在从枢机的持久账本读取世界行动…</div>
        </div>
      </PageShell>
    );
  }

  return (
    <PageShell
      current="/world"
      eyebrow="WORLD · 世界"
      title="在授权内触碰世界"
      description="世界行动经沙箱适配器写入真实目标，回执、独立回读与对账留在账本；3D 世界与化身由独立客户端承载，不在这里承担账号与权限。"
      error={!!error}
      side={
        <>
          <span>世界类行动</span>
          <b>{recent.length}</b>
          <span className="mono">账本时间 {fmtTime(data?.generated_at)}</span>
        </>
      }
    >
      {error && <div className="note error runtime-note">{error}。页面保留上次成功读到的世界行动，不伪造当前状态。</div>}
      <div className="stack">
        <Card tag="世界行动" title="写入世界的记录">
          <EntryList
            items={recent}
            empty="本工作区暂未找到世界类行动；尚未在授权内对世界产生写入。"
            render={(a) => {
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
                    {a.adapter ? ` · 适配器 ${a.adapter}` : ""} · 回读 {readback.matched ? "匹配" : readback.observer || "未回读"} · 对账 {recon.status || "—"}
                  </div>
                  {a.error && <div className="hi-sub subtle">错误：{a.error}</div>}
                  <div className="hi-sub subtle">{fmtTime(a.created_at)}</div>
                </>
              );
            }}
          />
        </Card>
        <div className="note amber">
          世界适配当前由行动适配器与沙箱桥接承担；独立的世界适配服务、3D/VRM 世界客户端属后续阶段目标。
          本页只呈现账本里已发生的真实行动与其回读，不代表世界界面已交付。
        </div>
      </div>
    </PageShell>
  );
}
