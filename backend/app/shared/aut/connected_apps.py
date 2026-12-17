"""The application under test that is connected to each project.

A project can save the address and QA admin login of its application's testing API. Every
component that runs live tests asks ``connected_adapter_for_project(project_id)`` for the target:
it returns an adapter for the saved application, or ``None`` when the project has nothing saved,
in which case the caller keeps using NexaCart as configured in ``backend/.env``.

The login is stored in ``backend/.local/connected_apps.json`` on this machine only. It is not
written to the shared database and the folder is git-ignored, the same as ``.env``.

The testing API contract is described in ``backend/docs/connecting_an_app.md``.
"""

import json
import os
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.config import get_settings
from app.shared.aut.nexacart import NexaCartHarnessClient
from app.shared.projects.connection_service import validate_target_safety

NEXACART_APP_NAME = "NexaCart"
# Agent tools that identify NexaCart, which predates the self-description in the contract.
_NEXACART_TOOLS = frozenset({"cancel_order", "refund_order", "checkout"})
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_lock = threading.Lock()


class AppDescriptionError(ValueError):
    """The application's description of itself is missing or malformed."""


@dataclass(frozen=True)
class AppConnection:
    base_url: str
    admin_email: str
    admin_password: str
    app_name: str


def _store_path() -> Path:
    override = os.environ.get("CONNECTED_APPS_FILE", "").strip()
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[3] / ".local" / "connected_apps.json"


def _read_all() -> dict[str, Any]:
    path = _store_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        # Failing loudly matters: treating this as "nothing saved" would run tests on NexaCart.
        raise RuntimeError(f"The saved app connections file {path} cannot be read: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"The saved app connections file {path} is not a JSON object.")
    return data


def _write_all(data: dict[str, Any]) -> None:
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temp, path)


def get_connection(project_id: str) -> AppConnection | None:
    with _lock:
        entry = _read_all().get(project_id)
    if not entry:
        return None
    return AppConnection(
        base_url=entry["base_url"],
        admin_email=entry["admin_email"],
        admin_password=entry["admin_password"],
        app_name=entry["app_name"],
    )


def save_connection(project_id: str, connection: AppConnection) -> None:
    with _lock:
        data = _read_all()
        data[project_id] = asdict(connection)
        _write_all(data)


def delete_connection(project_id: str) -> None:
    with _lock:
        data = _read_all()
        if data.pop(project_id, None) is not None:
            _write_all(data)


def check_address(base_url: str) -> str:
    """Return the normalised testing API address, or raise ValueError with the reason."""
    trimmed = (base_url or "").strip().rstrip("/")
    parsed = urlparse(trimmed)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("The address must start with http:// or https:// and include a host.")
    if parsed.username or parsed.password:
        raise ValueError("Do not put the login in the address; use the email and password fields.")
    if parsed.query or parsed.fragment:
        raise ValueError("The address must not contain '?' or '#'.")
    if parsed.hostname.lower() in _LOOPBACK_HOSTS:
        return trimmed
    safe, error, _ = validate_target_safety(trimmed)
    if not safe:
        raise ValueError(error or "This address is not allowed.")
    return trimmed


def client_for(connection: AppConnection) -> NexaCartHarnessClient:
    return NexaCartHarnessClient(
        base_url=connection.base_url,
        admin_email=connection.admin_email,
        admin_password=connection.admin_password,
        agent_run_timeout_seconds=get_settings().nexacart_agent_run_timeout_seconds,
        app_name=connection.app_name,
    )


def connected_adapter_for_project(project_id: str):
    """Live target adapter for the project's saved application, or None if none is saved."""
    from app.shared.integration.adapters import LiveNexaCartTargetAdapter

    connection = get_connection(project_id)
    if connection is None:
        return None
    return LiveNexaCartTargetAdapter(client=client_for(connection), app_name=connection.app_name)


def target_app_name(project_id: str) -> str:
    """Name of the application that live tests of this project run against. No network access."""
    connection = get_connection(project_id)
    return connection.app_name if connection else NEXACART_APP_NAME


def workflow_description(capabilities: dict[str, Any]) -> dict[str, Any] | None:
    """The app's ``workflowTesting`` self-description, validated; None if it does not have one."""
    raw = capabilities.get("workflowTesting")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise AppDescriptionError("'workflowTesting' must be a JSON object.")

    name = raw.get("applicationName")
    if not isinstance(name, str) or not name.strip():
        raise AppDescriptionError("'workflowTesting.applicationName' must be a non-empty string.")

    record_keys = raw.get("recordKeys") or []
    if not isinstance(record_keys, list) or not all(isinstance(k, str) and k for k in record_keys):
        raise AppDescriptionError("'workflowTesting.recordKeys' must be a list of field names.")

    state = raw.get("stateFields")
    if not isinstance(state, list) or not state:
        raise AppDescriptionError("'workflowTesting.stateFields' must be a non-empty list.")
    for item in state:
        fields = item.get("fields") if isinstance(item, dict) else None
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("entity"), str)
            or not item["entity"]
            or not isinstance(fields, list)
            or not fields
            or not all(isinstance(f, str) and f for f in fields)
        ):
            raise AppDescriptionError(
                "Each entry of 'workflowTesting.stateFields' needs 'entity' and a list of 'fields'."
            )

    test_data = raw.get("testData")
    if not isinstance(test_data, list) or not test_data:
        raise AppDescriptionError("'workflowTesting.testData' must be a non-empty list.")
    seen: set[str] = set()
    for item in test_data:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("id"), str)
            or not item["id"]
            or not isinstance(item.get("description"), str)
            or not item["description"]
            or not isinstance(item.get("fixture"), dict)
        ):
            raise AppDescriptionError(
                "Each entry of 'workflowTesting.testData' needs 'id', 'description' and a 'fixture' object."
            )
        if item["id"] in seen:
            raise AppDescriptionError(f"Test data id '{item['id']}' is listed twice.")
        seen.add(item["id"])

    domain = raw.get("domain")
    return {
        "application_name": name.strip(),
        "domain": domain if isinstance(domain, str) and domain else "custom",
        "record_keys": list(record_keys),
        "state_fields": state,
        "test_data": test_data,
    }


def looks_like_nexacart(capabilities: dict[str, Any]) -> bool:
    names = {t.get("name") for t in capabilities.get("tools") or [] if isinstance(t, dict)}
    return _NEXACART_TOOLS <= names
