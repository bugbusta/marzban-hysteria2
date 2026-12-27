import {
  Alert,
  AlertDescription,
  AlertIcon,
  Badge,
  Box,
  Button,
  Code,
  FormControl,
  FormHelperText,
  FormLabel,
  HStack,
  IconButton,
  Input,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalHeader,
  ModalOverlay,
  Select,
  SimpleGrid,
  Spinner,
  Stat,
  StatLabel,
  StatNumber,
  Switch,
  Tab,
  TabList,
  TabPanel,
  TabPanels,
  Table,
  Tbody,
  Td,
  Text,
  Th,
  Thead,
  Tr,
  Tabs,
  useToast,
  VStack,
} from "@chakra-ui/react";
import { ClipboardDocumentIcon, TrashIcon } from "@heroicons/react/24/outline";
import { useDashboard } from "contexts/DashboardContext";
import { FC, useEffect, useState } from "react";
import { DeviceUsersTab } from "./DeviceUsersTab";
import { useTranslation } from "react-i18next";
import { useQuery, useQueryClient } from "react-query";
import { fetch } from "service/http";
import { copyText } from "utils/copyText";
import {
  generateErrorMessage,
  generateSuccessMessage,
} from "utils/toastHandler";
import {
  DEVICE_LIMIT_SETTINGS_KEY,
  DeviceLimitSettings,
} from "utils/useDeviceLimit";

const messageOf = (e: any): string => {
  const d = e?.response?._data?.detail;
  if (Array.isArray(d))
    return d
      .map((x: any) => `${x.path ? x.path + ": " : ""}${x.message ?? x.msg ?? ""}`)
      .join("; ");
  if (typeof d === "string") return d;
  return e?.message || "Request failed";
};

const useD = () => {
  const { t } = useTranslation();
  return (k: string, o?: Record<string, any>) =>
    String(t(`deviceLimit.${k}`, (o || {}) as any));
};

const NumberField: FC<{
  label: string;
  help?: string;
  value: number;
  min?: number;
  max?: number;
  onChange: (v: number) => void;
  testId?: string;
}> = ({ label, help, value, min = 0, max = 1000, onChange, testId }) => (
  <FormControl>
    <FormLabel fontSize="sm" mb={1}>
      {label}
    </FormLabel>
    <Input
      size="sm"
      type="number"
      inputMode="numeric"
      min={min}
      max={max}
      value={Number.isFinite(value) ? value : ""}
      data-testid={testId}
      onChange={(e) =>
        onChange(e.target.value === "" ? NaN : Number(e.target.value))
      }
    />
    {help && <FormHelperText fontSize="xs">{help}</FormHelperText>}
  </FormControl>
);

const SwitchField: FC<{
  label: string;
  help?: string;
  checked: boolean;
  onChange: (v: boolean) => void;
  testId?: string;
}> = ({ label, help, checked, onChange, testId }) => (
  <FormControl>
    <HStack justify="space-between" align="start">
      <Box>
        <FormLabel fontSize="sm" mb={0}>
          {label}
        </FormLabel>
        {help && (
          <FormHelperText fontSize="xs" mt={1}>
            {help}
          </FormHelperText>
        )}
      </Box>
      <Switch
        isChecked={checked}
        data-testid={testId}
        onChange={(e) => onChange(e.target.checked)}
      />
    </HStack>
  </FormControl>
);

const SelectField: FC<{
  label: string;
  help?: string;
  value: string;
  options: [string, string][];
  onChange: (v: string) => void;
  testId?: string;
}> = ({ label, help, value, options, onChange, testId }) => (
  <FormControl>
    <FormLabel fontSize="sm" mb={1}>
      {label}
    </FormLabel>
    <Select
      size="sm"
      value={value}
      data-testid={testId}
      onChange={(e) => onChange(e.target.value)}
    >
      {options.map(([v, l]) => (
        <option key={v} value={v}>
          {l}
        </option>
      ))}
    </Select>
    {help && <FormHelperText fontSize="xs">{help}</FormHelperText>}
  </FormControl>
);

