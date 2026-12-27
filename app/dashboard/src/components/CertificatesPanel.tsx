import {
  Accordion,
  AccordionButton,
  AccordionIcon,
  AccordionItem,
  AccordionPanel,
  Alert,
  AlertIcon,
  Badge,
  Box,
  Button,
  HStack,
  IconButton,
  Input,
  Select,
  Switch,
  Text,
  Tooltip,
  useToast,
  VStack,
  Wrap,
  WrapItem,
} from "@chakra-ui/react";
import { ArrowPathIcon, TrashIcon } from "@heroicons/react/24/outline";
import { hostsErrorMessage } from "contexts/Hysteria2HostsContext";
import { FC, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useQuery } from "react-query";
import { fetch } from "service/http";

type Json = Record<string, any>;

const parse = (config: any): Json | null => {
  if (!config) return null;
  if (typeof config === "object") return config;
  try {
    return JSON.parse(config);
  } catch (e) {
    return null;
  }
};

const stateColor: Record<string, string> = {
  issued: "green",
  temporary: "orange",
  missing: "red",
  expired: "red",
  new: "blue",
};

/**
 * Automatic certificates for the core JSON: put the domain in tlsSettings.serverName and leave "certificates" empty.
 * Detects those domains (also in unsaved edits), obtains/renews certificates, shows state, lets the operator pick, keep or delete.
 */
