import {
  Alert, AlertIcon, Badge, Box, Button, Divider, Flex, FormControl, FormHelperText, FormLabel, HStack, Input, NumberInput, NumberInputField,
  Progress, SimpleGrid, Switch, Text, useToast, VStack,
} from "@chakra-ui/react";
import { FC, useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "react-query";
import { fetch } from "service/http";
import { apiError, useGT } from "./gi18n";

const Section: FC<{ title: string; help?: string; children: any }> = ({ title, help, children }) => (
  <Box borderWidth="1px" rounded="md" p={4}>
    <Text fontWeight="medium" fontSize="sm">{title}</Text>
    {help && <Text fontSize="xs" opacity={0.7} mt={1} mb={3}>{help}</Text>}
    <Box mt={help ? 0 : 3}>{children}</Box>
  </Box>
);

const Row: FC<{ label: string; help?: string; children: any }> = ({ label, help, children }) => (
  <FormControl display="flex" alignItems="center" justifyContent="space-between" gap={4} py={2}>
    <Box><FormLabel m={0} fontSize="sm">{label}</FormLabel>{help && <FormHelperText m={0} fontSize="xs">{help}</FormHelperText>}</Box>
    {children}
  </FormControl>
);

/** System > Automation: the adjustable parts of the panel <-> Google API / bot automation, in one place. */
export const AutomationTab: FC = () => {
  const { g } = useGT();
  const toast = useToast();
  const qc = useQueryClient();
  const settings = useQuery<any>("gapi-settings-auto", () => fetch("/google-api/settings"), { refetchOnWindowFocus: false });
  const mem = useQuery<any>("gapi-memory", () => fetch("/google-api/memory"), { refetchInterval: 5000, refetchOnWindowFocus: false });
  const [form, setForm] = useState<any>(null);
  useEffect(() => { if (settings.data && !form) setForm(settings.data.settings ?? settings.data); }, [settings.data, form]);

  const save = useMutation((patch: any) => fetch("/google-api/settings", { method: "PUT", body: patch }), {
    onSuccess: (d: any) => { setForm(d.settings ?? d); qc.invalidateQueries("gapi-memory"); toast({ status: "success", title: g("saved"), duration: 1800 }); },
    onError: (e: any) => { toast({ status: "error", title: apiError(e), duration: 6000 }); },
  });
  const relieve = useMutation(() => fetch("/google-api/memory/relieve", { method: "POST" }), {
    onSuccess: (d: any) => { qc.setQueryData("gapi-memory", d); toast({ status: "success", title: `${g("freed")}: ${d.freed_mb} MB`, duration: 2500 }); },
  });
  if (!form) return <Text fontSize="sm" opacity={0.7}>…</Text>;
  const m = mem.data;
  const pct = m ? Math.min(100, (m.rss_mb / m.budget_mb) * 100) : 0;
  const set = (k: string, v: any) => setForm((f: any) => ({ ...f, [k]: v }));
  const commit = (keys: string[]) => save.mutate(Object.fromEntries(keys.map((k) => [k, form[k]])));
  const num = (k: string, min: number, max: number, w = "110px") => (
    <NumberInput size="sm" w={w} min={min} max={max} value={form[k] ?? ""} onChange={(_, v) => set(k, Number.isNaN(v) ? min : v)}><NumberInputField /></NumberInput>
  );

  return (
    <VStack align="stretch" spacing={4}>
      <Section title={g("memTitle")} help={g("memHelp")}>
        {m && (
          <Box mb={3}>
            <Flex justify="space-between" fontSize="xs" mb={1}>
              <Text>{g("memUsed")}: <b>{m.rss_mb} MB</b> / {m.budget_mb} MB</Text>
              <HStack>
                <Badge colorScheme={m.pressure === 2 ? "red" : m.pressure === 1 ? "orange" : "green"} variant="subtle">
                  {m.pressure === 2 ? g("memHard") : m.pressure === 1 ? g("memSoft") : g("memOk")}
                </Badge>
                <Button size="xs" variant="outline" isLoading={relieve.isLoading} onClick={() => relieve.mutate()}>{g("memRelieve")}</Button>
              </HStack>
            </Flex>
            <Progress value={pct} size="sm" rounded="full" colorScheme={pct > 90 ? "red" : pct > 75 ? "orange" : "primary"} />
            {m.cgroup_mb > 0 && <Text fontSize="xs" opacity={0.6} mt={1}>{g("memContainer")}: {m.cgroup_mb} MB</Text>}
          </Box>
        )}
        <Row label={g("memGuard")} help={g("memGuardHelp")}><Switch colorScheme="primary" isChecked={!!form.memory_guard} onChange={(e) => { set("memory_guard", e.target.checked); save.mutate({ memory_guard: e.target.checked }); }} /></Row>
        <SimpleGrid columns={{ base: 1, sm: 3 }} spacing={3} mt={1}>
          <FormControl><FormLabel fontSize="xs">{g("memBudget")}</FormLabel>{num("memory_budget_mb", 128, 16384)}</FormControl>
          <FormControl><FormLabel fontSize="xs">{g("memSoftPct")}</FormLabel>{num("memory_soft_pct", 40, 95)}</FormControl>
          <FormControl><FormLabel fontSize="xs">{g("memHardPct")}</FormLabel>{num("memory_hard_pct", 50, 99)}</FormControl>
        </SimpleGrid>
        <Flex justify="flex-end" mt={3}><Button size="sm" colorScheme="primary" isLoading={save.isLoading} onClick={() => commit(["memory_budget_mb", "memory_soft_pct", "memory_hard_pct"])}>{g("save")}</Button></Flex>
      </Section>

      <Section title={g("smartTitle")} help={g("smartNoticeHelp")}>
        <Row label={g("smartNotice")}><Switch colorScheme="primary" isChecked={form.smart_announce !== false} onChange={(e) => { set("smart_announce", e.target.checked); save.mutate({ smart_announce: e.target.checked }); }} /></Row>
        <SimpleGrid columns={{ base: 1, sm: 2 }} spacing={3}>
          <FormControl><FormLabel fontSize="xs">{g("smartDays")}</FormLabel>{num("smart_days", 1, 60)}</FormControl>
          <FormControl><FormLabel fontSize="xs">{g("smartPct")}</FormLabel>{num("smart_traffic_pct", 50, 100)}</FormControl>
        </SimpleGrid>
        <Flex justify="flex-end" mt={3}><Button size="sm" colorScheme="primary" isLoading={save.isLoading} onClick={() => commit(["smart_days", "smart_traffic_pct"])}>{g("save")}</Button></Flex>
      </Section>

      <Section title={g("engineTitle")} help={g("engineHelp")}>
        <Row label={g("engine")}><Switch colorScheme="primary" isChecked={!!form.access_engine_enabled} onChange={(e) => { set("access_engine_enabled", e.target.checked); save.mutate({ access_engine_enabled: e.target.checked }); }} /></Row>
        <Row label={g("notify")}><Switch colorScheme="primary" isChecked={!!form.access_notify} onChange={(e) => { set("access_notify", e.target.checked); save.mutate({ access_notify: e.target.checked }); }} /></Row>
        <Divider my={2} />
        <SimpleGrid columns={{ base: 1, sm: 2 }} spacing={3}>
          <FormControl><FormLabel fontSize="xs">{g("tz")}</FormLabel><Input size="sm" value={form.access_timezone ?? ""} onChange={(e) => set("access_timezone", e.target.value)} /></FormControl>
          <FormControl><FormLabel fontSize="xs">{g("idle")}</FormLabel>{num("access_idle_gap_seconds", 5, 600)}</FormControl>
        </SimpleGrid>
        <Flex justify="flex-end" mt={3}><Button size="sm" colorScheme="primary" isLoading={save.isLoading} onClick={() => commit(["access_timezone", "access_idle_gap_seconds"])}>{g("save")}</Button></Flex>
      </Section>

      <Alert status="info" rounded="md" fontSize="xs"><AlertIcon />{g("hostIpInfo")}</Alert>
    </VStack>
  );
};
