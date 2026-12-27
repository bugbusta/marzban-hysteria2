"""
Google Service Account ile Drive'a subscription dosyası yükler/günceller.
Dosya "anyone with the link / reader" yapılır ki alt=media linki
Google API Key ile herkes tarafından açılabilsin (V2Ray/Clash vb. istemciler).

NOT: Service Account'ların Drive'da kendi depolama kotası yoktur (Google'ın 2021'den
beri uyguladığı kısıtlama). Google Workspace olmayan hesaplarda bunun yerine normal
kullanıcı hesabıyla OAuth kullanılır (setup_gdrive_oauth.py ile bir kere kurulur,
sonrasında refresh token config.json'da saklanır ve bot bir daha hiç sormaz).
"""
import io
import hashlib
import threading
import time
import functools
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials as OAuthCredentials
from google.auth.transport.requests import Request as GoogleAuthRequest
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload
from googleapiclient.errors import HttpError

SCOPES = ["https://www.googleapis.com/auth/drive.file"]
TOKEN_URI = "https://oauth2.googleapis.com/token"


class _Gone(Exception):
    pass


class GDrive:
    def __init__(self, creds, folder_id: str | None = None):
        self.service = build("drive", "v3", credentials=creds, cache_discovery=False)
        self.folder_id = folder_id

    @classmethod
    def from_config(cls, cfg: dict) -> "GDrive":
        """config.json'daki gdrive_auth_mode'a göre Service Account ya da OAuth
        kimlik bilgileriyle bir GDrive örneği oluşturur."""
        mode = cfg.get("gdrive_auth_mode", "service_account")
        if mode == "oauth":
            creds = OAuthCredentials(
                None,
                refresh_token=cfg["gdrive_oauth_refresh_token"],
                client_id=cfg["gdrive_oauth_client_id"],
                client_secret=cfg["gdrive_oauth_client_secret"],
                token_uri=TOKEN_URI,
                scopes=SCOPES,
            )
            creds.refresh(GoogleAuthRequest())  # ilk access token'ı hemen al, sorun varsa erken patlasın
        else:
            creds = service_account.Credentials.from_service_account_file(
                cfg["service_account_path"], scopes=SCOPES
            )
        return cls(creds, cfg.get("gdrive_folder_id"))

    def _make_public(self, file_id: str):
        self.service.permissions().create(
            fileId=file_id,
            body={"role": "reader", "type": "anyone"},
        ).execute(num_retries=6)

    WRITE_GAP = 0.34        # ~3 yazma/sn: toplu turda Google hız sınırına takılmamak için
    _last_write = 0.0

    # Bu kurulumun kimliği (sync.py ayarlar). Botun yazdığı her dosya bununla işaretlenir: aynı Drive'ı kullanan BAŞKA bir
    # kurulum (deneme paneli, eski sunucu) çalışan kullanıcıların dosyalarının üzerine yazamaz.
    install_id = None
    LEASE = ".marzban-install-"

    def _mark(self) -> dict:
        return {"appProperties": {"mzi": self.install_id}} if self.install_id else {}

    def mark(self, file_id: str) -> None:
        """Dosyayı bu kurulumun olarak işaretler (içerik ve link değişmez)."""
        if self.install_id:
            self._pace()
            self.service.files().update(fileId=file_id, body=self._mark(), fields="id").execute(num_retries=6)

    def heartbeat(self, lease_id=None) -> str:
        """"Bu kurulum çalışıyor" işareti: değişiklik zamanını Google'ın saati verir. Dosya herkese açık DEĞİLDİR."""
        media = MediaIoBaseUpload(io.BytesIO(str(int(time.time())).encode()), mimetype="text/plain", resumable=False)
        if lease_id:
            self.service.files().update(fileId=lease_id, media_body=media, fields="id").execute(num_retries=6)
            return lease_id
        body = {"name": self.LEASE + self.install_id, **self._mark()}
        return self.service.files().create(body=body, media_body=media, fields="id").execute(num_retries=6)["id"]

    def _pace(self):
        wait = self._last_write + self.WRITE_GAP - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        GDrive._last_write = time.monotonic()

    def list_files(self) -> dict:
        """Botun Drive'daki TÜM dosyaları: {id: {name, md5, trashed, created}} (1000'lik sayfalar; tek tek sormaz)."""
        out, token = {}, None
        while True:
            r = self.service.files().list(
                spaces="drive", pageSize=1000, pageToken=token,
                fields="nextPageToken,files(id,name,md5Checksum,trashed,createdTime,modifiedTime,appProperties)").execute(num_retries=6)
            for x in r.get("files", []):
                out[x["id"]] = {"name": x.get("name"), "md5": x.get("md5Checksum"),
                                "trashed": bool(x.get("trashed")), "created": x.get("createdTime") or "",
                                "modified": x.get("modifiedTime") or "", "owner": (x.get("appProperties") or {}).get("mzi")}
            token = r.get("nextPageToken")
            if not token:
                return out

    def upload_new(self, filename: str, content_bytes: bytes) -> str:
        self._pace()
        media = MediaIoBaseUpload(io.BytesIO(content_bytes), mimetype="text/plain", resumable=False)
        body = {"name": filename, **self._mark()}
        if self.folder_id:
            body["parents"] = [self.folder_id]
        f = self.service.files().create(body=body, media_body=media, fields="id").execute(num_retries=6)
        file_id = f["id"]
        self._make_public(file_id)
        return file_id

    def update_content(self, file_id: str, content_bytes: bytes):
        self._pace()
        media = MediaIoBaseUpload(io.BytesIO(content_bytes), mimetype="text/plain", resumable=False)
        self.service.files().update(fileId=file_id, media_body=media, body=self._mark()).execute(num_retries=6)

    @staticmethod
    def is_not_found(err) -> bool:
        return isinstance(err, HttpError) and getattr(err.resp, "status", None) == 404

    def file_ok(self, file_id: str) -> bool:
        """Dosya Drive'da gerçekten var mı (ve çöp kutusunda değil mi)?
        drive.file izniyle bot sadece KENDİ oluşturduğu dosyaları görebilir; başka
        client/hesapla oluşturulmuş ya da elle silinmiş dosyalar 404 verir."""
        try:
            f = self.service.files().get(fileId=file_id, fields="id,trashed").execute(num_retries=6)
            return not f.get("trashed", False)
        except HttpError as e:
            if self.is_not_found(e):
                return False
            raise

    def update_or_create(self, file_id: str, filename: str, content_bytes: bytes):
        """Dosyayı günceller. Drive'da bulunamazsa (404) YENİDEN oluşturur.
        (file_id, recreated) döner. Yeniden oluşturulduysa link (file id) değişir."""
        try:
            self.update_content(file_id, content_bytes)
            if not self.ensure_live(file_id):     # çöpteyse geri al (link aynı kalsın)
                raise _Gone()
            return file_id, False
        except _Gone:
            pass
        except HttpError as e:
            if not self.is_not_found(e):
                raise
            if self.untrash(file_id):             # 404 yerine çöp kutusu olabilir
                self.update_content(file_id, content_bytes)
                return file_id, False
        new_id = self.upload_new(filename, content_bytes)
        return new_id, True

    def untrash(self, file_id: str) -> bool:
        """Çöp kutusundaki dosyayı geri alır: file id (= link) AYNI kalır. Gerçekten yoksa False."""
        try:
            self.service.files().update(fileId=file_id, body={"trashed": False}, fields="id").execute(num_retries=6)
            return True
        except HttpError as e:
            if self.is_not_found(e) or getattr(e.resp, "status", None) in (403,):
                return False
            raise

    def ensure_live(self, file_id: str) -> bool:
        """True: dosya Drive'da var ve çöp kutusunda DEĞİL (çöpteyse geri alınır). False: gerçekten yok -> yeniden oluşturmak gerekir.
        Link yalnızca dosya kalıcı olarak yok olduysa değişir; çöp kutusu/geçici hata linki değiştirmez."""
        try:
            f = self.service.files().get(fileId=file_id, fields="id,trashed").execute(num_retries=6)
        except HttpError as e:
            if self.is_not_found(e):
                return False
            raise
        if f.get("trashed"):
            return self.untrash(file_id)
        return True

    def rename_file(self, file_id: str, new_name: str) -> bool:
        """Sadece dosya ADINI değiştirir; file id ve alt=media linki AYNI kalır. Bulunamazsa False (hata fırlatmaz)."""
        try:
            self.service.files().update(fileId=file_id, body={"name": new_name}, fields="id").execute(num_retries=6)
            return True
        except HttpError as e:
            if self.is_not_found(e):
                return False
            raise

    def ping(self) -> str:
        """Basit bağlantı testi: kimlik doğrulaması gerçekten geçerli mi diye
        bağlı hesabın e-posta adresini çeker. Sorun varsa exception fırlatır
        (kota, geçersiz refresh token, iptal edilmiş izin vb. burada yakalanır)."""
        about = self.service.about().get(fields="user(emailAddress)").execute(num_retries=6)
        return about.get("user", {}).get("emailAddress") or "?"

    def delete(self, file_id: str):
        try:
            self.service.files().delete(fileId=file_id).execute(num_retries=6)
        except Exception:
            pass  # zaten silinmiş olabilir

    @staticmethod
    def hash_content(content_bytes: bytes) -> str:
        return hashlib.sha256(content_bytes).hexdigest()

    @staticmethod
    def media_link(file_id: str, api_key: str) -> str:
        return f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media&key={api_key}"


