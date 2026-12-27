from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.autocert import manager
from app.models.admin import Admin
from app.utils import responses

router = APIRouter(tags=["Certificates"], prefix="/api/certs", responses={401: responses._401, 403: responses._403})


class DetectBody(BaseModel):
    config: dict


class RequestBody(BaseModel):
    domains: List[str] = Field(..., min_length=1, max_length=20)
    force: bool = False


class SettingsBody(BaseModel):
    enabled: Optional[bool] = None
    retention_days: Optional[int] = Field(None, ge=0, le=365)
    renew_before_days: Optional[int] = Field(None, ge=5, le=60)
    email: Optional[str] = Field(None, max_length=200)
    staging: Optional[bool] = None


class PinBody(BaseModel):
    pinned: bool


def _bad(exc: Exception, code: int = 400):
    raise HTTPException(status_code=code, detail=str(exc))


@router.get("")
def get_certs(admin: Admin = Depends(Admin.check_sudo_admin)):
    """Settings, every managed domain (state, expiry, who uses it, last error) and whether TCP 80 is free."""
    return manager.overview()


@router.post("/detect")
def detect_domains(body: DetectBody, admin: Admin = Depends(Admin.check_sudo_admin)):
    """Domains an (unsaved) core JSON asks an automatic certificate for: TLS inbounds with a serverName and no
    certificate files. Used by the editor to offer them without saving first."""
    known = {r["domain"]: r for r in manager.overview()["domains"]}
    out = {}
    for item in manager.detect(body.config):
        d = out.setdefault(item["domain"], {"domain": item["domain"], "inbounds": [], "state": "new"})
        d["inbounds"].append(item["tag"])
        if item["domain"] in known:
            d["state"] = known[item["domain"]]["state"]
    return {"detected": list(out.values())}


@router.post("/request")
def request_certs(body: RequestBody, admin: Admin = Depends(Admin.check_sudo_admin)):
    """Register domains and obtain their certificates in the background (also usable before the domain is in the JSON)."""
    try:
        manager.request(body.domains, source="manual", force=body.force)
    except ValueError as exc:
        _bad(exc, 422)
    return manager.overview()


@router.post("/{domain}/renew")
def renew(domain: str, admin: Admin = Depends(Admin.check_sudo_admin)):
    try:
        manager.request([domain], force=True)
    except ValueError as exc:
        _bad(exc, 422)
    return manager.overview()


@router.put("/settings")
def put_settings(body: SettingsBody, admin: Admin = Depends(Admin.check_sudo_admin)):
    try:
        manager.update_settings(body.dict(exclude_none=True))
    except ValueError as exc:
        _bad(exc, 422)
    return manager.overview()


@router.put("/{domain}")
def pin(domain: str, body: PinBody, admin: Admin = Depends(Admin.check_sudo_admin)):
    """Keep a certificate even when no inbound uses it."""
    try:
        manager.set_pinned(domain, body.pinned)
    except ValueError as exc:
        _bad(exc, 404)
    return manager.overview()


@router.delete("/{domain}")
def delete_cert(domain: str, admin: Admin = Depends(Admin.check_sudo_admin)):
    try:
        manager.delete(domain)
    except ValueError as exc:
        _bad(exc, 409)
    return manager.overview()


@router.post("/maintenance")
def run_maintenance(admin: Admin = Depends(Admin.check_sudo_admin)):
    """Run the daily renew / clean-up pass now."""
    return manager.maintenance()
