"""FAtiMA 官方 EmotionalAppraisal 引擎的隔离适配。

简单模式 `appraise(signal)` 保持 G0 基线行为；`step(signal, prior, elapsed_ticks)`
在同一真实引擎状态上先按真实经过时间衰减上一状态，再评价新信号，
使情绪强度与心境跨周期连续并真实衰减。
"""
from __future__ import annotations
from pathlib import Path
import json
import subprocess
import uuid
import zipfile

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class FatimaAdapter:
    def __init__(self, project_root: Path = PROJECT_ROOT) -> None:
        self.root = project_root
        self.zip_path = self.root / "integrations" / "affect_fatima" / "vendor" / "FAtiMA-Engine.zip"
        self.engine_dir = self.root / ".local" / "g2" / "fatima" / "engine"
        self.script = self.root / "integrations" / "affect_fatima" / "invoke_fatima.ps1"
        self.runtime_dir = self.root / ".local" / "g2" / "fatima" / "runtime"

    def _ensure_engine(self) -> None:
        target = self.engine_dir / "FAtiMA-Engine" / "netstandard2.0" / "EmotionalAppraisal.dll"
        if target.is_file():
            return
        if not self.zip_path.is_file():
            raise FileNotFoundError(f"FAtiMA engine archive missing: {self.zip_path}")
        self.engine_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(self.zip_path) as z:
            z.extractall(self.engine_dir)

    @staticmethod
    def _run(script: Path, args: list[str]) -> dict:
        proc = subprocess.run(["pwsh", "-NoProfile", "-File", str(script), *args], capture_output=True, text=True, encoding="utf-8", timeout=90)
        if proc.returncode != 0:
            raise RuntimeError(f"FAtiMA appraisal failed rc={proc.returncode}: {proc.stderr.strip()}")
        lines = [x for x in proc.stdout.splitlines() if x.strip()]
        if not lines:
            raise RuntimeError("FAtiMA returned no output")
        return json.loads(lines[-1])

    def appraise(self, signal: str) -> dict:
        if signal not in {"progress", "threat", "neutral"}:
            raise ValueError("signal must be progress, threat or neutral")
        self._ensure_engine()
        return self._run(self.script, ["-Signal", signal])

    def step(self, signal: str, prior: dict | None = None, elapsed_ticks: int = 0) -> dict:
        """Run real FAtiMA decay on the prior affect snapshot, then appraise `signal`."""
        if signal not in {"progress", "threat", "neutral"}:
            raise ValueError("signal must be progress, threat or neutral")
        self._ensure_engine()
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        path = self.runtime_dir / f"step-{uuid.uuid4().hex}.json"
        payload = {"signal": signal, "prior": prior, "elapsed_ticks": int(max(0, elapsed_ticks))}
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        try:
            result = self._run(self.script, ["-InputFile", str(path)])
        finally:
            path.unlink(missing_ok=True)
        if result.get("signal") != signal:
            raise RuntimeError(f"FAtiMA step returned unexpected signal: {result.get('signal')}")
        return result
