import i18n from "i18next";
import { useCallback } from "react";
import { useTranslation } from "react-i18next";

/** Strings of the "Google API" section. Turkish and English; the active one follows the panel language. */
const TR: Record<string, any> = {
  title: "Google API", subtitle: "Telegram botu · Google Drive · Erişim politikası",
  menu: "Google API", save: "Kaydet", saved: "Kaydedildi", cancel: "Vazgeç", close: "Kapat", reload: "Yenile", yes: "Evet", no: "Hayır",
  tabOverview: "Genel", tabBot: "Telegram Bot", tabDrive: "Google Drive", tabAccess: "Erişim motoru", tabBackup: "Yedek & Veri", tabEvents: "Olaylar",
  master: "Google API entegrasyonu", masterOn: "Açık — bot Drive'ı panelle eşitliyor", masterOff: "Kapalı — bot Drive'a hiçbir şey yazmaz/silmez",
  botOnline: "Bot çevrimiçi", botOffline: "Bot görünmüyor", botNever: "Bot henüz bağlanmadı",
  adminsBad: "Telegram kimlikleri yalnızca rakamlardan oluşur, örn. 123456789",
  botNotRunning: "Ayarlar kayıtlı ama bot programı panele bağlanmıyor, bu yüzden Telegram'da yanıt vermez. Yeni kaydettiyseniz 1 dakika bekleyin; geçmezse sunucuda çalıştırın:",
  revision: "Ayar sürümü", lastSync: "Son senkron", usersInPanel: "Panelde kullanıcı", usersInBot: "Bot veritabanında",
  mirror: "Panel aynası", policyUsers: "Politikalı kullanıcı", stopped: "Motorun durdurduğu",
  driveOk: "Google Drive bağlı", driveErr: "Drive hatası", pausedNote: "Bot duraklatıldı",
  token: "Telegram bot belirteci", tokenHelp: "@BotFather'dan alınır. Değiştirince bot kendini otomatik yeniden başlatır.",
  admins: "İzinli Telegram kimlikleri", adminsHelp: "Sadece bu kimlikler botu kullanabilir. Boşluk veya virgülle ayırın.",
  language: "Bot dili", langTr: "Türkçe", langTm: "Türkmençe",
  apiKey: "Google API anahtarı", apiKeyHelp: "alt=media bağlantıları için gerekir.",
  authMode: "Drive kimlik doğrulama", authOauth: "Kişisel Google hesabı (OAuth)", authSa: "Servis hesabı",
  folder: "Drive klasör kimliği (isteğe bağlı)", interval: "Senkron aralığı (dakika)",
  oauthId: "OAuth Client ID", oauthSecret: "OAuth Client Secret", oauthRefresh: "OAuth Refresh Token", saPath: "Servis hesabı dosya yolu",
  happHeaders: "Happ ayarlarını Drive dosyasına yaz", happHeadersHelp: "Başlık, duyuru, destek bağlantısı, otomatik güncelleme ve direktif satırları dosyanın en üstüne eklenir. Happ penceresinden kaydedince dosyalar otomatik yenilenir.",
  smartNotice: "Akıllı bildirim (kullanıcıya göre otomatik)", smartNoticeHelp: "Süre bitmek üzere / bitti, kota doldu gibi durumlarda Happ duyurusuna kullanıcıya özel uyarı yazılır (bot dilinde). Kapalıysa sabit duyuru kullanılır.", smartDays: "Kaç gün kala uyar", smartPct: "Kota uyarısı (%)",
  usageInfo: "Trafik çubuğu (kullanılan / toplam)", usageInfoHelp: "Drive dosyasına da kullanım satırı eklenir; Happ’ta panel aboneliğindeki gibi 34,8GB/∞ görünür.",
  happBranding: "Grup/genel marka metinlerini de uygula", refreshNow: "Drive dosyalarını şimdi yenile", refreshAsked: "Yenileme isteği gönderildi",
  hwidWarn: "Not: Drive'daki statik dosyalar panelin cihaz limiti (HWID) denetiminden geçmez; bu Drive'ın doğası gereğidir.",
  engine: "Erişim motoru", engineHelp: "Etkin kullanım süresini ve saat/gün takvimini uygular; süresi dolan veya saat dışı kullanıcıları otomatik durdurur, izin gelince geri açar. Elle durdurduklarınıza dokunmaz.",
  tz: "Varsayılan saat dilimi", tzHelp: "Örn. Asia/Ashgabat, Europe/Istanbul veya UTC+5",
  idle: "Boşta sayılma eşiği (sn)", idleHelp: "Bu süreden uzun kesintiler etkin kullanım süresine eklenmez.",
  notify: "Süre doldu / saat dışı olaylarını Telegram'dan bildir",
  backupOn: "Otomatik yedek", backupEvery: "Yedek aralığı (saat)", backupKeep: "Saklanacak yedek sayısı",
  dbPath: "Bot veritabanı yolu", dbUsers: "Veritabanındaki kayıt",
  backupInfo: "Bot, data.db'yi bütünlük kontrolüyle yedekler; dosya bozulur veya kaybolursa son yedekten ya da panel aynasından otomatik geri kurar — linkler değişmez.",
  eventsTitle: "Son erişim olayları", noEvents: "Henüz olay yok.",
  secretKept: "Boş/maskeli bırakırsanız mevcut değer korunur.",
  err: "İşlem başarısız", nothing: "—", on: "Açık", off: "Kapalı",
  // access editor
  draftNote: "Kullanıcıyı kaydedince bu zaman politikası da uygulanır.",
  accTitle: "Zaman politikası (süre · saat/gün takvimi)", accUser: "Bu kullanıcı için", accGroup: "Bu grup için",
  timerSec: "Etkin kullanım süresi", timerHelp: "Sayaç yalnızca kullanıcı bağlıyken çalışır, durunca bekler, tekrar bağlanınca kaldığı yerden sürer. Süre dolunca kullanıcı otomatik durdurulur.",
  tabAuto: "Otomasyon", freed: "Bırakılan", memTitle: "Bellek bütçesi", memHelp: "Panelin bellek kullanımı bütçede tutulur: eşik aşılınca önbellekler ve çöp bırakılır, büyük işler küçük parçalara/diske alınır.",
  memUsed: "Kullanılan", memOk: "Rahat", memSoft: "Yumuşak baskı", memHard: "Sert baskı", memRelieve: "Şimdi boşalt", memContainer: "Konteyner toplamı",
  memGuard: "Bellek bekçisi", memGuardHelp: "30 sn'de bir ölçer; kapalıysa hiçbir şey yapmaz.", memBudget: "Bütçe (MB)", memSoftPct: "Yumuşak eşik (%)", memHardPct: "Sert eşik (%)",
  smartTitle: "Akıllı bildirim", engineTitle: "Zaman politikası motoru",
  hostIpInfo: "Telegram botuna bir IP gönderin: seçtiğiniz hostların adresi otomatik güncellenir (Xray + Hysteria 2). Seçim botta saklanır; /hostip ile değiştirilir.",
  limited: "Süreli", hours: "saat", addRange: "Aralık ekle", removeRange: "Aralığı sil", allDay: "Tüm gün", presets: "Hazır", pAll: "Her gün", pWeek: "Hafta içi", pWeekend: "Hafta sonu", pNight: "Gece",
  inherit: "Devral", unlimited: "Sınırsız", custom: "Özel", minutes: "dk", remaining: "Kalan", used: "Kullanılan",
  resetEvery: "Sıfırlama", rNone: "Sıfırlanmaz", rDaily: "Günlük", rWeekly: "Haftalık", rMonthly: "Aylık",
  schedule: "Saat / gün takvimi", scheduleHelp: "Örn. 08:00–22:00. Gece yarısını geçen aralıklar (22:00–06:00) desteklenir. Başlangıç = bitiş ise tüm gün.",
  days: ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"], start: "Başlangıç", end: "Bitiş", tzOwn: "Saat dilimi", tzPanel: "Panel varsayılanı",
  schedOn: "Takvim açık", schedOff: "Takvim yok (devral)", allowedNow: "Şu an izinli", blockedNow: "Şu an izin dışı", nextChange: "Sonraki değişim",
  resetCounter: "Sayacı sıfırla", addTime: "Süre ekle", addMin: "+30 dk", clear: "Özel politikayı kaldır",
  stateTimer: "Süre doldu — durduruldu", stateSchedule: "Saat dışı — durduruldu", stateOk: "Normal",
  source: "Kaynak", srcUser: "kullanıcı", srcGroup: "grup", srcDefault: "yok",
  groupApplies: "Gruptaki tüm kullanıcılara uygulanır; kullanıcının kendi politikası grubunkini geçersiz kılar.",
  saveFirst: "Önce grubu kaydedin.",
  // happ
  happDriveTitle: "Google Drive entegrasyonu", happDriveOn: "Bu ayarlar Drive dosyalarına da yazılıyor", happDriveOff: "Drive'a yazma kapalı",
  happDriveEnable: "Drive'a da yaz", happDriveHint: "Kaydettiğinizde bot Drive dosyalarını otomatik günceller.",
};

