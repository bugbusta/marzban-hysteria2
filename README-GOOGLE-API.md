# Marzban ⇄ Google API Telegram botu — tam entegrasyon (v2.1 — birleşik)

Bu paket iki parçadan oluşur: **Marzban paneli** (yeni *Google API* bölümü) ve **Telegram botu**. İkisi aynı ayarları ve aynı veriyi kullanır.

## 2.8.0

- Panel yoğun abonelik trafiğinde artık kilitlenmiyor (aynı anda çalışan istek sayısı sınırlı, gerisi sırada bekler). Ayar: `.env` içinde `REQUEST_CONCURRENCY` (boş = otomatik).
- Bot: Telegram bağlantısı kurulamazsa tekrar dener; "Message is not modified" gibi zararsız hatalar loga düşmez; `/start` her zaman çalışır.
- Küçük VPS: kurulum ve güncelleme, bellek yetmiyorsa otomatik swap dosyası açar (`/swapfile-marzban`).
- System: işlenmeden 15 dakika kalan istek artık diğer düğmeleri engellemez.

## v2.1 — Birleşik paket, akıllı senkron, kararlılık
- **Tek paket**: bot artık panelin içinde (`integrations/gdrive-bot`) gelir. `sudo bash install.sh` panel + botu birlikte kurar; bot, panelin docker-compose'una ikinci servis (`gdrive-bot`, aynı imaj) olarak eklenir. **Hiçbir yer/yol sorulmaz**: bot verisi panelin yanında `…/marzban/gdrive-bot/` (config.json + data.db) altında durur ve `marzban backup` ile birlikte yedeklenir. Panel `google-bot` adlı yönetici ve parolayı kendisi oluşturur. Bot belirteci, Telegram kimlikleri ve Drive anahtarları panelde *Google API* bölümünden girilir; belirteç yokken bot bekler, girilince kendiliğinden başlar.
- **Güncelleme tek yerden**: `marzban update` / panel → Sistem → Güncellemeler hem paneli hem botu günceller (aynı imaj). Bot servisi aynı imajla yeniden oluşturulur.
- **Akıllı senkron**: panel değişiklikleri bellekte tutar, bot 15 sn'de bir tek hafif soru sorar (≈1,5 ms, veritabanına dokunmaz). Panelde bir kullanıcı eklenir/düzenlenir → **yalnızca o kullanıcının** Drive dosyası güncellenir; host / çekirdek / grup değişir ya da kullanıcı silinir → **hepsi** (yalnızca içeriği değişenler yazılır); Happ ayarı değişir → hepsi; panel yeniden başlarsa tam tur. Trafik sayaçları tetik sayılmaz.
- **Trafik çubuğu**: Drive dosyasına `#subscription-userinfo` satırı eklenir (Happ'ta panel aboneliğindeki gibi `34,8GB/∞`). Kullanım 100 MB'lık basamaklara yuvarlanır (gereksiz yazma yok). Panel → Google API'den kapatılabilir. Drive HTTP başlığı gönderemediği için satır dosya içindedir; gerçek Happ istemcisinde görünümü doğrulayın.
- **Happ penceresi ayarları hatırlar**: toplu Happ penceresi son uygulanan değerlerle dolu açılır (panelde saklanır).
- **Kararlılık / ping**: botun her çağrıda yeniden giriş yapması (panelde bcrypt ≈ 0,4 sn — istatistiklerdeki `/api/admin/token 430 ms`) kaldırıldı: tek oturum, sürekli bağlantı, token yeniden kullanılır. Drive servisi her çağrıda yeniden kurulmuyor (yavaşlık + soket/bellek sızıntısı), tek örnek + kilit. Kullanıcı başına ek istek (N+1) kaldırıldı. Politika yokken `access_policy` turu neredeyse bedava. Bot için bellek sınırı ve günlük döndürme eklendi.
- Panelin kendi `hysteria2_watchdog` / `hysteria2_stats` işleri önceden vardı; 0,3–0,4 sn en yüksek değerdir ve ping'i etkileyen şey değildi. Yine de ping yüksek kalırsa `marzban logs | grep slow-job` ve `marzban doctor` çıktısını paylaşın.

### Önemli notlar
- Drive statik dosyadır: **HWID cihaz limiti Drive linklerinde uygulanamaz** (yalnızca panel abonelik linkinde).
- Güvenlik: sohbette paylaşılan bot belirteci, OAuth gizli anahtarı/refresh token ve zayıf Marzban parolası **ifşa olmuştur — yenileyin**.
- Elle yeniden açılan kullanıcıya, süresi dolmuş zamanlayıcı/takvim penceresi dışındaysa motor tekrar durdurur (elle durdurulanlara dokunmaz).

## v2.2 — Çok yöneticili (RBAC) sistem
Ana yönetici (panelde / `admin_ids`'te tanımlı kişiler) Telegram'dan **alt yöneticiler** oluşturur: ana menü → **👥 Alt yöneticiler** → ➕ (Telegram ID + ad). Yeni hesap **hiçbir yetki olmadan** başlar; yetkiler tek tek açılıp kapatılır, hesap istenirse devre dışı bırakılır, silinirse kullanıcıları ana yöneticiye geçer (Marzban'dan silinmez).

**Bağımsız yetkiler (hepsi varsayılan KAPALI):** kullanıcıları görme · ekleme · düzenleme (ad, durdur/başlat) · silme · süre belirleme · trafik (GB) belirleme · gruplar · cihaz limiti · kullanım süresi/saat takvimi · Happ/ek kodlar · Google Drive linki · yedek (kendi kullanıcılarının CSV dışa aktarımı) · senkronizasyon (yalnızca kendi kullanıcıları). Ek sınırlar: **kota** (en çok kaç kullanıcı), **GB sınırı**, **gün sınırı**. Hazır şablonlar: Salt okunur · Bayi · Yönetici.

**İzolasyon:** alt yönetici yalnızca *kendi oluşturduğu* (ya da size devredilen) kullanıcıları ve abonelik bilgilerini görür. Diğer yöneticilerin kullanıcılarına, ana yöneticinin ayarlarına (Google OAuth, token, client secret, Marzban parolası, ayarlar, sağlık, izleme, toplu senkron/onarım, tüm gruplar/kodlar) **erişemez**; bu bölümler yalnızca ana yöneticidir.

**4 bağımsız savunma katmanı** (yalnızca menü gizleme değil):
1. *Telegram kapısı* — her callback/metin/dosya `admin_only` içinde yetki + sahiplik açısından denetlenir; bilinmeyen her uç varsayılan olarak yalnızca ana yöneticidir.
2. *Servis katmanı* — toplu eşitleme/onarım/ek kod gibi işlevler alt yöneticiye çağrılsa bile `Forbidden` verir.
3. *API katmanı* — Marzban'a giden HER istek (`marzban_api._request`) yetki + sahiplik + sınır (GB/gün) için denetlenir; liste yanıtları süzülür. Bir işleyici unutulsa bile yetkisiz çağrı panele hiç gitmez.
4. *Veritabanı* — `user_owners`/`bot_admins` tetikleyicileri: kota (yarışsız), pasif yönetici sahiplenemez, kullanıcısı olan yönetici silinemez, sahiplik sessizce değiştirilemez; `audit_log` salt-eklemelidir (değiştirilemez/silinemez, yalnızca 365 günden eskisi temizlenir).

**Denetim kaydı (Audit Log):** kim, ne zaman, hangi kullanıcıya, ne yaptı — kullanıcı oluştur/düzenle/sil/yeniden adlandır, grup, cihaz, erişim politikası, ayar değişiklikleri, ek kodlar, eşitleme, dışa aktarım, yönetici yönetimi ve **reddedilen girişimler**. Menü: Alt yöneticiler → 📜 Denetim kaydı / 🚫 Reddedilenler (yönetici bazında da). Gizli değerler (token, şifre) asla kaydedilmez. İsteğe bağlı: `rbac_notify_denied: true` ile yetkisiz denemeler ana yöneticiye bildirilir.

**Güvenli geçiş:** yalnızca YENİ tablolar eklenir (`bot_admins`, `user_owners`, `audit_log`); mevcut tablolar, kullanıcılar, Drive linkleri ve ayarlar aynen kalır, tekrar çalıştırılabilir. Mevcut tüm kullanıcılar ana yöneticiye aittir. Gerçek `data.db` (50 kayıt) üzerinde doğrulandı.

**Sınırlar / bilinmesi gerekenler:** Drive linkleri (`alt=media&key=…`) API anahtarını içerir; *Google Drive linki* yetkisi verilen alt yönetici kendi kullanıcılarının linklerini görür. Marzban kullanıcı adları panelde benzersizdir: alt yönetici alınmış bir ad girerse "zaten var" uyarısı alır. Panelden (ana yönetici) silinen kullanıcının sahiplik kaydı bir sonraki senkronda temizlenir.

### Performans / uzun kullanım doğrulaması (bu sürümde ölçüldü)
- Panel (gerçek süreç, 12 000 istek, 25 eşzamanlı): gecikme tur boyunca **sabit** (p50 ≈ 25–37 ms), bellek 2. turda yalnızca +1 MB (plato), boşta CPU %0,4, iş parçacığı/dosya tanıtıcısı sızıntısı yok.
- Bot (4 500 panel isteği, 1 500 poll): **toplam 1 giriş** (eskiden her işlemde bcrypt ≈ 430 ms), tek kalıcı bağlantı, bellek/fd/iş parçacığı **sabit**.
- `db.init()` süreç başına bir kez (20 bin kayıtta çağrı başına 15 ms'lik bütünlük denetimi kaldırıldı), httpx istek günlüğü kapatıldı (15 sn'de bir poll günlüğü şişirmesin).
- Panelin `hysteria2_watchdog/stats` işleri eski; iş parçacığı havuzunda çalışır, ağ gecikmesini etkilemez. Sunucuda ping yüksekse bu uygulamadan değil genelde sunucu/ağdandır: `ping`/`mtr` ve `marzban logs | grep slow-job` çıktısını inceleyin.

## Neler eklendi
- **Panel → menü → Google API**: açma/kapama anahtarı, bot belirteci, izinli Telegram kimlikleri, Google anahtarları, aralık, Happ→Drive, erişim motoru, yedek ayarları, bot durumu ve olay günlüğü. Bot belirteci değişince bot kendini yeniden başlatır; yalnızca izinli kimlikler botu kullanır.
- **Kullanıcı / grup yönetimi botta**: grup oluştur-yeniden adlandır-sil, üye ekle/çıkar, grubu toplu durdur/başlat, kullanıcıyı durdur/başlat.
- **Yeniden adlandırma güvenli**: kullanıcılar panel kimliğiyle (id) izlenir; ad değişince Drive dosyası, **abonelik linki** ve Happ linki aynı kalır.
- **Device Limit**: botta gerçek cihaz sayısı, ekle/sil/engelle/sıfırla, limit değiştir; panelle aynı veri.
- **Etkin kullanım süresi (örn. 60 dk)**: yalnızca kullanıcı bağlıyken sayar, durunca bekler, kaldığı yerden sürer, süre dolunca kullanıcıyı otomatik durdurur; günlük/haftalık/aylık sıfırlama. Panelden ve bottan ayarlanır (kullanıcı + grup).
- **Saat/gün takvimi (örn. 08:00–22:00)**: başlangıç, bitiş, günler ve saat dilimi ayrı ayrı; gece yarısını geçen aralıklar; pencere dışında otomatik durdurma, içinde geri açma. Elle durdurduğunuz kullanıcıya motor dokunmaz.
- **Happ penceresi ⇄ Drive**: Happ ayarları (başlık, duyuru, destek/bilgi linki, otomatik güncelleme, direktifler) Drive dosyalarının başına yazılır; Happ ayarı kaydedilince dosyalar otomatik yenilenir.
- **Veri güvenliği**: data.db bütünlük kontrolü + otomatik yedek + panel aynası; db kaybolursa panelden/yedekten **aynı linklerle** geri kurulur. Silme için kullanıcının ardışık iki turda kayıp görünmesi gerekir; toplu silme freni vardır.
- **Arayüz dili**: bot Türkçe (`tr`) veya Türkmençe (`tm`); panel bölümü TR/EN.

## Kurulum
### Panel (Marzban)
```
tar xzf marzban-hysteria2-1.12.4-googleapi-*.tar.gz && cd marzban-hysteria2-1.12.4
sudo bash install.sh
```
Kişisel sürümde `google_api_seed.json` paketin içindedir ve **ilk açılışta otomatik uygulanır** (dosya sonra `.applied` olur). Genel sürümde kurulum sihirbazı bot belirteci/admin kimliklerini sorar (boş geçilebilir; sonra panelden girilir). Atlamak için `--no-google-api`.
Güncellemede veritabanı migrasyonu (`h4f6a7b8c9d0`) kendiliğinden çalışır, mevcut kullanıcılar etkilenmez. `VERSION` dosyası değişmez; sürüm `GOOGLE_API_VERSION` içindedir.

### Bot
```
tar xzf mzbot-googleapi-*.tar.gz && cd mzbot && sudo bash install.sh
```
Kurulum sırayla sorar: kurulum klasörü → **veritabanı (data.db) nerede?** → **mevcut data.db'niz var mı?** (varsa yolunu verirsiniz; özgün dosya değişmez, kopyası bütünlük kontrolüyle aktarılır) → bot dili → (yeni kurulumda) belirteç, kimlikler, Marzban bilgileri. Systemd servisi (`mzbot`) ve günlük yedek zamanlayıcısı kurulur. İlk açılışta bot ayarları panelle eşitler; panel ayarları asıl kaynaktır.
- Yedek: `./backup.sh` · Geri yükle: `./restore.sh <bundle-*.tar.gz | data-*.db>`
- Mevcut db'yi sonradan aktarma: `venv/bin/python migrate_db.py /yol/data.db /hedef/data.db`

## Sürümler
| Dosya | İçerik |
|---|---|
| `*-KISISEL*` | Sizin data.db (50 abonelik, aktarılmış ve doğrulanmış), config.json ve panel ayar tohumu (**gizli anahtarlar içerir — paylaşmayın**) |
| `*-GENEL*` | Hiçbir veri/anahtar yok; kurulum her şeyi sorar |

## Bilinmesi gerekenler
1. **Drive'daki statik dosyalar panelin cihaz limiti (HWID) denetiminden geçmez** — Drive HTTP başlığı/cihaz kimliği göremez. Gerçek cihaz limiti yalnızca panelin kendi abonelik linkinde uygulanır.
2. **Happ satırları dosya gövdesine yazılır** (`#providerid`, `#profile-title` vb.). Happ'in bunları gövdeden okuduğunu **gerçek bir Happ istemcisiyle** doğrulayın; okumuyorsa panelde *Drive'a da yaz* anahtarını kapatın.
3. Elle yeniden etkinleştirdiğiniz kullanıcı, süre dolmuşsa veya saat penceresi dışındaysa motor tarafından yeniden durdurulur (ayarı değiştirmeden geçilemez).
4. `config.json` içindeki `watch_username: watch_user` panelde bulunamıyor (404): izlemeyi kapatın veya doğru kullanıcıyı seçin.
5. **Güvenlik:** yüklediğiniz dosyalarda bot belirteci, Google OAuth gizli anahtarı/refresh token ve zayıf bir Marzban parolası göründü. Hepsini yenilemenizi (BotFather `/revoke`, Google Cloud'da yeni secret, güçlü Marzban parolası) öneririz.
6. Bot kendi sanal ortamında (venv) çalışır; panelin Python paketleriyle aynı ortama kurmayın.

## Test durumu
Panel: `tests/test_google_api.py` 20/20; bot↔panel uçtan uca (`gdrive-bot/tests/e2e_bot_panel.py`, gerçek panel + sahte Drive): ayar aktarımı, sync, yeniden adlandırmada link korunması, Happ→Drive güncelleme, kapalıyken duraklama, süre/takvim API, grup/cihaz, db kaybında panelden geri kurulum — hepsi geçti. Tam paneltest takımında 173 geçti; 6 başarısız test bu ortamda `hysteria` ikilisi/ağ olmadığı için (güncelleyici testindeki sabit migrasyon kimliği düzeltildi, yeniden koşulmadı).

## v2.4 — Link kilidi
- Otomatik senkron ve onarım artık toplu olarak yeni dosya/link açmaz; yanlış Google hesabı/OAuth istemcisi bağlıysa yazma durur.
- API anahtarı değişse de dağıtılmış linkler ve yeni linkler aynı (sabit) anahtarı kullanır. Eski anahtarı Google Cloud'da silmeyin.
- Eski linkleri geri getirme (önce deneme, sonra `--apply`):
  `docker compose exec gdrive-bot python sync.py restore-links [eski.db] [--apply]`
- Eski hesap geri alınamıyorsa (tüm linkler değişir): `... python sync.py accept-new-links --apply`
- Kurulum journald'ı 500M / 7 gün ile sınırlar.

## 2.6.0 — Link güvenliği (Türkçe)

Eski linkler artık bot açılışında OTOMATİK tanınır; aşağıdaki 3. ve 4. adımlar gerekmez.

- Pakette hazır bot veritabanı artık YOK; kurulum yalnızca sizin yedeğinizdeki / panel aynasındaki kayıtları kullanır.
- Drive dosyaları hiçbir zaman silinmez: silinen kullanıcının dosyası boşaltılır, aynı adla geri gelirse aynı link çalışır.
- Bir kullanıcıya daha önce verilmiş tüm linkler güncel içerikle beslenir.
- `marzban backup` artık son 14 yedeği ve botun kendi yedeklerini saklar.

### Kurulum
1. Önce: `marzban backup` ve dosyayı bilgisayarınıza indirin.
2. Paketi açın, klasörde `sudo bash install.sh` (mevcut kurulum algılanır).
3. Kurulumdan sonra birkaç dakika bekleyin; senkron kendiliğinden çalışır.

Bu kişisel paket gizli anahtarlar içerir (`google_api_seed.json`): GitHub'a veya başkasına GÖNDERMEYİN.

## 2.7.0 — Senkron artık Drive'ın gerçek durumuna bakar

- Her turda dosya listesi alınır: eksik, çöpteki veya içeriği eski dosya bulunur ve düzeltilir.
- Panelden Happ satırları alınamazsa hiçbir dosyaya dokunulmaz.
- Yalnızca trafik sayacı değiştiyse sonuçta ayrı satırda gösterilir.
- Hız sınırı/ağ hatasında kalanlar 5 dakikalık turlarda (en çok 3 kez), sonra normal senkronda tekrar denenir.
