import { fetch } from "service/http";
import { create } from "zustand";

export type H2Host = Record<string, any>;

/** Pending certificate work: the card shows progress while one of these phases is active. */
export const H2_BUSY_PHASES = ["queued", "checking", "probing", "issuing"];

export const hostsErrorMessage = (e: any): string => {
  const d = e?.response?._data?.detail;
  if (typeof d === "string") return d.replace(/^acme_preflight:\s*/, "");
  if (Array.isArray(d))
    return d
      .map((x: any) =>
        typeof x === "string" ? x : `${x.message || ""}${x.path ? ` (${x.path})` : ""}`
      )
      .join("; ");
  return e?.message || "Request failed";
};

const randomHex = (n = 8) =>
  Array.from({ length: n }, () => Math.floor(Math.random() * 16).toString(16)).join("");

export const randomPassword = (len = 20) => {
  const abc = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789";
  const bytes = new Uint8Array(len);
  window.crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => abc[b % abc.length]).join("");
};

/** Exact copy: same address, port, certificate and server settings (only the id is new). */
export const duplicateHost = (h: H2Host): H2Host => {
  const copy = JSON.parse(JSON.stringify(h));
  copy.id = randomHex();
  delete copy.running;
  delete copy.provision;
  delete copy.tls_health;
  return copy;
};

export const newHost = (hosts: H2Host[], addressHint?: string | null): H2Host => {
  const used = new Set(hosts.map((h) => Number(h.server_port || h.port || 8443)));
  let port = 8443;
  while (used.has(port)) port += 1;
  return {
    id: randomHex(),
    remark: "{USERNAME} [Hysteria2]",
    address: addressHint || "",
    port,
    server_port: null,
    sni: "",
    allow_insecure: false,
    is_disabled: false,
    tls_mode: "auto",
    acme_email: "",
    obfs: { type: "salamander", password: randomPassword() },
    masquerade: { type: "none" },
    bandwidth: { up: "", down: "", ignore_client_bandwidth: false },
  };
};

type Store = {
  hosts: H2Host[];
  loaded: boolean;
  available: boolean;
  dirty: boolean;
  saving: boolean;
  hint: string | null;
  load: () => Promise<void>;
  refresh: () => Promise<void>;
  edit: (fn: (hosts: H2Host[]) => H2Host[]) => void;
  save: () => Promise<void>;
  check: (id: string) => Promise<void>;
};

const COMPUTED = ["running", "provision", "tls_health", "effective_tls", "listen_port", "client_port"];

export const useHysteria2Hosts = create<Store>((set, get) => ({
  hosts: [],
  loaded: false,
  available: true,
  dirty: false,
  saving: false,
  hint: null,
  load: async () => {
    try {
      const r = await fetch("/hysteria2/hosts", { query: { hint: true } });
      set({ hosts: r.hosts, loaded: true, available: true, dirty: false, hint: r.public_ip_hint || null });
    } catch (e: any) {
      set({ loaded: true, available: false });
    }
  },
  // silent: pulls live state (running, certificate progress) without touching what the operator is typing
  refresh: async () => {
    try {
      const r = await fetch("/hysteria2/hosts");
      if (!get().dirty) return set({ hosts: r.hosts });
      const byId: Record<string, H2Host> = {};
      r.hosts.forEach((h: H2Host) => (byId[h.id] = h));
      set({
        hosts: get().hosts.map((h) => {
          const live = byId[h.id];
          if (!live) return h;
          const merged = { ...h };
          COMPUTED.forEach((k) => (merged[k] = live[k]));
          return merged;
        }),
      });
    } catch (e) {
      /* next tick */
    }
  },
  edit: (fn) => set({ hosts: fn(get().hosts), dirty: true }),
  save: async () => {
    if (!get().dirty) return;
    set({ saving: true });
    try {
      const r = await fetch("/hysteria2/hosts", { method: "PUT", body: { hosts: get().hosts } });
      set({ hosts: r.hosts, dirty: false });
    } finally {
      set({ saving: false });
    }
  },
  check: async (id) => {
    const r = await fetch(`/hysteria2/hosts/${encodeURIComponent(id)}/check`, { method: "POST" });
    if (!get().dirty) set({ hosts: r.hosts });
  },
}));
