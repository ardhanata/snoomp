export interface Access {
  apiUrl: string;
  token: string | null;
}

/** One JSON request. Throws an Error with the text of the server. */
export async function request({ apiUrl, token }: Access, method: string, path: string, body?: unknown): Promise<any> {
  let res: Response;
  try {
    res = await fetch(`${apiUrl}/api${path}`, {
      method,
      headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new Error('Snoomp cannot connect to the server. Try again.');
  }
  const data = res.status === 204 ? null : await res.json().catch(() => null);
  if (!res.ok) {
    const detail = data?.detail;
    throw new Error(typeof detail === 'string' ? detail : detail?.[0]?.msg?.replace(/^Value error, /, '') ?? `HTTP ${res.status}`);
  }
  return data;
}
