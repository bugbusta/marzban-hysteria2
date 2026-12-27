import re
from distutils.version import LooseVersion

from fastapi import APIRouter, Depends, Header, Path, Request, Response
from fastapi.responses import HTMLResponse

from app.db import Session, crud, get_db
from app.dependencies import get_validated_sub, validate_dates
from app.device_limit import service as device_service
from app.routers.device_limit import client_ip
from app.models.user import SubscriptionUserResponse, UserResponse
from app.subscription import happ
from app.subscription.share import encode_title, generate_subscription, setup_format_variables
from app.templates import render_template
from config import (
    SUBSCRIPTION_PAGE_TEMPLATE,
    USE_CUSTOM_JSON_DEFAULT,
    USE_CUSTOM_JSON_FOR_HAPP,
    USE_CUSTOM_JSON_FOR_STREISAND,
    USE_CUSTOM_JSON_FOR_V2RAYN,
    USE_CUSTOM_JSON_FOR_V2RAYNG,
    XRAY_SUBSCRIPTION_PATH,
)

client_config = {
    "clash-meta": {"config_format": "clash-meta", "media_type": "text/yaml", "as_base64": False, "reverse": False},
    "sing-box": {"config_format": "sing-box", "media_type": "application/json", "as_base64": False, "reverse": False},
    "clash": {"config_format": "clash", "media_type": "text/yaml", "as_base64": False, "reverse": False},
    "v2ray": {"config_format": "v2ray", "media_type": "text/plain", "as_base64": True, "reverse": False},
    "outline": {"config_format": "outline", "media_type": "application/json", "as_base64": False, "reverse": False},
    "v2ray-json": {"config_format": "v2ray-json", "media_type": "application/json", "as_base64": False,
                   "reverse": False}
}

router = APIRouter(tags=['Subscription'], prefix=f'/{XRAY_SUBSCRIPTION_PATH}')


def branding_headers(user: UserResponse) -> dict:
    """Title / announcement / support link / update interval for this user: group > global > environment. An empty value
    (or 0 for the interval) removes the header, so the text can be hidden per group or everywhere."""
    from app.groups import service as groups
    grp = None
    if user.group_name or user.group_branding:
        from app.db.models import UserGroup
        grp = UserGroup(name=user.group_name or "", branding=user.group_branding)
    b = groups.effective_branding(grp, groups.global_branding())
    h = {}
    variables = []

    def person(text: str) -> str:
        """{USERNAME} {GROUP} {DAYS_LEFT} ... in the title / announcement, filled per user (computed only when used)."""
        if not text or "{" not in text:
            return text
        if not variables:
            variables.append(setup_format_variables(user.__dict__))
        return happ.personalize(text, variables[0])

    if b["support_url"]:
        h["support-url"] = b["support_url"]
    if b["web_page_url"]:
        h["profile-web-page-url"] = b["web_page_url"]
    if b["title"]:
        h["profile-title"] = encode_title(person(b["title"]))
    if str(b["update_interval"] or "0") not in ("0", ""):
        try:
            iv = float(b["update_interval"])
            h["profile-update-interval"] = str(int(iv)) if iv == int(iv) else f"{iv:.4f}".rstrip("0").rstrip(".")
        except (TypeError, ValueError):
            h["profile-update-interval"] = str(b["update_interval"])
    if b["announce"]:
        import base64
        h["announce"] = "base64:" + base64.b64encode(person(b["announce"]).encode()).decode()
    return h


def get_subscription_user_info(user: UserResponse) -> dict:
    """Retrieve user subscription information including upload, download, total data, and expiry."""
    return {
        "upload": 0,
        "download": user.used_traffic,
        "total": user.data_limit if user.data_limit is not None else 0,
        "expire": user.expire if user.expire is not None else 0,
    }


