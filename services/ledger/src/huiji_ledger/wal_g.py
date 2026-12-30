"""WAL-G 物理归档与基备份适配层（PostgreSQL 16 本地回环）。

真实路径（不是替身）：
- 封装随仓库 vendor 的 WAL-G v3.0.10 可执行文件，装配本地文件存储前缀与 PG 连接环境变量；
- 生成归档/恢复命令（路径强制正斜杠，规避 PG 命令行对反斜杠的转义）；
- 提供基备份推送、列表、完整性校验、基备份拉取的命令构造与执行封装。

边界（与底稿 §10.25 一致）：
- 本模块只做 WAL-G CLI 适配与配置生成，不启动/停止 PostgreSQL 实例；实例编排由 runtime 演练子命令完成；
- 本地文件前缀为单机回环存储，不是 S3 异地复制、加密备份、KMS 签名或生产高可用；
- 探针/演练实例未开启 data_checksums，页级篡改校验不可用，压缩包损坏由解压层报错；
- 针对正式 huiji 账本（55432、timescaledb、G1/G5 全量对象）的物理 PITR 证据需单独授权，不在本模块自动执行。
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any, Mapping

WALG_VERSION = "v3.0.10"
# 不在模块顶层调用 .resolve()：本模块若被 Temporal workflow sandbox 连带加载，resolve 属受限调用。
WALG_EXE = Path(__file__).parents[2] / "vendor" / "wal-g" / WALG_VERSION / "wal-g.exe"


class WalGError(RuntimeError):
    """WAL-G 命令失败或配置不完整。"""


def _posix(path: str | Path) -> str:
    """统一为正斜杠路径；PG archive/restore 命令里反斜杠会被命令行转义吃掉。"""
    return str(Path(path)).replace("\\", "/")


def build_archive_command(exe: str | Path, prefix_dir: str | Path) -> str:
    """生成 postgresql.conf 的 archive_command（wal-push）。

    占位符 ``%p`` 由 PG 替换为待归档 WAL 段的完整路径；路径必须正斜杠。
    本地文件前缀用全局 flag ``--walg-file-prefix`` 显式传入（v3.0.10 无 ``--wal-prefix``）。
    """
    exe_posix = _posix(exe)
    prefix = _posix(prefix_dir)
    return f'"{exe_posix}" --walg-file-prefix "{prefix}" wal-push %p'


def build_restore_command(exe: str | Path, prefix_dir: str | Path) -> str:
    """生成 recovery 的 restore_command（wal-fetch）。

    占位符 ``%f`` 为目标 WAL 文件名，``%p`` 为落地路径；前缀同归档命令显式传入。
    """
    exe_posix = _posix(exe)
    prefix = _posix(prefix_dir)
    return f'"{exe_posix}" --walg-file-prefix "{prefix}" wal-fetch %f %p'


def wal_g_env(
    prefix_dir: str | Path,
    *,
    host: str = "127.0.0.1",
    port: int = 55440,
    user: str = "postgres",
    database: str = "postgres",
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """装配 WAL-G 运行环境：本地文件前缀 + PG 连接变量（wal-verify 等需要）。"""
    env: dict[str, str] = dict(os.environ)
    env["WALG_FILE_PREFIX"] = _posix(prefix_dir)
    env["PGHOST"] = host
    env["PGPORT"] = str(port)
    env["PGUSER"] = user
    env["PGDATABASE"] = database
    # 本地文件存储不需要对象存储凭证；显式置空避免读到旧的 S3 密钥。
    env["AWS_ACCESS_KEY_ID"] = ""
    env["AWS_SECRET_ACCESS_KEY"] = ""
    if extra:
        env.update(dict(extra))
    return env


class WalGClient:
    """WAL-G CLI 薄封装：只做参数装配与子进程执行，返回原始 rc/stdout/stderr。"""

    def __init__(self, exe: str | Path | None = None, env: Mapping[str, str] | None = None, timeout: float = 180.0) -> None:
        self.exe = Path(exe) if exe else WALG_EXE
        if not self.exe.exists():
            raise WalGError(f"WAL-G 可执行文件不在位: {self.exe}")
        self.env: dict[str, str] = dict(env) if env else wal_g_env(self.exe.parents[2])
        self.timeout = timeout

    def run(self, args: list[str], *, timeout: float | None = None) -> tuple[int, str, str]:
        proc = subprocess.run(
            [str(self.exe), *args],
            capture_output=True,
            text=True,
            env=self.env,
            timeout=timeout or self.timeout,
            check=False,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""

    def _must(self, label: str, args: list[str], *, timeout: float | None = None) -> tuple[str, str]:
        rc, out, err = self.run(args, timeout=timeout)
        if rc != 0:
            raise WalGError(f"wal-g {label} 失败 rc={rc}: {err.strip() or out.strip()}")
        return out, err

    def backup_push(self, pg_data_dir: str | Path) -> tuple[str, str]:
        """基备份推送（backup-push）。数据目录由 PG 环境确定，命令只传目录。"""
        return self._must("backup-push", ["backup-push", _posix(pg_data_dir)])

    def backup_list(self) -> tuple[str, str]:
        return self._must("backup-list", ["backup-list", "--json", "--pretty"])

    def wal_verify(self) -> tuple[str, str]:
        """完整性校验（wal-verify integrity）。PG 连接变量由 env 提供。"""
        return self._must("wal-verify", ["wal-verify", "integrity"])

    def backup_fetch(self, destination_dir: str | Path, backup_name: str) -> tuple[str, str]:
        """基备份拉取。

        参数顺序固定为 ``backup-fetch <destination_dir> <backup_name>``；
        该子命令不接受全局 ``-v`` flag。
        """
        return self._must("backup-fetch", ["backup-fetch", _posix(destination_dir), backup_name], timeout=300.0)

    def list_backup_names(self) -> list[str]:
        """从 backup-list 输出解析基备份名（backup_name 列）。"""
        import json

        out, _ = self.backup_list()
        # wal-g 会把 INFO 日志打到 stdout 前缀；截取首个 JSON 起始符号再解析。
        start = min((i for i in (out.find("["), out.find("{")) if i >= 0), default=-1)
        if start < 0:
            return []
        try:
            doc = json.loads(out[start:])
            backups = doc.get("Backups") if isinstance(doc, dict) else doc
            if isinstance(backups, list):
                return [b.get("backup_name") or b.get("BackupName") for b in backups if b]
        except json.JSONDecodeError:
            pass
        return []
