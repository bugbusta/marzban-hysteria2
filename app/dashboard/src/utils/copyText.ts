/**
 * Copy text to the clipboard in every context the dashboard runs in.
 *  1. async Clipboard API (needs a secure context: https or localhost)
 *  2. a temporary <textarea> + execCommand("copy"), appended INSIDE the open dialog: a modal's focus trap
 *     steals focus from anything outside it, which makes the legacy copy silently fail
 * Resolves false when both fail so the caller can show the text for manual selection.
 */
export const copyText = async (text: string): Promise<boolean> => {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fall through to the legacy path */
  }
  const host =
    (document.querySelector('[role="dialog"]') as HTMLElement | null) ||
    document.body;
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.cssText =
    "position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;font-size:16px";
  host.appendChild(area);
  const prev = document.activeElement as HTMLElement | null;
  try {
    area.focus();
    area.select();
    area.setSelectionRange(0, text.length);
    return document.execCommand("copy");
  } catch {
    return false;
  } finally {
    host.removeChild(area);
    prev?.focus?.();
  }
};
