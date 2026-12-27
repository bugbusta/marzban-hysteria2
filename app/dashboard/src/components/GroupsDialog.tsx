import { HappDriveNotice } from "./google/HappDriveNotice";
import { AccessPolicyEditor } from "./google/AccessPolicyEditor";
import {
  Alert,
  AlertDescription,
  AlertIcon,
  Badge,
  Box,
  Button,
  Checkbox,
  FormControl,
  FormHelperText,
  FormLabel,
  HStack,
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
  Switch,
  Tab,
  TabList,
  TabPanel,
  TabPanels,
  Table,
  Tbody,
  Td,
  Text,
  Textarea,
  Th,
  Thead,
  Tr,
  Tabs,
  useToast,
  VStack,
  Wrap,
  WrapItem,
} from "@chakra-ui/react";
import { useDashboard } from "contexts/DashboardContext";
import { IntervalPicker } from "./IntervalPicker";
import { FC, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useQuery, useQueryClient } from "react-query";
import { fetch } from "service/http";

const PROTOCOLS = ["vmess", "vless", "trojan", "shadowsocks", "hysteria2"];

const messageOf = (e: any): string => {
  const d = e?.response?._data?.detail;
  if (Array.isArray(d))
    return d
      .map((x: any) => `${(x.loc || []).slice(-1).join(".")}: ${String(x.msg ?? "").replace(/^Value error,\s*/i, "")}`)
      .join("; ");
  if (typeof d === "string") return d;
  if (d?.message) return d.message;
  return e?.message || "Request failed";
};

const useG = () => {
  const { t } = useTranslation();
  return (key: string, def: string, o?: Record<string, any>) =>
    String(t(`groups.${key}`, { defaultValue: def, ...(o || {}) } as any));
};

type Branding = {
  title: string | null;
  announce: string | null;
  support_url: string | null;
  update_interval: number | null;
  remark_template: string | null;
  happ_lines?: string | null;
  web_page_url?: string | null;
};
const EMPTY_BRANDING: Branding = {
  title: null,
  announce: null,
  support_url: null,
  update_interval: null,
  remark_template: null,
  happ_lines: null,
  web_page_url: null,
};

/** inherit (null) / hide ("" or 0) / custom text */
const BrandField: FC<{
  label: string;
  help?: string;
  value: string | number | null;
  numeric?: boolean;
  multiline?: boolean;
  placeholder?: string;
  onChange: (v: string | number | null) => void;
}> = ({ label, help, value, numeric, multiline, placeholder, onChange }) => {
  const g = useG();
  const mode =
    value === null || value === undefined
      ? "inherit"
      : value === "" || value === 0
      ? "hide"
      : "custom";
  const Field: any = multiline ? Textarea : Input;
  return (
    <FormControl>
      <FormLabel fontSize="sm" mb={1}>
        {label}
      </FormLabel>
      <HStack align="start">
        <Select
          size="sm"
          w="150px"
          flexShrink={0}
          value={mode}
          onChange={(e) => {
            const m = e.target.value;
            onChange(m === "inherit" ? null : m === "hide" ? (numeric ? 0 : "") : numeric ? 12 : value || "");
          }}
        >
          <option value="inherit">{g("inherit", "Inherit")}</option>
          <option value="hide">{g("hide", "Hide / remove")}</option>
          <option value="custom">{g("custom", "Custom")}</option>
        </Select>
        {mode === "custom" && !numeric && (
          <Field
            size="sm"
            type="text"
            rows={multiline ? 3 : undefined}
            value={value ?? ""}
            placeholder={placeholder}
            autoComplete="off"
            autoCorrect="off"
            spellCheck={false}
            onChange={(e: any) => onChange(e.target.value)}
          />
        )}
      </HStack>
      {mode === "custom" && numeric && (
        <Box mt={2}>
          <IntervalPicker
            value={Number(value) || 12}
            hoursLabel={g("hours", "hours")}
            minutesLabel={g("minutes", "min")}
            onChange={(v) => onChange(v)}
          />
        </Box>
      )}
      {help && <FormHelperText fontSize="xs">{help}</FormHelperText>}
    </FormControl>
  );
};

