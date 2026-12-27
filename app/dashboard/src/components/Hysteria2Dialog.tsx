import {
  Alert,
  AlertDescription,
  AlertIcon,
  Badge,
  Box,
  Button,
  Code,
  FormControl,
  FormLabel,
  HStack,
  Input,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalFooter,
  ModalHeader,
  ModalOverlay,
  Select,
  SimpleGrid,
  Spinner,
  Switch,
  Tab,
  TabList,
  TabPanel,
  TabPanels,
  Tabs,
  Text,
  useToast,
  VStack,
  Wrap,
  WrapItem,
} from "@chakra-ui/react";
import { useDashboard } from "contexts/DashboardContext";
import { hostsErrorMessage } from "contexts/Hysteria2HostsContext";
import { FC, ReactNode, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useQuery, useQueryClient } from "react-query";
import { fetch } from "service/http";
import { generateSuccessMessage } from "utils/toastHandler";

type Json = Record<string, any>;
const STATUS_KEY = "hysteria2-status";
const SETTINGS_KEY = "hysteria2-settings";

const uptime = (s?: number | null) => {
  if (s == null) return "—";
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  return `${d ? d + "d " : ""}${h}h ${m}m`;
};

const kb = (n: number) => (n > 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);

// Module level on purpose: a component declared inside the dialog would remount (and lose focus) on every keystroke.
const Field: FC<{ label: string; children: ReactNode }> = ({ label, children }) => (
  <FormControl>
    <FormLabel fontSize="xs" opacity={0.7} mb={1}>
      {label}
    </FormLabel>
    {children}
  </FormControl>
);

const getIn = (o: Json, path: string) => path.split(".").reduce((a: any, k) => (a == null ? a : a[k]), o);
const setIn = (o: Json, path: string, v: any): Json => {
  const c = JSON.parse(JSON.stringify(o));
  const keys = path.split(".");
  let cur = c;
  keys.slice(0, -1).forEach((k) => {
    if (cur[k] == null || typeof cur[k] !== "object") cur[k] = {};
    cur = cur[k];
  });
  cur[keys[keys.length - 1]] = v;
  return c;
};

const GLOBAL_KEYS = ["enabled", "auth_mode", "log", "network", "quic", "udp", "resolver", "sniff", "tls"];

