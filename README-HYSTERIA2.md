# Marzban 0.8.4 + Hysteria 2

by xd ([@yone_xd](https://t.me/yone_xd)) & bugbusta ([@art_servers](https://t.me/art_servers))

Marzban v0.8.4 üzerine eksiksiz Hysteria 2 entegrasyonu. Hysteria 2, Xray JSON'una **eklenmez**; ayrı, denetlenen bir
süreç olarak çalışır (resmi `hysteria` v2.13.0 ikilisi, Docker imajına sabit sürüm + sha256 doğrulamasıyla kurulur).

## Kurulum

```bash
tar xzf marzban-hysteria2-0.8.4.tar.gz && cd marzban-hysteria2-0.8.4
sudo bash install.sh install
```

**Hızlı kurulum (Blitz gibi, varsayılan):** Hysteria 2 adımında yalnızca **SNI** (ör. `bts.com`, `www.google.com`) ve UDP port sorulur;
gerisi otomatiktir: hysteria'nın kendi `cert` komutuyla kendinden imzalı sertifika + **pinSHA256**, rastgele **Salamander obfs** parolası,
SNI sitesine **masquerade proxy**, sunucunun herkese açık **IPv4** adresi (tespit edilemezse sorulur). Alan adı/CA gerekmez; linkte
`insecure=1&pinSHA256=…&obfs=salamander&obfs-password=…` bulunur. Aynısı dashboard'da **Hysteria 2 → Durum → Hızlı kurulum** ile ve
`POST /api/hysteria2/quick-setup` ile yapılır. Yedekteki alan adı + gerçek sertifikayı kullanmak isterseniz kurulumda 2. seçenek (ya da
`--hysteria-domain`) vardır; bu modda da Salamander obfs önerilir ve varsayılan olarak sorulur. **DPI/QUIC filtresi olan ağlarda obfs şarttır:**
obfs'siz düz QUIC engellenebilir ve SNI açıkça görülür.

Kurulum sırasında **"Marzban backup var mı?"** diye sorulur. `y` deyip yolu verirseniz (`.tar.gz` ya da içinde
`backup_*.tar.gz` olan klasör) şunlar otomatik geri yüklenir:

| Yedekteki dosya | Hedef |
|---|---|
| `db_backup.sqlite` (yoksa/bozuksa `marzban_data/db.sqlite3`) | `/var/lib/marzban/db.sqlite3` (bütünlük kontrolünden sonra) |
| `db_backup.sql` (MySQL/MariaDB) | DB konteyneri sağlıklı olunca içe aktarılır |
| `.env`, `docker-compose.yml` | `/opt/marzban/` (imaj satırı yerel Hysteria'lı derlemeye çevrilir; mysql/mariadb servisleri korunur) |
| `marzban_data/certs/*` | `/var/lib/marzban/certs/` (anahtarlar 0600) |
| `marzban_data/xray_config.json` | `/var/lib/marzban/xray_config.json` |

Yedekteki sertifikalardan, Xray/dashboard'un kullandığı ve Marzban host kayıtlarında geçen alan adları bulunur; liste
gösterilir, seçtiğiniz alan adı + sertifika ile Hysteria 2 ayarları (TLS=manual) **önceden doldurulur ve gerçek ikiliyle
doğrulanır**. Doğrulama başarısızsa ayarlar *kapalı* kaydedilir; kurulum bozuk servis bırakmaz.
Mevcut `/var/lib/marzban` silinmez, `.pre-restore-<zaman>` olarak kenara alınır. Arşiv; mutlak yol, `..`, link/özel dosya
içeriyorsa reddedilir.

Seçenekler: `--backup PATH`, `--no-backup`, `--database sqlite|mysql|mariadb`, `--hysteria-port N`,
`--hysteria-domain ALAN`, `--hysteria-sni SNI`, `--hysteria-public-ip IP`, `--no-obfs`, `--no-hysteria-setup`, `--no-start`, `--keep-ipv6`, `--yes`. Kaynak başka yerden indirilecekse
`MARZBAN_H2_TARBALL_URL` (+ `MARZBAN_H2_SHA256`) verilir.

**IPv6 kullanılmaz:** kurulum IPv6'yı sysctl ile kapatır (`--keep-ipv6` ile atlanabilir); Hysteria 2 yalnız IPv4 dinler,
şema/arayüz IPv6 adres kabul etmez.

**Geri yükleme notları:** yedekteki `docker-compose.yml` içindeki, sunucuda bulunmayan özel bind-mount'lar (ör. `/opt/marzban/custom/*.py`)
otomatik devre dışı bırakılır (özgün dosya `restore-<zaman>/docker-compose.original.yml` içinde kalır); yedekte `/opt/marzban/custom`
dosyaları yoksa o özelleştirmeleri ayrıca kopyalamanız gerekir. `XRAY_EXECUTABLE_PATH` yoksa imajdaki Xray kullanılır.
Eski bağımsız Hysteria YAML'ı bulunursa içe aktarılır; `kullanıcı:parola` biçimindeki istemci kimlikleri kabul edilir.
Alan adı/sertifika önden doldurulmasını elle çalıştırmak için:
`cd /opt/marzban && docker compose run --rm --no-deps marzban python -m app.hysteria2.bootstrap scan|legacy|apply ...`

Kurulumdan sonra **Hysteria portunu UDP olarak** güvenlik duvarında/sağlayıcı panelinde açın (QUIC yalnız UDP'dir;
TCP'nin açık olması yetmez). Güvenlik duvarına kurulum dokunmaz.

## Yönetim

`marzban up|down|restart|logs|status|backup|cli|update|check-update|doctor|tune` komutları kurulur. `marzban update` imajı Docker Hub'dan
çekmez; aşağıdaki güvenli güncelleyiciyi (`marzban-update apply`) çalıştırır (Hysteria 2 kaybolmasın diye).

Kod değiştirdikten sonra: `cd /opt/marzban && docker compose build && docker compose up -d`
Yalnız yeniden başlatma: `marzban restart`.

## Dashboard

Menü → **Hysteria 2**: Durum, Ağ ve host, TLS ve sertifikalar, Gelişmiş, Tanılama, **JSON**. Telefonda tam ekran açılır, sekmeler
kaydırılır, alt çubuk (Kapat / Kaydet ve uygula) her zaman sığar. Servis kapalıyken Başlat pasiftir; "Etkinleştir ve uygula" düğmesi çıkar.
Kendinden imzalı TLS seçilip sertifika yoksa uygulama sırasında otomatik üretilir.

**JSON sekmesi:** Hysteria 2'nin yerel sunucu yapılandırması (Xray JSON'undan bağımsız; formlarla aynı tek kaynak). Doğrula (sözdizimi satır/sütun,
şema yolları, gerçek `hysteria` ikilisiyle deneme, fark listesi), Uygula (revizyon çakışmasında 409), Sıfırla, Varsayılanı yükle, Dışa/İçe aktar,
yedekleri görüntüle/geri yükle, "Son çalışan yapılandırmaya dön", kaydedilmemiş değişiklik uyarısı. Sırlar maskelidir; Marzban'ın yönettiği
alanlar (`trafficStats`, `auth.http.url`, `auth.userpass`, `acme.dir`) değiştirilemez.
Kullanıcı oluştur/düzenle penceresinde Hysteria 2 kartı (şifre, bağlantı, QR, istemci yapılandırması, trafik, çevrimiçi,
kick, kimlik bilgisini iptal). Çeviriler EN/RU/FA (zh için İngilizceye düşer).

* Ayrı alanlar: bind adresi, public hostname/alan adı/IP, TLS SNI, sertifika hostname, istemci portu (UDP portu sabit 443 değildir; varsayılan 8443).
* Sertifika: ACME (Let's Encrypt/ZeroSSL; HTTP-01, TLS-ALPN-01, DNS-01), manuel dosya yolu, PEM yükleme, kendinden imzalı (pinSHA256 ile).
  Teşhis: bitiş, yayıncı, subject, SAN, anahtar eşleşmesi, zincir, izinler, "herkese açık güvenilir" doğrulaması. TLS doğrulaması asla sessizce kapatılmaz.
* Kimlik doğrulama: HTTP backend (varsayılan; durum/süre/kota Marzban'dan canlı kontrol edilir) veya statik userpass.
* Trafik: Stats API (yalnız loopback, rastgele gizli anahtar), `clear=1` ile çift sayım olmadan kullanıcı/admin/node kullanımına işlenir; kota dolunca kick.

## API

`/api/hysteria2/` altında (yalnız sudo admin): `status`, `settings` (GET/PUT), `start|stop|restart|sync` (POST), `logs`,
`config/preview` (maskeli), `certificates` (GET), `certificates/inspect|upload|self-signed` (POST), `certificates/ip-notes`,
`diagnostics`, `diagnostics/port/{port}`, `online`, `users/{u}` (bağlantı/trafik), `users/{u}/qrcode`, `users/{u}/client-config`,
`users/{u}/revoke`, `users/{u}/kick`; JSON editörü: `config/json` (GET/PUT), `config/json/default`, `config/json/validate` (POST),
`quick-setup` (POST: sni, port, public_host, obfs, masquerade), `config/json/export`, `config/backups` (+`/{ad}`, `/{ad}/restore`), `config/rollback`. Şema: `/docs`.

## Testler

`pytest tests` — gerçek uygulama, gerçek `hysteria` sunucusu ve istemcisi (loopback), migrasyon yukarı/aşağı; installer geri yükleme
mantığı ayrıca sentetik yedekle denenmiştir.

## Bilinen sınırlar (dürüst liste)

* Gerçek ACME/Let's Encrypt/ZeroSSL ve IP sertifikası düzenleme dış ağ gerektirir; arayüz/yapılandırma/hata yolları test edildi, canlı CA düzenlemesi **bu ortamda denenmedi**. IP sertifikası "düzenlendi" demeden önce doğrulanır.
* Dışarıdan gelen UDP erişimi sunucudan doğrulanamaz; başka ağdan Hysteria 2 istemcisiyle deneyin.
* Hysteria SIGHUP ile yeniden yüklemez: ayar uygulama = doğrulanmış yeniden başlatma (hata olursa otomatik geri alma). `kick`, istemcinin bir sonraki trafiğinde uygulanır.
* Docker imaj derlemesi, MySQL/MariaDB dökümü içe aktarma ve gerçek `docker compose up` bu geliştirme ortamında çalıştırılamadı; installer mantığı sahte `docker` ile (`tests/test_installer.py`), geri yükleme/sertifika/alan adı algılama gerçek dosyalarla test edildi.

## 1.5.0 fixes
- User edit dialog: link wraps fully and the copy button works on plain-http panels (textarea fallback inside the dialog, manual-select hint if the browser blocks it).
- "Disabled on the server" hint follows the real state (inbounds refreshed after every Hysteria 2 change; the edit form is no longer reset by that refresh).
- Link/QR/client-config no longer fail while the service is off; the card explains the state (`server_enabled`, `link_problem`).
- Self-signed and untrusted manual certificates always get `insecure=1&pinSHA256=` in links, Clash Meta, sing-box and client-config.
- `/api/hysteria2/status` now reports `tls` health (ACME not issued etc.), `client` summary and `integration` version.
- Dashboard HTML is served with `Cache-Control: no-cache`.
- ACME with a borrowed domain (e.g. google.com) can never issue a certificate: use Quick setup (self-signed + pin + obfs).

## 1.6.0 — performance and robustness
Measured on a synthetic panel with 20,000 users (SQLite):

| Job | before | after |
|---|---|---|
| `review` (limit/expiry/on-hold check) | 0.26 s, 194 MB peak | 0.03 s, 158 MB peak |
| usage recording, 8,000 active users | 0.20 s | 0.08 s |

What changed:
- `review` selects only users that are over their limit / expired / due for a reminder **in SQL** and loads them in batches of 200, instead of loading every active user every 10 s.
- Usage recording reads only the users that had traffic (was: the whole users table each tick; plus an O(n²) list lookup).
- SQLite gets WAL, `busy_timeout=30s`, 32 MiB cache, `synchronous=NORMAL` (`SQLITE_TUNING=0` turns it off) — dashboard, subscriptions and Hysteria auth no longer wait on the background writers.
- Alembic `h2b2c3d4e5f6` adds indexes on `users.status/expire/admin_id/online_at` (idempotent, no data touched).
- Hysteria 2 stats are written with a fixed number of batched queries; the account cache is updated in place instead of being reloaded every tick.
- `MALLOC_ARENA_MAX=2` in the Docker image (glibc per-thread arenas make long-running threaded Python grow).
- `SLOW_JOB_SECONDS` (default 2): background jobs slower than this are logged as `slow-job <name> took N s`.
- `USERS_LIST_MAX_LIMIT` (default 0 = unlimited): caps `GET /api/users`; a bot listing 20k users in one call costs ~30 s of CPU.
- Optional `.env` tuning for big panels: `JOB_RECORD_USER_USAGES_INTERVAL=30`, `JOB_REVIEW_USERS_INTERVAL=30`.

Also: ACME pre-check (blocks certificates that can never be issued, e.g. google.com), TLS health in status, certificate discovery, legacy config import, a missing self-signed certificate is re-issued on start, link/QR work while the service is off.

Note: with WAL the database is `db.sqlite3` + `db.sqlite3-wal` + `-shm`; copy all three (or use the installer's backup, which archives the whole directory).

## 1.7.0 — kurulum üstüne kurulum, güncelleme, güç modları, cihaz limiti

### Mevcut Marzban üstüne kurulum
`install.sh` çalışınca sunucuda Marzban varsa (`/opt/marzban` ya da `marzban` imajlı bir konteyner) bunu bulur ve sorar. Evet derseniz:
1. SQLite veritabanı **çevrimiçi yedekleme API'siyle** tutarlı kopyalanır (MySQL/MariaDB ise `mysqldump`), `.env`, `docker-compose.yml`, `certs` ve `xray_config.json` ile birlikte
   `/root/marzban-backups/pre-install-<zaman>.tar.gz` olarak yazılır (`marzban backup` ile aynı düzen) ve bütünlük kontrolünden geçer. Yedek doğrulanmadan hiçbir şey durdurulmaz.
2. Veritabanının alembic sürümü bu sürümde **tanınmıyorsa** (yani daha yeni bir Marzban'dan geliyorsa) kurulum, hiçbir şeye dokunmadan durur: geri sürüm düşürme veri bozar.
3. Eski yığın durdurulur (**volume'lar silinmez**), eski kurulum dizini `/root/marzban-backups/old-marzban-dir-*` altına taşınır, yedekteki kullanıcılar, ayarlar, sertifikalar ve panel şifresi yeni kuruluma aktarılır.
4. Yükseltme: yeni imaj derlenir, migrasyonlar çalışır, kullanıcı/UUID/abonelik değişmez.

Yukarı akış (Gozargah/Marzban) için daha yeni bir sürüm varsa (GitHub erişilebilirse) **sorulur**; bu sürüm 0.8.4 tabanlıdır, otomatik birleştirme yapılmaz.
Xray çekirdeği imaj derlenirken son sürümüyle indirilir.

### Eski Hysteria kalıntıları
Kurulum, Marzban dışındaki eski Hysteria'ları arar: systemd servisleri, `/etc/hysteria`, `/usr/local/bin/hysteria`, `/opt/hysteria*`, `/root/hysteria*`, cron satırları,
`hysteria` adlı konteynerler. **Çalışmayan** kalıntılar `/root/marzban-backups/old-hysteria-<zaman>/` altına yedeklenip silinir (varsayılan: evet).
**Çalışan** bir Hysteria (ör. Blitz paneli ya da bir bot yönetiyorsa) varsayılan olarak **dokunulmaz** (kullanıcılarını koparır, UDP portunu da tutuyordur); durdurmak ayrıca sorulur.
`--keep-old-hysteria` ile bu adım atlanır. Kurulumdan önce yalnızca okuyan rapor için: `bash scripts/marzban-diagnose.sh` (parolalar maskelenir, hiçbir şey değiştirmez).

### Güncelleme (GitHub)
Panel: menü → **System → Updates** (arayüz dili: en/ru/fa/zh; Türkçe çeviri yok) — boş alana `kullanici/depo` yazın (ya da kurulumda `--update-repo kullanici/depo`). Kanal: `release` (son sürüm) ya da `branch`.
`marzban check-update`: güncelleme yoksa açıkça **"Güncelleme yok. Sürüm X güncel."** der. `marzban update` / panelde **Uygula**.

Güvence verdiğimiz şeyler:
* Panel, yeni imaj indirilip derlenirken **çalışmaya devam eder**; kesinti yalnız en sondaki konteyner değişiminde (saniyeler) olur.
* Güncellemeden önce veritabanının tutarlı yedeği alınır. Migrasyon **canlı veritabanının kopyasında**, ağsız bir konteynerde denenir; kullanıcı/admin/proxy satır sayıları değişirse güncelleme iptal edilir, canlı DB'ye dokunulmaz.
* Sağlık kontrolü + kararlılık penceresi + yeniden başlatma sayısı + kullanıcı sayısı kontrolü; başarısızsa önce eski imaja, gerekirse yedekten veritabanına **otomatik geri dönülür**.
* Arşiv güvenli açılır (mutlak yol, `..`, link, özel dosya reddedilir); release'te `.sha256` varsa doğrulanır; `VERSION` etikete eşit olmalıdır.
* Kullanıcılar silinmez; "otomatik güncelle" kapatılabilir.

Sınırlar (dürüst): panel yalnız bir **istek dosyası** yazar, işi sunucudaki root yardımcı (systemd path/cron) yapar; sudo yönetici güncelleme deposunu değiştirebilir (host depo adını yeniden doğrular ama depoya güvenmek sizin kararınızdır).
MySQL/MariaDB için mantıksal döküm alınır, deneme (rehearsal) atlanır ve **otomatik uygulanmaz**. Gerçek docker derlemesi, systemd ve canlı GitHub bu geliştirme ortamında denenmedi.
Sürüm çıkarmak için: `VERSION` dosyasını artırıp `git tag vX.Y.Z && git push --tags` (`.github/workflows/release.yml` tar.gz + sha256 üretir).

### Güç modları ve ağ ayarları (panelden)
Menü → **System → Performance**: **Otomatik / Düşük / Orta / Tam güç**. Otomatik: RAM/CPU/kullanıcı sayısına göre SQLite önbelleği, bağlantı havuzu ve arka plan iş aralıklarını kendisi ayarlar
(kullanıcı çoğaldıkça yoklama aralığı **uzar**, panel yavaşlamaz; kullanım kaybolmaz, sadece biriktirilir). `.env`'de elle yazdığınız değer her zaman kazanır.
Aynı ekranda sunucu ayarları: **klasik cubic + fq_codel adil kuyruk** (her zaman; tek bir yoğun kullanıcı herkesin pingini şişirmez), **QUIC/UDP tamponları (≥7,5 MiB)**, TCP Fast Open, MTU probing, IPv6 kapalı; hepsi tek tek açılıp kapanır. Panel konteynerdir ve `/proc/sys`'e yazamaz,
bu yüzden istek dosyasıyla `marzban-tune` çalıştırılır (`sysctl.d/99-marzban.conf`; geri almak için `marzban-tune --revert`). Yalnızca **yükseltir**, sunucunun mevcut daha yüksek değerini düşürmez.
Sınır: LXC/OpenVZ gibi sanallaştırmalarda çekirdek ayarları salt okunur olabilir; bu durumda arayüz "uygulanamadı" der. Ping, Xray/Hysteria dışında ağ yoluna da bağlıdır; bu ayarlar kuyruk gecikmesini ve yük altındaki dalgalanmayı azaltır, hattın kendisini hızlandırmaz.
`marzban doctor` / panel → System → Health: veritabanı bütünlüğü, migrasyon, disk/RAM/dosya limiti, tıkanıklık denetimi/kuyruk, UDP tamponu, IPv6, Xray/Hysteria süreçleri.

### Cihaz limiti (HWID)
Kullanıcı başına / yönetici başına / genel limit; cihaz kimliği abonelik isteğindeki `x-hwid` başlığıdır, **IP kimlik değildir**; sunucuda HMAC ile saklanır.
Panel: menü → **Device limit**, kullanıcı penceresinde cihaz listesi (engelle/sil/elle ekle). Ayrı (Google API tabanlı) abonelik servisi için `integrations/subscription-gateway/` (anahtar `mdl_…`, yalnız `POST /api/device-limit/verify`); doğrulama yapılamazsa **kapalı başarısızlık** (veri verilmez).
**Bağlantı düzeyinde cihaz zorlaması YOKTUR:** Xray ve Hysteria 2 bağlantıda cihaz kimliği görmez. Limit yalnız abonelik/yapılandırma teslimatında uygulanır; zaten teslim edilmiş bir yapılandırma çalışmaya devam eder.
Apps Script istek başlıklarını okuyamaz. HWID istemcinin beyanıdır. HWID gönderen istemciler (Remnawave belgelerine göre): Happ, v2RayTun, Incy, RenoarX, DeskBox, Koala Clash, FlClashX, Prizrak-Box, Passwall-OpenWRT; Throne/Shadowrocket/Clash Mi/Karing varsayılan kapalıdır, diğerleri gönderdiği varsayılmaz.
`missing_hwid_policy=allow` iken HWID göndermeyen istemci sayılmaz; `deny` ile reddedilir.

## 1.8.0 — performans, kararlılık, cihaz limiti (IP / HWID / Google APIs)

**Kararlılık / hız (90-100 kullanıcılı, 80 aktif istemcili yerel yük testiyle ölçüldü)**
- Cihaz-limit ayarı artık yanıt üretilirken veritabanına gitmiyor (kilit altında DB okuması bağlantı havuzunu kilitleyip paneli donduruyordu). Ayar önbellekten sunulur, arka planda yenilenir.
- Kullanıcı listesinde kullanıcı başına 3-4 ek sorgu (N+1) kaldırıldı: eşzamanlı liste isteği ~9 → ~42 istek/sn.
- Panel arayüzü gzip ile sıkıştırılıyor (2,8 MB → ~0,8 MB) ve hash'li dosyalar 1 yıl önbelleğe alınıyor; abonelik yanıtları sıkıştırılmaz.
- SQLite bağlantı havuzu 5+10 → 20+40 (`SQLITE_POOL_SIZE`, `SQLITE_POOL_OVERFLOW`), havuz beklemesi 15 sn ile sınırlı.
- Ölçüm: abonelik yanıtı medyan ~14 ms (p95 ~30 ms), RAM ~175-185 MB ve 10 dakikalık testte sabit. Sunucudaki 700-800 MB'ın kaynağını görmek için: `marzban doctor` / `bash marzban-diagnose.sh` → "performance" bölümü (süreç/konteyner RAM, swap, bağlantı sayısı, yavaş işler, boş kimlik bilgili satırlar).

**Cihaz limiti**: IP / HWID / HWID→IP sayımı, gözlem modu, Users sekmesinde çoklu seçim + önizleme + toplu uygula, kullanıcı satırında 📱 n/L, abonelik sayfasında "Devices: n / L", API sekmesinde curl örnekleri, `/api/device-limit/overview` ve `/bulk`.
- Yalnızca abonelik teslimi sırasında sayılır; bağlantı düzeyinde cihaz engelleme YOKTUR. IP sayımı yaklaşıktır (CGNAT, IPv4/IPv6 geçişi).
- Google APIs ağ geçidi: gerçek istemci IP'si `X-Forwarded-For`'un sağından alınır (`PROXY_HOPS`), upstream isteği tekrar sayılmaz. Apps Script başlık/IP göremez; Cloud Run/Functions kullanın (Dockerfile dahil).

**Trojan "password is not specified"**: eksik/boş kimlik bilgili satırlar panel açılışında onarılır; çift kodlanmış JSON olan sağlıklı satırlara dokunulmaz. Onarılan kullanıcılar abonelikleri yenilemelidir.

**Kurulum**: tek komut; Marzban varsa soru sormadan yedekler (`/root/marzban-backups`), yeni imajı ÖNCE derler (derleme başarısızsa eski panel çalışmaya devam eder), üstüne kurar; Hysteria 2 yoksa varsayılanlarla otomatik açar; Marzban ve yedek yoksa sıfırdan kurar. `--repo SAHIP/REPO` ile GitHub'dan indirir; `--ask-hysteria` ile eski sorulu kurulum.

## 1.9.0 — gruplar, abonelik başlıkları, NAT kontrolü, DB bakımı

**Gruplar** (panel menüsü → *Groups*; API: `/api/groups`)
- Bir grup: ad, açıklama, ortak **cihaz limiti**, (isteğe bağlı) **VPN protokol listesi**, abonelik **marka ayarları**.
- Cihaz limiti sırası: kullanıcı > grup > admin > genel varsayılan. Kullanıcıya yazılan limit her zaman kazanır.
- Toplu işlemler (önizleme = `dry_run`, sonra uygula): kullanıcıları gruba taşı; protokol **ekle / çıkar / tam ayarla** (seçim: isim listesi, tüm kullanıcılar, grup, durum, admin). Eski kullanıcılara tek tek Hysteria 2 açmak yerine: *Bulk actions → Add VPN protocols → hysteria2 → Preview → Apply* (97 kullanıcı ≈ 1 sn). Hiçbir kullanıcı protokolsüz bırakılmaz.
- Kullanıcı oluştururken / düzenlerken grup seçilebilir; grup protokolleri eksikse eklenir (hiçbir şey silinmez; tam eşitleme için grubun *Apply protocols* düğmesi).

**Abonelik başlıkları** (grup > genel > ortam değişkeni): başlık (`profile-title`), duyuru metni (`announce`, base64), destek linki, otomatik güncelleme aralığı (`profile-update-interval`) — her biri *Inherit / Hide (kaldır) / Custom*. Config adı şablonu: `{GROUP} | {REMARK} | {USERNAME}` (`{REMARK}` zorunlu; izinli değişkenler arayüzde listelenir; bozuk şablon adı değiştirmeden bırakır). *Branding (all users)* sekmesinden genel, grup formundan gruba özel.

**Hysteria 2 — NAT / port yönlendirme** (Hysteria 2 → Network → *Public IP behind NAT*): genel IPv4 + dışarıdan görünen port girilir. Kontrol **tek seferlik**: kurulu `hysteria` istemcisi ile gerçek bağlantı denenir (sunucu cevap verirse "reachable"); aynı (ip, port) bir daha test edilmez. Kaydedilince IP için sertifika otomatik istenir (http-01 / tls-alpn-01; yönlendirici TCP 80 veya 443'ü de yönlendirmeli). CA vermezse çalışan sabitlenmiş (pinned) self-signed sertifika **geri yüklenir**, istemciler bozulmaz. Dürüst sınır: kontrol sunucunun içinden yapılır; hairpin NAT desteklemeyen yönlendiricilerde başarısızlık "doğrulanamadı" sayılır (kanıt değil) ve *Continue anyway* ile devam edilebilir. IPv6 kullanılmaz; özel/CGNAT adresler reddedilir.

**Uzun kullanımda yavaşlama**: saatlik kullanıcı/node trafik satırları (`node_user_usages`, `node_usages`) sonsuza kadar büyüyordu. Gece işi (`USAGE_RETENTION_DAYS`, varsayılan 180, 0 = sınırsız) eski satırları parça parça siler (toplam kullanım `users.used_traffic` etkilenmez) ve SQLite için `PRAGMA optimize` + WAL truncate yapar.

Not: Google APIs botu ayrı paketlir (`marzban-gdrive-bot-1.0.0`).

## 1.9.1 — düzeltme + pratik grup yönetimi
- **Düzeltme:** Hysteria 2 penceresi açılırken NAT kartındaki bir bileşen yüzünden çöküyor ve panel login ekranına atıyordu; giderildi.
- **Kullanıcı listesinde seçim:** her satırın yanında onay kutusu, başlıkta "sayfayı seç"; seçince altta tek satırlık işlem çubuğu çıkar: *Move to group…* (tek adımda taşır; "+ New group…" ad ve limit ile grubu oluşturup seçilenleri ekler), *Limit* (yaz → Set limit; ⋯ ile ∞ / varsayılana dön), *Protocols* (+/− protokol). Sayfa seçilince "Select all N" ile filtreye uyan herkes seçilebilir. Sorusuz, tek adım; sonuç bildirim olarak görünür.
- **Gruba göre filtre:** arama çubuğunun yanında; grup listesinde üye sayısına tıklayınca o grubun üyeleri listelenir (`GET /api/users?group_id=`; 0 = grupsuz).
- **Grup penceresi sadeleşti:** ad + limit yazıp *Create*; listede limit doğrudan düzenlenir; protokol ve marka ayarları *More…* altında.
- Gruba taşırken grubun limiti varsa, üyelerin kişisel limitleri temizlenir (aksi halde kişisel limit sessizce kazanırdı); API'de `clear_user_limits`.


## 1.10.0 — Hysteria 2 hosts, çok örnek, otomatik sertifika, temizlik

**Hosts ekranında Hysteria2** (menü → Hosts → *Hysteria2*): Marzban host kartlarının aynısı; her kart bir Hysteria 2 girişidir
(remark, adres = IP veya alan adı, port, SNI; *Advanced*: açma/kapama, sil, **çoğalt**, yukarı/aşağı, sunucu UDP portu, sertifika modu,
obfs, kamuflaj sitesi, bant sınırı, allow insecure). IP/alan adı **yalnızca burada** girilir; istemci linkleri, abonelik ve QR bunu kullanır
(ayrı "public IP / client host" alanı yoktur).

* **Çoğalt = birebir kopya**: aynı IP, aynı port, aynı ayarlar. Sonra istediğiniz alanı değiştirirsiniz; adres/port/sertifika modu değişince
  gerekli işlemler (yeni örnek, sertifika kontrolü) kendiliğinden yapılır.
* **Örnekler**: aynı *sunucu UDP portunu* paylaşan host'lar tek `hysteria` sürecidir (obfs / kamuflaj / bant / sertifika aynı olmalı; değilse
  kayıt "farklı port verin" hatasıyla reddedilir). Farklı sunucu portu = ayrı süreç. Ayar uygulanırken yalnızca yapılandırması değişen süreçler
  yeniden başlar; diğerlerinin bağlantıları kesilmez. Başarısızlıkta eski yapılandırma geri yüklenir.
* **Otomatik sertifika (Auto)**: kayıttan sonra arka planda sırayla: (1) sertifika var mı → (2) UDP port yönlendirmesi (adres+port başına bir kez,
  hatırlanır) → (3) CA adrese ulaşabilir mi (DNS, TCP 80/443) → (4) istek ve **gerçekten verildiği doğrulanır**. Herhangi bir adım olmazsa
  sabitlenmiş (pinned) self-signed sertifika yerinde kalır; istemciler çalışmaya devam eder. Sonuç kartta görünür; yenileme düğmesi kontrolü tekrar çalıştırır.
  Not: sertifika türü değişince (pin'li → herkese açık) bağlantılar değişir; abonelik kullanan istemciler kendiliğinden güncellenir.
* **Haftalık temizlik**: hiçbir host'un kullanmadığı ve 7 günden eski sertifika/anahtar dosyaları, kullanılmayan örnek (port) verileri ve
  adresi kalmamış ACME sertifikaları silinir (`POST /api/hysteria2/certificates/cleanup?dry_run=true|false`, panelde *Hysteria 2 → Status → Review*).
  Bir host'un işaret ettiği dosyaya yaşı ne olursa olsun dokunulmaz.
* **Hysteria 2 penceresi** sadeleşti: *Status* (örnekler, başlat/yeniden başlat, senkron, temizlik, log), *Settings* (sunucu geneli),
  *Diagnostics*. Alan adı/host/sertifika ayarları artık Hosts'ta. Kaldırıldı: JSON editörü ve config yedekleri (artık host'lardan üretilen
  yapılandırma tek kaynak; üretilen YAML `GET /api/hysteria2/config/preview`), NAT kartı (host kartındaki kontrol yerini aldı).
* **Eski kurulumlar**: tek sunuculu ayar (network/tls/obfs/masquerade) ilk host olarak otomatik görünür. Hosts ekranından kaydedene kadar
  eski API (`PUT /settings`, `quick-setup`) aynen çalışır.
* **Kullanıcı**: her host için ayrı link (kullanıcı penceresi, abonelik, QR `?host=`, `client-config?host=`).

**Hız / kararlılık**: ayarlar 5 sn önbellekte, abonelik girdileri ayar değişmedikçe yeniden üretilmez; hesap önbelleği oturum açma yolunu
bloklamadan arka planda yenilenir (değişiklikte en çok 0,3 sn'de bir yeniden yükleme); auth backend dinleme kuyruğu 5 → 256 (yeniden bağlanma
fırtınasında girişler beklemez); durum yoklaması 3 sn zaman aşımı; yetenek sorgusu ikili dosya başına bir kez; sertifika/NAT işleri ayrı
iş parçacıklarında ve kilit tutmadan beklerler.

**Derleme**: Docker artık paneli kaynaktan derler (`node` aşaması, yalnız `vite build`). Elle: `bash build_dashboard.sh` (tsc dahil).

## 1.11.0 — Sıralama, host değişkenleri, Xray için otomatik sertifika

**Host/protokol sıralaması.** Hosts ekranında her grubun (inbound'lar ve *Hysteria2*) yanında ↑ ↓ düğmesi var. Sıra kaydedilir ve **tüm abonelik
formatlarında** (v2ray, Clash, sing-box…) aynen uygulanır; core JSON'u düzenlemek gerekmez. Sıralanmamış gruplar JSON sırasıyla sonda kalır.
Hysteria2 grubunun içindeki host'ların sırası da abonelikteki sırasıdır.

**Host değişkenleri.** Hysteria2 host'un remark alanı Marzban host'larıyla aynı değişkenleri destekler (kartta ⓘ ile liste):
`{SERVER_IP} {SERVER_IPV6} {USERNAME} {DATA_USAGE} {DATA_LEFT} {DATA_LIMIT} {DAYS_LEFT} {EXPIRE_DATE} {JALALI_EXPIRE_DATE} {TIME_LEFT}
{STATUS_TEXT} {STATUS_EMOJI} {PROTOCOL} {TRANSPORT}`. (Adres alanı değişken almaz: sertifika sabit bir IP/alan adına bağlıdır.)

**Core JSON'da otomatik sertifika** (`app/autocert`). TLS inbound'unda sertifika dosya yolu yazmak yerine yalnızca alan adını
`tlsSettings.serverName` içine yazın ve `"certificates"` alanını boş bırakın (ya da `"certificateFile": "auto"`):
```json
"tlsSettings": { "serverName": "vpn.example.com", "alpn": ["h2"], "certificates": [] }
```
* Panel alan adını JSON'dan **kendisi bulur** (kaydetmeden önce de, editördeki metinden), Let's Encrypt (HTTP-01, bu sunucuda TCP 80) ile sertifika alır,
  `/var/lib/marzban/certs/<alan-adı>/` altına yazar ve Xray'e giden yapılandırmaya yolları kendisi koyar. Kayıtlı JSON dosyanız değiştirilmez.
* Sertifika gelene kadar geçici self-signed sertifika sunulur; **Xray her zaman açılır**. Alan adı olmayan (yalnız IP) kurulumlara ve açık dosya yolu yazılmış
  inbound'lara dokunulmaz.
* **Otomatik yenileme**: bitmeden (varsayılan 30 gün) yenilenir, sertifika değişince core tek seferde yeniden başlatılır.
* **Silme**: hiçbir inbound'un kullanmadığı sertifikalar 1 hafta / 2 hafta / 1 ay (varsayılan) / 3 ay sonra silinir ya da hiç silinmez
  (Core Settings → *Certificates*). Tek tek "Keep even when unused" ile korunabilir, elle silinebilir (kullanımdayken silinemez).
* **Elle ekleme**: aynı panelde alan adı yazıp *Add*; sertifika JSON'a yazmadan da alınır.
* **Yedek/geri yükleme**: sertifikalar ve hesap anahtarı `/var/lib/marzban/certs` içindedir, kayıt defteri veritabanındadır; `marzban backup` ikisini de alır,
  geri yüklemede dosyalar yerine gelir ve Xray sorunsuz açılır (dosya eksikse geçici sertifika + yeniden alma devreye girer; alan adı yeni sunucuya yönlenmiş olmalı).
* Gereksinim: alan adının A kaydı bu sunucuyu göstermeli ve TCP 80 boş olmalı (panel durumu gösterir). Node'lara giden yapılandırmada master'ın dosya yolları geçerli değildir
  (düğümlerde sertifikayı kendiniz sağlamalısınız).
* API: `GET /api/certs`, `POST /api/certs/request`, `POST /api/certs/{domain}/renew`, `PUT /api/certs/settings`, `PUT|DELETE /api/certs/{domain}`.

## 1.12.0 — System bölümü gerçekten uyguluyor

* **Hata düzeltildi**: Host network'te bir anahtarı (UDP, FastOpen, MTU, IPv6) kapatınca betik yalnızca satırı yazmıyordu, çalışan çekirdekteki
  değer yerinde kalıyordu; panel "açık" göstermeye devam ediyordu. Artık kapatma **anında** çekirdeği varsayılana döndürür (tıkanıklık denetimi→cubic+fq_codel,
  tampon→212992, FastOpen→1, MTU→0, IPv6→açık) ve kalıcı yazar. `--revert` de canlı geri alır. Uygulamadan sonra değerler çekirdekten **geri okunur**;
  uymayanlar panelde "kernel did not take" uyarısıyla listelenir (`tune.json` → `drift`).
* **Yeni anahtarlar**: *Connection tracking* (conntrack tablosu RAM'e göre büyütülür, boşta akışlar daha çabuk silinir; dolu tablo yeni bağlantıları sessizce düşürür =
  toplu pingte "n/a") ve *Stability* (TIME_WAIT yeniden kullanımı, ölü bağlantı tespiti, SYN koruması, NIC bütçesi, düşük swappiness).
* **Auto mod artık makineyi izler**: yalnızca kullanıcı sayısına değil, 5 dk'lık yük/CPU ve boş RAM'e bakar; yoğunken panelin yoklama işlerini ×1,5–×3 seyreltir
  (en çok 60 sn: limitler yine uygulanır), boşken tabana döner. Karar ve nedeni Performance sekmesinde yazar. Her 5 dakikada yeniden değerlendirilir.
  Host auto profili RAM'e ek olarak CPU sayısına da bakar.
* **Network health** (Performance → *Measure now*): 1 sn'lik iki örnekle CPU/steal/iowait, RAM/swap, conntrack doluluğu, TCP yeniden iletim oranı, accept-kuyruğu taşması,
  UDP tampon kayıpları, dosya tanıtıcıları; her bulgunun yanında ne yapılacağı. "Toplu ping kötü" durumunda ping sırasında ölçün: darboğazı gösterir.
  API: `GET /api/system/network-health`.

## 1.12.1 — toplu ping kararlılığı ve zamanlayıcı

Sorun: toplu pingte (çok sayıda host aynı anda) Hysteria 2 yanıtları belirsizleşiyordu. İki neden koddan çıkarıldı ve ölçüldü:

* **Giriş doğrulaması panelle aynı süreçte.** Hysteria 2'nin her bağlantısı (= her ping) önce `auth_server.py`'ye sorar; bu, panelin Python sürecinde
  bir iş parçacığıdır. Panel meşgulken (abonelik yenileme, kullanım kaydı, arayüz) iş parçacığı GIL'i CPython'ın varsayılan **5 ms**'lik dilimleriyle
  bekler. Sentetik ölçüm (1 CPU, 2 yoğun iş parçacığı, 40 eşzamanlı yeni giriş, gerçek `auth_server` mantığı): medyan **744 ms** (5 ms) → **91 ms** (1 ms) → 40 ms (0,5 ms).
  Artık `main.py` geçiş aralığını **1 ms** yapar (`PY_SWITCH_INTERVAL_MS`, 0 = Python varsayılanı). Boşta maliyeti ölçülebilir değildir.
* **Zamanlayıcı toleransı 1 sn idi.** APScheduler, 1 sn içinde başlayamayan işi sessizce **atlar** (`was missed by`); ayrıca genel `max_instances` 20 idi, yani yavaş
  bir iş (bildirim, sıfırlama) kendi üstüne yığılabiliyordu. Artık: her iş en çok 1 kez çalışır, geciken iş **atılmaz, bir kez geç çalışır**
  (`SCHEDULER_MISFIRE_GRACE_TIME`, varsayılan 30 sn), iş havuzu 10 → 20 iş parçacığı (`SCHEDULER_WORKERS`). Uzun süre açık kalan panelde
  `maximum number of running instances` / `was missed by` satırlarının kaynağı budur.

Yeni: `marzban doctor` → **hysteria 2 login backend** satırı, giriş yanıtının gerçek süresini ölçer (20 giriş, sahte kimlik bilgisiyle; hiçbir hesaba dokunmaz, log yazmaz).
**Toplu ping sürerken** çalıştırın: p95 ≤ 50 ms ok, ≤ 250 ms warn, üstü fail.

Dürüst sınırlar: ölçümler sentetiktir (gerçek sunucunuzda yük altında ölçülmedi); değişiklikler yalnızca panel sürecinin zamanlamasına dokunur, Xray/Hysteria
yapılandırmasına, veritabanına, kullanıcılara ve host sysctl ayarlarına dokunmaz. Ping yine de ağ yoluna, CPU steal'e ve conntrack doluluğuna bağlıdır
(System → Performance → *Measure now* bunu ping sırasında gösterir).

## 1.12.6 — kararlılık, sabit linkler, zaman politikası

* **Linkler sabit**: abonelik adresi artık kullanıcıya göre *belirlenimci* (kullanıcı oluşturulma / "aboneliği yenile" anından türer). Düzenleme, devre dışı bırakma,
  yeniden adlandırma, süre/trafik değişikliği linki **değiştirmez**; yalnızca "Aboneliği yenile" ya da kullanıcıyı silmek değiştirir/bitirir. Eski linkler çalışmaya devam eder.
  Google Drive dosyası yalnızca kullanıcı Marzban'dan/bottan silinince silinir; çöp kutusuna düşen dosya **geri alınır** (aynı file id = aynı link), yeniden oluşturma son çaredir.
* **Zaman politikası** (etkin kullanım süresi + saat/gün takvimi) kullanıcı penceresinde **Son kullanma tarihi (takvim) alanının hemen altında**; yeni kullanıcı eklerken de
  ayarlanır ve kullanıcıyla birlikte kaydedilir.
* **Hızlı kurulum**: sunucunun genel IP'si artık sunucunun kendisinden birçok yoldan bulunur (kapalı bir servis kurulumu durdurmaz); hata olursa kaydı `/opt/marzban/install-hysteria.log` içinde kalır;
  adım bir kez daha denenir.
* **Çok kullanıcıda gecikme/yavaşlama**: Hysteria istemcinin bildirdiği hızla gönderir ve ortak hattın doluluğuna bakmaz; çok kişi bağlanınca hat taşar → kayıp → ping artar, hız düşer.
  Yeni kurulumlarda istemci başına adil pay (`100 mbps`, Hysteria 2 ayarlarından değişir) konur; sunucuda cubic + fq_codel (canlı arayüze de uygulanır) kullanılır;
  kimlik doğrulama artık kullanıcı değişikliklerinde veritabanını beklemez.

## 1.12.17 — imza

- Panelin altında, kurulumda ve bu belgede xd (@yone_xd) ile birlikte **bugbusta (@art_servers)** da yazar.

## 1.12.16 — kurulumda hiçbir kullanıcı ve link kaybolmaz

- **Google linkleri:** yeniden kurulum, sağlam link veritabanını yanlışlıkla "bozuk" sayıp kenara ayırıyordu. Düzeltildi.
- **Geç eklenen kullanıcılar:** asıl yedek artık eski panel durdurulduktan sonra alınır; derleme sırasında eklenen kullanıcı ve linkler de taşınır.
- **Prova ve karşılaştırma:** yükseltme önce veritabanının kopyasında denenir. Kurulumdan sonra kullanıcılar, anahtarlar, abonelik imzası ve Google linkleri yedekle tek tek karşılaştırılır (`scripts/verify_data.py`).
- **Otomatik geri dönüş:** yeni panel açılmazsa ya da bir şey eksikse eski panel verileriyle birlikte kendiliğinden geri gelir.
- **Küçük sunucu:** panel arayüzü pakette hazır gelir; kurulum 1 GB sunucuyu artık kilitlemez.

## 1.12.15 — doğru sağlık uyarıları

- Hysteria 2 "interruptions" uyarısı artık yalnızca **son 24 saatteki gerçek çökmeleri** sayar ve sebebini yazar. İlk başlatma çökme sayılmaz, eski kayıtlar sürekli uyarı üretmez.
- Bot, sorunları kendi dilinde açıklar ve aynı sorunu her kontrolde değil günde bir kez bildirir.

## 1.12.14 — Telegram botu

- `/start`, panelle birlikte kurulan botta doğrudan menüyü açar; panelin zaten verdiği bilgileri sormaz. Google Drive bağlı değilse bunu açıkça yazar.
- Panel, Drive bağlı olmasa da botun çalıştığını gösterir; bot programı çalışmıyorsa uyarı verir. Sunucuda `marzban bot` servisi ekler/yeniden başlatır.
- Bot sekmesinde token, dil ve Telegram kimlikleri tek düğmeyle kaydedilir. Bota gönderilen servis hesabı dosyası kalıcı klasörde saklanır.

## 1.12.13 — Apple istemcilerinde XHTTP

- XHTTP linklerindeki `extra` alanı yalnızca varsayılandan farklı değerleri taşır ve boşluklar `+` yerine `%20` yazılır (Apple istemcileri bu linkleri açamıyordu).

## 1.12.12 — kararlılık, hız, boyut ve toplu protokol ayarı

- **Eski linkler**: yeni kurulum, dağıtılmış Google Drive linklerini tekrar kullanır (kurtarma listesi, botun yedekleri ya da Drive'daki dosya adı). Aynı Drive'ı kullanan başka bir panel hâlâ çalışıyorsa onun dosyalarına dokunulmaz; kapandıktan sonra aynı linkler devralınır. Var olan sertifika, yeni host eklenince değiştirilmez.
- **Toplu protokol ayarı** yeniden yapıldı: önce önizleme, sonra uygulama. Aramadaki `_` artık her karakterle eşleşmez (`ali_1` araması `alix1`'i seçmez).
- **Sistem**: sağlık listesi, veritabanı yedeği, veritabanı sıkıştırma ve bellek boşaltma düğmeleri.
- **Xray**: yeni `x25519` çıktısı tanınır; publicKey'i olmayan REALITY girişi paneli durdurmaz.
- **Hysteria 2**: sabitlenmiş sertifikalı porta host eklemek eski linkleri bozmaz; yüklenen sertifika var olanın üzerine yazılmaz; saatlik trafik satırları çiftlenmez; QR hatası giderildi.
- **Ayarlar** (`.env`): `HYSTERIA2_BLOCK_PRIVATE`, `REQUEST_BODY_TIMEOUT`, `REQUEST_CONCURRENCY`. Açıklamaları `.env.example` içinde.

## 1.12.11 — poll döngüsü

- 1.12.10'da uzun sorgu zamanlayıcıdan çalışıyordu ve her 2 sn'de "skipped: maximum number of running instances" uyarısı basıyordu. Poll artık kendi döngüsünde (tek eşzamanlı istek); hemen dönen turlar arasında 4 sn bekler (sıkı döngü yok).

## 1.12.10 — poll yükü ve Hysteria yol teşhisi

- **Poll**: bot→panel "ne değişti?" sorusu artık *uzun sorgu*: panel yanıtı değişiklik olana ya da 25 sn dolana kadar tutar (veritabanı/iş parçacığı kullanmadan). Boştayken ~25 sn'de 1 istek (eskiden 15 sn'de 1), değişiklik anında gelir. Başarılı poll satırları erişim loguna yazılmaz. Panel yanıt vermezse bot 5 sn → 5 dk üstel bekler (eskiden sürekli vururdu).
- **`marzban doctor`**: her Hysteria 2 girişi için "istemci adres:port → sunucu UDP portu (dinliyor mu)" satırı; port farklıysa tünel/NAT yönlendirme ve MTU (>=1280) uyarısı.

## 1.12.9 — host IP botu, zaman politikası editörü, bellek bütçesi

- **Bota IP gönder → hostlar güncellensin** (yalnızca ana yönetici): bota bir IP (IPv4/IPv6) yazın; hangi hostların (Xray + Hysteria 2) adresi değişecek seçilir (tekil ya da *Hepsi*). "Uygula ve kaydet" seçimi saklar; sonraki her IP **otomatik** uygulanır ve sonuç özeti gelir. `/hostip` seçimi ve otomatiği düzenler. İç ağ / özel adresler reddedilir. Panelde `GET /api/google-api/hosts`, `POST /api/google-api/hosts/address` (yalnızca `address` değişir; Hysteria 2 için sertifika akışı korunur). Türkmençe ve Türkçe metinler.
- **Zaman politikası editörü** yeniden yapıldı: panelin kendi görünümü, saat+dakika ile süre, birden çok gün/saat aralığı (hazır: her gün / hafta içi / hafta sonu / gece), "tüm gün", serbest saat dilimi. Dil artık **panelin diline** uyar (zorla Türkçe yok); panel dil menüsüne Türkçe eklendi.
- **Bellek bütçesi**: panel (30 sn'de bir) ve bot kendi RSS'ini ölçer; eşik aşılınca önbellek/çöp/allocator bırakılır. Bot, büyük kullanıcı listesini (varsayılan >1500 ya da bellek baskısı) bellekte değil geçici SQLite dosyasında tutar ve yük altında yavaşlar. Sistem → Otomasyon sekmesinden bütçe/eşikler, akıllı bildirim ve zaman politikası motoru ayarlanır; `marzban doctor` "memory budget" satırı gösterir.

## 1.12.8 — bot: kart, dil, yedek; panel: akıllı bildirim

- **Kullanıcı kartı**: "Täzelenen" saati artık Aşgabat saatiyle gösterilir (eskiden UTC, 5 saat geriydi). Açık kartlar, kullanıcı panelde/botta değişince ve her otomatik sinhrondan sonra kendiliğinden yenilenir (bellekte en çok 60 kart).
- **Dil**: `bot_language` her Telegram güncellemesinden önce uygulanır (5 dakika beklemek yok); panelde değişince ~15 sn içinde ayarlar çekilir.
- **Yedek**: `marzban backup` ve kurulum öncesi yedek, canlı SQLite dosyalarını (panel + bot `data.db`) SQLite yedek API'siyle tutarlı kopyalar; yeni yedek yazılıp doğrulanmadan eskileri silinmez; bozuk bot veritabanı geri yüklemede kenara alınır. Bot, bütünlük denetiminden geçmeyen yedeği saklamaz; panel aynasından geri yükleme açılışta başarısız olursa başarana kadar tekrar denenir.
- **Akıllı bildirim** (panel → Google API → Drive): süre bitmek üzere/bitti, kota doldu, hesap kapalı gibi durumlarda Happ duyurusuna kullanıcıya özel uyarı (bot dilinde) yazılır. Kural tabanlıdır (model yok, ek RAM yok); eşikler `smart_days`, `smart_traffic_pct`; kapatılabilir.

## 1.12.7 — donma (ortada duran tünel) ve RAM

* **Ortada donup ping/yeniden bağlanınca düzelme**: tipik neden mobil/NAT yollarında QUIC yol-MTU keşfidir. Kurulum başına **bir kez** kapatılır (Hysteria bir kez yeniden başlar);
  sonra ayarlardan elle açarsan o seçim korunur. `marzban doctor` artık "hysteria 2 interruptions" satırıyla watchdog yeniden başlatmalarını ve atılan oturumları gösterir.
* **RAM**: Go süreçleri (Xray/Hysteria) için yumuşak üst sınır (`GOMEMLIMIT=384MiB`), bot konteynerine `MALLOC_ARENA_MAX=2`. Botun kendisi (python-telegram-bot + Google kütüphaneleri) ~70-100 MB tutar;
  eski sürüme göre fark esas olarak odur. Bot kullanılmıyorsa `docker-compose.yml` içinden `gdrive-bot` servisi silinebilir.

