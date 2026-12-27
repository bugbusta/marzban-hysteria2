"""
Service Account yerine NORMAL Google hesabınla (OAuth) Drive'a bağlanmak için
BİR KERE çalıştırılır (terminalde):
    python3 setup_gdrive_oauth.py

NEDEN GEREKLİ:
Google, 2021'den beri Service Account'lara Drive'da depolama kotası vermiyor
("Service Accounts do not have storage quota" hatası). Google Workspace
(kurumsal, ücretli) hesabın yoksa Shared Drive de kullanamazsın. Bu yüzden
normal Gmail hesabınla (15GB ücretsiz kota dahil) OAuth üzerinden bağlanmak
gerekiyor.

VPS'te tarayıcı olmadığı için "cihaz kodu" (device code) akışı kullanılır:
Bu betik sana bir kod gösterir, sen o kodu TELEFONUNDAN ya da BİLGİSAYARINDAN
girip onaylarsın, betik arka planda kalıcı bir "refresh token" alır ve
config.json'a kaydeder. Bundan sonra bot BİR DAHA HİÇ SORMAZ; token'ı otomatik
kendi kendine yeniler.

NOT: Artık client_id/client_secret'ı ELLE YAZMANA GEREK YOK — Google Cloud
Console'dan indirdiğin JSON dosyasının yolunu (ya da içeriğini) verebilirsin,
betik client_id/client_secret'ı JSON'dan otomatik okur. Bu, kopyala-yapıştırda
oluşabilecek görünmez karakter / eksik karakter hatalarını da ortadan kaldırır
(elle girişte "doğru yapıştırdım ama olmuyor" sorununun en sık sebebi budur).

Aynı işlemi artık Telegram botunun içinden de yapabilirsin:
/menu -> ⚙️ Sazlamalar -> 🔐 Google Drive birikdirmesi -> JSON dosyasını
Telegram'a gönder. Bu betik, VPS'e SSH ile bağlanmayı tercih edenler için
alternatif bir yoldur.

ÖNCESİNDE GEREKLİ (bir kere, Google Cloud Console'da, Service Account'ı
oluşturduğun PROJEDE):
  1) https://console.cloud.google.com/apis/credentials adresine git.
  2) "+ CREATE CREDENTIALS" -> "OAuth client ID".
  3) Uygulama türü (Application type) olarak "TVs and Limited Input devices" seç
     (bu tür, tarayıcısız sunucularda kod girişiyle giriş yapmayı sağlar).
  4) İsim ver, oluştur. Çıkan ekranda "DOWNLOAD JSON" butonuna bas ve
     indirilen dosyayı VPS'ine (örn. scp ile) kopyala. (İstersen Client ID /
     Client Secret'ı elle de kopyalayabilirsin ama JSON önerilir.)
  5) Eğer "OAuth consent screen" ayarlanmamışsa Google seni oraya yönlendirir:
     "External" seç, kendi Gmail adresini "Test users" listesine ekle. Yeterli,
     uygulamanın Google tarafından onaylanmasına gerek yok (kişisel kullanım).
"""
import json
import os
import time
import unicodedata
import httpx
import config

DEVICE_CODE_URL = "https://oauth2.googleapis.com/device/code"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/drive.file"


def _clean(s: str) -> str:
    """Kopyala-yapıştırdan gelen görünmez karakterleri (zero-width space, BOM,
    yönlendirme işaretleri vb.) ve baştaki/sondaki boşluk/tırnakları temizler.
    Bu, 'doğru girdim ama çalışmıyor' sorunlarının en sık sebeplerinden biridir."""
    if s is None:
        return ""
    s = unicodedata.normalize("NFKC", s)
    s = "".join(ch for ch in s if not unicodedata.category(ch).startswith("C") or ch in "\n\t")
    return s.strip().strip("'\"").strip()


def _extract_client(data: dict):
    """Google Cloud Console'dan indirilen JSON, 'installed' ya da 'web' anahtarıyla
    sarmalanmış gelir. Düz {client_id, client_secret} formatını da destekler."""
    for key in ("installed", "web"):
        if isinstance(data.get(key), dict):
            data = data[key]
            break
    client_id = _clean(str(data.get("client_id", "")))
    client_secret = _clean(str(data.get("client_secret", "")))
    return client_id, client_secret


def _load_from_json_text(raw: str):
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        try:
            # kopyala-yapıştırda değer içine sızmış kaçışsız kontrol karakterlerini
            # (ör. gerçek satır sonu) tolere et
            data = json.loads(raw, strict=False)
        except json.JSONDecodeError as e:
            return None, None, f"JSON çözümlenemedi: {e}"
    if not isinstance(data, dict):
        return None, None, "JSON bir obje (dict) değil."
    client_id, client_secret = _extract_client(data)
    if not client_id or not client_secret:
        return None, None, "JSON içinde client_id / client_secret bulunamadı."
    return client_id, client_secret, None


def _read_multiline_paste() -> str:
    print("JSON içeriğinin tamamını yapıştır (birden çok satır olabilir).")
    print("Bitirince BOŞ bir satır bırakıp Enter'a bas:")
    lines = []
    while True:
        try:
            line = input()
        except EOFError:
            break
        if line.strip() == "":
            if lines:
                break
            continue
        lines.append(line)
    return "\n".join(lines)


