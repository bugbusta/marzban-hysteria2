import { Badge, Tooltip } from "@chakra-ui/react";
import { FC } from "react";
import { useTranslation } from "react-i18next";
import { User } from "types/User";
import { useDeviceLimitSettings } from "utils/useDeviceLimit";

/** "2/5" next to the status; orange when the user has reached the limit. Hidden while the feature is off. */
export const DeviceBadge: FC<{ user: User }> = ({ user }) => {
  const { t } = useTranslation();
  const { data } = useDeviceLimitSettings();
  if (!data?.enabled) return null;
  const count = user.device_count ?? 0;
  const limit = user.device_limit_effective ?? 0;
  const full = limit > 0 && count >= limit;
  return (
    <Tooltip
      label={`${t("deviceLimit.devices")}: ${count} / ${
        limit > 0 ? limit : t("deviceLimit.unlimited")
      } (${t(`deviceLimit.source.${user.device_limit_source || "default"}`)})`}
    >
      <Badge
        data-testid="device-badge"
        colorScheme={limit > 0 && count > limit ? "red" : full ? "orange" : count > 0 ? "green" : "gray"}
        variant="subtle"
        fontSize="xs"
        px={2}
        borderRadius="full"
        whiteSpace="nowrap"
      >
        📱 {count} / {limit > 0 ? limit : "∞"}
      </Badge>
    </Tooltip>
  );
};
