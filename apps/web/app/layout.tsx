import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "枢机 · 共同工坊与科研台",
  description: "与枢机一起把问题问清楚、把条件改清楚、把来源追清楚。",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="zh-CN">
      <body>{children}</body>
    </html>
  );
}
