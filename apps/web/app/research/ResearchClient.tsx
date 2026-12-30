"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import TopNav from "../../components/TopNav";

const API = process.env.NEXT_PUBLIC_HUIJI_API || "http://127.0.0.1:8785";
const SUBJECT = "self:huiji";

type AnyRec = Record<string, any>;

async function loadState(): Promise<any> {
  const res = await fetch(`${API}/api/research/state`, {
    headers: { "X-Huiji-Subject": SUBJECT },
    cache: "no-store",
  });
  let data: any = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok || !data?.ok) throw new Error(data?.error || `请求失败（HTTP ${res.status}）`);
  return data;
}

function localTime(value: any): string {
  if (!value) return "—";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  return d.toLocaleString("zh-CN", { hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function fmt(value: any, digits = 4): string {
  const n = Number(value);
  if (Number.isFinite(n)) return Number.isInteger(n) ? String(n) : n.toFixed(digits).replace(/0+$/, "").replace(/\.$/, "");
  return value === null || value === undefined ? "—" : String(value);
}

function fmtP(value: any): string {
  const n = Number(value);
  if (!Number.isFinite(n)) return "—";
  return n < 0.0001 ? "< 0.0001" : n.toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
}

function short(value: any, n = 16): string {
  const s = String(value || "—");
  return s.length > n + 4 ? `${s.slice(0, n)}…` : s;
}

function payloadOf(row: AnyRec | undefined): AnyRec {
  return (row?.payload as AnyRec) || {};
}

function modeLabel(mode: string): { text: string; tone: string } {
  if (mode === "record_replay") return { text: "记录回放", tone: "teal" };
  if (mode === "recompute") return { text: "同参数重新计算", tone: "amber" };
  if (mode === "new_run") return { text: "新条件新运行", tone: "rose" };
  return { text: mode || "运行", tone: "" };
}

export default function ResearchClient() {
  const [data, setData] = useState<AnyRec | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      setData(await loadState());
      setError("");
    } catch (e: any) {
      setError(e.message || String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  if (loading && !data) {
    return (
      <div className="loading">
        <div className="spinner" />
        <span>正在读取科研账本与复现证据…</span>
      </div>
    );
  }

  if (error && !data) {
    return (
      <div className="shell">
        <TopBar />
        <div className="card" style={{ marginTop: 30 }}>
          <span className="section-tag rose">连接未就绪</span>
          <h2>科研台暂时读不到本地账本</h2>
          <p className="sub">服务返回：{error}</p>
          <button className="btn primary" onClick={refresh}>重新连接</button>
        </div>
      </div>
    );
  }

  const d: AnyRec = data || {};
  const question = d.questions?.[0];
  const hypotheses: AnyRec[] = d.hypotheses || [];
  const preregs: AnyRec[] = [...(d.preregistrations || [])].sort((a, b) => Number(a.version) - Number(b.version));
  const deviations: AnyRec[] = d.deviations || [];
  const counterexamples: AnyRec[] = d.counterexamples || [];
  const cutpoints: AnyRec[] = [...(d.cutpoints || [])].sort((a, b) => String(a.created_at).localeCompare(String(b.created_at)));
  const runs: AnyRec[] = [...(d.runs || [])].sort((a, b) => String(a.created_at).localeCompare(String(b.created_at)));
  const findings: AnyRec[] = d.findings || [];
  const packs: AnyRec[] = [...(d.packs || [])].sort((a, b) => String(a.created_at).localeCompare(String(b.created_at)));
  const verifications: AnyRec[] = [...(d.verifications || [])].sort((a, b) => String(a.created_at).localeCompare(String(b.created_at)));
  const contributions: AnyRec[] = d.contributions || [];
  const latestCut = cutpoints[cutpoints.length - 1];
  const cutPayload = payloadOf(latestCut);
  const cutSummary = cutPayload.summary || {};
  const latestPrereg = preregs[preregs.length - 1];
  const preregPayload = payloadOf(latestPrereg);
  const latestPack = packs[packs.length - 1];
  const packManifest = latestPack?.manifest || payloadOf(latestPack).manifest || latestPack?.payload?.manifest || {};
  const latestVerification = verifications[verifications.length - 1];
  const verificationPayload = payloadOf(latestVerification);
  const verificationDifference: AnyRec = (latestVerification?.difference as AnyRec) || (verificationPayload?.difference as AnyRec) || {};
  const baselineRun = runs.find((r) => r.session === "baseline" || r.trial_id === "baseline") || runs[0];
  const expCount = cutSummary.experience ?? cutSummary.counts?.experience ?? baselineRun?.result?.groups?.experience?.n ?? 0;
  const factCount = cutSummary.fact ?? cutSummary.counts?.fact ?? baselineRun?.result?.groups?.fact?.n ?? 0;

  const flowNodes = [
    { n: "01", title: "研究问题", meta: question ? short(question.question_id, 16) : "待建立", ok: !!question },
    { n: "02", title: "冻结预注册", meta: latestPrereg ? `v${latestPrereg.version} · ${short(latestPrereg.preregistration_id, 14)}` : "待冻结", ok: !!latestPrereg },
    { n: "03", title: "固定切点", meta: latestCut ? `${expCount} 经验 + ${factCount} 事实` : "待固定", ok: !!latestCut },
    { n: "04", title: "真实运行", meta: `${runs.length} 条运行记录`, ok: runs.length > 0 },
    { n: "05", title: "可复现包", meta: packs.length ? `${packs.length} 个包 · ${verifications.length} 次核验` : "待打包", ok: packs.length > 0 },
  ];

  return (
    <div className="shell">
      <TopBar />
      <section className="hero">
        <div>
          <span className="eyebrow">RESEARCH DESK · 科研台</span>
          <h1>从枢机的真实材料，到一条能复查的发现。</h1>
          <p>这里不是孤立的报表：同一个问题、同一批材料、同一切点，经冻结预注册、真实计算、复现包与来源追踪串成一条可以走回去的路。</p>
        </div>
        <div className="hero-side">
          <b>{d.materials_total ?? "—"} 条</b>
          真实 active 材料 · 切点 {cutPayload.digest ? short(cutPayload.digest, 16) : "待读取"}
        </div>
      </section>

      {error && <div className="note error" style={{ marginBottom: 14 }}>{error}</div>}

      <div className="card" style={{ marginBottom: 20 }}>
        <span className="section-tag teal">全景链路</span>
        <div className="flow timeline-scroll">
          {flowNodes.map((f) => (
            <div key={f.n} className="flow-node" style={f.ok ? {} : { opacity: 0.55 }}>
              <b>{f.n} · {f.title}</b>
              <div className="fn-meta">{f.meta}</div>
            </div>
          ))}
        </div>
        <div className="stat-grid" style={{ marginTop: 18 }}>
          <div className="stat"><div className="s-label">研究问题</div><div className="s-value">{d.questions?.length ?? 0}</div><div className="s-note">枢机自己问出的问题</div></div>
          <div className="stat"><div className="s-label">实验运行</div><div className="s-value">{runs.length}</div><div className="s-note">记录可回放与重算分开</div></div>
          <div className="stat"><div className="s-label">发现</div><div className="s-value">{findings.length}</div><div className="s-note">包含主发现与共同工坊对照</div></div>
          <div className="stat"><div className="s-label">复现核验</div><div className="s-value">{verifications.length}</div><div className="s-note">回放、重算、新运行有区分</div></div>
        </div>
      </div>

      <div className="rail">
        <section className="step">
          <div className="step-no done">1</div>
          <div className="card">
            <span className="section-tag teal">问题不是凭空来的</span>
            <h2>{question?.title || "尚未登记研究问题"}</h2>
            <p className="sub">{question?.question}</p>
            {question && (
              <dl className="kv">
                <dt>研究主体</dt><dd>枢机（<span className="mono">{question.subject_id}</span>）</dd>
                <dt>问题编号</dt><dd className="mono">{question.question_id}</dd>
                <dt>登记时间</dt><dd>{localTime(question.created_at)}</dd>
              </dl>
            )}
            <hr className="divider" />
            <h3>可检验的解释与预测</h3>
            <div className="stack" style={{ gap: 10 }}>
              {hypotheses.map((h) => (
                <div key={h.hypothesis_id} className="note" style={{ background: "#fbf7ee" }}>
                  <b>{h.statement}</b>
                  <div style={{ marginTop: 4 }}><span className="muted">预测：</span>{h.prediction || "—"}</div>
                  {h.falsifier && <div><span className="muted">什么结果会反驳它：</span>{h.falsifier}</div>}
                  {h.competes_with && <div className="small muted">对照解释：{h.competes_with}</div>}
                </div>
              ))}
              {!hypotheses.length && <div className="note">还没有登记可检验预测。</div>}
            </div>
          </div>
        </section>

        <section className="step">
          <div className="step-no done">2</div>
          <div className="card">
            <span className="section-tag teal">先写下要算什么，再看结果</span>
            <h2>预注册冻结记录</h2>
            <div className="pill-row" style={{ marginBottom: 12 }}>
              <span className="pill teal">当前 v{latestPrereg?.version ?? "—"}</span>
              <span className="pill">共 {preregs.length} 个版本</span>
              <span className="pill">偏差 {deviations.length} 条</span>
              <span className="pill">反例/异常 {counterexamples.length} 条</span>
            </div>
            {latestPrereg ? (
              <>
                <dl className="kv">
                  <dt>冻结时间</dt><dd>{localTime(latestPrereg.frozen_at || latestPrereg.created_at)}</dd>
                  <dt>冻结标识</dt><dd className="mono">{latestPrereg.preregistration_id}</dd>
                  <dt>计划分析</dt><dd>{Array.isArray(preregPayload.planned_analyses) ? preregPayload.planned_analyses.join("；") : JSON.stringify(preregPayload.planned_analyses ?? preregPayload.planned ?? "—")}</dd>
                  <dt>停止/判定规则</dt><dd>{preregPayload.stopping_rule || preregPayload.stopping || "—"}</dd>
                  <dt>纳入解释</dt><dd className="mono">{Array.isArray(preregPayload.hypothesis_ids) ? preregPayload.hypothesis_ids.join("、") : (latestPrereg.hypothesis_ids ? JSON.stringify(latestPrereg.hypothesis_ids) : "—")}</dd>
                </dl>
                {deviations.length > 0 && (
                  <>
                    <hr className="divider" />
                    <div className="small muted" style={{ marginBottom: 4, fontWeight: 700 }}>后续修订与偏差（历史保留、不覆盖）</div>
                    {deviations.map((dv) => (
                      <div key={dv.deviation_id} className="note amber" style={{ marginBottom: 6 }}>{dv.description || payloadOf(dv).description || "—"}<span className="small muted">　原因：{dv.reason || payloadOf(dv).reason || "—"}</span></div>
                    ))}
                  </>
                )}
              </>
            ) : <div className="note">还没有冻结预注册。</div>}
          </div>
        </section>

        <section className="step">
          <div className="step-no done">3</div>
          <div className="card">
            <span className="section-tag teal">材料切点与反例</span>
            <h2>同一批材料，算清楚它到底是什么</h2>
            <p className="sub">切点只读引用枢机的 <span className="mono">materials.json</span> active 材料，把材料身份、类别、长度与摘要固定在账本里；原始材料本身不被改写。</p>
            <div className="stat-grid">
              <div className="stat"><div className="s-label">经验材料 experience</div><div className="s-value">{expCount || "—"}</div><div className="s-note">枢机的表达、反思与叙事</div></div>
              <div className="stat"><div className="s-label">事实材料 fact</div><div className="s-value">{factCount || "—"}</div><div className="s-note">已核对/外部事实记录</div></div>
              <div className="stat"><div className="s-label">切点固定材料</div><div className="s-value">{cutSummary.total ?? latestCut?.material_count ?? "—"}</div><div className="s-note">材料只在 read 层读取</div></div>
              <div className="stat"><div className="s-label">切点数量</div><div className="s-value">{cutpoints.length}</div><div className="s-note">每个实验复用同一切点</div></div>
            </div>
            {latestCut && (
              <dl className="kv" style={{ marginTop: 12 }}>
                <dt>切点标识</dt><dd className="mono">{latestCut.cutpoint_id}</dd>
                <dt>数据来源</dt><dd className="mono">{latestCut.dataset_ref || cutPayload.dataset_ref || "materials.json"}</dd>
                <dt>内容摘要</dt><dd className="mono">{cutPayload.digest || latestCut.digest || "—"}</dd>
                <dt>截取时间</dt><dd>{localTime(latestCut.captured_from)} ～ {localTime(latestCut.captured_to)}</dd>
              </dl>
            )}
            {counterexamples.length > 0 && (
              <>
                <hr className="divider" />
                <h3>反例 / 异常观测</h3>
                {counterexamples.map((c) => (
                  <div key={c.counterexample_id} className="note amber" style={{ marginBottom: 6 }}>{c.description || payloadOf(c).observation || JSON.stringify(c).slice(0, 220)}</div>
                ))}
              </>
            )}
          </div>
        </section>

        <section className="step">
          <div className="step-no done">4</div>
          <div className="card">
            <span className="section-tag amber">Temporal 真实执行，结果进权威账本</span>
            <h2>实验运行记录</h2>
            <p className="sub">每条运行保留工作流编号、代码版本、环境、随机种子与原始结果；“记录回放”“同参数重算”“新条件新运行”是不同证据，不混写成同一件事。</p>
            <div style={{ overflowX: "auto" }}>
              <table className="simple">
                <thead>
                  <tr><th>运行</th><th>方式</th><th>均值差</th><th>中位数差</th><th>单侧 p</th><th>结果</th><th>Temporal / 工作流</th></tr>
                </thead>
                <tbody>
                  {runs.map((r) => (
                    <tr key={r.run_id}>
                      <td><span className="mono">{short(r.run_id, 16)}</span><div className="small muted">{localTime(r.created_at)}</div></td>
                      <td><span className={`badge ${modeLabel(r.mode).tone}`}>{modeLabel(r.mode).text}</span></td>
                      <td>{fmt(r.result?.observed_diff_mean, 4)}</td>
                      <td>{fmt(r.result?.observed_diff_median, 4)}</td>
                      <td>{fmtP(r.result?.p_value_one_sided)}</td>
                      <td><span className={`badge ${r.outcome === "succeeded" || r.outcome === "completed" ? "ok" : "warm"}`}>{r.outcome || "—"}</span></td>
                      <td><span className="mono">{r.workflow_id ? short(r.workflow_id, 20) : "—"}</span><div className="small muted mono">{r.workflow_run_id ? short(r.workflow_run_id, 22) : short(r.trace_ref, 22) || ""}</div></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {!runs.length && <div className="note" style={{ marginTop: 10 }}>还没有实验运行记录。</div>}
          </div>
        </section>

        <section className="step">
          <div className="step-no warm">5</div>
          <div className="card">
            <span className="section-tag amber">发现与可复现包</span>
            <h2>把发现装进能被别人重新打开的包</h2>
            <div className="stack" style={{ gap: 8, marginBottom: 14 }}>
              {findings.map((f) => (
                <div key={f.finding_id} className="note" style={{ background: "#fbf7ee" }}>
                  <div className="pill-row" style={{ marginBottom: 4 }}><span className="pill amber">{f.status || "finding"}</span><span className="pill mono">{short(f.finding_id, 16)}</span></div>
                  {f.statement}
                </div>
              ))}
              {!findings.length && <div className="note">还没有发现记录。</div>}
            </div>
            {latestPack ? (
              <>
                <div className="pill-row" style={{ marginBottom: 10 }}>
                  <span className="pill teal">复现包 {short(latestPack.pack_id, 16)}</span>
                  <span className="pill">共 {packs.length} 个包</span>
                  <span className="pill">对象存储版本化</span>
                  {packManifest.tracking_backends && <span className="pill amber">{JSON.stringify(packManifest.tracking_backends)}</span>}
                </div>
                <div style={{ overflowX: "auto" }}>
                  <table className="simple">
                    <thead><tr><th>包内构件</th><th>摘要 / 计数</th></tr></thead>
                    <tbody>
                      <tr><td>捆绑包 <span className="mono">bundle.zip</span></td><td className="mono">{short(latestPack.bundle_sha256 || latestPack.payload?.bundle?.sha256 || packManifest.bundle_sha256, 44)}</td></tr>
                      <tr><td>构件数量</td><td>{Object.keys(latestPack.artifact_digests || payloadOf(latestPack).artifact_digests || packManifest.artifact_digests || {}).length} 个，含清单、切点、分析代码、参数、结果、运行记录</td></tr>
                      <tr><td>来源与追踪导出</td><td>PROV-JSON · RO-Crate 1.1 · OpenLineage RunEvent · DVC 阶段与指针</td></tr>
                      <tr><td>贡献归属</td><td>{JSON.stringify(latestPack.contribution_ids || payloadOf(latestPack).contribution_ids || [])}</td></tr>
                      <tr><td>打包时间</td><td>{localTime(latestPack.created_at)}</td></tr>
                    </tbody>
                  </table>
                </div>
              </>
            ) : <div className="note">还没有复现包。</div>}
          </div>
        </section>

        <section className="step">
          <div className="step-no warm">6</div>
          <div className="card">
            <span className="section-tag rose">重新打开它，看看是否仍然对得上</span>
            <h2>复现核验与来源追踪</h2>
            <p className="sub">核验从对象存储重新下载并校验清单与每个构件；三种方式各自说明自己能证明什么、不能证明什么。</p>
            <div style={{ overflowX: "auto" }}>
              <table className="simple">
                <thead><tr><th>时间</th><th>方式</th><th>核验包</th><th>结果摘要</th><th>与原来相比</th></tr></thead>
                <tbody>
                  {verifications.map((v) => {
                    const p = payloadOf(v);
                    const diff: AnyRec = (v.difference as AnyRec) || (p.difference as AnyRec) || {};
                    const mode = String(v.mode || p.mode || "");
                    const matches = v.matches ?? p.matches;
                    const changedFields: any[] = Array.isArray(diff.changed_fields) ? diff.changed_fields : [];
                    let resultText = "—";
                    if (mode === "record_replay" && matches === true) resultText = "一致：从包内记录产物回放（不是重算）";
                    else if (mode === "recompute" && matches === true) resultText = "一致：同参数重新计算，输出摘要相同";
                    else if (mode === "new_run" && diff.recorded_as_new_run === true) resultText = "独立新运行已记录，不与原结果等同";
                    else if (matches === true) resultText = "与原始结果一致";
                    else if (matches === false) resultText = "有可定位的差异";
                    let deltaText = "—";
                    if (mode === "record_replay" && diff.replayed_from_artifact) deltaText = "回放自包内结果产物";
                    else if (mode === "recompute" && changedFields.length === 0) deltaText = "无变动字段：输出摘要一致";
                    else if (changedFields.length) deltaText = `变动字段：${changedFields.join("、")}${diff.parameters?.seed !== undefined && diff.seed_changed_by !== undefined ? `；seed ${diff.parameters.seed - diff.seed_changed_by} → ${diff.parameters.seed}` : ""}`;
                    return (
                      <tr key={v.verification_id}>
                        <td>{localTime(v.created_at)}</td>
                        <td><span className={`badge ${modeLabel(v.mode).tone}`}>{modeLabel(v.mode).text}</span></td>
                        <td className="mono">{short(v.pack_id || p.pack_id, 16)}</td>
                        <td>{resultText}</td>
                        <td className="small">{deltaText}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            {!verifications.length && <div className="note" style={{ marginTop: 10 }}>还没有复现核验记录。</div>}
            {latestVerification && (
              <details style={{ marginTop: 12 }}>
                <summary className="small muted" style={{ cursor: "pointer" }}>查看最近一次核验的账本锚点</summary>
                <dl className="kv" style={{ marginTop: 8 }}>
                  <dt>核验编号</dt><dd className="mono">{latestVerification.verification_id}</dd>
                  <dt>复现包</dt><dd className="mono">{latestVerification.pack_id}</dd>
                  <dt>方式</dt><dd>{modeLabel(latestVerification.mode).text}</dd>
                  <dt>原始运行/输出摘要</dt><dd className="mono">{verificationDifference.original_run_id || verificationDifference.original_output_digest || "—"}</dd>
                  <dt>复现运行/输出摘要</dt><dd className="mono">{verificationDifference.new_run_id || verificationDifference.new_output_digest || verificationDifference.result_artifact_sha256 || "—"}</dd>
                  <dt>说明</dt><dd>{latestVerification.mode === "record_replay" ? "从复现包构件读取已记录的结果；只证明记录回放一致，不代表重新执行。" : latestVerification.mode === "recompute" ? "同参数重新计算并比较输出摘要；只证明本次重算一致。" : latestVerification.mode === "new_run" ? "改变随机种子的独立新运行；结果差异如实保留，不冒充原始结果的复现。" : "—"}</dd>
                </dl>
              </details>
            )}
            <hr className="divider" />
            <div className="pill-row">
              <span className="pill teal">PROV-JSON 来源谱系</span>
              <span className="pill teal">RO-Crate 1.1 可复现包描述</span>
              <span className="pill teal">OpenLineage 运行事件</span>
              <span className="pill teal">DVC 阶段与指针</span>
              <span className="pill">MLflow 未配置时明确标 skipped</span>
            </div>
            <p className="small muted" style={{ marginTop: 8 }}>账本中已记录贡献 {contributions.length} 条。所有新记录归属枢机（self:huiji）；来源追踪导出与原始证据一起保存在本地隔离证据目录，不把本页当成独立科学复现结论。</p>
          </div>
        </section>
      </div>

      <div className="footer-note">
        枢机 · 枢机 self:huiji · 科研台与共同工坊共用一个权威账本 · 页面只呈现实读账本，不预填演示数据
      </div>
    </div>
  );
}

function TopBar() {
  return <TopNav current="/research" />;
}