/* ------------------------------------------------------------------ settings tab */
const SettingsTab: FC = () => {
  const D = useD();
  const toast = useToast();
  const qc = useQueryClient();
  const settings = useQuery<DeviceLimitSettings>(
    DEVICE_LIMIT_SETTINGS_KEY,
    () => fetch("/device-limit/settings"),
    { refetchOnWindowFocus: false, retry: false }
  );
  const stats = useQuery<any>("device-limit-stats", () =>
    fetch("/device-limit/stats"), { refetchOnWindowFocus: false, retry: false }
  );
  const { refetchUsers } = useDashboard();
  const [form, setForm] = useState<DeviceLimitSettings | null>(null);
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    if (settings.data && !form) setForm(settings.data);
  }, [settings.data]);

  if (settings.isLoading || !form)
    return (
      <HStack justify="center" py={10}>
        <Spinner />
      </HStack>
    );
  const set = (patch: Partial<DeviceLimitSettings>) =>
    setForm({ ...form, ...patch });
  const dirty = JSON.stringify(form) !== JSON.stringify(settings.data);
  const invalidNumber = Object.values(form).some(
    (v) => typeof v === "number" && !Number.isFinite(v)
  );

  const save = async () => {
    setSaving(true);
    try {
      const saved = await fetch("/device-limit/settings", {
        method: "PUT",
        body: form,
      });
      qc.setQueryData(DEVICE_LIMIT_SETTINGS_KEY, saved);
      setForm(saved);
      qc.invalidateQueries("device-limit-stats");
      qc.invalidateQueries("dl-overview");
      refetchUsers();   // the 5/6 badges in the users table depend on these settings
      generateSuccessMessage(D("saved"), toast);
    } catch (e: any) {
      toast({
        title: messageOf(e),
        status: "error",
        isClosable: true,
        position: "top",
        duration: 5000,
      });
    } finally {
      setSaving(false);
    }
  };

  const s = stats.data;
  return (
    <VStack align="stretch" spacing={4}>
      <Alert status="info" borderRadius="md" fontSize="sm" alignItems="start">
        <AlertIcon mt={1} />
        <AlertDescription>
          <Text>{D("honesty1")}</Text>
          <Text mt={1}>{D("honesty2")}</Text>
        </AlertDescription>
      </Alert>

      {s && (
        <SimpleGrid columns={{ base: 2, md: 5 }} spacing={2}>
          {[
            ["total_devices", s.total_devices],
            ["users_with_devices", s.users_with_devices],
            ["users_at_limit", s.users_at_limit],
            ["blocked_devices", s.blocked_devices],
            ["limit_exceeded_24h", s.limit_exceeded_24h],
          ].map(([k, v]) => (
            <Stat key={String(k)} borderWidth="1px" borderRadius="md" p={2}>
              <StatLabel fontSize="xs">{D(`stats.${k}`)}</StatLabel>
              <StatNumber fontSize="xl">{String(v)}</StatNumber>
            </Stat>
          ))}
        </SimpleGrid>
      )}

      <SwitchField
        label={D("enabled")}
        help={D("enabledHelp")}
        checked={form.enabled}
        onChange={(v) => set({ enabled: v })}
        testId="dl-enabled"
      />

      <SimpleGrid columns={{ base: 1, md: 2 }} spacing={4}>
        <NumberField
          label={D("defaultLimit")}
          help={D("defaultLimitHelp")}
          value={form.default_limit}
          onChange={(v) => set({ default_limit: v })}
          testId="dl-default-limit"
        />
        <NumberField
          label={D("maxLimit")}
          help={D("maxLimitHelp")}
          value={form.max_limit}
          min={1}
          onChange={(v) => set({ max_limit: v })}
        />
        <SwitchField
          label={D("allowUnlimited")}
          help={D("allowUnlimitedHelp")}
          checked={form.allow_unlimited}
          onChange={(v) => set({ allow_unlimited: v })}
        />
        <SelectField
          label={D("missingPolicy")}
          help={D("missingPolicyHelp")}
          value={form.missing_hwid_policy}
          options={[
            ["allow", D("policy.allow")],
            ["deny", D("policy.deny")],
          ]}
          onChange={(v) => set({ missing_hwid_policy: v as any })}
          testId="dl-missing-policy"
        />
        <SelectField
          label={D("countBy")}
          help={D("countByHelp")}
          value={form.count_by}
          options={[
            ["hwid", D("mode.hwid")],
            ["hwid_then_ip", D("mode.hwid_then_ip")],
            ["ip", D("mode.ip")],
          ]}
          onChange={(v) => set({ count_by: v as any })}
          testId="dl-count-by"
        />
        {form.count_by !== "hwid" && (
          <NumberField
            label={D("ipWindow")}
            help={D("ipWindowHelp")}
            value={form.ip_window_hours}
            min={1}
            max={720}
            onChange={(v) => set({ ip_window_hours: v })}
          />
        )}
        <SelectField
          label={D("registrationPolicy")}
          help={D("registrationPolicyHelp")}
          value={form.registration_policy}
          options={[
            ["auto", D("registration.auto")],
            ["admin_only", D("registration.admin_only")],
          ]}
          onChange={(v) => set({ registration_policy: v as any })}
        />
        <SelectField
          label={D("removalPolicy")}
          help={D("removalPolicyHelp")}
          value={form.removal_policy}
          options={[
            ["manual", D("removal.manual")],
            ["inactive_days", D("removal.inactive_days")],
          ]}
          onChange={(v) => set({ removal_policy: v as any })}
        />
        {form.removal_policy === "inactive_days" && (
          <NumberField
            label={D("inactiveDays")}
            value={form.inactive_days}
            min={1}
            max={3650}
            onChange={(v) => set({ inactive_days: v })}
          />
        )}
        <NumberField
          label={D("retentionDays")}
          help={D("retentionDaysHelp")}
          value={form.history_retention_days}
          min={1}
          max={3650}
          onChange={(v) => set({ history_retention_days: v })}
        />
        <NumberField
          label={D("activeWindow")}
          help={D("activeWindowHelp")}
          value={form.active_window_hours}
          min={1}
          max={720}
          onChange={(v) => set({ active_window_hours: v })}
        />
        <SwitchField
          label={D("adminManagement")}
          help={D("adminManagementHelp")}
          checked={form.admin_management_enabled}
          onChange={(v) => set({ admin_management_enabled: v })}
        />
        <SwitchField
          label={D("userManagement")}
          help={D("userManagementHelp")}
          checked={form.user_management_enabled}
          onChange={(v) => set({ user_management_enabled: v })}
        />
        <NumberField
          label={D("rateIp")}
          help={D("rateIpHelp")}
          value={form.rate_new_per_ip_per_min}
          min={1}
          onChange={(v) => set({ rate_new_per_ip_per_min: v })}
        />
        <NumberField
          label={D("rateUser")}
          help={D("rateUserHelp")}
          value={form.rate_new_per_user_per_hour}
          min={1}
          onChange={(v) => set({ rate_new_per_user_per_hour: v })}
        />
      </SimpleGrid>

      {form.count_by !== "hwid" && (
        <Box>
          <Alert status="warning" borderRadius="md" fontSize="sm" mb={3}>
            <AlertIcon />
            <AlertDescription>{D("ipWarning")}</AlertDescription>
          </Alert>
          <FormControl>
            <FormLabel fontSize="sm">{D("trustedProxies")}</FormLabel>
            <Input
              size="sm"
              fontFamily="mono"
              value={form.trusted_proxies.join(", ")}
              onChange={(e) =>
                set({
                  trusted_proxies: e.target.value
                    .split(/[\s,;]+/)
                    .filter(Boolean),
                })
              }
              data-testid="dl-trusted-proxies"
            />
            <FormHelperText fontSize="xs">{D("trustedProxiesHelp")}</FormHelperText>
          </FormControl>
        </Box>
      )}
      {form.missing_hwid_policy === "allow" && form.enabled && form.count_by === "hwid" && (
        <Alert status="warning" borderRadius="md" fontSize="sm">
          <AlertIcon />
          <AlertDescription>{D("allowWarning")}</AlertDescription>
        </Alert>
      )}
      {form.missing_hwid_policy === "deny" && form.enabled && (
        <Alert status="warning" borderRadius="md" fontSize="sm">
          <AlertIcon />
          <AlertDescription>{D("denyWarning")}</AlertDescription>
        </Alert>
      )}

      <HStack justify="flex-end">
        <Button
          size="sm"
          variant="ghost"
          isDisabled={!dirty}
          onClick={() => setForm(settings.data || null)}
        >
          {D("revert")}
        </Button>
        <Button
          size="sm"
          colorScheme="primary"
          isLoading={saving}
          isDisabled={!dirty || invalidNumber}
          onClick={save}
          data-testid="dl-save"
        >
          {D("save")}
        </Button>
      </HStack>
    </VStack>
  );
};