const BrandingEditor: FC<{
  value: Branding;
  onChange: (b: Branding) => void;
  variables: string[];
  showHapp?: boolean;
}> = ({ value, onChange, variables, showHapp }) => {
  const g = useG();
  const set = (k: keyof Branding) => (v: any) => onChange({ ...value, [k]: v });
  return (
    <VStack align="stretch" spacing={3}>
      <BrandField
        label={g("bTitle", "Subscription title")}
        help={g("bTitleHelp", "Shown in the client app (e.g. the profile name). Hide = remove it.")}
        value={value.title}
        onChange={set("title")}
      />
      <BrandField
        label={g("bAnnounce", "Announcement text")}
        help={g("bAnnounceHelp", "The text block shown under the subscription in apps like Happ/Hiddify. Hide = remove it.")}
        multiline
        value={value.announce}
        onChange={set("announce")}
      />
      <BrandField
        label={g("bSupport", "Support link")}
        help={g("bSupportHelp", "https://, http://, tg:// or mailto:")}
        value={value.support_url}
        placeholder="https://t.me/..."
        onChange={set("support_url")}
      />
      <BrandField
        label={g("bWeb", "Info page link (the (i) button)")}
        help={g("bWebHelp", "Opened by the (i) button in Happ. https:// or http://. Hide = no button.")}
        value={value.web_page_url ?? null}
        placeholder="https://..."
        onChange={set("web_page_url")}
      />
      <BrandField
        label={g("bInterval", "Auto-update interval (hours : minutes)")}
        help={g("bIntervalHelp", "Hide = do not send the 'Autoupdate' header.")}
        numeric
        value={value.update_interval}
        onChange={set("update_interval")}
      />
      <BrandField
        label={g("bRemark", "Config name template")}
        help={g("bRemarkHelp", "Wraps every config name, e.g. {GROUP} | {REMARK} | {USERNAME}. {REMARK} is required.")}
        value={value.remark_template}
        placeholder="{REMARK} | {USERNAME}"
        onChange={set("remark_template")}
      />
      {showHapp && (
        <BrandField
          label={g("bHapp", "Happ directive lines of this group")}
          help={g("bHappHelp", "One per line, each starting with #, e.g. #subscriptions-collapse: 1. Inherit = the global lines (Branding tab). Hide = this group gets only the Provider ID line.")}
          multiline
          value={value.happ_lines ?? null}
          placeholder={"#ping-type: proxy-head\n#subscriptions-collapse: 1"}
          onChange={set("happ_lines")}
        />
      )}
      <Text fontSize="xs" opacity={0.75}>
        {g("personalHelp", "Title and announcement can use per-user values, filled when the app downloads the subscription: {USERNAME} {GROUP} {DAYS_LEFT} {DATA_LEFT} {DATA_USAGE} {DATA_LIMIT} {EXPIRE_DATE} {TIME_LEFT} {STATUS_TEXT} {STATUS_EMOJI}")}
      </Text>
      <Wrap fontSize="xs">
        {variables.map((v) => (
          <WrapItem key={v}>
            <Badge textTransform="none">{`{${v}}`}</Badge>
          </WrapItem>
        ))}
      </Wrap>
    </VStack>
  );
};

const ProtocolBoxes: FC<{ value: string[]; onChange: (v: string[]) => void }> = ({ value, onChange }) => (
  <Wrap spacing={4}>
    {PROTOCOLS.map((p) => (
      <WrapItem key={p}>
        <Checkbox
          size="sm"
          isChecked={value.includes(p)}
          onChange={(e) =>
            onChange(e.target.checked ? [...value, p] : value.filter((x) => x !== p))
          }
        >
          {p}
        </Checkbox>
      </WrapItem>
    ))}
  </Wrap>
);

