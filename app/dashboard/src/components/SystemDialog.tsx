import {
  Alert,
  AlertDescription,
  AlertIcon,
  Badge,
  Box,
  Button,
  Code,
  Divider,
  FormControl,
  FormHelperText,
  FormLabel,
  Grid,
  HStack,
  Input,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalHeader,
  ModalOverlay,
  Progress,
  Select,
  SimpleGrid,
  Skeleton,
  Spinner,
  Switch,
  Tab,
  TabList,
  TabPanel,
  TabPanels,
  Tabs,
  Text,
  useColorModeValue,
  useToast,
  VStack,
} from "@chakra-ui/react";
import { useDashboard } from "contexts/DashboardContext";
import { FC, ReactNode, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { AutomationTab } from "./google/AutomationTab";
import { useMutation, useQuery, useQueryClient } from "react-query";
import { fetch } from "service/http";
import { errorMessage } from "utils/errors";
import { generateSuccessMessage } from "utils/toastHandler";

const errText = errorMessage;

const useS = () => {
  const { t } = useTranslation();
  return (k: string, o?: Record<string, any> | string) =>
    String(t(`system.${k}`, (typeof o === "string" ? { defaultValue: o } : o || {}) as any));
};

const Card: FC<{ children: ReactNode; accent?: string; testId?: string }> = ({
  children,
  accent,
  testId,
}) => {
  const bg = useColorModeValue("white", "whiteAlpha.50");
  const border = useColorModeValue("gray.200", "whiteAlpha.200");
  return (
    <Box
      data-testid={testId}
      bg={bg}
      borderWidth="1px"
      borderColor={accent || border}
      borderRadius="xl"
      p={4}
      boxShadow="sm"
    >
      {children}
    </Box>
  );
};

const Metric: FC<{ label: string; value: ReactNode; hint?: string }> = ({
  label,
  value,
  hint,
}) => (
  <Box>
    <Text fontSize="xs" textTransform="uppercase" letterSpacing="wide" opacity={0.6}>
      {label}
    </Text>
    <Text fontSize="lg" fontWeight="semibold" lineHeight="short">
      {value}
    </Text>
    {hint && (
      <Text fontSize="xs" opacity={0.6}>
        {hint}
      </Text>
    )}
  </Box>
);

const fmtBytes = (n?: number | string | null) => {
  const v = Number(n);
  if (!Number.isFinite(v) || v <= 0) return "—";
  if (v >= 1073741824) return `${(v / 1073741824).toFixed(1)} GB`;
  return `${Math.round(v / 1048576)} MB`;
};

const LoadFailed: FC<{ error: any; retry: () => void }> = ({ error, retry }) => {
  const S = useS();
  return (
    <Alert status="error" borderRadius="lg" fontSize="sm">
      <AlertIcon />
      <AlertDescription flex="1">{errText(error)}</AlertDescription>
      <Button size="xs" onClick={() => retry()}>{S("recheck")}</Button>
    </Alert>
  );
};

/* ============================================================ PERFORMANCE */
const MODES = ["auto", "low", "medium", "full"] as const;
const LEVEL: Record<string, number> = { auto: 0, low: 1, medium: 2, full: 3 };
const ModeGlyph: FC<{ mode: string }> = ({ mode }) => {
  if (mode === "auto")
    return (
      <Text fontSize="lg" lineHeight={1} aria-hidden>
        ✦
      </Text>
    );
  return (
    <HStack spacing="3px" align="end" h="18px" aria-hidden>
      {[1, 2, 3].map((i) => (
        <Box
          key={i}
          w="6px"
          h={`${6 + i * 4}px`}
          borderRadius="2px"
          bg={i <= LEVEL[mode] ? "primary.500" : "blackAlpha.300"}
          _dark={{ bg: i <= LEVEL[mode] ? "primary.300" : "whiteAlpha.300" }}
        />
      ))}
    </HStack>
  );
};

const PerformanceTab: FC = () => {
  const S = useS();
  const toast = useToast();
  const qc = useQueryClient();
  const q = useQuery<any>("system-tuning", () => fetch("/system/tuning"), {
    refetchInterval: 20000,
    refetchOnWindowFocus: false,
  });
  const setMode = useMutation(
    (mode: string) => fetch("/system/tuning", { method: "PUT", body: { mode } }),
    {
      onSuccess: (d) => {
        qc.setQueryData("system-tuning", d);
        generateSuccessMessage(S("modeSaved"), toast);
      },
      onError: (e: any) => {
        toast({ title: errText(e), status: "error", position: "top", isClosable: true });
      },
    }
  );
  const [host, setHost] = useState<any>(null);
  const hostApply = useMutation(
    (b: any) => fetch("/system/tuning/host", { method: "POST", body: b }),
    {
      onSuccess: () => {
        generateSuccessMessage(S("hostQueued"), toast);
        // the host helper applies within seconds: read the kernel back until it shows the change, then resync the switches
        [2500, 5000, 9000, 15000].forEach((ms) => setTimeout(() => q.refetch(), ms));
        setTimeout(() => setHost(null), 15500);
      },
      onError: (e: any) => {
        toast({ title: errText(e), status: "error", position: "top", isClosable: true });
      },
    }
  );
  const d = q.data;
  useEffect(() => {
    if (d && !host) {
      const a = d.host?.applied || {};
      const k = d.host?.kernel || {};
      setHost({
        profile: a.profile || "auto",
        udp: a.udp ?? Number(k.udp_rmem_max) >= 7500000,
        fastopen: a.fastopen ?? Number(k.tcp_fastopen) > 0,
        mtu_probing: a.mtu_probing ?? k.tcp_mtu_probing === "1",
        ipv6_off: a.ipv6_off ?? k.ipv6_disabled === "1",
        conntrack: a.conntrack ?? Number(k.conntrack_max) >= 131072,
        stability: a.stability ?? (k.tw_reuse === "1" && Number(k.keepalive_time) <= 300),
      });
    }
  }, [d]);
  if (!d && q.isError) return <LoadFailed error={q.error} retry={q.refetch} />;
  if (!d)
    return (
      <VStack align="stretch" spacing={3}>
        <Skeleton h="90px" borderRadius="xl" />
        <Skeleton h="160px" borderRadius="xl" />
      </VStack>
    );
  const kernel = d.host?.kernel || {};
  const helper = d.host?.helper_installed;
  const live = (ok: boolean) => (
    <Badge colorScheme={ok ? "green" : "gray"}>{ok ? S("on") : S("off")}</Badge>
  );
  const toggles: [string, string, string, boolean][] = host
    ? [
        ["udp", S("udp"), S("udpHelp"), Number(kernel.udp_rmem_max) >= 7500000],
        ["fastopen", S("fastopen"), S("fastopenHelp"), Number(kernel.tcp_fastopen) > 0],
        ["mtu_probing", S("mtu"), S("mtuHelp"), kernel.tcp_mtu_probing === "1"],
        ["ipv6_off", S("ipv6"), S("ipv6Help"), kernel.ipv6_disabled === "1"],
        [
          "conntrack",
          S("conntrack", "Connection tracking"),
          S("conntrackHelp", "Sizes the kernel connection table for many users and ages idle flows out sooner. A full table silently drops new connections: pings fail and sites hang."),
          Number(kernel.conntrack_max) >= 131072,
        ],
        [
          "stability",
          S("stability", "Stability"),
          S("stabilityHelp", "Faster socket reuse, dead-connection detection, SYN-flood protection, bigger network poll budget, low swappiness."),
          kernel.tw_reuse === "1" && Number(kernel.keepalive_time) <= 300,
        ],
      ]
    : [];
  return (
    <VStack align="stretch" spacing={5}>
      <Card>
        <SimpleGrid columns={{ base: 2, md: 4 }} spacing={4}>
          <Metric label={S("cpu")} value={d.resources.cpus} />
          <Metric label={S("ram")} value={fmtBytes(d.resources.mem_bytes)} />
          <Metric label={S("users")} value={d.users ?? "—"} />
          <Metric
            label={S("tier")}
            value={S(`tier.${d.profile.tier}`)}
            hint={S("effectiveHint", { mode: S(`mode.${d.effective}`) })}
          />
        </SimpleGrid>
      </Card>

      <Box>
        <Text fontWeight="semibold" mb={1}>
          {S("powerMode")}
        </Text>
        <Text fontSize="sm" opacity={0.7} mb={3}>
          {S("powerModeHelp")}
        </Text>
        <Grid templateColumns={{ base: "repeat(2, minmax(0, 1fr))", md: "repeat(4, minmax(0, 1fr))" }} gap={3}>
          {MODES.map((m) => {
            const active = d.mode === m;
            return (
              <Box
                as="button"
                key={m}
                type="button"
                textAlign="left"
                onClick={() => !active && setMode.mutate(m)}
                data-testid={`mode-${m}`}
                aria-pressed={active}
                borderWidth="2px"
                borderRadius="xl"
                p={3}
                borderColor={active ? "primary.400" : "transparent"}
                bg={active ? "primary.50" : "blackAlpha.50"}
                _dark={{ bg: active ? "whiteAlpha.200" : "whiteAlpha.100" }}
                transition="all .15s"
                _hover={{ borderColor: "primary.300" }}
                opacity={setMode.isLoading && !active ? 0.6 : 1}
              >
                <HStack justify="space-between">
                  <ModeGlyph mode={m} />
                  {active && <Badge colorScheme="primary">{S("active")}</Badge>}
                </HStack>
                <Text fontWeight="semibold" mt={1}>
                  {S(`mode.${m}`)}
                </Text>
                <Text fontSize="xs" opacity={0.7}>
                  {S(`mode.${m}.help`)}
                </Text>
              </Box>
            );
          })}
        </Grid>
        {d.mode === "auto" && d.adaptive && (
          <Alert status={d.adaptive.factor > 1 ? "warning" : "success"} borderRadius="lg" fontSize="sm" mt={3}>
            <AlertIcon />
            <AlertDescription>
              {d.adaptive.factor > 1
                ? S("adaptiveBusy", `Auto is easing the panel's polling ×${d.adaptive.factor} because: ${(d.adaptive.reasons || []).join(", ")}.`)
                : S("adaptiveIdle", "Auto: the machine has headroom, polling runs at the base speed.")}
              {" "}
              ({S("loadPerCpu", "load/CPU")} {d.adaptive.load_per_cpu}
              {d.adaptive.mem_available_pct != null ? `, ${d.adaptive.mem_available_pct}% ${S("live.ramFree", "RAM free")}` : ""})
            </AlertDescription>
          </Alert>
        )}
        <Box mt={3}>
        <Card>
          <SimpleGrid columns={{ base: 2, md: 4 }} spacing={3} mt={0}>
            <Metric label={S("sqliteCache")} value={`${Math.round(d.sqlite.cache_kib / 1024)} MB`} hint={S("perConnection")} />
            <Metric label={S("sqliteMmap")} value={fmtBytes(d.sqlite.mmap)} />
            <Metric
              label={S("pollUsage")}
              value={`${d.job_intervals?.JOB_RECORD_USER_USAGES_INTERVAL ?? "—"} s`}
            />
            <Metric
              label={S("pollReview")}
              value={`${d.job_intervals?.JOB_REVIEW_USERS_INTERVAL ?? "—"} s`}
            />
          </SimpleGrid>
          {d.pinned_by_operator.length > 0 && (
            <Text fontSize="xs" mt={3} opacity={0.7}>
              {S("pinned")}: <Code fontSize="xs">{d.pinned_by_operator.join(", ")}</Code>
            </Text>
          )}
          <Text fontSize="xs" mt={2} opacity={0.6}>
            {S("poolRestart")}
          </Text>
        </Card>
        </Box>
      </Box>

      <Divider />

      <Box>
        <HStack justify="space-between" mb={1} wrap="wrap">
          <Text fontWeight="semibold">{S("hostNetwork")}</Text>
          {!helper && <Badge colorScheme="orange">{S("helperMissing")}</Badge>}
        </HStack>
        <Text fontSize="sm" opacity={0.7} mb={3}>
          {S("hostNetworkHelp")}
        </Text>
        {!helper && (
          <Alert status="warning" borderRadius="lg" fontSize="sm" mb={3}>
            <AlertIcon />
            <AlertDescription>
              {S("helperMissingHelp")} <Code>marzban-update install-timer</Code>
            </AlertDescription>
          </Alert>
        )}
        {host && (
          <Card>
            <VStack align="stretch" spacing={4}>
              <FormControl>
                <FormLabel fontSize="sm" mb={1}>
                  {S("hostProfile")}
                </FormLabel>
                <Select
                  size="sm"
                  value={host.profile}
                  data-testid="host-profile"
                  onChange={(e) => setHost({ ...host, profile: e.target.value })}
                >
                  {MODES.map((m) => (
                    <option key={m} value={m}>
                      {S(`mode.${m}`)}
                    </option>
                  ))}
                </Select>
                <FormHelperText fontSize="xs">{S("hostProfileHelp")}</FormHelperText>
              </FormControl>
              {toggles.map(([key, label, help, liveOn]) => (
                <HStack key={key} justify="space-between" align="start" spacing={4}>
                  <Box>
                    <Text fontSize="sm" fontWeight="medium">
                      {label}
                    </Text>
                    <Text fontSize="xs" opacity={0.65}>
                      {help}
                    </Text>
                  </Box>
                  <VStack spacing={1} align="end" flexShrink={0}>
                    <Switch
                      isChecked={!!host[key]}
                      data-testid={`host-${key}`}
                      onChange={(e) => setHost({ ...host, [key]: e.target.checked })}
                    />
                    <HStack spacing={1}>
                      <Text fontSize="10px" opacity={0.6}>
                        {S("now")}
                      </Text>
                      {live(liveOn)}
                    </HStack>
                  </VStack>
                </HStack>
              ))}
              <HStack justify="space-between" wrap="wrap" spacing={3}>
                <Text fontSize="xs" opacity={0.6}>
                  {kernel.tcp_congestion ? `${kernel.tcp_congestion} / ${kernel.qdisc || "?"} · UDP ${fmtBytes(kernel.udp_rmem_max)}` : ""}
                </Text>
                <Button
                  size="sm"
                  colorScheme="primary"
                  isDisabled={!helper}
                  isLoading={hostApply.isLoading}
                  onClick={() => hostApply.mutate(host)}
                  data-testid="host-apply"
                >
                  {S("applyHost")}
                </Button>
              </HStack>
              {d.host?.applied?.drift?.length > 0 && (
                <Alert status="warning" borderRadius="lg" fontSize="xs">
                  <AlertIcon />
                  <AlertDescription>
                    {S("drift", "The kernel did not take every value (container/VPS limits?):")} {d.host.applied.drift.join("; ")}
                  </AlertDescription>
                </Alert>
              )}
              {d.host?.applied?.applied_at && (
                <Text fontSize="xs" opacity={0.6}>
                  {S("lastApplied")}: {String(d.host.applied.applied_at).replace("T", " ").slice(0, 16)}
                  {d.host.applied.failed ? ` · ${S("notApplied", { n: d.host.applied.failed })}` : ""}
                </Text>
              )}
            </VStack>
          </Card>
        )}
      </Box>

      <Divider />
      <NetworkHealth />
    </VStack>
  );
};

/** Measures why pings are slow / connections freeze: CPU, steal, memory, connection table, retransmits, queue and UDP drops. */
const NetworkHealth: FC = () => {
  const S = useS();
  const toast = useToast();
  const [data, setData] = useState<any>(null);
  const run = useMutation(() => fetch("/system/network-health"), {
    onSuccess: (r) => setData(r),
    onError: (e: any) => {
      toast({ title: errText(e), status: "error", position: "top", isClosable: true });
    },
  });
  const color: Record<string, string> = { ok: "green", warn: "orange", fail: "red" };
  return (
    <Box>
      <HStack justify="space-between" mb={1} wrap="wrap">
        <Text fontWeight="semibold">{S("netHealth", "Network health")}</Text>
        <Button size="sm" isLoading={run.isLoading} onClick={() => run.mutate()}>
          {S("measure", "Measure now")}
        </Button>
      </HStack>
      <Text fontSize="sm" opacity={0.7} mb={3}>
        {S("netHealthHelp", "Bad or missing pings, freezes under load: this shows which resource is the bottleneck right now.")}
      </Text>
      {data && (
        <Card>
          <VStack align="stretch" spacing={2}>
            {data.checks.map((c: any) => (
              <Box key={c.key}>
                <HStack>
                  <Badge colorScheme={color[c.status]}>{c.status}</Badge>
                  <Text fontSize="sm">{c.detail}</Text>
                </HStack>
                {c.fix && (
                  <Text fontSize="xs" opacity={0.75} mt={1}>
                    {c.fix}
                  </Text>
                )}
              </Box>
            ))}
          </VStack>
        </Card>
      )}
    </Box>
  );
};

/* ============================================================ UPDATES */
const STEPS = ["backup", "download", "build", "rehearse", "swap", "cleanup"];

const UpdatesTab: FC = () => {
  const S = useS();
  const toast = useToast();
  const qc = useQueryClient();
  const [startVersion, setStartVersion] = useState<string | null>(null);
  const q = useQuery<any>("system-update", () => fetch("/system/update"), {
    refetchOnWindowFocus: false,
    retry: false,
    refetchInterval: (data: any) =>
      data?.status === "updating" || data?.pending_request ? 2000 : 30000,
  });
  const log = useQuery<any>("system-update-log", () => fetch("/system/update/log", { query: { lines: 60 } }), {
    refetchInterval: q.data?.status === "updating" ? 2500 : false,
    enabled: !!q.data?.helper_installed,
    refetchOnWindowFocus: false,
  });
  const d = q.data;
  const [repo, setRepo] = useState("");
  const [channel, setChannel] = useState("release");
  const [branch, setBranch] = useState("main");
  const [auto, setAuto] = useState(true);
  const [loaded, setLoaded] = useState(false);
  useEffect(() => {
    if (d && !loaded) {
      setRepo(d.repo || "");
      setChannel(d.channel || "release");
      setBranch(d.branch || "main");
      setAuto(d.auto ?? true);
      setLoaded(true);
    }
    if (d && startVersion === null && d.running_version) setStartVersion(d.running_version);
  }, [d]);
  const act = (path: string, method = "POST", body?: any) =>
    fetch(path, { method, body });
  const run = useMutation(
    ({ path, method, body }: any) => act(path, method, body),
    {
      onSuccess: () => {
        qc.invalidateQueries("system-update");
        generateSuccessMessage(S("queued"), toast);
      },
      onError: (e: any) => {
        toast({ title: errText(e), status: "error", position: "top", isClosable: true });
      },
    }
  );
  if (!d)
    return q.isError ? <LoadFailed error={q.error} retry={q.refetch} /> : <Skeleton h="200px" borderRadius="xl" />;
  const updating = d.status === "updating";
  const stepIdx = Math.max(0, STEPS.indexOf(d.step));
  const connected = !!d.configured;
  const reloadNeeded =
    startVersion && d.running_version && startVersion !== d.running_version;
  const resultColor =
    d.last_result === "ok" ? "green" : d.last_result === "rolled_back" || d.last_result === "aborted" ? "orange" : "red";
  return (
    <VStack align="stretch" spacing={4}>
      {!d.helper_installed && (
        <Alert status="warning" borderRadius="lg" fontSize="sm" alignItems="start">
          <AlertIcon mt={1} />
          <AlertDescription>
            {S("helperMissingHelp")} <Code>marzban-update install-timer</Code>
          </AlertDescription>
        </Alert>
      )}
      {reloadNeeded && (
        <Alert status="success" borderRadius="lg">
          <AlertIcon />
          <AlertDescription flex="1">{S("reloadHint")}</AlertDescription>
          <Button size="sm" onClick={() => window.location.reload()}>
            {S("reload")}
          </Button>
        </Alert>
      )}

      <Card
        accent={d.update_available ? "primary.300" : undefined}
        testId="update-status"
      >
        <SimpleGrid columns={{ base: 2, md: 3 }} spacing={4}>
          <Metric label={S("installedVersion")} value={d.current || d.running_version || "—"} />
          <Metric label={S("latestVersion")} value={d.latest || "—"} />
          <Metric
            label={S("lastCheck")}
            value={d.checked_at ? String(d.checked_at).replace("T", " ").slice(0, 16) : "—"}
          />
        </SimpleGrid>
        <HStack mt={4} spacing={3} wrap="wrap">
          {connected ? (
            d.update_available ? (
              <Badge colorScheme="primary" fontSize="sm" px={2} py={1} borderRadius="md">
                {S("updateAvailable")}
              </Badge>
            ) : d.check_error ? (
              <Badge colorScheme="red" fontSize="sm" px={2} py={1} borderRadius="md">
                {S("unreachable")}
              </Badge>
            ) : (
              <Badge colorScheme="green" fontSize="sm" px={2} py={1} borderRadius="md">
                {S("noUpdate")}
              </Badge>
            )
          ) : (
            <Badge fontSize="sm" px={2} py={1} borderRadius="md">
              {S("notConnected")}
            </Badge>
          )}
          {d.check_error && (
            <Text fontSize="xs" opacity={0.7} noOfLines={2}>
              {d.check_error}
            </Text>
          )}
        </HStack>
        <HStack mt={4} spacing={2} wrap="wrap">
          <Button
            size="sm"
            variant="outline"
            isDisabled={!connected || !d.helper_installed || updating}
            isLoading={run.isLoading}
            onClick={() => run.mutate({ path: "/system/update/check" })}
            data-testid="update-check"
          >
            {S("checkNow")}
          </Button>
          <Button
            size="sm"
            colorScheme="primary"
            isDisabled={!d.update_available || !d.helper_installed || updating}
            onClick={() => {
              if (window.confirm(S("applyConfirm", { version: d.latest })))
                run.mutate({ path: "/system/update/apply" });
            }}
            data-testid="update-apply"
          >
            {S("updateNow")}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            isDisabled={!d.helper_installed || updating}
            onClick={() => {
              if (window.confirm(S("rollbackConfirm")))
                run.mutate({ path: "/system/update/rollback" });
            }}
          >
            {S("rollback")}
          </Button>
        </HStack>
        {updating && (
          <Box mt={4} data-testid="update-progress">
            <HStack justify="space-between" mb={1}>
              <Text fontSize="sm" fontWeight="medium">
                {S(`step.${d.step || "backup"}`)}
              </Text>
              <Spinner size="sm" />
            </HStack>
            <Progress
              value={((stepIdx + 0.5) / STEPS.length) * 100}
              size="sm"
              borderRadius="full"
              colorScheme="primary"
              hasStripe
              isAnimated
            />
            <Text fontSize="xs" mt={2} opacity={0.7}>
              {S("keepsRunning")}
            </Text>
          </Box>
        )}
        {d.last_result && !updating && (
          <HStack mt={3} spacing={2}>
            <Badge colorScheme={resultColor}>{S(`result.${d.last_result}`)}</Badge>
            {d.last_applied_at && d.last_result === "ok" && (
              <Text fontSize="xs" opacity={0.7}>
                {String(d.last_applied_at).replace("T", " ").slice(0, 16)}
              </Text>
            )}
            {d.last_error && (
              <Text fontSize="xs" opacity={0.7} noOfLines={2}>
                {d.last_error}
              </Text>
            )}
          </HStack>
        )}
      </Card>

      <Card>
        <Text fontWeight="semibold" mb={1}>
          {S("repoTitle")}
        </Text>
        <Text fontSize="sm" opacity={0.7} mb={3}>
          {S("repoHelp")}
        </Text>
        <VStack align="stretch" spacing={3}>
          <FormControl>
            <FormLabel fontSize="sm" mb={1}>
              {S("repo")}
            </FormLabel>
            <Input
              size="sm"
              value={repo}
              placeholder="kullanici/depo  veya  https://github.com/kullanici/depo"
              data-testid="update-repo"
              onChange={(e) => setRepo(e.target.value)}
              autoCapitalize="off"
              autoCorrect="off"
              spellCheck={false}
            />
          </FormControl>
          <SimpleGrid columns={{ base: 1, md: 2 }} spacing={3}>
            <FormControl>
              <FormLabel fontSize="sm" mb={1}>
                {S("channel")}
              </FormLabel>
              <Select size="sm" value={channel} onChange={(e) => setChannel(e.target.value)}>
                <option value="release">{S("channel.release")}</option>
                <option value="branch">{S("channel.branch")}</option>
              </Select>
            </FormControl>
            {channel === "branch" && (
              <FormControl>
                <FormLabel fontSize="sm" mb={1}>
                  {S("branch")}
                </FormLabel>
                <Input size="sm" value={branch} onChange={(e) => setBranch(e.target.value)} />
              </FormControl>
            )}
          </SimpleGrid>
          <HStack justify="space-between">
            <Box>
              <Text fontSize="sm" fontWeight="medium">
                {S("autoUpdate")}
              </Text>
              <Text fontSize="xs" opacity={0.65}>
                {S("autoUpdateHelp")}
              </Text>
            </Box>
            <Switch isChecked={auto} onChange={(e) => setAuto(e.target.checked)} />
          </HStack>
          <HStack justify="flex-end">
            <Button
              size="sm"
              colorScheme="primary"
              isDisabled={!d.helper_installed}
              isLoading={run.isLoading}
              onClick={() =>
                run.mutate({
                  path: "/system/update/repo",
                  method: "PUT",
                  body: { repo: repo.trim(), channel, branch: branch.trim() || "main", auto },
                })
              }
              data-testid="update-save-repo"
            >
              {repo.trim() ? S("connect") : S("disconnect")}
            </Button>
          </HStack>
        </VStack>
      </Card>

      <Card>
        <Text fontWeight="semibold" mb={2}>
          {S("guarantees")}
        </Text>
        <VStack align="stretch" spacing={1} fontSize="sm" opacity={0.85}>
          {["g1", "g2", "g3", "g4"].map((k) => (
            <Text key={k}>• {S(k)}</Text>
          ))}
        </VStack>
      </Card>

      {log.data?.lines?.length > 0 && (
        <Box>
          <Text fontSize="sm" fontWeight="semibold" mb={1}>
            {S("log")}
          </Text>
          <Code
            display="block"
            whiteSpace="pre-wrap"
            fontSize="11px"
            p={3}
            borderRadius="lg"
            maxH="200px"
            overflowY="auto"
            wordBreak="break-all"
          >
            {log.data.lines.join("\n")}
          </Code>
        </Box>
      )}
    </VStack>
  );
};

/* ============================================================ HEALTH */
const HealthTab: FC = () => {
  const S = useS();
  const q = useQuery<any>("system-doctor", () => fetch("/system/doctor"), {
    refetchOnWindowFocus: false,
    refetchInterval: 60000,
  });
  const color: Record<string, string> = { ok: "green", warn: "orange", fail: "red", info: "blue" };
  if (!q.data) return q.isError ? <LoadFailed error={q.error} retry={q.refetch} /> : <Skeleton h="240px" borderRadius="xl" />;
  return (
    <VStack align="stretch" spacing={3}>
      <HStack justify="space-between">
        <HStack>
          <Badge colorScheme={color[q.data.status]} fontSize="sm" px={2} py={1} borderRadius="md" data-testid="doctor-status">
            {S(`health.${q.data.status}`)}
          </Badge>
        </HStack>
        <Button size="xs" variant="outline" isLoading={q.isFetching} onClick={() => q.refetch()}>
          {S("recheck")}
        </Button>
      </HStack>
      {q.data.checks.map((c: any, i: number) => (
        <Card key={`${c.name}-${i}`}>
          <HStack align="start" spacing={3}>
            <Box mt="6px" w="10px" h="10px" borderRadius="full" flexShrink={0} bg={`${color[c.status]}.400`} />
            <Box minW={0}>
              <Text fontSize="sm" fontWeight="medium">
                {c.name}
              </Text>
              <Text fontSize="xs" opacity={0.75} wordBreak="break-word">
                {c.detail}
              </Text>
              {c.fix && (
                <Text fontSize="xs" mt={1} color="orange.500">
                  → {c.fix}
                </Text>
              )}
            </Box>
          </HStack>
        </Card>
      ))}
    </VStack>
  );
};

/* ============================================================ LIVE */
const LEVEL_COLOR: Record<string, string> = { ok: "green", warn: "orange", bad: "red" };
const FINDING: Record<string, string> = {
  all_good: "Everything is within normal limits.",
  api_slow: "Panel API answers slowly: 95% of requests take under {{value}} ms.",
  sub_slow: "Subscriptions answer slowly: 95% take under {{value}} ms.",
  errors_5xx: "{{value}} server errors in the last 5 minutes (see logs).",
  db_down: "The database does not answer ({{value}}).",
  db_slow: "Database round trip is {{value}} ms.",
  wal_big: "The database journal is large; a restart or a backup compacts it.",
  jobs_late: "{{value}} background job(s) are running late.",
  jobs_failing: "Background jobs keep failing: {{value}}",
  disk_low: "Only {{value}}% of the disk is free.",
  load_high: "The server is overloaded (load {{value}}).",
  ram_full: "{{value}}% of the server's RAM is in use.",
  xray_down: "Xray is not running: VMess, VLESS, Trojan and Shadowsocks users cannot connect.",
  hysteria_down: "Hysteria 2 is switched on but not running.",
  mem_growth: "Panel memory grew {{value}}% in two hours.",
};
const fmtUptime = (s: number) => (s >= 86400 ? `${Math.floor(s / 86400)}d ${Math.floor((s % 86400) / 3600)}h` : s >= 3600 ? `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m` : `${Math.floor(s / 60)}m`);

/** One measured value over the last three hours, drawn as a plain line (0..max). */
const Trend: FC<{ label: string; value: string; points: number[]; max?: number }> = ({ label, value, points, max }) => {
  const top = max || Math.max(1, ...points);
  const line = points.map((v, i) => `${(100 * i) / Math.max(1, points.length - 1)},${30 - (28 * Math.min(v, top)) / top}`).join(" ");
  return (
    <Box>
      <HStack justify="space-between" align="baseline">
        <Text fontSize="sm" opacity={0.75}>{label}</Text>
        <Text fontSize="sm" fontWeight="semibold">{value}</Text>
      </HStack>
      <Box color="primary.400" h="34px" mt={1} borderBottomWidth="1px">
        {points.length > 1 && (
          <svg viewBox="0 0 100 32" preserveAspectRatio="none" width="100%" height="100%" aria-hidden>
            <polyline points={line} fill="none" stroke="currentColor" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
          </svg>
        )}
      </Box>
    </Box>
  );
};
const fmtRate = (n?: number) => {
  const v = Math.max(0, n || 0) * 8;
  return v >= 1e6 ? `${(v / 1e6).toFixed(1)} Mbit/s` : `${Math.round(v / 1e3)} kbit/s`;
};

const MachineCard: FC<{ d: any }> = ({ d }) => {
  const S = useS();
  const m = d.machine;
  if (!m) return null;
  const h: any[] = d.history || [];
  return (
    <Card testId="system-machine">
      <HStack justify="space-between" mb={3} wrap="wrap">
        <Text fontSize="sm" fontWeight="semibold">{S("machine", "Server load")}</Text>
        <Text fontSize="xs" opacity={0.65}>
          {S("last3h", "last 3 hours")}{m.load ? `, ${S("loadAvg", "load")} ${m.load.join(" / ")}` : ""}
        </Text>
      </HStack>
      <SimpleGrid columns={{ base: 1, sm: 2 }} spacingX={6} spacingY={4}>
        <Trend label={S("cpuUse", "Processor")} value={`${m.cpu_percent}%`} points={h.map((x) => x.cpu)} max={100} />
        <Trend label={S("ramUse", "Memory")} value={`${m.mem_percent}% (${fmtBytes(m.mem_available)} ${S("free", "free")})`} points={h.map((x) => x.mem)} max={100} />
        <Trend label={S("netIn", "Incoming traffic")} value={fmtRate(m.net_in)} points={h.map((x) => x.in)} />
        <Trend label={S("netOut", "Outgoing traffic")} value={fmtRate(m.net_out)} points={h.map((x) => x.out)} />
      </SimpleGrid>
    </Card>
  );
};

const UpkeepCard: FC<{ d: any }> = ({ d }) => {
  const S = useS();
  const toast = useToast();
  const qc = useQueryClient();
  const run = useMutation(({ path }: { path: string; text: (r: any) => string }) => fetch(path, { method: "POST" }), {
    onSuccess: (r: any, v) => {
      generateSuccessMessage(v.text(r), toast);
      qc.invalidateQueries("system-live");
    },
    onError: (e: any) => {
      toast({ title: errText(e), status: "error", position: "top", isClosable: true });
    },
  });
  const sqlite = d.database.kind === "sqlite";
  const last = (d.backups || [])[0];
  const items: [string, string, string, string, (r: any) => string, string?][] = [
    ...(sqlite
      ? ([
          ["backup", "/system/actions/backup-db", S("doBackup", "Back up the database"),
            last ? S("lastBackup", { defaultValue: "Last one: {{name}} ({{size}}). The newest 5 are kept.", name: last.name, size: fmtBytes(last.size) })
                 : S("noBackup", "No copy yet. It is stored on this server, next to the database."),
            (r: any) => S("backupDone", { defaultValue: "Backup saved: {{name}}", name: r.name })],
          ["compact", "/system/actions/compact-db", S("doCompact", "Compact the database"),
            S("compactHelp", "Returns unused space to the disk. Saving is paused for a few seconds."),
            (r: any) => S("compactDone", { defaultValue: "{{a}} → {{b}}", a: fmtBytes(r.before), b: fmtBytes(r.after) }), S("compactAsk", "Compact the database now? Saving is paused for a few seconds.")],
        ] as any)
      : []),
    ["memory", "/system/actions/free-memory", S("doMemory", "Free unused memory"), S("memoryHelp", "Returns memory the panel no longer needs to the server."),
      (r: any) => S("memoryDone", { defaultValue: "Panel now uses {{v}}", v: fmtBytes(r.rss) })],
    ["xray", "/core/restart", S("doXray", "Restart Xray"), S("xrayHelp", "Connected users drop for a moment and reconnect."),
      () => S("restarted", "Restarted"), S("xrayAsk", "Restart Xray now? Connected users drop for a moment.")],
    ...(d.cores.hysteria2_enabled
      ? ([["hysteria", "/hysteria2/restart", S("doHysteria", "Restart Hysteria 2"), S("xrayHelp", "Connected users drop for a moment and reconnect."),
          () => S("restarted", "Restarted"), S("hysteriaAsk", "Restart Hysteria 2 now? Connected users drop for a moment.")]] as any)
      : []),
  ];
  return (
    <Card testId="system-upkeep">
      <Text fontSize="sm" fontWeight="semibold" mb={1}>{S("upkeep", "Maintenance")}</Text>
      {items.map(([key, path, label, help, text, ask]) => (
        <HStack key={key} justify="space-between" py={2} borderBottomWidth="1px" _last={{ borderBottomWidth: 0 }} spacing={4}>
          <Box minW={0}>
            <Text fontSize="sm">{label}</Text>
            <Text fontSize="xs" opacity={0.7}>{help}</Text>
          </Box>
          <Button size="sm" variant="outline" flexShrink={0} isDisabled={run.isLoading} isLoading={run.isLoading && run.variables?.path === path}
            data-testid={`upkeep-${key}`} onClick={() => (!ask || window.confirm(ask)) && run.mutate({ path, text })}>
            {S("run", "Run")}
          </Button>
        </HStack>
      ))}
    </Card>
  );
};

const LiveTab: FC = () => {
  const S = useS();
  const q = useQuery<any>("system-live", () => fetch("/system/health"), {
    refetchOnWindowFocus: false,
    refetchInterval: 5000,
  });
  if (q.isLoading && !q.data) return <Skeleton h="260px" borderRadius="xl" />;
  if (!q.data) return <Text fontSize="sm" color="orange.400">{S("live.unavailable", "Live data is not available right now; retrying…")}</Text>;
  const d = q.data;
  const worst = d.findings.some((f: any) => f.level === "bad") ? "bad" : d.findings.some((f: any) => f.level === "warn") ? "warn" : "ok";
  const ms = (v: number, n: number) => (n ? `${v} ms` : "—");
  return (
    <VStack align="stretch" spacing={3} data-testid="system-live">
      <Card accent={`${LEVEL_COLOR[worst]}.300`}>
        <HStack justify="space-between" align="start" wrap="wrap" spacing={4}>
          <Box>
            <Text fontSize="xs" textTransform="uppercase" opacity={0.6}>{S("live.online", "Online now")}</Text>
            <Text fontSize="4xl" fontWeight="bold" lineHeight="1" data-testid="live-online">{d.online.online_now}</Text>
            <Text fontSize="xs" opacity={0.6}>
              {S("live.onlineHint", { defaultValue: "users with traffic in the last {{s}} s", s: d.online.online_window_seconds })}
              {d.online.online_now_hysteria2 ? ` · Hysteria 2: ${d.online.online_now_hysteria2}` : ""}
            </Text>
          </Box>
          <VStack align="stretch" spacing={1} flex="1" minW="220px">
            {d.findings.map((f: any, i: number) => (
              <HStack key={i} align="start">
                <Box mt="6px" w="8px" h="8px" borderRadius="full" flexShrink={0} bg={`${LEVEL_COLOR[f.level]}.400`} />
                <Text fontSize="sm">{S(`live.f.${f.key}`, { defaultValue: FINDING[f.key] || f.key, value: f.value })}</Text>
              </HStack>
            ))}
          </VStack>
        </HStack>
      </Card>
      <SimpleGrid columns={{ base: 2, md: 4 }} spacing={3}>
        <Card><Metric label={S("live.api", "Panel API (p50 / p95)")} value={`${ms(d.requests.api.p50_ms, d.requests.api.count)} / ${ms(d.requests.api.p95_ms, d.requests.api.count)}`} hint={`${d.requests.api.count} ${S("live.req5", "requests / 5 min")}`} /></Card>
        <Card><Metric label={S("live.sub", "Subscriptions (p50 / p95)")} value={`${ms(d.requests.subscription.p50_ms, d.requests.subscription.count)} / ${ms(d.requests.subscription.p95_ms, d.requests.subscription.count)}`} hint={`${d.requests.subscription.count} ${S("live.req5", "requests / 5 min")}`} /></Card>
        <Card><Metric label={S("live.db", "Database")} value={d.database.ping_ms == null ? "✗" : `${d.database.ping_ms} ms`} hint={`${d.database.kind} · ${fmtBytes(d.database.size)}`} /></Card>
        <Card><Metric label={S("live.mem", "Panel memory")} value={fmtBytes(d.process.rss)} hint={`${d.process.threads} ${S("live.threads", "threads")}, ${fmtUptime(d.process.uptime_s)}`} /></Card>
      </SimpleGrid>
      <MachineCard d={d} />
      <Card>
        <Text fontSize="sm" fontWeight="semibold" mb={2}>{S("live.cores", "Cores")}</Text>
        <HStack spacing={4} wrap="wrap" fontSize="sm">
          <Badge colorScheme={d.cores.xray_started ? "green" : "red"}>Xray {d.cores.xray_started ? "✓" : "✗"}</Badge>
          {d.cores.nodes.total > 0 && <Badge colorScheme={d.cores.nodes.connected === d.cores.nodes.total ? "green" : "orange"}>Nodes {d.cores.nodes.connected}/{d.cores.nodes.total}</Badge>}
          {d.cores.hysteria2_instances !== undefined && <Badge colorScheme={d.cores.hysteria2_instances > 0 ? "green" : "gray"}>Hysteria 2 ×{d.cores.hysteria2_instances}</Badge>}
          {d.disk?.total ? <Badge colorScheme="blue">{S("live.diskFree", "Disk")}: {fmtBytes(d.disk.free)}</Badge> : null}
          {d.watchdog.db_resets > 0 && <Badge colorScheme="orange">DB pool resets: {d.watchdog.db_resets}</Badge>}
        </HStack>
      </Card>
      <UpkeepCard d={d} />
      {d.requests.slowest.length > 0 && (
        <Card>
          <Text fontSize="sm" fontWeight="semibold" mb={2}>{S("live.slowest", "Slowest API calls")}</Text>
          {d.requests.slowest.map((r: any) => (
            <HStack key={r.path} justify="space-between" fontSize="xs" fontFamily="mono"><Text>{r.path}</Text><Text>{r.p95_ms} ms · ×{r.count}</Text></HStack>
          ))}
        </Card>
      )}
      <Card>
        <Text fontSize="sm" fontWeight="semibold" mb={2}>{S("live.jobs", "Background jobs (slowest first)")}</Text>
        {d.scheduler.jobs.map((j: any) => (
          <HStack key={j.id} justify="space-between" fontSize="xs" fontFamily="mono" color={j.errors ? "orange.400" : undefined}>
            <Text noOfLines={1}>{j.id}</Text>
            <Text flexShrink={0}>{S("live.jobMax", "longest")} {j.max_s ?? "—"} s, {j.runs ?? 0}×{j.errors ? `, ${S("live.jobErrors", "errors")}: ${j.errors}` : ""}</Text>
          </HStack>
        ))}
      </Card>
    </VStack>
  );
};

/* ============================================================ DIALOG */
export const SystemDialog: FC = () => {
  const S = useS();
  const { isEditingSystem, onEditingSystem } = useDashboard();
  return (
    <Modal
      isOpen={isEditingSystem}
      onClose={() => onEditingSystem(false)}
      size={{ base: "full", md: "3xl" }}
      scrollBehavior="inside"
    >
      <ModalOverlay bg="blackAlpha.300" backdropFilter="blur(10px)" />
      <ModalContent
        mx={{ base: 0, md: 3 }}
        my={{ base: 0, md: "auto" }}
        borderRadius={{ base: 0, md: "2xl" }}
        maxH={{ base: "100dvh", md: "92vh" }}
        h={{ base: "100dvh", md: "auto" }}
        data-testid="system-dialog"
      >
        <ModalHeader pb={1}>
          <Text>{S("title")}</Text>
          <Text fontSize="sm" fontWeight="normal" opacity={0.7}>
            {S("subtitle")}
          </Text>
        </ModalHeader>
        <ModalCloseButton mt={3} />
        <ModalBody px={{ base: 3, md: 6 }} pb={5}>
          <Tabs isLazy variant="soft-rounded" size="sm" colorScheme="primary">
            <TabList overflowX="auto" overflowY="hidden" pb={2} gap={1}>
              <Tab whiteSpace="nowrap">{S("tab.live", "Live")}</Tab>
              <Tab whiteSpace="nowrap">{S("tab.performance")}</Tab>
              <Tab whiteSpace="nowrap">{S("tab.updates")}</Tab>
              <Tab whiteSpace="nowrap">{S("tab.health")}</Tab>
              <Tab whiteSpace="nowrap">{S("tab.automation", "Automation")}</Tab>
            </TabList>
            <TabPanels>
              <TabPanel px={0}>
                <LiveTab />
              </TabPanel>
              <TabPanel px={0}>
                <PerformanceTab />
              </TabPanel>
              <TabPanel px={0}>
                <UpdatesTab />
              </TabPanel>
              <TabPanel px={0}>
                <HealthTab />
              </TabPanel>
              <TabPanel px={0}>
                <AutomationTab />
              </TabPanel>
            </TabPanels>
          </Tabs>
        </ModalBody>
      </ModalContent>
    </Modal>
  );
};
