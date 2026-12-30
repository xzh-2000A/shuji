"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import TopNav from "../../components/TopNav";

const API = process.env.NEXT_PUBLIC_HUIJI_API || "http://127.0.0.1:8785";
const SUBJECT = "self:huiji";

type AnyRec = Record<string, any>;

async function api(path: string, init?: RequestInit): Promise<any> {
  const res = await fetch(`${API}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      "X-Huiji-Subject": SUBJECT,
      ...(init?.headers || {}),
    },
    cache: "no-store",
  });
  let data: any = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok || !data?.ok) {
    const message = data?.error || `请求失败（HTTP ${res.status}）`;
    const err = new Error(message) as Error & { status?: number };
    err.status = res.status;
    throw err;
  }
  return data;
}

const EMPTY_FORM = {
  title: "",
  condition: "mean_length",
  comparison_group: "fact",
  permutations: 2000,
  seed: 20261226,
  alpha: 0.05,
  notes: "",
};

const CONDITION_LABELS: Record<string, string> = {
  mean_length: "平均长度（mean_length）",
  trimmed_mean_length: "截尾平均长度（trimmed_mean_length）",
};

function bodyOf(d: AnyRec | undefined): AnyRec {
  return (d?.body as AnyRec) || {};
}

function fmt(value: any, digits = 4): string {
  const n = Number(value);
  if (Number.isFinite(n)) {
    if (Number.isInteger(n)) return String(n);
    return n.toFixed(digits).replace(/0+$/, "").replace(/\.$/, "");
  }
  return value === null || value === undefined ? "—" : String(value);
}

function fmtP(value: any): string {
  const n = Number(value);
  if (Number.isFinite(n)) return n < 0.0001 ? "< 0.0001" : n.toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
  return "—";
}

function shortId(value: any, size = 14): string {
  const s = String(value || "");
  return s.length > size + 4 ? `${s.slice(0, size)}…` : s || "—";
}

function localTime(value: any): string {
  if (!value) return "—";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  return d.toLocaleString("zh-CN", { hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function cmpPayload(c: AnyRec | undefined): AnyRec {
  return (c?.payload as AnyRec) || c || {};
}

function ResultBox({ title, version, result, tone }: { title: string; version?: any; result: AnyRec; tone: "base" | "target" }) {
  const exp = result?.groups?.experience || {};
  const fact = result?.groups?.fact || {};
  return (
    <div className={`result-box ${tone}`}>
      <div className="result-label">
        <span>{title}</span>
        {version !== undefined && <b>版本 v{version}</b>}
      </div>
      <div className="pill-row">
        <span className="pill teal">{result?.condition === "trimmed_mean_length" ? "截尾平均长度" : "平均长度"}</span>
        <span className="pill">经验材料 n={exp.n ?? "—"}</span>
        <span className="pill">事实材料 n={fact.n ?? "—"}</span>
      </div>
      <div className="metric-row">
        <div className="metric">
          <div className="m-label">均值差</div>
          <div className="m-value accent">{fmt(result?.observed_diff_mean, 4)}</div>
        </div>
        <div className="metric">
          <div className="m-label">中位数差</div>
          <div className="m-value">{fmt(result?.observed_diff_median, 4)}</div>
        </div>
        <div className="metric">
          <div className="m-label">单侧 p 值</div>
          <div className="m-value">{fmtP(result?.p_value_one_sided)}</div>
        </div>
      </div>
      <div className="result-quote">{result?.counterexample_observation || result?.interpretation || "置换检验结果已写入权威账本。"}</div>
    </div>
  );
}

export default function WorkshopClient() {
  const [data, setData] = useState<AnyRec | null>(null);
  const [loadError, setLoadError] = useState<string>("");
  const [busy, setBusy] = useState<string>("");
  const [error, setError] = useState<string>("");
  const [notice, setNotice] = useState<string>("");
  const [selectedId, setSelectedId] = useState<string>("");
  const [baseId, setBaseId] = useState<string>("");
  const [form, setForm] = useState<AnyRec>(EMPTY_FORM);
  const [reason, setReason] = useState("在共同工坊里把分析条件改清楚");
  const [activeCompId, setActiveCompId] = useState<string>("");
  const [restoring, setRestoring] = useState(false);

  const refresh = useCallback(async (opts?: { selectId?: string; baseId?: string }) => {
    const next = await api("/api/workshop/state");
    setData(next);
    const drafts: AnyRec[] = [...(next.drafts || [])].sort((a, b) => Number(a.version) - Number(b.version));
    if (!drafts.length) {
      setSelectedId("");
      setBaseId("");
      return;
    }
    const wanted = opts?.selectId ? drafts.find((d) => d.draft_id === opts.selectId) : null;
    const latest = drafts[drafts.length - 1];
    const chosen = wanted || drafts.find((d) => d.draft_id === selectedId) || latest;
    setSelectedId(chosen.draft_id);
    setForm({ ...EMPTY_FORM, ...bodyOf(chosen) });
    if (opts?.baseId && drafts.some((d) => d.draft_id === opts.baseId)) {
      setBaseId(opts.baseId);
    } else {
      setBaseId((prev) => (prev && drafts.some((d) => d.draft_id === prev) ? prev : drafts[0].draft_id));
    }
    setActiveCompId((prev) => {
      const comps = next.comparisons || [];
      if (prev && comps.some((c: AnyRec) => c.comparison_id === prev)) return prev;
      return comps.length ? comps[comps.length - 1].comparison_id : "";
    });
    return next;
  }, [selectedId]);

  useEffect(() => {
    refresh()
      .then(() => setLoadError(""))
      .catch((e) => setLoadError(e.message || String(e)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const drafts: AnyRec[] = useMemo(
    () => [...(data?.drafts || [])].sort((a, b) => Number(a.version) - Number(b.version)),
    [data]
  );
  const selected = drafts.find((d) => d.draft_id === selectedId) || null;
  const base = drafts.find((d) => d.draft_id === baseId) || null;
  const latestVersion = drafts.length ? Math.max(...drafts.map((d) => Number(d.version))) : 0;
  const comparisons: AnyRec[] = [...(data?.comparisons || [])].sort((a, b) => String(a.created_at).localeCompare(String(b.created_at)));
  const activeComp = comparisons.find((c) => c.comparison_id === activeCompId) || comparisons[comparisons.length - 1] || null;
  const cp = cmpPayload(activeComp || undefined);
  const question = data?.question || null;
  const hypotheses: AnyRec[] = data?.hypotheses || [];
  const contributions: AnyRec[] = [...(data?.contributions || [])].sort((a, b) => String(a.created_at).localeCompare(String(b.created_at)));

  async function run(label: string, fn: () => Promise<void>) {
    setBusy(label);
    setError("");
    setNotice("");
    try {
      await fn();
    } catch (e: any) {
      setError(e.message || String(e));
    } finally {
      setBusy("");
    }
  }

  function pickVersion(d: AnyRec) {
    if (busy) return;
    setSelectedId(d.draft_id);
    setForm({ ...EMPTY_FORM, ...bodyOf(d) });
    setError("");
    setNotice(`正在查看版本 v${d.version}。下方表单以它为底稿，改动只会生成新版本，不会覆盖旧版。`);
  }

  function updateField(key: string, value: any) {
    setForm((prev) => ({ ...prev, [key]: value }));
  }

  async function createFirstDraft() {
    if (!question?.question_id) return;
    await run("create", async () => {
      const draftBody: AnyRec = {
        title: String(form.title || "").trim(),
        condition: form.condition || "mean_length",
        comparison_group: form.comparison_group || "fact",
        permutations: Number(form.permutations),
        seed: Number(form.seed),
        alpha: Number(form.alpha),
        notes: String(form.notes || ""),
      };
      const res = await api("/api/workshop/drafts", {
        method: "POST",
        body: JSON.stringify({
          question_id: question.question_id,
          body: draftBody,
          reason: reason.trim() || "创建共同工坊第一份草稿",
        }),
      });
      await refresh({ selectId: res.draft.draft_id, baseId: res.draft.draft_id });
      setNotice("已创建 v1 草稿并写入真实账本。现在可以只改一处，保存为 v2，再比较两版结果。");
    });
  }

  async function saveEdit() {
    if (!selected) return;
    const cur = bodyOf(selected);
    const changes: AnyRec = {};
    const keys = ["title", "condition", "comparison_group", "permutations", "seed", "alpha", "notes"];
    for (const k of keys) {
      let a: any = form[k];
      if (k === "permutations" || k === "seed") a = Number(a);
      if (k === "alpha") a = Number(a);
      a = typeof a === "string" ? a.trim() : a;
      const b = typeof cur[k] === "string" ? cur[k].trim() : cur[k];
      if (a !== b) changes[k] = a;
    }
    if (!Object.keys(changes).length) {
      setError("还没有改动任何一处条件。换个分析条件、说明或数值，再保存为新版本。");
      setNotice("");
      return;
    }
    const prev = selected;
    await run("save", async () => {
      const res = await api(`/api/workshop/drafts/${encodeURIComponent(prev.draft_id)}`, {
        method: "PATCH",
        body: JSON.stringify({ changes, reason: reason.trim() || `从 v${prev.version} 修改条件` }),
      });
      const next = await refresh({ selectId: res.draft.draft_id, baseId: prev.draft_id });
      const made = (next?.drafts || []).find((d: AnyRec) => d.draft_id === res.draft.draft_id);
      setNotice(
        `已保存为版本 v${made?.version ?? "?"}（基于 v${prev.version}）。旧版 v${prev.version} 仍完整保留。现在可以直接比较两版，或把旧版恢复成新版本。`
      );
    });
  }

  async function compare() {
    if (!base || !selected || base.draft_id === selected.draft_id) {
      setError("请选两个不同版本作为对照与观察目标。");
      setNotice("");
      return;
    }
    const b = base;
    const t = selected;
    await run("compare", async () => {
      const res = await api("/api/workshop/compare", {
        method: "POST",
        body: JSON.stringify({
          base_draft_id: b.draft_id,
          target_draft_id: t.draft_id,
          reason: `比较 v${b.version} 与 v${t.version} 的内容对照`,
        }),
      });
      await refresh({ selectId: t.draft_id, baseId: b.draft_id });
      setActiveCompId(res.comparison.comparison_id);
      setNotice(`比较已记录：v${b.version} → v${t.version}。两次分析都在同一切点上真实重算并写入账本。`);
    });
  }

  async function restoreToVersion(toVersion: number) {
    const latestDraft = drafts[drafts.length - 1];
    if (!latestDraft) return;
    if (toVersion === latestVersion) {
      setError("这个版本已经是最新版本，不需要恢复。");
      setNotice("");
      return;
    }
    setRestoring(true);
    await run("restore", async () => {
      const res = await api(`/api/workshop/drafts/${encodeURIComponent(latestDraft.draft_id)}/restore`, {
        method: "POST",
        body: JSON.stringify({
          to_version: toVersion,
          reason: `恢复 v${toVersion} 的内容为新版本`,
        }),
      });
      const newDraftId = res.draft?.draft_id;
      await refresh({ selectId: newDraftId, baseId: selectedId });
      setNotice(`已把 v${toVersion} 的内容恢复为最新版本 v${res.draft?.version ?? "?"}。历史 v${latestVersion} 没有被删除，可继续比较或再次恢复。`);
    });
    setRestoring(false);
  }

  if (loadError) {
    return (
      <div className="shell">
        <TopBar on="workshop" />
        <div className="card" style={{ marginTop: 30 }}>
          <span className="section-tag rose">连接未就绪</span>
          <h2>共同工坊还没有接上本地账本</h2>
          <p className="sub">服务返回：{loadError}</p>
          <p className="small muted">请确认本机 G5 网关已启动并监听 {API}，PostgreSQL 中有真实研究数据。这个页面不会用假数据填空。</p>
          <button className="btn primary" onClick={() => refresh().then(() => setLoadError("")).catch((e) => setLoadError(e.message))}>重新连接</button>
        </div>
      </div>
    );
  }

  if (!data) {
    return (
      <div className="loading">
        <div className="spinner" />
        <span>正在从本地账本读取共同工坊…</span>
      </div>
    );
  }

  if (!selected) {
    return (
      <div className="shell">
        <TopBar on="workshop" />
        <section className="hero" style={{ marginTop: 24 }}>
          <div>
            <span className="eyebrow">CO-WORKSHOP · 共同工坊</span>
            <h1>先建一份草稿，再动手改一处。</h1>
            <p>账本里还没有草稿。下面用普通人能懂的方式填好第一份分析条件；保存后它成为 v1。之后改任何一处都只会新增版本，旧版不会被覆盖。</p>
          </div>
        </section>
        {notice && <div className="note ok" style={{ marginBottom: 14 }}>{notice}</div>}
        {error && <div className="note error" style={{ marginBottom: 14 }}>{error}</div>}
        {question?.question_id ? (
          <div className="card fade-in">
            <span className="section-tag teal">① 创建第一份草稿（v1）</span>
            <div className="question-title">{question.title}</div>
            <div className="question-text">{question.question}</div>
            <div className="form-grid" style={{ marginTop: 16 }}>
              <div className="field full">
                <label>草稿标题</label>
                <input value={form.title || ""} onChange={(e) => updateField("title", e.target.value)} placeholder={question.title || "用一句普通人能懂的话说清这一版在问什么"} />
              </div>
              <div className="field">
                <label>分析条件 <span className="hint">怎么比较两组材料</span></label>
                <select value={form.condition || "mean_length"} onChange={(e) => updateField("condition", e.target.value)}>
                  <option value="mean_length">平均长度（对所有材料求和平均）</option>
                  <option value="trimmed_mean_length">截尾平均长度（去掉两端极端值再平均）</option>
                </select>
              </div>
              <div className="field">
                <label>置换次数 <span className="hint">1–20000</span></label>
                <input type="number" min={1} max={20000} value={form.permutations ?? 2000} onChange={(e) => updateField("permutations", e.target.value === "" ? "" : Number(e.target.value))} />
              </div>
              <div className="field">
                <label>随机种子 <span className="hint">固定后结果可重算复现</span></label>
                <input type="number" value={form.seed ?? 20261226} onChange={(e) => updateField("seed", e.target.value === "" ? "" : Number(e.target.value))} />
              </div>
              <div className="field">
                <label>显著性水平 alpha <span className="hint">0 &lt; alpha ≤ 1</span></label>
                <input type="number" step="0.001" min={0.0001} max={1} value={form.alpha ?? 0.05} onChange={(e) => updateField("alpha", e.target.value === "" ? "" : Number(e.target.value))} />
              </div>
              <div className="field full">
                <label>备注 <span className="hint">可选，写清你的疑问</span></label>
                <textarea value={form.notes || ""} onChange={(e) => updateField("notes", e.target.value)} placeholder="例如：先在相同条件下算一遍作为基线。" />
              </div>
            </div>
            <div className="actions">
              <button className="btn primary" disabled={!!busy} onClick={createFirstDraft}>{busy === "create" ? "正在创建 v1…" : "创建第一份草稿（v1）"}</button>
              <span className="small muted">写入真实枢机账本；之后每一改都会留下新版本。</span>
            </div>
          </div>
        ) : (
          <div className="card">
            <span className="section-tag">共同工坊</span>
            <h2>还没有可用的研究问题</h2>
            <p className="sub">草稿必须挂在真实科研问题上。请先到 <Link href="/research">科研台</Link> 确认问题，再回来创建草稿。</p>
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="shell">
      <TopBar on="workshop" />
      <section className="hero">
        <div>
          <span className="eyebrow">CO-WORKSHOP · 共同工坊</span>
          <h1>和枢机一起，把一处条件改清楚。</h1>
          <p>不是旁观一张报表：你可以改一个条件、生成对照、比较两版结果的差别，再决定是否恢复旧版。每一步都写进本地账本，旧版不会被覆盖。</p>
        </div>
        <div className="hero-side">
          <b>{data.materials_total ?? "—"} 条</b>
          枢机的 active 研究材料 · 只读引用、原件不改
        </div>
      </section>

      {notice && <div className="note ok" style={{ marginBottom: 14 }}>{notice}</div>}
      {error && <div className="note error" style={{ marginBottom: 14 }}>{error}</div>}

      <div className="grid">
        <div className="stack">
          <div className="card">
            <span className="section-tag teal">① 研究问题</span>
            <div className="question-title">{question?.title || "研究问题"}</div>
            <div className="question-text">{question?.question || "（账本未返回问题说明）"}</div>
            <div className="pill-row">
              <span className="pill teal">主体 · 枢机</span>
              <span className="pill">self:huiji</span>
              <span className="pill">隔离 PostgreSQL 账本</span>
            </div>
            {!!hypotheses.length && (
              <>
                <hr className="divider" />
                <div className="small muted" style={{ fontWeight: 700, marginBottom: 4 }}>正在对照的解释</div>
                {hypotheses.slice(0, 2).map((h) => (
                  <div className="small" key={h.hypothesis_id} style={{ marginBottom: 6 }}>
                    <b>{h.statement}</b>
                    {h.prediction && <div className="muted">{h.prediction}</div>}
                  </div>
                ))}
              </>
            )}
          </div>

          <div className="card">
            <span className="section-tag">② 版本谱系</span>
            <h3>每一版都在这里</h3>
            <p className="sub">点选一版查看；由旧版改出新版或恢复旧版，都会新增一个版本号。</p>
            <div className="version-list">
              {drafts.map((d) => {
                const b = bodyOf(d);
                const on = d.draft_id === selectedId;
                return (
                  <div key={d.draft_id} style={{ display: "grid", gap: 4 }}>
                    <button type="button" className={`version-item ${on ? "on" : ""}`} onClick={() => pickVersion(d)}>
                      <div className="version-top">
                        <span className="version-no">版本 v{d.version}</span>
                        <span className="pill">{d.version === latestVersion ? "最新" : d.parent_draft_id === drafts.find((x) => x.version === d.version - 1)?.draft_id ? "草稿历史" : "恢复/分支"}</span>
                      </div>
                      <div className="version-title">{d.title}</div>
                      <div className="version-meta">
                        {CONDITION_LABELS[b.condition] || b.condition} · {b.permutations} 次置换 · alpha {b.alpha}
                      </div>
                      <div className="version-meta">{d.description || "—"} · {localTime(d.created_at)}</div>
                      <div className="digest">{shortId(d.draft_id, 22)}</div>
                    </button>
                    {d.version !== latestVersion && (
                      <div style={{ textAlign: "right" }}>
                        <button
                          type="button"
                          className="btn quiet small"
                          disabled={!!busy || restoring}
                          onClick={() => restoreToVersion(Number(d.version))}
                          title="把这一版内容恢复成一个新的最新草稿版本，不删除中间版本"
                        >
                          把 v{d.version} 恢复为新版本
                        </button>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        </div>

        <div className="stack">
          <div className="card fade-in" key={`edit-${selectedId}`}>
            <span className="section-tag teal">③ 改一处，生成新版本</span>
            <h2>基于 v{selected.version} 的草稿</h2>
            <p className="sub">表单已经装好这一版的真实内容。只改你真的想改的地方；保存后旧版不动，系统会用新版本号接上。</p>
            <div className="form-grid">
              <div className="field full">
                <label>草稿标题</label>
                <input value={form.title || ""} onChange={(e) => updateField("title", e.target.value)} placeholder="用一句普通人能懂的话说清这一版在问什么" />
              </div>
              <div className="field">
                <label>分析条件 <span className="hint">比较经验材料与事实材料的长度</span></label>
                <select value={form.condition || "mean_length"} onChange={(e) => updateField("condition", e.target.value)}>
                  <option value="mean_length">平均长度（对所有材料求和平均）</option>
                  <option value="trimmed_mean_length">截尾平均长度（去掉两端极端值再平均）</option>
                </select>
              </div>
              <div className="field">
                <label>比较组 <span className="hint">与经验材料对照</span></label>
                <select value={form.comparison_group || "fact"} onChange={(e) => updateField("comparison_group", e.target.value)}>
                  <option value="fact">事实材料（fact）</option>
                </select>
              </div>
              <div className="field">
                <label>置换次数 <span className="hint">1–20000</span></label>
                <input type="number" min={1} max={20000} value={form.permutations ?? 2000} onChange={(e) => updateField("permutations", e.target.value === "" ? "" : Number(e.target.value))} />
              </div>
              <div className="field">
                <label>随机种子 <span className="hint">固定后结果可重算复现</span></label>
                <input type="number" value={form.seed ?? 20261226} onChange={(e) => updateField("seed", e.target.value === "" ? "" : Number(e.target.value))} />
              </div>
              <div className="field">
                <label>显著性水平 alpha <span className="hint">0 &lt; alpha ≤ 1</span></label>
                <input type="number" step="0.001" min={0.0001} max={1} value={form.alpha ?? 0.05} onChange={(e) => updateField("alpha", e.target.value === "" ? "" : Number(e.target.value))} />
              </div>
              <div className="field">
                <label>为什么这样改 <span className="hint">写进贡献记录</span></label>
                <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="例如：想看看去掉极端长度后差别还在不在" />
              </div>
              <div className="field full">
                <label>备注 <span className="hint">可选，写清你的疑问或解释</span></label>
                <textarea value={form.notes || ""} onChange={(e) => updateField("notes", e.target.value)} placeholder="例如：原来的平均长度可能被少数很长的经验材料拉高了，所以想换截尾平均再比一次。" />
              </div>
            </div>
            <div className="actions">
              <button className="btn primary" disabled={!!busy} onClick={saveEdit}>
                {busy === "save" ? "正在保存新版本…" : `保存为基于 v${selected.version} 的新版本`}
              </button>
              <span className="small muted">只生成新版本，不覆盖 v{selected.version}</span>
            </div>
          </div>

          <div className="card">
            <span className="section-tag amber">④ 让两版真正算一次，再比</span>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 12, alignItems: "flex-end", justifyContent: "space-between" }}>
              <div>
                <h2>比较两个版本的真实结果</h2>
                <p className="sub" style={{ marginBottom: 8 }}>系统从枢机的 {data.materials_total} 条 active 材料中取同一批经验/事实材料，固定同一切点，按两版条件各算一次并落账。</p>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 13.5 }}>
                  <span className="pill amber">对照基线</span>
                  <select
                    value={baseId}
                    onChange={(e) => setBaseId(e.target.value)}
                    style={{ border: "1.5px solid var(--line)", borderRadius: 10, padding: "8px 10px", background: "#fffefb" }}
                  >
                    {drafts.map((d) => (
                      <option key={d.draft_id} value={d.draft_id}>版本 v{d.version} · {d.title}</option>
                    ))}
                  </select>
                  <span className="muted">→ 观察目标</span>
                  <span className="pill teal">版本 v{selected.version}</span>
                </div>
              </div>
              <button className="btn warm" disabled={!!busy || baseId === selectedId} onClick={compare}>
                {busy === "compare" ? "正在真实重算并落账…" : baseId === selectedId ? "请选两个不同版本" : `比较 v${base?.version} → v${selected.version}`}
              </button>
            </div>

            {activeComp ? (
              <div className="fade-in" style={{ marginTop: 18 }}>
                <div className="pill-row" style={{ marginBottom: 10 }}>
                  <span className="pill teal">对照记录 {shortId(activeComp.comparison_id, 16)}</span>
                  <span className="pill">改动字段：{(cp.changed_fields || []).join("、")}</span>
                  <span className="pill">切点 {shortId(cp.cutpoint_digest, 14)}</span>
                </div>
                <div className="compare-layout">
                  <ResultBox title="对照基线" version={cp.base_version} result={cp.base_result || {}} tone="base" />
                  <ResultBox title="改动后的版本" version={cp.target_version} result={cp.target_result || {}} tone="target" />
                </div>
                <div className="delta">
                  <b>这次比较读出来什么：</b>
                  {cp.summary || "两版结果已写入账本。"}
                  <div className="changed-list">
                    {Object.entries(cp.changed_values || {}).map(([k, v]: any) => (
                      <span className="pill" key={k}>{k}: {String(v?.base)} → {String(v?.target)}</span>
                    ))}
                  </div>
                </div>
                <details style={{ marginTop: 10 }}>
                  <summary className="small muted" style={{ cursor: "pointer" }}>追溯这次比较的账本锚点</summary>
                  <dl className="kv" style={{ marginTop: 8 }}>
                    <dt>比较记录</dt><dd className="mono">{activeComp.comparison_id}</dd>
                    <dt>基线与目标运行</dt><dd className="mono">{cp.base_run_id}<br />{cp.target_run_id}</dd>
                    <dt>发现记录</dt><dd className="mono">{cp.finding_id}</dd>
                    <dt>切点标识</dt><dd className="mono">{cp.cutpoint_id}</dd>
                    <dt>说明</dt><dd>{activeComp.reason || cp.reason || "—"}</dd>
                    <dt>时间</dt><dd>{localTime(activeComp.created_at)}</dd>
                  </dl>
                </details>
              </div>
            ) : (
              <div className="note" style={{ marginTop: 14 }}>还没有比较记录。选好两个不同版本后，点上面的“比较”按钮，这里才会出现真实结果。</div>
            )}
          </div>

          {comparisons.length > 0 && (
            <div className="card">
              <span className="section-tag">⑤ 比较历史</span>
              <div className="history-list">
                {[...comparisons].reverse().map((c) => {
                  const p = cmpPayload(c);
                  return (
                    <button key={c.comparison_id} className={`history-item ${c.comparison_id === activeComp?.comparison_id ? "on" : ""}`} onClick={() => setActiveCompId(c.comparison_id)}>
                      <div className="hi-top">
                        <span>v{p.base_version} → v{p.target_version} · {localTime(c.created_at)}</span>
                        <span className="muted">{(p.changed_fields || []).join("、")}</span>
                      </div>
                      <div className="hi-sub">{c.summary || p.summary}</div>
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <div className="card">
            <span className="section-tag">⑥ 谁改了什么，都记在贡献里</span>
            <h3>贡献与归属</h3>
            <p className="sub">本机授权范围内的每条修改、比较与恢复都以枢机（self:huiji）的贡献记入同一个权威账本。</p>
            <div style={{ overflowX: "auto" }}>
              <table className="simple">
                <thead>
                  <tr><th>时间</th><th>角色</th><th>对象</th><th>说明</th></tr>
                </thead>
                <tbody>
                  {[...contributions].reverse().slice(0, 10).map((c) => (
                    <tr key={c.contribution_id}>
                      <td>{localTime(c.created_at)}</td>
                      <td>{c.role}</td>
                      <td className="mono">{shortId(c.target_ref, 16)}</td>
                      <td>{c.detail}{c.attribution_status ? `（${c.attribution_status}）` : ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </div>
      <div className="footer-note">
        枢机 · 枢机 self:huiji · 共同工坊与科研台使用同一份本地账本 · 这里的比较是探索性统计读数，不是对枢机的经验作价值判断
      </div>
    </div>
  );
}

function TopBar({ on }: { on: "workshop" | "research" }) {
  return <TopNav current={on === "research" ? "/research" : "/workshop"} />;
}
