"use client";

import { useCallback, useEffect, useState } from "react";
import PageShell from "../../components/PageShell";
import { Card, EntryList } from "../../components/blocks";
import { fetchJSON, ROUTES, fmtTime, type AnyRec } from "../../lib/api";

export default function AutoBioClient() {
  const [data, setData] = useState<AnyRec | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    try {
      const body = await fetchJSON(ROUTES.runtimeState);
      setData(body);
      setError("");
    } catch (exc: any) {
      setError(exc?.message || "自传暂不可读");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
  }, [load]);

  const cont: AnyRec = data?.continuity || {};
  const auto: AnyRec = cont.autobiography || {};
  const trait: AnyRec = cont.trait_profile || {};
  const snapshot: AnyRec = cont.snapshot || {};
  const binding: AnyRec = cont.active_binding || {};
  const baseline: AnyRec = cont.baseline || {};
  const skills: AnyRec[] = Array.isArray(cont.skill_versions) ? cont.skill_versions : [];
  const commitments: AnyRec[] = Array.isArray(auto.value_commitments) ? auto.value_commitments : [];
  const sourceRefs: AnyRec[] = Array.isArray(auto.source_refs) ? auto.source_refs : [];

  if (loading && !data) {
    return (
      <PageShell current="/autobiography" eyebrow="AUTOBIOGRAPHY · 自传" title="自传与连续性">
        <div className="loading">
          <div className="spinner" />
          <div>正在从枢机的持久账本读取连续性记录…</div>
        </div>
      </PageShell>
    );
  }

  return (
    <PageShell
      current="/autobiography"
      eyebrow="AUTOBIOGRAPHY · 自传"
      title="连续的经历与承诺"
      description="自传是主体在当前时点对自身连续经历与承诺的有来源表述；倾向、技能版本、快照与模型绑定来自同一账本，不是外部事实核验或意识证明。"
      error={!!error}
      side={
        <>
          <span>自传版本</span>
          <b>v{auto.version ?? "—"}</b>
          <span className="mono">{fmtTime(auto.recorded_at)}</span>
        </>
      }
    >
      {error && <div className="note error runtime-note">{error}。页面保留上次成功读到的自传，不伪造当前状态。</div>}
      <div className="continuity-layout">
        <div className="stack">
          <Card tag="自传正文" title={`版本 ${auto.version ?? "—"}`} sub={auto.reason || undefined}>
            <div className="autobiography-text">{auto.content || "尚无自传记录。"}</div>
            {commitments.length > 0 && (
              <div className="commitments">
                {commitments.map((c, i) => (
                  <div className="commitment" key={i}>
                    <span>承诺</span>
                    <div>{typeof c === "string" ? c : JSON.stringify(c)}</div>
                  </div>
                ))}
              </div>
            )}
            {sourceRefs.length > 0 && (
              <details className="runtime-details" style={{ marginTop: 12 }}>
                <summary>来源锚点（{sourceRefs.length}）</summary>
                <div className="evidence-chips">
                  {sourceRefs.map((r, i) => (
                    <span className="chip" key={i}>{typeof r === "string" ? r : JSON.stringify(r)}</span>
                  ))}
                </div>
              </details>
            )}
            {auto.boundary && <div className="note runtime-note" style={{ marginTop: 12 }}>{auto.boundary}</div>}
          </Card>

          <Card tag="行为倾向" title="倾向记录" sub={trait.boundary || undefined}>
            <EntryList
              items={trait.observations || []}
              empty="本工作区暂未找到倾向观察。"
              render={(o, i) => (
                <div className="hi-sub">
                  <b>{o.name || o.trait || `倾向 ${i + 1}`}</b>：{o.label || o.value_label || JSON.stringify(o)}
                </div>
              )}
            />
          </Card>
        </div>

        <div className="continuity-side">
          <div className="identity-box">
            <div className="identity-name">
              {baseline.display_name || "枢机"}
              <span>{baseline.subject_id || "self:huiji"}</span>
            </div>
            <div className="small muted">类型 {baseline.kind || "—"} · 登记材料 {baseline.materials_total ?? "—"} 条</div>
            <div className="small subtle">登记于 {fmtTime(baseline.recorded_at)}</div>
          </div>

          <Card tag="连续性快照" title="当前快照">
            <dl className="kv compact">
              <dt>快照</dt><dd className="mono">{snapshot.snapshot_id || "—"}</dd>
              <dt>版本</dt><dd>v{snapshot.version ?? "—"}</dd>
              <dt>时间</dt><dd>{fmtTime(snapshot.captured_at)}</dd>
              <dt>模型</dt><dd>{snapshot.model_label || "—"}</dd>
              <dt>摘要</dt><dd>{snapshot.note || "—"}</dd>
            </dl>
            {snapshot.snapshot_digest && <div className="digest" style={{ marginTop: 8 }}>摘要哈希 {snapshot.snapshot_digest}</div>}
          </Card>

          <Card tag="模型绑定" title="当前推理提供方">
            <div className="small">{binding.reason || binding.model_label || "—"}</div>
            <dl className="kv compact" style={{ marginTop: 8 }}>
              <dt>提供方</dt><dd>{binding.provider || "—"}</dd>
              <dt>模型</dt><dd>{binding.model || "—"}</dd>
            </dl>
            {binding.boundary && <div className="note runtime-note" style={{ marginTop: 8 }}>{binding.boundary}</div>}
          </Card>

          <Card tag="技能版本" title={`在册技能（${skills.length}）`}>
            <EntryList
              items={skills}
              empty="本工作区暂未找到技能版本。"
              render={(s) => (
                <>
                  <div className="hi-top"><span>{s.description || s.skill_id || "技能"}</span><span className="badge">{s.status || "—"}</span></div>
                  <div className="hi-sub"><span className="mono">{s.skill_version_id || s.skill_id || "—"}</span> · v{s.version ?? "—"}</div>
                </>
              )}
            />
          </Card>
        </div>
      </div>
    </PageShell>
  );
}
