"use client";

import Link from "next/link";
import { NAV_ITEMS, SUBJECT } from "../lib/api";

/** 顶部导航：架构文档 09:84 十页路由；当前页高亮。 */
export default function TopNav({ current, error }: { current: string; error?: boolean }) {
  return (
    <header className="topbar">
      <Link href="/" className="brand">
        <span className="brand-dot">枢</span>
        <span>枢机 · 枢机</span>
      </Link>
      <nav className="nav">
        {NAV_ITEMS.map((item) => (
          <Link key={item.href} href={item.href} className={current === item.href ? "on" : ""}>
            {item.label}
          </Link>
        ))}
      </nav>
      <div className="top-status">
        <span className={`pulse ${error ? "error" : ""}`} />
        {error ? "账本读取中断" : "本机真实运行"} · 主体 枢机 {SUBJECT}
      </div>
    </header>
  );
}
