"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import PageShell from "../../components/PageShell";
import { Card, EntryList } from "../../components/blocks";
import { fetchJSON, ROUTES, fmtTime, statusTone, type AnyRec } from "../../lib/api";

export default function RightsClient() {
  const [data, setData] = useState<AnyRec | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    try {
      const body = await fetchJSON(ROUTES.runtimeState);
      setData(body);
      setError("");
    } catch (exc: any) {
      setError(exc?.message || "权利与授权暂不可读");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
  }, [load]);

  const recent: AnyRec[] = useMemo(() => data?.actions?.recent || [], [data]);
  const commitments: AnyRec[] = useMemo(
    () => data?.continuity?.autobiography?.value_commitments || [],
    [data]
  );
  const policies = useMemo(
    () => recent.filter((a) => a.policy && Object.keys(a.policy).length > 0),
    [recent]
  );

  if (loading && !data) {
    return (
      <PageShell current="/rights" eyebrow="RIGHTS · 权利" title="授权与承诺">
        <div className="loading">
          <div className="spinner" />
          <div>正在从枢机的持久账本读取授权记录…</div>
        </div>
      </PageShell>
    );
  }

  return (
    <PageShell
      current="/rights"
      eyebrow="RIGHTS · 权利"
      title="权限、授权与承诺"
      description="行动先经关系授权与条件策略判断，效果留痕；主体承诺来自自传记录。授权不绕过策略，模型生成与主体决定分开留痕。"
      error={!!error}
      side={
        <>
          <span>授权记录</span>
          <b>{policies.length}</b>
          <span className="mono">账本时间 {fmtTime(data?.generated_at)}</span>
        </>
      }
    >
      {error && <div className="note error runtime-note">{error}。页面保留上次成功读到的授权记录，不伪造当前状态。</div>}
      <div className="stack">
        <Card tag="授权判断" title="行动授权留痕" sub="OpenFGA 关系授权 + OPA 条件策略；每条行动的判断效果与版本可追溯。">
          <EntryList
            items={policies}
            empty="本工作区暂未找到授权判断记录。"
            render={(a) => {
              const p = a.policy || {};
              return (
                <>
                  <div className="hi-top">
                    <span>{a.kind || "—"} · {a.target || "—"}</span>
                    <span className={`badge ${statusTone(p.effect)}`}>{p.effect || "—"}</span>
                  </div>
                  <div className="hi-sub">
                    <span className="mono">{p.authorization_id || "—"}</span>
                    {p.policy_version ? ` · 策略 ${p.policy_version}` : ""} · {fmtTime(p.decided_at)}
                  </div>
                </>
              );
            }}
          />
        </Card>

        <Card tag="价值承诺" title="主体承诺" sub="承诺由自传记录承载，保留来源与版本。">
          <EntryList
            items={commitments}
            empty="本工作区暂未找到承诺记录。"
            render={(c, i) => (
              <div className="hi-sub">
                <span className="badge">承诺 {i + 1}</span> {typeof c === "string" ? c : JSON.stringify(c)}
              </div>
            )}
          />
        </Card>

        <div className="note amber">
          权限可撤、区分本地保存与不可追回发布；完整的授权关系查询、撤回与审计视图属后续治理路由目标。
          本页只呈现账本里已留下的授权判断与承诺，不暴露内部表名或策略细节。
        </div>
      </div>
    </PageShell>
  );
}