type Group = {
  id: number;
  name: string;
  description: string | null;
  device_limit: number | null;
  protocols: string[] | null;
  branding: Branding;
  members: number;
};
type Draft = {
  id?: number;
  name: string;
  description: string;
  limitMode: "inherit" | "set";
  device_limit: number;
  manage: boolean;
  protocols: string[];
  branding: Branding;
};
const blank = (): Draft => ({
  name: "",
  description: "",
  limitMode: "inherit",
  device_limit: 2,
  manage: false,
  protocols: [],
  branding: { ...EMPTY_BRANDING },
});

const GroupsTab: FC<{ data: any; reload: () => void }> = ({ data, reload }) => {
  const g = useG();
  const toast = useToast();
  const [draft, setDraft] = useState<Draft | null>(null);
  const [busy, setBusy] = useState(false);
  const [qName, setQName] = useState("");
  const [qLimit, setQLimit] = useState("");
  const groups: Group[] = data?.groups || [];

  const edit = (x: Group) =>
    setDraft({
      id: x.id,
      name: x.name,
      description: x.description || "",
      limitMode: x.device_limit === null ? "inherit" : "set",
      device_limit: x.device_limit ?? 2,
      manage: x.protocols !== null,
      protocols: x.protocols || [],
      branding: { ...EMPTY_BRANDING, ...x.branding },
    });

  const save = async () => {
    if (!draft) return;
    setBusy(true);
    const body = {
      name: draft.name,
      description: draft.description || null,
      device_limit: draft.limitMode === "inherit" ? null : draft.device_limit,
      protocols: draft.manage ? draft.protocols : null,
      branding: draft.branding,
    };
    try {
      await fetch(draft.id ? `/groups/${draft.id}` : "/groups", {
        method: draft.id ? "PUT" : "POST",
        body,
      });
      toast({ status: "success", title: g("saved", "Saved"), duration: 2000 });
      setDraft(null);
      reload();
    } catch (e) {
      toast({ status: "error", title: messageOf(e), duration: 6000, isClosable: true });
    } finally {
      setBusy(false);
    }
  };

  const remove = async (x: Group) => {
    if (!window.confirm(g("confirmDelete", "Delete group “{{name}}”? Its {{n}} members stay, only without a group.", { name: x.name, n: x.members }))) return;
    try {
      await fetch(`/groups/${x.id}`, { method: "DELETE" });
      reload();
    } catch (e) {
      toast({ status: "error", title: messageOf(e), duration: 6000 });
    }
  };

  const applyProtocols = async (x: Group, dry: boolean): Promise<void> => {
    try {
      const r: any = await fetch(`/groups/${x.id}/apply`, { method: "POST", body: { dry_run: dry } });
      if (dry) {
        if (!window.confirm(g("applyPreview", "{{n}} users would change ({{u}} already match). Apply now?", { n: r.changed, u: r.unchanged }))) return;
        return applyProtocols(x, false);
      }
      toast({ status: "success", title: g("applied", "Applied to {{n}} users", { n: r.changed }), duration: 4000 });
    } catch (e) {
      toast({ status: "error", title: messageOf(e), duration: 6000 });
    }
  };

  if (draft)
    return (
      <VStack align="stretch" spacing={4}>
        <SimpleGrid columns={{ base: 1, md: 2 }} spacing={3}>
          <FormControl isRequired>
            <FormLabel fontSize="sm">{g("name", "Group name")}</FormLabel>
            <Input size="sm" maxLength={64} value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
          </FormControl>
          <FormControl>
            <FormLabel fontSize="sm">{g("description", "Description")}</FormLabel>
            <Input size="sm" maxLength={255} value={draft.description} onChange={(e) => setDraft({ ...draft, description: e.target.value })} />
          </FormControl>
        </SimpleGrid>
        <FormControl>
          <FormLabel fontSize="sm">{g("deviceLimit", "Device limit of the group")}</FormLabel>
          <HStack>
            <Select size="sm" w="190px" value={draft.limitMode} onChange={(e) => setDraft({ ...draft, limitMode: e.target.value as any })}>
              <option value="inherit">{g("limitInherit", "Inherit (admin / global)")}</option>
              <option value="set">{g("limitSet", "Set for the group")}</option>
            </Select>
            {draft.limitMode === "set" && (
              <Input size="sm" w="100px" type="number" min={0} max={1000} value={draft.device_limit}
                onChange={(e) => setDraft({ ...draft, device_limit: Number(e.target.value) })} />
            )}
          </HStack>
          <FormHelperText fontSize="xs">{g("limitHelp", "0 = unlimited. A limit set on a single user always wins over the group.")}</FormHelperText>
        </FormControl>
        <FormControl>
          <Checkbox size="sm" isChecked={draft.manage} onChange={(e) => setDraft({ ...draft, manage: e.target.checked })}>
            {g("manageProtocols", "The group manages VPN protocols")}
          </Checkbox>
          {draft.manage && (
            <Box mt={2}>
              <ProtocolBoxes value={draft.protocols} onChange={(v) => setDraft({ ...draft, protocols: v })} />
              <FormHelperText fontSize="xs">{g("protocolsHelp", "Users moved into the group get exactly these protocols. Use “Apply protocols” to update current members.")}</FormHelperText>
            </Box>
          )}
        </FormControl>
        {draft.id ? <AccessPolicyEditor scope="group" id={draft.id} compact /> : null}
        <Text fontWeight="semibold" fontSize="sm">{g("branding", "Subscription branding of this group")}</Text>
        <BrandingEditor showHapp value={draft.branding} variables={data?.template_variables || []} onChange={(b) => setDraft({ ...draft, branding: b })} />
        <HStack justify="flex-end">
          <Button size="sm" variant="ghost" onClick={() => setDraft(null)}>{g("cancel", "Cancel")}</Button>
          <Button size="sm" colorScheme="primary" isLoading={busy} isDisabled={!draft.name.trim()} onClick={save}>{g("save", "Save")}</Button>
        </HStack>
      </VStack>
    );

  const quickCreate = async () => {
    setBusy(true);
    try {
      const body: any = { name: qName.trim() };
      if (qLimit.trim() !== "") body.device_limit = Number(qLimit);
      await fetch("/groups", { method: "POST", body });
      setQName("");
      setQLimit("");
      reload();
    } catch (e) {
      toast({ status: "error", title: messageOf(e), duration: 6000, isClosable: true });
    } finally {
      setBusy(false);
    }
  };
  const saveLimit = async (x: Group, raw: string) => {
    const v = raw.trim() === "" ? null : Number(raw);
    if (v === x.device_limit || (v !== null && Number.isNaN(v))) return;
    try {
      await fetch(`/groups/${x.id}`, {
        method: "PUT",
        body: { name: x.name, description: x.description, device_limit: v, protocols: x.protocols, branding: x.branding },
      });
      toast({ status: "success", title: g("saved", "Saved"), duration: 1500 });
      reload();
    } catch (e) {
      toast({ status: "error", title: messageOf(e), duration: 6000 });
      reload();
    }
  };
  const showMembers = (x: Group) => {
    useDashboard.getState().onFilterChange({ offset: 0, group_id: x.id });
    useDashboard.getState().onEditingGroups(false);
  };

  return (
    <VStack align="stretch" spacing={4}>
      <HStack spacing={2} align="end">
        <FormControl>
          <FormLabel fontSize="xs" mb={1}>{g("newGroup2", "New group")}</FormLabel>
          <Input size="sm" maxLength={64} placeholder={g("groupName", "Group name")} value={qName}
            onChange={(e) => setQName(e.target.value)} onKeyDown={(e) => e.key === "Enter" && qName.trim() && quickCreate()} data-testid="quick-name" />
        </FormControl>
        <FormControl w="110px" flexShrink={0}>
          <FormLabel fontSize="xs" mb={1}>{g("limitPh", "Limit")}</FormLabel>
          <Input size="sm" type="number" min={0} max={1000} placeholder="∞ = 0" value={qLimit}
            onChange={(e) => setQLimit(e.target.value)} onKeyDown={(e) => e.key === "Enter" && qName.trim() && quickCreate()} />
        </FormControl>
        <Button size="sm" colorScheme="primary" flexShrink={0} isLoading={busy} isDisabled={!qName.trim()} onClick={quickCreate}>
          {g("create", "Create")}
        </Button>
      </HStack>
      <Text fontSize="xs" opacity={0.75}>
        {g("tip", "Add users to a group: tick them in the user list — a bar appears at the bottom (move to group, set limit, protocols). Limit: 0 = unlimited, empty = default.")}
      </Text>
      <Box overflowX="auto">
        <Table size="sm">
          <Thead>
            <Tr>
              <Th>{g("name", "Group name")}</Th>
              <Th isNumeric>{g("members", "Members")}</Th>
              <Th>{g("limit", "Limit")}</Th>
              <Th />
            </Tr>
          </Thead>
          <Tbody>
            {groups.map((x) => (
              <Tr key={x.id}>
                <Td>
                  <Text fontWeight="medium">{x.name}</Text>
                  {x.protocols && x.protocols.length > 0 && <Text fontSize="xs" opacity={0.7}>{x.protocols.join(", ")}</Text>}
                </Td>
                <Td isNumeric>
                  <Button size="xs" variant="link" colorScheme="primary" onClick={() => showMembers(x)}>{x.members}</Button>
                </Td>
                <Td>
                  <Input size="xs" w="64px" type="number" min={0} max={1000} defaultValue={x.device_limit ?? ""} key={`${x.id}-${x.device_limit}`}
                    placeholder="—" onBlur={(e) => saveLimit(x, e.target.value)} onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLInputElement).blur()} />
                </Td>
                <Td>
                  <HStack spacing={1} justify="flex-end">
                    <Button size="xs" onClick={() => edit(x)}>{g("more", "More…")}</Button>
                    <Button size="xs" colorScheme="red" variant="ghost" onClick={() => remove(x)}>✕</Button>
                  </HStack>
                </Td>
              </Tr>
            ))}
          </Tbody>
        </Table>
      </Box>
      {groups.length === 0 && <Text fontSize="sm" opacity={0.7}>{g("empty2", "No groups yet.")}</Text>}
      <Text fontSize="xs" opacity={0.6}>{g("ungrouped", "Users without a group: {{n}}", { n: data?.ungrouped ?? 0 })}</Text>
    </VStack>
  );
};

