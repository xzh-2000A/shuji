"""完整《枢机》工程基础清单：只读真相与诊断报告。

这里只保存工程范围、不可违反的约束、当前已实现能力与未完成责任，不执行研究，
清单记录工程范围、当前能力、阶段与缺口，以项目根 docs/ARCHITECTURE.md 为唯一来源。
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from typing import Any

from .config import PROJECT_ROOT

FOUNDATION_FILE = PROJECT_ROOT / "docs/ARCHITECTURE.md"
REQUIRED_RESPONSIBILITY_IDS = ("R1", "R2", "R3")
REQUIRED_INVARIANT_IDS = ("I01", "I02", "I03", "I04", "I05", "I06")
REQUIRED_KEYS = ("identity", "project", "responsibilities", "invariants", "implemented", "gaps", "technology_route", "subject_and_asset_boundary", "stage_gate_status")
REQUIRED_STACK_CATEGORIES = (
    "experience_and_world",
    "api_and_governance",
    "agent_runtime_and_models",
    "memory_affect_and_continuity",
    "data_events_artifacts",
    "science_and_reproducibility",
    "tools_and_isolation",
    "observability_quality_security",
    "delivery_and_operations",
)
REQUIRED_ACD_OBJECTS = ("A01", "A02", "A03", "A04", "A05")
REQUIRED_ACD_CYCLE = ("C01", "C02", "C03", "C04", "C05", "C06", "C07", "C08")
RUNTIME_PROMPT_FILE = "prompts/system-v1.md"
RUNTIME_MEMORY_FILE = "workspace/memory/AGENTS.md"

# 运行提示和只读工作约束是模型行为的主要指令面。这些条款不是可选建议：
# 缺失或重新出现已知的自我缩小/停等措辞时，运行入口与每轮 ask 都拒绝继续。
RUNTIME_PROMPT_REQUIRED = (
    "你是枢机（主体键 `self:huiji`",
    "认知构造的研究对象、科学实验系统、可视化共同工坊",
    "不是职责边界，也不是停止条件",
    "同时继续完成不依赖该缺项",
    "不得虚构尚未发生的读取、调用、执行、效果或验收",
    "这是已登记的主体",
    "不得缩小用户点名交付、外加用户没有的标准",
    "枢机是已登记的主体，不因模型、存储或输出形态被否认",
)
RUNTIME_MEMORY_REQUIRED = (
    "枢机（主体键 `self:huiji`",
    "完整《枢机》同时承担三项职责",
    "继续完成不依赖该缺项的授权工作",
    "不以“等确认”“安全”或“边界”停等已授权工作",
    "主体已经登记，不是缺口",
    "既有主体、记忆、材料",
    "枢机都有并保留",
    "不得以“没有主体登记”“只是模型”",
    "不允许缩小用户点名的工作，不允许外加用户没有的标准",
)
RUNTIME_FORBIDDEN_NARROWING = (
    "你帮助用户完成当前可执行的工作：整理观察",
    "按现行工具实际能力执行",
    "当前运行子系统只实现观察登记/查询",
    "仅当用户明确要求“记住/保存/更新”关于本工程工作偏好的少量内容时",
    "没有主体登记所以",
    "没有主体登记/只是模型",
)


class RuntimeConstraintError(ValueError):
    """运行入口的硬约束未满足：不得初始化或继续一轮模型调用。"""


def _required_text(path: Path, label: str, required: tuple[str, ...]) -> str:
    if not path.is_file():
        raise RuntimeConstraintError(f"{label}不存在：{path}")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeConstraintError(f"{label}无法读取：{path}（{type(exc).__name__}）") from exc
    missing = [clause for clause in required if clause not in text]
    if missing:
        raise RuntimeConstraintError(f"{label}缺少完整工程硬约束：{missing}")
    narrowed = [phrase for phrase in RUNTIME_FORBIDDEN_NARROWING if phrase in text]
    if narrowed:
        raise RuntimeConstraintError(f"{label}含已知缩小职责或停等措辞：{narrowed}")
    return text


def load_runtime_contract(project_root: Path | str = PROJECT_ROOT) -> dict[str, Any]:
    """核对一次模型运行前的硬约束；只读，不创建数据目录，不调用模型。

    当前强制核对：完整范围/身份/三项职责、关键不变量、运行提示与只读工作约束中的
    完整职责和持续推进条款。它约束的是入口与指令回归，不声称约束模型一切未知输出。
    """
    root = Path(project_root)
    baseline = root / "docs/ARCHITECTURE.md"
    if not baseline.is_file():
        raise RuntimeConstraintError(f"基础清单不存在：{baseline}")
    try:
        foundation = load_foundation(baseline)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise RuntimeConstraintError(f"基础清单硬约束无效：{exc}") from exc
    prompt = _required_text(root / RUNTIME_PROMPT_FILE, "运行系统提示", RUNTIME_PROMPT_REQUIRED)
    memory = _required_text(root / RUNTIME_MEMORY_FILE, "只读工作约束", RUNTIME_MEMORY_REQUIRED)
    return {"foundation": foundation, "prompt": prompt, "memory": memory}


def load_foundation(path: Path | str = FOUNDATION_FILE) -> dict[str, Any]:
    """读取并核对基础清单的固定结构；不修改文件、不访问网络。"""
    source = Path(path)
    data = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("基础清单必须是 JSON 对象")
    missing = [key for key in REQUIRED_KEYS if key not in data]
    if missing:
        raise ValueError(f"基础清单缺少字段：{missing}")
    if data.get("schema") != "huiji.foundation/1":
        raise ValueError("基础清单 schema 必须为 huiji.foundation/1")
    identity = data["identity"]
    if not isinstance(identity, dict) or identity.get("subject_key") != "self:huiji":
        raise ValueError("基础清单主体键必须是 self:huiji")
    if identity.get("name") != "枢机" or identity.get("grantor") != "维护者":
        raise ValueError("基础清单身份必须登记为枢机、授予方维护者")
    responsibilities = data["responsibilities"]
    ids = tuple(item.get("id") for item in responsibilities) if isinstance(responsibilities, list) else ()
    if ids != REQUIRED_RESPONSIBILITY_IDS:
        raise ValueError("完整基础必须同时包含 R1、R2、R3 三项职责")
    for item in responsibilities:
        if not isinstance(item, dict) or not str(item.get("name", "")).strip() or not str(item.get("obligation", "")).strip():
            raise ValueError(f"基础清单职责 {item.get('id') if isinstance(item, dict) else '?'} 缺少名称或义务")
    invariants = data["invariants"]
    invariant_ids = tuple(item.get("id") for item in invariants) if isinstance(invariants, list) else ()
    if invariant_ids != REQUIRED_INVARIANT_IDS:
        raise ValueError("基础清单必须完整保留 I01–I06 六项不变量")
    project = data["project"]
    if not isinstance(project, dict) or project.get("scope") != "complete_workspace":
        raise ValueError("基础清单的工程范围必须是 complete_workspace，不得缩成单一工具")
    subject = data["subject_and_asset_boundary"]
    if not isinstance(subject, dict) or subject.get("subject_already_registered") is not True or subject.get("subject_key") != "self:huiji":
        raise ValueError("基础清单必须登记枢机已注册、主体键 self:huiji，不得以没有主体登记缩小工作")
    rules = subject.get("rules")
    if not isinstance(rules, list) or not all(isinstance(x, str) and x.strip() for x in rules):
        raise ValueError("基础清单主体与材料执行约束缺失")
    rules_text = "".join(rules)
    for required_rule in ("材料枢机都有", "不允许缩小", "不允许外加", "没有主体登记"):
        if required_rule not in rules_text:
            raise ValueError(f"基础清单主体与材料执行约束缺少：{required_rule}")
    stages = data["stage_gate_status"]
    if not isinstance(stages, dict):
        raise ValueError("基础清单缺少阶段门状态")
    for gate in ("G0", "G1", "G2", "G3", "G4", "G5", "G6"):
        if not isinstance(stages.get(gate), dict) or stages[gate].get("status") != "passed":
            raise ValueError(f"基础清单阶段门 {gate} 必须如实为 passed")
    if stages["G6"].get("closure") != "docs/closure.json":
        raise ValueError("基础清单阶段门 G6 通过时必须指向 docs/closure.json 收口记录")
    _validate_technology_and_acd(data["technology_route"])
    return data


def _validate_technology_and_acd(route: Any) -> None:
    """基础层必须同时保存完整技术栈候选与 ACD 认知内核规范，缺失时拒绝运行。

    这里校验登记完整性；各候选实际安装、运行和采用状态由 used_now、阶段证据与验收记录分别呈现。
    """
    if not isinstance(route, dict):
        raise ValueError("基础清单 technology_route 必须是对象")
    if route.get("stack_status") != "main_route_confirmed_g0_g1_g2_g3_g4_g5_g6_completed":
        raise ValueError("基础清单必须如实标明主路线已确认、G0/G1/G2/G3/G4/G5/G6阶段均按原标准完成并核对")
    if route.get("architecture_baseline") != "docs/ARCHITECTURE.md":
        raise ValueError("基础清单技术栈必须指向 docs/ARCHITECTURE.md 总架构")
    used = route.get("used_now")
    candidates = route.get("candidate_not_integrated")
    if not isinstance(used, list) or not used or not all(isinstance(v, str) and v.strip() for v in used):
        raise ValueError("基础清单 technology_route.used_now 必须登记实际已装组件")
    if not isinstance(candidates, list) or not candidates or not all(isinstance(v, str) and v.strip() for v in candidates):
        raise ValueError("基础清单 technology_route.candidate_not_integrated 必须列出未集成候选")
    stack = route.get("target_stack")
    if not isinstance(stack, dict) or tuple(stack.keys()) != REQUIRED_STACK_CATEGORIES:
        raise ValueError("基础清单目标技术栈九个领域必须完整且顺序固定")
    for category, item in stack.items():
        if not isinstance(item, dict) or not str(item.get("responsibility", "")).strip():
            raise ValueError(f"基础清单技术栈 {category} 缺少职责")
        components = item.get("components")
        if not isinstance(components, list) or not components or not all(isinstance(c, str) and c.strip() for c in components):
            raise ValueError(f"基础清单技术栈 {category} 缺少成熟组件候选")
    acd = route.get("acd")
    if not isinstance(acd, dict):
        raise ValueError("基础清单缺少 ACD 认知内核规范")
    source = acd.get("source")
    if not isinstance(source, dict) or source.get("status") != "preprint" or "10.5281/zenodo.23768604" not in str(source.get("doi", "")):
        raise ValueError("基础清单 ACD 必须如实登记公开预印本来源与 DOI")
    if acd.get("maturity") != "preprint_design_framework_not_off_the_shelf_software":
        raise ValueError("基础清单 ACD 必须标明是预印本设计框架，不是现成成熟软件")
    if acd.get("implementation_status") != "g6_real_use_and_evidence_closed_local_not_full_product":
        raise ValueError("基础清单 ACD 必须如实标明 G6 已按原标准取得真实运行与枢机本人使用/独立复核证据并收口，仍非完整产品/外部认证")
    for field in ("position", "autonomy_contract", "next_engineering_gate"):
        if not isinstance(acd.get(field), str) or not acd[field].strip():
            raise ValueError(f"基础清单 ACD 缺少必需说明：{field}")
    objects = acd.get("core_objects")
    if not isinstance(objects, list) or tuple(item.get("id") for item in objects) != REQUIRED_ACD_OBJECTS:
        raise ValueError("基础清单 ACD 必须完整包含 Goal/TemporalContext/InternalState/Memory/Continuity 五个核心对象")
    for item in objects:
        if not all(str(item.get(k, "")).strip() for k in ("name", "role", "storage_contract", "current_status")):
            raise ValueError(f"基础清单 ACD 对象 {item.get('id')} 记录不完整")
    cycle = acd.get("engineering_cycle")
    if not isinstance(cycle, list) or tuple(item.get("id") for item in cycle) != REQUIRED_ACD_CYCLE:
        raise ValueError("基础清单 ACD 必须完整登记 C01–C08 工程循环")
    for item in cycle:
        if not str(item.get("name", "")).strip() or not str(item.get("description", "")).strip():
            raise ValueError(f"基础清单 ACD 循环 {item.get('id')} 记录不完整")


def foundation_report(path: Path | str = FOUNDATION_FILE) -> dict[str, Any]:
    """返回供 foundation 命令和 doctor 使用的只读摘要（深拷贝，调用者不能改缓存）。"""
    data = load_foundation(path)
    return deepcopy(
        {
            "schema": data["schema"],
            "as_of": data["as_of"],
            "identity": data["identity"],
            "project": data["project"],
            "responsibilities": data["responsibilities"],
            "sister_project": data["sister_project"],
            "invariants": data["invariants"],
            "implemented": data["implemented"],
            "gaps": data["gaps"],
            "technology_route": data["technology_route"],
            "subject_and_asset_boundary": data["subject_and_asset_boundary"],
            "stage_gate_status": data["stage_gate_status"],
            "delivery_claim": "本清单记录枢机完整《枢机》工程范围、三职责、已实现能力与持续边界；G0、G1、G2、G3、G4、G5、G6已按原标准收口。收口不等于完整产品、外部第三方认证或生产高可用，长期使用与后续深化继续按基线推进。",
        }
    )
