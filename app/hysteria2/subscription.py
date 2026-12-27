"""Injects Hysteria 2 entries into the subscription generators (v2ray links, Clash.Meta, sing-box).

One entry per active Hysteria 2 host. Formats that cannot express Hysteria 2 (plain Clash, Outline, v2ray-json) simply
skip it.
"""
import logging
import time

from . import hosts as hostmod, links, store

log = logging.getLogger("uvicorn.error")


def inject(conf, proxies: dict, format_variables: dict) -> None:
    from app.models.proxy import ProxyTypes
    from app.subscription.clash import ClashMetaConfiguration
    from app.subscription.singbox import SingBoxConfiguration
    from app.subscription.v2ray import V2rayShareLink

    settings_for_user = proxies.get(ProxyTypes.Hysteria2)
    if not settings_for_user:
        return
    try:
        entries = _entries()
    except Exception as exc:  # a broken settings row must never break subscriptions
        log.error("hysteria2: cannot load settings for subscription: %s", exc)
        return
    if not entries:
        return

    secret = getattr(settings_for_user, "password", None) or settings_for_user.get("password")
    for host, eff in entries:
        try:
            remark = host.remark.format_map(_SafeDict(format_variables))
        except (ValueError, IndexError, AttributeError, KeyError):
            remark = host.remark               # an unbalanced "{" in one host name must not hide Hysteria 2 from everybody
        try:
            from app.subscription.share import apply_remark_template
            remark = apply_remark_template(remark, format_variables)
        except Exception:
            pass

        try:
            if isinstance(conf, V2rayShareLink):
                conf.links.append(links.build_link(secret, eff, remark))
            elif isinstance(conf, ClashMetaConfiguration):
                node = links.clash_meta_node(secret, eff, conf._remark_validation(remark))
                if node:
                    conf.data["proxies"].append(node)
                    conf.proxy_remarks.append(node["name"])
            elif isinstance(conf, SingBoxConfiguration):
                out = links.singbox_outbound(secret, eff, conf._remark_validation(remark))
                if out:
                    conf.add_outbound(out)
                    conf.proxy_remarks.append(out["tag"])
        except Exception as exc:  # one broken host must not hide the others
            log.error("hysteria2: host %s skipped in subscription: %s", host.id, exc)


_cache = {"key": None, "entries": []}


def _entries():
    """Host entries for links; rebuilt only when the settings changed (every subscription fetch asks)."""
    key = (store.stamp(), int(time.time() // 5))
    if _cache["key"] != key:
        s = store.load_settings()
        _cache["entries"] = hostmod.client_entries(s) if s.enabled else []
        _cache["key"] = key
    return _cache["entries"]


class _SafeDict(dict):
    def __missing__(self, key):
        return "{" + key + "}"
