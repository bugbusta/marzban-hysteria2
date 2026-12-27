import {
  Alert,
  AlertDescription,
  AlertIcon,
  Badge,
  Box,
  Button,
  Checkbox,
  HStack,
  Input,
  Select,
  SimpleGrid,
  Spinner,
  Stat,
  StatLabel,
  StatNumber,
  Table,
  Tbody,
  Td,
  Text,
  Th,
  Thead,
  Tr,
  useToast,
  VStack,
} from "@chakra-ui/react";
import { useDashboard } from "contexts/DashboardContext";
import dayjs from "dayjs";
import relativeTime from "dayjs/plugin/relativeTime";
import utc from "dayjs/plugin/utc";
import { FC, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useQuery, useQueryClient } from "react-query";
import { fetch } from "service/http";
import { generateSuccessMessage } from "utils/toastHandler";

dayjs.extend(utc);
dayjs.extend(relativeTime);

const PAGE = 50;
const FILTERS = ["all", "with_devices", "no_devices", "multi", "over", "at_limit", "unlimited", "custom"];
const SORTS = ["devices", "username", "limit", "seen"];

const errText = (e: any): string => {
  const d = e?.response?._data?.detail;
  if (typeof d === "string") return d;
  if (d && typeof d === "object") return Object.values(d).join("; ");
  return e?.message || "Request failed";
};

/** "5 / 6" pill. Red = over the limit, orange = exactly at it, green = room left, grey = no devices yet. */
export const CountPill: FC<{ n: number; limit: number }> = ({ n, limit }) => {
  const scheme = limit > 0 && n > limit ? "red" : limit > 0 && n === limit ? "orange" : n === 0 ? "gray" : "green";
  return (
    <Badge colorScheme={scheme} fontSize="sm" px={2} py={0.5} borderRadius="full" data-testid="dl-pill">
      {n} / {limit > 0 ? limit : "∞"}
    </Badge>
  );
};

