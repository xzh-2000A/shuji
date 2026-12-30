import Link from "next/link";

export default function Home() {
  return (
    <main className="home">
      <div className="home-mark">枢</div>
      <p className="eyebrow">SHUJI · 枢机</p>
      <h1>枢机正在真实运行，<br />把每一步看明白。</h1>
      <p className="lead">
        从真实模型的审议与反思，到有授权的行动回读、连续性与成长的版本，再到共同工坊和科研台，
        都接在同一本本地账本上。打开运行总览，直接看正在发生的记录。
      </p>
      <div className="home-actions">
        <Link className="btn primary" href="/now">查看此刻状态</Link>
        <Link className="btn quiet" href="/runtime">查看真实运行总览</Link>
        <Link className="btn quiet" href="/goals">目标</Link>
        <Link className="btn quiet" href="/workshop">共同工坊</Link>
        <Link className="btn quiet" href="/research">科研台</Link>
      </div>
      <p className="home-foot">枢机 · self:huiji · 本机真实运行与受控组件</p>
    </main>
  );
}
