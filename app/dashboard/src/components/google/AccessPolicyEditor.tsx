import { PlusIcon, TrashIcon } from "@heroicons/react/24/outline";
import {
  Badge, Box, Button, ButtonGroup, Checkbox, Collapse, Divider, Flex, FormControl, FormHelperText, FormLabel, HStack, IconButton, Input,
  Icon, NumberInput, NumberInputField, Progress, Select, Switch, Text, useColorModeValue, useToast, VStack, Wrap, WrapItem,
} from "@chakra-ui/react";
import { FC, MutableRefObject, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { fetch } from "service/http";
import { apiError, fmtSeconds, useGT } from "./gi18n";

type Rule = { days: number[]; start: string; end: string };
type Schedule = { enabled: boolean; tz: string; rules: Rule[] } | null;
type Policy = { timer_limit_seconds: number | null; timer_reset: string | null; schedule: Schedule };

const PRESETS = [1800, 3600, 7200, 10800, 21600, 43200];
const TZS = ["", "Asia/Ashgabat", "Europe/Istanbul", "UTC", "UTC+3", "UTC+5"];
const DEFAULT_RULE: Rule = { days: [0, 1, 2, 3, 4, 5, 6], start: "08:00", end: "22:00" };

export type PolicyDraft = Policy;
type Props = {
  scope: "user" | "group"; id: string | number; compact?: boolean;
  /** Pending (unsaved) changes are mirrored here (null = nothing to save) so the user dialog's own Save button applies
   *  them together with the user -- also for a user that does not exist yet (new user: id is empty). */
  draft?: MutableRefObject<PolicyDraft | null>;
};

/** One editor for BOTH the user's and the group's access policy (timer + schedule). Talks to the panel's own API,
 *  so the Telegram bot and this dashboard always show the same data. */
export const AccessPolicyEditor: FC<Props> = ({ scope, id, compact, draft }) => {
  const drafting = scope === "user" && !id;   // new user: nothing on the server yet
  const { g } = useGT();
  const toast = useToast();
  const border = useColorModeValue("gray.200", "whiteAlpha.200");
  const base = scope === "user" ? `/user/${encodeURIComponent(String(id))}/access` : `/groups/${id}/access`;

  const [view, setView] = useState<any>(null);
  const [policy, setPolicy] = useState<Policy>({ timer_limit_seconds: null, timer_reset: null, schedule: null });
  const [customMin, setCustomMin] = useState("");
  const [busy, setBusy] = useState(false);
  const [dirty, setDirty] = useState(false);

  const dirtyRef = useRef(false);
  dirtyRef.current = dirty;
  const load = useCallback(async (background = false) => {
    if (drafting) return;
    try {
      const v: any = await fetch(base);
      setView(v);
      if (background && dirtyRef.current) return; // unsaved edits stay
      const p = v.policy || {};
      setPolicy({ timer_limit_seconds: p.timer_limit_seconds ?? null, timer_reset: p.timer_reset ?? null, schedule: p.schedule ?? null });
      setDirty(false);
    } catch (e) { toast({ status: "error", title: apiError(e) }); }
  }, [base, toast, drafting]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { if (draft) draft.current = dirty ? policy : null; }, [draft, dirty, policy]);
  useEffect(() => () => { if (draft) draft.current = null; }, [draft]);
  useEffect(() => { if (scope !== "user" || drafting) return; const t = setInterval(() => load(true), 30000); return () => clearInterval(t); }, [scope, drafting, load]);

  const patch = (p: Partial<Policy>) => { setPolicy((s) => ({ ...s, ...p })); setDirty(true); };
  const rules: Rule[] = policy.schedule?.rules || [];
  const setRules = (next: Rule[]) => {
    const cur = policy.schedule || { enabled: true, tz: "", rules: [] };
    patch({ schedule: { ...cur, enabled: true, rules: next } });
  };
  const editRule = (i: number, r: Partial<Rule>) => setRules(rules.map((x, k) => (k === i ? { ...x, ...r } : x)));
  const hh = Math.floor((policy.timer_limit_seconds || 0) / 3600), mm = Math.floor(((policy.timer_limit_seconds || 0) % 3600) / 60);
  const setHM = (h: number, m: number) => patch({ timer_limit_seconds: Math.max(60, Math.min(86400 * 30, Math.round(h) * 3600 + Math.round(m) * 60)) });
  const PRESET_RULES: { k: string; r: Rule }[] = [
    { k: "pAll", r: { days: [0, 1, 2, 3, 4, 5, 6], start: "08:00", end: "22:00" } },
    { k: "pWeek", r: { days: [0, 1, 2, 3, 4], start: "09:00", end: "18:00" } },
    { k: "pWeekend", r: { days: [5, 6], start: "10:00", end: "23:00" } },
    { k: "pNight", r: { days: [0, 1, 2, 3, 4, 5, 6], start: "22:00", end: "06:00" } },
  ];
  const t24 = (x: string) => (x === "24:00" ? "23:59" : x);

  const save = async () => {
    setBusy(true);
    try {
      const v: any = await fetch(base, { method: "PUT", body: { timer_limit_seconds: policy.timer_limit_seconds, timer_reset: policy.timer_reset, schedule: policy.schedule } });
      setView(v); toast({ status: "success", title: g("saved"), duration: 2000 }); setDirty(false);
      await load();
    } catch (e) { toast({ status: "error", title: apiError(e), duration: 6000 }); }
    setBusy(false);
  };
  const act = async (fn: () => Promise<any>) => {
    setBusy(true);
    try { await fn(); await load(); } catch (e) { toast({ status: "error", title: apiError(e) }); }
    setBusy(false);
  };

  const st = view?.state, eff = view?.effective;
  const limit = scope === "user" && !drafting ? eff?.timer_limit_seconds : policy.timer_limit_seconds;
  const used = st?.timer_used_seconds ?? 0;
  const pct = limit ? Math.min(100, (used / limit) * 100) : 0;
  const reason = st?.auto_disabled_reason;
  const mode: "inherit" | "unlimited" | "set" = policy.timer_limit_seconds === null ? "inherit" : policy.timer_limit_seconds === 0 ? "unlimited" : "set";
  const tzList = useMemo(() => Array.from(new Set([...(policy.schedule?.tz ? [policy.schedule.tz] : []), ...TZS])), [policy.schedule?.tz]);

  return (
    <Box borderWidth="1px" borderColor={border} rounded="md" p={compact ? 3 : 4} w="full">
      <Flex justify="space-between" align="center" mb={3} wrap="wrap" gap={2}>
        <Text fontWeight="medium" fontSize="sm">{g("accTitle")}</Text>
        {scope === "user" && view && (
          <Badge colorScheme={reason ? "red" : "green"} variant="subtle">
            {reason === "timer" ? g("stateTimer") : reason === "schedule" ? g("stateSchedule") : g("stateOk")}
          </Badge>
        )}
      </Flex>

      {scope === "group" && <Text fontSize="xs" opacity={0.7} mb={3}>{g("groupApplies")}</Text>}

      {/* ---- timer ---- */}
      <FormControl>
        <FormLabel fontSize="sm" mb={1}>{g("timerSec")}</FormLabel>
        <FormHelperText fontSize="xs" mt={0} mb={2}>{g("timerHelp")}</FormHelperText>
        {scope === "user" && !drafting && limit ? (
          <Box mb={2}>
            <Flex justify="space-between" fontSize="xs" mb={1}>
              <Text>{g("used")}: <b>{fmtSeconds(used)}</b> / {fmtSeconds(limit)}</Text>
              <Text>{g("remaining")}: <b>{fmtSeconds(st?.timer_remaining_seconds)}</b></Text>
            </Flex>
            <Progress value={pct} size="xs" rounded="full" colorScheme={pct >= 100 ? "red" : pct > 80 ? "orange" : "primary"} />
          </Box>
        ) : null}
        <ButtonGroup size="sm" isAttached variant="outline" mb={2}>
          <Button variant={mode === "inherit" ? "solid" : "outline"} colorScheme={mode === "inherit" ? "primary" : "gray"} onClick={() => patch({ timer_limit_seconds: null })}>{g("inherit")}</Button>
          <Button variant={mode === "unlimited" ? "solid" : "outline"} colorScheme={mode === "unlimited" ? "primary" : "gray"} onClick={() => patch({ timer_limit_seconds: 0 })}>{g("unlimited")}</Button>
          <Button variant={mode === "set" ? "solid" : "outline"} colorScheme={mode === "set" ? "primary" : "gray"} onClick={() => patch({ timer_limit_seconds: policy.timer_limit_seconds || 3600 })}>{g("limited")}</Button>
        </ButtonGroup>
        {mode === "set" && (
          <VStack align="stretch" spacing={2}>
            <HStack>
              <NumberInput size="sm" w="90px" min={0} max={720} value={hh} onChange={(_, v) => setHM(Number.isNaN(v) ? 0 : v, mm)}><NumberInputField /></NumberInput>
              <Text fontSize="sm">{g("hours")}</Text>
              <NumberInput size="sm" w="90px" min={0} max={59} value={mm} onChange={(_, v) => setHM(hh, Number.isNaN(v) ? 0 : v)}><NumberInputField /></NumberInput>
              <Text fontSize="sm">{g("minutes")}</Text>
            </HStack>
            <Wrap spacing={1}>
              {PRESETS.map((s) => (
                <WrapItem key={s}><Button size="xs" variant={policy.timer_limit_seconds === s ? "solid" : "outline"} colorScheme={policy.timer_limit_seconds === s ? "primary" : "gray"} onClick={() => patch({ timer_limit_seconds: s })}>{fmtSeconds(s)}</Button></WrapItem>
              ))}
            </Wrap>
          </VStack>
        )}
        {mode !== "unlimited" && (
          <HStack mt={3}>
            <Text fontSize="sm" minW="90px">{g("resetEvery")}</Text>
            <Select size="sm" maxW="200px" value={policy.timer_reset ?? ""} onChange={(e) => patch({ timer_reset: e.target.value || null })}>
              <option value="">{g("inherit")}</option>
              <option value="none">{g("rNone")}</option><option value="daily">{g("rDaily")}</option>
              <option value="weekly">{g("rWeekly")}</option><option value="monthly">{g("rMonthly")}</option>
            </Select>
          </HStack>
        )}
        {scope === "user" && !drafting && (
          <HStack wrap="wrap" mt={3}>
            <Button size="xs" variant="outline" isDisabled={busy} onClick={() => act(() => fetch(`${base}/timer`, { method: "POST", body: { action: "reset" } }))}>{g("resetCounter")}</Button>
            <Button size="xs" variant="outline" isDisabled={busy} onClick={() => act(() => fetch(`${base}/timer`, { method: "POST", body: { action: "add", seconds: 1800 } }))}>{g("addMin")}</Button>
          </HStack>
        )}
      </FormControl>

      <Divider my={4} />

      {/* ---- schedule: any number of day/time ranges ---- */}
      <FormControl>
        <Flex justify="space-between" align="center">
          <FormLabel fontSize="sm" m={0}>{g("schedule")}</FormLabel>
          <Switch size="sm" colorScheme="primary" isChecked={!!policy.schedule?.enabled}
            onChange={(e) => patch({ schedule: e.target.checked ? { enabled: true, tz: policy.schedule?.tz || "", rules: rules.length ? rules : [PRESET_RULES[0].r] } : null })} />
        </Flex>
        <FormHelperText fontSize="xs" mt={1}>{policy.schedule?.enabled ? g("scheduleHelp") : g("schedOff")}</FormHelperText>
        <Collapse in={!!policy.schedule?.enabled} animateOpacity>
          <VStack align="stretch" spacing={3} mt={3}>
            {rules.map((r, i) => {
              const whole = r.start === r.end;
              return (
                <Box key={i} borderWidth="1px" borderColor={border} rounded="md" p={3}>
                  <Flex justify="space-between" align="center" mb={2} gap={2}>
                    <Wrap spacing={1}>
                      {(g("days") as string[]).map((d, k) => {
                        const on = r.days.includes(k);
                        return (
                          <WrapItem key={k}>
                            <Button size="xs" minW="40px" variant={on ? "solid" : "outline"} colorScheme={on ? "primary" : "gray"}
                              onClick={() => { const cur = new Set(r.days); on ? cur.delete(k) : cur.add(k); if (cur.size) editRule(i, { days: Array.from(cur).sort() }); }}>{d}</Button>
                          </WrapItem>
                        );
                      })}
                    </Wrap>
                    <IconButton aria-label={g("removeRange")} size="xs" variant="ghost" colorScheme="red" icon={<Icon as={TrashIcon} boxSize={4} />} isDisabled={rules.length < 2} onClick={() => setRules(rules.filter((_, k) => k !== i))} />
                  </Flex>
                  <HStack wrap="wrap" spacing={3}>
                    <HStack><Text fontSize="xs">{g("start")}</Text><Input size="sm" w="115px" type="time" isDisabled={whole} value={t24(r.start)} onChange={(e) => e.target.value && editRule(i, { start: e.target.value })} /></HStack>
                    <HStack><Text fontSize="xs">{g("end")}</Text><Input size="sm" w="115px" type="time" isDisabled={whole} value={t24(r.end)} onChange={(e) => e.target.value && editRule(i, { end: e.target.value })} /></HStack>
                    <Checkbox size="sm" isChecked={whole} onChange={(e) => editRule(i, e.target.checked ? { start: "00:00", end: "00:00" } : { start: "08:00", end: "22:00" })}>{g("allDay")}</Checkbox>
                  </HStack>
                </Box>
              );
            })}
            <Flex gap={2} wrap="wrap" align="center">
              <Button size="xs" leftIcon={<Icon as={PlusIcon} boxSize={3} />} variant="outline" isDisabled={rules.length >= 14} onClick={() => setRules([...rules, { days: [0, 1, 2, 3, 4, 5, 6], start: "08:00", end: "22:00" }])}>{g("addRange")}</Button>
              <Text fontSize="xs" opacity={0.6}>{g("presets")}:</Text>
              {PRESET_RULES.map((p) => <Button key={p.k} size="xs" variant="ghost" onClick={() => setRules(rules.length ? [...rules, p.r] : [p.r])}>{g(p.k)}</Button>)}
            </Flex>
            <HStack>
              <Text fontSize="sm" minW="90px">{g("tzOwn")}</Text>
              <Input size="sm" maxW="220px" list="acc-tz" placeholder={g("tzPanel")} value={policy.schedule?.tz || ""}
                onChange={(e) => patch({ schedule: { ...(policy.schedule as any), tz: e.target.value.trim() } })} />
              <datalist id="acc-tz">{tzList.filter(Boolean).map((z) => <option key={z} value={z} />)}</datalist>
            </HStack>
          </VStack>
        </Collapse>
        {scope === "user" && eff?.schedule && st && (
          <HStack fontSize="xs" wrap="wrap" mt={3}>
            <Badge colorScheme={st.schedule_allowed_now ? "green" : "red"}>{st.schedule_allowed_now ? g("allowedNow") : g("blockedNow")}</Badge>
            {st.next_schedule_change && <Text opacity={0.7}>{g("nextChange")}: {new Date(st.next_schedule_change).toLocaleString()}</Text>}
            <Badge variant="subtle">{g("source")}: {eff.schedule_source === "user" ? g("srcUser") : eff.schedule_source === "group" ? g("srcGroup") : g("srcDefault")}</Badge>
          </HStack>
        )}
      </FormControl>

      {drafting || draft ? (
        <Text fontSize="xs" opacity={0.7} mt={3}>{dirty ? g("draftNote") : ""}</Text>
      ) : null}
      {!drafting && (
        <HStack justify="flex-end" mt={3}>
          {scope === "user" && <Button size="sm" variant="ghost" colorScheme="red" isDisabled={busy} onClick={() => act(() => fetch(base, { method: "DELETE" }))}>{g("clear")}</Button>}
          <Button size="sm" variant="ghost" isDisabled={!dirty || busy} onClick={() => load()}>{g("cancel")}</Button>
          <Button size="sm" colorScheme="primary" isLoading={busy} isDisabled={!dirty} onClick={save}>{g("save")}</Button>
        </HStack>
      )}
    </Box>
  );
};