# ---------------------------------------------------------------- kararlılık: tek örnek + kilit
# googleapiclient/httplib2 İPLİK GÜVENLİ DEĞİLDİR; bot Drive çağrılarını asyncio.to_thread ile paralel yapabiliyor
# (toplu senkron + tek kullanıcı işlemi). Ayrıca her çağrıda yeniden build() etmek hem yavaş hem soket/bellek sızıntısı demek.
_GLOCK = threading.RLock()


def _locked(fn):
    @functools.wraps(fn)
    def wrapper(*a, **k):
        with _GLOCK:
            return fn(*a, **k)
    return wrapper


for _n in ("list_files", "mark", "heartbeat", "upload_new", "update_content", "file_ok", "ensure_live", "untrash", "update_or_create", "rename_file", "ping", "delete", "_make_public"):
    setattr(GDrive, _n, _locked(getattr(GDrive, _n)))

_CACHE: dict = {"key": None, "obj": None, "at": 0.0}
_MAX_AGE = 6 * 3600


def cached(cfg: dict) -> "GDrive":
    """Aynı kimlik bilgileri için TEK GDrive örneği (en çok 6 saat); kimlik/ayar değişince yenisi kurulur.
    Access token Google kütüphanesince gerektiğinde kendiliğinden yenilenir."""
    key = hashlib.sha1("|".join(str(cfg.get(k)) for k in (
        "gdrive_auth_mode", "gdrive_oauth_refresh_token", "gdrive_oauth_client_id", "gdrive_oauth_client_secret",
        "service_account_path", "gdrive_folder_id")).encode()).hexdigest()
    with _GLOCK:
        if _CACHE["obj"] is not None and _CACHE["key"] == key and time.time() - _CACHE["at"] < _MAX_AGE:
            return _CACHE["obj"]
        obj = GDrive.from_config(cfg)
        _CACHE.update(key=key, obj=obj, at=time.time())
        return obj


def drop_cache():
    with _GLOCK:
        _CACHE.update(key=None, obj=None, at=0.0)
