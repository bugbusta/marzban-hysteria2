import { Alert, Badge, Box, Flex, HStack, Switch, Text, useColorModeValue, useToast } from "@chakra-ui/react";
import { FC, useCallback, useEffect, useState } from "react";
import { fetch } from "service/http";
import { apiError, useGT } from "./gi18n";

/** Banner for the Happ dialogs: shows whether the Happ look is also written into the Google Drive files and lets a sudo admin
 *  turn that on/off. Saving a Happ dialog already asks the bot to refresh the Drive files (the panel does it on the server). */
export const HappDriveNotice: FC = () => {
  const { g } = useGT();
  const toast = useToast();
  const [on, setOn] = useState<boolean | null>(null);
  const [enabled, setEnabled] = useState(true);
  const bg = useColorModeValue("purple.50", "whiteAlpha.100");
  const load = useCallback(async () => {
    try { const r: any = await fetch("/google-api/settings"); setOn(!!r.settings.include_happ_headers); setEnabled(!!r.settings.enabled); }
    catch { setOn(null); }                     // not a sudo admin / old panel: stay hidden
  }, []);
  useEffect(() => { load(); }, [load]);
  if (on === null) return null;
  const flip = async (v: boolean) => {
    try { await fetch("/google-api/settings", { method: "PUT", body: { include_happ_headers: v } }); setOn(v); }
    catch (e) { toast({ status: "error", title: apiError(e) }); }
  };
  return (
    <Alert rounded="xl" bg={bg} borderWidth="1px" borderColor="purple.200" alignItems="center" fontSize="sm" mb={3}>
      <Flex w="full" justify="space-between" align="center" gap={3} wrap="wrap">
        <Box>
          <HStack><Text fontWeight="semibold">☁️ {g("happDriveTitle")}</Text>
            <Badge colorScheme={on && enabled ? "green" : "gray"}>{on && enabled ? g("on") : g("off")}</Badge></HStack>
          <Text fontSize="xs" opacity={0.75}>{on ? g("happDriveOn") : g("happDriveOff")} — {g("happDriveHint")}</Text>
        </Box>
        <HStack><Text fontSize="xs">{g("happDriveEnable")}</Text><Switch isChecked={on} onChange={(e) => flip(e.target.checked)} /></HStack>
      </Flex>
    </Alert>
  );
};
