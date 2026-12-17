"""Save and check the testing API connection of a project's application.

Component: Shared Projects Workspace
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.shared.auth.dependencies import require_active_user
from app.shared.auth.models import User
from app.shared.aut import connected_apps as apps
from app.shared.projects.service import get_project

router = APIRouter(prefix="/api/v1/projects/{project_id}/testing-api", tags=["Shared Projects"])


class TestingApiRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str = Field(..., min_length=1, max_length=1024)
    admin_email: str = Field(..., min_length=1, max_length=255)
    admin_password: str | None = Field(
        default=None,
        max_length=1024,
        description="Leave empty to keep the saved password (same address and email only).",
    )


class TestingApiResponse(BaseModel):
    configured: bool
    base_url: str | None = None
    admin_email: str | None = None
    app_name: str | None = None
    tools: list[str] = Field(default_factory=list)
    workflow_testing_ready: bool = False
    message: str | None = None


def _inspect(connection: apps.AppConnection) -> dict[str, Any]:
    """Log in and read the capabilities; raises HTTPException with a readable reason."""
    client = apps.client_for(connection)
    ready, reasons = client.check_readiness()
    if not ready:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Could not connect to the testing API: " + " | ".join(reasons),
        )
    try:
        return client.get_capabilities()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Could not read the testing API capabilities: {exc}",
        ) from exc


@router.get("", response_model=TestingApiResponse, summary="Get the project's testing API connection")
def read_testing_api(
    project_id: str,
    current_user: Annotated[User, Depends(require_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> TestingApiResponse:
    get_project(db, current_user, project_id)
    connection = apps.get_connection(project_id)
    if connection is None:
        return TestingApiResponse(configured=False)
    return TestingApiResponse(
        configured=True,
        base_url=connection.base_url,
        admin_email=connection.admin_email,
        app_name=connection.app_name,
    )


@router.put("", response_model=TestingApiResponse, summary="Check and save the testing API connection")
def save_testing_api(
    project_id: str,
    request: TestingApiRequest,
    current_user: Annotated[User, Depends(require_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> TestingApiResponse:
    project = get_project(db, current_user, project_id)
    try:
        base_url = apps.check_address(request.base_url)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    email = request.admin_email.strip()
    password = request.admin_password or ""
    if not password:
        saved = apps.get_connection(project_id)
        # A saved password is only reused for the address and account it was saved for.
        if saved is None or saved.base_url != base_url or saved.admin_email != email:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Enter the password of the testing API admin account.",
            )
        password = saved.admin_password

    draft = apps.AppConnection(
        base_url=base_url, admin_email=email, admin_password=password, app_name=project.name
    )
    capabilities = _inspect(draft)

    message = None
    workflow_ready = False
    app_name = project.name
    try:
        description = apps.workflow_description(capabilities)
    except apps.AppDescriptionError as exc:
        description = None
        message = f"Connected, but the app's workflowTesting description is not valid: {exc}"
    if description is not None:
        app_name = description["application_name"]
        workflow_ready = True
    elif apps.looks_like_nexacart(capabilities):
        app_name = apps.NEXACART_APP_NAME
        workflow_ready = True
    elif message is None:
        message = (
            "Connected, but the app does not describe its state fields and test data "
            "(workflowTesting), so workflow models cannot be built for it yet."
        )

    apps.save_connection(
        project_id,
        apps.AppConnection(
            base_url=base_url, admin_email=email, admin_password=password, app_name=app_name
        ),
    )
    return TestingApiResponse(
        configured=True,
        base_url=base_url,
        admin_email=email,
        app_name=app_name,
        tools=sorted(
            t["name"] for t in capabilities.get("tools") or [] if isinstance(t, dict) and t.get("name")
        ),
        workflow_testing_ready=workflow_ready,
        message=message,
    )


@router.delete("", response_model=TestingApiResponse, summary="Remove the testing API connection")
def remove_testing_api(
    project_id: str,
    current_user: Annotated[User, Depends(require_active_user)],
    db: Annotated[Session, Depends(get_db)],
) -> TestingApiResponse:
    get_project(db, current_user, project_id)
    apps.delete_connection(project_id)
    return TestingApiResponse(configured=False)
