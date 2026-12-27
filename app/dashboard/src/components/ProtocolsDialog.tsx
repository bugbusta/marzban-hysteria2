import {
  Alert,
  AlertDescription,
  AlertIcon,
  Box,
  Button,
  ButtonGroup,
  Flex,
  HStack,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalFooter,
  ModalHeader,
  ModalOverlay,
  Skeleton,
  Text,
  useToast,
  VStack,
} from "@chakra-ui/react";
import { FC, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useQueryClient } from "react-query";
import { fetch } from "service/http";
import { errorMessage } from "utils/errors";

type Choice = "remove" | "keep" | "add";
type Row = { name: string; users: number; available: boolean };
type Result = { selected: number; changed: number; unchanged: number; failed: number; errors: { username: string; error: string }[] };

const LABEL: Record<string, string> = {
  vmess: "VMess", vless: "VLESS", trojan: "Trojan", shadowsocks: "Shadowsocks", hysteria2: "Hysteria 2",
};

/** Bulk protocol change. Each protocol is one line: how many of the selected users have it, and what should happen to it.
 *  Everything chosen here is saved as ONE request, so a half-applied combination cannot occur. */
export const ProtocolsDialog: FC<{
  isOpen: boolean;
  onClose: () => void;
  selection: any; // body fragment: {usernames} or {select_matching,...}
  count: number;
  all: boolean;
  onDone: () => void;
}> = ({ isOpen, onClose, selection, count, all, onDone }) => {
  const { t } = useTranslation();
  const p = (k: string, d: string, o?: any) => String(t(`protocols.${k}`, { defaultValue: d, ...(o || {}) } as any));
  const toast = useToast();
  const qc = useQueryClient();
  const [rows, setRows] = useState<Row[] | null>(null);
  const [total, setTotal] = useState(count);
  const [choice, setChoice] = useState<Record<string, Choice>>({});
  const [plan, setPlan] = useState<Result | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const turn = useRef(0);

  const load = () => {
    setError("");
    setRows(null);
    fetch("/groups/protocols/summary", { method: "POST", body: selection })
      .then((r: any) => {
        setRows(r.protocols);
        setTotal(r.selected);
      })
      .catch((e: any) => setError(errorMessage(e)));
  };
  useEffect(() => {
    if (!isOpen) return;
    setChoice({});
    setPlan(null);
    load();
  }, [isOpen]);

  const pick = (want: Choice) => (rows || []).filter((r) => choice[r.name] === want).map((r) => r.name);
  const add = pick("add");
  const remove = pick("remove");
  const chosen = add.length + remove.length > 0;
  const body = (dry_run: boolean) => ({ ...selection, action: "change", add, remove, dry_run });

  // the server works out the exact result (who changes, who would be left without a protocol) before anything is saved
  useEffect(() => {
    const mine = ++turn.current;
    setPlan(null);
    if (!isOpen || !chosen) return;
    const timer = setTimeout(() => {
      fetch("/groups/protocols", { method: "POST", body: body(true) })
        .then((r: any) => {
          if (mine !== turn.current) return;
          setPlan(r);
          setError("");
        })
        .catch((e: any) => mine === turn.current && setError(errorMessage(e)));
    }, 250);
    return () => clearTimeout(timer);
  }, [isOpen, add.join(), remove.join()]);

  const apply = async () => {
    setBusy(true);
    try {
      const r: any = await fetch("/groups/protocols", { method: "POST", body: body(false) });
      toast({
        status: r.failed ? "warning" : "success",
        title: p("done", "Protocols updated for {{n}} users", { n: r.changed }),
        description: r.failed ? p("doneSkipped", "{{n}} users were left as they are", { n: r.failed }) : undefined,
        duration: 5000,
        isClosable: true,
      });
      qc.invalidateQueries("groups-list");
      onDone();
      onClose();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const bar = (r: Row) => {
    const now = total ? (100 * r.users) / total : 0;
    const c = choice[r.name] || "keep";
    return (
      <Flex h="8px" borderRadius="full" overflow="hidden" bg="blackAlpha.100" _dark={{ bg: "whiteAlpha.200" }} aria-hidden>
        <Box w={`${now}%`} bg={c === "remove" ? "red.300" : "primary.400"} transition="background .15s" />
        <Box w={c === "add" ? `${100 - now}%` : 0} bg="green.400" transition="width .2s" />
      </Flex>
    );
  };
  const effect = (r: Row) => {
    const c = choice[r.name] || "keep";
    if (c === "add") return p("willAdd", "{{n}} users will get it", { n: total - r.users });
    if (c === "remove") return p("willRemove", "{{n}} users will lose it", { n: r.users });
    if (!r.available) return p("noInbound", "This server has no inbound for it");
    return p("have", "{{n}} of {{total}} users have it", { n: r.users, total });
  };
  const options = (r: Row): [Choice, string, string, boolean][] => [
    ["remove", p("remove", "Remove"), "red", r.users === 0],
    ["keep", p("keep", "Leave"), "gray", false],
    ["add", p("add", "Add"), "green", !r.available || r.users >= total],
  ];

  return (
    <Modal isOpen={isOpen} onClose={onClose} size={{ base: "full", md: "xl" }} scrollBehavior="inside" closeOnOverlayClick={!busy}>
      <ModalOverlay bg="blackAlpha.300" backdropFilter="blur(10px)" />
      <ModalContent mx={{ base: 0, md: 3 }} data-testid="protocols-dialog">
        <ModalHeader pb={1} pr={12}>
          <Text>{p("title", "Change protocols")}</Text>
          <Text fontSize="sm" fontWeight="normal" opacity={0.75}>
            {all
              ? p("forAll", "For all {{n}} users that match the current filter", { n: total })
              : p("forN", "For {{n}} selected users", { n: total })}
          </Text>
        </ModalHeader>
        <ModalCloseButton mt={2} isDisabled={busy} />
        <ModalBody>
          {!rows && !error && (
            <VStack align="stretch" spacing={4} py={2}>
              {[0, 1, 2, 3, 4].map((i) => <Skeleton key={i} h="44px" borderRadius="md" />)}
            </VStack>
          )}
          {rows?.map((r) => (
            <Flex key={r.name} py={3} gap={4} align="center" wrap={{ base: "wrap", md: "nowrap" }}
              borderBottomWidth="1px" _last={{ borderBottomWidth: 0 }}>
              <Box flex="1" minW="190px">
                <HStack justify="space-between" mb={1.5} spacing={3}>
                  <Text fontWeight="semibold" fontSize="sm">{LABEL[r.name] || r.name}</Text>
                  <Text fontSize="xs" opacity={0.75} textAlign="right">{effect(r)}</Text>
                </HStack>
                {bar(r)}
              </Box>
              <ButtonGroup isAttached size="sm" variant="outline" role="radiogroup" aria-label={LABEL[r.name] || r.name}
                w={{ base: "full", md: "auto" }}>
                {options(r).map(([value, label, color, off]) => {
                  const on = (choice[r.name] || "keep") === value;
                  return (
                    <Button key={value} role="radio" aria-checked={on} flex={{ base: 1, md: "initial" }} minW="76px"
                      colorScheme={on ? color : "gray"} variant={on ? "solid" : "outline"} fontWeight={on ? "semibold" : "normal"}
                      isDisabled={busy || (off && !on)} data-testid={`proto-${r.name}-${value}`}
                      onClick={() => setChoice({ ...choice, [r.name]: value })}>
                      {label}
                    </Button>
                  );
                })}
              </ButtonGroup>
            </Flex>
          ))}
          {remove.length > 0 && (
            <Alert status="warning" borderRadius="md" fontSize="sm" mt={3} alignItems="start">
              <AlertIcon />
              <AlertDescription>
                {p("removeWarn", "Removing a protocol deletes its key. Links made with it stop working, and adding it later creates a new key. The subscription link itself stays the same.")}
              </AlertDescription>
            </Alert>
          )}
          {!!plan?.failed && (
            <Alert status="info" borderRadius="md" fontSize="sm" mt={3} alignItems="start" data-testid="proto-skipped">
              <AlertIcon />
              <AlertDescription>
                {p("skipped", "{{n}} users would have no protocol left, so they will not be changed:", { n: plan.failed })}{" "}
                {plan.errors.slice(0, 6).map((x) => x.username).join(", ")}{plan.failed > 6 ? " …" : ""}
              </AlertDescription>
            </Alert>
          )}
          {error && (
            <Alert status="error" borderRadius="md" fontSize="sm" mt={3} alignItems="start">
              <AlertIcon />
              <AlertDescription flex="1">{error}</AlertDescription>
              {!rows && <Button size="xs" onClick={load}>{p("retry", "Try again")}</Button>}
            </Alert>
          )}
        </ModalBody>
        <ModalFooter gap={2} borderTopWidth="1px">
          <Text fontSize="sm" flex="1" opacity={0.75} aria-live="polite">
            {!chosen
              ? p("choose", "Nothing chosen yet")
              : plan
              ? p("plan", "{{n}} will change, {{same}} already fit", { n: plan.changed, same: plan.unchanged })
              : p("counting", "Counting…")}
          </Text>
          <Button size="sm" variant="ghost" onClick={onClose} isDisabled={busy}>{p("cancel", "Cancel")}</Button>
          <Button size="sm" colorScheme={remove.length ? "red" : "primary"} isLoading={busy} isDisabled={!plan || plan.changed === 0}
            onClick={apply} data-testid="proto-apply">
            {p("apply", "Change {{n}} users", { n: plan?.changed ?? 0 })}
          </Button>
        </ModalFooter>
      </ModalContent>
    </Modal>
  );
};