export const DeviceUsersTab: FC = () => {
  const { t } = useTranslation();
  const D = (k: string, o?: Record<string, any>) => String(t(`deviceLimit.${k}`, (o || {}) as any));
  const toast = useToast();
  const qc = useQueryClient();
  const { refetchUsers } = useDashboard();

  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("all");
  const [sort, setSort] = useState("devices");
  const [offset, setOffset] = useState(0);
  const [sel, setSel] = useState<string[]>([]);
  const [allMatching, setAllMatching] = useState(false);

  const [mode, setMode] = useState("set");
  const [limitInput, setLimitInput] = useState("");
  const [overAction, setOverAction] = useState("disable_user");
  const [preview, setPreview] = useState<any>(null);
  const [busy, setBusy] = useState<string | null>(null);

  useEffect(() => {
    const h = setTimeout(() => {
      setSearch(searchInput.trim());
      setOffset(0);
    }, 300);
    return () => clearTimeout(h);
  }, [searchInput]);

  const params = `search=${encodeURIComponent(search)}&filter=${filter}&sort=${sort}&desc=${sort === "username" ? "false" : "true"}&offset=${offset}&limit=${PAGE}`;
  const q = useQuery<any>(["dl-overview", params], () => fetch(`/device-limit/overview?${params}`), {
    keepPreviousData: true,
    refetchInterval: 30000,
    refetchOnWindowFocus: false,
    retry: false,
  });

  // any change of the view invalidates a stale preview and the "all matching" choice
  useEffect(() => {
    setPreview(null);
    setAllMatching(false);
  }, [search, filter, mode, limitInput, overAction]);

  const d = q.data;
  const items: any[] = d?.items || [];
  const total: number = d?.total || 0;
  const sm = d?.summary;
  const pageNames = items.map((x) => x.username);
  const pageAll = pageNames.length > 0 && pageNames.every((n) => sel.includes(n));
  const count = allMatching ? total : sel.length;
  const limitNum = limitInput.trim() === "" ? NaN : Number(limitInput);
  const limitOk = mode !== "set" || (Number.isInteger(limitNum) && limitNum >= 0 && limitNum <= 1000);

  const body = (dry: boolean) => ({
    action: mode === "enforce" ? "enforce" : "set_limit",
    device_limit: mode === "set" ? limitNum : null,
    over_limit_action: overAction,
    dry_run: dry,
    ...(allMatching
      ? { select_matching: true, search: search || null, filter }
      : { usernames: sel }),
  });

  const run = async (kind: "preview" | "apply" | "reset") => {
    if (kind === "apply" && !window.confirm(D("users.applyConfirm", { count, over: preview?.over_count ?? "?" }))) return;
    if (kind === "reset" && !window.confirm(D("bulkResetConfirm"))) return;
    setBusy(kind);
    try {
      const b: any =
        kind === "reset"
          ? { ...body(false), action: "reset_devices", over_limit_action: "none" }
          : body(kind === "preview");
      const r = await fetch("/device-limit/bulk", { method: "POST", body: b });
      if (kind === "preview") setPreview(r);
      else {
        setPreview(null);
        setSel([]);
        setAllMatching(false);
        generateSuccessMessage(
          kind === "reset"
            ? D("bulkResetDone", { users: r.updated, devices: r.devices_removed })
            : D("users.applied", { updated: r.updated, stopped: r.stopped ?? 0 }),
          toast
        );
        qc.invalidateQueries("dl-overview");
        qc.invalidateQueries("device-limit-stats");
        refetchUsers();
      }
    } catch (e: any) {
      toast({ title: errText(e), status: "error", position: "top", isClosable: true, duration: 5000 });
    } finally {
      setBusy(null);
    }
  };

  const cards = useMemo(
    () =>
      sm
        ? [
            ["users", sm.users],
            ["withDevices", sm.users_with_devices],
            ["devices", sm.devices],
            ["multi", sm.multi_device_users],
            ["over", sm.over_limit_users],
            ["joined", sm.joined_24h],
            ["left", sm.left_24h],
            ["refused", sm.refused_24h],
          ]
        : [],
    [sm]
  );

  if (q.isLoading)
    return (
      <HStack justify="center" py={10}>
        <Spinner />
      </HStack>
    );
  if (q.isError)
    return (
      <Alert status="error" borderRadius="md">
        <AlertIcon />
        <AlertDescription>{errText(q.error)}</AlertDescription>
      </Alert>
    );

  return (
    <VStack align="stretch" spacing={4} data-testid="dl-users-tab">
      {sm && !sm.enabled && (
        <Alert status="warning" borderRadius="md" fontSize="sm">
          <AlertIcon />
          <AlertDescription>{D("users.disabledNotice")}</AlertDescription>
        </Alert>
      )}
      {sm?.observing && (
        <Alert status="info" borderRadius="md" fontSize="sm" alignItems="start" data-testid="dl-observing">
          <AlertIcon mt={1} />
          <AlertDescription>
            <Text fontWeight="semibold">{D("users.observingTitle")}</Text>
            <Text>{D("users.observing")}</Text>
          </AlertDescription>
        </Alert>
      )}

      <SimpleGrid columns={{ base: 2, md: 4 }} spacing={2}>
        {cards.map(([k, v]) => (
          <Stat key={String(k)} borderWidth="1px" borderRadius="lg" p={3} data-testid={`dl-card-${k}`}>
            <StatLabel fontSize="xs" opacity={0.75}>
              {D(`users.s.${k}`)}
            </StatLabel>
            <StatNumber fontSize="2xl">{String(v)}</StatNumber>
          </Stat>
        ))}
      </SimpleGrid>
      {sm && (
        <Text fontSize="xs" opacity={0.7}>
          {D("users.countingBy", { mode: D(`mode.${sm.count_by}`) })}
        </Text>
      )}

      <HStack spacing={2} wrap="wrap" align="stretch">
        <Input
          size="sm"
          maxW={{ base: "100%", md: "240px" }}
          placeholder={D("users.search")}
          value={searchInput}
          onChange={(e) => setSearchInput(e.target.value)}
          data-testid="dl-search"
        />
        <Select size="sm" maxW="210px" value={filter} onChange={(e) => { setFilter(e.target.value); setOffset(0); }} data-testid="dl-filter">
          {FILTERS.map((f) => (
            <option key={f} value={f}>
              {D(`users.filter.${f}`)}
            </option>
          ))}
        </Select>
        <Select size="sm" maxW="170px" value={sort} onChange={(e) => { setSort(e.target.value); setOffset(0); }}>
          {SORTS.map((f) => (
            <option key={f} value={f}>
              {D(`users.sort.${f}`)}
            </option>
          ))}
        </Select>
      </HStack>

      <Box borderWidth="1px" borderRadius="lg" overflowX="auto">
        <Table size="sm">
          <Thead>
            <Tr>
              <Th w="1%">
                <Checkbox
                  isChecked={pageAll}
                  isIndeterminate={!pageAll && pageNames.some((n) => sel.includes(n))}
                  onChange={(e) =>
                    setSel(e.target.checked ? Array.from(new Set([...sel, ...pageNames])) : sel.filter((n) => !pageNames.includes(n)))
                  }
                  data-testid="dl-users-all"
                />
              </Th>
              <Th>{D("users.col.user")}</Th>
              <Th>{D("users.col.devices")}</Th>
              <Th display={{ base: "none", md: "table-cell" }}>{D("users.col.seen")}</Th>
            </Tr>
          </Thead>
          <Tbody>
            {items.length === 0 && (
              <Tr>
                <Td colSpan={4}>
                  <Text fontSize="sm" opacity={0.7} textAlign="center" py={4}>
                    {D("users.empty")}
                  </Text>
                </Td>
              </Tr>
            )}
            {items.map((u) => (
              <Tr key={u.username} data-testid="dl-user-row" bg={sel.includes(u.username) || allMatching ? "blackAlpha.50" : undefined} _dark={{ bg: sel.includes(u.username) || allMatching ? "whiteAlpha.100" : undefined }}>
                <Td>
                  <Checkbox
                    isChecked={allMatching || sel.includes(u.username)}
                    isDisabled={allMatching}
                    onChange={(e) => setSel(e.target.checked ? [...sel, u.username] : sel.filter((n) => n !== u.username))}
                    aria-label={u.username}
                    data-testid="dl-user-check"
                  />
                </Td>
                <Td>
                  <Text fontWeight="medium" noOfLines={1}>
                    {u.username}
                  </Text>
                  <HStack spacing={1}>
                    {u.status !== "active" && (
                      <Badge fontSize="9px" colorScheme={u.status === "disabled" ? "red" : "gray"}>
                        {u.status}
                      </Badge>
                    )}
                    <Text fontSize="10px" opacity={0.6}>
                      {D(`users.src.${u.limit_source}`)}
                    </Text>
                  </HStack>
                </Td>
                <Td>
                  <CountPill n={u.devices} limit={u.effective_limit} />
                  {u.devices_total > u.devices && (
                    <Text fontSize="10px" opacity={0.6}>
                      {D("users.blockedOrIdle", { count: u.devices_total - u.devices })}
                    </Text>
                  )}
                </Td>
                <Td display={{ base: "none", md: "table-cell" }}>
                  <Text fontSize="xs" opacity={0.75}>
                    {u.last_seen ? dayjs.utc(u.last_seen).fromNow() : D("users.never")}
                  </Text>
                </Td>
              </Tr>
            ))}
          </Tbody>
        </Table>
      </Box>

      {total > PAGE && (
        <HStack justify="space-between">
          <Text fontSize="xs" opacity={0.7}>
            {D("users.page", { from: offset + 1, to: Math.min(offset + PAGE, total), total })}
          </Text>
          <HStack>
            <Button size="xs" isDisabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
              ‹
            </Button>
            <Button size="xs" isDisabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>
              ›
            </Button>
          </HStack>
        </HStack>
      )}

      {pageAll && total > pageNames.length && !allMatching && (
        <Alert status="info" borderRadius="md" fontSize="sm" py={2}>
          <AlertDescription>
            <Button size="xs" variant="link" onClick={() => setAllMatching(true)} data-testid="dl-select-matching">
              {D("users.selectAllMatching", { count: total })}
            </Button>
          </AlertDescription>
        </Alert>
      )}

      {count > 0 && (
        <Box
          borderWidth="2px"
          borderColor="primary.300"
          borderRadius="xl"
          p={3}
          position={{ base: "static", md: "sticky" }}
          bottom={0}
          bg="chakra-body-bg"
          boxShadow="lg"
          data-testid="dl-action-panel"
        >
          <HStack justify="space-between" mb={2}>
            <Text fontWeight="semibold">{D("users.selectedN", { count })}</Text>
            <Button size="xs" variant="ghost" onClick={() => { setSel([]); setAllMatching(false); }}>
              {D("users.clear")}
            </Button>
          </HStack>
          <SimpleGrid columns={{ base: 1, md: 3 }} spacing={2}>
            <Box>
              <Select size="sm" value={mode} onChange={(e) => setMode(e.target.value)} data-testid="dl-mode">
                <option value="set">{D("users.mode.set")}</option>
                <option value="inherit">{D("users.mode.inherit")}</option>
                <option value="enforce">{D("users.mode.enforce")}</option>
              </Select>
              {mode === "set" && (
                <Input
                  mt={2}
                  size="sm"
                  inputMode="numeric"
                  placeholder={D("users.limitPlaceholder")}
                  value={limitInput}
                  onChange={(e) => setLimitInput(e.target.value.replace(/[^0-9]/g, ""))}
                  data-testid="dl-limit-input"
                />
              )}
            </Box>
            <Box>
              <Select size="sm" value={overAction} onChange={(e) => setOverAction(e.target.value)} data-testid="dl-over-action">
                <option value="none">{D("users.over.none")}</option>
                <option value="block_extra">{D("users.over.block_extra")}</option>
                <option value="disable_user">{D("users.over.disable_user")}</option>
              </Select>
              <Text fontSize="xs" opacity={0.7} mt={1}>
                {D(`users.over.help.${overAction}`)}
              </Text>
            </Box>
            <VStack align="stretch" spacing={2}>
              <Button size="sm" variant="outline" isLoading={busy === "preview"} isDisabled={!limitOk} onClick={() => run("preview")} data-testid="dl-preview">
                {D("users.preview")}
              </Button>
              <Button size="sm" colorScheme="primary" isLoading={busy === "apply"} isDisabled={!limitOk || !preview} onClick={() => run("apply")} data-testid="dl-apply">
                {D("users.apply")}
              </Button>
            </VStack>
          </SimpleGrid>
          {!preview && limitOk && (
            <Text fontSize="xs" opacity={0.65} mt={1}>
              {D("users.previewFirst")}
            </Text>
          )}
          {preview && (
            <Box mt={2} p={2} borderRadius="md" bg="blackAlpha.50" _dark={{ bg: "whiteAlpha.100" }} data-testid="dl-preview-box">
              <Text fontSize="sm" fontWeight="semibold">
                {D("users.previewTitle", { users: preview.updated, over: preview.over_count })}
              </Text>
              {preview.over_count === 0 ? (
                <Text fontSize="xs">{D("users.previewNone")}</Text>
              ) : (
                <Box maxH="120px" overflowY="auto">
                  {preview.over.map((o: any) => (
                    <Text key={o.username} fontSize="xs">
                      {D("users.previewRow", { user: o.username, devices: o.devices, limit: o.limit })}
                    </Text>
                  ))}
                  {preview.over_count > preview.over.length && (
                    <Text fontSize="xs" opacity={0.7}>
                      +{preview.over_count - preview.over.length}
                    </Text>
                  )}
                </Box>
              )}
            </Box>
          )}
          <Button mt={2} size="xs" variant="link" colorScheme="red" isLoading={busy === "reset"} onClick={() => run("reset")}>
            {D("users.resetDevices")}
          </Button>
        </Box>
      )}
    </VStack>
  );
};
