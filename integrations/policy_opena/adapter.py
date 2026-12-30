"""G3 policy adapters: real OpenFGA (relationship authorization over HTTP) and
real OPA (conditional policy evaluation through the bundled opa executable)."""
from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Mapping

PROJECT_ROOT = Path(__file__).resolve().parents[2]
OPA_EXE = PROJECT_ROOT / "integrations" / "policy_opena" / "vendor" / "opa" / "opa_windows_amd64.exe"
OPA_POLICY_DIR = PROJECT_ROOT / "policies" / "opa"
OPENFGA_MODEL_PATH = PROJECT_ROOT / "policies" / "openfga" / "model.json"


class PolicyBackendError(RuntimeError):
    """Raised when the real OpenFGA/OPA backend fails (never silently allowed)."""


class OpenFgaClient:
    """Minimal real OpenFGA HTTP client (stdlib urllib)."""

    def __init__(self, base_url: str = "http://127.0.0.1:8080", store_name: str = "huiji-g3"):
        self.base_url = base_url.rstrip("/")
        self.store_name = store_name
        self.store_id: str | None = None
        self.model_id: str | None = None

    def _request(self, method: str, path: str, body: Mapping[str, Any] | None = None, timeout: float = 20.0) -> dict[str, Any]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base_url + path, data=data, method=method, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:800]
            raise PolicyBackendError(f"openfga_http_{exc.code}:{method} {path}: {detail}") from exc
        except Exception as exc:
            raise PolicyBackendError(f"openfga_unavailable:{method} {path}: {type(exc).__name__}: {exc}") from exc

    def health(self) -> bool:
        try:
            self._request("GET", "/healthz")
            return True
        except PolicyBackendError:
            return False

    def ensure_store(self) -> str:
        data = self._request("GET", "/stores")
        for store in data.get("stores", []) or []:
            if store.get("name") == self.store_name:
                self.store_id = str(store["id"])
                return self.store_id
        created = self._request("POST", "/stores", {"name": self.store_name})
        self.store_id = str(created["id"])
        return self.store_id

    def write_model(self, model_path: Path = OPENFGA_MODEL_PATH) -> str:
        if not self.store_id:
            self.ensure_store()
        model = json.loads(model_path.read_text(encoding="utf-8"))
        data = self._request("POST", f"/stores/{self.store_id}/authorization-models", model)
        self.model_id = str(data["authorization_model_id"])
        return self.model_id

    def write_tuples(self, tuples: list[dict[str, str]]) -> dict[str, Any]:
        if not self.store_id:
            self.ensure_store()
        return self._request("POST", f"/stores/{self.store_id}/write", {"writes": {"tuple_keys": tuples}})

    def delete_tuples(self, tuples: list[dict[str, str]]) -> dict[str, Any]:
        if not self.store_id:
            self.ensure_store()
        return self._request("POST", f"/stores/{self.store_id}/write", {"deletes": {"tuple_keys": tuples}})

    def read_tuples(self, page_size: int = 100) -> list[dict[str, Any]]:
        if not self.store_id:
            self.ensure_store()
        data = self._request("POST", f"/stores/{self.store_id}/read", {"page_size": page_size})
        return list(data.get("tuples", []) or [])

    def check(self, user: str, relation: str, obj: str) -> bool:
        if not self.store_id or not self.model_id:
            raise PolicyBackendError("openfga_model_not_initialised")
        body: dict[str, Any] = {"tuple_key": {"user": user, "relation": relation, "object": obj}, "authorization_model_id": self.model_id}
        data = self._request("POST", f"/stores/{self.store_id}/check", body)
        return bool(data.get("allowed"))


