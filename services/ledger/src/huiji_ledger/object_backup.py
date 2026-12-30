"""G1 对象存储备份与恢复演练服务。

真实路径（不是替身）：
- 从真实 PostgreSQL 导出确定性的逻辑快照（全部 public 表、按规范 JSON 排序、逐表 sha256）；
- 用真实 boto3（SigV4）把快照、业务工件（记忆原文/目标与行动快照/二进制工件）和 manifest
  上传到真实 S3 兼容对象存储（SeaweedFS 4.59 loopback），逐个校验 ETag/MD5/SHA-256/字节数并回读；
- restore 先把对象从 S3 下载到全新临时目录并逐一校验字节数与 SHA-256，任何缺失/篡改都在
  创建数据库之前显式失败；
- 数据库恢复到一个全新的隔离数据库：Alembic 升到 head，按外键顺序重放快照行，重置序列，
  关闭引擎后用新引擎重新读回并再次导出，与源快照逐字节比对；任何失败都会删除这个新建的
  恢复库，不留下部分恢复的数据库，也绝不覆盖源库。

边界：这是本机回环上的真实组件集成/恢复演练证据，不是生产高可用、异地容灾、加密备份、
KMS 签名或真实用户验收。manifest 自校验是 SHA-256 完整性（发现损坏/误改），不是数字签名。
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import shutil
import tempfile
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time as dt_time, timedelta, timezone
from decimal import Decimal
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping

import boto3
import psycopg
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
import sqlalchemy as sa
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, URL, make_url
from sqlalchemy.exc import SQLAlchemyError

SNAPSHOT_FORMAT = "huiji.g1.logical-snapshot/1"
MANIFEST_FORMAT = "huiji.g1.backup-manifest/1"
RESTORE_FORMAT = "huiji.g1.restore-receipt/1"
DEFAULT_BUCKET = "huiji-g1-backup"
DEFAULT_PREFIX = "g1-backups"
DEFAULT_REGION = "us-east-1"
_DATABASE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


class BackupError(RuntimeError):
    """备份/恢复失败基类。"""


class BackupIntegrityError(BackupError):
    """备份写出或回读时发现的完整性不一致。"""


class RestoreError(BackupError):
    """恢复失败；不产出部分恢复库。"""


class RestoreIntegrityError(RestoreError):
    """对象缺失或内容与 manifest 不一致。"""


class RestoreTargetExistsError(RestoreError):
    """目标库已存在；restore 绝不覆盖已有数据库。"""


class TargetDatabaseUnsafeError(RestoreError):
    """目标库名不安全或指向源库。"""


def canonical_json(value: Any) -> bytes:
    """确定性的规范 JSON 字节：键排序、无多余空白、UTF-8、拒绝 NaN/Infinity。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def md5_hex(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _normalize_etag(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text_value = value.strip()
    if text_value.startswith("W/"):
        text_value = text_value[2:]
    return text_value.strip('"')


def _aws_error(exc: BaseException) -> str:
    if isinstance(exc, ClientError):
        err = exc.response.get("Error", {})
        meta = exc.response.get("ResponseMetadata", {})
        return f"{err.get('Code')}: {err.get('Message')} (http={meta.get('HTTPStatusCode')})"
    return f"{type(exc).__name__}: {exc}"


def _normalize_url(source: str | URL) -> URL:
    if isinstance(source, URL):
        url = source
    else:
        raw = str(source)
        if raw.startswith("postgresql://"):
            raw = "postgresql+psycopg://" + raw[len("postgresql://"):]
        elif raw.startswith("postgres://"):
            raw = "postgresql+psycopg://" + raw[len("postgres://"):]
        url = make_url(raw)
    if url.drivername in ("postgresql", "postgres"):
        url = url.set(drivername="postgresql+psycopg")
    if not url.database:
        raise BackupError("PostgreSQL URL 必须包含数据库名")
    return url


# ---------------------------------------------------------------------------
# 逻辑快照的值编解码：每个值都包成 [tag, value]，类型无损、可确定性序列化
# ---------------------------------------------------------------------------

def _json_prepare(value: Any) -> Any:
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise BackupError("JSON 值中出现非有限浮点数，无法确定性快照")
        return value
    if isinstance(value, Mapping):
        return {str(k): _json_prepare(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_prepare(v) for v in value]
    raise BackupError(f"JSON 值中包含不支持的嵌套类型: {type(value).__name__}")


def _encode_value(value: Any) -> list[Any]:
    if value is None:
        return ["null", None]
    if isinstance(value, bool):
        return ["bool", value]
    if isinstance(value, int):
        return ["int", value]
    if isinstance(value, float):
        if math.isnan(value):
            return ["float_special", "nan"]
        if math.isinf(value):
            return ["float_special", "inf" if value > 0 else "-inf"]
        return ["float", value]
    if isinstance(value, str):
        return ["str", value]
    if isinstance(value, uuid.UUID):
        return ["uuid", str(value)]
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc)
        return ["datetime", value.isoformat()]
    if isinstance(value, date):
        return ["date", value.isoformat()]
    if isinstance(value, dt_time):
        return ["time", value.isoformat()]
    if isinstance(value, timedelta):
        return ["interval_us", int(round(value.total_seconds() * 1_000_000))]
    if isinstance(value, Decimal):
        return ["decimal", str(value)]
    if isinstance(value, (bytes, bytearray, memoryview)):
        return ["bytes", base64.b64encode(bytes(value)).decode("ascii")]
    if isinstance(value, (Mapping, list, tuple)):
        return ["json", _json_prepare(value)]
    raise BackupError(f"数据库值类型不支持快照: {type(value).__name__}")


def _decode_value(encoded: Any) -> Any:
    if not isinstance(encoded, list) or len(encoded) != 2 or not isinstance(encoded[0], str):
        raise RestoreError("快照值编码格式非法")
    tag, value = encoded
    if tag == "null":
        return None
    if tag == "bool":
        if not isinstance(value, bool):
            raise RestoreError("快照 bool 值非法")
        return value
    if tag == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise RestoreError("快照 int 值非法")
        return value
    if tag == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise RestoreError("快照 float 值非法")
        return float(value)
    if tag == "float_special":
        special = {"nan": float("nan"), "inf": float("inf"), "-inf": float("-inf")}
        if value not in special:
            raise RestoreError(f"快照特殊浮点值非法: {value!r}")
        return special[value]
    if tag == "str":
        if not isinstance(value, str):
            raise RestoreError("快照 str 值非法")
        return value
    if tag == "uuid":
        return uuid.UUID(str(value))
    if tag == "datetime":
        return datetime.fromisoformat(str(value))
    if tag == "date":
        return date.fromisoformat(str(value))
    if tag == "time":
        return dt_time.fromisoformat(str(value))
    if tag == "interval_us":
        return timedelta(microseconds=int(value))
    if tag == "decimal":
        return Decimal(str(value))
    if tag == "bytes":
        return base64.b64decode(str(value), validate=True)
    if tag == "json":
        return value
    raise RestoreError(f"未知的快照值标签: {tag}")


@dataclass(frozen=True)
class BackupArtifact:
    """一个随备份上传的业务工件（记忆原文、目标/行动快照 JSON、二进制工件等）。"""

    name: str
    content: bytes
    content_type: str = "application/octet-stream"
    kind: str = "artifact"

    def safe_parts(self) -> tuple[str, ...]:
        if not isinstance(self.name, str) or not self.name:
            raise BackupError("工件 name 不能为空")
        if "\\" in self.name or self.name.startswith("/") or ":" in self.name:
            raise BackupError(f"工件 name 必须是安全的相对 POSIX 路径: {self.name!r}")
        parts = PurePosixPath(self.name).parts
        if not parts or any(p in ("", ".", "..") for p in parts):
            raise BackupError(f"工件 name 含非法路径段: {self.name!r}")
        if PurePosixPath(self.name).is_absolute() or any(":" in p for p in parts):
            raise BackupError(f"工件 name 不能是绝对路径: {self.name!r}")
        if parts == ("manifest.json",) or parts == ("manifest.sha256",):
            raise BackupError(f"工件 name 与保留文件名冲突: {self.name!r}")
        return parts

    def text_bytes(self) -> bytes:
        return self.content if isinstance(self.content, bytes) else bytes(self.content)


@dataclass
class BackupReceipt:
    format: str = "huiji.g1.backup-receipt/1"
    backup_id: str = ""
    bucket: str = ""
    endpoint: str = ""
    prefix: str = ""
    created_at: str = ""
    manifest_key: str = ""
    manifest_sha256: str = ""
    manifest_digest: str = ""
    manifest_bytes: int = 0
    manifest_etag: str = ""
    snapshot_key: str = ""
    snapshot_sha256: str = ""
    snapshot_bytes: int = 0
    snapshot_etag: str = ""
    schema_version: str = ""
    table_counts: dict[str, int] = field(default_factory=dict)
    total_rows: int = 0
    objects: list[dict[str, Any]] = field(default_factory=list)
    manifest: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RestoreReceipt:
    format: str = RESTORE_FORMAT
    backup_id: str = ""
    bucket: str = ""
    manifest_key: str = ""
    manifest_sha256: str = ""
    target_database: str = ""
    target_url: str = ""
    schema_version: str = ""
    table_counts: dict[str, int] = field(default_factory=dict)
    total_rows: int = 0
    snapshot_sha256: str = ""
    restored_snapshot_sha256: str = ""
    reopened_engine_verified: bool = False
    artifacts_dir: str = ""
    objects: list[dict[str, Any]] = field(default_factory=list)
    source_database: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class G1BackupService:
    """G1 对象存储备份/恢复演练服务（真实 PostgreSQL + 真实 S3 兼容对象存储）。"""

    def __init__(
        self,
        source: Any,
        *,
        endpoint_url: str,
        bucket: str = DEFAULT_BUCKET,
        access_key: str,
        secret_key: str,
        region: str = DEFAULT_REGION,
        prefix: str = DEFAULT_PREFIX,
        migrations_dir: str | Path | None = None,
        admin_url: str | URL | None = None,
    ) -> None:
        self._store = None
        self._owned_engine: Engine | None = None
        engine = getattr(source, "engine", None)
        if isinstance(source, str):
            self._url = _normalize_url(source)
        elif isinstance(engine, Engine):
            self._store = source
            self._url = _normalize_url(engine.url)
        elif hasattr(source, "url") and isinstance(getattr(source, "url"), (str, URL)):
            self._url = _normalize_url(getattr(source, "url"))
        elif isinstance(source, URL):
            self._url = _normalize_url(source)
        else:
            raise BackupError("source 必须是 G1Store（暴露 SQLAlchemy .engine）或 PostgreSQL 连接串/URL")
        self.endpoint_url = endpoint_url.rstrip("/")
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.region = region
        self._access_key = access_key
        self._secret_key = secret_key
        self._admin_url = _normalize_url(admin_url) if admin_url is not None else self._url.set(database="postgres")
        if migrations_dir is None:
            migrations_dir = Path(__file__).resolve().parents[2] / "migrations"
        self.migrations_dir = Path(migrations_dir)
        if not (self.migrations_dir / "env.py").exists():
            raise BackupError(f"Alembic migrations 目录不存在或不含 env.py: {self.migrations_dir}")
        self._client = boto3.client(
            "s3",
            endpoint_url=self.endpoint_url,
            region_name=self.region,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                connect_timeout=10,
                read_timeout=60,
                retries={"max_attempts": 2, "mode": "standard"},
                user_agent_extra="huiji-g1-object-backup",
            ),
        )

    # ------------------------------------------------------------------ 基础
    @property
    def source_database(self) -> str:
        return str(self._url.database)

    @property
    def source_url(self) -> URL:
        return self._url

    def url_for_database(self, database: str) -> str:
        """返回指向同一 PostgreSQL 实例上指定库的真实连接串（含凭据，仅供本机调用）。"""
        if not _DATABASE_NAME.match(database):
            raise TargetDatabaseUnsafeError(f"非法数据库名: {database!r}")
        return self._url.set(database=database).render_as_string(hide_password=False)

    def close(self) -> None:
        if self._owned_engine is not None:
            self._owned_engine.dispose()
            self._owned_engine = None

    def __enter__(self) -> "G1BackupService":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _source_engine(self) -> Engine:
        engine = getattr(self._store, "engine", None) if self._store is not None else None
        if isinstance(engine, Engine):
            return engine
        if self._owned_engine is None:
            self._owned_engine = create_engine(self._url, pool_pre_ping=True)
        return self._owned_engine

    @contextmanager
    def _admin_conn(self):
        """RAW psycopg 维护连接。

        不用 SQLAlchemy 引擎连接 postgres 维护库：pgserver 在 Windows 以 SQL_ASCII 集群初始化，
        维护库的文本返回可能是 bytes，会让 SQLAlchemy 方言初始化失败；CREATE/DROP DATABASE
        只走原始 psycopg 自动提交连接，用户库仍由 SQLAlchemy + Alembic 正常操作。
        """
        raw = self._admin_url.set(drivername="postgresql").render_as_string(hide_password=False)
        conn = psycopg.connect(raw, autocommit=True)
        try:
            yield conn
        finally:
            conn.close()

    def _ensure_bucket(self) -> dict[str, Any]:
        info: dict[str, Any] = {"bucket": self.bucket, "endpoint": self.endpoint_url}
        try:
            try:
                head = self._client.head_bucket(Bucket=self.bucket)
                info["action"] = "existing"
                info["head_http"] = head.get("ResponseMetadata", {}).get("HTTPStatusCode")
            except ClientError as exc:
                code = str(exc.response.get("Error", {}).get("Code"))
                status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
                if code not in ("404", "NoSuchBucket", "NotFound") and status != 404:
                    raise
                created = self._client.create_bucket(
                    Bucket=self.bucket,
                    CreateBucketConfiguration={"LocationConstraint": self.region},
                )
                info["action"] = "created"
                info["create_http"] = created.get("ResponseMetadata", {}).get("HTTPStatusCode")
                head = self._client.head_bucket(Bucket=self.bucket)
                info["head_http"] = head.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if info.get("head_http") != 200:
                raise BackupIntegrityError(f"head_bucket 未返回 200: {info}")
        except (ClientError, BotoCoreError) as exc:
            raise BackupError(f"对象存储桶准备失败 bucket={self.bucket}: {_aws_error(exc)}") from exc
        return info

    # ------------------------------------------------------------ S3 写/校验
    def _put_verified(self, key: str, data: bytes, content_type: str) -> dict[str, Any]:
        try:
            put = self._client.put_object(
                Bucket=self.bucket, Key=key, Body=data, ContentType=content_type, ContentLength=len(data)
            )
            head = self._client.head_object(Bucket=self.bucket, Key=key)
            got = self._client.get_object(Bucket=self.bucket, Key=key)
            try:
                readback = got["Body"].read()
            finally:
                got["Body"].close()
        except (ClientError, BotoCoreError) as exc:
            raise BackupError(f"S3 写入或回读失败 key={key}: {_aws_error(exc)}") from exc
        if not isinstance(readback, (bytes, bytearray)):
            raise BackupIntegrityError(f"S3 回读结果不是字节 key={key}")
        readback = bytes(readback)
        expected_md5 = md5_hex(data)
        expected_sha = sha256_hex(data)
        etag_put = _normalize_etag(put.get("ETag"))
        etag_head = _normalize_etag(head.get("ETag"))
        if not etag_head or etag_head != etag_put:
            raise BackupIntegrityError(f"ETag 不一致 key={key} put={etag_put!r} head={etag_head!r}")
        if etag_head != expected_md5:
            raise BackupIntegrityError(f"ETag 与本地 MD5 不一致 key={key} etag={etag_head!r} md5={expected_md5}")
        if head.get("ContentLength") != len(data):
            raise BackupIntegrityError(f"HEAD ContentLength 不一致 key={key} expected={len(data)} actual={head.get('ContentLength')}")
        if len(readback) != len(data) or sha256_hex(readback) != expected_sha:
            raise BackupIntegrityError(f"S3 回读 SHA-256 不一致 key={key}")
        return {
            "key": key,
            "bytes": len(data),
            "sha256": expected_sha,
            "md5": expected_md5,
            "etag": etag_head,
            "etag_verified": True,
            "sha256_verified": True,
            "content_length_verified": True,
            "content_type": content_type,
            "put_http": put.get("ResponseMetadata", {}).get("HTTPStatusCode"),
            "head_http": head.get("ResponseMetadata", {}).get("HTTPStatusCode"),
            "get_http": got.get("ResponseMetadata", {}).get("HTTPStatusCode"),
        }

    def _download_to_file(
        self, key: str, dest: Path, expected_bytes: int, expected_sha256: str, label: str
    ) -> dict[str, Any]:
        try:
            resp = self._client.get_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            raise RestoreIntegrityError(f"{label} 对象缺失或不可读: key={key} ({_aws_error(exc)})") from exc
        except BotoCoreError as exc:
            raise RestoreError(f"{label} 对象读取失败: key={key} ({_aws_error(exc)})") from exc
        dest.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        total = 0
        body = resp["Body"]
        try:
            with dest.open("wb") as fh:
                for chunk in body.iter_chunks(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    digest.update(chunk)
                    total += len(chunk)
        except (BotoCoreError, ClientError, OSError) as exc:
            raise RestoreError(f"{label} 下载失败: key={key} ({_aws_error(exc)})") from exc
        finally:
            body.close()
        if total != expected_bytes:
            raise RestoreIntegrityError(
                f"{label} 字节数不一致: key={key} expected={expected_bytes} actual={total}"
            )
        actual_sha = digest.hexdigest()
        if actual_sha != expected_sha256:
            raise RestoreIntegrityError(
                f"{label} SHA-256 不一致: key={key} expected={expected_sha256} actual={actual_sha}"
            )
        return {
            "key": key,
            "bytes": total,
            "sha256": actual_sha,
            "get_http": resp.get("ResponseMetadata", {}).get("HTTPStatusCode"),
            "etag": _normalize_etag(resp.get("ETag")),
        }

    # --------------------------------------------------------- 数据库快照导出
    def _export_database(self, engine: Engine) -> tuple[bytes, dict[str, Any]]:
        metadata = sa.MetaData()
        metadata.reflect(bind=engine)
        tables = sorted(metadata.tables.values(), key=lambda t: t.name)
        try:
            with engine.connect() as conn:
                try:
                    version_rows = conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
                except SQLAlchemyError as exc:
                    raise BackupError("源数据库没有 alembic_version 表，无法确定 G1 schema 版本") from exc
                versions = sorted(str(row[0]) for row in version_rows)
                if not versions:
                    raise BackupError("源数据库 alembic_version 为空")
                table_docs: list[dict[str, Any]] = []
                for table in tables:
                    columns = sorted(column.name for column in table.columns)
                    rows: list[dict[str, list[Any]]] = []
                    for mapping in conn.execute(sa.select(table)).mappings():
                        rows.append({column: _encode_value(mapping[column]) for column in columns})
                    rows.sort(key=canonical_json)
                    table_docs.append(
                        {
                            "name": table.name,
                            "columns": columns,
                            "row_count": len(rows),
                            "rows_sha256": sha256_hex(canonical_json(rows)),
                            "rows": rows,
                        }
                    )
        except BackupError:
            raise
        except SQLAlchemyError as exc:
            raise BackupError(f"导出来源 PostgreSQL 逻辑快照失败: {type(exc).__name__}: {exc}") from exc
        schema_version = versions[0] if len(versions) == 1 else ",".join(versions)
        snapshot = {
            "format": SNAPSHOT_FORMAT,
            "schema_version": schema_version,
            "alembic_versions": versions,
            "tables": table_docs,
        }
        snapshot_bytes = canonical_json(snapshot)
        info = {
            "schema_version": schema_version,
            "alembic_versions": versions,
            "tables": [
                {
                    "name": doc["name"],
                    "columns": doc["columns"],
                    "row_count": doc["row_count"],
                    "rows_sha256": doc["rows_sha256"],
                }
                for doc in table_docs
            ],
            "table_counts": {doc["name"]: doc["row_count"] for doc in table_docs},
            "total_rows": sum(doc["row_count"] for doc in table_docs),
        }
        return snapshot_bytes, info

    # ------------------------------------------------------------------ backup
    def backup(
        self,
        *,
        artifacts: Iterable[BackupArtifact] = (),
        backup_id: str | None = None,
        created_at: str | None = None,
    ) -> BackupReceipt:
        """导出数据库快照 + 上传业务工件 + 上传 manifest，全部校验 ETag/MD5/SHA-256。"""
        backup_id = backup_id or ("g1b-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8])
        if not re.match(r"^[A-Za-z0-9._-]{4,100}$", backup_id):
            raise BackupError(f"非法 backup_id: {backup_id!r}")
        created_at = created_at or _utc_now()
        bucket_info = self._ensure_bucket()
        base = f"{self.prefix}/{backup_id}/" if self.prefix else f"{backup_id}/"
        snapshot_key = base + "db/snapshot.json"

        artifact_list = list(artifacts)
        prepared: list[tuple[BackupArtifact, tuple[str, ...], bytes]] = []
        seen_names: set[str] = set()
        for artifact in artifact_list:
            if not isinstance(artifact, BackupArtifact):
                raise BackupError("artifacts 元素必须是 BackupArtifact")
            parts = artifact.safe_parts()
            name = PurePosixPath(*parts).as_posix()
            if name in seen_names:
                raise BackupError(f"工件 name 重复: {name}")
            seen_names.add(name)
            content = artifact.content
            if not isinstance(content, (bytes, bytearray)):
                raise BackupError(f"工件 content 必须是 bytes: {name}")
            prepared.append((artifact, parts, bytes(content)))

        snapshot_bytes, db_info = self._export_database(self._source_engine())
        snapshot_entry = self._put_verified(snapshot_key, snapshot_bytes, "application/json")
        snapshot_entry["format"] = SNAPSHOT_FORMAT

        object_entries: list[dict[str, Any]] = []
        for artifact, parts, content in prepared:
            key = base + "objects/" + PurePosixPath(*parts).as_posix()
            entry = self._put_verified(key, content, artifact.content_type)
            entry["name"] = PurePosixPath(*parts).as_posix()
            entry["kind"] = artifact.kind
            object_entries.append(entry)

        manifest_core: dict[str, Any] = {
            "format": MANIFEST_FORMAT,
            "backup_id": backup_id,
            "created_at": created_at,
            "bucket": self.bucket,
            "endpoint": self.endpoint_url,
            "prefix": self.prefix,
            "source": {
                "database": self.source_database,
                "schema_version": db_info["schema_version"],
                "alembic_versions": db_info["alembic_versions"],
            },
            "database": {
                "snapshot_key": snapshot_key,
                "snapshot": snapshot_entry,
                "tables": db_info["tables"],
                "table_counts": db_info["table_counts"],
                "total_rows": db_info["total_rows"],
            },
            "objects": object_entries,
            "bucket_probe": bucket_info,
        }
        manifest_digest = sha256_hex(canonical_json(manifest_core))
        manifest = dict(manifest_core)
        manifest["manifest_digest"] = manifest_digest
        manifest_bytes = canonical_json(manifest)
        manifest_sha256 = sha256_hex(manifest_bytes)
        manifest_entry = self._put_verified(base + "manifest.json", manifest_bytes, "application/json")
        sidecar = (manifest_sha256 + "\n").encode("ascii")
        sidecar_entry = self._put_verified(base + "manifest.sha256", sidecar, "text/plain; charset=utf-8")

        return BackupReceipt(
            backup_id=backup_id,
            bucket=self.bucket,
            endpoint=self.endpoint_url,
            prefix=self.prefix,
            created_at=created_at,
            manifest_key=manifest_entry["key"],
            manifest_sha256=manifest_sha256,
            manifest_digest=manifest_digest,
            manifest_bytes=manifest_entry["bytes"],
            manifest_etag=manifest_entry["etag"],
            snapshot_key=snapshot_key,
            snapshot_sha256=snapshot_entry["sha256"],
            snapshot_bytes=snapshot_entry["bytes"],
            snapshot_etag=snapshot_entry["etag"],
            schema_version=db_info["schema_version"],
            table_counts=dict(db_info["table_counts"]),
            total_rows=db_info["total_rows"],
            objects=object_entries,
            manifest=manifest,
        )

    # ------------------------------------------------------ manifest / 快照校验
    def _fetch_manifest(self, manifest_key: str, expected_manifest_sha256: str | None) -> tuple[dict[str, Any], bytes, str]:
        try:
            resp = self._client.get_object(Bucket=self.bucket, Key=manifest_key)
            try:
                manifest_bytes = resp["Body"].read()
            finally:
                resp["Body"].close()
        except ClientError as exc:
            raise RestoreIntegrityError(f"manifest 对象缺失或不可读: key={manifest_key} ({_aws_error(exc)})") from exc
        except BotoCoreError as exc:
            raise RestoreError(f"manifest 读取失败: key={manifest_key} ({_aws_error(exc)})") from exc
        if not isinstance(manifest_bytes, (bytes, bytearray)):
            raise RestoreIntegrityError("manifest 对象不是字节流")
        manifest_bytes = bytes(manifest_bytes)
        actual_sha = sha256_hex(manifest_bytes)
        if expected_manifest_sha256 is not None and actual_sha != expected_manifest_sha256:
            raise RestoreIntegrityError(
                f"manifest_sha256 不一致: key={manifest_key} expected={expected_manifest_sha256} actual={actual_sha}"
            )
        try:
            manifest = json.loads(manifest_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RestoreIntegrityError(f"manifest 不是合法 JSON: {exc}") from exc
        if not isinstance(manifest, dict) or manifest.get("format") != MANIFEST_FORMAT:
            raise RestoreIntegrityError("manifest format 非法")
        digest = manifest.get("manifest_digest")
        core = {k: v for k, v in manifest.items() if k != "manifest_digest"}
        if not isinstance(digest, str) or not _SHA256_HEX.match(digest) or sha256_hex(canonical_json(core)) != digest:
            raise RestoreIntegrityError("manifest_digest 不一致：manifest 已被篡改或损坏")
        if manifest.get("bucket") != self.bucket:
            raise RestoreIntegrityError(f"manifest bucket 不一致: {manifest.get('bucket')!r} != {self.bucket!r}")
        # 独立 sidecar 文件也必须存在且与 manifest 字节哈希一致
        sidecar_key = manifest_key[: -len("manifest.json")] + "manifest.sha256" if manifest_key.endswith("manifest.json") else manifest_key + ".sha256"
        try:
            side_resp = self._client.get_object(Bucket=self.bucket, Key=sidecar_key)
            try:
                side_bytes = side_resp["Body"].read()
            finally:
                side_resp["Body"].close()
        except ClientError as exc:
            raise RestoreIntegrityError(f"manifest.sha256 sidecar 缺失或不可读: key={sidecar_key} ({_aws_error(exc)})") from exc
        except BotoCoreError as exc:
            raise RestoreError(f"manifest.sha256 读取失败: {_aws_error(exc)}") from exc
        if bytes(side_bytes).decode("ascii", errors="replace").strip() != actual_sha:
            raise RestoreIntegrityError(
                f"manifest_sha256 不一致: manifest.sha256 sidecar 与 manifest 字节不符 key={sidecar_key}"
            )
        return manifest, manifest_bytes, actual_sha

    def _validate_manifest(self, manifest: Mapping[str, Any]) -> dict[str, Any]:
        try:
            database = manifest["database"]
            if not isinstance(database, dict):
                raise TypeError("database not dict")
            snapshot = database["snapshot"]
            if not isinstance(snapshot, dict):
                raise TypeError("snapshot not dict")
            snap_key = database["snapshot_key"]
            if not isinstance(snap_key, str) or not snap_key:
                raise TypeError("snapshot_key")
            snap_bytes = snapshot["bytes"]
            snap_sha = snapshot["sha256"]
            if isinstance(snap_bytes, bool) or not isinstance(snap_bytes, int) or snap_bytes <= 0:
                raise TypeError("snapshot bytes")
            if not isinstance(snap_sha, str) or not _SHA256_HEX.match(snap_sha):
                raise TypeError("snapshot sha256")
            tables = database["tables"]
            if not isinstance(tables, list) or not tables:
                raise TypeError("tables")
            table_counts = database["table_counts"]
            total_rows = database["total_rows"]
            if not isinstance(table_counts, dict) or isinstance(total_rows, bool) or not isinstance(total_rows, int):
                raise TypeError("table counts")
            source = manifest["source"]
            if not isinstance(source, dict) or not isinstance(source.get("schema_version"), str) or not source["schema_version"]:
                raise TypeError("schema_version")
            objects = manifest["objects"]
            if not isinstance(objects, list):
                raise TypeError("objects")
            seen: set[str] = set()
            for obj in objects:
                if not isinstance(obj, dict):
                    raise TypeError("object entry")
                name = obj["name"]
                parts = BackupArtifact(name=name, content=b"").safe_parts()
                normalized = PurePosixPath(*parts).as_posix()
                if normalized != name or name in seen:
                    raise TypeError("object name")
                seen.add(name)
                key = obj["key"]
                size = obj["bytes"]
                sha = obj["sha256"]
                if not isinstance(key, str) or not key:
                    raise TypeError("object key")
                if isinstance(size, bool) or not isinstance(size, int) or size < 0:
                    raise TypeError("object bytes")
                if not isinstance(sha, str) or not _SHA256_HEX.match(sha):
                    raise TypeError("object sha256")
        except (KeyError, TypeError) as exc:
            raise RestoreIntegrityError(f"manifest 结构非法: {exc}") from exc
        try:
            if any(not isinstance(t, dict) or isinstance(t.get("row_count"), bool) or not isinstance(t.get("row_count"), int) for t in tables):
                raise TypeError("table row_count")
            if any(isinstance(v, bool) or not isinstance(v, int) for v in table_counts.values()):
                raise TypeError("table_counts")
            if sum(int(t["row_count"]) for t in tables) != total_rows:
                raise RestoreIntegrityError("manifest table row_count 之和与 total_rows 不一致")
            if sum(table_counts.values()) != total_rows:
                raise RestoreIntegrityError("manifest table_counts 之和与 total_rows 不一致")
        except TypeError as exc:
            raise RestoreIntegrityError(f"manifest 行数结构非法: {exc}") from exc
        return {
            "snapshot_key": snap_key,
            "snapshot_bytes": snap_bytes,
            "snapshot_sha256": snap_sha,
            "schema_version": source["schema_version"],
            "alembic_versions": list(source.get("alembic_versions") or []),
        }

    @staticmethod
    def _parse_snapshot(snapshot_bytes: bytes) -> dict[str, Any]:
        try:
            snapshot = json.loads(snapshot_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RestoreIntegrityError(f"数据库快照不是合法 JSON: {exc}") from exc
        if not isinstance(snapshot, dict) or snapshot.get("format") != SNAPSHOT_FORMAT:
            raise RestoreIntegrityError("数据库快照 format 非法")
        tables = snapshot.get("tables")
        if not isinstance(tables, list) or not tables:
            raise RestoreIntegrityError("数据库快照没有表")
        names: set[str] = set()
        for table in tables:
            if not isinstance(table, dict):
                raise RestoreIntegrityError("快照表项非法")
            name = table.get("name")
            columns = table.get("columns")
            rows = table.get("rows")
            row_count = table.get("row_count")
            rows_sha = table.get("rows_sha256")
            if not isinstance(name, str) or not name or name in names:
                raise RestoreIntegrityError(f"快照表名非法或重复: {name!r}")
            names.add(name)
            if not isinstance(columns, list) or not all(isinstance(c, str) for c in columns) or columns != sorted(columns):
                raise RestoreIntegrityError(f"快照列清单非法: {name}")
            if not isinstance(rows, list) or isinstance(row_count, bool) or not isinstance(row_count, int) or row_count != len(rows):
                raise RestoreIntegrityError(f"快照行数与内容不一致: {name}")
            if not isinstance(rows_sha, str) or sha256_hex(canonical_json(rows)) != rows_sha:
                raise RestoreIntegrityError(f"快照表 rows_sha256 不一致: {name}")
            colset = set(columns)
            for row in rows:
                if not isinstance(row, dict) or set(row.keys()) != colset:
                    raise RestoreIntegrityError(f"快照行列集合不一致: {name}")
                for value in row.values():
                    _decode_value(value)
        return snapshot

    # ----------------------------------------------------------------- restore
    def restore(
        self,
        *,
        receipt: BackupReceipt | Mapping[str, Any] | None = None,
        manifest_key: str | None = None,
        backup_id: str | None = None,
        expected_manifest_sha256: str | None = None,
        target_database: str | None = None,
        restore_dir: str | Path | None = None,
    ) -> RestoreReceipt:
        """真实恢复演练：先校验并下载全部对象，再恢复到全新隔离库并重启新引擎读回验证。"""
        if receipt is not None:
            data = receipt.to_dict() if isinstance(receipt, BackupReceipt) else dict(receipt)
            manifest_key = manifest_key or data.get("manifest_key")
            if expected_manifest_sha256 is None:
                expected_manifest_sha256 = data.get("manifest_sha256")
        if manifest_key is None:
            if not backup_id:
                raise RestoreError("restore 需要 receipt、manifest_key 或 backup_id 之一")
            manifest_key = (f"{self.prefix}/{backup_id}/" if self.prefix else f"{backup_id}/") + "manifest.json"

        manifest, manifest_bytes, actual_manifest_sha = self._fetch_manifest(manifest_key, expected_manifest_sha256)
        meta = self._validate_manifest(manifest)

        staging: Path | None = None
        try:
            staging = self._prepare_staging(restore_dir)
            objects_root = staging / "objects"
            objects_root.mkdir(parents=True, exist_ok=True)
            snap_path = staging / "db" / "snapshot.json"
            self._download_to_file(
                meta["snapshot_key"], snap_path, meta["snapshot_bytes"], meta["snapshot_sha256"], "数据库快照"
            )
            snapshot_bytes = snap_path.read_bytes()
            if sha256_hex(snapshot_bytes) != meta["snapshot_sha256"]:
                raise RestoreIntegrityError("数据库快照落盘后 SHA-256 不一致")
            snapshot = self._parse_snapshot(snapshot_bytes)
            if str(snapshot.get("schema_version")) != meta["schema_version"]:
                raise RestoreIntegrityError("manifest 与快照 schema_version 不一致")
            if meta["alembic_versions"] and sorted(snapshot.get("alembic_versions") or []) != sorted(meta["alembic_versions"]):
                raise RestoreIntegrityError("manifest 与快照 alembic_versions 不一致")
            manifest_counts = manifest["database"]["table_counts"]
            snapshot_counts = {t["name"]: t["row_count"] for t in snapshot["tables"]}
            if manifest_counts != snapshot_counts:
                raise RestoreIntegrityError("manifest 表行数与快照内容不一致")
            manifest_tables = {t.get("name"): (t.get("row_count"), t.get("rows_sha256")) for t in manifest["database"]["tables"]}
            snapshot_tables = {t["name"]: (t["row_count"], t["rows_sha256"]) for t in snapshot["tables"]}
            if manifest_tables != snapshot_tables:
                raise RestoreIntegrityError("manifest 逐表摘要与快照内容不一致")

            restored_objects: list[dict[str, Any]] = []
            for obj in manifest["objects"]:
                parts = BackupArtifact(name=obj["name"], content=b"").safe_parts()
                dest = objects_root.joinpath(*parts)
                try:
                    dest.resolve().relative_to(objects_root.resolve())
                except ValueError as exc:
                    raise RestoreIntegrityError(f"工件路径越出恢复目录: {obj['name']!r}") from exc
                info = self._download_to_file(obj["key"], dest, obj["bytes"], obj["sha256"], f"工件 {obj['name']}")
                restored_objects.append(
                    {
                        "name": obj["name"],
                        "kind": obj.get("kind", "artifact"),
                        "key": obj["key"],
                        "bytes": info["bytes"],
                        "sha256": info["sha256"],
                        "expected_sha256": obj["sha256"],
                        "etag": info["etag"],
                        "get_http": info["get_http"],
                        "restored_path": str(dest),
                        "verified": True,
                    }
                )

            if target_database is None:
                target_database = "huiji_g1_restore_" + uuid.uuid4().hex[:10]
            db_result = self._restore_database(target_database, snapshot_bytes, snapshot, manifest)
            restored_url = self._url.set(database=target_database)
            return RestoreReceipt(
                backup_id=str(manifest.get("backup_id", "")),
                bucket=self.bucket,
                manifest_key=manifest_key,
                manifest_sha256=actual_manifest_sha,
                target_database=target_database,
                target_url=restored_url.render_as_string(hide_password=True),
                schema_version=str(snapshot.get("schema_version")),
                table_counts=db_result["table_counts"],
                total_rows=db_result["total_rows"],
                snapshot_sha256=meta["snapshot_sha256"],
                restored_snapshot_sha256=db_result["restored_snapshot_sha256"],
                reopened_engine_verified=True,
                artifacts_dir=str(objects_root),
                objects=restored_objects,
                source_database=self.source_database,
            )
        except Exception:
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)
            raise

    @staticmethod
    def _prepare_staging(restore_dir: str | Path | None) -> Path:
        if restore_dir is None:
            return Path(tempfile.mkdtemp(prefix="huiji-g1-restore-"))
        path = Path(restore_dir)
        if path.exists():
            if not path.is_dir():
                raise RestoreError(f"restore_dir 已存在且不是目录: {path}")
            if any(path.iterdir()):
                raise RestoreError(f"restore_dir 必须为空目录（不覆盖已有内容）: {path}")
        else:
            path.mkdir(parents=True)
        return path

    # ------------------------------------------------------- 隔离库恢复与校验
    def _validate_target(self, target_database: str) -> None:
        if not isinstance(target_database, str) or not _DATABASE_NAME.match(target_database):
            raise TargetDatabaseUnsafeError(f"非法目标库名（仅允许字母/数字/下划线，<=63字符）: {target_database!r}")
        if target_database == self.source_database:
            raise TargetDatabaseUnsafeError("拒绝恢复到源数据库同名库；restore 只允许写入全新隔离库")
        if target_database == "postgres":
            raise TargetDatabaseUnsafeError("拒绝恢复到 postgres 维护库")

    def _alembic_upgrade(self, target_url: URL) -> None:
        from alembic import command
        from alembic.config import Config

        config = Config()
        config.set_main_option("script_location", str(self.migrations_dir))
        config.set_main_option("sqlalchemy.url", target_url.render_as_string(hide_password=False).replace("%", "%%"))
        try:
            command.upgrade(config, "head")
        except Exception as exc:  # alembic 抛错类型多样，统一显式报告
            raise RestoreError(f"Alembic 在新恢复库上升级到 head 失败: {type(exc).__name__}: {exc}") from exc

    def _database_exists(self, name: str) -> bool:
        with self._admin_conn() as conn:
            row = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
            return row is not None

    def _create_database(self, name: str) -> None:
        quoted = '"' + name + '"'
        with self._admin_conn() as conn:
            conn.execute(
                f"CREATE DATABASE {quoted} ENCODING 'UTF8' TEMPLATE template0 "
                "LC_COLLATE 'C' LC_CTYPE 'C'"
            )

    def _drop_database(self, name: str) -> None:
        quoted = '"' + name + '"'
        try:
            with self._admin_conn() as conn:
                conn.execute(f"DROP DATABASE IF EXISTS {quoted} WITH (FORCE)")
        except Exception as exc:
            raise RestoreError(f"清理新建恢复库失败 database={name}: {type(exc).__name__}: {exc}") from exc

    @staticmethod
    def _insert_order(tables_by_name: Mapping[str, sa.Table], names: Iterable[str]) -> list[str]:
        names = sorted(names)
        deps: dict[str, set[str]] = {name: set() for name in names}
        for name in names:
            for fk in tables_by_name[name].foreign_keys:
                try:
                    parent = fk.column.table.name
                except Exception:  # pragma: no cover - 反射失败的外键显式忽略
                    continue
                if parent in deps and parent != name:
                    deps[name].add(parent)
        remaining = set(names)
        ordered: list[str] = []
        while remaining:
            ready = sorted(n for n in remaining if deps[n] <= set(ordered))
            if not ready:
                raise RestoreError(f"表之间存在无法拓扑排序的外键环: {sorted(remaining)}")
            for name in ready:
                remaining.remove(name)
                ordered.append(name)
        return ordered

    @staticmethod
    def _sort_self_referential_rows(table: sa.Table, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        self_fks = [fk for fk in table.foreign_keys if fk.column.table is table]
        if not self_fks or len(rows) < 2:
            return rows
        # 多列/单列自引用：按被引用列值做父先子后的稳定拓扑排序
        key_fn_for_parent = None
        local_cols: list[str] = []
        remote_cols: list[str] = []
        for fk in self_fks[:1]:
            # SQLAlchemy 2.x 的 ForeignKey 没有 .elements（那是 ForeignKeyConstraint 的成员）。
            # fk.parent 是本表持外键的子列，fk.column 是被引用的同表父列。
            local_cols = [fk.parent.name]
            remote_cols = [fk.column.name]
            break
        if len(self_fks) > 1:
            # 多个自引用外键时保守地退回原顺序（依赖外键错误会在下面显式失败）
            return rows
        parent_by_key: dict[str, int] = {}
        row_keys: list[str] = []
        row_parents: list[str | None] = []
        def typed_key(values: list[Any]) -> str:
            # 快照解码后的值可能是 UUID/bytes/datetime/Decimal，不能直接交给 json.dumps。
            return canonical_json([_encode_value(v) for v in values]).decode("utf-8")

        for index, row in enumerate(rows):
            row_keys.append(typed_key([row[c] for c in remote_cols]))
            parent_ref = typed_key([row[c] for c in local_cols])
            if all(row[c] is None for c in local_cols):
                row_parents.append(None)
            else:
                row_parents.append(parent_ref)
        for index, key in enumerate(row_keys):
            parent_by_key.setdefault(key, index)
        children: dict[int, list[int]] = {}
        indegree = [0] * len(rows)
        for index, parent_ref in enumerate(row_parents):
            if parent_ref is None:
                continue
            parent_index = parent_by_key.get(parent_ref)
            if parent_index is None or parent_index == index:
                # 外键指向本表外不存在的行或自指：交给数据库外键显式报错
                continue
            children.setdefault(parent_index, []).append(index)
            indegree[index] += 1
        queue = [i for i in range(len(rows)) if indegree[i] == 0]
        ordered_idx: list[int] = []
        while queue:
            queue.sort()
            current = queue.pop(0)
            ordered_idx.append(current)
            for child in children.get(current, []):
                indegree[child] -= 1
                if indegree[child] == 0:
                    queue.append(child)
        if len(ordered_idx) != len(rows):
            raise RestoreError(f"表 {table.name} 的自引用行存在环，无法按外键顺序恢复")
        return [rows[i] for i in ordered_idx]

    def _restore_database(
        self,
        target_database: str,
        snapshot_bytes: bytes,
        snapshot: dict[str, Any],
        manifest: Mapping[str, Any],
    ) -> dict[str, Any]:
        self._validate_target(target_database)
        created = False
        target_engine: Engine | None = None
        try:
            if self._database_exists(target_database):
                raise RestoreTargetExistsError(f"目标恢复库已存在，拒绝覆盖: {target_database}")
            self._create_database(target_database)
            created = True
            target_url = self._url.set(database=target_database)
            self._alembic_upgrade(target_url)

            target_engine = create_engine(target_url, pool_pre_ping=True)
            metadata = sa.MetaData()
            metadata.reflect(bind=target_engine)
            tables_by_name = {table.name: table for table in metadata.tables.values()}
            snapshot_tables = {doc["name"]: doc for doc in snapshot["tables"]}
            if set(tables_by_name) != set(snapshot_tables):
                missing = sorted(set(snapshot_tables) - set(tables_by_name))
                extra = sorted(set(tables_by_name) - set(snapshot_tables))
                raise RestoreIntegrityError(
                    f"新恢复库 schema 表集合与快照不一致: 缺少={missing} 多出={extra}"
                )
            with target_engine.connect() as conn:
                migrated_versions = sorted(
                    str(row[0]) for row in conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
                )
            if migrated_versions != sorted(snapshot.get("alembic_versions") or []):
                raise RestoreError(
                    f"Alembic 升到 head 的版本 {migrated_versions} 与快照版本 {snapshot.get('alembic_versions')} 不一致"
                )
            for name, doc in snapshot_tables.items():
                live_cols = sorted(column.name for column in tables_by_name[name].columns)
                if live_cols != doc["columns"]:
                    raise RestoreIntegrityError(f"表 {name} 列集合与快照不一致: 当前={live_cols} 快照={doc['columns']}")

            order = self._insert_order(tables_by_name, [n for n in snapshot_tables if n != "alembic_version"])
            with target_engine.begin() as conn:
                for name in order:
                    doc = snapshot_tables[name]
                    table = tables_by_name[name]
                    rows = [{col: _decode_value(encoded) for col, encoded in row.items()} for row in doc["rows"]]
                    rows = self._sort_self_referential_rows(table, rows)
                    if rows:
                        try:
                            conn.execute(table.insert(), rows)
                        except SQLAlchemyError as exc:
                            raise RestoreError(f"重放表 {name} 的 {len(rows)} 行失败: {type(exc).__name__}: {exc}") from exc
                # 重置序列（serial / identity），保证恢复库后续追加不撞主键
                preparer = target_engine.dialect.identifier_preparer
                for name in order:
                    table = tables_by_name[name]
                    qtable = preparer.quote(table.name)
                    for column in table.columns:
                        seq = conn.execute(
                            text("SELECT pg_get_serial_sequence(:t, :c)"), {"t": table.name, "c": column.name}
                        ).scalar()
                        if not seq:
                            continue
                        qcol = preparer.quote(column.name)
                        max_value = conn.execute(text(f"SELECT max({qcol}) FROM {qtable}")).scalar()
                        if max_value is not None:
                            conn.execute(
                                text("SELECT setval(CAST(:seq AS regclass), :value, true)"),
                                {"seq": seq, "value": max_value},
                            )
            target_engine.dispose()
            target_engine = None

            # 关闭后用全新引擎重新读回，并与源快照逐字节比对（重启读回持久化）
            reopened = create_engine(target_url, pool_pre_ping=True)
            try:
                restored_bytes, restored_info = self._export_database(reopened)
            finally:
                reopened.dispose()
            restored_sha = sha256_hex(restored_bytes)
            if restored_bytes != snapshot_bytes:
                raise RestoreIntegrityError(
                    "恢复库重启新引擎读回的内容与源快照不一致: "
                    f"source_sha256={sha256_hex(snapshot_bytes)} restored_sha256={restored_sha}"
                )
            return {
                "table_counts": restored_info["table_counts"],
                "total_rows": restored_info["total_rows"],
                "restored_snapshot_sha256": restored_sha,
                "reopened_engine_verified": True,
            }
        except Exception as exc:
            if target_engine is not None:
                try:
                    target_engine.dispose()
                except Exception:
                    pass
            cleanup_note = ""
            if created:
                try:
                    self._drop_database(target_database)
                except Exception as drop_exc:
                    cleanup_note = f"；且清理新建恢复库失败: {drop_exc}"
            if isinstance(exc, BackupError):
                if cleanup_note:
                    raise type(exc)(f"{exc}{cleanup_note}") from exc
                raise
            raise RestoreError(f"恢复数据库 {target_database} 失败: {type(exc).__name__}: {exc}{cleanup_note}") from exc


__all__ = [
    "BackupArtifact",
    "BackupError",
    "BackupIntegrityError",
    "BackupReceipt",
    "DEFAULT_BUCKET",
    "DEFAULT_PREFIX",
    "G1BackupService",
    "MANIFEST_FORMAT",
    "RESTORE_FORMAT",
    "RestoreError",
    "RestoreIntegrityError",
    "RestoreReceipt",
    "RestoreTargetExistsError",
    "SNAPSHOT_FORMAT",
    "TargetDatabaseUnsafeError",
    "canonical_json",
    "md5_hex",
    "sha256_hex",
]
