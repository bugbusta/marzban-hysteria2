"""
Marzban panel API istemcisi.
Bot panelle AYNI VPS'te çalıştığı için base_url genelde http://127.0.0.1:PORT olur,
dışarıya hiç açılmasına gerek yoktur (daha güvenli).

Eski (0.6.0 gibi) ve yeni Marzban sürümleri arasında bazı endpoint/alan
isimlendirme farkları olabildiği için, kritik noktalarda fallback denenir.
"""
import base64
import hashlib
import json
import httpx

import rbac
import time

class MarzbanError(Exception):
    pass


class MarzbanNotFound(MarzbanError):
    """Kullanıcı/kaynak 404 döndü."""
    pass


class MarzbanConflict(MarzbanError):
    """Bu ad zaten kullanımda (409) gibi çakışmalar."""
    pass


class _Shared:
    """Bağlantı + token, aynı (adres, kullanıcı, parola) için TÜM istemci örnekleri arasında paylaşılır.
    Eskiden her örnek yeniden giriş yapıyordu (panelde bcrypt ≈ 0,4 sn CPU) ve her istek yeni TLS bağlantısı açıyordu;
    uzun çalışmada panel yükü/ping bundan artıyordu. Şimdi: tek oturum, sürekli (keep-alive) bağlantı, token yeniden kullanılır."""
    def __init__(self):
        self.token = None
        self.token_time = 0.0
        self.client = None
        self.loop = None
        self.login_lock = None


_SHARED: dict = {}


def reset_shared():
    """Ayar (adres/parola) değişince eski oturumları bırak."""
    _SHARED.clear()


