"""全范围跨语言结构契约出出。

JSON Schema 约束结构、必填字段、枚举与字段格式；Pydantic 的跨字段不变量只在
Python 运行时执行。`SEMANTIC_GUARDS` 明列这些不能由结构 Schema 替代的规则。
出出物只是值契约工件，不是数据库迁移、服务实现、架构组件 证据或验收结论。
"""
from __future__ import annotations

import hashlib
import importlib
import json
from pathlib import Path
from typing import Any

from pydantic.json_schema import models_json_schema

from .common import PACKAGE_VERSION as __version__, SCHEMA_VERSION, ContractModel

DIALECT = "https://json-schema.org/draft/2020-12/schema"
DOMAINS: tuple[tuple[str, str], ...] = (
    ("ids", "主体、身份绑定、同意授权、撤回与代表边界"),
    ("clock", "时间区间、时钟快照、计时器与等待条件"),
    ("events", "领域事件信封、原始事件、outbox、投影检查点与平台审计"),
    ("goals", "目标版本、状态转换、承诺与自我发起问题"),
    ("memory", "来源、记忆版本、证据链接、冲突、撤回与使用事件"),
    ("interoception", "原始遥测、聚合内部状态、阈值事件与自述"),
    ("affect", "FAtiMA/OCC 类评价字段、功能情感状态与衰减记录"),
    ("cognition", "注意选择、选项、反例、审议、决定与反思"),
    ("action", "行动意图、策略决定、尝试、回执、世界回读与对账"),
    ("world", "世界快照、实体、工件、命令日志与模拟运行"),
    ("research", "问题、假说、预注册、实验、运行、切点、发现、复现、评审与贡献"),
    ("workshop", "草稿分支、比较、恢复与贡献"),
    ("continuity", "自传/连续性快照、倾向、技能版本、换模试验与回退点"),
)

# 这些规则由 Pydantic model_validator / 方法保证，不伪装成 JSON Schema 关键字。
SEMANTIC_GUARDS: dict[str, dict[str, str]] = {
    "clock.TimeInterval": {"ordered": "valid_to 不得早于 valid_from"},
    "events.DomainEvent": {"payload_digest": "payload_digest 必须等于 canonical JSON payload 的 SHA-256"},
    "memory.MemoryItem": {"validity": "valid_to 与 valid_from、valid_to 与记录时间不得倒置"},
    "memory.MemoryConflict": {"not_self": "冲突必须连接两条不同记忆"},
    "affect.Appraisal": {"intensity_bounds": "强度为 0..1 的有限数"},
    "cognition.AttentionSelection": {"explained_drops": "每个 ignored ref 必须有落选原因，不得以结果代替理由"},
    "cognition.DeliberationRun": {"consistent_choice": "chosen_option 必须属于 options 且与 outcome 一致"},
    "cognition.DecisionRecord": {"grounded_choice": "决定必须选择候选并有依据，未决不伪装决定"},
    "action.ActionAttempt": {"safe_to_auto_retry": "未知结果不自动重试；只有已知失败等安全条件才允许"},
    "action.WorldReadback": {"differences_when_mismatch": "matched=false 必须列出差异"},
    "action.Reconciliation": {"known_outcomes_need_readback": "确认成功/失败/部分成功须有回读；回执不等于世界改变"},
    "research.Preregistration": {"freeze_requires_time": "status=frozen 必须有 frozen_at"},
    "continuity.ModelMigrationTrial": {"decision_requires_time": "通过/失败等终态必须有 finished_at"},
}


class SchemaExportError(ValueError):
    """生成或核对契约 Schema 工件失败。"""


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def models_for_domain(domain: str) -> dict[str, type[ContractModel]]:
    module = importlib.import_module(f"huiji_contracts.{domain}")
    models: dict[str, type[ContractModel]] = {}
    for name, obj in vars(module).items():
        if (
            isinstance(obj, type)
            and issubclass(obj, ContractModel)
            and obj is not ContractModel
            and obj.__module__ == module.__name__
            and name == obj.__name__
        ):
            # 只出出类的规范名；如 Outbox = OutboxRecord 的兼容别名由
            # huiji.acceptance.REQUIRED_DOMAINS 继续核对存在性，不重复计数。
            models[name] = obj
    if not models:
        raise SchemaExportError(f"领域 {domain} 没有任何 ContractModel")
    return dict(sorted(models.items()))


