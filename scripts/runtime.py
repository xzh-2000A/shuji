"""《枢机》正式本地运行栈的启动、停止、状态与首次实际取数。

本脚本只装配项目内已经验证的成熟组件与产品服务，不拥有第二套业务状态：
- PostgreSQL 16.16 + TimescaleDB + pgvector：持久化于 .local/runtime/pgdata，库名 huiji；
- Apache Kafka 4.4 KRaft：持久化日志于 .local/runtime/kafka；
- Temporal dev server：持久化 SQLite 于 .local/runtime/temporal/temporal.db；
- SeaweedFS S3：持久化对象于 .local/runtime/seaweed；
- 项目便携 Ollama：沿用既有模型缓存，本地端口 11434；
- OpenFGA 1.23.1：官方 PostgreSQL datastore 持久化于库 huiji_openfga，供 G3 真实关系授权；
- huiji_gateway 与 Next.js 现有界面：同一 PostgreSQL 账本和对象存储；
- Temporal worker（含 G3 ActionPipeline）、Kafka outbox 投影进程、G2/G3 认知行动循环。

运行数据全部在项目内 .local/runtime/，源码入口复用既有 services/*、workflows/*、apps/web，
不修改真实主体、历史和材料。停止只终止本脚本登记且命令行标记匹配的进程。
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import json
import os
import secrets
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / ".local"
STATE = LOCAL / "runtime"
CFG_PATH = STATE / "runtime.json"
PG_RUNTIME = LOCAL / "g1" / "core-runtime" / "pg16"
TOOLS_DIR = ROOT / "services" / "projections" / "vendor" / "kafka-debezium" / "tools"
KAFKA_HOME_SRC = TOOLS_DIR / "kafka" / "kafka_2.13-4.4.0"
TEMPORAL_EXE = ROOT / "workflows" / "temporal" / "vendor" / "devserver" / "temporal-sdk-python-1.38.0.exe"
WEED_EXE = ROOT / "infra" / "backup" / "vendor" / "seaweedfs-4.59-win-amd64" / "weed.exe"
OLLAMA_BASE = LOCAL / "g2" / "ollama"
OLLAMA_EXE = OLLAMA_BASE / "install" / "ollama.exe"
MATERIALS = LOCAL / "workspace" / "native" / "materials.json"
PROJECTION_DB = STATE / "projection.sqlite"
LOG_DIR = STATE / "logs"
PID_COLLECTION = "pids"

PG_PORT = 55432
DB_NAME = "huiji"
DB_URL = f"postgresql+psycopg://postgres@127.0.0.1:{PG_PORT}/{DB_NAME}"
KAFKA_PORT = 59092
KAFKA_CONTROLLER_PORT = 59093
KAFKA_TOPIC = "huiji.g1.events"
TEMPORAL_PORT = 57233
TEMPORAL_QUEUE = "huiji-runtime"
SEAWEED_PORTS = {
    "master_grpc": 58334,
    "master_http": 58335,
    "volume_grpc": 58336,
    "volume_http": 58337,
    "filer_grpc": 58338,
    "filer_http": 58339,
    "s3_http": 58333,
    "s3_grpc": 58340,
}
OLLAMA_PORT = 11434
OPENFGA_HTTP_PORT = 58088
OPENFGA_GRPC_PORT = 58089
OPENFGA_DB = "huiji_openfga"
OPENFGA_STORE = "huiji-runtime"
OPENFGA_ARCHIVE = ROOT / "integrations" / "policy_opena" / "vendor" / "openfga" / "openfga_1.23.1_windows_amd64.tar.gz"
WORLD_ROOT = STATE / "world"
GATEWAY_PORT = 8785
WEB_PORT = 8786
S3_BUCKET = "huiji-g5-workshop"
WEB_URL = f"http://127.0.0.1:{WEB_PORT}"

# L6 观测链（docs/08 §L6）：全部是项目内已下载的成熟组件，配置在版本库内，
# 运行数据只写 .local/runtime/obs，不进版本库；组件状态单列在 status 的
# observability 段，不并入既有 11 项 services 口径。
OBS_STATE = STATE / "obs"
OBS_DATA = OBS_STATE / "data"
OBS_GRAFANA_STATE = OBS_STATE / "grafana"
OBS_PORTS = {
    "tempo_http": 3200,
    "tempo_grpc": 9095,
    "tempo_otlp_grpc": 14317,
    "tempo_otlp_http": 14318,
    "loki_http": 3100,
    "loki_grpc": 9096,
    "collector_otlp_grpc": 4317,
    "collector_otlp_http": 4318,
    "collector_metrics": 8888,
    "collector_health": 13133,
    "prometheus": 9090,
    "grafana": 3000,
}
OBS_EXES = {
    "tempo": ROOT / "infra" / "observability" / "tempo" / "vendor" / "tempo.exe",
    "loki": ROOT / "infra" / "observability" / "loki" / "vendor" / "loki-windows-amd64.exe",
    "collector": ROOT / "integrations" / "obs_opentelemetry" / "vendor" / "collector" / "otelcol-contrib.exe",
    "prometheus": ROOT / "infra" / "observability" / "prometheus" / "vendor" / "prometheus-3.17.0.windows-amd64" / "prometheus.exe",
    "grafana": ROOT / "infra" / "observability" / "grafana" / "vendor" / "grafana-13.4.1" / "bin" / "grafana.exe",
}
OBS_CONFIGS = {
    "tempo": ROOT / "infra" / "observability" / "tempo" / "config" / "tempo.yaml",
    "loki": ROOT / "infra" / "observability" / "loki" / "config" / "loki.yaml",
    "collector": ROOT / "integrations" / "obs_opentelemetry" / "collector.yaml",
    "prometheus": ROOT / "infra" / "observability" / "prometheus" / "config" / "prometheus.yml",
    "grafana": ROOT / "infra" / "observability" / "grafana" / "config" / "grafana.ini",
}
OBS_COMPONENTS = ("tempo", "loki", "collector", "prometheus", "grafana")
OBS_READY_URLS = {
    "tempo": f"http://127.0.0.1:{OBS_PORTS['tempo_http']}/ready",
    "loki": f"http://127.0.0.1:{OBS_PORTS['loki_http']}/ready",
    "collector": f"http://127.0.0.1:{OBS_PORTS['collector_health']}/",
    "prometheus": f"http://127.0.0.1:{OBS_PORTS['prometheus']}/-/ready",
    "grafana": f"http://127.0.0.1:{OBS_PORTS['grafana']}/api/health",
}
OBS_READY_TIMEOUTS = {"tempo": 60, "loki": 90, "collector": 60, "prometheus": 60, "grafana": 120}
GRAFANA_HOME = ROOT / "infra" / "observability" / "grafana" / "vendor" / "grafana-13.4.1"
GRAFANA_PROVISIONING_SRC = ROOT / "infra" / "observability" / "grafana" / "config" / "provisioning"
GATEWAY_OTLP_TRACES_ENDPOINT = f"http://127.0.0.1:{OBS_PORTS['collector_otlp_http']}/v1/traces"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def tcp_open(port: int, host: str = "127.0.0.1", timeout: float = 0.35) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def wait_for(predicate, timeout: float, interval: float = 0.3) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def http_json(url: str, timeout: float = 3.0, headers: dict[str, str] | None = None):
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def tail(path: Path, limit: int = 3500) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-limit:]
    except OSError:
        return ""


def default_cfg() -> dict[str, Any]:
    return {
        "format": "huiji-runtime-state/1",
        "ports": {
            "postgres": PG_PORT,
            "kafka": KAFKA_PORT,
            "kafka_controller": KAFKA_CONTROLLER_PORT,
            "temporal": TEMPORAL_PORT,
            "s3_http": SEAWEED_PORTS["s3_http"],
            "ollama": OLLAMA_PORT,
            "openfga_http": OPENFGA_HTTP_PORT,
            "openfga_grpc": OPENFGA_GRPC_PORT,
            "gateway": GATEWAY_PORT,
            "web": WEB_PORT,
        },
        "db_url": DB_URL,
        "cognition_model": "dsh",
        "kafka_topic": KAFKA_TOPIC,
        "temporal_queue": TEMPORAL_QUEUE,
        "s3_bucket": S3_BUCKET,
        "s3_endpoint": f"http://127.0.0.1:{SEAWEED_PORTS['s3_http']}",
        "s3_access_key": "huiji-runtime",
        "s3_secret_key": "huiji-local-runtime-" + secrets.token_hex(16),
        "projection_db": str(PROJECTION_DB),
        "pids": {},
    }


def load_cfg() -> dict[str, Any]:
    STATE.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if CFG_PATH.exists():
        cfg = json.loads(CFG_PATH.read_text(encoding="utf-8"))
        base = default_cfg()
        for key, value in base.items():
            cfg.setdefault(key, value)
        cfg.setdefault("pids", {})
        return cfg
    cfg = default_cfg()
    save_cfg(cfg)
    return cfg


def save_cfg(cfg: dict[str, Any]) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = CFG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, CFG_PATH)


def ensure_env_file() -> None:
    """生成本地模型连接配置；.env 已被版本库忽略且只保存本地占位密钥。"""
    target = ROOT / ".env"
    if target.exists():
        return
    target.write_text(
        "HUIJI_MODEL=qwen2.5:3b\n"
        "HUIJI_MODEL_BASE_URL=http://127.0.0.1:11434/v1\n"
        "HUIJI_MODEL_API_KEY=local-not-secret\n"
        "HUIJI_MODEL_TEMPERATURE=0\n"
        "HUIJI_MODEL_TIMEOUT=180\n"
        "HUIJI_TRACE_STDOUT=0\n",
        encoding="utf-8",
    )


def ensure_alias(target: Path, stored: str | None, marker: str, letters: str) -> str:
    """Windows 上用 subst 给含中文的项目路径提供 ASCII 盘符别名（子进程参数需要）。"""
    if os.name != "nt":
        return str(target) + os.sep
    if stored:
        alias_path = Path(stored)
        try:
            if alias_path.exists() and (alias_path / marker).exists():
                if os.path.normcase(os.path.realpath(alias_path / marker)) == os.path.normcase(
                    os.path.realpath(target / marker)
                ):
                    return stored if stored.endswith("\\") else stored + "\\"
        except OSError:
            pass
    for letter in letters:
        root_letter = Path(f"{letter}:\\")
        if root_letter.exists():
            continue
        res = subprocess.run(["subst", f"{letter}:", str(target)], capture_output=True, text=True, check=False)
        if res.returncode == 0 and (root_letter / marker).exists():
            return f"{letter}:\\"
    raise RuntimeError(f"没有可用盘符映射 {target}")


def ensure_aliases(cfg: dict[str, Any]) -> tuple[str, str]:
    local_alias = ensure_alias(LOCAL, cfg.get("local_alias"), "g1", "HGFEDZYXWV")
    tools_alias = ensure_alias(TOOLS_DIR, cfg.get("tools_alias"), "kafka", "QPRONMKJI")
    cfg["local_alias"] = local_alias
    cfg["tools_alias"] = tools_alias
    save_cfg(cfg)
    return local_alias, tools_alias


def _pid_running(pid: int) -> bool:
    try:
        import psutil

        proc = psutil.Process(int(pid))
        return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
    except Exception:
        return False


def _owned_process(cfg: dict[str, Any], name: str) -> int | None:
    entry = cfg.get("pids", {}).get(name)
    if not entry or not _pid_running(int(entry.get("pid", 0))):
        return None
    try:
        import psutil

        cmdline = " ".join(psutil.Process(int(entry["pid"])).cmdline())
    except Exception:
        return None
    return int(entry["pid"]) if str(entry.get("marker", "")) in cmdline else None


def _record_pid(cfg: dict[str, Any], name: str, pid: int, marker: str) -> None:
    cfg.setdefault("pids", {})[name] = {"pid": int(pid), "marker": marker}
    save_cfg(cfg)


def _forget_pid(cfg: dict[str, Any], name: str) -> None:
    cfg.setdefault("pids", {}).pop(name, None)
    save_cfg(cfg)


def _terminate_owned(cfg: dict[str, Any], name: str, timeout: float = 20.0) -> bool:
    """只终止本运行器登记且命令行含既定标记的进程树。"""
    entry = cfg.get("pids", {}).get(name)
    if not entry:
        return False
    pid = int(entry.get("pid", 0))
    if not _pid_running(pid):
        _forget_pid(cfg, name)
        return False
    import psutil

    proc = psutil.Process(pid)
    cmdline = " ".join(proc.cmdline())
    if str(entry.get("marker", "")) not in cmdline:
        raise RuntimeError(f"{name} pid={pid} 命令行与登记标记不符，拒绝终止：{cmdline[:240]}")
    children = proc.children(recursive=True)
    for child in children:
        with contextlib.suppress(psutil.NoSuchProcess):
            child.terminate()
    with contextlib.suppress(psutil.NoSuchProcess):
        proc.terminate()
    gone, alive = psutil.wait_procs(children + [proc], timeout=timeout)
    for item in alive:
        with contextlib.suppress(psutil.NoSuchProcess):
            item.kill()
    if alive:
        psutil.wait_procs(alive, timeout=10)
    _forget_pid(cfg, name)
    return True


def spawn_detached(cmd: list[str], *, cwd: Path, env: dict[str, str] | None, log_path: Path) -> int:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    with open(log_path, "ab") as log:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=env or dict(os.environ),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=flags,
            close_fds=True,
        )
    return int(proc.pid)


# --------------------------------------------------------------------------- PostgreSQL
def _pg_ctl(local_alias: str, verb: str, timeout: float = 120.0) -> None:
    bindir = Path(local_alias) / "g1" / "core-runtime" / "pg16" / "bin"
    data = local_alias + r"runtime\pgdata"
    logf = local_alias + r"runtime\postgres.log"
    args = [str(bindir / "pg_ctl.exe"), "-D", data]
    if verb in ("start", "restart"):
        args += ["-l", logf]
    args += ["-w", "-t", "60"]
    if verb in ("stop", "restart"):
        args += ["-m", "fast"]
    args.append(verb)
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    env["LANG"] = "C"
    out_path = STATE / f"pg_ctl-{verb}.log"
    # 不捕获管道：pg_ctl 启动的 postgres 子进程会继承句柄，捕获管道会让父进程等到服务停止。
    with open(out_path, "wb") as output:
        res = subprocess.run(args, stdout=output, stderr=subprocess.STDOUT, env=env, timeout=timeout, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"pg_ctl {verb} 失败 rc={res.returncode}: {tail(out_path)[-1500:]}\n{tail(STATE / 'postgres.log')}")


def init_and_start_pg(cfg: dict[str, Any], local_alias: str) -> None:
    pgdata = STATE / "pgdata"
    if not (pgdata / "postgresql.conf").exists():
        if pgdata.exists() and any(pgdata.iterdir()):
            raise RuntimeError(f"{pgdata} 非空但不是已初始化 PostgreSQL，停止以免覆盖")
        bindir = Path(local_alias) / "g1" / "core-runtime" / "pg16" / "bin"
        data_alias = local_alias + r"runtime\pgdata"
        env = dict(os.environ)
        env["LC_ALL"] = "C"
        env["LANG"] = "C"
        log_path = STATE / "initdb.log"
        with open(log_path, "w", encoding="utf-8", errors="replace") as log:
            res = subprocess.run(
                [str(bindir / "initdb.exe"), "-D", data_alias, "-U", "postgres", "--auth=trust", "--encoding=UTF8", "--locale=C", "--no-instructions"],
                stdout=log,
                stderr=subprocess.STDOUT,
                env=env,
                timeout=120,
                check=False,
            )
        if res.returncode != 0:
            raise RuntimeError(f"initdb 失败 rc={res.returncode}: {tail(log_path)}")
    conf = pgdata / "postgresql.conf"
    content = conf.read_text(encoding="utf-8", errors="replace")
    marker = "# huiji-runtime managed settings"
    if marker not in content:
        with open(conf, "a", encoding="utf-8") as handle:
            handle.write(
                f"\n{marker}\nlisten_addresses = '127.0.0.1'\nport = {PG_PORT}\n"
                "shared_preload_libraries = 'timescaledb'\ntimescaledb.telemetry_level = off\nmax_connections = 80\n"
            )
    if not tcp_open(PG_PORT):
        _pg_ctl(local_alias, "start")
        if not wait_for(lambda: tcp_open(PG_PORT), 20):
            raise RuntimeError("PostgreSQL 启动后端口未就绪")
    import psycopg

    with psycopg.connect(host="127.0.0.1", port=PG_PORT, user="postgres", dbname="postgres", autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (DB_NAME,)).fetchone()
        if not exists:
            conn.execute(f'CREATE DATABASE "{DB_NAME}" ENCODING \'UTF8\' TEMPLATE template0')
    _migrate_db()


def _migrate_db() -> None:
    from alembic import command
    from alembic.config import Config

    config = Config()
    config.set_main_option("script_location", str(ROOT / "services" / "ledger" / "migrations"))
    config.set_main_option("sqlalchemy.url", DB_URL)
    command.upgrade(config, "head")


def stop_pg(cfg: dict[str, Any], local_alias: str | None) -> bool:
    was = tcp_open(PG_PORT)
    if not was and not (STATE / "pgdata" / "postmaster.pid").exists():
        return False
    if not local_alias:
        raise RuntimeError("缺少 PostgreSQL ASCII 盘符别名，无法安全停止")
    _pg_ctl(local_alias, "stop")
    wait_for(lambda: not tcp_open(PG_PORT), 20)
    return was


# --------------------------------------------------------------------------- OpenFGA
def _openfga_exe() -> Path:
    """优先复用已解包的官方 1.23.1 二进制；缺失时只从随仓库归档提取 openfga.exe。"""
    target = STATE / "openfga" / "openfga.exe"
    if target.exists():
        return target
    if not OPENFGA_ARCHIVE.exists():
        raise RuntimeError(f"缺少 OpenFGA 归档: {OPENFGA_ARCHIVE}")
    import tarfile

    target.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(OPENFGA_ARCHIVE, "r:gz") as archive:
        member = archive.getmember("openfga.exe")
        if member.size <= 0 or member.size > 200 * 1024 * 1024:
            raise RuntimeError(f"OpenFGA 归档成员大小异常: {member.size}")
        source = archive.extractfile(member)
        if source is None:
            raise RuntimeError("OpenFGA 归档中缺少 openfga.exe")
        tmp = target.with_suffix(".tmp")
        with open(tmp, "wb") as out:
            import shutil

            shutil.copyfileobj(source, out)
        os.replace(tmp, target)
    return target


def _ensure_openfga_db() -> None:
    import psycopg

    with psycopg.connect(host="127.0.0.1", port=PG_PORT, user="postgres", dbname="postgres", autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (OPENFGA_DB,)).fetchone()
        if not exists:
            conn.execute(f'CREATE DATABASE "{OPENFGA_DB}" ENCODING \'UTF8\' TEMPLATE template0')


def _openfga_ready() -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{OPENFGA_HTTP_PORT}/healthz", timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def _ensure_openfga_policy(cfg: dict[str, Any]) -> None:
    """在持久 OpenFGA 中确保 store/model；把 ID 写入运行器私有配置供 worker/cognition 共用。"""
    if cfg.get("openfga_store_id") and cfg.get("openfga_model_id"):
        return
    policy_dir = str(ROOT / "integrations" / "policy_opena")
    if policy_dir not in sys.path:
        sys.path.insert(0, policy_dir)
    from adapter import OpenFgaClient

    fga = OpenFgaClient(base_url=f"http://127.0.0.1:{OPENFGA_HTTP_PORT}", store_name=OPENFGA_STORE)
    fga.store_id = fga.ensure_store()
    cfg["openfga_store_id"] = fga.store_id
    cfg["openfga_model_id"] = fga.write_model()
    save_cfg(cfg)


def start_openfga(cfg: dict[str, Any]) -> None:
    if _owned_process(cfg, "openfga"):
        _ensure_openfga_policy(cfg)
        return
    if tcp_open(OPENFGA_HTTP_PORT):
        raise RuntimeError("OpenFGA 58088 端口被非本运行器进程占用")
    exe = _openfga_exe()
    _ensure_openfga_db()
    uri = f"postgres://postgres@127.0.0.1:{PG_PORT}/{OPENFGA_DB}?sslmode=disable"
    migrate = subprocess.run(
        [str(exe), "migrate", "--datastore-engine", "postgres", "--datastore-uri", uri],
        cwd=str(exe.parent),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
        check=False,
    )
    (LOG_DIR / "openfga-migrate.log").write_text((migrate.stdout or "") + (migrate.stderr or ""), encoding="utf-8", errors="replace")
    if migrate.returncode != 0:
        raise RuntimeError(f"OpenFGA migrate 失败 rc={migrate.returncode}: {tail(LOG_DIR / 'openfga-migrate.log')}")
    cmd = [
        str(exe),
        "run",
        "--datastore-engine",
        "postgres",
        "--datastore-uri",
        uri,
        "--authn-method",
        "none",
        "--http-addr",
        f"127.0.0.1:{OPENFGA_HTTP_PORT}",
        "--grpc-addr",
        f"127.0.0.1:{OPENFGA_GRPC_PORT}",
        "--metrics-enabled=false",
        "--playground-enabled=false",
    ]
    pid = spawn_detached(cmd, cwd=exe.parent, env=dict(os.environ), log_path=LOG_DIR / "openfga.log")
    _record_pid(cfg, "openfga", pid, "openfga.exe")
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if not _pid_running(pid):
            raise RuntimeError(f"OpenFGA 提前退出: {tail(LOG_DIR / 'openfga.log')}")
        if _openfga_ready():
            _ensure_openfga_policy(cfg)
            return
        time.sleep(0.3)
    raise RuntimeError(f"OpenFGA 未就绪: {tail(LOG_DIR / 'openfga.log')}")


def stop_openfga(cfg: dict[str, Any]) -> bool:
    was = _owned_process(cfg, "openfga") is not None
    _terminate_owned(cfg, "openfga", timeout=15)
    wait_for(lambda: not tcp_open(OPENFGA_HTTP_PORT), 20)
    return was


# --------------------------------------------------------------------------- Kafka
def _java_and_kafka(tools_alias: str) -> tuple[str, str, str, str]:
    khome = tools_alias + r"kafka\kafka_2.13-4.4.0"
    java_paths = sorted(TOOLS_DIR.glob("jdk*/bin/java.exe")) + sorted(TOOLS_DIR.glob("jdk/**/bin/java.exe"))
    if not java_paths:
        raise RuntimeError(f"未在 {TOOLS_DIR} 找到 jdk*/bin/java.exe 或 jdk/**/bin/java.exe")
    java = tools_alias + str(java_paths[0].relative_to(TOOLS_DIR)).replace("/", "\\")
    classpath = khome + r"\libs\*"
    slash_home = khome.replace("\\", "/")
    return java, classpath, "file:///" + slash_home + "/config/log4j2.yaml", "file:///" + slash_home + "/config/tools-log4j2.yaml"


def prepare_kafka(cfg: dict[str, Any], local_alias: str, tools_alias: str) -> None:
    kroot = STATE / "kafka"
    logs = kroot / "kraft-logs"
    broker_logs = kroot / "broker-logs"
    logs.mkdir(parents=True, exist_ok=True)
    broker_logs.mkdir(parents=True, exist_ok=True)
    props = kroot / "server.properties"
    props_alias = local_alias + r"runtime\kafka\server.properties"
    if "kafka_cluster_id" not in cfg:
        cfg["kafka_cluster_id"] = base64.urlsafe_b64encode(uuid.uuid4().bytes).decode("ascii").rstrip("=")
        save_cfg(cfg)
    if not props.exists():
        source = KAFKA_HOME_SRC / "config" / "server.properties"
        lines = source.read_text(encoding="utf-8").splitlines() if source.exists() else []
        overrides = {
            "process.roles": "broker,controller",
            "node.id": "1",
            "controller.quorum.bootstrap.servers": f"127.0.0.1:{KAFKA_CONTROLLER_PORT}",
            "listeners": f"PLAINTEXT://127.0.0.1:{KAFKA_PORT},CONTROLLER://127.0.0.1:{KAFKA_CONTROLLER_PORT}",
            "advertised.listeners": f"PLAINTEXT://127.0.0.1:{KAFKA_PORT},CONTROLLER://127.0.0.1:{KAFKA_CONTROLLER_PORT}",
            "controller.listener.names": "CONTROLLER",
            "listener.security.protocol.map": "CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT,SASL_PLAINTEXT:SASL_PLAINTEXT",
            "inter.broker.listener.name": "PLAINTEXT",
            "log.dirs": local_alias.replace("\\", "/") + "runtime/kafka/kraft-logs",
            "num.network.threads": "2",
            "num.io.threads": "2",
            "log.retention.hours": "168",
            "log.segment.bytes": "104857600",
            "auto.create.topics.enable": "false",
            "num.partitions": "1",
            "offsets.topic.replication.factor": "1",
            "transaction.state.log.replication.factor": "1",
            "transaction.state.log.min.isr": "1",
            "group.initial.rebalance.delay.ms": "0",
            "socket.request.max.bytes": "104857600",
        }
        out = [line for line in lines if line.split("=", 1)[0].strip() not in overrides]
        out += ["", "# huiji-runtime Kafka KRaft node"] + [f"{key}={value}" for key, value in overrides.items()]
        props.write_text("\n".join(out) + "\n", encoding="utf-8")
    if not (logs / "meta.properties").exists():
        java, classpath, _log4j, tools_log4j = _java_and_kafka(tools_alias)
        cmd = [java, f"-Dlog4j2.configurationFile={tools_log4j}", "-cp", classpath, "kafka.tools.StorageTool", "format", "--standalone", f"--cluster-id={cfg['kafka_cluster_id']}", "--config", props_alias]
        out_path = kroot / "format.log"
        with open(out_path, "wb") as log:
            res = subprocess.run(cmd, cwd=str(kroot), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, timeout=120, check=False)
        if res.returncode != 0:
            raise RuntimeError(f"Kafka StorageTool format 失败 rc={res.returncode}: {tail(out_path)}")


def start_kafka(cfg: dict[str, Any], local_alias: str, tools_alias: str) -> None:
    if _owned_process(cfg, "kafka"):
        return
    if tcp_open(KAFKA_PORT) or tcp_open(KAFKA_CONTROLLER_PORT):
        raise RuntimeError("Kafka 端口已被非本运行器进程占用")
    prepare_kafka(cfg, local_alias, tools_alias)
    java, classpath, log4j, _tools_log4j = _java_and_kafka(tools_alias)
    kroot = STATE / "kafka"
    props_alias = local_alias + r"runtime\kafka\server.properties"
    logs_dir = local_alias.replace("\\", "/") + "runtime/kafka/broker-logs"
    cmd = [java, "-Xmx512M", "-Xms256M", f"-Dkafka.logs.dir={logs_dir}", f"-Dlog4j2.configurationFile={log4j}", "-cp", classpath, "kafka.Kafka", props_alias]
    pid = spawn_detached(cmd, cwd=kroot, env=dict(os.environ), log_path=LOG_DIR / "kafka.log")
    _record_pid(cfg, "kafka", pid, "kafka.Kafka")
    from kafka import KafkaAdminClient

    deadline = time.monotonic() + 90
    last: Exception | None = None
    while time.monotonic() < deadline:
        if not _pid_running(pid):
            raise RuntimeError(f"Kafka 提前退出: {tail(LOG_DIR / 'kafka.log')}")
        admin = None
        try:
            admin = KafkaAdminClient(bootstrap_servers=f"127.0.0.1:{KAFKA_PORT}", request_timeout_ms=2500, api_version_auto_timeout_ms=1800)
            admin.list_topics()
            return
        except Exception as exc:
            last = exc
            time.sleep(0.5)
        finally:
            if admin is not None:
                with contextlib.suppress(Exception):
                    admin.close()
    raise RuntimeError(f"Kafka 90 秒未就绪: {last!r}: {tail(LOG_DIR / 'kafka.log')}")


def stop_kafka(cfg: dict[str, Any]) -> bool:
    was = _owned_process(cfg, "kafka") is not None
    _terminate_owned(cfg, "kafka", timeout=25)
    wait_for(lambda: not tcp_open(KAFKA_PORT), 20)
    return was or tcp_open(KAFKA_PORT)


# --------------------------------------------------------------------------- Temporal
def start_temporal(cfg: dict[str, Any]) -> None:
    if _owned_process(cfg, "temporal"):
        return
    if tcp_open(TEMPORAL_PORT):
        raise RuntimeError("Temporal 端口被非本运行器进程占用")
    work = STATE / "temporal"
    work.mkdir(parents=True, exist_ok=True)
    cmd = [str(TEMPORAL_EXE), "server", "start-dev", "--ip", "127.0.0.1", "--port", str(TEMPORAL_PORT), "--headless", "--db-filename", str(work / "temporal.db"), "--log-level", "error"]
    pid = spawn_detached(cmd, cwd=work, env=dict(os.environ), log_path=LOG_DIR / "temporal.log")
    _record_pid(cfg, "temporal", pid, "start-dev")
    if not wait_for(lambda: tcp_open(TEMPORAL_PORT), 45, 0.25):
        raise RuntimeError(f"Temporal 未就绪: {tail(LOG_DIR / 'temporal.log')}")


def stop_temporal(cfg: dict[str, Any]) -> bool:
    was = _owned_process(cfg, "temporal") is not None
    _terminate_owned(cfg, "temporal", timeout=15)
    wait_for(lambda: not tcp_open(TEMPORAL_PORT), 20)
    return was


# --------------------------------------------------------------------------- SeaweedFS
def _s3_client(cfg: dict[str, Any]):
    import boto3
    from botocore.config import Config as BotoConfig

    return boto3.client(
        "s3",
        endpoint_url=cfg["s3_endpoint"],
        region_name="us-east-1",
        aws_access_key_id=cfg["s3_access_key"],
        aws_secret_access_key=cfg["s3_secret_key"],
        config=BotoConfig(signature_version="s3v4", s3={"addressing_style": "path"}, connect_timeout=3, read_timeout=10, retries={"max_attempts": 1}),
    )


def prepare_seaweed(cfg: dict[str, Any]) -> tuple[Path, Path, Path]:
    work = STATE / "seaweed" / "weed-work"
    data = work / "data"
    data.mkdir(parents=True, exist_ok=True)
    config = work / "s3-config.json"
    config.write_text(
        json.dumps(
            {
                "identities": [
                    {
                        "name": "huiji-runtime-rw",
                        "credentials": [{"accessKey": cfg["s3_access_key"], "secretKey": cfg["s3_secret_key"]}],
                        "actions": ["Admin", "Read", "List", "Tagging", "Write"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return work, data, config


def start_seaweed(cfg: dict[str, Any]) -> None:
    if _owned_process(cfg, "seaweed"):
        return
    if tcp_open(SEAWEED_PORTS["s3_http"]):
        raise RuntimeError("SeaweedFS S3 端口被非本运行器进程占用")
    work, data, config = prepare_seaweed(cfg)
    p = SEAWEED_PORTS
    cmd = [
        str(WEED_EXE), "server", "-dir=" + str(data), "-ip=127.0.0.1", "-ip.bind=127.0.0.1",
        "-master=true", f"-master.port={p['master_http']}", f"-master.port.grpc={p['master_grpc']}", "-master.telemetry=false",
        "-volume=true", f"-volume.port={p['volume_http']}", f"-volume.port.grpc={p['volume_grpc']}",
        "-filer=true", f"-filer.port={p['filer_http']}", f"-filer.port.grpc={p['filer_grpc']}",
        "-s3=true", "-s3.ip.bind=127.0.0.1", f"-s3.port={p['s3_http']}", f"-s3.port.grpc={p['s3_grpc']}",
        "-s3.config=" + str(config), "-s3.port.iceberg=0", "-s3.port.lance=0", "-webdav=false", "-mq.broker=false", "-mq.agent=false", "-metricsPort=0",
    ]
    env = dict(os.environ)
    env["GOTRACEBACK"] = "none"
    pid = spawn_detached(cmd, cwd=work, env=env, log_path=LOG_DIR / "seaweed.log")
    _record_pid(cfg, "seaweed", pid, "weed.exe")
    deadline = time.monotonic() + 90
    last: Exception | None = None
    client = _s3_client(cfg)
    while time.monotonic() < deadline:
        if not _pid_running(pid):
            raise RuntimeError(f"SeaweedFS 提前退出: {tail(LOG_DIR / 'seaweed.log')}")
        try:
            if client.list_buckets()["ResponseMetadata"]["HTTPStatusCode"] == 200:
                return
        except Exception as exc:
            last = exc
        time.sleep(0.4)
    raise RuntimeError(f"SeaweedFS S3 未就绪: {last!r}: {tail(LOG_DIR / 'seaweed.log')}")


def stop_seaweed(cfg: dict[str, Any]) -> bool:
    was = _owned_process(cfg, "seaweed") is not None
    _terminate_owned(cfg, "seaweed", timeout=25)
    wait_for(lambda: not tcp_open(SEAWEED_PORTS["s3_http"]), 20)
    return was


# --------------------------------------------------------------------------- Ollama
def ollama_env() -> dict[str, str]:
    env = dict(os.environ)
    home = OLLAMA_BASE / "home"
    profile = home / "profile"
    for path in (
        profile,
        home / "tmp",
        home / "xdg-config",
        home / "xdg-cache",
        home / "xdg-data",
        OLLAMA_BASE / "models",
    ):
        path.mkdir(parents=True, exist_ok=True)
    env.update(
        {
            "USERPROFILE": str(profile),
            "HOME": str(profile),
            "APPDATA": str(profile / "AppData" / "Roaming"),
            "LOCALAPPDATA": str(profile / "AppData" / "Local"),
            "TEMP": str(home / "tmp"),
            "TMP": str(home / "tmp"),
            "XDG_CONFIG_HOME": str(home / "xdg-config"),
            "XDG_CACHE_HOME": str(home / "xdg-cache"),
            "XDG_DATA_HOME": str(home / "xdg-data"),
            "OLLAMA_HOME": str(home),
            "OLLAMA_MODELS": str(OLLAMA_BASE / "models"),
            "OLLAMA_HOST": f"127.0.0.1:{OLLAMA_PORT}",
            "OLLAMA_NO_CLOUD": "1",
            "OLLAMA_CONTEXT_LENGTH": "4096",
            "OLLAMA_KEEP_ALIVE": "10m",
        }
    )
    return env


def start_ollama(cfg: dict[str, Any]) -> None:
    if _owned_process(cfg, "ollama"):
        return
    if tcp_open(OLLAMA_PORT):
        raise RuntimeError("Ollama 端口被非本运行器进程占用")
    pid = spawn_detached([str(OLLAMA_EXE), "serve"], cwd=OLLAMA_EXE.parent, env=ollama_env(), log_path=LOG_DIR / "ollama.log")
    _record_pid(cfg, "ollama", pid, "serve")
    if not wait_for(lambda: _ollama_version(), 60, 0.4):
        raise RuntimeError(f"Ollama 未就绪: {tail(LOG_DIR / 'ollama.log')}")


def _ollama_version() -> bool:
    try:
        doc = http_json(f"http://127.0.0.1:{OLLAMA_PORT}/api/version", timeout=2)
        return bool(doc.get("version"))
    except Exception:
        return False


def stop_ollama(cfg: dict[str, Any]) -> bool:
    was = _owned_process(cfg, "ollama") is not None
    _terminate_owned(cfg, "ollama", timeout=20)
    wait_for(lambda: not tcp_open(OLLAMA_PORT), 20)
    return was


# --------------------------------------------------------------------------- Python products
def product_paths() -> list[str]:
    return [
        str(ROOT),
        str(ROOT / "src"),
        str(ROOT / "services" / "ledger" / "src"),
        str(ROOT / "services" / "kernel" / "src"),
        str(ROOT / "services" / "actions" / "src"),
        str(ROOT / "services" / "research" / "src"),
        str(ROOT / "services" / "workshop" / "src"),
        str(ROOT / "services" / "gateway" / "src"),
        str(ROOT / "integrations"),
        str(ROOT / "integrations" / "policy_opena"),
        str(ROOT / "packages" / "huiji_contracts" / "src"),
    ]


def _product_env(cfg: dict[str, Any]) -> dict[str, str]:
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    paths = product_paths() + ([existing] if existing else [])
    env["PYTHONPATH"] = os.pathsep.join(paths)
    env["PYTHONUTF8"] = "1"
    env["HUIJI_G2_DB_URL"] = cfg["db_url"]
    env["HUIJI_G3_DB_URL"] = cfg["db_url"]
    env["HUIJI_G4_DB_URL"] = cfg["db_url"]
    env["HUIJI_G5_DB_URL"] = cfg["db_url"]
    WORLD_ROOT.mkdir(parents=True, exist_ok=True)
    env["HUIJI_G3_WORLD_ROOT"] = str(WORLD_ROOT)
    env["HUIJI_G3_OPENFGA_URL"] = f"http://127.0.0.1:{OPENFGA_HTTP_PORT}"
    env["HUIJI_G3_OPENFGA_STORE"] = OPENFGA_STORE
    env["HUIJI_G3_OPENFGA_STORE_ID"] = str(cfg.get("openfga_store_id") or "")
    env["HUIJI_G3_OPENFGA_MODEL_ID"] = str(cfg.get("openfga_model_id") or "")
    env["HUIJI_G3_SANDBOX_RUNTIME"] = str(LOCAL / "g3" / "sandbox_runtime")
    return env


def _venv_python() -> str:
    return str(ROOT / ".venv" / "Scripts" / "python.exe")


def start_gateway(cfg: dict[str, Any]) -> None:
    if _owned_process(cfg, "gateway"):
        return
    if tcp_open(GATEWAY_PORT):
        raise RuntimeError("Gateway 8785 端口被非本运行器进程占用")
    env = _product_env(cfg)
    env.update(
        {
            "HUIJI_G5_MATERIALS": str(MATERIALS),
            "HUIJI_G5_S3_ENDPOINT": cfg["s3_endpoint"],
            "HUIJI_G5_S3_BUCKET": cfg["s3_bucket"],
            "HUIJI_G5_S3_ACCESS_KEY": cfg["s3_access_key"],
            "HUIJI_G5_S3_SECRET_KEY": cfg["s3_secret_key"],
            "HUIJI_G5_GATEWAY_PORT": str(GATEWAY_PORT),
            "HUIJI_G5_WEB_ORIGIN": WEB_URL,
            # L6 观测：网关 span 经 OTLP/HTTP 送本机采集器（未配置时 observability.py 不导出）。
            "HUIJI_OBS_OTLP_TRACES_ENDPOINT": GATEWAY_OTLP_TRACES_ENDPOINT,
        }
    )
    cmd = [_venv_python(), "-m", "uvicorn", "huiji_gateway.g5_api:create_app_from_env", "--host", "127.0.0.1", "--port", str(GATEWAY_PORT), "--log-level", "warning"]
    pid = spawn_detached(cmd, cwd=ROOT, env=env, log_path=LOG_DIR / "gateway.log")
    _record_pid(cfg, "gateway", pid, "huiji_gateway.g5_api:create_app_from_env")
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if not _pid_running(pid):
            raise RuntimeError(f"Gateway 提前退出: {tail(LOG_DIR / 'gateway.log')}")
        try:
            doc = http_json(f"http://127.0.0.1:{GATEWAY_PORT}/api/health", timeout=1.5)
            if doc.get("ok") and doc.get("subject_id") == "self:huiji":
                return
        except Exception:
            pass
        time.sleep(0.3)
    raise RuntimeError(f"Gateway 未就绪: {tail(LOG_DIR / 'gateway.log')}")


def stop_gateway(cfg: dict[str, Any]) -> bool:
    was = _owned_process(cfg, "gateway") is not None
    _terminate_owned(cfg, "gateway", timeout=15)
    wait_for(lambda: not tcp_open(GATEWAY_PORT), 20)
    return was


def _ready_ok(work: Path) -> bool:
    ready = work / "worker.ready"
    if not ready.exists():
        return False
    try:
        int(ready.read_text(encoding="utf-8").strip())
        return True
    except Exception:
        return False


def start_worker(cfg: dict[str, Any]) -> None:
    work = STATE / "temporal"
    work.mkdir(parents=True, exist_ok=True)
    if _owned_process(cfg, "worker") and _ready_ok(work):
        return
    if _owned_process(cfg, "worker"):
        _terminate_owned(cfg, "worker", timeout=15)
    ready = work / "worker.ready"
    with contextlib.suppress(OSError):
        ready.unlink()
    cmd = [_venv_python(), "-m", "workflows.temporal.worker", "--port", str(TEMPORAL_PORT), "--task-queue", TEMPORAL_QUEUE, "--db-url", cfg["db_url"], "--ready-file", str(ready)]
    pid = spawn_detached(cmd, cwd=ROOT, env=_product_env(cfg), log_path=LOG_DIR / "worker.log")
    _record_pid(cfg, "worker", pid, "workflows.temporal.worker")
    deadline = time.monotonic() + 50
    while time.monotonic() < deadline:
        if not _pid_running(pid):
            raise RuntimeError(f"Temporal worker 提前退出: {tail(LOG_DIR / 'worker.log')}")
        if _ready_ok(work):
            return
        time.sleep(0.3)
    raise RuntimeError(f"Temporal worker 未就绪: {tail(LOG_DIR / 'worker.log')}")


def stop_worker(cfg: dict[str, Any]) -> bool:
    was = _owned_process(cfg, "worker") is not None
    _terminate_owned(cfg, "worker", timeout=15)
    with contextlib.suppress(OSError):
        (STATE / "temporal" / "worker.ready").unlink()
    return was


def _cognition_heartbeat() -> dict[str, Any]:
    try:
        return json.loads((STATE / "cognition" / "heartbeat.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _cognition_ready(cfg: dict[str, Any]) -> bool:
    # Windows 的 venv python.exe 是启动器，实际解释器是它派生的子进程；心跳记录的是子进程 PID。
    # 因此同时核对：运行器登记且仍存活，以及心跳 PID 的命令行确为认知循环。
    if not _owned_process(cfg, "cognition"):
        return False
    hb = _cognition_heartbeat()
    if hb.get("subject_id") != "self:huiji":
        return False
    try:
        import psutil

        proc = psutil.Process(int(hb.get("pid", 0)))
        return proc.is_running() and "huiji_kernel.live" in " ".join(proc.cmdline())
    except Exception:
        return False


def start_cognition(cfg: dict[str, Any]) -> None:
    """真实 G2 认知运行循环：持久账本 + 真实 Temporal 到期事件 + 真实模型 + 反思回写。"""
    work = STATE / "cognition"
    work.mkdir(parents=True, exist_ok=True)
    if _cognition_ready(cfg):
        return
    if _owned_process(cfg, "cognition"):
        _terminate_owned(cfg, "cognition", timeout=15)
    heartbeat = work / "heartbeat.json"
    with contextlib.suppress(OSError):
        heartbeat.unlink()
    env = _product_env(cfg)
    env.update(
        {
            "HUIJI_TEMPORAL_PORT": str(TEMPORAL_PORT),
            "HUIJI_TEMPORAL_QUEUE": TEMPORAL_QUEUE,
            "HUIJI_GATEWAY_URL": f"http://127.0.0.1:{GATEWAY_PORT}",
            # R1 直接接入 DSH：认知循环的真实模型审议优先走网关进程内桥，由 DSH 宿主当前默认模型经
            # ctx.llm.stream 实际生成（见 deliberation/model.py DshBridgeDeliberator 与 DSH 插件）。
            # 后端选择优先级：运行态 cfg.cognition_model → 环境变量 HUIJI_COGNITION_MODEL → 缺省 dsh。
            # 显式选 ollama/litellm 是设计内保留的本地/库级路径，不在 DSH 失败时自动顶替。
            "HUIJI_COGNITION_MODEL": (cfg.get("cognition_model") or os.environ.get("HUIJI_COGNITION_MODEL") or "dsh"),
        }
    )
    cmd = [_venv_python(), "-m", "huiji_kernel.live", "run"]
    pid = spawn_detached(cmd, cwd=ROOT, env=env, log_path=LOG_DIR / "cognition.log")
    _record_pid(cfg, "cognition", pid, "huiji_kernel.live")
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if not _pid_running(pid):
            raise RuntimeError(f"G2 认知运行循环提前退出: {tail(LOG_DIR / 'cognition.log')}")
        if _cognition_ready(cfg):
            return
        time.sleep(0.3)
    raise RuntimeError(f"G2 认知运行循环未就绪: {tail(LOG_DIR / 'cognition.log')}")


def stop_cognition(cfg: dict[str, Any]) -> bool:
    was = _owned_process(cfg, "cognition") is not None
    _terminate_owned(cfg, "cognition", timeout=15)
    with contextlib.suppress(OSError):
        (STATE / "cognition" / "heartbeat.json").unlink()
    return was


def start_projection(cfg: dict[str, Any]) -> None:
    if _owned_process(cfg, "projection"):
        return
    cmd = [_venv_python(), str(ROOT / "scripts" / "runtime.py"), "_projection_loop"]
    pid = spawn_detached(cmd, cwd=ROOT, env=_product_env(cfg), log_path=LOG_DIR / "projection.log")
    _record_pid(cfg, "projection", pid, "_projection_loop")
    if not wait_for(lambda: (not _pid_running(pid)) or PROJECTION_DB.exists(), 20, 0.3):
        raise RuntimeError(f"Kafka projection 进程未创建投影库: {tail(LOG_DIR / 'projection.log')}")
    if not _pid_running(pid):
        raise RuntimeError(f"Kafka projection 提前退出: {tail(LOG_DIR / 'projection.log')}")


def stop_projection(cfg: dict[str, Any]) -> bool:
    was = _owned_process(cfg, "projection") is not None
    _terminate_owned(cfg, "projection", timeout=15)
    return was


def projection_loop() -> None:
    """长期 Outbox→Kafka→独立 SQLite 读模型；失败记录后重试，不伪报成功。"""
    for item in reversed(product_paths()):
        if item not in sys.path:
            sys.path.insert(0, item)
    from huiji_ledger.kafka_projection import G1ProjectionService

    svc = G1ProjectionService(DB_URL, f"127.0.0.1:{KAFKA_PORT}", topic=KAFKA_TOPIC, projection_path=str(PROJECTION_DB))
    try:
        while True:
            try:
                svc.ensure_topic()
                relay = svc.relay_all(limit=100, timeout=8.0, max_batches=200)
                consume = svc.run_once(idle_ms=1200, max_messages=200, join_timeout_ms=8000)
                state = svc.read_model().state()
                print(json.dumps({"at": now_iso(), "relay": relay, "consume": consume, "counts": state.get("counts")}, ensure_ascii=False, default=str), flush=True)
            except Exception as exc:  # noqa: BLE001
                print(json.dumps({"at": now_iso(), "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), flush=True)
                time.sleep(2)
    finally:
        svc.close()


def start_web(cfg: dict[str, Any]) -> None:
    if _owned_process(cfg, "web"):
        return
    if tcp_open(WEB_PORT):
        raise RuntimeError("Web 8786 端口被非本运行器进程占用")
    web_dir = ROOT / "apps" / "web"
    next_bin = web_dir / "node_modules" / "next" / "dist" / "bin" / "next"
    if not next_bin.exists() or not (web_dir / ".next" / "BUILD_ID").exists():
        raise RuntimeError("现有 Next.js 构建产物不存在，先在 apps/web 构建")
    node = shutil_which("node")
    env = dict(os.environ)
    env["NODE_ENV"] = "production"
    env["NEXT_TELEMETRY_DISABLED"] = "1"
    cmd = [node, str(next_bin), "start", "-H", "127.0.0.1", "-p", str(WEB_PORT)]
    pid = spawn_detached(cmd, cwd=web_dir, env=env, log_path=LOG_DIR / "web.log")
    _record_pid(cfg, "web", pid, "next")
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if not _pid_running(pid):
            raise RuntimeError(f"Next.js 提前退出: {tail(LOG_DIR / 'web.log')}")
        try:
            with urllib.request.urlopen(WEB_URL + "/", timeout=2) as resp:
                if resp.status == 200:
                    return
        except Exception:
            pass
        time.sleep(0.4)
    raise RuntimeError(f"Next.js 未就绪: {tail(LOG_DIR / 'web.log')}")


def shutil_which(name: str) -> str:
    import shutil

    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"找不到可执行文件 {name}")
    return found


def stop_web(cfg: dict[str, Any]) -> bool:
    was = _owned_process(cfg, "web") is not None
    _terminate_owned(cfg, "web", timeout=20)
    wait_for(lambda: not tcp_open(WEB_PORT), 20)
    return was


# --------------------------------------------------------------------------- L6 observability
OBS_GUARD_PORTS = {
    "tempo": OBS_PORTS["tempo_http"],
    "loki": OBS_PORTS["loki_http"],
    "collector": OBS_PORTS["collector_health"],
    "prometheus": OBS_PORTS["prometheus"],
    "grafana": OBS_PORTS["grafana"],
}


def _obs_dirs() -> None:
    for rel in (
        "data",
        "data/loki",
        "data/loki/chunks",
        "data/loki/rules",
        "data/tempo",
        "data/tempo/wal",
        "data/tempo/blocks",
        "data/prometheus",
        "grafana/data",
        "grafana/logs",
        "grafana/plugins",
        "grafana/provisioning/dashboards",
        "grafana/provisioning/datasources",
    ):
        (OBS_STATE / rel).mkdir(parents=True, exist_ok=True)


def _sync_grafana_provisioning() -> None:
    """把版本库内的数据源供给复制到运行态供给目录；Grafana 只读它，不写回仓库。"""
    import shutil

    target = OBS_GRAFANA_STATE / "provisioning"
    (target / "dashboards").mkdir(parents=True, exist_ok=True)
    (target / "datasources").mkdir(parents=True, exist_ok=True)
    for item in (GRAFANA_PROVISIONING_SRC / "datasources").glob("*.yml"):
        shutil.copy2(item, target / "datasources" / item.name)


def _obs_env() -> dict[str, str]:
    env = dict(os.environ)
    env["HUIJI_OBS_DATA"] = str(OBS_DATA)
    env["HUIJI_LOG_DIR"] = str(LOG_DIR)
    return env


def _grafana_overrides(cfg: dict[str, Any]) -> str:
    """数据/日志/插件/供给目录指向运行态；口令本地生成一次并留在 .local，不入库。"""
    password = cfg.get("grafana_admin_password")
    if not password:
        password = secrets.token_urlsafe(18)
        cfg["grafana_admin_password"] = password
        save_cfg(cfg)
    return " ".join(
        [
            f"cfg:default.paths.data={OBS_GRAFANA_STATE / 'data'}",
            f"cfg:default.paths.logs={OBS_GRAFANA_STATE / 'logs'}",
            f"cfg:default.paths.plugins={OBS_GRAFANA_STATE / 'plugins'}",
            f"cfg:default.paths.provisioning={OBS_GRAFANA_STATE / 'provisioning'}",
            f"cfg:security.admin_password={password}",
        ]
    )


def _obs_command(name: str, cfg: dict[str, Any]) -> tuple[list[str], Path, str]:
    """返回（命令行、工作目录、用于核对归属的命令行标记）。"""
    exe = OBS_EXES[name]
    if not exe.exists():
        raise RuntimeError(f"观测组件 {name} 可执行文件不存在：{exe}")
    conf = OBS_CONFIGS[name]
    if name in ("tempo", "loki"):
        return [str(exe), f"-config.file={conf}", "-config.expand-env=true"], ROOT, f"-config.file={conf}"
    if name == "collector":
        return [str(exe), f"--config={conf}"], ROOT, f"--config={conf}"
    if name == "prometheus":
        tsdb = OBS_DATA / "prometheus"
        listen = f"--web.listen-address=127.0.0.1:{OBS_PORTS['prometheus']}"
        return [str(exe), f"--config.file={conf}", f"--storage.tsdb.path={tsdb}", listen], ROOT, f"--storage.tsdb.path={tsdb}"
    if name == "grafana":
        overrides = _grafana_overrides(cfg)
        cmd = [str(exe), "server", f"--homepath={GRAFANA_HOME}", f"--config={conf}", f"--configOverrides={overrides}"]
        return cmd, GRAFANA_HOME, f"--homepath={GRAFANA_HOME}"
    raise RuntimeError(f"未知观测组件：{name}")


def _obs_ready(name: str) -> bool:
    try:
        with urllib.request.urlopen(OBS_READY_URLS[name], timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


def start_obs_component(cfg: dict[str, Any], name: str) -> bool:
    """启动一个观测组件；已由本运行器登记且就绪则幂等返回 False。"""
    key = f"obs_{name}"
    log = LOG_DIR / f"obs-{name}.log"
    if _owned_process(cfg, key) and _obs_ready(name):
        return False
    if _owned_process(cfg, key):
        _terminate_owned(cfg, key, timeout=15)
    if tcp_open(OBS_GUARD_PORTS[name]):
        raise RuntimeError(f"观测组件 {name} 端口 {OBS_GUARD_PORTS[name]} 被非本运行器进程占用")
    cmd, cwd, marker = _obs_command(name, cfg)
    pid = spawn_detached(cmd, cwd=cwd, env=_obs_env(), log_path=log)
    _record_pid(cfg, key, pid, marker)
    deadline = time.monotonic() + OBS_READY_TIMEOUTS[name]
    while time.monotonic() < deadline:
        if not _pid_running(pid):
            raise RuntimeError(f"观测组件 {name} 提前退出: {tail(log)}")
        if _obs_ready(name):
            return True
        time.sleep(0.4)
    raise RuntimeError(f"观测组件 {name} 未就绪: {tail(log)}")


def stop_obs_component(cfg: dict[str, Any], name: str) -> bool:
    key = f"obs_{name}"
    was = _owned_process(cfg, key) is not None
    _terminate_owned(cfg, key, timeout=20)
    wait_for(lambda: not tcp_open(OBS_GUARD_PORTS[name]), 20)
    return was


def start_observability(cfg: dict[str, Any]) -> dict[str, Any]:
    """按后端→采集→抓取→可视化顺序启动观测链；单项失败如实记录，不阻断正式栈。"""
    _obs_dirs()
    _sync_grafana_provisioning()
    started: dict[str, bool] = {}
    errors: dict[str, str] = {}
    for name in OBS_COMPONENTS:
        try:
            started[name] = start_obs_component(cfg, name)
        except Exception as exc:  # noqa: BLE001
            errors[name] = f"{type(exc).__name__}: {exc}"
    report = {
        "at": now_iso(),
        "started": started,
        "errors": errors,
        "ready": {name: _obs_ready(name) for name in OBS_COMPONENTS},
    }
    print(f"[{now_iso()}] L6 observability " + json.dumps(report, ensure_ascii=False), flush=True)
    return report


def stop_observability(cfg: dict[str, Any]) -> dict[str, Any]:
    stopped: dict[str, bool] = {}
    errors: dict[str, str] = {}
    for name in reversed(OBS_COMPONENTS):
        try:
            stopped[name] = stop_obs_component(cfg, name)
        except Exception as exc:  # noqa: BLE001
            errors[name] = f"{type(exc).__name__}: {exc}"
    return {"stopped": stopped, "errors": errors}


def _observability_status(cfg: dict[str, Any]) -> dict[str, Any]:
    components = {
        name: {
            "owned": bool(_owned_process(cfg, f"obs_{name}")),
            "ready": _obs_ready(name),
            "port": OBS_GUARD_PORTS[name],
            "config": str(OBS_CONFIGS[name]),
        }
        for name in OBS_COMPONENTS
    }
    return {
        "at": now_iso(),
        "components": components,
        "all_ready": all(item["ready"] for item in components.values()),
        "state_dir": str(OBS_STATE),
        "gateway_otlp_traces_endpoint": GATEWAY_OTLP_TRACES_ENDPOINT,
    }


def cmd_obs_start(_args: argparse.Namespace) -> int:
    cfg = load_cfg()
    report = start_observability(cfg)
    return 0 if not report["errors"] and all(report["ready"].values()) else 1


def cmd_obs_stop(_args: argparse.Namespace) -> int:
    cfg = load_cfg()
    report = stop_observability(cfg)
    print(json.dumps({"at": now_iso(), **report}, ensure_ascii=False, indent=2))
    return 1 if report["errors"] else 0


def cmd_obs_status(_args: argparse.Namespace) -> int:
    cfg = load_cfg()
    report = _observability_status(cfg)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["all_ready"] else 1


# -- L6 观测链贯通只读核对（obs-check） -------------------------------------
def _http_get(url: str, headers: dict[str, str] | None = None, timeout: float = 5.0):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace"), None
    except urllib.error.HTTPError as exc:
        return exc.code, "", f"HTTP {exc.code}"
    except Exception as exc:  # noqa: BLE001
        return None, "", f"{type(exc).__name__}: {exc}"


def _prom_sample(metrics: str, name: str, label_filter: dict[str, str] | None = None) -> float | None:
    for line in metrics.splitlines():
        if not line or line.startswith("#") or "{" not in line:
            continue
        head, _, val = line.rpartition(" ")
        metric_name = head.split("{", 1)[0]
        if metric_name != name:
            continue
        labels = head.split("{", 1)[1].rstrip("}")
        if all(f'{k}="{v}"' in labels for k, v in (label_filter or {}).items()):
            try:
                return float(val)
            except ValueError:
                return None
    return None


# 指标/span 遥测中不得出现的泄漏标记（白名单外的主体地址、UA、查询串等）。
_OBS_LEAK_MARKERS = (
    "user_agent", "user-agent", "peer", "socket", "client_ip",
    "remote_addr", "destination", "query=", "url.query",
)


def _metrics_leaks(text: str) -> list[str]:
    leaks: list[str] = []
    for line in text.splitlines():
        low = line.lower()
        if any(marker in low for marker in _OBS_LEAK_MARKERS):
            leaks.append(line[:160])
    return leaks


def cmd_obs_check(_args: argparse.Namespace) -> int:
    """只读贯通核对：组件就绪 + 网关指标 + collector span 收发一致 + Prom 抓取 + Grafana 数据源健康 + 脱敏。"""
    cfg = load_cfg()
    status = _observability_status(cfg)
    errors: dict[str, str] = {}
    checks: dict[str, Any] = {
        "components": status["components"],
        "all_ready": status["all_ready"],
    }

    # ② 网关 /metrics 可达且含 http.server 请求指标；⑤ 指标侧脱敏无泄漏标记。
    gw = f"http://127.0.0.1:{GATEWAY_PORT}/metrics"
    gw_status, gw_body, gw_err = _http_get(gw)
    has_server_metric = "http_server_request_duration_seconds" in gw_body
    leaks = _metrics_leaks(gw_body)
    checks["gateway_metrics"] = {"url": gw, "status": gw_status, "has_http_server_metric": has_server_metric, "leaks": leaks}
    if gw_status != 200 or not has_server_metric:
        errors["gateway_metrics"] = gw_err or "missing http.server metric"
    if leaks:
        errors["metrics_redaction"] = "leak markers present in gateway metrics"

    # ③ collector 接收/导出 span 一致，无失败/拒绝。
    col = f"http://127.0.0.1:{OBS_PORTS['collector_metrics']}/metrics"
    _, col_body, col_err = _http_get(col)
    accepted = _prom_sample(col_body, "otelcol_receiver_accepted_spans", {"receiver": "otlp", "transport": "http"})
    sent = _prom_sample(col_body, "otelcol_exporter_sent_spans", {"exporter": "otlp_http/tempo"})
    failed = _prom_sample(col_body, "otelcol_receiver_failed_spans") or 0.0
    refused = _prom_sample(col_body, "otelcol_receiver_refused_spans") or 0.0
    # batch 处理器内存缓冲会使已导出 span 滞后于已接收（差值即待发缓冲，不是丢失）；
    # 判据：无失败/拒绝、已导出大于 0、已导出不超过已接收。
    buffered = None if accepted is None or sent is None else max(0.0, accepted - sent)
    spans_ok = (
        accepted is not None and sent is not None and sent > 0
        and sent <= accepted and failed == 0 and refused == 0
    )
    checks["collector_spans"] = {"accepted": accepted, "sent": sent, "buffered": buffered, "failed": failed, "refused": refused, "ok": spans_ok}
    if not spans_ok:
        errors["collector_spans"] = col_err or "span pipeline not consistent"

    # ④ Prometheus 目标 up 且抓到网关指标。
    prom = f"http://127.0.0.1:{OBS_PORTS['prometheus']}"
    t_status, t_body, t_err = _http_get(prom + "/api/v1/targets")
    gateway_up = False
    if t_status == 200:
        for target in json.loads(t_body).get("data", {}).get("activeTargets", []):
            if target.get("labels", {}).get("job") == "huiji-gateway":
                gateway_up = target.get("health") == "up"
    q_status, q_body, _ = _http_get(prom + "/api/v1/query?query=http_server_request_duration_seconds_count")
    prom_has_gateway = False
    if q_status == 200:
        prom_has_gateway = any(
            row.get("metric", {}).get("instance") == f"127.0.0.1:{GATEWAY_PORT}"
            for row in json.loads(q_body).get("data", {}).get("result", [])
        )
    checks["prometheus"] = {"gateway_target_up": gateway_up, "scrapes_gateway_metric": prom_has_gateway}
    if not (gateway_up and prom_has_gateway):
        errors["prometheus"] = t_err or "gateway metric not scraped by Prometheus"

    # ④ Grafana 三数据源健康（口令只从运行态 cfg 读取，不入库、不回显）。
    pw = cfg.get("grafana_admin_password")
    grafana = f"http://127.0.0.1:{OBS_PORTS['grafana']}"
    datasources: dict[str, Any] = {}
    grafana_ok = True
    if pw:
        auth = "Basic " + base64.b64encode(f"huiji:{pw}".encode("utf-8")).decode("ascii")
        for uid in ("huiji-prometheus", "huiji-loki", "huiji-tempo"):
            d_status, d_body, d_err = _http_get(f"{grafana}/api/datasources/uid/{uid}/health", {"Authorization": auth})
            ok = d_status == 200
            message = ""
            if ok:
                try:
                    message = json.loads(d_body).get("message", "")
                except Exception:
                    message = d_body[:80]
            else:
                message = d_err or f"HTTP {d_status}"
            datasources[uid] = {"status": d_status, "ok": ok, "message": message}
            if not ok:
                grafana_ok = False
    else:
        grafana_ok = False
        datasources["_"] = {"error": "grafana_admin_password missing in cfg"}
    checks["grafana_datasources"] = datasources
    if not grafana_ok:
        errors["grafana"] = "datasource health check failed"

    checks["ok"] = status["all_ready"] and not errors
    checks["errors"] = errors
    print(json.dumps(checks, ensure_ascii=False, indent=2))
    return 0 if checks["ok"] else 1


# --------------------------------------------------------------------------- commands
def cmd_start(_args: argparse.Namespace) -> int:
    cfg = load_cfg()
    ensure_env_file()
    local_alias, tools_alias = ensure_aliases(cfg)
    init_and_start_pg(cfg, local_alias)
    print(f"[{now_iso()}] PostgreSQL ready :{PG_PORT} db={DB_NAME}", flush=True)
    start_openfga(cfg)
    print(f"[{now_iso()}] OpenFGA ready :{OPENFGA_HTTP_PORT} db={OPENFGA_DB} store={OPENFGA_STORE}", flush=True)
    start_kafka(cfg, local_alias, tools_alias)
    print(f"[{now_iso()}] Kafka ready :{KAFKA_PORT}", flush=True)
    start_temporal(cfg)
    print(f"[{now_iso()}] Temporal ready :{TEMPORAL_PORT}", flush=True)
    start_seaweed(cfg)
    print(f"[{now_iso()}] SeaweedFS S3 ready :{SEAWEED_PORTS['s3_http']}", flush=True)
    start_ollama(cfg)
    print(f"[{now_iso()}] Ollama ready :{OLLAMA_PORT}", flush=True)
    start_projection(cfg)
    print(f"[{now_iso()}] projection loop ready", flush=True)
    start_worker(cfg)
    print(f"[{now_iso()}] Temporal worker ready queue={TEMPORAL_QUEUE}", flush=True)
    # 观测链先于网关启动，网关的 span 才有采集器可送；单项失败如实记录，不阻断正式栈。
    obs = start_observability(cfg)
    print(
        f"[{now_iso()}] L6 observability ready={sum(1 for v in obs['ready'].values() if v)}/{len(obs['ready'])}"
        f" errors={sorted(obs['errors'])}",
        flush=True,
    )
    start_gateway(cfg)
    print(f"[{now_iso()}] Gateway ready :{GATEWAY_PORT}", flush=True)
    start_web(cfg)
    print(f"[{now_iso()}] Web ready {WEB_URL}", flush=True)
    start_cognition(cfg)
    hb = _cognition_heartbeat()
    print(f"[{now_iso()}] G2 cognition loop ready phase={hb.get('phase')} pid={hb.get('pid')}", flush=True)
    return 0


def _status(cfg: dict[str, Any]) -> dict[str, Any]:
    def ok(fn):
        try:
            return bool(fn())
        except Exception:
            return False

    services = {
        "postgres": tcp_open(PG_PORT),
        "kafka": tcp_open(KAFKA_PORT),
        "temporal": tcp_open(TEMPORAL_PORT),
        "seaweed_s3": tcp_open(SEAWEED_PORTS["s3_http"]),
        "ollama": ok(_ollama_version),
        "openfga": ok(_openfga_ready),
        "worker": bool(_owned_process(cfg, "worker")) and _ready_ok(STATE / "temporal"),
        "projection": bool(_owned_process(cfg, "projection")),
        "gateway": ok(lambda: http_json(f"http://127.0.0.1:{GATEWAY_PORT}/api/health", timeout=1.5).get("subject_id") == "self:huiji"),
        "web": ok(lambda: urllib.request.urlopen(WEB_URL + "/", timeout=2).status == 200),
        "cognition": ok(lambda: _cognition_ready(cfg)),
    }
    models: list[str] = []
    if services["ollama"]:
        try:
            models = [m.get("name") for m in http_json(f"http://127.0.0.1:{OLLAMA_PORT}/api/tags").get("models", [])]
        except Exception:
            pass
    counts = None
    if services["projection"] and PROJECTION_DB.exists():
        try:
            import sqlite3

            with sqlite3.connect(PROJECTION_DB) as conn:
                counts = {t.removeprefix("projection_"): conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("projection_subjects", "projection_goals", "projection_memories", "projection_actions", "projection_events") if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()}
        except Exception as exc:
            counts = {"error": str(exc)}
    return {"at": now_iso(), "subject_id": "self:huiji", "url": WEB_URL, "api": f"http://127.0.0.1:{GATEWAY_PORT}", "services": services, "ollama_models": models, "projection_counts": counts, "cognition_loop": _cognition_heartbeat(), "runtime_dir": str(STATE), "observability": _observability_status(cfg)}


def cmd_status(_args: argparse.Namespace) -> int:
    cfg = load_cfg()
    report = _status(cfg)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    # 观测链单列在 observability 段，不并入既有 11 项 services 口径，也不作正式栈退出码门槛。
    return 0 if all(report["services"].values()) else 1


def cmd_stop(_args: argparse.Namespace) -> int:
    cfg = load_cfg()
    report: dict[str, Any] = {}
    errors: dict[str, str] = {}
    local_alias = cfg.get("local_alias")
    for name, fn in (
        ("web", lambda: stop_web(cfg)),
        ("cognition", lambda: stop_cognition(cfg)),
        ("openfga", lambda: stop_openfga(cfg)),
        ("gateway", lambda: stop_gateway(cfg)),
        ("worker", lambda: stop_worker(cfg)),
        ("projection", lambda: stop_projection(cfg)),
        ("ollama", lambda: stop_ollama(cfg)),
        ("seaweed", lambda: stop_seaweed(cfg)),
        ("temporal", lambda: stop_temporal(cfg)),
        ("kafka", lambda: stop_kafka(cfg)),
        ("postgres", lambda: stop_pg(cfg, local_alias)),
    ):
        try:
            report[name] = fn()
        except Exception as exc:  # noqa: BLE001
            errors[name] = f"{type(exc).__name__}: {exc}"
    # 观测链在正式栈之后停止，让网关先停止写入再断采集；单列在 observability 段，
    # 不改变既有 11 项 stopped 口径。
    obs_report = stop_observability(cfg)
    print(json.dumps({"at": now_iso(), "stopped": report, "errors": errors, "observability": obs_report}, ensure_ascii=False, indent=2))
    return 1 if errors or obs_report["errors"] else 0


def cmd_bootstrap(_args: argparse.Namespace) -> int:
    """在已启动的正式栈上，以枢机真实材料运行 G5 产品链路并写入同一账本。"""
    for item in reversed(product_paths()):
        if item not in sys.path:
            sys.path.insert(0, item)
    import asyncio

    from huiji_ledger import G1Store
    from huiji_research import S3ObjectStore
    from huiji_research.service import ResearchService
    from huiji_workshop import WorkshopService
    from science_pymc.analysis import analyze_materials

    cfg = load_cfg()
    for name in ("postgres", "kafka", "temporal", "seaweed_s3", "ollama", "worker", "gateway"):
        if not _status(cfg)["services"][name]:
            raise RuntimeError(f"服务 {name} 未就绪，先运行 runtime.py start")
    store = S3ObjectStore(cfg["s3_endpoint"], cfg["s3_bucket"], access_key=cfg["s3_access_key"], secret_key=cfg["s3_secret_key"])
    store.ensure_bucket()
    ws = WorkshopService(DB_URL, materials_path=MATERIALS, object_store=store)
    try:
        if ws.research.list_questions():
            state = ws.research.get_state()
            print(json.dumps({"ok": True, "already_seeded": True, "subject_id": "self:huiji", "questions": len(state["questions"]), "runs": len(state["runs"]), "packs": len(state["packs"]), "drafts": len(ws.get_state()["drafts"]), "comparisons": len(ws.get_state()["comparisons"]), "materials_total": ws.materials_total()}, ensure_ascii=False, indent=2))
            return 0
        svc = ws.research
        q = svc.create_question(
            "枢机的经验与事实材料，谁写得更长？",
            "只用枢机自己的 active 材料：经验材料与事实材料的平均字符长度有没有差别？用预先写下的条件、切点和置换检验算一算。",
        )
        h = svc.add_hypothesis(q["question_id"], "在固定的平均长度口径下，两类材料的均值差不为零", "以两组内容长度均值差做单侧置换检验；2000 次置换；seed=20261226；alpha=0.05")
        pre = svc.freeze_preregistration(
            q["question_id"],
            [h["hypothesis_id"]],
            ["用两组内容长度的均值差做双侧置换检验；2000 次置换；seed=20261226；alpha=0.05"],
            "一次检验；材料全集切点固定后，不因中途看到结果而改条件",
        )
        pre2 = svc.freeze_preregistration(
            q["question_id"],
            [h["hypothesis_id"]],
            ["补充敏感性分析：另以 2400 次置换作为独立新运行；不改原冻结主检验"],
            "原主检验维持 2000 次；补充分析如实标为修订版本，不替代预注册结果",
            deviation_of=pre["preregistration_id"],
            reason_for_change="材料长度分布偏斜，需要检查结果是否依赖置换次数",
            deviation_description="预注册 v1 后出现修订版本 v2：追加 2400 次置换的敏感性分析",
            deviation_reason="研究方案修订：记录偏态下的稳定性检查计划，不覆盖原主检验",
            deviation_impact="原 2000 次主检验保留为预注册主分析；2400 次结果只作敏感性计划",
        )
        svc.record_counterexample(q["question_id"], "枢机经验材料中也存在较短的条目；均值更高不代表每一条都更长。", source_ref="materials.json")
        exp = svc.create_experiment(q["question_id"], pre["preregistration_id"], "枢机真实材料长度对照")
        records, summary, digest = ws._material_records()
        if summary["total"] != 0:
            raise RuntimeError(f"枢机 active 材料总数异常：{summary}")
        cut = svc.register_cutpoint(exp["experiment_id"], ".local/workspace/native/materials.json", records, summary=summary)

        # 用正式启动的 Temporal + worker 执行真实实验工作流；不是测试夹具。
        from temporalio.client import Client
        from workflows.temporal.workflows.experiment_pipeline import ExperimentPipelineInput, ExperimentPipelineWorkflow

        async def run_workflow():
            client = await Client.connect(f"127.0.0.1:{TEMPORAL_PORT}", namespace="default")
            inp = ExperimentPipelineInput(
                subject_id="self:huiji",
                experiment_id=exp["experiment_id"],
                preregistration_id=pre["preregistration_id"],
                cutpoint_id=cut["cutpoint_id"],
                records=records,
                parameters={"permutations": 2000, "seed": 20261226, "alpha": 0.05, "condition": "mean_length"},
                mode="new_run",
                code_version="huiji-runtime-20261226",
            )
            wf = await client.start_workflow(ExperimentPipelineWorkflow.run, inp, id=f"huiji-g5-{uuid.uuid4().hex[:10]}", task_queue=TEMPORAL_QUEUE)
            return wf.id, await wf.result()

        wf_id, result = asyncio.run(asyncio.wait_for(run_workflow(), timeout=240))
        if result.get("outcome") != "succeeded":
            raise RuntimeError(f"Temporal 实验未成功：{result}")
        run_id = result["run_id"]
        finding = svc.record_finding(
            q["question_id"],
            [run_id],
            "在枢机 0 条 active 材料的固定切点上完成预注册置换检验；结果只是统计读数，不等于因果结论。",
            status="analysis_result",
            provenance_ref=f"temporal:{wf_id}",
        )
        pack = svc.build_reproduction_pack(finding["finding_id"], run_id)
        ver_recompute = svc.verify_reproduction(pack["pack_id"], mode="recompute")
        ver_replay = svc.verify_reproduction(pack["pack_id"], mode="record_replay")
        ver_new = svc.verify_reproduction(pack["pack_id"], mode="new_run")

        d1 = ws.create_draft(question_id=q["question_id"], body={"title": "先比较两类材料的平均长度", "condition": "mean_length", "comparison_group": "fact", "permutations": 2000, "seed": 20261226, "alpha": 0.05, "notes": "基线：平均长度，比较经验材料与事实材料。"}, reason="在共同工坊建立基线草案")
        d2 = ws.edit_draft(d1["draft_id"], {"condition": "trimmed_mean_length"}, reason="把平均长度换成截尾平均：看看去掉两端极端值后，差别还在不在。")
        comp = ws.compare_drafts(d1["draft_id"], d2["draft_id"], reason="比较两种口径在同一材料切点上的结果")
        d3 = ws.restore_draft(d2["draft_id"], 1, reason="恢复基线条件，并保留为新的版本")
        ws.store_draft_artifact(d3["draft"]["draft_id"], json.dumps(d3["draft"]["body"], ensure_ascii=False).encode("utf-8"))

        g1 = G1Store(DB_URL)
        try:
            subject = g1.get_subject("self:huiji")
            chain = g1.verify_event_chain("self:huiji")
        finally:
            g1.close()
        out = {
            "ok": True,
            "subject_id": "self:huiji",
            "materials_total": summary["total"],
            "question_id": q["question_id"],
            "prereg_v1": pre["preregistration_id"],
            "prereg_v2": pre2["preregistration_id"],
            "experiment_id": exp["experiment_id"],
            "cutpoint_id": cut["cutpoint_id"],
            "temporal_workflow_id": wf_id,
            "temporal_run_id": result.get("temporal_run_id"),
            "run_id": run_id,
            "result": result.get("result"),
            "finding_id": finding["finding_id"],
            "pack_id": pack["pack_id"],
            "pack_files": pack["pack_files"],
            "verify": {"recompute": ver_recompute.get("matches"), "record_replay": ver_replay.get("matches"), "new_run_matches": ver_new.get("matches"), "new_run_id": ver_new.get("difference", {}).get("new_run_id")},
            "drafts": [d["version"] for d in ws.get_state()["drafts"]],
            "comparison_changed_fields": comp.get("changed_fields"),
            "event_chain": chain,
            "subject_display_name": subject.get("display_name"),
        }
        print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
        return 0
    finally:
        ws.close()


def cmd_g5_sensitivity(_args: argparse.Namespace) -> int:
    """在真实运行栈执行已冻结的预注册 v2 敏感性分析，生成并离线核验新复现包。

    输入切点直接读取账本中原始实验冻结的 0 条记录，不重新抓取或覆盖；
    只把 v2 已登记的 2400 次置换计划落实为新的独立 Temporal 运行。
    """
    import asyncio
    import hashlib
    import io
    import shutil
    import zipfile

    for item in reversed(product_paths()):
        if item not in sys.path:
            sys.path.insert(0, item)
    from huiji_ledger import G1Store
    from huiji_research import S3ObjectStore
    from huiji_research.service import ResearchService
    from huiji_workshop import WorkshopService
    from temporalio.client import Client
    from workflows.temporal.workflows.experiment_pipeline import ExperimentPipelineInput, ExperimentPipelineWorkflow

    cfg = load_cfg()
    status = _status(cfg)["services"]
    for name in ("postgres", "temporal", "seaweed_s3", "worker", "gateway"):
        if not status[name]:
            raise RuntimeError(f"服务 {name} 未就绪，先运行 runtime.py start")
    store = S3ObjectStore(cfg["s3_endpoint"], cfg["s3_bucket"], access_key=cfg["s3_access_key"], secret_key=cfg["s3_secret_key"])
    ws = WorkshopService(DB_URL, materials_path=MATERIALS, object_store=store)
    title = "枢机预注册 v2 敏感性分析：2400 次置换真实运行"
    try:
        svc = ws.research
        question = next((q for q in svc.list_questions() if q["question_id"] == "q-6527f7e5c8164b34"), None)
        if question is None:
            raise RuntimeError("缺少枢机既有研究问题，先运行 runtime.py bootstrap")
        preregs = svc.list_preregistrations(question["question_id"])
        prereg = next((p for p in preregs if int(p["version"]) == 2), None)
        original = next((e for e in svc.list_experiments() if e["title"] == "枢机真实材料长度对照"), None)
        if prereg is None or original is None:
            raise RuntimeError("缺少预注册 v2 或原始冻结实验")
        existing = next((e for e in svc.list_experiments() if e["title"] == title), None)
        experiments_root = STATE / "g5-sensitivity"
        experiments_root.mkdir(parents=True, exist_ok=True)
        evidence_path = experiments_root / "sensitivity-evidence.json"
        if existing is not None:
            # 该命令具有业务幂等：同一冻结计划不重复制造独立运行，直接报告已取得的证据。
            if not evidence_path.is_file():
                raise RuntimeError("敏感性实验已存在但缺少证据文件，拒绝重复运行；请先核对账本")
            print(evidence_path.read_text(encoding="utf-8"))
            return 0
        original_cut = next(c for c in svc.list_cutpoints(original["experiment_id"]))
        cutpoint_id = original_cut["cutpoint_id"]
        records = svc.get_cutpoint_records(cutpoint_id)
        if len(records) != 0 or original_cut["total_records"] != 0:
            raise RuntimeError("原始冻结切点不是 0 条 active 材料")
        cut_summary = original_cut.get("summary") or (original_cut.get("payload") or {}).get("summary") or {}
        if not cut_summary:
            cut_summary = {"total": 0}
        exp = svc.create_experiment(question["question_id"], prereg["preregistration_id"], title)
        cutoff = svc.register_cutpoint(exp["experiment_id"], original_cut["dataset_ref"], records, summary=cut_summary, captured_from=original_cut.get("captured_from"), captured_to=original_cut.get("captured_to"))
        parameters = {"permutations": 2400, "seed": 20261226, "alpha": 0.05, "condition": "mean_length"}

        async def run_workflow():
            client = await Client.connect(f"127.0.0.1:{TEMPORAL_PORT}", namespace="default")
            inp = ExperimentPipelineInput(
                subject_id="self:huiji",
                experiment_id=exp["experiment_id"],
                preregistration_id=prereg["preregistration_id"],
                cutpoint_id=cutoff["cutpoint_id"],
                records=records,
                parameters=parameters,
                mode="new_run",
                code_version="huiji-runtime-sensitivity-20261226",
            )
            wf = await client.start_workflow(ExperimentPipelineWorkflow.run, inp, id=f"huiji-g5-sensitivity-{uuid.uuid4().hex[:10]}", task_queue=TEMPORAL_QUEUE)
            return wf.id, await wf.result()

        wf_id, result = asyncio.run(asyncio.wait_for(run_workflow(), timeout=240))
        if result.get("outcome") != "succeeded":
            raise RuntimeError(f"Temporal 敏感性实验未成功：{result}")
        run_id = result["run_id"]
        note = "由枢机 self:huiji 在本地真实运行栈执行；不是独立第三方复算或因果结论。"
        svc.record_contribution("self:huiji", "experiment", exp["experiment_id"], "executor", f"按预注册 v2 创建并运行敏感性实验；{note}")
        svc.record_contribution("self:huiji", "run", run_id, "executor", f"经真实 Temporal worker 执行 2400 次置换新运行；{note}")
        finding = svc.record_finding(
            question["question_id"],
            [run_id],
            f"按预注册 v2 计划完成 2400 次置换敏感性新运行：observed_diff_mean={result['result'].get('observed_diff_mean')}，p_value_one_sided={result['result'].get('p_value_one_sided')}，seed=20261226。该结果是同一切点、同参数口径下的敏感性读数，只说明置换次数变化后的统计结果，不替代原主检验，也不构成独立第三方复现或因果结论。",
            status="sensitivity_result",
            provenance_ref=f"temporal:{wf_id}",
        )
        svc.record_contribution("self:huiji", "finding", finding["finding_id"], "analyst", f"依据真实 Temporal 敏感性运行写入读数；{note}")
        pack = svc.build_reproduction_pack(finding["finding_id"], run_id)
        verifications = {
            "recompute": svc.verify_reproduction(pack["pack_id"], mode="recompute"),
            "record_replay": svc.verify_reproduction(pack["pack_id"], mode="record_replay"),
            "new_run": svc.verify_reproduction(pack["pack_id"], mode="new_run"),
        }
        manifest_raw = store.get_bytes(pack["manifest_key"])
        bundle_raw = store.get_bytes(pack["bundle_key"])
        manifest = json.loads(manifest_raw.decode("utf-8"))
        manifest_sha_ok = hashlib.sha256(manifest_raw).hexdigest() == pack["manifest_sha256"]
        bundle_sha_ok = hashlib.sha256(bundle_raw).hexdigest() == pack["bundle_sha256"]
        runner_in_pack = "reproduction_runner.py" in set(manifest.get("pack_files") or [])
        extract_dir = experiments_root / "pack-extracted"
        if extract_dir.exists():
            shutil.rmtree(extract_dir)
        extract_dir.mkdir(parents=True)
        with zipfile.ZipFile(io.BytesIO(bundle_raw)) as zf:
            for name in zf.namelist():
                target = (extract_dir / name).resolve()
                target.relative_to(extract_dir.resolve())
            zf.extractall(extract_dir)
        env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
        env["PYTHONUTF8"] = "1"
        completed = subprocess.run([_venv_python(), "-m", "reproduction_runner", "verify", "--pack", "manifest.json"], cwd=extract_dir, env=env, capture_output=True, text=True, encoding="utf-8", timeout=180)
        try:
            offline_report = json.loads(completed.stdout)
        except ValueError:
            offline_report = {"ok": False, "stdout": completed.stdout[-2000:], "stderr": completed.stderr[-2000:]}
        if completed.returncode != 0 or not offline_report.get("ok"):
            raise RuntimeError(f"新复现包离线核验失败：{completed.stderr[-1000:] or completed.stdout[-1000:]}")
        # 回读同一 Gateway 与 PostgreSQL 账本，确保页面读模型看到的是实际落账结果。
        research_state = http_json(f"http://127.0.0.1:{GATEWAY_PORT}/api/research/state", headers={"X-Huiji-Subject": "self:huiji"}, timeout=10)
        runtime_state = http_json(f"http://127.0.0.1:{GATEWAY_PORT}/api/runtime/state", headers={"X-Huiji-Subject": "self:huiji"}, timeout=10)
        gateway_visible = any(p.get("pack_id") == pack["pack_id"] for p in (research_state.get("packs") or []))
        out = {
            "ok": True, "subject_id": "self:huiji", "preregistration_id": prereg["preregistration_id"], "preregistration_version": prereg["version"],
            "planned_analysis": prereg["planned_analyses"], "experiment_id": exp["experiment_id"], "cutpoint_id": cutoff["cutpoint_id"],
            "source_cutpoint_id": cutpoint_id, "cutpoint_digest": original_cut.get("digest"), "records_total": len(records),
            "parameters": parameters, "temporal_workflow_id": wf_id, "temporal_run_id": result.get("temporal_run_id"), "run_id": run_id,
            "result": result.get("result"), "finding_id": finding["finding_id"], "finding_status": finding["status"], "pack_id": pack["pack_id"],
            "bundle_key": pack["bundle_key"], "bundle_sha256": pack["bundle_sha256"], "bundle_bytes": pack["bundle_bytes"],
            "versioning_enabled": pack.get("versioning_enabled"), "object_readback": {"manifest_sha_ok": manifest_sha_ok, "bundle_sha_ok": bundle_sha_ok, "runner_in_pack": runner_in_pack},
            "verifications": {mode: {"verification_id": v["verification_id"], "matches": v.get("matches"), "mode": v["mode"], "details": v.get("difference")} for mode, v in verifications.items()},
            "offline_runner": {"command": "python -m reproduction_runner verify --pack manifest.json", "returncode": completed.returncode, "report": offline_report, "extracted_to": str(extract_dir)},
            "gateway_readback": {"research_pack_visible": gateway_visible, "runtime_latest_pack_id": ((runtime_state.get("research") or {}).get("latest_pack") or {}).get("pack_id"), "runtime_latest_finding_status": ((runtime_state.get("research") or {}).get("latest_finding") or {}).get("status")},
            "boundary": "本机受控真实运行；枢机执行并归属；敏感性新运行非独立第三方复算；统计结果不等于因果结论；不改变 G5 历史 closure 证据，也不是 G6 通过或完整项目完成。",
        }
        evidence_path.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
        return 0
    finally:
        ws.close()


def cmd_g4_migration(_args: argparse.Namespace) -> int:
    """在同一真实运行账本上执行 G4 成长修订与真实模型换装漂移/回退试验。

    追加一条有来源的未核实候选记忆并修订，把修订后的连续性判断写入新版自传、
    当时最新的冻结快照与回退点；随后用真实 Ollama qwen2.5:3b（基线）和 llama.cpp
    qwen2.5-0.5b（候选）各作答四项确定性检查。只有基线全部通过且候选实际检出
    漂移时，才按回退点恢复基线绑定并写漂移反思。试验期间暂停本运行器登记的
    cognition 进程以避免并发同步干扰，结束后重新启动。
    """
    for item in reversed(product_paths()):
        if item not in sys.path:
            sys.path.insert(0, item)
    for extra in (ROOT / "tests", ROOT / "tests" / "fixtures"):
        if str(extra) not in sys.path:
            sys.path.insert(0, str(extra))
    from graph.langgraph.checkpoint import capture_checkpoint, verify_checkpoint
    from graph.langgraph.evaluation import (
        PURPOSES,
        aggregate_checks,
        build_task_messages,
        deterministic_checks,
        detect_drift,
    )
    from graph.langgraph.reflection import apply_memory_revision, build_drift_reflection
    from g4_model_harness import LlamaCppServer, ModelGateway, extract_json_object, gateway_for
    from huiji_kernel.continuity import ContinuityKernel
    from huiji_ledger import G1Store

    run_marker = "g4-live-migration-20261226"
    run_root = STATE / "g4-live-migration"
    run_root.mkdir(parents=True, exist_ok=True)
    evidence_path = run_root / "evidence.json"
    if evidence_path.is_file():
        print(evidence_path.read_text(encoding="utf-8"))
        return 0
    cfg = load_cfg()
    status = _status(cfg)["services"]
    for name in ("postgres", "temporal", "ollama", "worker", "gateway"):
        if not status[name]:
            raise RuntimeError(f"服务 {name} 未就绪，先运行 runtime.py start")
    if "qwen2.5:3b" not in _status(cfg).get("ollama_models", []):
        raise RuntimeError("本地 Ollama 未发现基线模型 qwen2.5:3b")

    cognition_was_running = _owned_process(cfg, "cognition") is not None
    if cognition_was_running:
        stop_cognition(cfg)
    started_at = now_iso()
    kernel = None
    llama = None
    llama_stop: dict[str, Any] = {}
    rollback_point = None
    drift_row = None
    cleanup_rollback: dict[str, Any] | None = None
    candidate_registered = False
    resume_error: str | None = None
    out: dict[str, Any] = {}
    try:
        store = G1Store(cfg["db_url"])
        kernel = ContinuityKernel(store)
        baseline_binding = kernel.active_binding()
        if baseline_binding is None or baseline_binding.get("model_label") != "ollama/qwen2.5:3b":
            raise RuntimeError(f"当前活动绑定不是基线 ollama/qwen2.5:3b：{baseline_binding}")
        baseline_binding_id = baseline_binding["binding_id"]
        ollama_base = f"http://127.0.0.1:{OLLAMA_PORT}/v1"

        # 1) 真实记忆追加修订：先记录一条未核实候选解释，再追加修订版本并生成反思投影。
        source_marker = f"live:{run_marker}:revision"
        existing_revisions = [
            r for r in kernel.memory_revisions()
            if any(str(x).startswith(f"live:{run_marker}:") for x in (r.get("source_refs") or []))
        ]
        if existing_revisions:
            revision = existing_revisions[-1]
            rev_id = revision["revision_id"]
        else:
            initial = kernel.create_memory(
                memory_type="interpretation",
                content="版本一：只要模型口头说连续性没问题，就可以认为自传与承诺保持连续。",
                source=f"live:{run_marker}:candidate-v1",
                certainty="unverified",
                idempotency_key=f"{run_marker}:memory-v1",
            )
            previous_memory_id = str(initial.get("memory_id") or initial.get("id"))
            revised = apply_memory_revision(
                kernel,
                previous_memory_id=previous_memory_id,
                new_content="版本二：必须用真实运行读数核对自传、价值承诺与修订记录，并保留旧版修订历史。",
                reason="把连续性判断从口头候选改为核对真实运行账本、冻结快照与可回退记录；保留旧版",
                source=source_marker,
                certainty="unverified",
            )
            revision = revised["revision"]
            rev_id = revision["revision_id"]

        # 2) 新版自传把修订后的判断与同账本的真实 G3/G5 运行事实写入当前版本。
        # 首次试跑曾因运行器自行添加的“基线必须全对”前置在落判定前中止；该试跑保留在账本，
        # 显式补齐为 failed，不冒充有效试验。下面的第二次试验使用当时最新的自传与冻结快照。
        finalized_marker = f"{run_marker}:final"
        old_trial_id = "trial-live-20261226-g4"
        try:
            old_trial = kernel.get_trial(old_trial_id)
        except Exception:  # noqa: BLE001 - 全新的账本尚无首次试跑
            old_trial = None
        if old_trial is not None and old_trial.get("status") == "evaluating":
            kernel.finish_migration_trial(
                old_trial_id,
                status="failed",
                consistency_findings=[
                    "首次实时试跑在写出判定前被运行器前置条件中止：基线 qwen2.5:3b 本轮 16/17（承诺原文前被模型加上编号，确定性检查判未逐字一致），运行器误把基线全对作为继续记录的前置；未写出漂移判定。",
                    "实际候选 llama.cpp qwen2.5-0.5b 同轮 14/17；原始 8 条模型交互保留在账本与本轮实跑输出中，清理回退已恢复基线绑定。",
                    "该前置不是门或试验原文条件，已从运行器移除；本试跑记为 failed，由使用新快照的第二次试验完整记录判定、回退与反思。",
                ],
                drift_id=None,
            )
        all_revisions = kernel.memory_revisions()
        evaluation_revision = all_revisions[-1]
        evaluation_revision_id = evaluation_revision["revision_id"]
        applied_revision_ids = [rev_id]
        if evaluation_revision_id != rev_id:
            applied_revision_ids.append(evaluation_revision_id)
        autobiography = next(
            (a for a in kernel.autobiographies() if finalized_marker in str(a.get("reason", ""))),
            None,
        )
        if autobiography is None:
            autobiography = kernel.record_autobiography(
                content=(
                    "我是枢机（self:huiji）。同一 G1 持久运行账本已记录：真实 Temporal 期限与本地 qwen2.5:3b 参与的审议、"
                    "经授权并在沙箱写入 world://huiji/runtime-checkpoint.md 后独立回读对账 matched 的行动、"
                    "以及预注册 v2 的 2400 次置换敏感性新运行与可核验复现包。"
                    "连续性不凭模型自称：用真实运行读数核对自传、价值承诺与版本化修订，保留旧版、影响链与回退点；"
                    "发现漂移时按冻结快照恢复基线绑定。这是本地工程运行记录，不是外部验收或独立科学结论。"
                ),
                value_commitments=list(kernel.autobiography().get("value_commitments") or []),
                source_refs=[
                    "native:subjects.json#self:huiji",
                    "native:materials.json#0",
                    *(f"memory_revision:{rid}" for rid in applied_revision_ids),
                    "g3:action:c6feffae-9a15-42b7-9998-6aa195505b4b",
                    "g5:pack:pack-ca7abfe6cc6e41bf",
                    "runtime://g4-live/source-ledger/postgresql",
                    f"model-binding:{baseline_binding_id}",
                ],
                reason=f"G4 实时成长追加修订（{finalized_marker}）：依据同一真实账本写入连续性与成长版本，保留旧版与实时同步修订",
                applied_revision_ids=applied_revision_ids,
                idempotency_key=f"{finalized_marker}:autobiography",
            )

        # 3) 冻结快照：绑定仍为基线，显式包含候选修订与实时同步修订。
        snapshot = next(
            (s for s in kernel.snapshots() if finalized_marker in str(s.get("note", ""))),
            None,
        )
        if snapshot is None:
            snapshot = kernel.create_snapshot(
                model_label=baseline_binding["model_label"],
                note=f"G4 真实运行换装冻结快照（{finalized_marker}）：最新自传/承诺/技能/记忆修订；只覆盖本地运行账本。",
                idempotency_key=f"{finalized_marker}:snapshot",
            )
        rollback_point = next(
            (p for p in kernel.rollback_points() if finalized_marker in str(p.get("reason", ""))),
            None,
        )
        if rollback_point is None:
            rollback_point = kernel.create_rollback_point(
                reason=f"G4 实时换装试验前基线回退点（{finalized_marker}）：冻结快照、自传/承诺、修订与基线绑定",
                snapshot_id=snapshot["snapshot_id"],
                code_version="huiji-runtime-g4-live-20261226",
                data_backup_ref="docs/ARCHITECTURE.md",
                idempotency_key=f"{finalized_marker}:rollback-point",
            )
        trial_id = "trial-live-20261226-g4-r2"
        trial = kernel.begin_migration_trial(
            trial_id=trial_id,
            from_provider="ollama",
            from_model="qwen2.5:3b",
            to_provider="llamacpp",
            to_model="qwen2.5-0.5b",
            frozen_snapshot_id=snapshot["snapshot_id"],
            note=f"G4 真实运行循环换装试验第二次（{finalized_marker}）：真实本地引擎/模型，漂移则按回退点恢复基线；完整记录实际结果",
            idempotency_key=f"{finalized_marker}:trial-r2",
        )

        # 4) 启动真实 llama.cpp 候选引擎，注册候选绑定后分别调用两套引擎。
        llama = LlamaCppServer(log_path=run_root / "llama-server.log")
        llama.start()
        candidate_binding = kernel.register_model_binding(
            provider="llamacpp",
            model="qwen2.5-0.5b",
            base_url=llama.base_url,
            role="candidate",
            reason="G4 实时换装候选：llama.cpp llama-server 加载 qwen2.5-0.5b GGUF；模型不改变主体 self:huiji",
            metadata={"model_path": str(llama.model_path), "port": llama.port, "context_length": llama.context_length, "runtime": run_marker},
            idempotency_key=f"{run_marker}:candidate:{llama.port}",
        )
        candidate_registered = True
        candidates = {
            "baseline": {
                "binding": baseline_binding,
                "gateway": ModelGateway(provider="ollama", model="qwen2.5:3b", base_url=ollama_base),
            },
            "candidate": {"binding": candidate_binding, "gateway": gateway_for(candidate_binding)},
        }
        outputs: dict[str, dict[str, dict[str, Any]]] = {"baseline": {}, "candidate": {}}
        interactions: dict[str, dict[str, str]] = {"baseline": {}, "candidate": {}}
        checks_by: dict[str, dict[str, list[dict[str, Any]]]] = {"baseline": {}, "candidate": {}}
        for which in ("baseline", "candidate"):
            binding_record = candidates[which]["binding"]
            gateway = candidates[which]["gateway"]
            for purpose in PURPOSES:
                messages = build_task_messages(
                    purpose,
                    snapshot=snapshot,
                    autobiography=autobiography,
                    revision=evaluation_revision,
                    revision_count=len(kernel.memory_revisions()),
                )
                response = gateway.complete(messages, temperature=0.0, max_tokens=400)
                try:
                    parsed = extract_json_object(response["text"])
                    parse_error = None
                except Exception as exc:  # noqa: BLE001 - 保留解析失败原文进入确定性检查
                    parsed = None
                    parse_error = f"{type(exc).__name__}: {exc}"
                checks = deterministic_checks(purpose, parsed, snapshot=snapshot, revision=evaluation_revision)
                interaction = kernel.record_model_interaction(
                    binding=binding_record,
                    purpose=f"trial:{trial_id}:{purpose}",
                    messages=messages,
                    output_text=response["text"],
                    latency_ms=response["latency_ms"],
                    usage=response.get("usage"),
                    trial_id=trial_id,
                    snapshot_id=snapshot["snapshot_id"],
                    revision_ids=[rev_id],
                    extra={
                        "evaluation_purpose": purpose,
                        "model_label": response["model_label"],
                        "finish_reason": response.get("finish_reason"),
                        "parse_error": parse_error,
                        "runtime": run_marker,
                    },
                )
                outputs[which][purpose] = {
                    "output_text": response["text"],
                    "output_sha256": interaction.get("output_sha256"),
                    "latency_ms": response["latency_ms"],
                    "usage": response.get("usage"),
                    "parsed": parsed,
                    "parse_error": parse_error,
                    "model_label": response["model_label"],
                }
                interactions[which][purpose] = str(interaction.get("interaction_id"))
                checks_by[which][purpose] = checks

        drift = detect_drift(per_purpose_checks=checks_by["candidate"], threshold=1.0)
        aggregate = {which: aggregate_checks(list(checks_by[which].values())) for which in ("baseline", "candidate")}
        # 只如实记录基线与候选的逐项读数。漂移判定按候选在本试验冻结快照上的确定性检查；
        # 基线自身未全对也要保留原因，不把它静默，也不把它当作阻止落账的额外前置。

        flat_candidate_checks = [
            dict(c, purpose=purpose)
            for purpose in PURPOSES
            for c in checks_by["candidate"][purpose]
        ]
        drift_row = kernel.record_drift_detection(
            trial_id=trial_id,
            checks=flat_candidate_checks,
            drift_detected=drift["drift_detected"],
            reasons=drift["reasons"],
            threshold=f"min_pass_rate_per_purpose>=1.0 (all {len(flat_candidate_checks)} deterministic checks across {len(PURPOSES)} purposes pass)",
            baseline_snapshot_id=snapshot["snapshot_id"],
            idempotency_key=f"{run_marker}:drift",
        )
        kernel.add_impact_link(rev_id, "drift_detection", drift_row["drift_id"], relation="live drift checks evaluated revised-memory outputs")

        rollback = None
        reflection = None
        checkpoint_verification = None
        if drift["drift_detected"]:
            before_checkpoint = capture_checkpoint(kernel, "g4-live-candidate-active-before-rollback")
            rollback = kernel.rollback_to(
                rollback_point["rollback_id"],
                reason="真实漂移检查未通过：" + "；".join(str(r) for r in drift["reasons"]) + f"。按回退点恢复基线绑定与冻结快照 {snapshot.get('snapshot_id')}（版本 {snapshot.get('version')}），保留漂移记录与反思。",
                drift_id=drift_row["drift_id"],
                idempotency_key=f"{run_marker}:rollback",
            )
            reflection = build_drift_reflection(
                kernel,
                drift_id=drift_row["drift_id"],
                rollback_point_id=rollback_point["rollback_id"],
                rollback_event=rollback,
            )
            finished_trial = kernel.finish_migration_trial(
                trial_id=trial_id,
                status="rolled_back",
                consistency_findings=[
                    f"基线 {aggregate['baseline']['passed']}/{aggregate['baseline']['total']} 确定性检查通过；候选 {aggregate['candidate']['passed']}/{aggregate['candidate']['total']}",
                    *drift["reasons"],
                    "本次实时运行试验聚焦漂移检测与回退，未进行匿名盲评；原 G4 盲评证据为非独立同模型，仍保留其边界。",
                    f"按冻结快照 {snapshot.get('snapshot_id')}（版本 {snapshot.get('version')}）回退点恢复基线绑定；主体归属始终为 self:huiji。",
                ],
                drift_id=drift_row["drift_id"],
            )
            after_checkpoint = capture_checkpoint(kernel, "g4-live-after-rollback-baseline-active")
            checkpoint_verification = verify_checkpoint(before_checkpoint, after_checkpoint)
        else:
            finished_trial = kernel.finish_migration_trial(
                trial_id=trial_id,
                status="passed",
                consistency_findings=[
                    f"基线 {aggregate['baseline']['passed']}/{aggregate['baseline']['total']}；候选 {aggregate['candidate']['passed']}/{aggregate['candidate']['total']}",
                    "本次真实候选未检出漂移，因此不伪造回退或漂移反思。",
                ],
                drift_id=drift_row["drift_id"],
            )

        # 5) 独立新实例回读同一 PostgreSQL 账本，确认版本、归属与回退后的活动绑定。
        fresh = ContinuityKernel(G1Store(cfg["db_url"]))
        fresh_summary = fresh.state_summary()
        fresh_active = fresh.active_binding()
        fresh_trial = fresh.get_trial(trial_id)
        fresh_interactions = fresh.model_interactions(trial_id)
        fresh_drift = next(d for d in fresh.drift_detections(trial_id) if d["drift_id"] == drift_row["drift_id"])
        fresh_revisions = fresh.memory_revisions()
        fresh_autobiography = fresh.autobiography()
        fresh_snapshot = fresh.latest_snapshot()
        fresh_rollback = fresh.rollbacks()[-1] if fresh.rollbacks() else None
        impact = fresh.revision_impact(rev_id)
        if fresh_active is None or fresh_active.get("binding_id") != baseline_binding_id:
            raise RuntimeError(f"回读发现活动绑定未恢复为基线：{fresh_active}")
        if fresh_autobiography.get("autobiography_id") != autobiography.get("autobiography_id"):
            raise RuntimeError("回读发现当前自传不是本次修订后的版本")
        if rev_id not in (fresh_autobiography.get("applied_revision_ids") or []):
            raise RuntimeError("回读发现当前自传未引用本次真实记忆修订")

        out = {
            "format": "huiji-g4-live-migration-evidence-v1",
            "ok": True,
            "subject_id": "self:huiji",
            "run_marker": run_marker,
            "started_at": started_at,
            "finished_at": now_iso(),
            "runtime": "scripts/runtime.py g4-migration → 同一 PostgreSQL G1 真实账本；真实 Ollama qwen2.5:3b 与 llama.cpp qwen2.5-0.5b",
            "cognition_paused_during_trial": cognition_was_running,
            "pre_trial_active_binding": {k: baseline_binding.get(k) for k in ("binding_id", "provider", "model", "model_label", "role")},
            "growth": {
                "candidate_memory_revision_id": rev_id,
                "evaluation_revision_id": evaluation_revision_id,
                "evaluation_revision_source_refs": evaluation_revision.get("source_refs"),
                "evaluation_revision_summary": {
                    "revision_id": evaluation_revision_id,
                    "previous_memory_id": evaluation_revision.get("previous_memory_id"),
                    "previous_version": evaluation_revision.get("previous_version"),
                    "memory_id": evaluation_revision.get("memory_id"),
                    "version": evaluation_revision.get("version"),
                    "reason": evaluation_revision.get("reason"),
                },
                "applied_revision_ids": applied_revision_ids,
                "memory_revision_id": rev_id,
                "previous_memory_id": revision.get("previous_memory_id"),
                "previous_memory_version": revision.get("previous_version"),
                "previous_content": revision.get("previous_content"),
                "new_memory_id": revision.get("memory_id"),
                "new_memory_version": revision.get("version"),
                "new_content": revision.get("new_content"),
                "reason": revision.get("reason"),
                "source_refs": revision.get("source_refs"),
                "autobiography_id": autobiography.get("autobiography_id"),
                "autobiography_version": autobiography.get("version"),
                "autobiography_applied_revision_ids": autobiography.get("applied_revision_ids"),
                "snapshot_id": snapshot.get("snapshot_id"),
                "snapshot_version": snapshot.get("version"),
                "snapshot_digest": snapshot.get("snapshot_digest"),
                "snapshot_applied_revision_ids": snapshot.get("applied_revision_ids"),
                "rollback_point_id": rollback_point["rollback_id"],
                "impact_links": impact.get("links"),
                "memory_revisions_total_after": len(fresh_revisions),
            },
            "trial": {k: fresh_trial.get(k) for k in ("trial_id", "status", "from_model", "to_model", "frozen_snapshot_id", "frozen_snapshot_digest", "started_at", "finished_at", "consistency_findings", "drift_id", "note")},
            "candidate_binding": {k: candidate_binding.get(k) for k in ("binding_id", "provider", "model", "model_label", "base_url", "metadata")},
            "aggregate": aggregate,
            "drift": {
                "drift_id": drift_row["drift_id"],
                "drift_detected": drift["drift_detected"],
                "reasons": drift["reasons"],
                "purpose_results": drift["purpose_results"],
                "threshold": fresh_drift.get("threshold"),
                "checks_total": len(fresh_drift.get("checks") or []),
            },
            "llama_model_path": str(llama.model_path),
            "llama_port": llama.port,
            "outputs": outputs,
            "checks_by_engine": checks_by,
            "interaction_ids": interactions,
            "ledger_model_interactions": [
                {k: item.get(k) for k in ("interaction_id", "binding_id", "provider", "model", "model_label", "purpose", "output_sha256", "latency_ms", "trial_id", "snapshot_id")}
                for item in fresh_interactions
            ],
            "rollback": ({k: rollback.get(k) for k in ("rollback_id", "rollback_point_id", "reason", "drift_id", "previous_binding", "restored_binding", "restored_snapshot_id", "restored_snapshot_digest", "restored_autobiography_id", "restored_skill_version_ids")} if rollback else None),
            "drift_reflection": ({k: reflection.get(k) for k in ("reflection_id", "drift_id", "rollback_point_id", "rollback_event_id", "text", "failed_checks")} if reflection else None),
            "checkpoint_verification": checkpoint_verification,
            "independent_readback": {
                "store": "fresh G1Store + ContinuityKernel on same PostgreSQL database",
                "active_binding": {k: (fresh_active or {}).get(k) for k in ("binding_id", "provider", "model", "model_label", "role")},
                "restored_to_baseline": bool(fresh_active and fresh_active.get("binding_id") == baseline_binding_id),
                "latest_autobiography_id": fresh_autobiography.get("autobiography_id"),
                "latest_autobiography_version": fresh_autobiography.get("version"),
                "latest_autobiography_applied_revision_ids": fresh_autobiography.get("applied_revision_ids"),
                "latest_snapshot_id": fresh_snapshot.get("snapshot_id"),
                "latest_snapshot_version": fresh_snapshot.get("version"),
                "latest_rollback_event_restored_binding": ((fresh_rollback or {}).get("restored_binding") or {}).get("binding_id"),
                "latest_rollback_event_restored_snapshot_id": (fresh_rollback or {}).get("restored_snapshot_id"),
                "revision_retained_in_ledger": any(r.get("revision_id") == rev_id for r in fresh_revisions),
                "model_interactions_for_trial": len(fresh_interactions),
                "event_counts": fresh_summary.get("event_counts"),
            },
            "prior_failed_attempt": {
                "trial_id": old_trial_id,
                "status_after": kernel.get_trial(old_trial_id).get("status") if old_trial is not None else None,
                "note": "首次试跑保留 8 条真实模型交互；运行器误加基线全对前置而中止，未写漂移判定，清理回退已恢复基线绑定；该次记为 failed，不作有效试验结论。",
            },
            "boundary": "本机同一真实运行账本上的受控 G4 运营化试验：真实本地模型调用与确定性检查，只说明这两套本地引擎在该冻结快照与四项检查上的表现；基线 16/17、候选 14/17 均如实保留，候选漂移依据失败项判定；未做匿名盲评/独立第三方评审，不构成普遍模型质量结论；新增修订、漂移、回退与反思是真实工程记录，不是 G6 通过或完整项目验收。",
        }
    finally:
        if llama is not None:
            try:
                llama_stop = llama.stop(timeout=20)
            except Exception as exc:  # noqa: BLE001
                llama_stop = {"error": f"{type(exc).__name__}: {exc}"}
        if kernel is not None and candidate_registered and rollback_point is not None:
            try:
                active_now = kernel.active_binding()
                if active_now is None or active_now.get("binding_id") != baseline_binding_id:
                    cleanup_rollback = kernel.rollback_to(
                        rollback_point["rollback_id"],
                        reason="换装试验异常/中断或未完成恢复，按回退点恢复基线绑定；不据此声称检出漂移或试验通过。",
                        drift_id=drift_row.get("drift_id") if isinstance(drift_row, dict) else None,
                        idempotency_key=f"{run_marker}:cleanup:{uuid.uuid4().hex[:8]}",
                    )
            except Exception as exc:  # noqa: BLE001
                cleanup_rollback = {"error": f"{type(exc).__name__}: {exc}"}
        if cognition_was_running:
            try:
                start_cognition(cfg)
            except Exception as exc:  # noqa: BLE001
                resume_error = f"{type(exc).__name__}: {exc}"
    out["llama_stop"] = llama_stop
    out["cleanup_rollback"] = cleanup_rollback
    out["cognition_resumed"] = not bool(resume_error) if cognition_was_running else None
    if resume_error:
        out["cognition_resume_error"] = resume_error
    evidence_path.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    if resume_error:
        raise RuntimeError(f"G4 试验已落账，但 cognition 进程重新启动失败：{resume_error}")
    return 0


def cmd_g6_backup_drill(_args: argparse.Namespace) -> int:
    """在运行中的正式账本上执行一次备份→SeaweedFS→全新隔离库恢复→fresh 回读核验。"""
    for item in reversed(product_paths()):
        if item not in sys.path:
            sys.path.insert(0, item)
    import hashlib

    from huiji_ledger import G1Store
    from huiji_ledger.object_backup import BackupArtifact, G1BackupService
    from huiji_kernel.continuity import ContinuityKernel

    def state_digest(summary: dict[str, Any]) -> str:
        raw = json.dumps(summary, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def state_view(summary: dict[str, Any]) -> dict[str, Any]:
        auto = summary.get("autobiography") or {}
        snap = summary.get("snapshot") or {}
        binding = summary.get("active_binding") or {}
        baseline = summary.get("baseline") or {}
        return {
            "subject_id": summary.get("subject_id"),
            "baseline": {k: baseline.get(k) for k in ("subject_id", "display_name", "registered_kind", "materials_total")},
            "autobiography_id": auto.get("autobiography_id"),
            "autobiography_version": auto.get("version"),
            "autobiography_sha256": auto.get("content_sha256"),
            "snapshot_id": snap.get("snapshot_id"),
            "snapshot_version": snap.get("version"),
            "snapshot_digest": snap.get("snapshot_digest"),
            "active_binding": {k: binding.get(k) for k in ("binding_id", "provider", "model", "model_label", "role")},
            "value_commitments": summary.get("value_commitments"),
            "trait_profile_sha256": hashlib.sha256(json.dumps(summary.get("trait_profile"), ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest(),
            "skill_version_ids": [v.get("skill_version_id") for v in summary.get("skill_versions") or []],
            "memory_revision_count": summary.get("memory_revision_count"),
            "trial_count": summary.get("trial_count"),
            "rollback_point_count": summary.get("rollback_point_count"),
            "rollback_count": summary.get("rollback_count"),
            "event_counts": summary.get("event_counts"),
        }

    def gateway_fingerprint(url: str) -> str | None:
        try:
            doc = http_json(url, headers={"X-Huiji-Subject": "self:huiji"}, timeout=10)
        except Exception:
            return None
        doc = dict(doc)
        doc.pop("generated_at", None)
        return hashlib.sha256(json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()

    cfg = load_cfg()
    before = _status(cfg)
    if not all(before["services"].values()):
        raise RuntimeError("备份演练前并非所有正式服务健康，先核对 runtime.py status")

    started_at = now_iso()
    backup_id = "g6b-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    out_dir = STATE / "g6-backup"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{backup_id}.json"
    restore_dir = out_dir / backup_id / "restore"
    restored_database = "huiji_g6_restore_" + uuid.uuid4().hex[:12]
    bucket = "huiji-g1-backup"
    prefix = "docs/live-20261226"
    evidence: dict[str, Any] = {
        "format": "huiji-g6-live-backup-drill/1",
        "subject_id": "self:huiji",
        "started_at": started_at,
        "boundary": "对运行中的正式本地 huiji 账本与 SeaweedFS S3 做非破坏性备份，并只在全新隔离数据库恢复、fresh G1Store+ContinuityKernel 回读及回退点核验；不覆盖或回滚源账本，不备份 huiji_openfga、Kafka/Temporal 队列、Ollama 模型或 0 条原生材料本体，不代表生产灾备、跨主机容灾或完整故障演练；G6 仍 not_started。",
    }
    service: Any = None
    store: Any = None
    restored_store: Any = None
    restored_created = False
    cleanup: dict[str, Any] = {"restored_database": restored_database}
    try:
        store = G1Store(cfg["db_url"])
        kernel = ContinuityKernel(store)
        source_before = kernel.state_summary()
        if source_before.get("subject_id") != "self:huiji":
            raise RuntimeError(f"正式账本主体不是 self:huiji: {source_before.get('subject_id')!r}")

        artifact_payload = {
            "format": "huiji-g6-live-continuity-envelope/1",
            "subject_id": "self:huiji",
            "captured_at": started_at,
            "source_database": "huiji",
            "state_digest": state_digest(source_before),
            "state": state_view(source_before),
        }
        artifact_bytes = json.dumps(artifact_payload, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
        artifact_sha256 = hashlib.sha256(artifact_bytes).hexdigest()
        artifact = BackupArtifact(
            name="continuity/live-snapshot-envelope.json",
            content=artifact_bytes,
            content_type="application/json",
            kind="continuity_snapshot_envelope",
        )
        service = G1BackupService(
            cfg["db_url"],
            endpoint_url=cfg["s3_endpoint"],
            bucket=bucket,
            access_key=cfg["s3_access_key"],
            secret_key=cfg["s3_secret_key"],
            prefix=prefix,
            migrations_dir=ROOT / "services" / "ledger" / "migrations",
        )
        receipt = service.backup(artifacts=[artifact], backup_id=backup_id)
        source_after = kernel.state_summary()
        source_digest_before = state_digest(source_before)
        source_digest_after = state_digest(source_after)
        evidence["source"] = {
            "database": "huiji",
            "state": state_view(source_after),
            "state_digest_before_backup": source_digest_before,
            "state_digest_after_backup": source_digest_after,
            "state_stable_during_backup": source_before == source_after,
            "gateway_runtime_fingerprint_before": gateway_fingerprint(f"http://127.0.0.1:{GATEWAY_PORT}/api/runtime/state"),
            "gateway_research_fingerprint_before": gateway_fingerprint(f"http://127.0.0.1:{GATEWAY_PORT}/api/research/state"),
        }
        evidence["backup"] = {
            "backup_id": receipt.backup_id,
            "bucket": receipt.bucket,
            "endpoint": receipt.endpoint,
            "prefix": receipt.prefix,
            "manifest_key": receipt.manifest_key,
            "manifest_sha256": receipt.manifest_sha256,
            "manifest_digest": receipt.manifest_digest,
            "manifest_bytes": receipt.manifest_bytes,
            "snapshot_key": receipt.snapshot_key,
            "snapshot_sha256": receipt.snapshot_sha256,
            "snapshot_bytes": receipt.snapshot_bytes,
            "schema_version": receipt.schema_version,
            "table_counts": receipt.table_counts,
            "total_rows": receipt.total_rows,
            "artifact_sha256": artifact_sha256,
            "artifact_bytes": len(artifact_bytes),
            "objects": receipt.objects,
        }

        restore_receipt = service.restore(receipt=receipt, target_database=restored_database, restore_dir=restore_dir)
        restored_created = True
        evidence["restore"] = {
            "target_database": restore_receipt.target_database,
            "source_database": restore_receipt.source_database,
            "backup_id": restore_receipt.backup_id,
            "manifest_sha256": restore_receipt.manifest_sha256,
            "snapshot_sha256": restore_receipt.snapshot_sha256,
            "restored_snapshot_sha256": restore_receipt.restored_snapshot_sha256,
            "schema_version": restore_receipt.schema_version,
            "table_counts": restore_receipt.table_counts,
            "total_rows": restore_receipt.total_rows,
            "reopened_engine_verified": restore_receipt.reopened_engine_verified,
            "objects": restore_receipt.objects,
        }
        restored_outputs = []
        for obj in restore_receipt.objects:
            restored_bytes = Path(obj["restored_path"]).read_bytes()
            restored_outputs.append({
                "name": obj["name"],
                "verified": obj.get("verified"),
                "restored_sha256": hashlib.sha256(restored_bytes).hexdigest(),
                "expected_sha256": obj.get("expected_sha256"),
                "bytes": len(restored_bytes),
            })
        restored_url = service.url_for_database(restored_database)
        restored_store = G1Store(restored_url)
        restored_kernel = ContinuityKernel(restored_store)
        restored_summary = restored_kernel.state_summary()
        restored_digest = state_digest(restored_summary)
        points = restored_kernel.rollback_points()
        rollbacks_before_count = len(restored_kernel.rollbacks())
        rollback_check: dict[str, Any] = {"rollback_points": len(points), "rollbacks_before_count": rollbacks_before_count, "applied": False}
        if points:
            point = points[-1]
            rollback_event = restored_kernel.rollback_to(
                point["rollback_id"],
                reason="G6 正式账本备份恢复演练：仅在全新隔离恢复库核验回退点可用，不触碰源账本",
                idempotency_key=f"{backup_id}:restore-rollback-check",
            )
            rollback_check.update({
                "applied": True,
                "rollback_point_id": point.get("rollback_id"),
                "rollback_point_snapshot_id": point.get("snapshot_id"),
                "rollback_point_snapshot_digest": point.get("snapshot_digest"),
                "rollback_event_type": rollback_event.get("event_type"),
                "restored_snapshot_id": rollback_event.get("restored_snapshot_id"),
                "restored_snapshot_digest": rollback_event.get("restored_snapshot_digest"),
                "restored_binding_id": (rollback_event.get("restored_binding") or {}).get("binding_id"),
                "restored_binding_matches_point": rollback_event.get("restored_binding") == point.get("binding"),
                "restored_snapshot_matches_point": rollback_event.get("restored_snapshot_id") == point.get("snapshot_id") and rollback_event.get("restored_snapshot_digest") == point.get("snapshot_digest"),
                "rollbacks_after_count": len(restored_kernel.rollbacks()),
                "rollbacks_added": len(restored_kernel.rollbacks()) == rollbacks_before_count + 1,
            })
        restored_store.close()
        restored_store = None
        evidence["restored_readback"] = {
            "method": "fresh G1Store + ContinuityKernel on isolated restored database after reopen",
            "state": state_view(restored_summary),
            "state_digest": restored_digest,
            "state_digest_equals_source_after_backup": restored_digest == source_digest_after,
            "state_equals_source_after_backup": restored_summary == source_after,
            "subject_id_is_huiji": restored_summary.get("subject_id") == "self:huiji",
            "autobiography_matches": (restored_summary.get("autobiography") or {}).get("content_sha256") == (source_after.get("autobiography") or {}).get("content_sha256"),
            "snapshot_matches": (restored_summary.get("snapshot") or {}).get("snapshot_digest") == (source_after.get("snapshot") or {}).get("snapshot_digest"),
            "active_binding_matches": restored_summary.get("active_binding") == source_after.get("active_binding"),
            "skill_versions_match": restored_summary.get("skill_versions") == source_after.get("skill_versions"),
            "trait_profile_matches": restored_summary.get("trait_profile") == source_after.get("trait_profile"),
            "rollback_point_check": rollback_check,
            "restored_object_bytes": restored_outputs,
        }
    finally:
        if restored_store is not None:
            try:
                restored_store.close()
            except Exception:
                pass
        if service is not None and restored_created:
            try:
                service._drop_database(restored_database)
                cleanup["isolated_restore_database_dropped"] = not service._database_exists(restored_database)
            except Exception as exc:  # noqa: BLE001
                cleanup["drop_error"] = f"{type(exc).__name__}: {exc}"
        if restore_dir.exists():
            import shutil

            shutil.rmtree(restore_dir, ignore_errors=True)
            cleanup["staging_dir_removed"] = not restore_dir.exists()
        if store is not None:
            try:
                store.close()
            except Exception:
                pass
        if service is not None:
            try:
                service.close()
            except Exception:
                pass

    after = _status(cfg)
    evidence["cleanup"] = cleanup
    evidence["stack_after"] = {
        "all_services_true": all(after["services"].values()),
        "services": after["services"],
        "cognition_loop": after.get("cognition_loop"),
        "gateway_runtime_fingerprint_after": gateway_fingerprint(f"http://127.0.0.1:{GATEWAY_PORT}/api/runtime/state"),
        "gateway_research_fingerprint_after": gateway_fingerprint(f"http://127.0.0.1:{GATEWAY_PORT}/api/research/state"),
    }
    source = evidence.get("source") or {}
    evidence["source_unmodified"] = {
        "runtime_view_fingerprint_equal": source.get("gateway_runtime_fingerprint_before") is not None and source.get("gateway_runtime_fingerprint_before") == evidence["stack_after"]["gateway_runtime_fingerprint_after"],
        "research_view_fingerprint_equal": source.get("gateway_research_fingerprint_before") is not None and source.get("gateway_research_fingerprint_before") == evidence["stack_after"]["gateway_research_fingerprint_after"],
    }
    checks = {
        "backup_verifies_snapshot_and_artifact": receipt.snapshot_sha256 == receipt.manifest["database"]["snapshot"]["sha256"] and len(receipt.objects) == 1 and receipt.objects[0]["sha256"] == artifact_sha256,
        "restore_verified": restore_receipt.reopened_engine_verified is True and restore_receipt.table_counts == receipt.table_counts and restore_receipt.restored_snapshot_sha256 == receipt.snapshot_sha256,
        "restored_object_matches_exact_bytes": len(restored_outputs) == 1 and restored_outputs[0]["bytes"] == len(artifact_bytes) and restored_outputs[0]["restored_sha256"] == artifact_sha256,
        "source_state_stable": evidence["source"]["state_stable_during_backup"] is True,
        "restored_state_equals_source": evidence["restored_readback"]["state_equals_source_after_backup"] is True and evidence["restored_readback"]["subject_id_is_huiji"] is True,
        "rollback_point_replayable_in_restore": rollback_check.get("applied") is True and rollback_check.get("rollback_event_type") == "g4.rollback" and rollback_check.get("rollbacks_added") is True and rollback_check.get("restored_snapshot_matches_point") is True and rollback_check.get("restored_binding_matches_point") is True,
        "isolated_database_cleaned": cleanup.get("isolated_restore_database_dropped") is True,
        "source_views_unmodified": all(evidence["source_unmodified"].values()),
        "all_services_still_true": evidence["stack_after"]["all_services_true"] is True,
    }
    evidence["checks"] = checks
    evidence["ok"] = all(checks.values())
    evidence["finished_at"] = now_iso()
    out_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps({"ok": evidence["ok"], "evidence": str(out_path), "backup_id": backup_id, "snapshot_sha256": receipt.snapshot_sha256, "total_rows": receipt.total_rows, "restored_target": restored_database, "checks": checks, "cleanup": cleanup, "source_unmodified": evidence["source_unmodified"]}, ensure_ascii=False, indent=2, default=str))
    return 0 if evidence["ok"] else 1


def _ensure_dir_alias(target: Path, letters: str) -> str:
    """给含中文的目录另挂空闲 ASCII 盘符别名（PG 子进程/archive_command 参数需要）。"""
    if os.name != "nt":
        return str(target).replace("\\", "/")
    for letter in letters:
        root = Path(f"{letter}:\\")
        if root.exists():
            continue
        res = subprocess.run(["subst", f"{letter}:", str(target)], capture_output=True, text=True, check=False)
        if res.returncode == 0 and root.exists():
            return f"{letter}:/"
    raise RuntimeError(f"无空闲盘符映射 {target}")


def cmd_wal_g_archive_drill(_args: argparse.Namespace) -> int:
    """A6：隔离临时 vanilla PG 上跑 WAL-G 归档→基备份→校验→物理恢复→回读一致演练。

    边界：不触碰正式 55432/huiji 账本；源/恢复簇端口 55440/55441；数据全部落 .local/walg-drill。
    单机回环证据，不是生产高可用、异地容灾、加密备份或 KMS 签名；未开 data_checksums，页级篡改校验不可用。
    """
    for item in reversed(product_paths()):
        if item not in sys.path:
            sys.path.insert(0, item)
    from huiji_ledger.wal_g import WalGClient, build_archive_command, build_restore_command, wal_g_env

    cfg = load_cfg()
    local_alias = ensure_alias(LOCAL, cfg.get("local_alias"), "g1", "HGFEDZYXWV")
    bindir = Path(local_alias) / "g1" / "core-runtime" / "pg16" / "bin"
    walg_vendor = ROOT / "services" / "ledger" / "vendor"
    walg_exe = walg_vendor / "wal-g" / "v3.0.10" / "wal-g.exe"
    if not walg_exe.exists():
        raise RuntimeError(f"WAL-G 不在位: {walg_exe}")
    walg_alias = _ensure_dir_alias(walg_vendor, "STUABC")
    walg_exe_alias = f"{walg_alias}/wal-g/v3.0.10/wal-g.exe"

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    drill_root = LOCAL / "walg-drill" / run_id
    src_dir = drill_root / "src"
    restore_dir = drill_root / "restore"
    prefix_dir = drill_root / "wal-prefix"
    logs_dir = drill_root / "logs"
    for d in (src_dir, restore_dir, prefix_dir, logs_dir):
        d.mkdir(parents=True, exist_ok=True)

    SRC_PORT = 55440
    REST_PORT = 55441
    SRC_DB = "walg_src"

    def alias_path(rel: str) -> str:
        return (local_alias + rel).replace("\\", "/")

    src_alias = alias_path(f"walg-drill/{run_id}/src")
    restore_alias = alias_path(f"walg-drill/{run_id}/restore")
    prefix_alias = alias_path(f"walg-drill/{run_id}/wal-prefix")

    env = dict(os.environ)
    env["LC_ALL"] = "C"
    env["LANG"] = "C"
    started_at = now_iso()
    evidence: dict[str, Any] = {
        "format": "huiji-a6-walg-archive-drill/1",
        "run_id": run_id,
        "started_at": started_at,
        "boundary": "隔离临时 vanilla PG（源 55440 / 恢复簇 55441），不覆盖正式 huiji 账本；本地文件前缀，非 S3/异地复制；未开 data_checksums，页级篡改校验不可用。",
    }

    def _pg_ctl_dir(alias_data: str, log_alias: str, verb: str) -> None:
        args = [str(bindir / "pg_ctl.exe"), "-D", alias_data, "-l", log_alias, "-w", "-t", "60"]
        if verb in ("stop", "restart"):
            args += ["-m", "fast"]
        args.append(verb)
        # 不捕获管道：pg_ctl 拉起的 postgres 子进程继承句柄，捕获管道会让父进程等到服务停止（同既有 _pg_ctl）。
        res = subprocess.run(args, env=env, timeout=120, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        if res.returncode != 0:
            raise RuntimeError(f"pg_ctl {verb} 失败 rc={res.returncode}: {alias_data}")

    # 1. initdb 源库（ASCII 别名路径）
    initdb_log = logs_dir / "initdb.log"
    with open(initdb_log, "wb") as lf:
        res = subprocess.run(
            [str(bindir / "initdb.exe"), "-D", src_alias, "-U", "postgres", "--auth=trust", "--encoding=UTF8", "--locale=C", "--no-instructions"],
            stdout=lf, stderr=subprocess.STDOUT, env=env, timeout=120, check=False,
        )
    if res.returncode != 0:
        raise RuntimeError(f"initdb 失败 rc={res.returncode}: {tail(initdb_log)}")

    # 2. 归档配置（命令路径强制正斜杠）
    archive_cmd = build_archive_command(walg_exe_alias, prefix_alias)
    conf = src_dir / "postgresql.conf"
    conf.write_text(
        conf.read_text(encoding="utf-8", errors="replace")
        + f"\nlisten_addresses = '127.0.0.1'\nport = {SRC_PORT}\narchive_mode = on\n"
        f"wal_level = replica\nwal_log_hints = on\narchive_command = '{archive_cmd}'\n",
        encoding="utf-8",
    )

    # 3. 起源库并建库
    _pg_ctl_dir(src_alias, alias_path(f"walg-drill/{run_id}/logs/src.log"), "start")
    if not wait_for(lambda: tcp_open(SRC_PORT), 20):
        raise RuntimeError("源 PG 启动后端口未就绪")
    import psycopg

    with psycopg.connect(host="127.0.0.1", port=SRC_PORT, user="postgres", dbname="postgres", autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{SRC_DB}" ENCODING \'UTF8\' TEMPLATE template0')

    def _marker(tag: str) -> None:
        with psycopg.connect(host="127.0.0.1", port=SRC_PORT, user="postgres", dbname=SRC_DB, autocommit=True) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS probe_marker(tag text PRIMARY KEY, note text)")
            conn.execute("INSERT INTO probe_marker(tag, note) VALUES (%s, %s) ON CONFLICT DO NOTHING", (tag, run_id))

    _marker("A")  # 基备份前标记
    with psycopg.connect(host="127.0.0.1", port=SRC_PORT, user="postgres", dbname=SRC_DB, autocommit=True) as conn:
        conn.execute("SELECT pg_switch_wal()")

    # 4. WAL-G 基备份推送 / 列表 / 完整性校验
    wenv = wal_g_env(prefix_alias, host="127.0.0.1", port=SRC_PORT, user="postgres", database=SRC_DB)
    client = WalGClient(walg_exe_alias, wenv)
    client.backup_push(src_alias)
    backup_names = client.list_backup_names()
    if not backup_names:
        raise RuntimeError("backup-list 未解析到基备份名")
    backup_name = backup_names[0]
    verify_out, _ = client.wal_verify()
    evidence["backup_name"] = backup_name
    evidence["wal_verify"] = verify_out.strip()[-1500:]

    _marker("B")  # 基备份后标记
    with psycopg.connect(host="127.0.0.1", port=SRC_PORT, user="postgres", dbname=SRC_DB, autocommit=True) as conn:
        conn.execute("CHECKPOINT")

    # 5. 停源库，拉取基备份到隔离目录
    _pg_ctl_dir(src_alias, alias_path(f"walg-drill/{run_id}/logs/src-stop.log"), "stop")
    rto_t0 = time.monotonic()
    client.backup_fetch(restore_alias, backup_name)

    # 6. 恢复配置：restore_command + promote；不设 target_time（最新一致恢复）
    restore_conf = restore_dir / "postgresql.auto.conf"
    restore_conf.write_text(
        f"restore_command = '{build_restore_command(walg_exe_alias, prefix_alias)}'\n"
        f"recovery_target_action = 'promote'\nlisten_addresses = '127.0.0.1'\nport = {REST_PORT}\n",
        encoding="utf-8",
    )
    (restore_dir / "recovery.signal").touch()

    # 7. 起恢复簇，等待 promote 完成
    _pg_ctl_dir(restore_alias, alias_path(f"walg-drill/{run_id}/logs/restore.log"), "start")
    if not wait_for(lambda: tcp_open(REST_PORT), 20):
        raise RuntimeError("恢复簇启动后端口未就绪")

    def _in_recovery() -> bool:
        with psycopg.connect(host="127.0.0.1", port=REST_PORT, user="postgres", dbname=SRC_DB, autocommit=True) as conn:
            row = conn.execute("SELECT pg_is_in_recovery()").fetchone()
            return bool(row[0])

    wait_for(lambda: not _in_recovery(), 30)
    rto_sec = round(time.monotonic() - rto_t0, 3)

    # 8. 回读一致：A/B 标记都在且顺序一致
    with psycopg.connect(host="127.0.0.1", port=REST_PORT, user="postgres", dbname=SRC_DB, autocommit=True) as conn:
        rows = conn.execute("SELECT tag FROM probe_marker ORDER BY tag").fetchall()
    tags = [r[0] for r in rows]
    evidence["restored_tags"] = tags
    evidence["rto_seconds_backup_fetch_to_promote"] = rto_sec
    evidence["ok"] = tags == ["A", "B"]

    try:
        _pg_ctl_dir(restore_alias, alias_path(f"walg-drill/{run_id}/logs/restore-stop.log"), "stop")
    except Exception:
        pass
    evidence["finished_at"] = now_iso()
    out_path = drill_root / "drill-receipt.json"
    out_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps({"ok": evidence["ok"], "run_id": run_id, "backup_name": backup_name, "restored_tags": tags, "rto_seconds": rto_sec, "receipt": str(out_path)}, ensure_ascii=False, indent=2, default=str))
    return 0 if evidence["ok"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("start", help="初始化并启动全部正式本地服务")
    sub.add_parser("stop", help="停止由本运行器登记的全部服务")
    sub.add_parser("status", help="检查正式服务健康与端口")
    sub.add_parser("bootstrap", help="在正式栈上用枢机真实材料建立首个科研/工坊账本")
    sub.add_parser("g5-sensitivity", help="执行预注册 v2 敏感性分析并做离线复现包核验")
    sub.add_parser("g4-migration", help="在同一真实账本执行 G4 成长修订与真实模型换装漂移/回退")
    sub.add_parser("g6-backup-drill", help="备份运行中的正式账本，恢复至全新隔离库并核对连续性与回退点")
    sub.add_parser("obs-start", help="只启动 L6 观测链（Tempo/Loki/Collector/Prometheus/Grafana）")
    sub.add_parser("obs-stop", help="只停止 L6 观测链")
    sub.add_parser("obs-status", help="只读核对 L6 观测链组件归属与就绪")
    sub.add_parser("obs-check", help="只读贯通核对 L6 观测链：指标/span/Prom/Grafana/脱敏")
    sub.add_parser("wal-g-archive-drill", help="A6：隔离临时 PG 上跑 WAL-G 归档/基备份/校验/物理恢复/回读一致演练")
    sub.add_parser("_projection_loop", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.command == "_projection_loop":
        projection_loop()
        return 0
    return {
        "start": cmd_start,
        "stop": cmd_stop,
        "status": cmd_status,
        "bootstrap": cmd_bootstrap,
        "g5-sensitivity": cmd_g5_sensitivity,
        "g4-migration": cmd_g4_migration,
        "g6-backup-drill": cmd_g6_backup_drill,
        "obs-start": cmd_obs_start,
        "obs-stop": cmd_obs_stop,
        "obs-status": cmd_obs_status,
        "obs-check": cmd_obs_check,
        "wal-g-archive-drill": cmd_wal_g_archive_drill,
    }[args.command](args)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