class MarzbanClient:
    def __init__(self, base_url: str, username: str, password: str):
        self.base_url = (base_url or "").rstrip("/")
        self.username = username
        self.password = password
        self._s = _SHARED.setdefault((self.base_url, username, password), _Shared())

    # geriye dönük uyumluluk (eski kod _token/_token_time okuyabilir)
    @property
    def _token(self):
        return self._s.token

    def _http(self) -> httpx.AsyncClient:
        import asyncio
        loop = asyncio.get_running_loop()
        s = self._s
        if s.client is None or s.loop is not loop or s.client.is_closed:
            loop_back = self.base_url.startswith(("https://127.0.0.1", "https://localhost"))   # sertifika alan adına verilmiştir
            s.client = httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10), verify=not loop_back,
                                         limits=httpx.Limits(max_keepalive_connections=4, max_connections=8,
                                                             keepalive_expiry=3))
            s.loop = loop
            s.login_lock = asyncio.Lock()
        return s.client

    async def _login(self, force=False):
        if not self.base_url or not self.username or not self.password:
            raise MarzbanError("Marzban URL/ulanyjy ady/parol girizilmedik (⚙️ Sazlamalar -> 🌐 Marzban)")
        client = self._http()
        async with self._s.login_lock:
            if not force and self._s.token and (time.time() - self._s.token_time) < 50 * 60:
                return                                    # başka bir görev az önce giriş yaptı
            try:
                r = await client.post(f"{self.base_url}/api/admin/token",
                                      data={"username": self.username, "password": self.password})
            except httpx.HTTPError as e:
                raise MarzbanError(f"Marzban-a baglanyp bolmady ({type(e).__name__}): {e}")
            if r.status_code != 200:
                raise MarzbanError(f"Marzban girişi başarısız: {r.status_code} {r.text}")
            self._s.token = r.json()["access_token"]
            self._s.token_time = time.time()

    async def _headers(self):
        if not self._s.token or (time.time() - self._s.token_time) > 50 * 60:
            await self._login()
        return {"Authorization": f"Bearer {self._s.token}"}

    async def _request(self, method: str, path: str, params=None, json_body=None, allow_404=False, timeout=None):
        """Ortak istek yardımcısı: token yenileme + 401'de bir kere yeniden deneme + bağlantı kopmasında bir yeniden deneme."""
        rbac.guard_api(method, path, params, json_body)          # yetkisiz çağrı Marzban'a hiç gitmez
        headers = await self._headers()
        client = self._http()
        try:
            try:
                r = await client.request(method, f"{self.base_url}{path}", headers=headers, params=params, json=json_body, **({"timeout": timeout} if timeout else {}))
            except (httpx.RemoteProtocolError, httpx.ReadError, httpx.ConnectError) as e:
                # Sunucuya ulaşmış olabilecek bir POST tekrarlanmaz ("süre ekle" iki kez uygulanırdı). httpx bozuk bağlantıyı
                # kendisi bırakır; ortak istemciyi kapatmak sürmekte olan uzun sorguyu da koparırdı.
                if method.upper() == "POST" and not isinstance(e, httpx.ConnectError):
                    raise
                r = await client.request(method, f"{self.base_url}{path}", headers=headers, params=params, json=json_body, **({"timeout": timeout} if timeout else {}))
            if r.status_code == 401:
                await self._login(force=True)
                headers = await self._headers()
                r = await client.request(method, f"{self.base_url}{path}", headers=headers, params=params, json=json_body, **({"timeout": timeout} if timeout else {}))
        except httpx.HTTPError as e:
            raise MarzbanError(f"Marzban-a baglanyp bolmady ({type(e).__name__}): {e}")
        if r.status_code == 404 and allow_404:
            return None
        if r.status_code == 404:
            raise MarzbanNotFound(f"{method} {path} -> 404 {r.text}")
        if r.status_code == 409:
            raise MarzbanConflict(f"{method} {path} -> 409 {r.text}")
        if r.status_code not in (200, 201):
            raise MarzbanError(f"{method} {path} -> {r.status_code} {r.text}")
        if r.status_code == 204 or not r.content:
            rbac.audit_api(method, path, json_body)
            return {}
        data = r.json()
        rbac.audit_api(method, path, json_body)
        return rbac.filter_response(method, path, data)

    async def _get(self, path, params=None):
        return await self._request("GET", path, params=params)

    # ---------------- Kullanıcı okuma ----------------

    async def load_users_spooled(self, limit: int = 200):
        """Tüm kullanıcılar: küçükse bellekte, büyükse/bellek sıkışıksa diskte (spool.UserSpool) tutulur."""
        import spool
        sp, offset = spool.UserSpool(), 0
        while True:
            data = await self._get("/api/users", params={"offset": offset, "limit": limit, "sort": "created_at"})
            users = data.get("users", data if isinstance(data, list) else [])
            if not users:
                break
            sp.extend(users)
            if len(users) < limit:
                break
            offset += limit
        return sp

    async def list_users(self):
        """Tüm kullanıcıları döndürür. Sayfalama (offset/limit) destekler."""
        results = []
        offset = 0
        limit = 200
        while True:
            data = await self._get("/api/users", params={"offset": offset, "limit": limit, "sort": "created_at"})
            users = data.get("users", data if isinstance(data, list) else [])
            if not users:
                break
            results.extend(users)
            if len(users) < limit:
                break
            offset += limit
        return results

    async def get_user(self, username: str):
        return await self._request("GET", f"/api/user/{username}")

    async def get_user_or_none(self, username: str):
        """Kullanıcı yoksa exception fırlatmak yerine None döndürür
        (yeni kullanıcı adı çakışma kontrolü / var mı testi için)."""
        return await self._request("GET", f"/api/user/{username}", allow_404=True)

    async def get_inbounds(self):
        """Panelde tanımlı tüm inbound'ları protokole göre gruplu döndürür.
        Yeni kullanıcı oluştururken hangi protokol/inbound'lara ekleneceğini
        belirlemek için kullanılır."""
        return await self._get("/api/inbounds")

    async def default_proxies_and_inbounds(self):
        """Panelde tanımlı TÜM protokol/inbound'ları kapsayan varsayılan
        proxies/inbounds sözlüklerini üretir. Marzban, proxy ayarı boş ({})
        bırakılırsa uuid/parola gibi alanları kendisi otomatik üretir."""
        data = await self.get_inbounds()
        proxies, inbounds = {}, {}
        for protocol, tag_list in (data or {}).items():
            tags = [t.get("tag") for t in tag_list if t.get("tag")]
            if not tags:
                continue
            proxies[protocol] = {}
            inbounds[protocol] = tags
        return proxies, inbounds

    # ---------------- Kullanıcı yazma (oluştur/düzenle/sil) ----------------

    async def create_user(self, username: str, data_limit: int = 0, expire: int = 0,
                           note: str = "", status: str = "active",
                           data_limit_reset_strategy: str = "no_reset"):
        """Yeni Marzban kullanıcısı oluşturur. Paneldeki mevcut TÜM inbound'lara
        (vmess/vless/trojan/shadowsocks - ne varsa) otomatik ekler.
        data_limit: bayt cinsinden (0 = sınırsız). expire: unix timestamp (0 = süresiz)."""
        a = rbac.current()
        if a is not None and not a.is_owner:       # önce yetki/rezervasyon; inbound okuma iç bir iştir
            rbac.guard_api("POST", "/api/user", None, {"username": username, "data_limit": data_limit, "expire": expire})
        with rbac.system():
            proxies, inbounds = await self.default_proxies_and_inbounds()
        if not proxies:
            raise MarzbanError("Panelde hiç inbound tanımlı değil, kullanıcı oluşturulamaz.")
        body = {
            "username": username,
            "proxies": proxies,
            "inbounds": inbounds,
            "expire": expire or 0,
            "data_limit": data_limit or 0,
            "data_limit_reset_strategy": data_limit_reset_strategy,
            "status": status,
            "note": note or "",
        }
        return await self._request("POST", "/api/user", json_body=body)

    async def modify_user(self, username: str, **fields):
        """Var olan kullanıcıyı kısmi olarak günceller (status, data_limit,
        expire, note, vb). Sadece verilen alanlar gönderilir."""
        return await self._request("PUT", f"/api/user/{username}", json_body=fields)

    async def remove_user(self, username: str):
        """Kullanıcıyı Marzban panelinden TAMAMEN siler. Zaten yoksa (404)
        hata fırlatmadan sessizce geçer."""
        try:
            await self._request("DELETE", f"/api/user/{username}")
        except MarzbanNotFound:
            pass
        rbac.release(username)                      # kullanıcı gitti: sahiplik/kota serbest
    async def clone_user(self, old_username: str, new_username: str):
        """Marzban'ın kendisi username değişikliğini desteklemediği için:
        eski kullanıcının proxy/ayarlarını (uuid/parola dahil) aynen koruyarak
        yeni ad altında yeniden oluşturur, ardından eskisini siler.
        Böylece kullanıcının linkleri/anahtarları değişmeden "yeniden adlandırma"
        yapılmış olur."""
        old = await self.get_user(old_username)
        body = {
            "username": new_username,
            "proxies": old.get("proxies") or {},
            "inbounds": old.get("inbounds") or {},
            "expire": old.get("expire") or 0,
            "data_limit": old.get("data_limit") or 0,
            "data_limit_reset_strategy": old.get("data_limit_reset_strategy") or "no_reset",
            "status": "active" if old.get("status") in ("active", "on_hold") else "active",
            "note": old.get("note") or "",
        }
        created = await self._request("POST", "/api/user", json_body=body)
        await self.remove_user(old_username)
        return created

    # ---------------- Panel uyumluluğu / Google API bölümü ----------------

    async def capabilities(self):
        """Panelin Google API bölümü var mı? Varsa yetenek sözlüğü, eski panelse None (bot eski moda düşer)."""
        r = await self._request("GET", "/api/google-api/status", allow_404=True)
        if not r:
            return None
        return r.get("capabilities") or {}

    async def google_status(self):
        return await self._request("GET", "/api/google-api/status")

    async def google_revision(self):
        return await self._request("GET", "/api/google-api/revision")

    async def google_settings(self, reveal: bool = True):
        return await self._request("GET", "/api/google-api/settings", params={"reveal": "true" if reveal else "false"})

    async def google_patch_settings(self, patch: dict):
        return await self._request("PUT", "/api/google-api/settings", json_body=patch)

    async def hosts_list(self):
        d = await self._request("GET", "/api/google-api/hosts")
        return (d or {}).get("hosts", [])

    async def hosts_set_address(self, keys: list, address: str):
        return await self._request("POST", "/api/google-api/hosts/address", json_body={"keys": list(keys), "address": address})

    async def google_heartbeat(self, data: dict):
        return await self._request("POST", "/api/google-api/heartbeat", json_body=data)

    async def users_index(self):
        """Kullanıcı kimlikleriyle (id) hafif liste: yeniden adlandırma bununla algılanır."""
        out, offset = [], 0
        while True:
            d = await self._request("GET", "/api/google-api/users-index", params={"offset": offset, "limit": 2000})
            rows = d.get("users") or []
            out.extend(rows)
            offset += len(rows)
            if not rows or offset >= int(d.get("total") or 0):
                break
        return out

    async def poll(self, rev=0, feed=0, ev=0, boot="", wait=0):
        """Panelden 'ne değişti?' sorusu (bellekten yanıtlanır): ayar sürümü, kullanıcı/host değişimleri, erişim olayları."""
        return await self._request("GET", "/api/google-api/poll", params={"rev": rev, "feed": feed, "ev": ev, "boot": boot, "wait": wait},
                                   timeout=wait + 15 if wait else None)

    async def happ_lines_all(self):
        """Herkesin Happ satırları tek istekte: {"active":bool,"users":{kullanıcı:[satırlar]}}"""
        return await self._request("GET", "/api/google-api/happ-lines")

    async def happ_lines(self, username: str):
        d = await self._request("GET", f"/api/google-api/happ-lines/{username}")
        return list((d or {}).get("lines") or [])

    async def mirror_put(self, kind: str, items: list, replace: bool = False):
        return await self._request("PUT", f"/api/google-api/mirror/{kind}", json_body={"items": items, "replace": replace})

    async def mirror_get(self, kind: str):
        out, offset = [], 0
        while True:
            d = await self._request("GET", f"/api/google-api/mirror/{kind}", params={"offset": offset, "limit": 5000})
            rows = d.get("items") or []
            out.extend(rows)
            offset += len(rows)
            if not rows or offset >= int(d.get("total") or 0):
                break
        return out

    async def mirror_delete(self, kind: str, key: str):
        return await self._request("DELETE", f"/api/google-api/mirror/{kind}/{key}")

    # ---------------- Yeniden adlandırma (linkler/grup/cihazlar KORUNUR) ----------------

    async def rename_user(self, old: str, new: str):
        """Panelin kendi /rename ucu: kullanıcı kimliği, grup, cihazlar, device limit, Happ ayarı ve abonelik linki aynen kalır.
        Panel bu ucu bilmiyorsa (eski sürüm) eski klon yöntemine döner."""
        try:
            r = await self._request("PUT", f"/api/user/{old}/rename", json_body={"username": new})
            rbac.rename_owned(old, new)
            return r
        except MarzbanNotFound as e:
            if "user not found" in str(e).lower():
                raise
        except MarzbanError as e:
            if " 405 " not in f" {e} ":
                raise
        return await self.clone_user(old, new)

    # ---------------- Kullanıcı işlemleri ----------------

    async def set_status(self, username: str, status: str):
        return await self.modify_user(username, status=status)

    async def revoke_sub(self, username: str):
        return await self._request("POST", f"/api/user/{username}/revoke_sub")

    # ---------------- Gruplar ----------------

    async def list_groups(self):
        d = await self._request("GET", "/api/groups")
        return d.get("groups", d) if isinstance(d, dict) else (d or [])

    async def create_group(self, name: str, **fields):
        return await self._request("POST", "/api/groups", json_body={"name": name, **fields})

    async def update_group(self, group_id: int, body: dict):
        return await self._request("PUT", f"/api/groups/{group_id}", json_body=body)

    async def delete_group(self, group_id: int):
        return await self._request("DELETE", f"/api/groups/{group_id}")

    async def assign_group(self, usernames: list, group_id):
        return await self._request("POST", "/api/groups/assign",
                                   json_body={"usernames": usernames, "target_group_id": group_id})

    # ---------------- Device Limit ----------------

    async def device_settings(self):
        return await self._request("GET", "/api/device-limit/settings")

    async def device_patch_settings(self, patch: dict):
        return await self._request("PUT", "/api/device-limit/settings", json_body=patch)

    async def device_stats(self):
        return await self._request("GET", "/api/device-limit/stats")

    async def list_devices(self, username: str):
        return await self._request("GET", f"/api/user/{username}/devices")

    async def add_device(self, username: str, device_id: str, name: str | None = None):
        return await self._request("POST", f"/api/user/{username}/devices",
                                   json_body={"device_id": device_id, "name": name})

    async def delete_device(self, username: str, device_id: int):
        return await self._request("DELETE", f"/api/user/{username}/devices/{device_id}")

    async def block_device(self, username: str, device_id: int, block: bool = True):
        return await self._request("POST", f"/api/user/{username}/devices/{device_id}/{'block' if block else 'unblock'}")

    async def reset_devices(self, username: str):
        return await self._request("DELETE", f"/api/user/{username}/devices")

    # ---------------- Erişim politikası (süre sayacı + saat/gün) ----------------

    async def get_access(self, username: str):
        return await self._request("GET", f"/api/user/{username}/access")

    async def put_access(self, username: str, body: dict):
        return await self._request("PUT", f"/api/user/{username}/access", json_body=body)

    async def timer_action(self, username: str, action: str, seconds: int = 0):
        return await self._request("POST", f"/api/user/{username}/access/timer",
                                   json_body={"action": action, "seconds": seconds})

    async def delete_access(self, username: str):
        return await self._request("DELETE", f"/api/user/{username}/access")

    async def get_group_access(self, group_id: int):
        return await self._request("GET", f"/api/groups/{group_id}/access")

    async def put_group_access(self, group_id: int, body: dict):
        return await self._request("PUT", f"/api/groups/{group_id}/access", json_body=body)

    async def access_overview(self, search: str | None = None, offset: int = 0, limit: int = 8, only_active: bool = False):
        params = {"offset": offset, "limit": limit, "only_active": "true" if only_active else "false"}
        if search:
            params["search"] = search
        return await self._request("GET", "/api/google-api/access/overview", params=params)

    async def access_events(self, since_id: int = 0, limit: int = 100):
        return await self._request("GET", "/api/google-api/access/events", params={"since_id": since_id, "limit": limit})

    @staticmethod
    def build_subscription_content(user_detail: dict, extra_links=None, header_lines=None) -> bytes:
        """
        Kullanıcının proxy linklerinden (vless://, vmess://, trojan:// vb.)
        standart base64 subscription içeriği üretir. extra_links: bota eklenen goşmaça
        kodlar (Marzban linklerinin ARKASINA eklenir, aynı olanlar tekrarlanmaz).
        """
        merged, seen = [], set()
        for l in list(user_detail.get("links") or []) + list(extra_links or []):
            if l and l not in seen:
                seen.add(l)
                merged.append(l)
        head = [h for h in (header_lines or []) if h and h.startswith("#")]  # Happ satırları (#providerid ...) en üstte
        raw = "\n".join(head + merged)
        return base64.b64encode(raw.encode("utf-8"))

    @staticmethod
    def user_fingerprint(user_detail: dict) -> str:
        """Host/expire/limit değiştiğinde değişecek basit bir imza (gereksiz güncelleme yapmamak için)."""
        parts = [
            str(user_detail.get("expire")),
            str(user_detail.get("data_limit")),
            str(user_detail.get("status")),
            "|".join(sorted(user_detail.get("links") or [])),
        ]
        return "::".join(parts)

    @staticmethod
    def _normalize_link(link: str) -> str:
        """Linkten sadece 'remark' (görünen ad) kısmını atar. Remark'a {DATA_LEFT} gibi
        değişkenler konabildiği için, her kullanım değişiminde 'içerik değişti' sanılmasın."""
        try:
            if link.startswith("vmess://"):
                raw = link[len("vmess://"):].split("#", 1)[0]
                raw += "=" * (-len(raw) % 4)
                obj = json.loads(base64.b64decode(raw).decode("utf-8"))
                obj.pop("ps", None)
                return "vmess://" + json.dumps(obj, sort_keys=True, separators=(",", ":"))
        except Exception:
            pass
        return link.split("#", 1)[0]

    @staticmethod
    def links_signature(user_detail: dict) -> str:
        """İzlenen kullanıcının İÇERİK imzası: sadece linkler (host/port/uuid/ayarlar).
        expire/status/limit değişimleri imzayı DEĞİŞTİRMEZ."""
        links = sorted(MarzbanClient._normalize_link(l) for l in (user_detail.get("links") or []))
        return hashlib.sha256("\n".join(links).encode("utf-8")).hexdigest()