/* ------------------------------------------------------------------ gateway keys tab */
const KeysTab: FC = () => {
  const D = useD();
  const toast = useToast();
  const [name, setName] = useState("google-sub");
  const [created, setCreated] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const keys = useQuery<any>(
    "device-limit-keys",
    () => fetch("/device-limit/gateway-keys"),
    { refetchOnWindowFocus: false, retry: false }
  );

  const create = async () => {
    setBusy(true);
    try {
      const r = await fetch("/device-limit/gateway-keys", {
        method: "POST",
        body: { name },
      });
      setCreated(r.key);
      keys.refetch();
    } catch (e: any) {
      generateErrorMessage(e, toast);
    } finally {
      setBusy(false);
    }
  };
  const remove = async (id: string) => {
    if (!window.confirm(D("keyDeleteConfirm"))) return;
    try {
      await fetch(`/device-limit/gateway-keys/${encodeURIComponent(id)}`, {
        method: "DELETE",
      });
      keys.refetch();
    } catch (e: any) {
      generateErrorMessage(e, toast);
    }
  };
  const base = window.location.origin;
  return (
    <VStack align="stretch" spacing={4}>
      <Text fontSize="sm">{D("keysIntro")}</Text>
      <Code p={2} fontSize="xs" whiteSpace="pre-wrap" wordBreak="break-all">
        {`POST ${base}/api/device-limit/verify\nX-Gateway-Key: mdl_...\n{"token": "<subscription token>", "hwid": "<x-hwid>", "user_agent": "...", "client_ip": "..."}`}
      </Code>
      <HStack>
        <Input
          size="sm"
          value={name}
          maxLength={64}
          onChange={(e) => setName(e.target.value)}
          placeholder={D("keyName")}
        />
        <Button
          size="sm"
          colorScheme="primary"
          isLoading={busy}
          isDisabled={!name.trim()}
          onClick={create}
          data-testid="dl-key-create"
        >
          {D("keyCreate")}
        </Button>
      </HStack>
      {created && (
        <Alert status="success" borderRadius="md" alignItems="start">
          <AlertIcon mt={1} />
          <AlertDescription w="full">
            <Text fontSize="sm" mb={1}>
              {D("keyShownOnce")}
            </Text>
            <HStack>
              <Code fontSize="xs" wordBreak="break-all" p={1} flex="1">
                {created}
              </Code>
              <IconButton
                aria-label="copy"
                size="sm"
                icon={<ClipboardDocumentIcon width={16} />}
                onClick={async () => {
                  (await copyText(created))
                    ? generateSuccessMessage(D("copied"), toast)
                    : null;
                }}
              />
            </HStack>
          </AlertDescription>
        </Alert>
      )}
      <Table size="sm">
        <Thead>
          <Tr>
            <Th>{D("keyName")}</Th>
            <Th>ID</Th>
            <Th>{D("created")}</Th>
            <Th>{D("lastUsed")}</Th>
            <Th />
          </Tr>
        </Thead>
        <Tbody>
          {(keys.data?.keys || []).map((k: any) => (
            <Tr key={k.id}>
              <Td>{k.name}</Td>
              <Td>
                <Code fontSize="xs">{k.id}</Code>
              </Td>
              <Td fontSize="xs">{(k.created_at || "").slice(0, 16).replace("T", " ")}</Td>
              <Td fontSize="xs">
                {(k.last_used || "—").slice(0, 16).replace("T", " ")}
              </Td>
              <Td isNumeric>
                <IconButton
                  aria-label="delete"
                  size="xs"
                  variant="ghost"
                  colorScheme="red"
                  icon={<TrashIcon width={14} />}
                  onClick={() => remove(k.id)}
                />
              </Td>
            </Tr>
          ))}
          {keys.data && !keys.data.keys?.length && (
            <Tr>
              <Td colSpan={5} textAlign="center" opacity={0.6}>
                {D("noKeys")}
              </Td>
            </Tr>
          )}
        </Tbody>
      </Table>
      <Text fontWeight="semibold" fontSize="sm" pt={2}>
        {D("apiTitle")}
      </Text>
      <Text fontSize="sm">{D("apiIntro")}</Text>
      {[
        [
          "overview",
          `curl -H "Authorization: Bearer $TOKEN" "${base}/api/device-limit/overview?filter=multi&limit=50"`,
        ],
        [
          "bulk",
          `curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" ${base}/api/device-limit/bulk \\\n  -d '{"action":"set_limit","device_limit":3,"select_matching":true,"filter":"over","over_limit_action":"block_extra","dry_run":true}'`,
        ],
        [
          "batch",
          `curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" ${base}/api/user/USERNAME/devices/batch \\\n  -d '{"action":"add","devices":[{"device_id":"hwid-1"},{"device_id":"hwid-2","name":"Phone"}]}'`,
        ],
      ].map(([k, cmd]) => (
        <HStack key={k} align="start">
          <Code p={2} fontSize="xs" whiteSpace="pre-wrap" wordBreak="break-all" flex="1">
            {cmd}
          </Code>
          <IconButton
            aria-label="copy"
            size="sm"
            icon={<ClipboardDocumentIcon width={16} />}
            onClick={async () => {
              (await copyText(cmd)) ? generateSuccessMessage(D("copied"), toast) : null;
            }}
          />
        </HStack>
      ))}
    </VStack>
  );
};

