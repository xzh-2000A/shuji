"""枢机架构台 · 本地可运行控制台（仅 Python 标准库）。

一条命令即可打开：python apps/public-console/server.py
- 复用架构中的 ObservationStore（观察只追加存储）
- 规则驱动的演示闭环：观察 → 评价 → 决定 → 行动/回读 → 反思
- 数据只写本机 .local/public-console/，不调用外部服务，不包含任何个人数据
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import sqlite3
import threading
import uuid
import webbrowser
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
for extra in (ROOT / "src",):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from huiji.observations import ObservationStore  # noqa: E402

STATIC = Path(__file__).resolve().parent / "static"
DATA_DIR = ROOT / ".local" / "public-console"
STORE = ObservationStore(DATA_DIR / "observations.sqlite")
RUNS_DB = DATA_DIR / "runs.sqlite"
LOCK = threading.Lock()
SUBJECT = "self:local"
GOALS = [
    {"id": "goal-focus", "title": "把今天最重要的任务推进清楚", "base": 0.70},
    {"id": "goal-memory", "title": "整理并核对本地记忆", "base": 0.55},
    {"id": "goal-rule", "title": "把经验写成可复查的规则", "base": 0.42},
]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def runs_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(RUNS_DB, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS runs (
        id TEXT PRIMARY KEY, ts TEXT, observation_id TEXT, text TEXT, kind TEXT,
        signal TEXT, emotion TEXT, goal_id TEXT, goal_title TEXT, score REAL,
        decision TEXT, action TEXT, receipt TEXT, readback TEXT, status TEXT,
        reflection TEXT, rule TEXT)"""
    )
    return conn


def seed_observations() -> None:
    if STORE.count() > 0:
        return
    samples = [
        ("experience", "先看到结果，再写结论", "今天的接口检查返回了真实读数，我先记下来再下结论。"),
        ("fact", "一次本地演示的目标", "把『观察—评价—决定—行动回读—反思』完整走一遍。"),
    ]
    for kind, title, content in samples:
        STORE.register_observation(SUBJECT, kind, title, content, "本地演示种子（通用示例，不是真实用户材料）")


