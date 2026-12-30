"""G5 复现包自带的离线核验入口，仅使用标准库与解压包内的文件。

解压复现包 ``bundle.zip`` 后，在解压目录执行清单登记的命令::

    python -m reproduction_runner verify --pack manifest.json

它先核对包内文件摘要与数据切点，再按清单 ``reproduction.mode`` 回放或重算。
默认 ``recompute`` 要求重算结果与记录结果一致；``new_run`` 只报告独立重算
差异，不改写研究账本（入账仍由 ResearchService.verify_reproduction 完成）。
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, Sequence

MODES = ("record_replay", "recompute", "new_run")


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _safe_path(root: Path, name: str) -> Path:
    target = (root / name).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"artifact path escapes pack root: {name}") from exc
    return target


def _integrity(root: Path, manifest: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    problems: list[str] = []
    artifact_ok = True
    cutpoint_ok = True
    recorded = manifest.get("artifact_digests")
    pack_files = manifest.get("pack_files")
    if not isinstance(recorded, dict) or not isinstance(pack_files, list):
        problems.append("manifest_missing_artifact_index")
        recorded = {}
        pack_files = []
    elif set(pack_files) != set(recorded) | {"manifest.json"}:
        problems.append("pack_files_index_mismatch")
        artifact_ok = False
    for name, expected in recorded.items():
        try:
            path = _safe_path(root, str(name))
            if not path.is_file():
                problems.append(f"missing_artifact:{name}")
                artifact_ok = False
            elif _sha256_file(path) != expected:
                problems.append(f"digest_mismatch:{name}")
                artifact_ok = False
        except (OSError, ValueError) as exc:
            problems.append(f"unreadable_artifact:{name}:{exc}")
            artifact_ok = False
    cut: dict[str, Any] = {}
    try:
        cut = json.loads(_safe_path(root, "data/cutpoint.json").read_text(encoding="utf-8"))
        if not isinstance(cut.get("records"), list):
            raise ValueError("cutpoint records are not a list")
        computed = _digest(cut["records"])
        expected = ((manifest.get("cutpoint") or {}).get("digest"))
        if computed != cut.get("digest") or computed != expected:
            cutpoint_ok = False
            problems.append("cutpoint_digest_mismatch")
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        cutpoint_ok = False
        problems.append(f"cutpoint_unreadable:{exc}")
    return {
        "artifact_ok": artifact_ok,
        "cutpoint_ok": cutpoint_ok,
        "problems": problems,
    }, cut


def _load_analyze(root: Path):
    source = _safe_path(root, "code/analysis.py")
    spec = importlib.util.spec_from_file_location("_huiji_pack_analysis", source)
    if spec is None or spec.loader is None:
        raise RuntimeError("unable to load bundled code/analysis.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.analyze_materials


def verify_pack(manifest_path: str | Path, mode: str | None = None) -> tuple[dict[str, Any], bool]:
    manifest_file = Path(manifest_path).resolve()
    root = manifest_file.parent
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    run = manifest["run"]
    original_result = run["result"]
    original_digest = run["output_digest"]
    selected = mode or str((manifest.get("reproduction") or {}).get("mode") or "recompute")
    if selected not in MODES:
        raise ValueError(f"unsupported reproduction mode: {selected!r}")
    integrity, cut = _integrity(root, manifest)
    recorded_digest = _digest(original_result)
    if recorded_digest != original_digest:
        integrity["problems"].append("recorded_result_digest_mismatch")
    params = dict(run["parameters"])
    difference: dict[str, Any] = {}
    if selected == "record_replay":
        result = original_result
        result_digest = recorded_digest
        matches = result_digest == original_digest
        difference = {"replayed_from_artifact": True, "result_artifact_sha256": (manifest.get("artifact_digests") or {}).get("result.json")}
    else:
        run_params = dict(params)
        if selected == "new_run":
            run_params["seed"] = int(run_params.get("seed", 0)) + 1
        analyze = _load_analyze(root)
        result = analyze(
            cut["records"],
            permutations=int(run_params.get("permutations", 2000)),
            seed=int(run_params.get("seed", 20261226)),
            alpha=float(run_params.get("alpha", 0.05)),
            condition=str(run_params.get("condition", "mean_length")),
        )
        result_digest = _digest(result)
        matches = result_digest == original_digest
        changed = sorted(k for k in sorted(set(result) | set(original_result)) if result.get(k) != original_result.get(k))
        difference = {"original_output_digest": original_digest, "new_output_digest": result_digest, "changed_fields": changed, "parameters": run_params, "mode": selected}
        if selected == "new_run":
            difference.update({"recorded_as_new_run": False, "note": "CLI does not write the research ledger; use ResearchService.verify_reproduction(..., mode='new_run') to record a new run."})
    integrity_ok = not integrity["problems"]
    if selected == "new_run":
        ok = integrity_ok
    else:
        ok = integrity_ok and matches
    report: dict[str, Any] = {
        "ok": ok,
        "mode": selected,
        "pack_id": manifest.get("pack_id"),
        "format": manifest.get("format"),
        "integrity": integrity,
        "original_output_digest": original_digest,
        "output_digest": result_digest,
        "matches": matches,
        "difference": difference,
        "parameters": run_params if selected != "record_replay" else params,
        "result": result,
    }
    return report, ok


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="reproduction_runner", description="Verify a extracted Huiji G5 reproduction pack offline.")
    commands = parser.add_subparsers(dest="command", required=True)
    verify = commands.add_parser("verify", help="verify artifact integrity and replay/recompute the recorded analysis")
    verify.add_argument("--pack", default="manifest.json", help="path to the extracted pack manifest (default: manifest.json)")
    verify.add_argument("--mode", choices=MODES, default=None, help="override manifest reproduction.mode (default: use manifest)")
    args = parser.parse_args(argv)
    try:
        report, ok = verify_pack(args.pack, args.mode)
    except Exception as exc:  # report machine-readable failure, never pretend verification succeeded
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False, sort_keys=True, indent=2))
        return 1
    print(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
