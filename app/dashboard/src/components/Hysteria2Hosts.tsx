import {
  Accordion,
  AccordionButton,
  AccordionIcon,
  AccordionItem,
  AccordionPanel,
  Badge,
  Box,
  Button,
  Checkbox,
  HStack,
  IconButton,
  Input,
  Popover,
  PopoverArrow,
  PopoverBody,
  PopoverCloseButton,
  PopoverContent,
  PopoverTrigger,
  Portal,
  Select,
  SimpleGrid,
  Spinner,
  Switch,
  Text,
  Tooltip,
  VStack,
  Wrap,
  WrapItem,
} from "@chakra-ui/react";
import {
  ArrowDownIcon,
  ArrowPathIcon,
  ArrowUpIcon,
  DocumentDuplicateIcon,
  InformationCircleIcon,
  TrashIcon,
} from "@heroicons/react/24/outline";
import {
  duplicateHost,
  H2_BUSY_PHASES,
  H2Host,
  newHost,
  randomPassword,
  useHysteria2Hosts,
} from "contexts/Hysteria2HostsContext";
import { FC, useEffect } from "react";
import { MoveButtons } from "./MoveButtons";
import { useTranslation } from "react-i18next";

// the same variables Marzban's own hosts accept (remark of every subscription entry)
const VARIABLES: [string, string][] = [
  ["SERVER_IP", "hostsDialog.currentServer"],
  ["SERVER_IPV6", "hostsDialog.currentServerv6"],
  ["USERNAME", "hostsDialog.username"],
  ["DATA_USAGE", "hostsDialog.dataUsage"],
  ["DATA_LEFT", "hostsDialog.remainingData"],
  ["DATA_LIMIT", "hostsDialog.dataLimit"],
  ["DAYS_LEFT", "hostsDialog.remainingDays"],
  ["EXPIRE_DATE", "hostsDialog.expireDate"],
  ["JALALI_EXPIRE_DATE", "hostsDialog.jalaliExpireDate"],
  ["TIME_LEFT", "hostsDialog.remainingTime"],
  ["STATUS_TEXT", "hostsDialog.statusText"],
  ["STATUS_EMOJI", "hostsDialog.statusEmoji"],
  ["PROTOCOL", "hostsDialog.proxyProtocol"],
  ["TRANSPORT", "hostsDialog.proxyMethod"],
];

const field = {
  size: "sm",
  borderRadius: "4px",
  bg: "white",
  _dark: { bg: "gray.700" },
} as const;

const Label: FC<{ children: string }> = ({ children }) => (
  <Text fontSize="xs" opacity={0.7} mb={1}>
    {children}
  </Text>
);

const numOrNull = (v: string) => (v === "" || isNaN(Number(v)) ? null : Number(v));

const tlsColor = (h: H2Host) => {
  const ok = h.tls_health?.ready;
  if (!h.running) return "gray";
  return ok === false ? "red" : ok ? "green" : "gray";
};

/** Live result of the automatic certificate run (check certificate -> UDP forward -> CA -> issue). */
const Provision: FC<{ h: H2Host; onCheck: () => void }> = ({ h, onCheck }) => {
  const { t } = useTranslation();
  const p = h.provision;
  const busy = p && H2_BUSY_PHASES.includes(p.phase);
  return (
    <VStack align="stretch" spacing={1} fontSize="xs">
      <HStack justify="space-between" align="flex-start">
        <Wrap spacing={1}>
          <WrapItem>
            <Badge colorScheme={h.is_disabled ? "gray" : h.running ? "green" : "orange"}>
              {h.is_disabled
                ? t("hysteria2.h.off", "Off")
                : h.running
                ? t("hysteria2.h.running", "Running")
                : t("hysteria2.h.stopped", "Stopped")}
            </Badge>
          </WrapItem>
          <WrapItem>
            <Badge colorScheme={tlsColor(h)}>
              {h.effective_tls === "acme"
                ? t("hysteria2.h.tlsAcme", "Public certificate")
                : h.effective_tls === "manual"
                ? t("hysteria2.h.tlsManual", "Custom certificate")
                : t("hysteria2.h.tlsPinned", "Pinned certificate")}
            </Badge>
          </WrapItem>
        </Wrap>
        {!h.is_disabled && (
          <Tooltip label={h.tls_mode === "auto" && h.effective_tls !== "acme" ? t("hysteria2.h.checkPinned") : t("hysteria2.h.check", "Check connection and certificate")}>
            <IconButton
              aria-label="check"
              size="xs"
              variant="ghost"
              isDisabled={busy}
              icon={busy ? <Spinner size="xs" /> : <ArrowPathIcon width={14} />}
              onClick={onCheck}
            />
          </Tooltip>
        )}
      </HStack>
      {h.tls_health?.problem && h.running && (
        <Text color="red.400">{h.tls_health.problem}</Text>
      )}
      {p?.message && (
        <Text opacity={0.8} color={p.phase === "failed" ? "orange.400" : undefined}>
          {p.message}
        </Text>
      )}
      {p?.checks?.length > 0 && (
        <Wrap spacing={2}>
          {p.checks.map((c: any, i: number) => (
            <WrapItem key={i}>
              <Tooltip label={c.detail}>
                <Text opacity={0.8}>
                  {c.ok === true ? "✓" : c.ok === false ? "✗" : "•"} {c.name}
                </Text>
              </Tooltip>
            </WrapItem>
          ))}
        </Wrap>
      )}
    </VStack>
  );
};

