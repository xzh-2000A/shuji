"use client";

import TopNav from "./TopNav";
import type { ReactNode } from "react";

/** 页面骨架：导航 + 标题区 + 内容。error 仅控制导航脉冲，页面保留上次成功数据。 */
export default function PageShell({
  current,
  eyebrow,
  title,
  description,
  side,
  error,
  children,
}: {
  current: string;
  eyebrow: string;
  title: ReactNode;
  description?: string;
  side?: ReactNode;
  error?: boolean;
  children: ReactNode;
}) {
  return (
    <main className="shell runtime-shell">
      <TopNav current={current} error={error} />
      <section className="hero runtime-hero">
        <div>
          <div className="eyebrow">{eyebrow}</div>
          <h1>{title}</h1>
          {description && <p>{description}</p>}
        </div>
        {side ? <div className="hero-side runtime-total">{side}</div> : null}
      </section>
      {children}
    </main>
  );
}