export const Hysteria2Dialog: FC = () => {
  const { isEditingHysteria2, onEditingHysteria2, onEditingHosts } = useDashboard();
  const { t } = useTranslation();
  const H = (k: string, d: string) => String(t(`hysteria2.s.${k}`, d));
  const toast = useToast();
  const qc = useQueryClient();
  const [form, setForm] = useState<Json | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [logs, setLogs] = useState<string[] | null>(null);
  const [diag, setDiag] = useState<Json | null>(null);
  const [clean, setClean] = useState<Json | null>(null);

  const status = useQuery<Json>(STATUS_KEY, () => fetch("/hysteria2/status"), {
    enabled: isEditingHysteria2,
    refetchInterval: isEditingHysteria2 ? 5000 : false,
  });
  const settings = useQuery<Json>(SETTINGS_KEY, () => fetch("/hysteria2/settings"), {
    enabled: isEditingHysteria2,
    refetchOnWindowFocus: false,
  });

  useEffect(() => {
    if (isEditingHysteria2 && settings.data) setForm(settings.data.settings);
  }, [settings.data, isEditingHysteria2]);

  const fail = (e: any) =>
    toast({ title: hostsErrorMessage(e), status: "error", isClosable: true, position: "top", duration: 6000 });
  const run = async (name: string, fn: () => Promise<any>, ok?: string) => {
    setBusy(name);
    try {
      const r = await fn();
      if (ok) generateSuccessMessage(ok, toast);
      status.refetch();
      return r;
    } catch (e: any) {
      fail(e);
    } finally {
      setBusy(null);
    }
  };
  const post = (path: string) => () => fetch(`/hysteria2/${path}`, { method: "POST" });

  const save = () =>
    run(
      "save",
      async () => {
        const body: Json = {};
        GLOBAL_KEYS.forEach((k) => (body[k] = form![k]));
        await fetch("/hysteria2/settings", { method: "PUT", body });
        await settings.refetch();
        qc.invalidateQueries("inbounds");
      },
      H("saved", "Saved")
    );

  const s = status.data;
  const set = (path: string, v: any) => setForm((f) => (f ? setIn(f, path, v) : f));
  const text = (path: string, props: Json = {}) => (
    <Input size="sm" value={getIn(form!, path) ?? ""} onChange={(e) => set(path, e.target.value)} {...props} />
  );
  const num = (path: string) => (
    <Input
      size="sm"
      type="number"
      value={getIn(form!, path) ?? ""}
      onChange={(e) => set(path, e.target.value === "" ? null : Number(e.target.value))}
    />
  );
  const pick = (path: string, options: string[]) => (
    <Select size="sm" value={getIn(form!, path) ?? options[0]} onChange={(e) => set(path, e.target.value)}>
      {options.map((o) => (
        <option key={o} value={o}>
          {o}
        </option>
      ))}
    </Select>
  );

  const close = () => onEditingHysteria2(false);
  const state = !s ? "…" : !s.enabled ? "off" : s.all_running ? "on" : s.running ? "partial" : "stopped";

  return (
    <Modal isOpen={isEditingHysteria2} onClose={close} size="lg" scrollBehavior="inside">
      <ModalOverlay bg="blackAlpha.300" backdropFilter="blur(10px)" />
      <ModalContent mx={3}>
        <ModalHeader pb={1}>Hysteria 2</ModalHeader>
        <ModalCloseButton />
        <ModalBody pt={0}>
          {(status.isLoading || settings.isLoading || !form) && (
            <HStack py={6} justify="center">
              <Spinner />
            </HStack>
          )}
          {s && form && (
            <Tabs size="sm" isLazy>
              <TabList overflowX="auto" overflowY="hidden">
                <Tab flexShrink={0}>{H("status", "Status")}</Tab>
                <Tab flexShrink={0}>{H("settings", "Settings")}</Tab>
                <Tab flexShrink={0} onClick={() => !diag && run("diag", async () => setDiag(await fetch("/hysteria2/diagnostics")))}>
                  {H("diagnostics", "Diagnostics")}
                </Tab>
              </TabList>
              <TabPanels>
                {/* ------------------------------------------------------------ status */}
                <TabPanel px={0}>
                  <VStack align="stretch" spacing={3}>
                    <HStack justify="space-between">
                      <HStack>
                        <Switch
                          isChecked={!!form.enabled}
                          onChange={(e) => set("enabled", e.target.checked)}
                        />
                        <Badge
                          colorScheme={state === "on" ? "green" : state === "off" ? "gray" : "orange"}
                        >
                          {state === "…" ? state : H(state, state)}
                        </Badge>
                      </HStack>
                      <Text fontSize="xs" opacity={0.7}>
                        {H("openHosts", "Hosts")}: {s.hosts_active}/{s.hosts_total}, {s.accounts} {H("accounts", "accounts")}
                        {s.binary?.version ? `, v${String(s.binary.version).replace(/^v/, "")}` : ""}
                      </Text>
                    </HStack>

                    {!s.binary?.installed && (
                      <Alert status="error" fontSize="xs" borderRadius="md">
                        <AlertIcon />
                        {H("noBinary", "The hysteria binary is not installed.")}
                      </Alert>
                    )}
                    {s.last_error && (
                      <Alert status="warning" fontSize="xs" borderRadius="md" alignItems="flex-start">
                        <AlertIcon />
                        <AlertDescription wordBreak="break-word">{s.last_error.message}</AlertDescription>
                      </Alert>
                    )}
                    {s.hosts_total === 0 && (
                      <Alert status="info" fontSize="xs" borderRadius="md">
                        <AlertIcon />
                        {H("noHosts", "No Hysteria 2 host yet. Add one in Hosts.")}
                      </Alert>
                    )}

                    {s.instances.map((i: Json) => (
                      <Box key={i.port} borderWidth="1px" borderRadius="md" p={2} fontSize="xs" _dark={{ borderColor: "gray.600" }}>
                        <HStack justify="space-between" flexWrap="wrap">
                          <HStack>
                            <Text fontWeight="semibold">UDP {i.port}</Text>
                            <Badge colorScheme={i.healthy ? "green" : i.running ? "orange" : "red"}>
                              {i.healthy ? H("ok", "OK") : i.running ? H("starting", "Starting") : H("stopped", "Stopped")}
                            </Badge>
                            <Badge colorScheme={i.tls?.ready === false ? "red" : i.tls?.ready ? "green" : "gray"}>
                              {H(`tls_${i.tls_mode}`, i.tls_mode)}
                            </Badge>
                          </HStack>
                          <Text opacity={0.7}>
                            {t("hysteria2.s.hostsN", { n: i.hosts.length })}, {uptime(i.uptime_seconds)}
                          </Text>
                        </HStack>
                        {i.tls?.problem && <Text color="red.400" mt={1}>{i.tls.problem}</Text>}
                      </Box>
                    ))}

                    <Wrap spacing={2}>
                      <WrapItem>
                        <Button size="sm" colorScheme="primary" isLoading={busy === "save"} onClick={save}>
                          {H("apply", "Save & apply")}
                        </Button>
                      </WrapItem>
                      <WrapItem>
                        <Button size="sm" isLoading={busy === "restart"} isDisabled={!s.enabled} onClick={() => run("restart", post("restart"), H("restarted", "Restarted"))}>
                          {H("restart", "Restart")}
                        </Button>
                      </WrapItem>
                      <WrapItem>
                        <Button size="sm" isLoading={busy === "sync"} onClick={() => run("sync", post("sync"), H("synced", "Synced"))}>
                          {H("sync", "Sync users")}
                        </Button>
                      </WrapItem>
                      <WrapItem>
                        <Button size="sm" variant="outline" onClick={() => { close(); onEditingHosts(true); }}>
                          {H("openHosts", "Hosts")}
                        </Button>
                      </WrapItem>
                    </Wrap>

                    <Box borderTopWidth="1px" pt={2} _dark={{ borderColor: "gray.600" }}>
                      <HStack justify="space-between" flexWrap="wrap" rowGap={2}>
                        <Text fontSize="xs" opacity={0.8}>
                          {H("cleanup", "Old unused certificates are deleted weekly.")}
                          {s.last_cleanup?.at
                            ? ` ${new Date(s.last_cleanup.at).toLocaleDateString()}: ${s.last_cleanup.removed.length}`
                            : ""}
                        </Text>
                        <Button
                          size="xs"
                          variant="outline"
                          isLoading={busy === "clean"}
                          onClick={() =>
                            run("clean", async () => setClean(await fetch("/hysteria2/certificates/cleanup", { method: "POST", query: { dry_run: true } })))
                          }
                        >
                          {H("cleanNow", "Review")}
                        </Button>
                      </HStack>
                      {clean && (
                        <VStack align="stretch" mt={2} fontSize="xs" spacing={1}>
                          {clean.removed.length === 0 ? (
                            <Text opacity={0.7}>{H("nothing", "Nothing to delete.")}</Text>
                          ) : (
                            <>
                              {clean.removed.map((r: Json) => (
                                <Text key={r.path} opacity={0.8} wordBreak="break-all">
                                  {r.path} · {kb(r.bytes)}
                                </Text>
                              ))}
                              <Button
                                size="xs"
                                colorScheme="red"
                                alignSelf="flex-start"
                                isLoading={busy === "clean2"}
                                onClick={() =>
                                  run("clean2", async () => {
                                    await fetch("/hysteria2/certificates/cleanup", { method: "POST", query: { dry_run: false } });
                                    setClean(null);
                                  }, H("deleted", "Deleted"))
                                }
                              >
                                {H("deleteNow", "Delete now")} ({kb(clean.freed_bytes)})
                              </Button>
                            </>
                          )}
                        </VStack>
                      )}
                    </Box>

                    <Button
                      size="xs"
                      variant="ghost"
                      alignSelf="flex-start"
                      onClick={() => run("logs", async () => setLogs((await fetch("/hysteria2/logs", { query: { limit: 120 } })).lines))}
                    >
                      {H("logs", "Logs")}
                    </Button>
                    {logs && (
                      <Code fontSize="2xs" p={2} borderRadius="md" whiteSpace="pre-wrap" maxH="220px" overflowY="auto" display="block">
                        {logs.length ? logs.join("\n") : "—"}
                      </Code>
                    )}
                  </VStack>
                </TabPanel>

                {/* ------------------------------------------------------------ settings */}
                <TabPanel px={0}>
                  <SimpleGrid columns={{ base: 1, md: 2 }} spacing={3}>
                    <Field label={H("auth", "Authentication")}>{pick("auth_mode", ["http", "userpass"])}</Field>
                    <Field label={H("logLevel", "Log level")}>{pick("log.level", ["info", "warn", "error", "debug"])}</Field>
                    <Field label={H("bind", "Bind address (empty = all)")}>{text("network.bind_address")}</Field>
                    <Field label={H("quicIdle", "QUIC idle timeout")}>{text("quic.max_idle_timeout", { placeholder: "30s" })}</Field>
                    <Field label={H("quicStreams", "QUIC streams per connection")}>{num("quic.max_incoming_streams")}</Field>
                    <Field label={H("udpIdle", "UDP idle timeout")}>{text("udp.udp_idle_timeout", { placeholder: "60s" })}</Field>
                    <Field label={H("acmeCa", "Certificate authority")}>{pick("tls.acme.ca", ["letsencrypt", "zerossl"])}</Field>
                    <Field label={H("acmeChallenge", "Certificate challenge")}>{pick("tls.acme.challenge", ["http", "tls", "dns"])}</Field>
                    <Field label={H("acmeHttp", "HTTP challenge port (default 80)")}>{num("tls.acme.http_alt_port")}</Field>
                    <Field label={H("acmeTls", "TLS challenge port (default 443)")}>{num("tls.acme.tls_alt_port")}</Field>
                  </SimpleGrid>
                  <VStack align="stretch" mt={3} spacing={2}>
                    <HStack>
                      <Switch size="sm" isChecked={!!form.udp?.disable_udp} onChange={(e) => set("udp.disable_udp", e.target.checked)} />
                      <Text fontSize="sm">{H("disableUdp", "Disable UDP relay")}</Text>
                    </HStack>
                    <HStack>
                      <Switch size="sm" isChecked={!!form.sniff?.enable} onChange={(e) => set("sniff.enable", e.target.checked)} />
                      <Text fontSize="sm">{H("sniff", "Sniff destinations")}</Text>
                    </HStack>
                    <HStack>
                      <Switch size="sm" isChecked={!!form.udp?.speed_test} onChange={(e) => set("udp.speed_test", e.target.checked)} />
                      <Text fontSize="sm">{H("speedTest", "Allow speed test")}</Text>
                    </HStack>
                  </VStack>
                  <Button mt={4} size="sm" colorScheme="primary" isLoading={busy === "save"} onClick={save}>
                    {H("apply", "Save & apply")}
                  </Button>
                </TabPanel>

                {/* ------------------------------------------------------------ diagnostics */}
                <TabPanel px={0}>
                  {busy === "diag" && <Spinner size="sm" />}
                  {diag && (
                    <VStack align="stretch" spacing={2} fontSize="xs">
                      {diag.problems.length === 0 ? (
                        <Alert status="success" borderRadius="md" fontSize="xs">
                          <AlertIcon />
                          {H("allGood", "No problems found.")}
                        </Alert>
                      ) : (
                        diag.problems.map((p: string) => (
                          <Alert key={p} status="warning" borderRadius="md" fontSize="xs">
                            <AlertIcon />
                            {p}
                          </Alert>
                        ))
                      )}
                      {diag.instances.map((i: Json) => (
                        <Box key={i.port} borderWidth="1px" borderRadius="md" p={2} _dark={{ borderColor: "gray.600" }}>
                          <Text fontWeight="semibold">UDP {i.port}</Text>
                          <Text opacity={0.8}>
                            {i.listening.udp_bound_by_hysteria ? "✓ " + H("listens", "Hysteria is listening") : "✗ " + H("notListening", "Not listening")},{" "}
                            {i.port_usage.udp.conflict ? "✗ " + H("portTaken", "Port is used by another program") : "✓ " + H("portOk", "No port conflict")}
                          </Text>
                          <Text opacity={0.7}>{i.firewall.verdict}</Text>
                        </Box>
                      ))}
                      <Text opacity={0.6}>{diag.reachability.inbound_udp}</Text>
                      <Button size="xs" alignSelf="flex-start" onClick={() => run("diag", async () => setDiag(await fetch("/hysteria2/diagnostics")))}>
                        {H("again", "Run again")}
                      </Button>
                    </VStack>
                  )}
                </TabPanel>
              </TabPanels>
            </Tabs>
          )}
        </ModalBody>
        <ModalFooter pt={0}>
          <Button size="sm" variant="outline" onClick={close}>
            {H("close", "Close")}
          </Button>
        </ModalFooter>
      </ModalContent>
    </Modal>
  );
};
