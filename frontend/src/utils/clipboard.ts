/**
 * Copy text to the clipboard, working in non-secure contexts.
 *
 * `navigator.clipboard` is undefined on plain http (anything other than
 * localhost), which is how Snoomp is served in native-Windows mode on a LAN
 * IP. Reading `.writeText` off undefined throws synchronously, so every call
 * site must go through this helper rather than touching the API directly.
 * Falls back to the execCommand path, which has no secure-context requirement.
 */
export async function copyToClipboard(text: string): Promise<boolean> {
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // fall through to the legacy path
    }
  }

  try {
    const el = document.createElement('textarea');
    el.value = text;
    el.setAttribute('readonly', '');
    el.style.position = 'fixed';
    el.style.top = '-9999px';
    // Behind an open dialog nothing can be selected.
    const parent = [...document.querySelectorAll('dialog[open]')].pop() ?? document.body;
    parent.appendChild(el);
    el.select();
    const ok = document.execCommand('copy');
    parent.removeChild(el);
    return ok;
  } catch {
    return false;
  }
}
