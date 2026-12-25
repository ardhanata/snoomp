import type { ToastTone } from '../components/Toast';

export const API_URL: string = import.meta.env.VITE_API_URL || window.location.origin;
export const WS_URL: string = import.meta.env.VITE_WS_URL
  || `${window.location.protocol === 'https:' ? 'wss:' : 'ws:'}//${window.location.host}`;

/** Who is signed in, and how a part of the page speaks to them. */
export interface Session {
  token: string | null;
  role: string | null;
  signOut: () => void;
  toast: (text: string, tone?: ToastTone) => void;
}

export const authHeaders = (token: string | null) => ({ Authorization: `Bearer ${token}` });
export const jsonHeaders = (token: string | null) => ({ 'Content-Type': 'application/json', ...authHeaders(token) });

/** Tells the user why the server refused a request. A session that ended goes to the sign-in page. */
export async function reportRefusal(res: Response, text: string, { signOut, toast }: Session): Promise<void> {
  if (res.status === 401) {
    toast('Your session ended. Sign in again.', 'error');
    signOut();
    return;
  }
  const answer = await res.json().catch(() => ({}));
  toast(answer.detail || text, 'error');
}
