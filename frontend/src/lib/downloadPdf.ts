// Reports require Bearer auth, so fetch as a blob instead of using <a href>.
// Uses Content-Disposition filename when present; fallback covers header-stripping proxies.

export interface DownloadResult {
  ok: boolean;
  filename?: string;
  error?: string;
}

function filenameFrom(header: string | null, fallback: string): string {
  if (!header) return fallback;
  const match = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(header);
  return match ? decodeURIComponent(match[1]) : fallback;
}

export async function downloadPdf(
  url: string,
  token: string | null,
  fallbackName = 'snoomp-report.pdf',
): Promise<DownloadResult> {
  try {
    const res = await fetch(url, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });

    if (!res.ok) {
      if (res.status === 401) return { ok: false, error: 'Your session ended. Sign in again.' };
      if (res.status === 404) return { ok: false, error: 'This monitor does not exist.' };
      return { ok: false, error: `The report is not ready (HTTP ${res.status}).` };
    }

    const blob = await res.blob();
    const filename = filenameFrom(res.headers.get('Content-Disposition'), fallbackName);

    const href = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = href;
    a.download = filename;
    a.style.display = 'none';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    // Delay revoke so the browser finishes starting the download.
    setTimeout(() => URL.revokeObjectURL(href), 10_000);

    return { ok: true, filename };
  } catch (err: any) {
    return { ok: false, error: err?.message || 'Snoomp cannot connect to the server.' };
  }
}
