import {
  Alert, AlertDescription, AlertIcon, Badge, Box, Button, Code, Flex, FormControl, FormHelperText, FormLabel, HStack, Input, Modal, ModalBody,
  ModalCloseButton, ModalContent, ModalHeader, ModalOverlay, Select, SimpleGrid, Spinner, Switch, Tab, TabList, TabPanel, TabPanels, Tabs, Text,
  Textarea, useColorModeValue, useToast, VStack,
} from "@chakra-ui/react";
import { useDashboard } from "contexts/DashboardContext";
import { FC, ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { fetch } from "service/http";
import { apiError, fmtSeconds, useGT } from "./gi18n";

const MASK = "********";
type S = Record<string, any>;

const Stat: FC<{ label: string; value: ReactNode; hint?: string; tone?: string }> = ({ label, value, hint, tone }) => {
  const bg = useColorModeValue("white", "whiteAlpha.50");
  const bd = useColorModeValue("gray.200", "whiteAlpha.200");
  return (
    <Box p={4} rounded="xl" borderWidth="1px" borderColor={bd} bg={bg} borderLeftWidth="4px" borderLeftColor={tone || "primary.400"}>
      <Text fontSize="xs" opacity={0.65}>{label}</Text>
      <Text fontSize="xl" fontWeight="bold" lineHeight="1.3">{value}</Text>
      {hint && <Text fontSize="xs" opacity={0.6} noOfLines={2}>{hint}</Text>}
    </Box>
  );
};

const Row: FC<{ title: string; help?: string; children: ReactNode }> = ({ title, help, children }) => (
  <Flex justify="space-between" align="center" gap={4} py={3} wrap="wrap">
    <Box maxW="520px"><Text fontWeight="medium" fontSize="sm">{title}</Text>{help && <Text fontSize="xs" opacity={0.65}>{help}</Text>}</Box>
    {children}
  </Flex>
);

const Body: FC = () => {
  const { g, lang } = useGT();
  const toast = useToast();
  const [status, setStatus] = useState<any>(null);
  const [form, setForm] = useState<S>({});
  const [orig, setOrig] = useState<S>({});
  const [events, setEvents] = useState<any[]>([]);
  const [busy, setBusy] = useState(false);
  const [adminsText, setAdminsText] = useState("");
  const hero = useColorModeValue("linear(to-r, primary.500, purple.500)", "linear(to-r, primary.600, purple.700)");

  // the 20 s refresh must never overwrite what is being typed: fields that differ from the last loaded value are kept
  const origRef = useRef<S>({});
  const load = useCallback(async (saved: string[] = []) => {
    try {
      const [st, se, ev]: any[] = await Promise.all([
        fetch("/google-api/status"), fetch("/google-api/settings"), fetch("/google-api/access/events", { query: { limit: 30 } }),
      ]);
      setStatus(st); setEvents((ev.events || []).slice().reverse());
      const before = origRef.current;
      const same = (a: any, b: any) => JSON.stringify(a) === JSON.stringify(b);
      const text = (x: S) => (x.admin_ids || []).join(", ");
      setForm((f) => {
        const next: S = { ...se.settings };
        Object.keys(f).forEach((k) => { if (!saved.includes(k) && !same(f[k], before[k])) next[k] = f[k]; });
        return next;
      });
      setAdminsText((cur) => (saved.includes("admin_ids") || cur === text(before) ? text(se.settings) : cur));
      setOrig(se.settings);
      origRef.current = se.settings;
    } catch (e) { toast({ status: "error", title: apiError(e) }); }
  }, [toast]);
  useEffect(() => { load(); const t = setInterval(() => load(), 20000); return () => clearInterval(t); }, [load]);

  const set = (k: string, v: any) => setForm((f) => ({ ...f, [k]: v }));
  const dirtyKeys = Object.keys(form).filter((k) => JSON.stringify(form[k]) !== JSON.stringify(orig[k]));

  const saveKeys = async (keys: string[], label?: string) => {
    setBusy(true);
    try {
      const patch: S = {};
      keys.forEach((k) => (patch[k] = form[k]));
      await fetch("/google-api/settings", { method: "PUT", body: patch });
      toast({ status: "success", title: label || g("saved"), duration: 2200 });
      await load(keys);
    } catch (e) { toast({ status: "error", title: apiError(e), duration: 7000 }); }
    setBusy(false);
  };
  // one button for the whole tab: token, language and Telegram IDs belong together
  const saveBot = async () => {
    const ids = adminsText.split(/[\s,;]+/).filter(Boolean).map(Number);
    if (ids.some((n) => !Number.isInteger(n) || n <= 0)) return toast({ status: "error", title: g("adminsBad") });
    const body: S = { admin_ids: ids };
    ["bot_token", "bot_language"].filter((k) => dirtyKeys.includes(k)).forEach((k) => (body[k] = form[k]));
    setBusy(true);
    try { await fetch("/google-api/settings", { method: "PUT", body }); toast({ status: "success", title: g("saved"), duration: 2200 }); await load(Object.keys(body)); }
    catch (e) { toast({ status: "error", title: apiError(e), duration: 7000 }); }
    setBusy(false);
  };
  const toggle = async (k: string, v: boolean) => {
    set(k, v);
    try { await fetch("/google-api/settings", { method: "PUT", body: { [k]: v } }); await load([k]); } catch (e) { toast({ status: "error", title: apiError(e) }); set(k, !v); }
  };
  const refresh = async () => {
    try { await fetch("/google-api/refresh", { method: "POST", query: { reason: "manual" } }); toast({ status: "success", title: g("refreshAsked"), duration: 2500 }); } catch (e) { toast({ status: "error", title: apiError(e) }); }
  };

  if (!status) return <Flex justify="center" p={10}><Spinner /></Flex>;
  const hb = status.heartbeat || {};
  const online = status.bot_online;
  const SaveBtn: FC<{ keys: string[] }> = ({ keys }) => (
    <Button size="sm" colorScheme="primary" isLoading={busy} isDisabled={!keys.some((k) => dirtyKeys.includes(k))} onClick={() => saveKeys(keys)}>{g("save")}</Button>
  );
  const secretField = (k: string, label: string, help?: string) => (
    <FormControl>
      <FormLabel fontSize="sm">{label}</FormLabel>
      <Input size="sm" type="password" autoComplete="new-password" value={form[k] ?? ""} placeholder={orig[k] === MASK ? MASK : ""}
        onChange={(e) => set(k, e.target.value)} onFocus={(e) => { if (form[k] === MASK) set(k, ""); e.target.select?.(); }}
        onBlur={() => { if (form[k] === "" && orig[k] === MASK) set(k, MASK); }} />
      <FormHelperText fontSize="xs">{help || g("secretKept")}</FormHelperText>
    </FormControl>
  );

  return (
    <VStack align="stretch" spacing={4}>
      {/* hero */}
      <Flex bgGradient={hero} color="white" rounded="2xl" p={{ base: 4, md: 5 }} justify="space-between" align="center" gap={4} wrap="wrap">
        <Box>
          <HStack mb={1}><Text fontSize="lg" fontWeight="bold">{g("master")}</Text>
            <Badge colorScheme={form.enabled ? "green" : "red"} rounded="full" px={2}>{form.enabled ? g("on") : g("off")}</Badge></HStack>
          <Text fontSize="sm" opacity={0.9}>{form.enabled ? g("masterOn") : g("masterOff")}</Text>
        </Box>
        <Switch size="lg" colorScheme="green" isChecked={!!form.enabled} onChange={(e) => toggle("enabled", e.target.checked)} />
      </Flex>

      {status.bot_configured && form.enabled && !online && (
        <Alert status="warning" rounded="lg"><AlertIcon /><AlertDescription fontSize="sm">{g("botNotRunning")} <Code>marzban bot</Code></AlertDescription></Alert>
      )}

      <Tabs variant="soft-rounded" colorScheme="primary" isLazy={false}>
        <TabList overflowX="auto" pb={2} gap={1}>
          {["tabOverview", "tabBot", "tabDrive", "tabAccess", "tabBackup", "tabEvents"].map((k) => <Tab key={k} fontSize="sm" whiteSpace="nowrap">{g(k)}</Tab>)}
        </TabList>
        <TabPanels>
          {/* ---------------- overview */}
          <TabPanel px={0}>
            <SimpleGrid columns={{ base: 1, sm: 2, lg: 4 }} spacing={3}>
              <Stat label={g("botOnline")} value={online ? "● " + g("on") : "○ " + g("off")} tone={online ? "green.400" : "red.400"}
                hint={hb.seen_at ? new Date(hb.seen_at + "Z").toLocaleString() : online === null ? g("botNever") : g("botOffline")} />
              <Stat label={g("revision")} value={`#${status.revision}`} />
              <Stat label={g("usersInPanel")} value={hb.total_users ?? "—"} hint={`${g("usersInBot")}: ${hb.db_users ?? "—"}`} />
              <Stat label={g("lastSync")} value={hb.last_sync_at ? new Date(hb.last_sync_at).toLocaleTimeString() : "—"}
                hint={hb.last_sync_at ? `+${hb.last_sync_added ?? 0} ♻${hb.last_sync_updated ?? 0} −${hb.last_sync_removed ?? 0} ✗${hb.last_sync_failed ?? 0}` : undefined} />
              <Stat label={hb.gdrive_ok === false ? g("driveErr") : g("driveOk")} value={hb.gdrive_ok === false ? "✗" : hb.gdrive_ok ? "✓" : "—"} tone={hb.gdrive_ok === false ? "red.400" : "green.400"} hint={hb.gdrive_error} />
              <Stat label={g("mirror")} value={Object.entries(status.mirror || {}).map(([k, v]) => `${k}: ${v}`).join(" · ") || "—"} tone="purple.400" />
              <Stat label={g("policyUsers")} value={status.access?.users_with_policy ?? 0} tone="orange.400" />
              <Stat label={g("stopped")} value={status.access?.stopped_by_engine ?? 0} tone="red.400" />
            </SimpleGrid>
            {hb.paused && <Alert status="warning" mt={3} rounded="lg"><AlertIcon /><AlertDescription fontSize="sm">{g("pausedNote")}</AlertDescription></Alert>}
          </TabPanel>

          {/* ---------------- bot */}
          <TabPanel px={0}>
            <VStack align="stretch" spacing={4}>
              {secretField("bot_token", g("token"), g("tokenHelp"))}
              <FormControl>
                <FormLabel fontSize="sm">{g("admins")}</FormLabel>
                <Textarea size="sm" rows={2} value={adminsText} onChange={(e) => setAdminsText(e.target.value)} placeholder="123456789, 987654321" />
                <FormHelperText fontSize="xs">{g("adminsHelp")}</FormHelperText>
              </FormControl>
              <FormControl maxW="260px">
                <FormLabel fontSize="sm">{g("language")}</FormLabel>
                <Select size="sm" value={form.bot_language || "tm"} onChange={(e) => set("bot_language", e.target.value)}>
                  <option value="tr">{g("langTr")}</option><option value="tm">{g("langTm")}</option>
                </Select>
              </FormControl>
              <HStack justify="flex-end">
                <Button size="sm" colorScheme="primary" isLoading={busy} onClick={saveBot}>{g("save")}</Button>
              </HStack>
            </VStack>
          </TabPanel>

          {/* ---------------- drive */}
          <TabPanel px={0}>
            <VStack align="stretch" spacing={4}>
              <SimpleGrid columns={{ base: 1, md: 2 }} spacing={4}>
                {secretField("google_api_key", g("apiKey"), g("apiKeyHelp"))}
                <FormControl><FormLabel fontSize="sm">{g("interval")}</FormLabel>
                  <Input size="sm" type="number" min={1} max={1440} value={form.update_interval_minutes ?? 30} onChange={(e) => set("update_interval_minutes", Number(e.target.value))} /></FormControl>
                <FormControl><FormLabel fontSize="sm">{g("authMode")}</FormLabel>
                  <Select size="sm" value={form.gdrive_auth_mode || "oauth"} onChange={(e) => set("gdrive_auth_mode", e.target.value)}>
                    <option value="oauth">{g("authOauth")}</option><option value="service_account">{g("authSa")}</option></Select></FormControl>
                <FormControl><FormLabel fontSize="sm">{g("folder")}</FormLabel>
                  <Input size="sm" value={form.gdrive_folder_id ?? ""} onChange={(e) => set("gdrive_folder_id", e.target.value || null)} /></FormControl>
                <FormControl><FormLabel fontSize="sm">{g("oauthId")}</FormLabel>
                  <Input size="sm" value={form.gdrive_oauth_client_id ?? ""} onChange={(e) => set("gdrive_oauth_client_id", e.target.value || null)} /></FormControl>
                {secretField("gdrive_oauth_client_secret", g("oauthSecret"))}
                {secretField("gdrive_oauth_refresh_token", g("oauthRefresh"))}
                <FormControl><FormLabel fontSize="sm">{g("saPath")}</FormLabel>
                  <Input size="sm" value={form.service_account_path ?? ""} onChange={(e) => set("service_account_path", e.target.value || null)} /></FormControl>
              </SimpleGrid>
              <Box borderWidth="1px" rounded="xl" px={4}>
                <Row title={g("happHeaders")} help={g("happHeadersHelp")}>
                  <Switch isChecked={!!form.include_happ_headers} onChange={(e) => toggle("include_happ_headers", e.target.checked)} /></Row>
                <Row title={g("usageInfo")} help={g("usageInfoHelp")}>
                  <Switch isChecked={form.include_usage_info !== false} onChange={(e) => toggle("include_usage_info", e.target.checked)} /></Row>
                <Row title={g("smartNotice")} help={g("smartNoticeHelp")}>
                  <Switch isChecked={form.smart_announce !== false} onChange={(e) => toggle("smart_announce", e.target.checked)} /></Row>
                <Row title={g("happBranding")}><Switch isChecked={!!form.include_happ_branding} isDisabled={!form.include_happ_headers} onChange={(e) => toggle("include_happ_branding", e.target.checked)} /></Row>
              </Box>
              <Alert status="info" rounded="lg" fontSize="xs"><AlertIcon />{g("hwidWarn")}</Alert>
              <HStack justify="flex-end">
                <Button size="sm" variant="outline" onClick={refresh}>{g("refreshNow")}</Button>
                <SaveBtn keys={["google_api_key", "update_interval_minutes", "gdrive_auth_mode", "gdrive_folder_id", "gdrive_oauth_client_id", "gdrive_oauth_client_secret", "gdrive_oauth_refresh_token", "service_account_path"]} />
              </HStack>
            </VStack>
          </TabPanel>

          {/* ---------------- access engine */}
          <TabPanel px={0}>
            <Box borderWidth="1px" rounded="xl" px={4}>
              <Row title={g("engine")} help={g("engineHelp")}><Switch size="lg" isChecked={!!form.access_engine_enabled} onChange={(e) => toggle("access_engine_enabled", e.target.checked)} /></Row>
              <Row title={g("notify")}><Switch isChecked={!!form.access_notify} onChange={(e) => toggle("access_notify", e.target.checked)} /></Row>
            </Box>
            <SimpleGrid columns={{ base: 1, md: 2 }} spacing={4} mt={4}>
              <FormControl><FormLabel fontSize="sm">{g("tz")}</FormLabel>
                <Input size="sm" value={form.access_timezone ?? ""} onChange={(e) => set("access_timezone", e.target.value)} />
                <FormHelperText fontSize="xs">{g("tzHelp")}</FormHelperText></FormControl>
              <FormControl><FormLabel fontSize="sm">{g("idle")}</FormLabel>
                <Input size="sm" type="number" min={5} max={600} value={form.access_idle_gap_seconds ?? 30} onChange={(e) => set("access_idle_gap_seconds", Number(e.target.value))} />
                <FormHelperText fontSize="xs">{g("idleHelp")}</FormHelperText></FormControl>
            </SimpleGrid>
            <HStack justify="flex-end" mt={3}><SaveBtn keys={["access_timezone", "access_idle_gap_seconds"]} /></HStack>
          </TabPanel>

          {/* ---------------- backup */}
          <TabPanel px={0}>
            <Box borderWidth="1px" rounded="xl" px={4}>
              <Row title={g("backupOn")}><Switch isChecked={!!form.backup_enabled} onChange={(e) => toggle("backup_enabled", e.target.checked)} /></Row>
            </Box>
            <SimpleGrid columns={{ base: 1, md: 2 }} spacing={4} mt={4}>
              <FormControl><FormLabel fontSize="sm">{g("backupEvery")}</FormLabel>
                <Input size="sm" type="number" min={1} max={168} value={form.backup_interval_hours ?? 6} onChange={(e) => set("backup_interval_hours", Number(e.target.value))} /></FormControl>
              <FormControl><FormLabel fontSize="sm">{g("backupKeep")}</FormLabel>
                <Input size="sm" type="number" min={1} max={200} value={form.backup_keep ?? 20} onChange={(e) => set("backup_keep", Number(e.target.value))} /></FormControl>
            </SimpleGrid>
            <Text fontSize="sm" mt={4}>{g("dbPath")}: <Code>{hb.db_path || "—"}</Code> · {g("dbUsers")}: <b>{hb.db_users ?? "—"}</b></Text>
            <Text fontSize="xs" opacity={0.7} mt={2}>{g("backupInfo")}</Text>
            <HStack justify="flex-end" mt={3}><SaveBtn keys={["backup_interval_hours", "backup_keep"]} /></HStack>
          </TabPanel>

          {/* ---------------- events */}
          <TabPanel px={0}>
            <Text fontWeight="semibold" mb={2}>{g("eventsTitle")}</Text>
            {events.length === 0 ? <Text fontSize="sm" opacity={0.7}>{g("noEvents")}</Text> : (
              <VStack align="stretch" spacing={1}>
                {events.map((e) => (
                  <Flex key={e.id} fontSize="sm" gap={3} py={1} borderBottomWidth="1px" borderColor="blackAlpha.100" align="baseline">
                    <Text opacity={0.6} w="140px" flexShrink={0} fontSize="xs">{new Date(e.created_at).toLocaleString()}</Text>
                    <Badge colorScheme={e.type.endsWith("_stop") ? "red" : e.type === "restored" ? "green" : "gray"}>{e.type}</Badge>
                    <Text fontWeight="medium">{e.username || ""}</Text><Text opacity={0.7} noOfLines={1}>{e.detail}</Text>
                  </Flex>
                ))}
              </VStack>
            )}
          </TabPanel>
        </TabPanels>
      </Tabs>
      <Flex justify="space-between" align="center">
        <Text fontSize="xs" opacity={0.6}>{lang === "tr" ? "Türkçe" : "English"}</Text>
        <Button size="xs" variant="ghost" onClick={() => load()}>{g("reload")}</Button>
      </Flex>
    </VStack>
  );
};

export const GoogleApiDialog: FC = () => {
  const { isEditingGoogleApi, onEditingGoogleApi } = useDashboard();
  const { g } = useGT();
  return (
    <Modal isOpen={isEditingGoogleApi} onClose={() => onEditingGoogleApi(false)} size={{ base: "full", md: "4xl" }} scrollBehavior="inside">
      <ModalOverlay bg="blackAlpha.300" backdropFilter="blur(10px)" />
      <ModalContent mx={{ base: 0, md: 3 }} my={{ base: 0, md: "auto" }} rounded={{ base: 0, md: "2xl" }}>
        <ModalHeader pb={1}><Text>{g("title")}</Text><Text fontSize="xs" fontWeight="normal" opacity={0.65}>{g("subtitle")}</Text></ModalHeader>
        <ModalCloseButton />
        <ModalBody pb={6}>{isEditingGoogleApi && <Body />}</ModalBody>
      </ModalContent>
    </Modal>
  );
};
