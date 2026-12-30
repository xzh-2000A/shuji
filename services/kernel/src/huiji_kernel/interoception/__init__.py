"""G2 内感受与真实资源测量。"""
from __future__ import annotations
from datetime import datetime, timezone
import psutil
from ..models import iso

def sample_resources(now: datetime | None = None) -> dict:
    vm = psutil.virtual_memory()
    proc = psutil.Process()
    return {
        "observed_at": iso(now or datetime.now(timezone.utc)),
        "available_memory_mb": round(vm.available / 1024 / 1024, 2),
        "process_rss_mb": round(proc.memory_info().rss / 1024 / 1024, 2),
        "source": "psutil",
    }
