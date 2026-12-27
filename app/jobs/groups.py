from app import logger

try:                                    # warm the global-branding cache so serialisation never needs a database round-trip
    from app.groups import service as _groups
    _groups.load_global()
except Exception:                       # table not migrated yet: global_branding() retries lazily
    logger.debug("groups: global branding not loaded yet")
