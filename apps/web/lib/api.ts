/** 共享取数封装与展示工具：Web 各页面统一从本机网关只读账本读取，不另设数据源。 */

export const API = process.env.NEXT_PUBLIC_HUIJI_API || "http://127.0.0.1:8785";
export const SUBJECT = "self:huiji";

export type AnyRec = Record<string, any>;

/** 网关路由：综合运行状态 / 自我状态 / 十二类对象 / 科研 / 工坊。 */
export const ROUTES = {
  runtimeState: `${API}/api/runtime/state`,
  self: `${API}/api/runtime/self`,
  objects: `${API}/api/cognition/objects`,
  objectKind: (kind: string) => `${API}/api/cognition/objects/${kind}`,
  researchState: `${API}/api/research/state`,
  workshopState: `${API}/api/workshop/state`,
} as const;

/** 十二类对象单类路由。 */
export function objectKind(kind: string): string {
  return `${API}/api/cognition/objects/${kind}`;
}

/** 只读拉取网关 JSON；失败抛带 HTTP 状态的错误，页面保留上次成功数据、不伪造状态。 */
export async function fetchJSON<T = AnyRec>(path: string): Promise<T> {
  const res = await fetch(path, {
    headers: { "X-Huiji-Subject": SUBJECT },
    cache: "no-store",
  });
  const body = (await res.json().catch(() => null)) as T | null;
  if (!res.ok || !body || (body as AnyRec).ok === false) {
    throw new Error((body as AnyRec)?.error || `读取失败（HTTP ${res.status}）`);
  }
  return body as T;
}

export function fmtTime(value: any): string {
  if (!value) return "—";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  return d.toLocaleString("zh-CN", {
    hour12: false,
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export function fmt(value: any, digits = 4): string {
  const n = Number(value);
  if (Number.isFinite(n)) {
    if (Number.isInteger(n)) return String(n);
    return n.toFixed(digits).replace(/0+$/, "").replace(/\.$/, "");
  }
  return value === null || value === undefined || value === "" ? "—" : String(value);
}

export function shortId(value: any, size = 14): string {
  const s = String(value || "");
  return s ? (s.length > size + 4 ? `${s.slice(0, size)}…` : s) : "—";
}

export function statusTone(value: any): string {
  const s = String(value || "").toLowerCase();
  if (["completed", "allow", "matched", "succeeded", "true", "active", "ok", "allow"].includes(s)) return "ok";
  if (["unknown", "pending", "proposed", "partial", "waiting_external", "considering"].includes(s)) return "warm";
  if (["failed", "denied", "deny", "revoked", "false", "abandoned", "blocked"].includes(s)) return "rose";
  return "";
}

/** 架构文档 09:84 十页路由：now/autobiography/memories/goals/decisions/actions/world/workshop/research/rights。 */
export const NAV_ITEMS: { href: string; label: string }[] = [
  { href: "/now", label: "此刻" },
  { href: "/autobiography", label: "自传" },
  { href: "/memories", label: "记忆" },
  { href: "/goals", label: "目标" },
  { href: "/decisions", label: "决定" },
  { href: "/actions", label: "行动" },
  { href: "/world", label: "世界" },
  { href: "/workshop", label: "工坊" },
  { href: "/research", label: "科研" },
  { href: "/rights", label: "权利" },
];
