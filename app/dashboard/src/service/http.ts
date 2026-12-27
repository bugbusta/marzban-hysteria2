import { FetchOptions, $fetch as ohMyFetch } from "ofetch";
import { getAuthToken } from "utils/authStorage";

export const $fetch = ohMyFetch.create({
  baseURL: import.meta.env.VITE_BASE_API,
});

export const fetcher = <T = any>(
  url: string,
  ops: FetchOptions<"json"> = {}
) => {
  // A read that never answers (dropped mobile / remote link) must not freeze a card forever: give up after 30 s so the
  // query layer can retry. Writes and long jobs (update, backup, certificates) are left without a client-side limit.
  if (ops.timeout === undefined && (!ops.method || String(ops.method).toUpperCase() === "GET")) ops.timeout = 30000;
  const token = getAuthToken();
  if (token) {
    ops["headers"] = {
      ...(ops?.headers || {}),
      Authorization: `Bearer ${getAuthToken()}`,
    };
  }
  return $fetch<T>(url, ops);
};

export const fetch = fetcher;