/* ------------------------------------------------------------------ history tab */
const EventsTab: FC = () => {
  const D = useD();
  const [username, setUsername] = useState("");
  const [type, setType] = useState("");
  const [applied, setApplied] = useState({ username: "", type: "" });
  const ev = useQuery<any>(
    ["device-limit-events", applied],
    () =>
      fetch("/device-limit/events", {
        query: {
          limit: 100,
          ...(applied.username ? { username: applied.username } : {}),
          ...(applied.type ? { type: applied.type } : {}),
        },
      }),
    { refetchOnWindowFocus: false, retry: false, refetchInterval: 20000 }
  );
  const types = [
    "registered",
    "limit_exceeded",
    "removed",
    "blocked",
    "unblocked",
    "reset",
    "limit_changed",
    "settings_changed",
    "rejected",
  ];
  return (
    <VStack align="stretch" spacing={3}>
      <HStack>
        <Input
          size="sm"
          placeholder={D("username")}
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          onKeyDown={(e) =>
            e.key === "Enter" && setApplied({ username, type })
          }
        />
        <Select
          size="sm"
          value={type}
          onChange={(e) => {
            setType(e.target.value);
            setApplied({ username, type: e.target.value });
          }}
        >
          <option value="">{D("allEvents")}</option>
          {types.map((x) => (
            <option key={x} value={x}>
              {D(`event.${x}`)}
            </option>
          ))}
        </Select>
        <Button size="sm" onClick={() => setApplied({ username, type })}>
          {D("filter")}
        </Button>
      </HStack>
      <Box overflowX="auto">
        <Table size="sm">
          <Thead>
            <Tr>
              <Th>{D("time")}</Th>
              <Th>{D("event")}</Th>
              <Th>{D("username")}</Th>
              <Th>{D("detail")}</Th>
            </Tr>
          </Thead>
          <Tbody>
            {(ev.data?.events || []).map((e: any) => (
              <Tr key={e.id}>
                <Td fontSize="xs" whiteSpace="nowrap">
                  {String(e.created_at).slice(0, 16).replace("T", " ")}
                </Td>
                <Td>
                  <Badge
                    colorScheme={
                      e.type === "limit_exceeded" || e.type === "rejected"
                        ? "orange"
                        : e.type === "blocked"
                        ? "red"
                        : "gray"
                    }
                  >
                    {D(`event.${e.type}`)}
                  </Badge>
                </Td>
                <Td fontSize="xs">{e.username || "—"}</Td>
                <Td fontSize="xs" wordBreak="break-word">
                  {e.detail}
                  {e.ip ? ` · ${e.ip}` : ""}
                  {e.actor ? ` · ${e.actor}` : ""}
                </Td>
              </Tr>
            ))}
            {ev.data && !ev.data.events?.length && (
              <Tr>
                <Td colSpan={4} textAlign="center" opacity={0.6}>
                  {D("noEvents")}
                </Td>
              </Tr>
            )}
          </Tbody>
        </Table>
      </Box>
    </VStack>
  );
};