@router.get("/{token}/")
@router.get("/{token}", include_in_schema=False)
def user_subscription(
    request: Request,
    db: Session = Depends(get_db),
    dbuser: UserResponse = Depends(get_validated_sub),
    user_agent: str = Header(default="")
):
    """Provides a subscription link based on the user agent (Clash, V2Ray, etc.)."""
    user: UserResponse = UserResponse.model_validate(dbuser)

    accept_header = request.headers.get("Accept", "")
    if "text/html" in accept_header:
        ds = device_service.get_settings()
        lim = user.device_limit_effective or 0
        if device_service.is_strict() or (ds.enabled and ds.count_by != "hwid" and lim > 0 and (user.device_count or 0) >= lim):
            user.links = []  # strict mode, or an IP-counted user whose limit is full: the page must not print configs
        return HTMLResponse(
            render_template(
                SUBSCRIPTION_PAGE_TEMPLATE,
                {"user": user,
                 "devices": {"enabled": device_service.get_settings().enabled, "count": user.device_count,
                             "limit": user.device_limit_effective}}
            )
        )

    # a request relayed by a verified gateway was already checked there (with the real client address); checking again would
    # register the gateway's own address as a second device in IP mode
    gw_key = request.headers.get("x-gateway-key", "")
    if gw_key and device_service.authenticate_gateway_key(gw_key):
        decision = device_service.ALLOW
    else:
        decision = device_service.check_subscription(db, dbuser, request.headers, client_ip(request))
    if not decision.allowed:
        return Response(content=decision.message, status_code=decision.status, media_type="text/plain",
                        headers=decision.headers)

    crud.update_user_sub(db, dbuser, user_agent)
    response_headers = {
        "content-disposition": f'attachment; filename="{user.username}"',
        "profile-web-page-url": str(request.url),
        "subscription-userinfo": "; ".join(
            f"{key}={val}"
            for key, val in get_subscription_user_info(user).items()
        )
    }
    response_headers.update(branding_headers(user))
    if device_service.get_settings().enabled:
        response_headers["cache-control"] = "no-store, private"  # per-device decision: never share via a cache/CDN

    if re.match(r'^([Cc]lash-verge|[Cc]lash[-\.]?[Mm]eta|[Ff][Ll][Cc]lash|[Mm]ihomo)', user_agent):
        conf = generate_subscription(user=user, config_format="clash-meta", as_base64=False, reverse=False)
        return Response(content=conf, media_type="text/yaml", headers=response_headers)

    elif re.match(r'^([Cc]lash|[Ss]tash)', user_agent):
        conf = generate_subscription(user=user, config_format="clash", as_base64=False, reverse=False)
        return Response(content=conf, media_type="text/yaml", headers=response_headers)

    elif re.match(r'^(SFA|SFI|SFM|SFT|[Kk]aring|[Hh]iddify[Nn]ext)', user_agent):
        conf = generate_subscription(user=user, config_format="sing-box", as_base64=False, reverse=False)
        return Response(content=conf, media_type="application/json", headers=response_headers)

    elif re.match(r'^(SS|SSR|SSD|SSS|Outline|Shadowsocks|SSconf)', user_agent):
        conf = generate_subscription(user=user, config_format="outline", as_base64=False, reverse=False)
        return Response(content=conf, media_type="application/json", headers=response_headers)

    elif (USE_CUSTOM_JSON_DEFAULT or USE_CUSTOM_JSON_FOR_V2RAYN) and re.match(r'^v2rayN/(\d+\.\d+)', user_agent):
        version_str = re.match(r'^v2rayN/(\d+\.\d+)', user_agent).group(1)
        if LooseVersion(version_str) >= LooseVersion("6.40"):
            conf = generate_subscription(user=user, config_format="v2ray-json", as_base64=False, reverse=False)
            return Response(content=conf, media_type="application/json", headers=response_headers)
        else:
            conf = generate_subscription(user=user, config_format="v2ray", as_base64=True, reverse=False)
            return Response(content=conf, media_type="text/plain", headers=response_headers)

    elif (USE_CUSTOM_JSON_DEFAULT or USE_CUSTOM_JSON_FOR_V2RAYNG) and re.match(r'^v2rayNG/(\d+\.\d+\.\d+)', user_agent):
        version_str = re.match(r'^v2rayNG/(\d+\.\d+\.\d+)', user_agent).group(1)
        if LooseVersion(version_str) >= LooseVersion("1.8.29"):
            conf = generate_subscription(user=user, config_format="v2ray-json", as_base64=False, reverse=False)
            return Response(content=conf, media_type="application/json", headers=response_headers)
        elif LooseVersion(version_str) >= LooseVersion("1.8.18"):
            conf = generate_subscription(user=user, config_format="v2ray-json", as_base64=False, reverse=True)
            return Response(content=conf, media_type="application/json", headers=response_headers)
        else:
            conf = generate_subscription(user=user, config_format="v2ray", as_base64=True, reverse=False)
            return Response(content=conf, media_type="text/plain", headers=response_headers)

    elif re.match(r'^[Ss]treisand', user_agent):
        if USE_CUSTOM_JSON_DEFAULT or USE_CUSTOM_JSON_FOR_STREISAND:
            conf = generate_subscription(user=user, config_format="v2ray-json", as_base64=False, reverse=False)
            return Response(content=conf, media_type="application/json", headers=response_headers)
        else:
            conf = generate_subscription(user=user, config_format="v2ray", as_base64=True, reverse=False)
            return Response(content=conf, media_type="text/plain", headers=response_headers)

    elif (USE_CUSTOM_JSON_DEFAULT or USE_CUSTOM_JSON_FOR_HAPP) and not happ.force_links() and re.match(r'^Happ/(\d+\.\d+\.\d+)', user_agent):
        # JSON configs (fragment / noise / mux) stay exactly as they were; only when the operator switches on "force links" in
        # Happ settings does Happ get the link format, because the #providerid line can only travel in it
        version_str = re.match(r'^Happ/(\d+\.\d+\.\d+)', user_agent).group(1)
        if LooseVersion(version_str) >= LooseVersion("1.63.1"):
            conf = generate_subscription(user=user, config_format="v2ray-json", as_base64=False, reverse=False)
            return Response(content=conf, media_type="application/json", headers=response_headers)
        else:
            conf = generate_subscription(user=user, config_format="v2ray", as_base64=True, reverse=False)
            return Response(content=conf, media_type="text/plain", headers=response_headers)



    else:
        conf = generate_subscription(user=user, config_format="v2ray", as_base64=True, reverse=False)
        return Response(content=conf, media_type="text/plain", headers=response_headers)


