"use client";

import type { ReactNode } from "react";
import { fmt } from "../lib/api";

/** 卡片壳：分区标签 + 标题 + 副述 + 角标 + 内容。 */
export function Card({
  tag,
  tagTone = "teal",
  title,
  sub,
  badge,
  children,
  className = "",
}: {
  tag?: string;
  tagTone?: "teal" | "rose" | "";
  title?: ReactNode;
  sub?: string;
  badge?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`card ${className}`.trim()}>
      {(tag || title || badge) && (
        <div className="runtime-card-head">
          <div>
            {tag && <div className={`section-tag ${tagTone}`}>{tag}</div>}
            {title && <h2>{title}</h2>}
            {sub && <p className="sub">{sub}</p>}
          </div>
          {badge}
        </div>
      )}
      {children}
    </section>
  );
}

export type StatItem = { label: string; value: any; note?: string };

/** 统计网格：label / value / note。 */
export function StatGrid({ items, cols = 4 }: { items: StatItem[]; cols?: 3 | 4 | 6 }) {
  const cls = cols === 6 ? "runtime-stats" : "stat-grid";
  return (
    <div className={cls}>
      {items.map((it) => (
        <div className={cols === 6 ? "runtime-stat" : "stat"} key={it.label}>
          <div className={cols === 6 ? "rs-label" : "s-label"}>{it.label}</div>
          <div className={cols === 6 ? "rs-value" : "s-value"}>{fmt(it.value)}</div>
          {it.note && <div className={cols === 6 ? "rs-note" : "s-note"}>{it.note}</div>}
        </div>
      ))}
    </div>
  );
}

/** 通用条目列表：空态兜底。 */
export function EntryList({
  items,
  render,
  empty = "本工作区暂未找到对应记录。",
}: {
  items: any[];
  render: (item: any, index: number) => ReactNode;
  empty?: string;
}) {
  if (!items || items.length === 0) {
    return <div className="note">{empty}</div>;
  }
  return (
    <div className="history-list">
      {items.map((item, idx) => (
        <div className="history-item" key={idx}>
          {render(item, idx)}
        </div>
      ))}
    </div>
  );
}
