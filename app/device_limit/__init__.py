"""Device Limit: per-user cap on the number of distinct client devices, enforced where Marzban can really identify a
device - the subscription endpoint, using the hardware id the client app sends (``x-hwid``).

What this can and cannot do (see README-HYSTERIA2.md, "Device Limit"):
  * Xray protocols (VMess, VLESS, Trojan, Shadowsocks) and Hysteria 2 do not carry any device identifier on the
    proxy connection itself, so the limit is applied when a device fetches/refreshes the subscription. A device that
    never refreshes keeps working with its old config until the subscription is revoked.
  * IP addresses are never used as a device identity.
"""
