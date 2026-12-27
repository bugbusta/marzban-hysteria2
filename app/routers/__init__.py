from fastapi import APIRouter
from . import (
    admin, 
    core, 
    node, 
    subscription, 
    system, 
    user_template, 
    user,
    home,
    hysteria2,
    device_limit,
    maintenance,
    groups,
    certs,
    happ,
    google_api,
)

api_router = APIRouter()

routers = [
    device_limit.sub_router,  # must precede the subscription router (/{token}/{client_type})
    device_limit.router,
    admin.router,
    core.router,
    node.router,
    subscription.router,
    system.router,
    maintenance.router,
    user_template.router,
    user.router,
    home.router,
    hysteria2.router,
    groups.router,
    certs.router,
    happ.router,
    google_api.router,
]

for router in routers:
    api_router.include_router(router)

__all__ = ["api_router"]