def get_credentials():
    print("Client ID / Client Secret'ı almanın yolları:")
    print("  A) Google Cloud Console'dan indirdiğin JSON dosyasının TAM YOLUNU yaz")
    print("     (örn: /root/client_secret_xxx.json)")
    print("  B) JSON içeriğini yapıştırmak için sadece  p  yaz")
    print("  C) Elle girmek için boş bırakıp Enter'a bas")
    choice = _clean(input("Seçim (yol / p / boş): "))

    client_id = client_secret = None

    if choice.lower() == "p":
        content = _read_multiline_paste()
        if content.strip():
            client_id, client_secret, err = _load_from_json_text(content)
            if err:
                print(f"⚠️ {err}")
    elif choice:
        path = os.path.expanduser(choice)
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    content = f.read()
            except Exception as e:
                print(f"⚠️ Dosya okunamadı: {e}")
                content = ""
            if content:
                client_id, client_secret, err = _load_from_json_text(content)
                if err:
                    print(f"⚠️ {err}")
        else:
            print(f"⚠️ Dosya bulunamadı: {path}")

    if client_id and client_secret:
        print("JSON'dan client_id / client_secret okundu ✅")
        return client_id, client_secret

    print()
    print("Elle giriyoruz. Kopyala-yapıştır yaparken başında/sonunda boşluk")
    print("bırakma; mümkünse yukarıdaki JSON yöntemini kullan (daha güvenilir).")
    client_id = _clean(input("Google OAuth Client ID: "))
    client_secret = _clean(input("Google OAuth Client Secret: "))
    return client_id, client_secret


def main():
    print("== Google Drive OAuth Kurulumu (Service Account kota sorunu için) ==")
    client_id, client_secret = get_credentials()

    if not client_id or not client_secret:
        print("Client ID / Client Secret alınamadı, çıkılıyor.")
        return

    if not client_id.endswith(".apps.googleusercontent.com"):
        print("⚠️  Uyarı: Client ID normalde '.apps.googleusercontent.com' ile biter.")
        print("    Yanlış bir değer kopyalamış olabilirsin, yine de devam ediliyor.")

    try:
        r = httpx.post(DEVICE_CODE_URL, data={"client_id": client_id, "scope": SCOPE}, timeout=20)
    except httpx.HTTPError as e:
        print(f"Google'a bağlanılamadı: {e}")
        return
    if r.status_code != 200:
        print(f"Cihaz kodu alınamadı ({r.status_code}): {r.text}")
        print("Client ID'yi doğru aldığından ve 'TVs and Limited Input devices'")
        print("türünde bir OAuth client oluşturduğundan emin ol.")
        return
    data = r.json()

    verification_url = data.get("verification_url") or data.get("verification_uri")
    user_code = data["user_code"]
    device_code = data["device_code"]
    interval = data.get("interval", 5)
    expires_in = data.get("expires_in", 1800)

    print()
    print("=" * 50)
    print("Şimdi TELEFONUNDAN ya da BİLGİSAYARINDAN şu adrese git:")
    print(f"    {verification_url}")
    print(f"Ve şu kodu gir:")
    print(f"    {user_code}")
    print("=" * 50)
    print("Onayladıktan sonra buraya otomatik dönülecek, bekleniyor...")
    print("(Google hesabını seçip 'İzin ver' demen yeterli. 'Doğrulanmamış uygulama'")
    print(" uyarısı çıkarsa 'Gelişmiş' -> 'Yine de devam et' ile ilerleyebilirsin,")
    print(" bu senin kendi oluşturduğun uygulama olduğu için güvenlidir.)")
    print()

    deadline = time.time() + expires_in
    token_data = None
    while time.time() < deadline:
        time.sleep(interval)
        try:
            resp = httpx.post(TOKEN_URL, data={
                "client_id": client_id,
                "client_secret": client_secret,
                "device_code": device_code,
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            }, timeout=20)
            payload = resp.json()
        except httpx.HTTPError as e:
            print(f"Ağ hatası, tekrar denenecek: {e}")
            continue
        if resp.status_code == 200:
            token_data = payload
            break
        err = payload.get("error")
        if err == "authorization_pending":
            continue
        elif err == "slow_down":
            interval += 5
            continue
        else:
            print(f"Hata: {payload}")
            return

    if not token_data:
        print("Süre doldu (30 dk), tekrar çalıştırıp daha hızlı onaylamayı dene.")
        return

    refresh_token = token_data.get("refresh_token")
    if not refresh_token:
        print("refresh_token alınamadı. Muhtemelen bu uygulamaya daha önce izin")
        print("vermiştin. https://myaccount.google.com/permissions adresinden bu")
        print("uygulamanın erişimini kaldırıp bu betiği tekrar çalıştır.")
        return

    cfg = config.load()
    cfg["gdrive_auth_mode"] = "oauth"
    cfg["gdrive_oauth_client_id"] = client_id
    cfg["gdrive_oauth_client_secret"] = client_secret
    cfg["gdrive_oauth_refresh_token"] = refresh_token
    config.save(cfg)

    print("Kaydedildi ✅")
    print("Bot artık Service Account yerine bu Google hesabını (normal kotanla) kullanacak.")
    print("Botu yeniden başlat: python3 bot.py")


if __name__ == "__main__":
    main()