/** 12 -> "12 h.", 1.5 -> "1 h 30 min", 0.25 -> "15 min" */
export const fmtInterval = (hours: number): string => {
  const t = Math.round((Number(hours) || 0) * 60);
  const hh = Math.floor(t / 60), mm = t % 60;
  return hh && mm ? `${hh} h ${mm} min` : hh ? `${hh} h.` : `${mm} min`;
};

/** What the Happ app shows for these values (same layout as the app: title, update interval, traffic bar, announcement, support). */
export const HappPreview: FC<{ title: string; announce: string; interval: number | null; support: string }> = ({ title, announce, interval, support }) => (
  <Box borderRadius="xl" overflow="hidden" bg="#2a2764" color="white" maxW="420px" w="full" boxShadow="md">
    <Box px={4} pt={3} pb={2} bg="#25235a">
      <Text fontWeight="bold" fontSize="lg" noOfLines={1}>{title || "—"}</Text>
      <Text fontSize="xs" opacity={0.6}>{interval ? `Autoupdate - ${fmtInterval(interval)}` : "—"}</Text>
    </Box>
    <HStack px={4} py={2} spacing={3}>
      <Box w="22px" h="22px" borderWidth="2px" borderRadius="full" textAlign="center" lineHeight="18px" fontSize="xs">i</Box>
      <Box flex="1" borderWidth="2px" borderColor="black" borderRadius="md" textAlign="center" fontSize="sm" py="1px">0B/∞</Box>
      <Text color={support ? "#4aa3ff" : "whiteAlpha.300"}>➤</Text>
    </HStack>
    <Text px={4} pb={4} pt={1} fontSize="sm" textAlign="center" whiteSpace="pre-wrap">{announce}</Text>
  </Box>
);

