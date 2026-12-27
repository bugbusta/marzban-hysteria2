/** One readable sentence out of any failed request (validation list, text, field map, network failure). */
export const errorMessage = (e: any): string => {
  const d = e?.response?._data?.detail;
  if (Array.isArray(d)) return d.map((x: any) => String(x?.msg ?? x?.message ?? x).replace(/^Value error,\s*/i, "")).join("; ");
  if (typeof d === "string") return d;
  if (d?.message) return String(d.message);
  if (d && typeof d === "object") return Object.entries(d).map(([k, v]) => `${k}: ${v}`).join("; ");
  return e?.message || "Request failed";
};