/* ------------------------------------------------------------------ clients tab (honest capability matrix) */
const ClientsTab: FC = () => {
  const D = useD();
  const rows: [string, string][] = [
    ["Happ, v2RayTun, Incy, RenoarX, DeskBox", "yes"],
    ["Koala Clash, FlClashX, Prizrak-Box, Passwall-OpenWRT", "yes"],
    ["Throne, Shadowrocket, Clash Mi, Karing", "optional"],
    ["v2rayNG, v2rayN, NekoBox, Hiddify, sing-box, Clash Verge, Stash", "no"],
  ];
  return (
    <VStack align="stretch" spacing={4}>
      <Text fontSize="sm">{D("clientsIntro")}</Text>
      <Table size="sm">
        <Thead>
          <Tr>
            <Th>{D("client")}</Th>
            <Th>x-hwid</Th>
          </Tr>
        </Thead>
        <Tbody>
          {rows.map(([c, v]) => (
            <Tr key={c}>
              <Td fontSize="xs">{c}</Td>
              <Td>
                <Badge
                  colorScheme={
                    v === "yes" ? "green" : v === "optional" ? "orange" : "gray"
                  }
                >
                  {D(`clientSupport.${v}`)}
                </Badge>
              </Td>
            </Tr>
          ))}
        </Tbody>
      </Table>
      <Text fontSize="xs" opacity={0.7}>
        {D("clientsSource")}
      </Text>
      <Text fontSize="sm" fontWeight="semibold">
        {D("protocolsTitle")}
      </Text>
      <Table size="sm">
        <Thead>
          <Tr>
            <Th>{D("protocol")}</Th>
            <Th>{D("connectionDeviceId")}</Th>
          </Tr>
        </Thead>
        <Tbody>
          {["VMess", "VLESS", "Trojan", "Shadowsocks", "Hysteria 2"].map(
            (p) => (
              <Tr key={p}>
                <Td fontSize="xs">{p}</Td>
                <Td>
                  <Badge colorScheme="red">{D("none")}</Badge>
                </Td>
              </Tr>
            )
          )}
        </Tbody>
      </Table>
      <Text fontSize="xs">{D("honesty1")}</Text>
    </VStack>
  );
};