const HostCard: FC<{ h: H2Host; i: number; last: boolean }> = ({ h, i, last }) => {
  const { t } = useTranslation();
  const { edit, check } = useHysteria2Hosts();
  const set = (patch: Record<string, any>) =>
    edit((all) => all.map((x, j) => (j === i ? { ...x, ...patch } : x)));
  const setIn = (key: string, patch: Record<string, any>) =>
    edit((all) => all.map((x, j) => (j === i ? { ...x, [key]: { ...(x[key] || {}), ...patch } } : x)));
  const move = (d: number) =>
    edit((all) => {
      const a = [...all];
      [a[i], a[i + d]] = [a[i + d], a[i]];
      return a;
    });

  return (
    <VStack
      align="stretch"
      border="1px solid"
      _dark={{ borderColor: "gray.600", bg: "#273142" }}
      _light={{ borderColor: "gray.200", bg: "#fcfbfb" }}
      p={2}
      borderRadius="4px"
      spacing={2}
      w="full"
      opacity={h.is_disabled ? 0.7 : 1}
    >
      <HStack>
        <Input
          {...field}
          value={h.remark || ""}
          placeholder={t("hysteria2.h.remark", "Remark") as string}
          onChange={(e) => set({ remark: e.target.value })}
        />
        <Popover isLazy placement="bottom-end">
          <PopoverTrigger>
            <IconButton aria-label="variables" size="xs" variant="ghost" icon={<InformationCircleIcon width={18} />} />
          </PopoverTrigger>
          <Portal>
            <PopoverContent>
              <PopoverArrow />
              <PopoverCloseButton />
              <PopoverBody>
                <VStack align="stretch" spacing={1} fontSize="xs">
                  <Text pr="20px">{t("hostsDialog.desc")}</Text>
                  {VARIABLES.map(([name, key]) => (
                    <Text key={name}>
                      <Badge>{"{" + name + "}"}</Badge> {t(key)}
                    </Text>
                  ))}
                </VStack>
              </PopoverBody>
            </PopoverContent>
          </Portal>
        </Popover>
      </HStack>
      <Input
        {...field}
        value={h.address || ""}
        placeholder={t("hysteria2.h.address", "IP or domain") as string}
        onChange={(e) => set({ address: e.target.value })}
      />
      <SimpleGrid columns={2} spacing={2}>
        <Box>
          <Label>{t("hysteria2.h.port", "Port")}</Label>
          <Input
            {...field}
            type="number"
            value={h.port ?? ""}
            onChange={(e) => set({ port: numOrNull(e.target.value) })}
          />
        </Box>
        <Box>
          <Label>SNI</Label>
          <Input {...field} value={h.sni || ""} onChange={(e) => set({ sni: e.target.value })} />
        </Box>
      </SimpleGrid>

      <Provision h={h} onCheck={() => check(h.id)} />

      <Accordion w="full" allowToggle>
        <AccordionItem border="0">
          <HStack>
            <AccordionButton px={0} py={1} _hover={{ bg: "transparent" }} flex={1}>
              <Text fontSize="xs" color="gray.600" _dark={{ color: "gray.500" }}>
                {t("hysteria2.h.advanced", "Advanced options")}
              </Text>
              <AccordionIcon fontSize="sm" ml={1} />
            </AccordionButton>
            <Switch
              size="sm"
              isChecked={!h.is_disabled}
              onChange={(e) => set({ is_disabled: !e.target.checked })}
            />
            <Tooltip label={t("hysteria2.h.delete", "Delete")}>
              <IconButton
                aria-label="delete"
                size="sm"
                variant="ghost"
                colorScheme="red"
                icon={<TrashIcon width={18} />}
                onClick={() => edit((all) => all.filter((_, j) => j !== i))}
              />
            </Tooltip>
            <Tooltip label={t("hysteria2.h.duplicate", "Duplicate (same IP and port)")}>
              <IconButton
                aria-label="duplicate"
                size="sm"
                variant="ghost"
                icon={<DocumentDuplicateIcon width={18} />}
                onClick={() =>
                  edit((all) => {
                    const a = [...all];
                    a.splice(i + 1, 0, duplicateHost(h));
                    return a;
                  })
                }
              />
            </Tooltip>
            {i > 0 && (
              <IconButton
                aria-label="up"
                size="sm"
                variant="ghost"
                icon={<ArrowUpIcon width={18} />}
                onClick={() => move(-1)}
              />
            )}
            {!last && (
              <IconButton
                aria-label="down"
                size="sm"
                variant="ghost"
                icon={<ArrowDownIcon width={18} />}
                onClick={() => move(1)}
              />
            )}
          </HStack>
          <AccordionPanel px={0} pb={1}>
            <VStack align="stretch" spacing={2}>
              <Box>
                <Label>{t("hysteria2.h.serverPort", "Server UDP port (empty = same as port)")}</Label>
                <Input
                  {...field}
                  type="number"
                  value={h.server_port ?? ""}
                  onChange={(e) => set({ server_port: numOrNull(e.target.value) })}
                />
              </Box>
              <Box>
                <Label>{t("hysteria2.h.cert", "Certificate")}</Label>
                <Select {...field} value={h.tls_mode} onChange={(e) => set({ tls_mode: e.target.value })}>
                  <option value="auto">{t("hysteria2.h.certAuto", "Auto (pinned now, public if possible)")}</option>
                  <option value="self_signed">{t("hysteria2.h.certSelf", "Self-signed (pinned)")}</option>
                  <option value="acme">Let's Encrypt</option>
                  <option value="manual">{t("hysteria2.h.certManual", "Custom files")}</option>
                </Select>
              </Box>
              {h.tls_mode === "manual" && (
                <SimpleGrid columns={1} spacing={2}>
                  <Input
                    {...field}
                    value={h.cert_path || ""}
                    placeholder="/path/fullchain.pem"
                    onChange={(e) => set({ cert_path: e.target.value })}
                  />
                  <Input
                    {...field}
                    value={h.key_path || ""}
                    placeholder="/path/privkey.pem"
                    onChange={(e) => set({ key_path: e.target.value })}
                  />
                </SimpleGrid>
              )}
              {(h.tls_mode === "auto" || h.tls_mode === "acme") && (
                <Input
                  {...field}
                  value={h.acme_email || ""}
                  placeholder={t("hysteria2.h.email", "E-mail for the certificate (optional)") as string}
                  onChange={(e) => set({ acme_email: e.target.value })}
                />
              )}
              <Box>
                <Label>{t("hysteria2.h.obfs", "Obfuscation")}</Label>
                <HStack>
                  <Select
                    {...field}
                    w="130px"
                    value={h.obfs?.type || "none"}
                    onChange={(e) =>
                      setIn("obfs", {
                        type: e.target.value,
                        password:
                          e.target.value === "none" ? "" : h.obfs?.password || randomPassword(),
                      })
                    }
                  >
                    <option value="none">{t("hysteria2.h.none", "None")}</option>
                    <option value="salamander">Salamander</option>
                    {h.obfs?.type === "gecko" && <option value="gecko">Gecko</option>}
                  </Select>
                  {h.obfs?.type !== "none" && (
                    <>
                      <Input
                        {...field}
                        value={h.obfs?.password || ""}
                        onChange={(e) => setIn("obfs", { password: e.target.value })}
                      />
                      <IconButton
                        aria-label="generate"
                        size="sm"
                        icon={<ArrowPathIcon width={16} />}
                        onClick={() => setIn("obfs", { password: randomPassword() })}
                      />
                    </>
                  )}
                </HStack>
              </Box>
              <Box>
                <Label>{t("hysteria2.h.masq", "Camouflage website")}</Label>
                <HStack>
                  <Select
                    {...field}
                    w="130px"
                    value={h.masquerade?.type || "none"}
                    onChange={(e) =>
                      setIn("masquerade", {
                        type: e.target.value,
                        ...(e.target.value === "proxy" && !h.masquerade?.proxy_url
                          ? { proxy_url: `https://${h.sni || "www.bing.com"}`, proxy_rewrite_host: true }
                          : {}),
                      })
                    }
                  >
                    <option value="none">{t("hysteria2.h.none", "None")}</option>
                    <option value="proxy">{t("hysteria2.h.proxy", "Proxy")}</option>
                    {h.masquerade?.type === "file" && <option value="file">file</option>}
                    {h.masquerade?.type === "string" && <option value="string">string</option>}
                  </Select>
                  {h.masquerade?.type === "proxy" && (
                    <Input
                      {...field}
                      value={h.masquerade?.proxy_url || ""}
                      placeholder="https://example.com"
                      onChange={(e) => setIn("masquerade", { proxy_url: e.target.value })}
                    />
                  )}
                </HStack>
              </Box>
              <SimpleGrid columns={2} spacing={2}>
                <Box>
                  <Label>{t("hysteria2.h.up", "Upload limit")}</Label>
                  <Input
                    {...field}
                    value={h.bandwidth?.up || ""}
                    placeholder="e.g. 100 mbps"
                    onChange={(e) => setIn("bandwidth", { up: e.target.value })}
                  />
                </Box>
                <Box>
                  <Label>{t("hysteria2.h.down", "Download limit")}</Label>
                  <Input
                    {...field}
                    value={h.bandwidth?.down || ""}
                    placeholder="e.g. 100 mbps"
                    onChange={(e) => setIn("bandwidth", { down: e.target.value })}
                  />
                </Box>
              </SimpleGrid>
              <Checkbox
                size="sm"
                isChecked={!!h.allow_insecure}
                onChange={(e) => set({ allow_insecure: e.target.checked })}
              >
                <Text fontSize="xs">{t("hysteria2.h.insecure", "Allow insecure (skip certificate check in links)")}</Text>
              </Checkbox>
            </VStack>
          </AccordionPanel>
        </AccordionItem>
      </Accordion>
    </VStack>
  );
};

