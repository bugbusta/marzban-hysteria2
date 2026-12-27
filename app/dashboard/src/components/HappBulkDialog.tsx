import { HappDriveNotice } from "./google/HappDriveNotice";
import {
  Alert,
  AlertIcon,
  Badge,
  Box,
  Button,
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
  Text,
  Textarea,
  useToast,
  VStack,
  Wrap,
  WrapItem,
} from "@chakra-ui/react";
import { FC, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useQueryClient } from "react-query";
import { fetch } from "service/http";
import { HappPreview } from "./GroupsDialog";
import { IntervalPicker } from "./IntervalPicker";

/** keep = do not touch · inherit = remove the personal value (group / global applies) · hide = send nothing · custom = text */
type Mode = "keep" | "inherit" | "hide" | "custom";
type FieldKey = "title" | "announce" | "support_url" | "web_page_url" | "update_interval" | "happ_lines";
type St = Record<FieldKey, { mode: Mode; text: string }>;

const INIT: St = {
  title: { mode: "keep", text: "" },
  announce: { mode: "keep", text: "" },
  support_url: { mode: "keep", text: "" },
  web_page_url: { mode: "keep", text: "" },
  update_interval: { mode: "keep", text: "12" },
  happ_lines: { mode: "keep", text: "" },
};

const VARS = ["USERNAME", "DAYS_LEFT", "DATA_LEFT", "DATA_USAGE", "DATA_LIMIT", "EXPIRE_DATE", "GROUP", "STATUS_EMOJI"];

const messageOf = (e: any): string => {
  const d = e?.response?._data?.detail;
  if (Array.isArray(d)) return d.map((x: any) => String(x.msg ?? "").replace(/^Value error,\s*/i, "")).join("; ");
  if (typeof d === "string") return d;
  return e?.message || "Request failed";
};

const fill = (s: string, v: Record<string, string>) => s.replace(/\{([A-Z_]+)\}/g, (m, k) => (k in v ? v[k] : m));

