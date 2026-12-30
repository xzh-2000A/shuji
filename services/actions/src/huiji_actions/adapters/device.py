"""Device adapter: real local Win32 device state through ctypes (no world mutation)."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
from typing import Any, Mapping

ADAPTER_VERSION = "huiji.device.win32.v1"


class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", wintypes.BYTE),
        ("BatteryFlag", wintypes.BYTE),
        ("BatteryLifePercent", wintypes.BYTE),
        ("SystemStatusFlag", wintypes.BYTE),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def read_device_snapshot() -> dict[str, Any]:
    """Independently read real local power/display state via Win32 APIs."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    status = SYSTEM_POWER_STATUS()
    ok = bool(kernel32.GetSystemPowerStatus(ctypes.byref(status)))
    hdc = user32.GetDC(0)
    try:
        width = int(gdi32.GetDeviceCaps(hdc, 8)) if hdc else None
        height = int(gdi32.GetDeviceCaps(hdc, 10)) if hdc else None
        bpp = int(gdi32.GetDeviceCaps(hdc, 12)) if hdc else None
    finally:
        if hdc:
            user32.ReleaseDC(0, hdc)
    return {
        "observer": "win32.GetSystemPowerStatus+GetDeviceCaps",
        "observed_at": _utcnow_iso(),
        "power": {
            "api_ok": ok,
            "ac_line_status": int(status.ACLineStatus),
            "battery_flag": int(status.BatteryFlag),
            "battery_life_percent": int(status.BatteryLifePercent),
            "system_status_flag": int(status.SystemStatusFlag),
            "battery_life_time_seconds": int(status.BatteryLifeTime),
            "battery_full_life_time_seconds": int(status.BatteryFullLifeTime),
        },
        "display": {
            "horizontal_resolution": width,
            "vertical_resolution": height,
            "bits_per_pixel": bpp,
        },
    }


class DeviceAdapter:
    """Read-only device actions with real Win32 snapshots."""

    name = "device.win32"
    version = ADAPTER_VERSION

    def execute(self, action: Mapping[str, Any], *, timeout: float = 15.0) -> dict[str, Any]:
        del timeout
        snapshot = read_device_snapshot()
        payload = dict(action.get("payload") or action.get("parameters") or {})
        # Optional intent-level prompt to read a specific location: no synthetic values.
        return {
            "source": self.name,
            "adapter": self.name,
            "adapter_version": self.version,
            "stage": "executed",
            "raw_status": "ok",
            "detail": "real Win32 device snapshot read",
            "raw_payload_digest": None,
            "attempt": {"snapshot": snapshot, "requested_location": payload.get("location")},
            "snapshot": snapshot,
        }


__all__ = ["ADAPTER_VERSION", "DeviceAdapter", "read_device_snapshot"]