def generate_schema_exports() -> dict[str, str]:
    """返回稳定的 `__init__.py` 同目录 schemas/ 文件映射（文件名 -> JSON 文本）。"""
    exports: dict[str, str] = {}
    manifest_domains: dict[str, dict[str, Any]] = {}
    for domain, description in DOMAINS:
        models = models_for_domain(domain)
        pairs = [(model, "validation") for model in models.values()]
        _, top = models_json_schema(pairs, ref_template="#/$defs/{model}")
        guards = {name: SEMANTIC_GUARDS[name] for name in sorted(SEMANTIC_GUARDS) if name.startswith(domain + ".")}
        for model_name in guards:
            if model_name.split(".", 1)[1] not in models:
                raise SchemaExportError(f"SEMANTIC_GUARDS 引用了不存在的模型：{model_name}")
        document = {
            "$schema": DIALECT,
            "$id": f"https://huiji.local/contracts/{__version__}/{domain}.schema.json",
            "title": f"Huiji contract / {domain}",
            "description": description,
            "x-huiji-contract-version": SCHEMA_VERSION,
            "x-huiji-package-version": __version__,
            "x-huiji-domain": domain,
            "x-huiji-model-names": list(models),
            "x-huiji-semantic-guards-not-expressible-in-json-schema": guards,
            "allOf": [{"$ref": f"#/$defs/{model_name}"} for model_name in models],
            "$defs": top["$defs"],
        }
        filename = f"{domain}.schema.json"
        text = _canonical_json(document)
        exports[filename] = text
        manifest_domains[domain] = {
            "models": list(models),
            "model_count": len(models),
            "semantic_guards": len(guards),
            "file": filename,
            "sha256": _sha256(text),
        }
    manifest = {
        "schema": "huiji.contract-schema-manifest/1",
        "contract_schema": SCHEMA_VERSION,
        "package_version": __version__,
        "json_schema_dialect": DIALECT,
        "note": "结构契约工件覆盖 13 领域；跨字段语义规则仅由 Pydantic 运行时执行，并非数据库/服务/验收证明。",
        "domains": manifest_domains,
        "total_models": sum(item["model_count"] for item in manifest_domains.values()),
        "total_semantic_guards": len(SEMANTIC_GUARDS),
    }
    exports["manifest.json"] = _canonical_json(manifest)
    return dict(sorted(exports.items()))


def schemas_dir() -> Path:
    return Path(__file__).resolve().with_name("schemas")


def write_schema_exports(output_dir: Path | str | None = None) -> dict[str, str]:
    target = Path(output_dir) if output_dir is not None else schemas_dir()
    target.mkdir(parents=True, exist_ok=True)
    exports = generate_schema_exports()
    for filename, text in exports.items():
        (target / filename).write_text(text, encoding="utf-8", newline="\n")
    return {filename: _sha256(text) for filename, text in exports.items()}


def verify_schema_exports(output_dir: Path | str | None = None) -> dict[str, Any]:
    target = Path(output_dir) if output_dir is not None else schemas_dir()
    expected = generate_schema_exports()
    missing: list[str] = []
    mismatched: list[str] = []
    for filename, text in expected.items():
        path = target / filename
        if not path.is_file():
            missing.append(filename)
        elif path.read_text(encoding="utf-8") != text:
            mismatched.append(filename)
    extras = sorted(p.name for p in target.glob("*.json") if p.name not in expected) if target.is_dir() else []
    manifest = json.loads(expected["manifest.json"])
    return {
        "schema": "huiji.contract-schema-report/1",
        "present": target.is_dir() and not missing and not mismatched and not extras,
        "directory": "packages/huiji_contracts/src/huiji_contracts/schemas",
        "domains": len(manifest["domains"]),
        "total_models": manifest["total_models"],
        "total_semantic_guards": manifest["total_semantic_guards"],
        "missing": missing,
        "mismatched": mismatched,
        "unexpected": extras,
        "note": "只证明出出的结构 Schema 与当前模型一致；语义不变量仍只在 Pydantic 运行时强制。",
    }
