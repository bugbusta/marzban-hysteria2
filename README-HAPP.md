# Happ, canlı kullanıcı sayısı ve panel sağlığı / Happ, live users and panel health

## Türkçe

**Happ artık panelin kendisinde.** Ayrı betik, imaj yamalama, zamanlayıcı yok; panel güncellense bile kaybolmaz.

* **Kurulum:** `install.sh` Provider ID'yi sorar (`--happ-id ID` ile sormadan, `--no-happ` ile atlanır).
  Eski `marzban-happ` / `marzban-yama-bekci` / `marzban-service` kurulumu varsa Provider ID'si oradan bulunup önerilir,
  zamanlayıcıları kapatılır ve dosyaları **silinmeden** `…/backup/old-happ-patch-*` klasörüne taşınır
  (açık kalsalardı Happ satırlarını ikinci kez eklerlerdi). ID `.env` içine `HAPP_PROVIDER_ID` olarak yazılır.
* **Sonradan değiştirme:** `marzban happ id YENI_ID` (yeniden başlatma gerekmez), `marzban happ show|on|off`
  ya da panelde **Gruplar → Branding (all users) → Happ**.
* **Abonelik:** v2ray formatındaki aboneliğin başına `#providerid ID` ve Happ satırları (`#ping-type: proxy-head` …) eklenir.
  Provider ID yoksa abonelik hiç değişmez. Bağlantı satırları birebir aynı kalır, Happ yalnızca önüne `#` satırları ekler.
  Happ'a JSON config (fragment/noise) veriyorsanız format **kendiliğinden değişmez**; `#providerid` yalnızca link formatında
  taşındığı için gerekirse Branding → Happ'taki "Send Happ the link format" anahtarını açın (JSON'daki fragment/noise gider).
  Clash/sing-box vb. formatlara dokunulmaz. **"i" düğmesi:** Branding'deki "Info page link" alanı.
* **Abonelik testi kaldırıldı:** eski betikteki `kontrol` komutu ve kurulum sırasındaki abonelik indirme doğrulaması yok.
* **Fotoğraftaki görünüm:** Branding'de başlık, çok satırlı duyuru, destek linki ve güncelleme aralığı ayarlanır;
  panelde Happ'ın göreceği görünümün canlı önizlemesi vardır. Başlık ve duyuruda kullanıcıya özel değişkenler çalışır:
  `{USERNAME} {GROUP} {DAYS_LEFT} {DATA_LEFT} {DATA_USAGE} {DATA_LIMIT} {EXPIRE_DATE} {TIME_LEFT} {STATUS_TEXT} {STATUS_EMOJI}`.
* **Her gruba ayrı metin:** her grubun kendi başlığı, duyurusu, destek linki, aralığı ve **kendi Happ satırları** olabilir
  (Inherit = genel ayar, Hide = kaldır, Custom = özel metin).
* **Şu an kaç kişi bağlı:** ana ekranda "Online now" kartı ve System → Live. Panelin trafik kaydedicisinin (Xray, node'lar,
  Hysteria 2) son ~60 sn içinde trafik gördüğü kullanıcılar sayılır; Hysteria 2'de bağlı ama boşta olanlar da eklenir.
  Eski "online_users" (24 saat) alanı uyumluluk için duruyor.
* **System → Live:** API/abonelik yanıt süreleri (p50/p95), arka plan işleri, bellek, veritabanı, disk, çekirdekler ve
  düz cümle bulgular. Kendi kendini onarma: dakikada bir veritabanı kontrolü (3 hata → bağlantı havuzu sıfırlanır),
  kullanılmayan bellek işletim sistemine geri verilir.
* **Uzak kullanımda takılma önlemleri:** `/api/system` 2 sn paylaşılan önbellek (çok sekme = tek hesap), CPU ölçümü tek
  örnekleyici işten (eskiden her istek 0/100 gibi saçma değer görürdü), tek gruplanmış sorgu, uvicorn keep-alive 65 sn,
  panelde okuma istekleri için 30 sn zaman aşımı, artan bekleme ile yeniden deneme, bağlantı koptuğunda son değerleri
  gösterip "yeniden bağlanıyor" uyarısı.

* **Toplu Happ düzenleme (kullanıcı tablosu):** kullanıcıları seçince alttaki çubukta **Happ** düğmesi çıkar. Pencere seçimin
  "N seçili kullanıcı" mı yoksa "arama/filtreye uyan tümü" mü olduğunu bilir. Başlık, çok satırlı duyuru (emoji ve `{USERNAME}`,
  `{DAYS_LEFT}`… değişkenleri tıklayarak eklenir), destek (➤) ve bilgi (i) bağlantısı, otomatik güncelleme süresi ve (gelişmiş) Happ
  satırları canlı önizlemeyle ayarlanır. Her alan: *Değiştirme / Metin yaz / Gizle / Grup varsayılanı*. Öncelik: kullanıcı > grup > genel.
  "Kişisel görünümleri kaldır" seçileni gruba döndürür. API: `POST /api/happ/bulk`. Yeni sütun: `users.sub_branding` (migration otomatik, geri alınabilir).

## English

Happ is built into the subscription code: `install.sh` asks for the Provider ID (`--happ-id`, `--no-happ`), retires the old
patch timers (files are moved, not deleted), writes `HAPP_PROVIDER_ID` to `.env`; change it with `marzban happ id NEW_ID` or in the panel
(Groups → Branding → Happ). Per-group Happ lines, titles, announcements and personalised placeholders are supported. "Online now" counts users with
traffic in the last ~60 s (plus idle Hysteria 2 sessions); System → Live shows response times, jobs, memory, DB, disk and findings.

Bulk Happ look: tick users in the table, press **Happ** in the bottom bar. The window knows whether you selected specific users or
"all N matching", edits title / multi-line announcement (emoji + per-user variables) / support and info links / update interval with a
live preview, and applies it to the whole selection. Precedence: user > group > global. API `POST /api/happ/bulk`, new column `users.sub_branding` (auto migration).

## Bağlantılar çalışmıyorsa / If configs do not connect
1. `marzban happ off` → uygulamada aboneliği yenileyin. Çalışırsa sorun Happ satırlarındadır (en olası: `#ping-type`,
   `#check-url-via-proxy` ping sonuçlarını bozar); panelde Happ satırlarını kısaltın. Çalışmazsa Happ ile ilgisi yoktur.
2. Bağlantı satırları Happ'tan bağımsızdır: Xray inbound'ları / host'ları, `xray_config.json`, port ve güvenlik duvarı kontrol edilir
   (`marzban logs`, panel → System → Live → Xray ✓).
3. Aboneliğin başına bakın: `curl -s -A 'Happ/1.0.0' ABONELIK_URL | head -20` (gizli bilgileri maskeleyerek paylaşın).