export const HappBulkDialog: FC<{
  isOpen: boolean;
  onClose: () => void;
  selection: any; // body fragment: {usernames} or {select_matching,...}
  count: number;
  all: boolean;
  sampleName: string;
  onDone: () => void;
}> = ({ isOpen, onClose, selection, count, all, sampleName, onDone }) => {
  const { t } = useTranslation();
  const h = (k: string, d: string, o?: any) => String(t(`happ.${k}`, { defaultValue: d, ...(o || {}) } as any));
  const toast = useToast();
  const qc = useQueryClient();
  const [st, setSt] = useState<St>(INIT);
  const [base, setBase] = useState<any>({ b: {}, d: {} });
  const [busy, setBusy] = useState(false);
  const [confirmReset, setConfirmReset] = useState(false);
  const [adv, setAdv] = useState(false);
  const focus = useRef<{ key: FieldKey; el: any } | null>(null);

  useEffect(() => {
    if (!isOpen) return;
    setSt(INIT);
    setConfirmReset(false);
    // remember the last values: the dialog opens pre-filled instead of empty
    fetch("/google-api/happ-preset")
      .then((r: any) => { if (r?.preset) setSt({ ...INIT, ...r.preset }); })
      .catch(() => {});
    fetch("/groups/branding/global")
      .then((r: any) => setBase({ b: r.branding || {}, d: r.defaults || {} }))
      .catch(() => {});
  }, [isOpen]);

  const set = (k: FieldKey, p: Partial<{ mode: Mode; text: string }>) => setSt((s) => ({ ...s, [k]: { ...s[k], ...p } }));

  // the value the preview shows for a field: own text > hidden > what applies without a personal value
  const shown = (k: "title" | "announce" | "support_url" | "web_page_url" | "update_interval") => {
    const f = st[k];
    if (f.mode === "custom") return k === "update_interval" ? Number(f.text) || 0 : f.text;
    if (f.mode === "hide") return k === "update_interval" ? 0 : "";
    const v = base.b?.[k] ?? base.d?.[k];
    return v ?? (k === "update_interval" ? 0 : "");
  };
  const sample: Record<string, string> = {
    USERNAME: sampleName || "example", GROUP: "VIP", DAYS_LEFT: "23", DATA_LEFT: "∞", DATA_USAGE: "1.2 GB", DATA_LIMIT: "∞",
    EXPIRE_DATE: "2027-01-31", STATUS_EMOJI: "✅", STATUS_TEXT: "Active", TIME_LEFT: "23d", JALALI_EXPIRE_DATE: "1405-11-11",
  };

  const insert = (text: string, key?: FieldKey) => {
    const f = focus.current;
    const k: FieldKey = key || (f?.key && (f.key === "title" || f.key === "announce") ? f.key : "announce");
    const cur = st[k];
    const el = f && f.key === k ? f.el : null;
    const pos = el && typeof el.selectionStart === "number" ? el.selectionStart : cur.text.length;
    const end = el && typeof el.selectionEnd === "number" ? el.selectionEnd : pos;
    set(k, { mode: "custom", text: cur.text.slice(0, pos) + text + cur.text.slice(end) });
    setTimeout(() => {
      try {
        el?.focus();
        el?.setSelectionRange(pos + text.length, pos + text.length);
      } catch {}
    }, 0);
  };

  const body = () => {
    const look: any = {};
    (Object.keys(st) as FieldKey[]).forEach((k) => {
      const f = st[k];
      if (f.mode === "keep") return;
      if (f.mode === "inherit") look[k] = null;
      else if (f.mode === "hide") look[k] = k === "update_interval" ? 0 : "";
      else look[k] = k === "update_interval" ? Number(f.text) : f.text;
    });
    return look;
  };
  const changed = Object.keys(body()).length > 0;

  const send = async (payload: any, label: string) => {
    setBusy(true);
    try {
      const r: any = await fetch("/happ/bulk", { method: "POST", body: { ...selection, ...payload } });
      toast({ status: "success", title: `${label} (${r.matched})`, duration: 3500 });
      if (changed) fetch("/google-api/happ-preset", { method: "PUT", body: st }).catch(() => {});
      qc.invalidateQueries("groups-list");
      onDone();
      onClose();
    } catch (e) {
      toast({ status: "error", title: messageOf(e), duration: 8000, isClosable: true });
    } finally {
      setBusy(false);
    }
  };

  // NOTE: a plain render function, NOT a component. As a component declared inside this one it got a new identity on
  // every keystroke, React remounted the <input>, and the phone keyboard closed after each character.
  const row = (k: FieldKey, label: string, o: { multiline?: boolean; placeholder?: string; num?: boolean } = {}) => {
    const { multiline, placeholder, num } = o;
    const f = st[k];
    const Field: any = multiline ? Textarea : Input;
    return (
      <FormControl key={k}>
        <FormLabel fontSize="sm" mb={1}>{label}</FormLabel>
        <HStack align="start" wrap={num ? "wrap" : "nowrap"}>
          <Select size="sm" w="150px" flexShrink={0} value={f.mode}
            onChange={(e) => set(k, { mode: e.target.value as Mode, text: f.text || (num ? "12" : "") })}>
            <option value="keep">{h("keep", "Don't change")}</option>
            <option value="custom">{h("custom", "Set text")}</option>
            <option value="hide">{h("hide", "Hide")}</option>
            <option value="inherit">{h("inherit", "Group default")}</option>
          </Select>
          {f.mode === "custom" && !num && (
            <Field size="sm" rows={multiline ? 4 : undefined} type="text" value={f.text} placeholder={placeholder}
              fontFamily={k === "happ_lines" ? "mono" : undefined}
              autoComplete="off" autoCorrect="off" spellCheck={false}
              onFocus={(e: any) => (focus.current = { key: k, el: e.target })}
              onChange={(e: any) => set(k, { text: e.target.value })} />
          )}
        </HStack>
        {f.mode === "custom" && num && (
          <Box mt={2}>
            <IntervalPicker value={Number(f.text) || 12} hoursLabel={h("hours", "hours")} minutesLabel={h("minutes", "min")}
              onChange={(v) => set(k, { text: String(v) })} />
          </Box>
        )}
      </FormControl>
    );
  };

  return (
    <Modal isOpen={isOpen} onClose={onClose} size="5xl" scrollBehavior="inside" closeOnOverlayClick={!busy}>
      <ModalOverlay />
      <ModalContent mx={2}>
        <ModalHeader>
          <HStack wrap="wrap">
            <Text>Happ</Text>
            <Badge colorScheme={all ? "orange" : "blue"} fontSize="sm">
              {all ? h("allN", "All {{n}} matching users", { n: count }) : h("nUsers", "{{n}} selected users", { n: count })}
            </Badge>
          </HStack>
        </ModalHeader>
        <ModalCloseButton />
        <ModalBody>
          <HappDriveNotice />
          <SimpleGrid columns={{ base: 1, md: 2 }} spacing={6}>
            <VStack align="stretch" spacing={3}>
              <Text fontSize="xs" opacity={0.7}>
                {h("intro", "Pick what to change. Fields left on “Don't change” stay as they are. These values win over the group's and the global ones.")}
              </Text>
              {row("title", h("title", "Title"), { placeholder: "💎 INFINITE · {USERNAME}" })}
              {row("announce", h("announce", "Announcement (several lines, emoji ok)"), { multiline: true, placeholder: "📢 Channel: @mychannel\n⏳ {DAYS_LEFT} days left" })}
              {(st.title.mode === "custom" || st.announce.mode === "custom") && (
                <Box>
                  <Wrap spacing={1}>
                    {VARS.map((v) => (
                      <WrapItem key={v}>
                        <Button size="xs" variant="ghost" colorScheme="primary" fontFamily="mono" onMouseDown={(ev) => ev.preventDefault()}
                          onClick={() => insert(`{${v}}`)}>{`{${v}}`}</Button>
                      </WrapItem>
                    ))}
                  </Wrap>
                  <Text fontSize="xs" opacity={0.6} mt={1}>{h("varHelp", "Variables are filled in for each user separately.")}</Text>
                </Box>
              )}
              {row("support_url", h("support", "Support button link (➤)"), { placeholder: "https://t.me/yourname" })}
              {row("web_page_url", h("info", "Info button link (i)"), { placeholder: "https://example.com" })}
              {row("update_interval", h("interval", "Auto-update (hours : minutes)"), { num: true })}
              <Button size="xs" variant="link" alignSelf="flex-start" onClick={() => setAdv(!adv)}>
                {adv ? "▾" : "▸"} {h("adv", "Advanced: Happ directive lines")}
              </Button>
              {adv && row("happ_lines", h("lines", "Directive lines (one per line, start with #)"), { multiline: true, placeholder: "#ping-type: proxy-head" })}
            </VStack>

            <VStack align="stretch" spacing={3}>
              <Text fontSize="sm" fontWeight="semibold">{h("live", "Live preview")}</Text>
              <HappPreview
                title={fill(String(shown("title")), sample)}
                announce={fill(String(shown("announce")), sample)}
                interval={Number(shown("update_interval")) || null}
                support={String(shown("support_url"))}
              />
              <Text fontSize="xs" opacity={0.6}>
                {h("previewNote", "Shown for “{{u}}”. Fields you don't change show the global value; a group's own text may differ.", { u: sampleName || "example" })}
              </Text>
              {all && (
                <Alert status="warning" fontSize="sm" borderRadius="md">
                  <AlertIcon />
                  {h("allWarn", "This will change all {{n}} users matching the current search / filter, not just this page.", { n: count })}
                </Alert>
              )}
            </VStack>
          </SimpleGrid>
        </ModalBody>
        <ModalFooter justifyContent="space-between" flexWrap="wrap" gap={2}>
          {confirmReset ? (
            <HStack>
              <Text fontSize="sm">{h("resetAsk", "Remove personal looks of {{n}} users?", { n: count })}</Text>
              <Button size="sm" colorScheme="red" isLoading={busy} onClick={() => send({ reset_all: true }, h("resetDone", "Back to group look"))}>{h("yes", "Yes")}</Button>
              <Button size="sm" variant="ghost" onClick={() => setConfirmReset(false)}>{h("no", "No")}</Button>
            </HStack>
          ) : (
            <Button size="sm" variant="outline" onClick={() => setConfirmReset(true)}>{h("reset", "Remove personal looks")}</Button>
          )}
          <HStack>
            <Button size="sm" variant="ghost" onClick={onClose}>{h("cancel", "Cancel")}</Button>
            <Button size="sm" colorScheme="primary" isLoading={busy} isDisabled={!changed}
              onClick={() => send({ look: body() }, h("applied", "Applied"))}>
              {h("apply", "Apply to {{n}} users", { n: count })}
            </Button>
          </HStack>
        </ModalFooter>
      </ModalContent>
    </Modal>
  );
};