const HappPanel: FC<{ b: Branding; defaults: any }> = ({ b, defaults }) => {
  const g = useG();
  const toast = useToast();
  const [d, setD] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const load = () => fetch("/happ").then((r: any) => setD(r));
  useEffect(() => { load(); }, []);
  if (!d) return <Spinner />;
  const st = d.settings;
  const eff = d.effective;
  const patch = (k: string, v: any) => setD({ ...d, settings: { ...st, [k]: v } });
  const save = async () => {
    setBusy(true);
    try {
      const body = { enabled: st.enabled, force_links: !!st.force_links, provider_id: (st.provider_id || "").trim() || null, directives: st.directives };
      setD(await fetch("/happ", { method: "PUT", body }));
      toast({ status: "success", title: g("saved", "Saved"), duration: 2000 });
    } catch (e) {
      toast({ status: "error", title: messageOf(e), duration: 7000, isClosable: true });
    } finally {
      setBusy(false);
    }
  };
  const customDirectives = st.directives !== null && st.directives !== undefined;
  return (
    <VStack align="stretch" spacing={3} p={3} borderWidth="1px" borderRadius="md">
      <HStack justify="space-between">
        <Text fontWeight="semibold">Happ</Text>
        <Badge colorScheme={eff.active ? "green" : "gray"}>{eff.active ? g("happOn", "Active") : g("happOff", "Not active")}</Badge>
      </HStack>
      <HappDriveNotice />
      <FormControl display="flex" alignItems="center">
        <FormLabel fontSize="sm" mb={0}>{g("happEnabled", "Add Happ lines to subscriptions")}</FormLabel>
        <Switch isChecked={!!st.enabled} onChange={(e) => patch("enabled", e.target.checked)} />
      </FormControl>
      <FormControl display="flex" alignItems="center">
        <FormLabel fontSize="sm" mb={0}>{g("happForce", "Send Happ the link format (needed for the Provider ID when JSON configs are on)")}</FormLabel>
        <Switch isChecked={!!st.force_links} onChange={(e) => patch("force_links", e.target.checked)} />
      </FormControl>
      <FormControl>
        <FormLabel fontSize="sm" mb={1}>Provider ID</FormLabel>
        <Input size="sm" value={st.provider_id ?? ""} placeholder={eff.source === "env" ? eff.provider_id : ""} onChange={(e) => patch("provider_id", e.target.value)} />
        <FormHelperText fontSize="xs">
          {g("happIdHelp", "4-64 characters: letters, digits, - and _. Empty = the value from the server's .env (HAPP_PROVIDER_ID). Current source: {{s}}.", { s: eff.source })}
        </FormHelperText>
      </FormControl>
      <FormControl>
        <HStack justify="space-between" mb={1}>
          <FormLabel fontSize="sm" mb={0}>{g("happLines", "Directive lines for everybody")}</FormLabel>
          <Button size="xs" variant="outline" onClick={() => patch("directives", customDirectives ? null : (d.default_directives || []).join("\n"))}>
            {customDirectives ? g("useDefault", "Use built-in defaults") : g("editLines", "Edit lines")}
          </Button>
        </HStack>
        <Textarea size="sm" rows={customDirectives ? 8 : 4} fontFamily="mono" fontSize="xs" isReadOnly={!customDirectives}
          value={customDirectives ? st.directives : (d.default_directives || []).join("\n")}
          onChange={(e) => patch("directives", e.target.value)} />
        <FormHelperText fontSize="xs">{g("happLinesHelp", "One per line, each starting with #. The #providerid line is added automatically. A group can replace these lines in its own Branding.")}</FormHelperText>
      </FormControl>
      <HStack justify="flex-end">
        <Button size="sm" colorScheme="primary" isLoading={busy} onClick={save}>{g("save", "Save")}</Button>
      </HStack>
      <Text fontSize="sm" fontWeight="semibold">{g("appPreview", "How it looks in Happ")}</Text>
      <HappPreview
        title={(b.title ?? defaults.title ?? "") as string}
        announce={(b.announce ?? defaults.announce ?? "") as string}
        interval={(b.update_interval ?? defaults.update_interval ?? null) as number | null}
        support={(b.support_url ?? defaults.support_url ?? "") as string}
      />
    </VStack>
  );
};