def build_cycle(text: str, kind: str, simulate_unknown: bool) -> dict:
    title = text.strip().splitlines()[0][:40] or "新观察"
    observation = STORE.register_observation(
        SUBJECT, kind, title, text.strip(), "本地架构台新UI输入（未外部核实）"
    )
    lowered = text.lower()
    positive = ["成功", "跑通", "完成", "通过", "喜欢", "安心", "顺利", "好看", "阳光", "成长", "有效"]
    negative = ["失败", "错误", "报错", "拒绝", "卡住", "崩", "担心", "失败", "不开心", "风险", "未知"]
    p = sum(1 for w in positive if w in text)
    n = sum(1 for w in negative if w in text)
    failure = any(w in text for w in ["失败", "错误", "报错", "拒绝", "崩"])
    if failure or n > p:
        signal, emotion, mood = "threat", "谨慎 / 关注", 0.35
    elif p > n:
        signal, emotion, mood = "progress", "喜悦 / 有干劲", 0.78
    else:
        signal, emotion, mood = "neutral", "平静", 0.52

    weights = []
    for goal in GOALS:
        boost = 0.08
        if goal["id"] == "goal-focus" and any(w in text for w in ["任务", "接口", "测试", "代码", "页面", "构建", "检查"]):
            boost += 0.12
        if goal["id"] == "goal-memory" and any(w in text for w in ["记忆", "观察", "记录", "笔记", "历史"]):
            boost += 0.12
        if goal["id"] == "goal-rule" and any(w in text for w in ["规则", "反思", "教训", "经验", "方法"]):
            boost += 0.12
        score = round(goal["base"] + boost + (0.05 if signal == "progress" else 0), 2)
        weights.append({**goal, "score": score})
    weights.sort(key=lambda g: g["score"], reverse=True)
    chosen = weights[0]
    decision = (
        f"把注意力放在「{chosen['title']}」；因为它的得分 {chosen['score']} 最高，"
        f"本轮观察带来「{signal}」信号，决定先做一个可回读的小行动。"
    )

    if simulate_unknown or failure:
        status = "unknown" if simulate_unknown else "failed"
        receipt = "已发送到本地模拟世界 (world://local/note)" if simulate_unknown else "模拟适配器回报：执行失败"
        readback = "未回读 / 回读不匹配" if simulate_unknown else "回读：目标未出现或内容不一致"
        outcome_note = "回执与回读没有闭环成功，只能按实际记成未知/失败，不能宣称完成。"
        rule = "回读未闭环时记为未知；先解决证据缺口，再继续下一步。"
    else:
        status = "completed"
        digest = hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:12]
        receipt = f"本地模拟回执 sha256:{digest} · 已登记到 world://local/note"
        readback = f"独立回读：文件存在，摘要 {digest} 一致"
        outcome_note = "回执与独立回读匹配，记为完成。"
        rule = "每次行动后都做独立回读，再把可复用的经验写回记忆。"
    reflection = (
        f"从这次「{signal}」观察里留下的规则：{rule} "
        f"（这是架构台的规则示例；正式运行中由模型参与评价与反思。）"
    )

    run = {
        "id": "run-" + uuid.uuid4().hex[:10],
        "ts": now_iso(),
        "observation": observation,
        "appraisal": {"signal": signal, "emotion": emotion, "mood": mood},
        "attention": {"goal_id": chosen["id"], "goal_title": chosen["title"], "score": chosen["score"], "weights": weights},
        "decision": decision,
        "action": {"name": "world.write", "target": "world://local/note", "authorized": True, "receipt": receipt},
        "readback": readback,
        "outcome_note": outcome_note,
        "status": status,
        "reflection": {"text": reflection, "rule": rule, "writes_to": "memory/lesson (模拟)"},
    }
    with LOCK, runs_conn() as conn:
        conn.execute(
            """INSERT INTO runs(id,ts,observation_id,text,kind,signal,emotion,goal_id,goal_title,score,decision,action,receipt,readback,status,reflection,rule)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                run["id"], run["ts"], observation["id"], text.strip(), kind, signal, emotion,
                chosen["id"], chosen["title"], chosen["score"], decision,
                json.dumps(run["action"], ensure_ascii=False), receipt, readback, status,
                reflection, rule,
            ),
        )
    return run


def get_state() -> dict:
    seed_observations()
    observations = STORE.recall_observations(subject=SUBJECT, limit=50)
    with LOCK, runs_conn() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM runs ORDER BY ts DESC, rowid DESC LIMIT 30").fetchall()]
    runs = []
    for r in rows:
        try:
            action = json.loads(r["action"]) if r.get("action") else {}
        except Exception:
            action = {}
        runs.append({
            "id": r["id"], "ts": r["ts"], "observation_id": r["observation_id"], "text": r["text"], "kind": r["kind"],
            "signal": r["signal"], "emotion": r["emotion"], "goal_title": r["goal_title"], "score": r["score"],
            "decision": r["decision"], "action": action, "receipt": r["receipt"], "readback": r["readback"],
            "status": r["status"], "reflection": r["reflection"], "rule": r["rule"],
        })
    counts = {"observations": len(observations), "runs": len(rows), "completed": sum(1 for r in rows if r["status"] == "completed"), "unknown": sum(1 for r in rows if r["status"] == "unknown"), "failed": sum(1 for r in rows if r["status"] == "failed")}
    return {"ok": True, "mode": "local-demo", "version": "0.6.3", "subject": SUBJECT, "observations": observations, "runs": runs, "counts": counts, "goals": GOALS, "time": now_iso()}


def reset_demo() -> None:
    with LOCK, runs_conn() as conn:
        conn.execute("DELETE FROM runs")
    seed_observations()


class Handler(SimpleHTTPRequestHandler):
    server_version = "HuijiPublicConsole/0.6.3"

    def log_message(self, fmt, *args):
        return

    def send_json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/state":
            return self.send_json(get_state())
        if path == "/api/health":
            return self.send_json({"ok": True, "mode": "local-demo", "version": "0.6.3"})
        if path in ("/", "/index.html"):
            file = STATIC / "index.html"
        else:
            file = (STATIC / path.lstrip("/")).resolve()
            if STATIC.resolve() not in file.parents:
                return self.send_error(403)
        if not file.is_file():
            return self.send_error(404)
        data = file.read_bytes()
        ctype = "text/html; charset=utf-8" if file.suffix == ".html" else ("text/css; charset=utf-8" if file.suffix == ".css" else "application/javascript; charset=utf-8")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/cycle":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                text = str(body.get("text", "")).strip()
                if not text:
                    return self.send_json({"ok": False, "error": "请先写一条观察"}, 400)
                if len(text) > 4000:
                    return self.send_json({"ok": False, "error": "内容请控制在 4000 字以内"}, 400)
                kind = body.get("kind") if body.get("kind") in ("fact", "experience", "interpretation", "skill") else "experience"
                run = build_cycle(text, kind, bool(body.get("simulate_unknown", False)))
                return self.send_json({"ok": True, "run": run, "state": get_state()})
            except Exception as exc:  # noqa: BLE001
                return self.send_json({"ok": False, "error": f"运行失败：{type(exc).__name__}"}, 500)
        if path == "/api/reset":
            reset_demo()
            return self.send_json({"ok": True, "state": get_state()})
        return self.send_json({"ok": False, "error": "not found"}, 404)


def _open_browser(url: str) -> None:
    """Best-effort browser launch for Windows/macOS/Linux."""
    try:
        if os.name == "nt":
            try:
                os.startfile(url)  # type: ignore[attr-defined]
                return
            except OSError:
                pass
        if not webbrowser.open(url):
            print(f"浏览器没有自动打开；请手动复制到浏览器：{url}", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"无法自动打开浏览器（{type(exc).__name__}: {exc}）；请手动打开：{url}", flush=True)


def main() -> None:
    port = int(os.environ.get("HUIJI_PUBLIC_UI_PORT", "8788"))
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    seed_observations()
    get_state()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as exc:
        print(f"无法监听 127.0.0.1:{port}（{exc}）。", flush=True)
        print(f"可能端口被占用；请换一个端口：pwsh -File .\\scripts\\start-ui.ps1 -Port {port + 1}", flush=True)
        raise SystemExit(1)
    url = f"http://127.0.0.1:{port}/"
    print(f"枢机架构台 · 本地可运行 UI: {url}", flush=True)
    print("请保持本窗口打开；按 Ctrl+C 停止。数据只保存在本机 .local/public-console/", flush=True)
    if os.environ.get("HUIJI_NO_BROWSER") != "1":
        threading.Timer(0.6, _open_browser, args=(url,)).start()
        print("浏览器若未自动弹出，请手动复制上面的地址打开。", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
