"""Order of the host groups (inbound tags plus the "Hysteria2" group) as the operator arranged them on the Hosts screen.

It decides the order of the entries in every subscription format, so moving a group up or down no longer needs an edit of the
core JSON. Groups that are not in the saved order keep the order of the core JSON, after the arranged ones."""
import time
from typing import List

KEY = "hosts_order"
H2 = "Hysteria2"
_cache = {"at": 0.0, "order": []}


def get_order() -> List[str]:
    if time.monotonic() - _cache["at"] < 5:
        return list(_cache["order"])
    try:
        from app.db import GetDB
        from app.db.models import PanelSetting
        with GetDB() as db:
            row = db.get(PanelSetting, KEY)
            order = list((row.value or {}).get("order", [])) if row else []
    except Exception:
        order = []
    _cache.update(at=time.monotonic(), order=order)
    return list(order)


def set_order(order: List[str]) -> List[str]:
    clean = [t for t in dict.fromkeys(str(x) for x in order if x)][:500]
    from app.db import GetDB
    from app.db.models import PanelSetting
    with GetDB() as db:
        row = db.get(PanelSetting, KEY)
        if row is None:
            db.add(PanelSetting(key=KEY, value={"order": clean}))
        else:
            row.value = {"order": clean}
        db.commit()
    _cache.update(at=0.0)
    return clean


def position(tag: str, order: List[str], json_index: dict) -> tuple:
    """Sort key: arranged groups first (by their position), the rest by their place in the core JSON."""
    if tag in order:
        return (0, order.index(tag), 0)
    return (1, 0, json_index.get(tag, 10 ** 9))