const BrandingTab: FC<{ data: any }> = ({ data }) => {
  const g = useG();
  const toast = useToast();
  const [b, setB] = useState<Branding | null>(null);
  const [defaults, setDefaults] = useState<any>({});
  const [busy, setBusy] = useState(false);
  const [uname, setUname] = useState("");
  const [prev, setPrev] = useState<any>(null);
  useEffect(() => {
    fetch("/groups/branding/global").then((r: any) => {
      setB({ ...EMPTY_BRANDING, ...r.branding });
      setDefaults(r.defaults || {});
    });
  }, []);
  const save = async () => {
    setBusy(true);
    try {
      await fetch("/groups/branding/global", { method: "PUT", body: b });
      toast({ status: "success", title: g("saved", "Saved"), duration: 2000 });
    } catch (e) {
      toast({ status: "error", title: messageOf(e), duration: 7000, isClosable: true });
    } finally {
      setBusy(false);
    }
  };
  const preview = async () => {
    try {
      setPrev(await fetch("/groups/branding/preview", { query: { username: uname.trim() } }));
    } catch (e) {
      setPrev(null);
      toast({ status: "error", title: messageOf(e), duration: 4000 });
    }
  };
  if (!b) return <Spinner />;
  return (
    <VStack align="stretch" spacing={4}>
      <Text fontSize="sm" opacity={0.8}>
        {g("globalHelp", "Applies to every user whose group does not set its own value. “Inherit” = built-in default from the panel's environment (title: {{t}}).", { t: defaults.title || "—" })}
      </Text>
      <BrandingEditor value={b} variables={data?.template_variables || []} onChange={setB} />
      <HStack justify="flex-end">
        <Button size="sm" colorScheme="primary" isLoading={busy} onClick={save}>{g("save", "Save")}</Button>
      </HStack>
      <HappPanel b={b} defaults={defaults} />
      <Text fontWeight="semibold" fontSize="sm">{g("previewTitle", "What will this user get?")}</Text>
      <HStack>
        <Input size="sm" value={uname} placeholder="username" onChange={(e) => setUname(e.target.value)} />
        <Button size="sm" onClick={preview} isDisabled={!uname.trim()}>{g("show", "Show")}</Button>
      </HStack>
      {prev && (
        <Box fontSize="xs" fontFamily="mono" p={2} borderWidth="1px" borderRadius="md" whiteSpace="pre-wrap">
          {JSON.stringify(prev, null, 2)}
        </Box>
      )}
    </VStack>
  );
};