export const CertificatesPanel: FC<{ config: any }> = ({ config }) => {
  const { t } = useTranslation();
  const C = (k: string, d: string) => String(t(`certs.${k}`, d));
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const [detected, setDetected] = useState<Json[]>([]);
  const [manual, setManual] = useState("");
  const [busy, setBusy] = useState<string | null>(null);

  const overview = useQuery<Json>("autocert", () => fetch("/certs"), {
    refetchOnWindowFocus: false,
    refetchInterval: (d) =>
      d?.domains?.some((r: Json) => r.pending || (r.in_use && r.state !== "issued")) ? 5000 : 60000,
  });

  // domains the editor content asks a certificate for (works before saving)
  useEffect(() => {
    const parsed = parse(config);
    if (!parsed) return;
    const id = window.setTimeout(() => {
      fetch("/certs/detect", { method: "POST", body: { config: parsed } })
        .then((r: Json) => setDetected(r.detected || []))
        .catch(() => undefined);
    }, 700);
    return () => window.clearTimeout(id);
  }, [config]);

  const fail = (e: any) =>
    toast({ title: hostsErrorMessage(e), status: "error", isClosable: true, position: "top", duration: 6000 });
  const run = async (name: string, fn: () => Promise<any>) => {
    setBusy(name);
    try {
      await fn();
      await overview.refetch();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(null);
    }
  };

  const d = overview.data;
  const known = new Set((d?.domains || []).map((r: Json) => r.domain));
  const fresh = detected.filter((x) => !known.has(x.domain));
  const total = (d?.domains?.length || 0) + fresh.length;
  const setSetting = (patch: Json) =>
    run("settings", () => fetch("/certs/settings", { method: "PUT", body: patch }));

  const label = (r: Json) => {
    if (r.state === "issued") return `${C("issued", "Issued")} · ${r.days_left}d`;
    if (r.state === "temporary") return r.pending ? C("requesting", "Requesting…") : C("temporary", "Temporary");
    if (r.state === "expired") return C("expired", "Expired");
    return C("missing", "Missing");
  };

  return (
    <Accordion allowToggle index={open ? 0 : -1} onChange={(i) => setOpen(i === 0)} mt={4}>
      <AccordionItem border="1px solid" borderRadius="md" _dark={{ borderColor: "gray.600" }} _light={{ borderColor: "gray.200" }}>
        <AccordionButton px={3}>
          <Text flex="1" textAlign="left" fontSize="sm" fontWeight="medium">
            {C("title", "Certificates")} {total > 0 && <Badge ml={1}>{total}</Badge>}
          </Text>
          <AccordionIcon />
        </AccordionButton>
        <AccordionPanel px={3} pb={3}>
          <VStack align="stretch" spacing={3} fontSize="xs">
            <Text opacity={0.75}>
              {C("hint", 'Put the domain in "serverName" of a TLS inbound and leave "certificates" empty: the certificate is requested, renewed and deleted automatically.')}
            </Text>

            {d && d.http_port_free === false && (
              <Alert status="warning" borderRadius="md" fontSize="xs">
                <AlertIcon />
                {C("portBusy", "TCP port")} {d.http_port} {C("portBusy2", "is used by another program: the certificate authority cannot validate domains until it is free.")}
              </Alert>
            )}

            {fresh.map((x) => (
              <HStack key={x.domain} justify="space-between" borderWidth="1px" borderRadius="md" p={2} _dark={{ borderColor: "gray.600" }}>
                <Box minW={0}>
                  <Text fontWeight="semibold" noOfLines={1}>{x.domain}</Text>
                  <Text opacity={0.7} noOfLines={1}>{(x.inbounds || []).join(", ")}</Text>
                </Box>
                <Button
                  size="xs"
                  colorScheme="primary"
                  isLoading={busy === `get-${x.domain}`}
                  onClick={() => run(`get-${x.domain}`, () => fetch("/certs/request", { method: "POST", body: { domains: [x.domain] } }))}
                >
                  {C("get", "Get certificate")}
                </Button>
              </HStack>
            ))}

            {(d?.domains || []).map((r: Json) => (
              <Box key={r.domain} borderWidth="1px" borderRadius="md" p={2} _dark={{ borderColor: "gray.600" }}>
                <HStack justify="space-between" align="flex-start">
                  <Box minW={0}>
                    <Text fontWeight="semibold" wordBreak="break-all">{r.domain}</Text>
                    <Wrap spacing={1} mt={1}>
                      <WrapItem><Badge colorScheme={stateColor[r.state] || "gray"}>{label(r)}</Badge></WrapItem>
                      <WrapItem><Badge colorScheme={r.in_use ? "green" : "gray"}>{r.in_use ? (r.inbounds || []).join(", ") : C("unused", "Not used")}</Badge></WrapItem>
                    </Wrap>
                  </Box>
                  <HStack spacing={0} flexShrink={0}>
                    <Tooltip label={C("renew", "Get / renew now")}>
                      <IconButton aria-label="renew" size="xs" variant="ghost" isLoading={busy === `renew-${r.domain}`}
                        icon={<ArrowPathIcon width={16} />}
                        onClick={() => run(`renew-${r.domain}`, () => fetch(`/certs/${encodeURIComponent(r.domain)}/renew`, { method: "POST" }))} />
                    </Tooltip>
                    <Tooltip label={r.in_use ? C("inUse", "Used by an inbound") : C("delete", "Delete")}>
                      <IconButton aria-label="delete" size="xs" variant="ghost" colorScheme="red" isDisabled={r.in_use}
                        icon={<TrashIcon width={16} />}
                        onClick={() => window.confirm(C("confirmDelete", "Delete this certificate?")) &&
                          run(`del-${r.domain}`, () => fetch(`/certs/${encodeURIComponent(r.domain)}`, { method: "DELETE" }))} />
                    </Tooltip>
                  </HStack>
                </HStack>
                {r.last_error && r.state !== "issued" && (
                  <Text color="orange.400" mt={1} wordBreak="break-word">{r.last_error}</Text>
                )}
                {!r.in_use && (
                  <HStack mt={1}>
                    <Switch size="sm" isChecked={r.pinned}
                      onChange={(e) => run(`pin-${r.domain}`, () => fetch(`/certs/${encodeURIComponent(r.domain)}`, { method: "PUT", body: { pinned: e.target.checked } }))} />
                    <Text opacity={0.8}>{C("keep", "Keep even when unused")}</Text>
                  </HStack>
                )}
              </Box>
            ))}

            <HStack>
              <Input size="sm" value={manual} placeholder="vpn.example.com" onChange={(e) => setManual(e.target.value)}
                onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); if (manual.trim()) run("add", async () => { await fetch("/certs/request", { method: "POST", body: { domains: [manual.trim()] } }); setManual(""); }); } }} />
              <Button size="sm" isDisabled={!manual.trim()} isLoading={busy === "add"}
                onClick={() => run("add", async () => { await fetch("/certs/request", { method: "POST", body: { domains: [manual.trim()] } }); setManual(""); })}>
                {C("add", "Add")}
              </Button>
            </HStack>

            {d && (
              <VStack align="stretch" spacing={2} borderTopWidth="1px" pt={2} _dark={{ borderColor: "gray.600" }}>
                <HStack justify="space-between">
                  <Text>{C("auto", "Automatic certificates")}</Text>
                  <Switch size="sm" isChecked={d.settings.enabled} onChange={(e) => setSetting({ enabled: e.target.checked })} />
                </HStack>
                <HStack justify="space-between">
                  <Text>{C("retention", "Delete unused after")}</Text>
                  <Select size="xs" w="130px" value={d.settings.retention_days} onChange={(e) => setSetting({ retention_days: Number(e.target.value) })}>
                    <option value={7}>{C("week", "1 week")}</option>
                    <option value={14}>{C("twoWeeks", "2 weeks")}</option>
                    <option value={30}>{C("month", "1 month")}</option>
                    <option value={90}>{C("threeMonths", "3 months")}</option>
                    <option value={0}>{C("never", "Never")}</option>
                  </Select>
                </HStack>
                <HStack justify="space-between">
                  <Text>{C("renewBefore", "Renew before expiry")}</Text>
                  <Select size="xs" w="130px" value={d.settings.renew_before_days} onChange={(e) => setSetting({ renew_before_days: Number(e.target.value) })}>
                    {[14, 21, 30, 45].map((n) => <option key={n} value={n}>{n} {C("days", "days")}</option>)}
                  </Select>
                </HStack>
              </VStack>
            )}
          </VStack>
        </AccordionPanel>
      </AccordionItem>
    </Accordion>
  );
};
