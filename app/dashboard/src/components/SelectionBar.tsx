import {
  Box,
  Button,
  HStack,
  IconButton,
  Input,
  Menu,
  MenuButton,
  MenuItem,
  MenuList,
  Select,
  Text,
  useToast,
} from "@chakra-ui/react";
import { XMarkIcon } from "@heroicons/react/24/outline";
import { useDashboard } from "contexts/DashboardContext";
import { FC, useState } from "react";
import { useTranslation } from "react-i18next";
import { useQuery, useQueryClient } from "react-query";
import { fetch } from "service/http";
import { useSelection } from "utils/selection";
import { errorMessage } from "utils/errors";
import { HappBulkDialog } from "./HappBulkDialog";
import { ProtocolsDialog } from "./ProtocolsDialog";

const NEW = "__new__";

/** Appears while users are ticked in the table: every action is ONE step and applies immediately. */
export const SelectionBar: FC = () => {
  const { t } = useTranslation();
  const g = (k: string, d: string, o?: any) => String(t(`groups.${k}`, { defaultValue: d, ...(o || {}) } as any));
  const toast = useToast();
  const qc = useQueryClient();
  const { selected, allMatching, setMany, setAllMatching, clear } = useSelection();
  const { users, filters, refetchUsers } = useDashboard();
  const [busy, setBusy] = useState(false);
  const [happOpen, setHappOpen] = useState(false);
  const [protoOpen, setProtoOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [newName, setNewName] = useState("");
  const [newLimit, setNewLimit] = useState("");
  const [limit, setLimit] = useState("");
  const groupsQuery = useQuery("groups-list", () => fetch("/groups"), { staleTime: 15000, retry: false });
  const groups: any[] = (groupsQuery.data as any)?.groups || [];

  if (selected.length === 0 && !allMatching) return null;

  const pageNames = users.users.map((u) => u.username);
  const pageAll = pageNames.length > 0 && pageNames.every((n) => selected.includes(n));
  const count = allMatching ? users.total : selected.length;

  const selection = () =>
    allMatching
      ? {
          select_matching: true,
          search: filters.search || undefined,
          status: filters.status || undefined,
          group_id: filters.group_id,
        }
      : { usernames: selected };

  const run = async (label: string, fn: () => Promise<any>) => {
    setBusy(true);
    try {
      await fn();
      toast({ status: "success", title: label, duration: 2500 });
      qc.invalidateQueries("groups-list");
      refetchUsers();
      clear();
    } catch (e) {
      toast({ status: "error", title: errorMessage(e), duration: 7000, isClosable: true });
    } finally {
      setBusy(false);
    }
  };

  const moveTo = (gid: number | null, name?: string) =>
    run(g("moved", "{{n}} users → {{g}}", { n: count, g: name || g("noGroupShort", "no group") }), () =>
      fetch("/groups/assign", {
        method: "POST",
        // a group with its own limit replaces the members' personal limits (otherwise the personal one would win silently)
        body: { ...selection(), target_group_id: gid, apply_protocols: true, clear_user_limits: true },
      })
    );

  const onGroupPick = (v: string) => {
    if (v === "") return;
    if (v === NEW) return setCreating(true);
    if (v === "0") return moveTo(null);
    const grp = groups.find((x) => String(x.id) === v);
    moveTo(Number(v), grp?.name);
  };

  const createGroup = () =>
    run(g("createdMoved", "Group “{{g}}” created, {{n}} users added", { g: newName.trim(), n: count }), async () => {
      const body: any = { name: newName.trim() };
      if (newLimit.trim() !== "") body.device_limit = Number(newLimit);
      const grp: any = await fetch("/groups", { method: "POST", body });
      await fetch("/groups/assign", { method: "POST", body: { ...selection(), target_group_id: grp.id, clear_user_limits: true } });
      setCreating(false);
      setNewName("");
      setNewLimit("");
    });

  const setDeviceLimit = (value: number | null) =>
    run(
      value === null
        ? g("limitCleared", "Limit reset to default for {{n}} users", { n: count })
        : g("limitSet2", "Limit {{v}} set for {{n}} users", { v: value === 0 ? "∞" : value, n: count }),
      () => fetch("/device-limit/bulk", { method: "POST", body: { ...selection(), action: "set_limit", device_limit: value } })
    );

  return (
    <Box
      data-testid="selection-bar"
      position="fixed"
      left={0}
      right={0}
      bottom={0}
      zIndex={1300}
      px={{ base: 3, md: 6 }}
      py={3}
      bg="var(--chakra-colors-chakra-body-bg)"
      borderTopWidth="1px"
      boxShadow="0 -6px 24px rgba(0,0,0,0.12)"
    >
      <HStack spacing={2} flexWrap="wrap" justify={{ base: "flex-start", md: "center" }} rowGap={2}>
        <HStack spacing={1}>
          <IconButton aria-label="clear" size="sm" variant="ghost" icon={<XMarkIcon width={16} />} onClick={clear} />
          <Text fontWeight="semibold" fontSize="sm" whiteSpace="nowrap">
            {allMatching ? g("allMatching", "All {{n}} matching", { n: users.total }) : g("nSelected", "{{n}} selected", { n: selected.length })}
          </Text>
          {pageAll && !allMatching && users.total > pageNames.length && (
            <Button size="xs" variant="link" colorScheme="primary" onClick={() => setAllMatching(true)}>
              {g("selectAll", "Select all {{n}}", { n: users.total })}
            </Button>
          )}
          {!pageAll && !allMatching && (
            <Button size="xs" variant="link" colorScheme="primary" onClick={() => setMany(pageNames, true)}>
              {g("selectPage", "Select page")}
            </Button>
          )}
        </HStack>

        {creating ? (
          <HStack spacing={2}>
            <Input size="sm" w="150px" autoFocus placeholder={g("groupName", "Group name")} value={newName} maxLength={64}
              onChange={(e) => setNewName(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && newName.trim() && createGroup()} />
            <Input size="sm" w="90px" type="number" min={0} placeholder={g("limitPh", "Limit")} value={newLimit}
              onChange={(e) => setNewLimit(e.target.value)} />
            <Button size="sm" colorScheme="primary" isLoading={busy} isDisabled={!newName.trim()} onClick={createGroup}>
              {g("create", "Create")}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setCreating(false)}>{g("cancel", "Cancel")}</Button>
          </HStack>
        ) : (
          <>
            <Select size="sm" w="auto" minW="150px" value="" isDisabled={busy} onChange={(e) => onGroupPick(e.target.value)} data-testid="bar-group">
              <option value="">{g("moveToGroup", "Move to group…")}</option>
              {groups.map((x) => (
                <option key={x.id} value={x.id}>{x.name}</option>
              ))}
              <option value="0">{g("noGroup", "— no group —")}</option>
              <option value={NEW}>{g("newGroup", "+ New group…")}</option>
            </Select>
            <HStack spacing={1}>
              <Input size="sm" w="80px" type="number" min={0} placeholder={g("limitPh", "Limit")} value={limit}
                onChange={(e) => setLimit(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && limit.trim() !== "" && setDeviceLimit(Number(limit))} data-testid="bar-limit" />
              <Button size="sm" isLoading={busy} isDisabled={limit.trim() === ""} onClick={() => setDeviceLimit(Number(limit))}>
                {g("setLimit", "Set limit")}
              </Button>
              <Menu>
                <MenuButton as={Button} size="sm" variant="outline">⋯</MenuButton>
                <MenuList zIndex={1500}>
                  <MenuItem onClick={() => setDeviceLimit(0)}>{g("unlimited", "Unlimited (∞)")}</MenuItem>
                  <MenuItem onClick={() => setDeviceLimit(null)}>{g("inheritLimit", "Back to default")}</MenuItem>
                </MenuList>
              </Menu>
            </HStack>
            <Button size="sm" variant="outline" colorScheme="primary" isDisabled={busy} onClick={() => setHappOpen(true)} data-testid="bar-happ">
              Happ
            </Button>
            <Button size="sm" variant="outline" colorScheme="primary" isDisabled={busy} onClick={() => setProtoOpen(true)} data-testid="bar-protocols">
              {g("protocolsBtn", "Protocols")}
            </Button>
          </>
        )}
      </HStack>
      <ProtocolsDialog
        isOpen={protoOpen}
        onClose={() => setProtoOpen(false)}
        selection={selection()}
        count={count}
        all={allMatching}
        onDone={() => {
          refetchUsers();
          clear();
        }}
      />
      <HappBulkDialog
        isOpen={happOpen}
        onClose={() => setHappOpen(false)}
        selection={selection()}
        count={count}
        all={allMatching}
        sampleName={allMatching ? pageNames[0] || "" : selected[0] || ""}
        onDone={() => {
          refetchUsers();
          clear();
        }}
      />
    </Box>
  );
};