@router.get("/{token}/info", response_model=SubscriptionUserResponse)
def user_subscription_info(
    request: Request,
    dbuser: UserResponse = Depends(get_validated_sub),
    db: Session = Depends(get_db),
):
    """Retrieves detailed information about the user's subscription."""
    if device_service.get_settings().enabled:
        # /info lists the configs (links): it must not be a way around the device check
        decision = device_service.check_subscription(db, dbuser, request.headers, client_ip(request))
        if not decision.allowed:
            return Response(content=decision.message, status_code=decision.status, media_type="text/plain",
                            headers=decision.headers)
    return dbuser


@router.get("/{token}/usage")
def user_get_usage(
    dbuser: UserResponse = Depends(get_validated_sub),
    start: str = "",
    end: str = "",
    db: Session = Depends(get_db)
):
    """Fetches the usage statistics for the user within a specified date range."""
    start, end = validate_dates(start, end)

    usages = crud.get_user_usages(db, dbuser, start, end)

    return {"usages": usages, "username": dbuser.username}


@router.get("/{token}/{client_type}")
def user_subscription_with_client_type(
    request: Request,
    dbuser: UserResponse = Depends(get_validated_sub),
    client_type: str = Path(..., regex="sing-box|clash-meta|clash|outline|v2ray|v2ray-json"),
    db: Session = Depends(get_db),
    user_agent: str = Header(default="")
):
    """Provides a subscription link based on the specified client type (e.g., Clash, V2Ray)."""
    decision = device_service.check_subscription(db, dbuser, request.headers, client_ip(request))
    if not decision.allowed:
        return Response(content=decision.message, status_code=decision.status, media_type="text/plain",
                        headers=decision.headers)
    user: UserResponse = UserResponse.model_validate(dbuser)

    response_headers = {
        "content-disposition": f'attachment; filename="{user.username}"',
        "profile-web-page-url": str(request.url),
        "subscription-userinfo": "; ".join(
            f"{key}={val}"
            for key, val in get_subscription_user_info(user).items()
        )
    }
    response_headers.update(branding_headers(user))
    if device_service.get_settings().enabled:
        response_headers["cache-control"] = "no-store, private"  # per-device decision: never share via a cache/CDN

    config = client_config.get(client_type)
    conf = generate_subscription(user=user,
                                 config_format=config["config_format"],
                                 as_base64=config["as_base64"],
                                 reverse=config["reverse"])

    return Response(content=conf, media_type=config["media_type"], headers=response_headers)