const EN: Record<string, any> = {
  title: "Google API", subtitle: "Telegram bot · Google Drive · Access policy",
  menu: "Google API", save: "Save", saved: "Saved", cancel: "Cancel", close: "Close", reload: "Reload", yes: "Yes", no: "No",
  tabOverview: "Overview", tabBot: "Telegram bot", tabDrive: "Google Drive", tabAccess: "Access engine", tabBackup: "Backup & data", tabEvents: "Events",
  master: "Google API integration", masterOn: "On — the bot keeps Drive in sync with the panel", masterOff: "Off — the bot writes / deletes nothing on Drive",
  botOnline: "Bot online", botOffline: "Bot not seen", botNever: "Bot has not connected yet",
  adminsBad: "Telegram IDs contain digits only, e.g. 123456789",
  botNotRunning: "The settings are saved, but the bot program is not connected to the panel, so it cannot answer in Telegram. If you just saved, wait a minute; otherwise run on the server:",
  revision: "Settings revision", lastSync: "Last sync", usersInPanel: "Users in panel", usersInBot: "In bot database",
  mirror: "Panel mirror", policyUsers: "Users with a policy", stopped: "Stopped by the engine",
  driveOk: "Google Drive connected", driveErr: "Drive error", pausedNote: "Bot paused",
  token: "Telegram bot token", tokenHelp: "From @BotFather. Changing it restarts the bot automatically.",
  admins: "Allowed Telegram IDs", adminsHelp: "Only these IDs can use the bot. Separate with space or comma.",
  language: "Bot language", langTr: "Turkish", langTm: "Turkmen",
  apiKey: "Google API key", apiKeyHelp: "Needed for alt=media links.",
  authMode: "Drive authentication", authOauth: "Personal Google account (OAuth)", authSa: "Service account",
  folder: "Drive folder ID (optional)", interval: "Sync interval (minutes)",
  oauthId: "OAuth Client ID", oauthSecret: "OAuth Client Secret", oauthRefresh: "OAuth Refresh Token", saPath: "Service account file path",
  happHeaders: "Write Happ settings into the Drive files", happHeadersHelp: "Title, announcement, support link, auto-update and directive lines are put at the top of each file. Saving the Happ dialog refreshes the files automatically.",
  smartNotice: "Smart notice (automatic per user)", smartNoticeHelp: "Writes a per-user warning into the Happ announcement (in the bot language) when time is running out / expired / quota is nearly used. Off = the fixed announcement.", smartDays: "Warn days before the end", smartPct: "Quota warning (%)",
  usageInfo: "Traffic bar (used / total)", usageInfoHelp: "Adds the usage line to the Drive file, so Happ shows e.g. 34.8GB/∞ like the panel subscription.",
  happBranding: "Also apply group / global branding", refreshNow: "Refresh Drive files now", refreshAsked: "Refresh requested",
  hwidWarn: "Note: static files on Drive do not pass the panel's device-limit (HWID) check — that is inherent to Drive.",
  engine: "Access engine", engineHelp: "Enforces the active-usage timer and the hour/day schedule: stops users whose time is up or who are outside the window and re-enables them when allowed. Manually disabled users are never touched.",
  tz: "Default time zone", tzHelp: "e.g. Asia/Ashgabat, Europe/Istanbul or UTC+5",
  idle: "Idle gap (s)", idleHelp: "Gaps longer than this are not counted as active use.",
  notify: "Send timer / schedule events to Telegram",
  backupOn: "Automatic backups", backupEvery: "Backup interval (hours)", backupKeep: "Backups to keep",
  dbPath: "Bot database path", dbUsers: "Records in database",
  backupInfo: "The bot backs up data.db with an integrity check; if it is corrupted or lost it restores itself from the latest backup or from the panel mirror — links never change.",
  eventsTitle: "Recent access events", noEvents: "No events yet.",
  secretKept: "Leave empty / masked to keep the current value.",
  err: "Request failed", nothing: "—", on: "On", off: "Off",
  draftNote: "This time policy is applied when you save the user.",
  accTitle: "Time policy (usage timer · hours/days schedule)", accUser: "For this user", accGroup: "For this group",
  timerSec: "Active-usage timer", timerHelp: "The counter runs only while the user is connected, pauses when idle and resumes where it stopped. The user is stopped automatically when time is up.",
  tabAuto: "Automation", freed: "Released", memTitle: "Memory budget", memHelp: "The panel's memory stays inside the budget: past the threshold caches and garbage are released and big jobs switch to small batches / disk.",
  memUsed: "Used", memOk: "Comfortable", memSoft: "Soft pressure", memHard: "Hard pressure", memRelieve: "Release now", memContainer: "Container total",
  memGuard: "Memory guard", memGuardHelp: "Checks every 30 s; does nothing when off.", memBudget: "Budget (MB)", memSoftPct: "Soft threshold (%)", memHardPct: "Hard threshold (%)",
  smartTitle: "Smart notice", engineTitle: "Time policy engine",
  hostIpInfo: "Send an IP to the Telegram bot: the hosts you picked are re-addressed automatically (Xray + Hysteria 2). The selection is kept in the bot; change it with /hostip.",
  limited: "Limited", hours: "hours", addRange: "Add range", removeRange: "Remove range", allDay: "All day", presets: "Presets", pAll: "Every day", pWeek: "Weekdays", pWeekend: "Weekend", pNight: "Night",
  inherit: "Inherit", unlimited: "Unlimited", custom: "Custom", minutes: "min", remaining: "Remaining", used: "Used",
  resetEvery: "Reset", rNone: "Never", rDaily: "Daily", rWeekly: "Weekly", rMonthly: "Monthly",
  schedule: "Hour / day schedule", scheduleHelp: "e.g. 08:00–22:00. Overnight ranges (22:00–06:00) work. Start = end means all day.",
  days: ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], start: "Start", end: "End", tzOwn: "Time zone", tzPanel: "Panel default",
  schedOn: "Schedule on", schedOff: "No schedule (inherit)", allowedNow: "Allowed now", blockedNow: "Outside window", nextChange: "Next change",
  resetCounter: "Reset counter", addTime: "Add time", addMin: "+30 min", clear: "Remove own policy",
  stateTimer: "Time is up — stopped", stateSchedule: "Outside schedule — stopped", stateOk: "Normal",
  source: "Source", srcUser: "user", srcGroup: "group", srcDefault: "none",
  groupApplies: "Applies to every member; a user's own policy overrides the group's.",
  saveFirst: "Save the group first.",
  happDriveTitle: "Google Drive integration", happDriveOn: "These settings are also written into the Drive files", happDriveOff: "Writing to Drive is off",
  happDriveEnable: "Also write to Drive", happDriveHint: "When you save, the bot updates the Drive files automatically.",
};

/** The section follows the PANEL's language (the same switch as the rest of the dashboard): Turkish when the panel
 *  language is Turkish, English otherwise. Nothing is forced and nothing is stored separately. */
const isTr = (): boolean => String(i18n.language || "en").toLowerCase().startsWith("tr");

export const useGT = () => {
  useTranslation();                                   // re-render when the panel language changes
  const tr = isTr();
  const g = useCallback((k: string): any => (tr ? TR : EN)[k] ?? EN[k] ?? TR[k] ?? k, [tr]);
  return { g, lang: tr ? "tr" : "en" };
};

export const apiError = (e: any): string => {
  const d = e?.response?._data?.detail;
  if (Array.isArray(d)) return d.map((x: any) => String(x.msg ?? x.message ?? "").replace(/^Value error,\s*/i, "")).join("; ");
  if (typeof d === "string") return d;
  return e?.message || "Request failed";
};

export const fmtSeconds = (s: number | null | undefined): string => {
  if (s === null || s === undefined) return "—";
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  const [H, M] = isTr() ? ["sa", "dk"] : ["h", "m"];
  if (h && m) return `${h}${H} ${m}${M}`;
  if (h) return `${h}${H}`;
  return `${m}${M}`;
};
