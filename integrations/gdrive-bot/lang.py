# Botuň ähli ýazgylary türkmen dilinde (esasy sözlük). Dil 'bot_language' ayarına göre seçilir (tm|tr).
TM = {
    "welcome": "Salam! Bu bot Marzban abonelikleriňizi Google Drive bilen sinhronlaýar.\nGurnama üçin birnäçe zat gerek.",
    "ask_service_account": "1) Google Service Account JSON faýlyňyzy iberiň (resmi faýl hökmünde, .json).",
    "service_account_saved": "Google Service Account faýly kabul edildi ✅",
    "service_account_invalid": "Bu dogry JSON faýl däl ýaly, gaýtadan iberiň.",
    "ask_gapi_key": "2) Google API Key giriziň (Drive API üçin, köpçülik üçin alt=media linkleri işlemegi üçin gerek).",
    "gapi_key_saved": "Google API Key ýatda saklandy ✅",
    "ask_marzban_url": "3) Marzban panel URL manzilini giriziň (mysal: http://127.0.0.1:8000).",
    "ask_marzban_user": "4) Marzban admin ulanyjy adyny giriziň.",
    "ask_marzban_pass": "5) Marzban admin parolyny giriziň.",
    "marzban_login_fail": "Marzban-a girip bolmady ❌ Maglumatlary barlap gaýtadan synanyşyň.\nURL-i gaýtadan giriziň:",
    "ask_interval": "6) Näçe minutdan bir gözden geçirsin? (san giriziň, mysal: 30)",
    "interval_invalid": "San giriziň, mysal: 30",
    "setup_done": "Gurnama tamamlandy ✅\nHer {interval} minutda bir Marzban barlanar we Drive awtomatik täzelener.\n\n/menu — esasy menýu",
    "menu": "Esasy menýu:",
    "btn_search": "🔍 Ulanyjy gözle",
    "btn_settings": "⚙️ Sazlamalar",
    "btn_sync_now": "🔄 Häzir sinhronla",
    "ask_search_query": "Gözlemek isleýän ulanyjy adyny ýazyň (bölek ýazsaňyzam tapar):",
    "search_no_results": "Hiç zat tapylmady.",
    "search_results": "Tapylan ulanyjylar (birnäçesini saýlap bilersiňiz):",
    "select_toggle": "✅/⬜️ saýlamak üçin basyň",
    "selected_count": "Saýlanan: {n}",
    "btn_confirm_delete": "🗑 Saýlananlary Drive-dan poz",
    "btn_show_links": "🔗 Saýlananlaryň linklerini görkez",
    "btn_back": "◀️ Yza",
    "deleted_ok": "{n} ulanyjynyň Drive faýly pozuldy ✅",
    "settings_menu": "Sazlamalar:\n⏱ Sinhron aralygy: {interval} minut\n🔐 Google Drive: {gdrive_mode}\n🌐 Marzban: {marzban}\n🔑 API Key: {apikey}\n🛰 Gözegçilik: {watch}",
    "btn_change_interval": "⏱ Aralygy üýtget",
    "interval_updated": "Täzelendi: her {interval} minutda barlanar ✅",
    "sync_running": "Sinhronlaşdyrma başlady, garaşyň...",
    "sync_usage": '📊 Diňe trafik sanawy täzelendi: {n}',
    "sync_repaired": '🔧 Drive-däki köne mazmun düzedildi: {n}',
    "sync_recovered": '🔎 Drive-da tapylan faýl birikdirildi: {n}',
    "sync_done": "Sinhronlaşdyrma gutardy ✅\n➕ Täze: {added}\n♻️ Täzelenen: {updated}\n➖ Pozulan: {removed}{extra}",
    "not_admin": "Bu bot diňe adminler üçin.",
    "user_link_line": "{username} → {link}",
    "btn_list": "📋 Ähli ulanyjylar",
    "list_empty": "Entek hiç ulanyjy sinhronlanmady.\nÖň 🔄 Häzir sinhronla düwmesine basyň.",
    "list_header": "📋 Ulanyjylar ({start}-{end} / {total}):",
    "list_page_empty": "Bu sahypada hiç zat ýok.",
    "sync_error": "Sinhronlaşdyrma näsazlygy ❌\n{error}",
    "live_search_running": "Ýerli ýatda tapylmady, Marzban-dan gözlenýär...",

    # ---- Ulanyjy sanawy / jikme-jik görnüşi ----
    "btn_list_search": "🔍 Gözle",
    "list_tap_hint": "Jikme-jik görmek üçin ulanyjynyň adyna bas 👇",
    "status_active": "✅ Işjeň",
    "status_disabled": "🚫 Öçürilen",
    "status_limited": "⚠️ Limit doldy",
    "status_expired": "⌛️ Möhleti gutaran",
    "status_on_hold": "⏸ Saklanan",
    "status_unknown": "❔ Näbelli",
    "expire_unlimited": "Çäksiz",
    "expire_days_left": "{date} ({days} gün galdy)",
    "expire_passed": "{date} (möhleti geçen)",
    "user_detail": "👤 {username}\n\nÝagdaýy: {status}\n⏳ Möhleti: {expire}\n🔗 Link: {link}\n🕒 Täzelenen: {updated}",
    "btn_refresh_user": "🔄 Täzele",
    "btn_delete_user": "🗑 Poz",
    "user_deleted_ok": "{username} Marzban-dan, Drive-dan we ýatdan pozuldy ✅",
    "user_delete_marzban_fail": "{username} Marzban-dan pozulyp bilmedi ❌\n{error}",
    "user_refreshed_ok": "{username} täzelendi ✅",
    "user_refresh_fail": "{username} täzelenip bilmedi ❌\n{error}",
    "user_not_found_anymore": "Bu ulanyjy indi ýatda ýok (öň pozulan bolmagy mümkin).",

    # ---- Durum barlagy ----
    "btn_health": "🩺 Durumy barla",
    "health_checking": "Barlanýar, garaşyň...",
    "health_result": "🩺 Durum barlagy:\n\nMarzban: {marzban}\nGoogle Drive: {gdrive}\n\n{last_sync}",
    "health_ok": "✅ Işleýär",
    "health_fail": "❌ Näsazlyk: {error}",
    "never_synced": "🕒 Entek hiç sinhronlanmady — 🔄 Häzir sinhronla düwmesine bas.",
    "last_sync_line": "🕒 Soňky sinhron: {when}\n➕ {added} täze · ♻️ {updated} täzelenen · ➖ {removed} pozulan",
    "time_just_now": "birazöň",
    "time_minutes_ago": "{n} minut öň",
    "time_hours_ago": "{n} sagat öň",
    "time_days_ago": "{n} gün öň",

    # ---- Google Drive OAuth (Telegram üsti bilen) ----
    "btn_gdrive_oauth": "🔐 Google Drive birikdirmesi",
    "gdrive_mode_service_account": "Hyzmat hasaby (⚠️ köplenç depolama kotasy bolmaýar)",
    "gdrive_mode_oauth": "Şahsy Google hasaby (OAuth) ✅",
    "gdrive_ask_json": "Google Cloud Console-dan alan OAuth Client JSON faýlyňyzy iberiň\n(faýl görnüşinde, .json — 'TVs and Limited Input devices' görnüşli client bolmaly).",
    "gdrive_json_invalid": "Bu dogry OAuth client JSON faýly däl ýaly (client_id / client_secret tapylmady). Gaýtadan iberiň.",
    "gdrive_device_code_fail": "Google-dan kod alynyp bilinmedi ❌\n{error}",
    "gdrive_waiting": "Indi TELEFONYŇYZDAN ýa-da KOMPÝUTERIŇIZDEN şu salga giriň:\n{url}\n\nWe şu kody ýazyň:\n{code}\n\nTassyklanaňyzdan soň awtomatik dowam eder, garaşylýar...",
    "gdrive_connected": "Google Drive birikdirildi ✅\nIndi bot Hyzmat hasaby ýerine bu Google hasabyny (adaty kotaňyz bilen) ulanar.",
    "gdrive_no_refresh_token": "refresh_token alynmady. https://myaccount.google.com/permissions salgysyndan bu programmanyň rugsadyny aýryp, ⚙️ Sazlamalar -> 🔐 Google Drive birikdirmesi bilen gaýtadan synanyşyň.",
    "gdrive_timeout": "Wagt gutardy (30 min). ⚙️ Sazlamalar -> 🔐 Google Drive birikdirmesi bilen gaýtadan synanyşyň.",
    "gdrive_reauth_needed": "⚠️ Google Drive baglanyşygy üzüldi (token möhleti gutaran ýa-da yatyrylan).\n\nSinhronlaşdyrma şu wagt duruzyldy. Aşakdaky düwme bilen gaýtadan birikdiriň, awtomatik dowam eder.\n\n💡 Köplenç sebäp: Google Cloud Console → OAuth consent screen → Publishing status «Testing» bolsa, token 7 günden soň öçýär. «In production» edip goýsaňyz bu gaýtalanmaz.",
    "btn_reconnect_gdrive": "🔐 Google Drive-y gaýtadan birikdir",

    # ---- Marzban ulanyjy dolandyrmak (goş/üýtget/poz) ----
    "btn_add_user": "➕ Täze ulanyjy goş",
    "ask_new_username": "Täze ulanyjynyň adyny ýazyň (diňe harp/san/_ , 3-32 alamat):",
    "username_invalid": "Nädogry ad ❌ Diňe harp, san we \"_\" ulanyň (3-32 alamat). Gaýtadan ýazyň:",
    "username_taken": "Bu ad eýýäm bar ❌ Başga ad synanyşyň:",
    "checking": "Barlanýar...",
    "ask_gb_preset": "📶 Trafik limitini saýlaň:",
    "btn_gb_unlimited": "♾ Çäksiz",
    "btn_gb_custom": "✏️ Başga san",
    "ask_custom_gb": "GB san ýazyň (mysal: 75):",
    "gb_invalid": "San ýazyň, mysal: 75. Gaýtadan synanyşyň:",
    "ask_days_preset": "⏳ Möhleti saýlaň:",
    "btn_days_unlimited": "♾ Möhletsiz",
    "btn_days_custom": "✏️ Başga san",
    "ask_custom_days": "Gün san ýazyň (mysal: 45):",
    "days_invalid": "San ýazyň, mysal: 45. Gaýtadan synanyşyň:",
    "creating_user": "Döredilýär...",
    "user_create_fail": "Ulanyjy döredilip bilmedi ❌\n{error}",
    "user_created_ok": "✅ Döredildi: {username}\n📶 Limit: {limit}\n⏳ Möhleti: {expire}",
    "btn_rename_user": "✏️ Adyny üýtget",
    "btn_set_gb": "📶 GB belle",
    "btn_edit_user": "🛠 Editle",
    "ask_new_name_for": "{username} üçin täze ad ýazyň:",
    "renaming_user": "Ad üýtgedilýär (baglar/açarlar üýtgemez)...",
    "rename_fail": "Ad üýtgedip bolmady ❌\n{error}",
    "rename_ok": "✅ {old} indi {new} boldy (linkleri/açarlary üýtgemedi)",
    "gb_set_ok": "✅ {username} üçin limit täzelendi: {limit}",
    "gb_set_fail": "Limit üýtgedip bolmady ❌\n{error}",
    "days_set_ok": "✅ {username} üçin möhlet täzelendi: {expire}",
    "days_set_fail": "Möhlet üýtgedip bolmady ❌\n{error}",
    "btn_set_days": "⏳ Möhlet belle",
    "gb_unlimited_label": "Çäksiz",
    "days_unlimited_label": "Möhletsiz",
    "btn_expiring": "⏳ Möhleti dolýanlar",
    "ask_expiring_range": "Haýsy aralykda möhleti dolýan/dolan ulanyjylary görkezeýin?\n\nDüwmä basyň ýa-da özüňiz san ýazyň (mysal: \"30\", \"45 gün\" ýa-da \"2 ay\"):",
    "btn_exp_today": "Bu gün",
    "btn_custom_range": "✏️ Başga san/aý ýaz",
    "expiring_range_invalid": "Düşünip bilmedim ❌ San ýazyň (mysal: 30) ýa-da \"2 ay\" ýaly ýazyň:",
    "expiring_none": "Bu aralykda möhleti dolýan/dolan ulanyjy ýok ✅",
    "expiring_header": "⏳ {days} gün içinde möhleti dolýan/dolan ulanyjylar ({count}):",
    "expiring_row": "{emoji} {username} — {when}",
    "expiring_more": "\n\n...ýene {more} ulanyjy bar. Has takyk görmek üçin has gysga aralyk saýlaň.",
    "user_already_exists_marzban": "Bu ad Marzban-da eýýäm bar ❌ Başga ad ýazyň:",
    "edit_menu_title": "🛠 {username} üçin näme üýtgetjek?",

    "search_results_count": "🔎 {count} netije tapyldy. Editlemek/pozmak üçin saýlaň:",
    "search_more": "\n\n...ýene {more} netije bar, gözleg sözüni takyklaň.",
    "btn_search_again": "🔍 Ýene gözle",

    # ---- Näsazlyk maslahatlary + düzediş düwmeleri ----
    "hint_marzban": "\n\n👉 Marzban baglanyşygynda näsazlyk. Aşakdaky düwme bilen URL/ulanyjy ady/paroly düzediň.",
    "hint_drive_missing": "\n\n👉 Drive-da faýl tapylmady (el bilen pozulan ýa-da başga Google hasaby/client bilen döredilen bolmagy mümkin). Bot indi sinhron wagtynda muny özi düzedýär; ýitenleri toplumaýyn düzetmek üçin 🛠 düwmesine basyň.",
    "hint_drive_other": "\n\n👉 Google Drive näsazlygy. Baglanyşygy gaýtadan guruň ýa-da API Key-i barlaň.",
    "hint_config": "\n\n👉 Sazlama ýetmezçilik edýär. ⚙️ Sazlamalar-dan dolduryň.",
    "btn_marzban_settings": "🌐 Marzban sazlamalary",
    "btn_repair_drive": "🛠 Drive-y abatla",
    "btn_gapi_settings": "🔑 Google API Key",
    "btn_open_settings": "⚙️ Sazlamalar",

    # ---- Sinhron netijesine goşmaçalar ----
    "sync_extra_recreated": "\n🔁 Drive-da tapylmady, täzeden döredildi: {n} (⚠️ olaryň linki üýtgedi)",
    "sync_extra_refreshed": "\n🔃 Mejbury täzelenen: {n}",
    "sync_extra_failed": "\n⚠️ Näsazlyk: {n}\n{lines}",
    "sync_extra_removal_skipped": "\n🛡 Howpsuzlyk: {n} ulanyjy Marzban-da ýok ýaly görünýär, köpçülikleýin pozmak saklandy (Marzban dogry işleýärmi barlaň).",

    # ---- Sazlamalar (goşmaça düwmeler) ----
    "btn_set_marzban": "🌐 Marzban baglanyşygy",
    "btn_set_gapi": "🔑 Google API Key",
    "btn_repair": "🛠 Drive faýllaryny barla/abatla",
    "btn_force_sync": "🔄 Hemmesini mejbury täzele",
    "btn_watch": "🛰 Gözegçilik",
    "not_set": "girizilmedik",
    "mzset_intro": "🌐 Marzban baglanyşygy\nHäzirki URL: {url}\nUlanyjy: {user}\n\nTäze URL ýazyň (üýtgetmeýän bolsaňyz «-» ýazyň):",
    "mzset_ask_user": "Marzban admin ulanyjy ady (üýtgetmeýän bolsaňyz «-»):",
    "mzset_ask_pass": "Marzban admin paroly (üýtgetmeýän bolsaňyz «-»). Parol habary awtomatik pozular:",
    "mzset_testing": "Barlanýar...",
    "mzset_ok": "Marzban baglanyşygy täzelendi ✅",
    "mzset_fail": "Marzban-a girip bolmady ❌\n{error}\n\nÝene synanyşmak üçin URL ýazyň («-» = häzirki):",
    "gapiset_ask": "🔑 Täze Google API Key ýazyň (häzirki: {current}):",
    "gapiset_locked": "🔒 Açar ýazyldy. {n} ulanyjynyň linki ÜÝTGEMEDI (köne açar ulanylýar, Google Cloud-da pozmaň).",
    "gapiset_ok": "API Key täzelendi ✅ ({n} sany link täze açar bilen täzelendi)",
    "repair_running": "Drive faýllary barlanýar, garaşyň...",
    "repair_result": "🛠 Barlag gutardy:\n🔎 Barlanan: {checked}\n❌ Drive-da ýok: {missing}\n🔁 Täzeden döredilen: {recreated}\n🤷 Marzban-da ýok (sinhron çözer): {not_in_marzban}\n⚠️ Näsazlyk: {failed}{lines}{note}",
    "repair_note": "\n\n⚠️ Täzeden döredilenleriň linki üýtgedi, ulanyjylara täze link bermeli.",
    "force_running": "Hemmesi mejbury täzelenýär, garaşyň...",
    "gdrive_choose": "🔐 Google Drive birikdirmesi\n\nÖň saklanan OAuth client bar. Haýsy usul bilen dowam edeliň?",
    "btn_gdrive_same": "♻️ Şol client bilen gaýtadan birikdir",
    "btn_gdrive_newjson": "📄 Täze JSON ugrat",
    "gdrive_sync_after": "Birikdirildi, indi sinhron başlaýar...",

    # ---- Gözleg (Marzban-da janly) ----
    "search_marzban_running": "Marzban-da gözlenýär...",
    "search_local_fallback": "⚠️ Marzban-a ýetip bolmady, diňe ýerli ýatdan görkezilýär.\n{error}",
    "search_legend": "🎯 = takyk gabat gelýär · 🆕 = entek Drive-a ýazylmadyk (açanyňyzda döreder)",
    "user_syncing_new": "Drive faýly döredilýär...",
    "user_detail_marzban_only": "👤 {username}\n\nÝagdaýy: {status}\n⏳ Möhleti: {expire}\n\n⚠️ Drive faýly döredilip bilinmedi:\n{error}",

    # ---- Gözegçilik (izleme) ----
    "watch_menu": "🛰 Gözegçilik\n\nÝagdaýy: {state}\n👤 Ulanyjy: {user}\n⏱ Barlag aralygy: {interval}\n🔔 Bildiriş: {notify}\n🕒 Soňky barlag: {last_check}\n🔁 Soňky üýtgeme: {last_change}\n\nNädip işleýär: bot saýlanan ulanyjynyň linklerini şu aralykda barlaýar. Linkler üýtgese, ÄHLI ulanyjylaryň Drive faýllary mejbury täzelenýär.",
    "watch_on": "✅ Açyk",
    "watch_off": "⛔️ Ýapyk",
    "watch_none": "saýlanmadyk",
    "watch_never": "entek ýok",
    "watch_notify_on_label": "açyk",
    "watch_notify_off_label": "ýapyk",
    "btn_watch_toggle_on": "▶️ Aç",
    "btn_watch_toggle_off": "⏹ Ýap",
    "btn_watch_user": "👤 Ulanyjyny saýla",
    "btn_watch_interval": "⏱ Aralygy üýtget",
    "btn_watch_notify_on": "🔔 Bildiriş: açyk",
    "btn_watch_notify_off": "🔕 Bildiriş: ýapyk",
    "btn_watch_check": "🔍 Häzir barla",
    "watch_ask_user": "Gözegçilik edilmeli Marzban ulanyjysynyň adyny ýazyň:",
    "watch_user_not_found": "«{name}» Marzban-da tapylmady ❌",
    "watch_user_similar": "«{name}» takyk tapylmady, ýöne meňzeşler bar. Saýlaň:",
    "watch_user_set": "Gözegçilik ulanyjysy: {name} ✅",
    "watch_need_user": "Ilki 👤 Ulanyjyny saýlaň.",
    "watch_ask_interval": "Barlag aralygyny ýazyň. Mysal: «30s» (sekunt), «5m» (minut), «1h» (sagat). Iň az 30 sekunt.\nÝa-da düwmä basyň:",
    "watch_interval_invalid": "Düşünip bilmedim ❌ Mysal: 30s, 5m, 1h (iň az 30s)",
    "watch_interval_set": "Barlag aralygy: {interval} ✅",
    "watch_enabled_msg": "🛰 Gözegçilik açyldy ✅",
    "watch_disabled_msg": "🛰 Gözegçilik ýapyldy.",
    "watch_checking": "Barlanýar...",
    "watch_res_baseline": "Başlangyç baha ýatda saklandy ✅ (indiki üýtgeme tapylanda ählisi täzelener).",
    "watch_res_unchanged": "Üýtgeme ýok ✅ — linkler öňküsi ýaly.",
    "watch_res_changed": "🔁 Üýtgeme tapyldy! Ähli ulanyjylar täzelendi ✅\n{summary}",
    "watch_res_nolinks": "⚠️ Ulanyjynyň linki ýok (öçürilen ýa-da möhleti gutaran bolmagy mümkin). Üýtgeme hasaplanmady.",
    "watch_res_error": "❌ Barlag näsazlygy:\n{error}",
    "watch_notify_changed": "🛰 Gözegçilik: «{name}» ulanyjynyň linkleri üýtgedi → ähli Drive faýllary täzelendi ✅\n{summary}",
    "watch_notify_error": "🛰 Gözegçilik näsazlygy ❌ ({name})\n{error}\n\nSebäp düzelýänçä gaýtadan habar bermerin.",
    "watch_summary_line": "➕ {added} · ♻️ {updated} · 🔁 {recreated} · 🔃 {refreshed} · ➖ {removed}",
    "unit_sec": "sekunt",
    "unit_min": "minut",
    "unit_hour": "sagat",

    # ---- Goşmaça kodlar ----
    "btn_custom_codes": "🧩 Goşmaça kodlar",
    "btn_user_custom": "🧩 Goşmaça kodlar",
    "user_detail_custom": "\n🧩 Goşmaça kod: {own} (ulanyja aýratyn) + {glob} (hemmeler üçin)",
    "cl_home": "🧩 Goşmaça kodlar\n\nBotuň abuna içine goşýan öz kodlaryňyz (vless ws/tls, xhttp, tcp, reality, vmess, trojan, ss, hysteria2, tuic...). Marzban linklerinden SOŇ goşulýar.\n\n🌍 Hemmeler üçin: {glob} kod\n👤 Ulanyja aýratyn: {own} kod ({users} ulanyjy)\n⚙️ Goşuş usuly: {mode}\n🚫 Işjeň däl ulanyjylara: {inactive}",
    "cl_mode_ask": "❓ Her gezek sora",
    "cl_mode_append": "➕ Üstüne goş",
    "cl_mode_replace": "♻️ Köneleri poz + täze goş",
    "cl_mode_byname": "🏷 Ady boýunça çalyş",
    "cl_inactive_yes": "berilýär",
    "cl_inactive_no": "berilmeýär",
    "btn_cl_add_all": "➕ Hemmesine goş",
    "btn_cl_add_sel": "👥 Saýlanan ulanyjylara goş",
    "btn_cl_list_all": "📋 Hemmeler üçin kodlar",
    "btn_cl_clear_all": "🗑 Hemmeler üçin kodlary poz",
    "btn_cl_finduser": "🔎 Ulanyjynyň kodlary",
    "btn_cl_mode": "⚙️ Goşuş usuly: {mode}",
    "btn_cl_inactive": "🚫 Işjeň däl ulanyjylara: {state}",
    "btn_cl_done": "✅ Gutardym",
    "btn_cl_cancel": "❌ Ýatyr",
    "btn_cl_add": "➕ Goş",
    "btn_cl_view": "📋 Kodlary gör",
    "btn_cl_clear_user": "🗑 Hemmesini poz",
    "btn_cl_confirm_clear": "✅ Hawa, poz",
    "cl_ask_targets": "Haýsy ulanyjylara goşalyň? Ady ýazyň (birnäçe bolsa boşluk, otur ýa-da setir bilen aýyryň):",
    "cl_targets_unknown": "⚠️ Marzban-da tapylmady: {names}",
    "cl_targets_none": "Dogry ulanyjy tapylmady ❌ Gaýtadan ýazyň:",
    "cl_ask_codes": "📥 Kodlary iberiň: tekst (setire bir kod) ýa-da .txt faýl.\nKöp bolsa birnäçe habar iberip bilersiňiz, soňra ✅ Gutardym basyň.\nGoldanýar: vless, vmess, trojan, ss, hysteria2, tuic, wireguard (ws/tcp/xhttp/grpc/reality/tls...).\n\nHedef: {targets}",
    "cl_target_all": "hemme ulanyjylar",
    "cl_target_users": "{n} ulanyjy ({names})",
    "cl_progress": "📥 +{ok} dogry kod (jemi: {total}){bad}{dups}",
    "cl_progress_bad": " · ❌ nädogry: {n}",
    "cl_progress_dups": " · ♻️ gaýtalanan: {n}",
    "cl_nothing": "Entek dogry kod ýok. Kod iberiň ýa-da ❌ Ýatyr basyň.",
    "cl_preview": "🧾 Jemi {total} kod:\n{kinds}{warn}{bad}\n\nHedef: {targets}\n\nNädip goşalyň?",
    "cl_preview_warn": "\n⚠️ Duýduryş: {lines}",
    "cl_preview_bad": "\n\n❌ Nädogry (goşulmaz):\n{lines}",
    "cl_saved": "✅ Ýatda saklandy: ➕ {added} goşuldy · 🗑 {removed} pozuldy · ⏭ {skipped} eýýäm bardy",
    "cl_applying": "Ulanyjylaryň Drive faýllary täzelenýär...",
    "cl_applied": "🔄 Drive täzelendi: ♻️ {updated} · ➕ {added} · 🔁 {recreated}{extra}",
    "cl_cancelled": "Ýatyryldy.",
    "cl_session_lost": "Bu amal gutardy ýa-da ýatyryldy. Gaýtadan başlaň.",
    "cl_list_title_all": "📋 Hemmeler üçin kodlar ({total}) — sahypa {page}/{pages}",
    "cl_list_title_user": "📋 {username} üçin aýratyn kodlar ({total}) — sahypa {page}/{pages}",
    "cl_list_empty": "Entek kod ýok.",
    "cl_list_hint": "Düwme: kody doly görmek · ✏️ üýtget · 🗑 poz",
    "cl_show": "🔗 #{id} — {label}\n{endpoint}",
    "cl_deleted": "🗑 #{id} pozuldy.",
    "cl_not_found": "Bu kod tapylmady (öň pozulan bolmagy mümkin).",
    "cl_ask_edit": "✏️ #{id} ({label}) üçin TÄZE kody iberiň (bir kod):",
    "cl_edit_invalid": "Kod nädogry ❌ {error}\nGaýtadan iberiň:",
    "cl_edit_dup": "Bu kod eýýäm bar ❌",
    "cl_edit_ok": "✅ #{id} täzelendi: {label}",
    "cl_confirm_clear": "⚠️ {scope} üçin {n} kod pozular. Dowam edeliňmi? (Pozmazdan öň awtomatik ätiýaçlyk alynýar)",
    "cl_scope_all": "hemmeler",
    "cl_cleared": "🗑 {n} kod pozuldy.",
    "cl_user_view": "🧩 {username} — goşmaça kodlar\n\n👤 Aýratyn: {own} kod\n🌍 Hemmeler üçin (goşulýar): {glob} kod\n\nAbuna: Marzban linkleri + hemmeler üçin kodlar + aýratyn kodlar",
    "cl_ask_finduser": "Ulanyjy adyny ýazyň:",
    "cl_user_not_found": "«{name}» Marzban-da tapylmady ❌",
    "cl_mode_changed": "Goşuş usuly: {mode} ✅",
    "cl_inactive_changed": "Işjeň däl ulanyjylara goşmaça kod: {state} ✅ (indiki sinhronda ýerine ýetirilýär)",
    "cl_doc_bad": "Faýl okalmady ❌ (.txt, UTF-8, iň köp 2 MB)",
}


from lang_ext import EXT_TM, EXT_TR   # noqa: E402
from lang_tr import TR                # noqa: E402

from lang_rbac import RB_TM, RB_TR    # noqa: E402

from lang_hostip import HI_TM, HI_TR  # noqa: E402

TM.update(EXT_TM)
TM.update(RB_TM)
TM.update(HI_TM)
_TR_ALL = {**TM, **TR, **EXT_TR, **RB_TR, **HI_TR}      # tr'de eksik anahtar olursa Türkmençeye düşer (bot asla KeyError vermez)
_lang = {"code": "tm"}


def set_language(code: str):
    _lang["code"] = "tr" if code == "tr" else "tm"


def get_language() -> str:
    return _lang["code"]


class _Proxy(dict):
    """T["anahtar"] -> etkin dildeki metin. Eski kodun tamamı değişmeden çalışır."""
    def __getitem__(self, k):
        return (_TR_ALL if _lang["code"] == "tr" else TM)[k]

    def get(self, k, d=None):
        return (_TR_ALL if _lang["code"] == "tr" else TM).get(k, d)

    def __contains__(self, k):
        return k in TM

    def __iter__(self):
        return iter(TM)

    def __len__(self):
        return len(TM)


T = _Proxy()