export const DeviceLimitDialog: FC = () => {
  const D = useD();
  const { isEditingDeviceLimit, onEditingDeviceLimit } = useDashboard();
  return (
    <Modal
      isOpen={isEditingDeviceLimit}
      onClose={() => onEditingDeviceLimit(false)}
      size={{ base: "full", md: "3xl" }}
      scrollBehavior="inside"
    >
      <ModalOverlay bg="blackAlpha.300" backdropFilter="blur(10px)" />
      <ModalContent
        mx={{ base: 0, md: 3 }}
        my={{ base: 0, md: "auto" }}
        borderRadius={{ base: 0, md: "md" }}
        maxH={{ base: "100dvh", md: "92vh" }}
        h={{ base: "100dvh", md: "auto" }}
        data-testid="dl-dialog"
      >
        <ModalHeader pb={1}>
          <Text>{D("title")}</Text>
          <Text fontSize="sm" fontWeight="normal" opacity={0.7}>
            {D("subtitle")}
          </Text>
        </ModalHeader>
        <ModalCloseButton mt={3} />
        <ModalBody px={{ base: 3, md: 6 }} pb={4}>
          <Tabs isLazy variant="soft-rounded" colorScheme="primary" size="sm">
            <TabList overflowX="auto" overflowY="hidden" gap={1} pb={2}>
              <Tab whiteSpace="nowrap">{D("tab.users")}</Tab>
              <Tab whiteSpace="nowrap">{D("tab.settings")}</Tab>
              <Tab whiteSpace="nowrap">{D("tab.gateway")}</Tab>
              <Tab whiteSpace="nowrap">{D("tab.history")}</Tab>
              <Tab whiteSpace="nowrap">{D("tab.clients")}</Tab>
            </TabList>
            <TabPanels>
              <TabPanel px={0}>
                <DeviceUsersTab />
              </TabPanel>
              <TabPanel px={0}>
                <SettingsTab />
              </TabPanel>
              <TabPanel px={0}>
                <KeysTab />
              </TabPanel>
              <TabPanel px={0}>
                <EventsTab />
              </TabPanel>
              <TabPanel px={0}>
                <ClientsTab />
              </TabPanel>
            </TabPanels>
          </Tabs>
        </ModalBody>
      </ModalContent>
    </Modal>
  );
};
