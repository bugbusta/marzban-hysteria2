import {
  Badge,
  Box,
  Button,
  Checkbox,
  HStack,
  IconButton,
  Input,
  Spinner,
  Text,
  Textarea,
  Tooltip,
  useToast,
  VStack,
} from "@chakra-ui/react";
import {
  LockClosedIcon,
  LockOpenIcon,
  TrashIcon,
} from "@heroicons/react/24/outline";
import { useDashboard } from "contexts/DashboardContext";
import dayjs from "dayjs";
import relativeTime from "dayjs/plugin/relativeTime";
import { FC, useState } from "react";
import { useTranslation } from "react-i18next";
import { useQuery, useQueryClient } from "react-query";
import { fetch } from "service/http";
import { generateErrorMessage, generateSuccessMessage } from "utils/toastHandler";

dayjs.extend(relativeTime);

type Props = { username: string };

/** Devices registered for one user: remove / block / unblock / add by hand / reset. Talks to /api/user/{u}/devices. */
export const DeviceLimitUserPanel: FC<Props> = ({ username }) => {
  const { t } = useTranslation();
  const D = (k: string, o?: Record<string, any>) =>
    String(t(`deviceLimit.${k}`, (o || {}) as any));
  const toast = useToast();
  const qc = useQueryClient();
  const { refetchUsers } = useDashboard();
  const [busy, setBusy] = useState<string | null>(null);
  const [newId, setNewId] = useState("");
  const [newName, setNewName] = useState("");
  const [sel, setSel] = useState<number[]>([]);
  const [multi, setMulti] = useState(false);
  const [multiText, setMultiText] = useState("");
  const [failed, setFailed] = useState<{ item: string; error: string }[]>([]);

  // "ID  optional name" per line; commas and tabs also separate
  const parsed = multiText
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean)
    .map((l) => {
      const [id, ...rest] = l.split(/[\s,;\t]+/);
      return { device_id: id, name: rest.join(" ") || null };
    })
    .slice(0, 100);

  const key = ["device-limit-user", username];
  const q = useQuery<any>(
    key,
    () => fetch(`/user/${encodeURIComponent(username)}/devices`),
    { retry: false, refetchOnWindowFocus: false, refetchInterval: 20000 }
  );

  const act = async (name: string, fn: () => Promise<any>, ok?: string) => {
    setBusy(name);
    try {
      const r = await fn();
      if (r && r.devices) qc.setQueryData(key, r);
      else await q.refetch();
      if (ok) generateSuccessMessage(ok, toast);
      refetchUsers();
    } catch (e: any) {
      generateErrorMessage(e, toast);
    } finally {
      setBusy(null);
    }
  };
  const base = `/user/${encodeURIComponent(username)}/devices`;

  const batch = async (action: string, body: any, confirm?: string) => {
    if (confirm && !window.confirm(confirm)) return;
    setBusy("batch");
    try {
      const r = await fetch(`${base}/batch`, {
        method: "POST",
        body: { action, ...body },
      });
      qc.setQueryData(key, r);
      setFailed(r.failed || []);
      setSel([]);
      const msg = D("batchDone", { ok: r.ok, failed: (r.failed || []).length });
      if ((r.failed || []).length) toast({ title: msg, status: "warning", position: "top", isClosable: true, duration: 6000 });
      else generateSuccessMessage(msg, toast);
      if (action === "add" && !(r.failed || []).length) setMultiText("");
      refetchUsers();
    } catch (e: any) {
      generateErrorMessage(e, toast);
    } finally {
      setBusy(null);
    }
  };

  if (q.isLoading)
    return (
      <HStack justify="center" py={3}>
        <Spinner size="sm" />
      </HStack>
    );
  const d = q.data;
  if (q.isError || !d || !d.enabled) return null; // feature off (or no permission): nothing to manage

  return (
    <Box
      borderWidth="1px"
      borderRadius="md"
      p={3}
      mb={3}
      data-testid="dl-user-panel"
    >
      <HStack justify="space-between" mb={2} wrap="wrap">
        <Text fontWeight="semibold" fontSize="sm">
          {D("devices")}:{" "}
          <Badge
            colorScheme={
              d.effective_limit > 0 && d.count >= d.effective_limit
                ? "orange"
                : "blue"
            }
          >
            {d.count} / {d.effective_limit > 0 ? d.effective_limit : "∞"}
          </Badge>
        </Text>
        <Text fontSize="xs" opacity={0.7}>
          {D(`source.${d.source}`)}
        </Text>
      </HStack>

      {d.devices.length > 0 && (
        <HStack
          mb={2}
          px={2}
          py={1.5}
          borderRadius="md"
          bg="blackAlpha.50"
          _dark={{ bg: "whiteAlpha.100" }}
          wrap="wrap"
          spacing={2}
          data-testid="dl-batch-bar"
        >
          <Checkbox
            size="sm"
            isChecked={sel.length === d.devices.length}
            isIndeterminate={sel.length > 0 && sel.length < d.devices.length}
            onChange={(e) =>
              setSel(e.target.checked ? d.devices.map((x: any) => x.id) : [])
            }
            data-testid="dl-select-all"
          >
            <Text fontSize="xs">
              {sel.length ? D("selected", { count: sel.length }) : D("selectAll")}
            </Text>
          </Checkbox>
          {sel.length > 0 && (
            <HStack spacing={1} ml="auto">
              <Button size="xs" variant="outline" isLoading={busy === "batch"} onClick={() => batch("block", { device_ids: sel })} data-testid="dl-batch-block">
                {D("blockSel")}
              </Button>
              <Button size="xs" variant="outline" isLoading={busy === "batch"} onClick={() => batch("unblock", { device_ids: sel })} data-testid="dl-batch-unblock">
                {D("unblockSel")}
              </Button>
              <Button size="xs" colorScheme="red" variant="outline" isLoading={busy === "batch"} onClick={() => batch("remove", { device_ids: sel }, D("removeSelConfirm", { count: sel.length }))} data-testid="dl-batch-remove">
                {D("removeSel")}
              </Button>
            </HStack>
          )}
        </HStack>
      )}
      <VStack align="stretch" spacing={2}>
        {d.devices.length === 0 && (
          <Text fontSize="xs" opacity={0.7}>
            {D("noDevices")}
          </Text>
        )}
        {d.devices.map((dev: any) => (
          <HStack
            key={dev.id}
            borderWidth="1px"
            borderRadius="md"
            p={2}
            justify="space-between"
            align="start"
            opacity={dev.blocked ? 0.65 : 1}
            data-testid="dl-device-row"
          >
            <Checkbox
              size="sm"
              mt={1}
              isChecked={sel.includes(dev.id)}
              onChange={(e) =>
                setSel(
                  e.target.checked
                    ? [...sel, dev.id]
                    : sel.filter((x) => x !== dev.id)
                )
              }
              aria-label="select"
              data-testid="dl-select"
            />
            <Box minW={0} flex="1">
              <HStack spacing={2} wrap="wrap">
                <Text fontSize="sm" fontWeight="medium" noOfLines={1}>
                  {dev.name || dev.client || D("device")}
                </Text>
                <Badge
                  colorScheme={
                    dev.state === "active"
                      ? "green"
                      : dev.state === "blocked"
                      ? "red"
                      : "gray"
                  }
                  fontSize="10px"
                >
                  {D(`state.${dev.state}`)}
                </Badge>
              </HStack>
              <Text fontSize="xs" opacity={0.75} wordBreak="break-word">
                {[dev.platform, dev.os_version, dev.model]
                  .filter(Boolean)
                  .join(" · ") || dev.client || "—"}
              </Text>
              <Text fontSize="xs" opacity={0.6}>
                {D("lastSeen")}: {dayjs.utc(dev.last_seen).fromNow()}
                {dev.last_ip ? ` · ${dev.last_ip}` : ""}
                {dev.source === "manual" ? ` · ${D("manual")}` : ""}
              </Text>
            </Box>
            <HStack spacing={1} flexShrink={0}>
              <Tooltip label={dev.blocked ? D("unblock") : D("block")}>
                <IconButton
                  aria-label={dev.blocked ? "unblock" : "block"}
                  size="xs"
                  variant="ghost"
                  isLoading={busy === `b${dev.id}`}
                  icon={
                    dev.blocked ? (
                      <LockOpenIcon width={16} />
                    ) : (
                      <LockClosedIcon width={16} />
                    )
                  }
                  onClick={() =>
                    act(`b${dev.id}`, () =>
                      fetch(
                        `${base}/${dev.id}/${dev.blocked ? "unblock" : "block"}`,
                        { method: "POST" }
                      )
                    )
                  }
                />
              </Tooltip>
              <Tooltip label={D("remove")}>
                <IconButton
                  aria-label="remove"
                  size="xs"
                  variant="ghost"
                  colorScheme="red"
                  isLoading={busy === `r${dev.id}`}
                  icon={<TrashIcon width={16} />}
                  onClick={() =>
                    act(
                      `r${dev.id}`,
                      () => fetch(`${base}/${dev.id}`, { method: "DELETE" }),
                      D("removed")
                    )
                  }
                />
              </Tooltip>
            </HStack>
          </HStack>
        ))}
      </VStack>

      <Text fontSize="xs" opacity={0.65} mt={2}>
        {D("removeHint")}
      </Text>

      <HStack mt={3} align="stretch" wrap="wrap">
        <Input
          size="sm"
          flex="2"
          minW="140px"
          placeholder={D("addId")}
          value={newId}
          maxLength={64}
          onChange={(e) => setNewId(e.target.value.trim())}
          data-testid="dl-add-id"
        />
        <Input
          size="sm"
          flex="1"
          minW="90px"
          placeholder={D("addName")}
          value={newName}
          maxLength={128}
          onChange={(e) => setNewName(e.target.value)}
        />
        <Button
          size="sm"
          isLoading={busy === "add"}
          isDisabled={!/^[A-Za-z0-9=\-]{10,64}$/.test(newId)}
          onClick={() =>
            act(
              "add",
              () =>
                fetch(base, {
                  method: "POST",
                  body: { device_id: newId, name: newName || null },
                }),
              D("added")
            ).then(() => {
              setNewId("");
              setNewName("");
            })
          }
          data-testid="dl-add"
        >
          {D("add")}
        </Button>
      </HStack>
      <Button
        mt={2}
        size="xs"
        variant="link"
        onClick={() => setMulti(!multi)}
        data-testid="dl-multi-toggle"
      >
        {multi ? D("multiHide") : D("multiShow")}
      </Button>
      {multi && (
        <Box mt={2}>
          <Textarea
            size="sm"
            rows={5}
            value={multiText}
            onChange={(e) => setMultiText(e.target.value)}
            placeholder={D("multiPlaceholder")}
            fontFamily="mono"
            fontSize="xs"
            data-testid="dl-multi-text"
          />
          <HStack mt={2} justify="space-between" wrap="wrap">
            <Text fontSize="xs" opacity={0.7}>
              {D("multiHint", { count: parsed.length })}
            </Text>
            <Button
              size="sm"
              colorScheme="primary"
              isLoading={busy === "batch"}
              isDisabled={parsed.length === 0}
              onClick={() => batch("add", { devices: parsed })}
              data-testid="dl-multi-add"
            >
              {D("multiAdd", { count: parsed.length })}
            </Button>
          </HStack>
        </Box>
      )}
      {failed.length > 0 && (
        <Box mt={2} p={2} borderRadius="md" bg="red.50" _dark={{ bg: "whiteAlpha.100" }} data-testid="dl-batch-failed">
          {failed.slice(0, 8).map((f, i) => (
            <Text key={i} fontSize="xs" color="red.500" wordBreak="break-all">
              {f.item}: {f.error}
            </Text>
          ))}
          {failed.length > 8 && (
            <Text fontSize="xs" opacity={0.7}>
              +{failed.length - 8}
            </Text>
          )}
        </Box>
      )}
      {d.devices.length > 0 && (
        <Button
          mt={2}
          size="xs"
          variant="outline"
          colorScheme="red"
          isLoading={busy === "reset"}
          onClick={() => {
            if (window.confirm(D("resetConfirm", { username })))
              act(
                "reset",
                () => fetch(base, { method: "DELETE" }),
                D("resetDone")
              );
          }}
        >
          {D("resetAll")}
        </Button>
      )}
    </Box>
  );
};
