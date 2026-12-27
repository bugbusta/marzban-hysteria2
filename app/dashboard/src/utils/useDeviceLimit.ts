import { useQuery } from "react-query";
import { fetch } from "service/http";

export const DEVICE_LIMIT_SETTINGS_KEY = "device-limit-settings";

export type DeviceLimitSettings = {
  enabled: boolean;
  default_limit: number;
  allow_unlimited: boolean;
  max_limit: number;
  identification_mode: string;
  missing_hwid_policy: "allow" | "deny";
  count_by: "hwid" | "ip" | "hwid_then_ip";
  ip_window_hours: number;
  trusted_proxies: string[];
  registration_policy: "auto" | "admin_only";
  removal_policy: "manual" | "inactive_days";
  inactive_days: number;
  history_retention_days: number;
  user_management_enabled: boolean;
  admin_management_enabled: boolean;
  active_window_hours: number;
  rate_new_per_ip_per_min: number;
  rate_new_per_user_per_hour: number;
};

/** Cheap, shared (react-query cache) read of the global Device Limit settings. */
export const useDeviceLimitSettings = () =>
  useQuery<DeviceLimitSettings>(
    DEVICE_LIMIT_SETTINGS_KEY,
    () => fetch("/device-limit/settings"),
    { staleTime: 30000, retry: false, refetchOnWindowFocus: false }
  );
