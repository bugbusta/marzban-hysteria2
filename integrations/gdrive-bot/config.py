"""
Tüm ayarları tek bir config.json dosyasında tutan basit config yöneticisi.
Bot çalışırken ayarlar değişirse (mesela güncelleme aralığı) buradan güncellenir.

Güvenlik: yazma işlemi atomiktir (önce geçici dosyaya yazılır, sonra yer değiştirilir)
ve her yazmadan önce önceki sürüm config.json.bak olarak saklanır. config.json bozulursa
otomatik olarak .bak dosyasından okunur.
"""
import json
import os
import shutil
import threading

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.environ.get("MZBOT_CONFIG") or os.path.join(BASE_DIR, "config.json")
_lock = threading.RLock()  # RLock: load() içeriden save()'i çağırdığı için reentrant olmalı

DEFAULTS = {
    "bot_token": None,              # setup_token.py ile bir kere ayarlanır
    "rbac_notify_denied": False,    # alt yönetici yetkisiz deneme yaparsa ana yöneticiye bildir
    "admin_ids": [],                # botu kullanabilecek telegram admin id'leri
    "service_account_path": None,   # google-service-account.json dosyasının yolu
    "google_api_key": None,         # public alt=media linkleri için gereken key
    "gdrive_folder_id": None,       # opsiyonel: hepsi belirli bir klasöre yüklensin istersen
    "marzban_base_url": None,       # örn: http://127.0.0.1:8000
    "marzban_username": None,
    "marzban_password": None,
    "gdrive_auth_mode": "service_account",  # "service_account" ya da "oauth"
    "gdrive_oauth_client_id": None,      # setup_gdrive_oauth.py ile ayarlanır
    "gdrive_oauth_client_secret": None,  # setup_gdrive_oauth.py ile ayarlanır
    "gdrive_oauth_refresh_token": None,  # setup_gdrive_oauth.py ile ayarlanır
    "update_interval_minutes": 30,  # kullanıcı /ayarlar ile değiştirebilir
    "onboarding_done": False,
    "gdrive_needs_reauth": False,   # invalid_grant görülünce True olur, yeniden bağlanınca False'a döner

    # ---- Gözegçilik (izleme) özelliği: seçilen bir kullanıcının içeriği değişirse HEPSİ yenilenir ----
    "watch_enabled": False,          # açık/kapalı
    "watch_username": None,          # izlenen Marzban kullanıcısı
    "watch_interval_seconds": 600,   # kaç saniyede bir bakılsın (bot içinden ayarlanır)
    "watch_notify": True,            # değişiklik olunca adminlere mesaj gönder
    "watch_last_sig": None,          # izlenen kullanıcının son bilinen içerik imzası
    "watch_last_check_at": None,
    "watch_last_change_at": None,
    "watch_last_status": None,       # "ok" ya da hata metni

    # ---- Goşmaça kodlar ----
    "custom_default_mode": "ask",        # ask | append | replace | byname
    "custom_include_inactive": False,    # True: öçürilen/möhleti gutaran ulanyjylara hem goşmaça kod berilsin

    # ---- Hata bildirimi tekrarını engellemek için ----
    "last_error_sig": None,

    # ---- Panel (Marzban) ile çift yönlü entegrasyon: ayarların asıl kaynağı panelin "Google API" bölümüdür ----
    "enabled": True,                    # panelden kapatılırsa bot Drive'a yazmayı durdurur
    "bot_language": "tm",               # "tm" (Türkmençe, eski davranış) | "tr" (Türkçe)
    "bot_db_path": None,                # data.db yolu (boşsa botun klasörü). MZBOT_DB_PATH ortam değişkeni önceliklidir
    "backup_dir": None,                 # yedek klasörü (boşsa data.db'nin yanındaki backups/)
    "backup_enabled": True,
    "backup_interval_hours": 6,
    "backup_keep": 20,
    "include_usage_info": True,         # Drive dosyasına trafik çubuğu satırı (#subscription-userinfo)
    "usage_bucket_mb": 100,             # kullanım bu aralıklara yuvarlanır (gereksiz yazmayı önler)
    "include_happ_headers": False,      # Drive dosyasının en üstüne panelin Happ satırlarını koy
    "access_engine_enabled": True,
    "access_notify": True,              # süre doldu / saat dışı gibi olayları adminlere bildir
    "access_last_event_id": 0,
    "panel_revision": 0,                # en son uygulanan panel ayar sürümü
    "panel_linked": False,              # panelde Google API bölümü var ve ayarlar panelle eşleşiyor
    "bot_memory_budget_mb": 160,        # botun RSS bütçesi; aşılınca çöp/arena bırakılır, sync diske taşınır ve yavaşlar
    "hostip_auto": True,                # IP gönderilince seçili hostlar kendiliğinden güncellensin
    "hostip_keys": [],                  # seçili host anahtarları (x:<id> Marzban, h:<id> Hysteria 2)
    "health_check_minutes": 120,        # otomatik sağlık kontrolü (dakika, 5-1440); 0 = kapalı
    "watch_user_id": None,              # izlenen kullanıcının panel kimliği (yeniden adlandırmayı takip eder)
}

# Panel ile iki yönlü eşitlenen anahtarlar (panelde "Google API" bölümünde de görünür/değiştirilebilir)
SYNCED_KEYS = (
    "enabled", "bot_token", "admin_ids", "google_api_key", "gdrive_auth_mode", "gdrive_oauth_client_id",
    "gdrive_oauth_client_secret", "gdrive_oauth_refresh_token", "gdrive_folder_id", "service_account_path",
    "gdrive_needs_reauth", "update_interval_minutes", "include_happ_headers", "include_usage_info", "usage_bucket_mb", "custom_default_mode",
    "custom_include_inactive", "watch_enabled", "watch_username", "watch_interval_seconds", "watch_notify",
    "access_engine_enabled", "access_notify", "backup_enabled", "backup_interval_hours", "backup_keep",
)


def _read_file(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load():
    with _lock:
        if not os.path.exists(CONFIG_PATH):
            save(DEFAULTS.copy())
            return DEFAULTS.copy()
        try:
            data = _read_file(CONFIG_PATH)
        except (json.JSONDecodeError, OSError):
            bak = CONFIG_PATH + ".bak"
            if os.path.exists(bak):
                data = _read_file(bak)
            else:
                raise
        merged = DEFAULTS.copy()
        merged.update(data)
        return merged


def save(data: dict):
    with _lock:
        if os.path.exists(CONFIG_PATH):
            try:
                shutil.copy2(CONFIG_PATH, CONFIG_PATH + ".bak")
            except OSError:
                pass
        tmp = CONFIG_PATH + ".tmp"
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            os.chmod(tmp, 0o600)          # panel şifresi ve token içerir
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CONFIG_PATH)


def update(**kwargs):
    with _lock:
        data = load()
        data.update(kwargs)
        save(data)
        return data