/** The "Hysteria2" block of the Hosts dialog: same cards as the other inbounds, fields that fit Hysteria 2. */
export const Hysteria2Hosts: FC<{
  isOpen: boolean;
  open: boolean;
  toggle: () => void;
  onMove: (dir: number) => void;
  canUp: boolean;
  canDown: boolean;
}> = ({ isOpen, open, toggle, onMove, canUp, canDown }) => {
  const { t } = useTranslation();
  const { hosts, loaded, available, hint, edit, refresh } = useHysteria2Hosts();
  const busy = hosts.some((h) => h.provision && H2_BUSY_PHASES.includes(h.provision.phase));

  useEffect(() => {
    if (!isOpen) return;
    const id = window.setInterval(refresh, busy ? 3000 : 15000);
    return () => window.clearInterval(id);
  }, [isOpen, busy]);

  if (!loaded || !available) return null;
  return (
    <AccordionItem
      border="1px solid"
      _dark={{ borderColor: "gray.600" }}
      _light={{ borderColor: "gray.200" }}
      borderRadius="4px"
      p={1}
      w="full"
    >
      <HStack spacing={0}>
        <AccordionButton px={2} borderRadius="3px" flex={1} onClick={toggle}>
          <Text as="span" fontWeight="medium" fontSize="sm" flex="1" textAlign="left" color="gray.700" _dark={{ color: "gray.300" }}>
            Hysteria2 {hosts.length > 0 && <Badge ml={1}>{hosts.length}</Badge>}
          </Text>
          <AccordionIcon />
        </AccordionButton>
        <MoveButtons onMove={onMove} canUp={canUp} canDown={canDown} />
      </HStack>
      <AccordionPanel px={2} pb={2}>
        <VStack gap={3}>
          {hosts.map((h, i) => (
            <HostCard key={h.id} h={h} i={i} last={i === hosts.length - 1} />
          ))}
          <Button
            variant="outline"
            w="full"
            size="sm"
            fontWeight="normal"
            onClick={() => edit((all) => [...all, newHost(all, hint)])}
          >
            {t("hostsDialog.addHost")}
          </Button>
        </VStack>
      </AccordionPanel>
    </AccordionItem>
  );
};