class OpaClient:
    """Real OPA policy evaluation through the vendored native opa executable."""

    def __init__(self, opa_exe: Path = OPA_EXE, policy_dir: Path = OPA_POLICY_DIR):
        self.opa_exe = Path(opa_exe)
        self.policy_dir = Path(policy_dir)

    def version(self) -> dict[str, Any]:
        if not self.opa_exe.exists():
            raise PolicyBackendError(f"opa_executable_missing:{self.opa_exe}")
        proc = subprocess.run([str(self.opa_exe), "version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        if proc.returncode != 0:
            raise PolicyBackendError(f"opa_version_failed:{proc.stderr[:300]}")
        info: dict[str, Any] = {}
        for line in proc.stdout.splitlines():
            if ":" not in line:
                continue
            key, _, value = line.partition(":")
            key = key.strip().lower().replace(" ", "_")
            if key == "version":
                info["version"] = value.strip()
            elif key:
                info[key] = value.strip()
        if "version" not in info:
            info["version"] = proc.stdout.strip()[:120]
        info["raw"] = proc.stdout.strip()
        return info

    def evaluate(self, input_doc: Mapping[str, Any], query: str = "data.huiji.authz.decision", timeout: float = 20.0) -> dict[str, Any]:
        if not self.opa_exe.exists():
            raise PolicyBackendError(f"opa_executable_missing:{self.opa_exe}")
        if not self.policy_dir.exists():
            raise PolicyBackendError(f"opa_policy_dir_missing:{self.policy_dir}")
        proc = subprocess.run(
            [str(self.opa_exe), "eval", "--format=json", "--stdin-input", "--data", str(self.policy_dir), query],
            input=json.dumps(input_doc, ensure_ascii=False, default=str),
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
        if proc.returncode != 0:
            raise PolicyBackendError(f"opa_eval_failed:{proc.stderr[:600]}")
        try:
            parsed = json.loads(proc.stdout)
            value = parsed["result"][0]["expressions"][0]["value"]
        except Exception as exc:
            raise PolicyBackendError(f"opa_eval_unparseable:{proc.stdout[:400]}") from exc
        return dict(value)


class PolicyEngine:
    """OpenFGA relationship check + OPA conditional policy over one action intent."""

    def __init__(self, fga: OpenFgaClient | None = None, opa: OpaClient | None = None, *, project_root: Path = PROJECT_ROOT):
        self.fga = fga or OpenFgaClient(
            base_url=os.environ.get("HUIJI_G3_OPENFGA_URL", "http://127.0.0.1:8080"),
            store_name=os.environ.get("HUIJI_G3_OPENFGA_STORE", "huiji-g3"),
        )
        self.opa = opa or OpaClient(Path(project_root) / "integrations" / "policy_opena" / "vendor" / "opa" / "opa_windows_amd64.exe", Path(project_root) / "policies" / "opa")
        self._version: dict[str, Any] | None = None

    def initialize(self) -> dict[str, Any]:
        """Ensure real OpenFGA store + authorization model exist, and OPA is runnable."""
        store_id = self.fga.ensure_store()
        model_id = self.fga.write_model()
        opa_version = self.opa.version()
        self._version = {"openfga_store_id": store_id, "openfga_model_id": model_id, "openfga_url": self.fga.base_url, "opa_version": opa_version}
        return self._version

    def version_brief(self) -> dict[str, Any]:
        if self._version is None:
            return {"openfga_model_id": self.fga.model_id, "openfga_store_id": self.fga.store_id, "openfga_url": self.fga.base_url}
        v = self._version.get("opa_version", {})
        return {
            "openfga_store_id": self.fga.store_id,
            "openfga_model_id": self.fga.model_id,
            "openfga_url": self.fga.base_url,
            "opa_version": v.get("version") if isinstance(v, dict) else None,
            "opa_policy_dir": str(self.opa.policy_dir),
        }

    @staticmethod
    def _fga_user(subject_id: str) -> str:
        """OpenFGA object ids cannot contain ':' (reserved as type separator).

        The canonical subject key self:huiji maps to the OpenFGA user object
        user:self__huiji; the original subject_id is kept unchanged in policy
        input, events and receipts.
        """
        return "user:" + subject_id.replace(":", "__")

    def grant_relation(self, subject_id: str, action_id: str) -> dict[str, str]:
        tuple_key = {"user": self._fga_user(subject_id), "relation": "can_execute", "object": f"action:{action_id}"}
        self.fga.write_tuples([tuple_key])
        return tuple_key

    def revoke_relation(self, subject_id: str, action_id: str) -> dict[str, str]:
        tuple_key = {"user": self._fga_user(subject_id), "relation": "can_execute", "object": f"action:{action_id}"}
        self.fga.delete_tuples([tuple_key])
        return tuple_key

    def check_relation(self, subject_id: str, action_id: str) -> dict[str, Any]:
        obj = f"action:{action_id}"
        fga_user = self._fga_user(subject_id)
        allowed = self.fga.check(fga_user, "can_execute", obj)
        return {"allowed": allowed, "user": fga_user, "subject_id": subject_id, "relation": "can_execute", "object": obj, "backend": "openfga", "store_id": self.fga.store_id, "authorization_model_id": self.fga.model_id}

    def evaluate(self, *, subject_id: str, action_id: str, purpose: str, expires_at: str | None, revoked: bool, risk: str) -> dict[str, Any]:
        relation = self.check_relation(subject_id, action_id)
        input_doc = {
            "relation": {"allowed": relation["allowed"]},
            "subject_id": subject_id,
            "purpose": purpose,
            "expires_at": expires_at,
            "revoked": bool(revoked),
            "risk": risk,
        }
        decision = self.opa.evaluate(input_doc)
        return {
            "effect": decision.get("effect", "deny"),
            "reasons": list(decision.get("reasons", ["no_matching_rule"])),
            "conditions": list(decision.get("conditions", [])),
            "policy_version": decision.get("policy_version", "huiji.g3.opa.v1"),
            "relation": relation,
            "input": input_doc,
            "backend": self.version_brief(),
        }


__all__ = [
    "OPA_EXE",
    "OPA_POLICY_DIR",
    "OPENFGA_MODEL_PATH",
    "OpenFgaClient",
    "OpaClient",
    "PolicyBackendError",
    "PolicyEngine",
]