export const GroupsDialog: FC = () => {
  const { isEditingGroups, onEditingGroups } = useDashboard();
  const g = useG();
  const qc = useQueryClient();
  const q = useQuery("groups-list", () => fetch("/groups"), { enabled: isEditingGroups, refetchOnWindowFocus: false });
  const reload = () => {
    q.refetch();
    qc.invalidateQueries("/api/users");
  };
  return (
    <Modal isOpen={isEditingGroups} onClose={() => onEditingGroups(false)} size="4xl" scrollBehavior="inside">
      <ModalOverlay bg="blackAlpha.300" backdropFilter="blur(10px)" />
      <ModalContent mx="3">
        <ModalHeader pt={6}>{g("title", "User groups")}</ModalHeader>
        <ModalCloseButton mt={3} />
        <ModalBody pb={6}>
          {q.isLoading ? (
            <Spinner />
          ) : (
            <Tabs isLazy variant="enclosed" size="sm">
              <TabList overflowX="auto" overflowY="hidden">
                <Tab flexShrink={0}>{g("tabGroups", "Groups")}</Tab>
                <Tab flexShrink={0}>{g("tabStyle", "Branding (all users)")}</Tab>
              </TabList>
              <TabPanels>
                <TabPanel px={0}><GroupsTab data={q.data} reload={reload} /></TabPanel>
                <TabPanel px={0}><BrandingTab data={q.data} /></TabPanel>
              </TabPanels>
            </Tabs>
          )}
        </ModalBody>
      </ModalContent>
    </Modal>
  );
};
