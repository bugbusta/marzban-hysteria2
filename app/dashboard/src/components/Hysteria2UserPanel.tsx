import {
  Alert,
  AlertIcon,
  Badge,
  Box,
  Button,
  Code,
  HStack,
  IconButton,
  SimpleGrid,
  Spinner,
  Text,
  Tooltip,
  useToast,
  VStack,
} from "@chakra-ui/react";
import {
  ArrowDownTrayIcon,
  ArrowPathIcon,
  ClipboardDocumentIcon,
  QrCodeIcon,
} from "@heroicons/react/24/outline";
import { useDashboard } from "contexts/DashboardContext";
import { FC, useState } from "react";
import { useTranslation } from "react-i18next";
import { useQuery } from "react-query";
import { fetch } from "service/http";
import { copyText } from "utils/copyText";
import { formatBytes } from "utils/formatByte";
import {
  generateErrorMessage,
  generateSuccessMessage,
} from "utils/toastHandler";

type Props = { username: string };

/**
 * Connection details of an existing user's Hysteria 2 credential. Every control talks to the backend:
 * link / stats / online state, QR, client-config download, credential revoke and kick.
 */
export const Hysteria2UserPanel: FC<Props> = ({ username }) => {
  const { t } = useTranslation();
  const toast = useToast();
  const { setQRCode, editUser, editingUser } = useDashboard();
  const [copied, setCopied] = useState<string | null>(null);
  const [manual, setManual] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);

  const key = ["hysteria2-user", username];
  const info = useQuery<any>(
    key,
    () => fetch(`/hysteria2/users/${encodeURIComponent(username)}`),
    { retry: false, refetchOnWindowFocus: false, refetchInterval: 15000 }
  );

  const act = async (name: string, fn: () => Promise<any>, ok?: string) => {
    setBusy(name);
    try {
      const r = await fn();
      if (ok) generateSuccessMessage(ok, toast);
      info.refetch();
      return r;
    } catch (e: any) {
      generateErrorMessage(e, toast);
    } finally {
      setBusy(null);
    }
  };

  const downloadConfig = async () => {
    setBusy("config");
    try {
      const yaml = await fetch<string>(
        `/hysteria2/users/${encodeURIComponent(username)}/client-config`,
        { responseType: "text" as any }
      );
      const url = URL.createObjectURL(new Blob([yaml], { type: "text/yaml" }));
      const a = document.createElement("a");
      a.href = url;
      a.download = `${username}-hysteria2.yaml`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e: any) {
      generateErrorMessage(e, toast);
    } finally {
      setBusy(null);
    }
  };

  if (info.isLoading)
    return (
      <HStack py={2}>
        <Spinner size="sm" />
      </HStack>
    );
  if (info.isError)
    return (
      <Alert status="warning" fontSize="xs" borderRadius="md">
        <AlertIcon />
        {t("hysteria2.user.unavailable")}
      </Alert>
    );

  const d = info.data;
  return (
    <VStack align="stretch" w="full" spacing={2} pb={2}>
      {!d.server_enabled && (
        <Alert status="warning" fontSize="xs" borderRadius="md" alignItems="flex-start">
          <AlertIcon />
          <Box>{t("hysteria2.user.serverOff")}</Box>
        </Alert>
      )}
      {d.server_enabled && d.server_running === false && (
        <Alert status="warning" fontSize="xs" borderRadius="md" alignItems="flex-start">
          <AlertIcon />
          <Box>{t("hysteria2.user.notRunning")}</Box>
        </Alert>
      )}
      <Text fontSize="sm">{t("hysteria2.user.link")}</Text>
      {d.links && d.links.length > 0 ? (
        <>
          {d.links.map((l: any) => (
            <VStack key={l.host_id} align="stretch" spacing={1}>
              {d.links.length > 1 && (
                <Text fontSize="xs" opacity={0.7}>
                  {l.name} · {l.address}:{l.port}
                </Text>
              )}
              <HStack alignItems="flex-start">
                <Code
                  fontSize="xs"
                  p={2}
                  borderRadius="md"
                  flex={1}
                  minW={0}
                  whiteSpace="normal"
                  wordBreak="break-all"
                  userSelect="all"
                  maxH="120px"
                  overflowY="auto"
                >
                  {l.link}
                </Code>
                <Tooltip label={copied === l.host_id ? t("usersTable.copied") : t("usersTable.copyLink")}>
                  <IconButton
                    aria-label="copy"
                    size="sm"
                    icon={<ClipboardDocumentIcon width={16} />}
                    onClick={async () => {
                      const ok = await copyText(l.link);
                      setManual(!ok);
                      if (ok) {
                        setCopied(l.host_id);
                        setTimeout(() => setCopied(null), 1200);
                      }
                    }}
                  />
                </Tooltip>
                <Tooltip label="QR">
                  <IconButton
                    aria-label="qr"
                    size="sm"
                    icon={<QrCodeIcon width={16} />}
                    onClick={() => setQRCode([l.link])}
                  />
                </Tooltip>
              </HStack>
            </VStack>
          ))}
          {manual && (
            <Alert status="info" fontSize="xs" borderRadius="md">
              <AlertIcon />
              {t("hysteria2.user.copyManual")}
            </Alert>
          )}
        </>
      ) : (
        <Alert status="warning" fontSize="xs" borderRadius="md" alignItems="flex-start">
          <AlertIcon />
          <Box>{t("hysteria2.user.noHost")}</Box>
        </Alert>
      )}

      <SimpleGrid columns={{ base: 2, md: 4 }} spacing={2} fontSize="xs">
        <Box>
          <Text opacity={0.7}>{t("hysteria2.user.upload")}</Text>
          <Text fontWeight="medium">{formatBytes(d.upload)}</Text>
        </Box>
        <Box>
          <Text opacity={0.7}>{t("hysteria2.user.download")}</Text>
          <Text fontWeight="medium">{formatBytes(d.download)}</Text>
        </Box>
        <Box>
          <Text opacity={0.7}>{t("hysteria2.user.total")}</Text>
          <Text fontWeight="medium">{formatBytes(d.total)}</Text>
        </Box>
        <Box>
          <Text opacity={0.7}>{t("hysteria2.user.online")}</Text>
          <Badge colorScheme={d.online_connections > 0 ? "green" : "gray"}>
            {d.online_connections > 0
              ? t("hysteria2.user.devices", { count: d.online_connections })
              : t("hysteria2.user.offline")}
          </Badge>
        </Box>
      </SimpleGrid>
      <Text fontSize="xs" opacity={0.7}>
        {t("hysteria2.user.lastActivity")}:{" "}
        {d.last_activity ? new Date(d.last_activity).toLocaleString() : "—"}
      </Text>

      <HStack flexWrap="wrap" rowGap={2}>
        <Button
          size="xs"
          leftIcon={<ArrowDownTrayIcon width={14} />}
          isLoading={busy === "config"}
          onClick={downloadConfig}
        >
          {t("hysteria2.user.clientConfig")}
        </Button>
        <Button
          size="xs"
          leftIcon={<ArrowPathIcon width={14} />}
          isLoading={busy === "revoke"}
          onClick={() => {
            if (!window.confirm(t("hysteria2.user.revokeConfirm") as string))
              return;
            act(
              "revoke",
              () =>
                fetch(`/hysteria2/users/${encodeURIComponent(username)}/revoke`, {
                  method: "POST",
                }),
              t("hysteria2.toast.revoked") as string
            ).then(async (r: any) => {
              if (!r) return;
              // the edit form still holds the old secret: saving it would bring the revoked one back
              const user: any = await fetch(`/user/${encodeURIComponent(username)}`).catch(() => null);
              if (user && useDashboard.getState().editingUser?.username === username)
                useDashboard.setState({ editingUser: user });
              useDashboard.getState().refetchUsers();
            });
          }}
        >
          {t("hysteria2.user.revoke")}
        </Button>
        <Button
          size="xs"
          colorScheme="orange"
          variant="outline"
          isLoading={busy === "kick"}
          isDisabled={!d.online_connections}
          onClick={() =>
            act(
              "kick",
              () =>
                fetch(`/hysteria2/users/${encodeURIComponent(username)}/kick`, {
                  method: "POST",
                }),
              t("hysteria2.toast.kicked") as string
            )
          }
        >
          {t("hysteria2.kick")}
        </Button>
      </HStack>
      <Text fontSize="2xs" opacity={0.6}>
        {t("hysteria2.user.kickNote")}
      </Text>
    </VStack>
  );
};
