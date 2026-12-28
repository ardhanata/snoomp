import { useEffect } from 'react';

export type ThemePresetId = 'default' | 'noc-dark' | 'slate' | 'emerald' | 'high-contrast';

export interface ThemePreset {
  id: ThemePresetId;
  label: string;
  description: string;
  swatches: {
    surface: string;
    accent: string;
    up: string;
  };
  darkPanel: string;
  lightPanel: string;
}

export const THEME_PRESETS: ThemePreset[] = [
  {
    id: 'default',
    label: 'Default',
    description: 'Deep navy monitoring surface with balanced blue accents.',
    swatches: { surface: '#101a2b', accent: '#2563eb', up: '#4ac26b' },
    darkPanel: '#101a2b',
    lightPanel: '#ffffff',
  },
  {
    id: 'noc-dark',
    label: 'NOC Dark',
    description: 'Near-black wallboard surface built for 24/7 operations rooms.',
    swatches: { surface: '#0d111a', accent: '#0369a1', up: '#22c55e' },
    darkPanel: '#0d111a',
    lightPanel: '#ffffff',
  },
  {
    id: 'slate',
    label: 'Slate',
    description: 'Neutral cool-grey canvas with crisp indigo highlights.',
    swatches: { surface: '#1e293b', accent: '#4f46e5', up: '#34d399' },
    darkPanel: '#1e293b',
    lightPanel: '#ffffff',
  },
  {
    id: 'emerald',
    label: 'Emerald',
    description: 'Low-glare forest surface tuned for long shift readability.',
    swatches: { surface: '#0d1f19', accent: '#047857', up: '#4ade80' },
    darkPanel: '#0d1f19',
    lightPanel: '#ffffff',
  },
  {
    id: 'high-contrast',
    label: 'High Contrast',
    description: 'Pure black or white surfaces with maximum border and text separation.',
    swatches: { surface: '#0a0a0a', accent: '#1d4ed8', up: '#4ade80' },
    darkPanel: '#0a0a0a',
    lightPanel: '#ffffff',
  },
];

const HEX_RE = /^#[0-9a-fA-F]{6}$/;
const SAFE_DATA_LOGO_RE = /^data:image\/(png|webp);base64,[A-Za-z0-9+/=]+$/i;

export function hexToRgb(hex: string): [number, number, number] | null {
  if (typeof hex !== 'string') return null;
  const trimmed = hex.trim();
  if (!HEX_RE.test(trimmed)) return null;
  return [
    parseInt(trimmed.slice(1, 3), 16),
    parseInt(trimmed.slice(3, 5), 16),
    parseInt(trimmed.slice(5, 7), 16),
  ];
}

function rgbToHex(r: number, g: number, b: number): string {
  const clamp = (v: number) => Math.max(0, Math.min(255, Math.round(v)));
  return `#${clamp(r).toString(16).padStart(2, '0')}${clamp(g).toString(16).padStart(2, '0')}${clamp(b).toString(16).padStart(2, '0')}`;
}

function relativeLuminance(rgb: [number, number, number]): number {
  const channel = (v: number) => {
    const s = v / 255;
    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
  };
  return 0.2126 * channel(rgb[0]) + 0.7152 * channel(rgb[1]) + 0.0722 * channel(rgb[2]);
}

export function contrastRatio(hexA: string, hexB: string): number {
  const rgbA = hexToRgb(hexA);
  const rgbB = hexToRgb(hexB);
  if (!rgbA || !rgbB) return 1;
  const lumA = relativeLuminance(rgbA);
  const lumB = relativeLuminance(rgbB);
  const lighter = Math.max(lumA, lumB);
  const darker = Math.min(lumA, lumB);
  return (lighter + 0.05) / (darker + 0.05);
}

export function ensureContrastText(fgHex: string, bgHex: string, minRatio = 4.5): string {
  const fg = hexToRgb(fgHex);
  const bg = hexToRgb(bgHex);
  if (!fg || !bg) return fgHex;
  if (contrastRatio(fgHex, bgHex) >= minRatio) return fgHex.toLowerCase();

  const darken = relativeLuminance(bg) > 0.5;
  const target = darken ? 0 : 255;
  let [r, g, b] = fg;
  for (let i = 0; i < 40; i++) {
    r = r + (target - r) * 0.1;
    g = g + (target - g) * 0.1;
    b = b + (target - b) * 0.1;
    const candidate = rgbToHex(r, g, b);
    if (contrastRatio(candidate, bgHex) >= minRatio) return candidate;
  }
  return darken ? '#000000' : '#ffffff';
}

export function pickReadableOnColor(bgHex: string): string {
  if (contrastRatio('#ffffff', bgHex) >= 4.5) return '#ffffff';
  return contrastRatio('#08101d', bgHex) >= contrastRatio('#ffffff', bgHex) ? '#08101d' : '#ffffff';
}

export interface UserThemeOverride {
  preset: '' | ThemePresetId;
  bg: string;
  panel: string;
  accent: string;
  up: string;
  down: string;
  warn: string;
}

export const EMPTY_USER_THEME: UserThemeOverride = {
  preset: '',
  bg: '',
  panel: '',
  accent: '',
  up: '',
  down: '',
  warn: '',
};

const USER_THEME_KEY = 'snoomp_user_theme_v1';

function sanitizeHexField(val: unknown): string {
  if (typeof val !== 'string') return '';
  const trimmed = val.trim().toLowerCase();
  return HEX_RE.test(trimmed) ? trimmed : '';
}

export function readUserTheme(): UserThemeOverride {
  try {
    const raw = localStorage.getItem(USER_THEME_KEY);
    if (!raw) return { ...EMPTY_USER_THEME };
    const parsed = JSON.parse(raw);
    const presetRaw = typeof parsed?.preset === 'string' ? parsed.preset.trim().toLowerCase() : '';
    const preset = THEME_PRESETS.some(p => p.id === presetRaw) ? (presetRaw as ThemePresetId) : '';
    return {
      preset,
      bg: sanitizeHexField(parsed?.bg),
      panel: sanitizeHexField(parsed?.panel),
      accent: sanitizeHexField(parsed?.accent),
      up: sanitizeHexField(parsed?.up),
      down: sanitizeHexField(parsed?.down),
      warn: sanitizeHexField(parsed?.warn),
    };
  } catch {
    return { ...EMPTY_USER_THEME };
  }
}

export function saveUserTheme(next: UserThemeOverride): void {
  try {
    localStorage.setItem(USER_THEME_KEY, JSON.stringify({
      preset: next.preset && THEME_PRESETS.some(p => p.id === next.preset) ? next.preset : '',
      bg: sanitizeHexField(next.bg),
      panel: sanitizeHexField(next.panel),
      accent: sanitizeHexField(next.accent),
      up: sanitizeHexField(next.up),
      down: sanitizeHexField(next.down),
      warn: sanitizeHexField(next.warn),
    }));
  } catch {
    // Storage may be unavailable in restricted contexts.
  }
}

function deriveSecondaryPanel(panelHex: string): string {
  const rgb = hexToRgb(panelHex);
  if (!rgb) return panelHex;
  const isDarkPanel = relativeLuminance(rgb) < 0.35;
  const [r, g, b] = rgb;
  if (isDarkPanel) {
    return rgbToHex(r + (255 - r) * 0.08, g + (255 - g) * 0.08, b + (255 - b) * 0.08);
  }
  return rgbToHex(r * 0.94, g * 0.94, b * 0.94);
}

export function isSafeLogoUrl(url?: string | null): string | null {
  if (typeof url !== 'string') return null;
  const trimmed = url.trim();
  if (!trimmed || /[\r\n\0]/.test(trimmed)) return null;
  if (trimmed.toLowerCase().startsWith('data:')) {
    return SAFE_DATA_LOGO_RE.test(trimmed) ? trimmed : null;
  }
  const hasSvgExt = (path: string) => path.split(/[?#]/, 1)[0].toLowerCase().endsWith('.svg');
  if (trimmed.startsWith('/') && !trimmed.startsWith('//')) {
    return hasSvgExt(trimmed) ? null : trimmed;
  }
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') return null;
    if (hasSvgExt(parsed.pathname)) return null;
    return trimmed;
  } catch {
    return null;
  }
}

export interface AppearanceTokenInput {
  theme_preset?: string;
  accent_color?: string;
  up_color?: string;
  down_color?: string;
  warn_color?: string;
}

export function getPresetPanelColor(presetId?: string, currentTheme?: string): string {
  const isLight = (currentTheme || document.documentElement.getAttribute('data-theme')) === 'light';
  const preset = THEME_PRESETS.find(p => p.id === presetId) ?? THEME_PRESETS[0];
  return isLight ? preset.lightPanel : preset.darkPanel;
}

export function applyAppearanceTokens(
  appearance?: AppearanceTokenInput | null,
  currentTheme?: string,
  userTheme?: UserThemeOverride | null,
) {
  const root = document.documentElement;
  const presetRaw = (userTheme?.preset || appearance?.theme_preset || 'default').trim().toLowerCase();
  const validPreset = THEME_PRESETS.some(p => p.id === presetRaw) ? presetRaw : 'default';

  if (validPreset === 'default') {
    root.removeAttribute('data-preset');
  } else {
    root.setAttribute('data-preset', validPreset);
  }

  const isLight = (currentTheme || root.getAttribute('data-theme')) === 'light';

  const bgHex = userTheme?.bg ? sanitizeHexField(userTheme.bg) : '';
  if (bgHex) {
    root.style.setProperty('--bg', bgHex);
  } else {
    root.style.removeProperty('--bg');
  }

  const userPanelHex = userTheme?.panel ? sanitizeHexField(userTheme.panel) : '';
  if (userPanelHex) {
    const panelRgb = hexToRgb(userPanelHex)!;
    const darkSurface = relativeLuminance(panelRgb) < 0.35;
    root.style.setProperty('--panel', userPanelHex);
    root.style.setProperty('--panel2', deriveSecondaryPanel(userPanelHex));
    root.style.setProperty('--text', darkSurface ? '#f1f5f9' : '#08101d');
    root.style.setProperty('--muted', ensureContrastText(darkSurface ? '#94a3b8' : '#4a5468', userPanelHex, 4.5));
  } else {
    root.style.removeProperty('--panel');
    root.style.removeProperty('--panel2');
    root.style.removeProperty('--text');
    root.style.removeProperty('--muted');
  }

  const computedPanel = typeof window !== 'undefined' && typeof window.getComputedStyle === 'function'
    ? window.getComputedStyle(root).getPropertyValue('--panel').trim()
    : '';
  const panelHex = userPanelHex || (hexToRgb(computedPanel) ? computedPanel : getPresetPanelColor(validPreset, isLight ? 'light' : 'dark'));

  const effectiveAccent = (userTheme?.accent && hexToRgb(userTheme.accent))
    ? userTheme.accent
    : (appearance?.accent_color || '');
  const accentRgb = effectiveAccent ? hexToRgb(effectiveAccent) : null;
  if (accentRgb && effectiveAccent) {
    const hex = effectiveAccent.trim().toLowerCase();
    const [r, g, b] = accentRgb;
    root.style.setProperty('--accent', hex);
    root.style.setProperty('--accent-text', ensureContrastText(hex, panelHex, 4.5));
    root.style.setProperty('--accent-rgb', `${r}, ${g}, ${b}`);
    root.style.setProperty('--accent-dim', `rgba(${r}, ${g}, ${b}, ${isLight ? 0.08 : 0.14})`);
    root.style.setProperty('--accent-glow', 'transparent');
    root.style.setProperty('--btn-primary-text', pickReadableOnColor(hex));
  } else {
    root.style.removeProperty('--accent');
    root.style.removeProperty('--accent-text');
    root.style.removeProperty('--accent-rgb');
    root.style.removeProperty('--accent-dim');
    root.style.removeProperty('--accent-glow');
    root.style.removeProperty('--btn-primary-text');
  }

  const statusTokens: [keyof Pick<UserThemeOverride, 'up' | 'down' | 'warn'>, keyof Pick<AppearanceTokenInput, 'up_color' | 'down_color' | 'warn_color'>, string, string][] = [
    ['up', 'up_color', '--up', '--up-rgb'],
    ['down', 'down_color', '--down', '--down-rgb'],
    ['warn', 'warn_color', '--warn', '--warn-rgb'],
  ];
  for (const [userKey, appKey, varName, rgbVarName] of statusTokens) {
    const raw = (userTheme?.[userKey] && hexToRgb(userTheme[userKey]))
      ? userTheme[userKey]
      : (appearance?.[appKey] || '');
    const rgb = hexToRgb(raw);
    if (rgb) {
      const adjusted = ensureContrastText(raw.trim().toLowerCase(), panelHex, 4.5);
      const adjustedRgb = hexToRgb(adjusted) ?? rgb;
      root.style.setProperty(varName, adjusted);
      root.style.setProperty(rgbVarName, `${adjustedRgb[0]}, ${adjustedRgb[1]}, ${adjustedRgb[2]}`);
    } else {
      root.style.removeProperty(varName);
      root.style.removeProperty(rgbVarName);
    }
  }
}

/** Sets personal accent colours. The default accent leaves theme/preset tokens intact. */
export function applyAccent(color: string, currentTheme?: string) {
  const root = document.documentElement;
  const isLight = (currentTheme || root.getAttribute('data-theme')) === 'light';
  const normalized = (color || '').trim().toLowerCase();
  if (!normalized || normalized === '#2563eb' || normalized === '#3b82f6' || !hexToRgb(normalized)) {
    root.style.removeProperty('--accent');
    root.style.removeProperty('--accent-text');
    root.style.removeProperty('--accent-rgb');
    root.style.removeProperty('--accent-glow');
    root.style.removeProperty('--accent-dim');
    root.style.removeProperty('--btn-primary-text');
    return;
  }
  const rgb = hexToRgb(normalized)!;
  const computedPanel = typeof window !== 'undefined' && typeof window.getComputedStyle === 'function'
    ? window.getComputedStyle(root).getPropertyValue('--panel').trim()
    : '';
  const panelHex = hexToRgb(computedPanel) ? computedPanel : getPresetPanelColor(root.getAttribute('data-preset') || 'default', isLight ? 'light' : 'dark');

  root.style.setProperty('--accent', normalized);
  root.style.setProperty('--accent-text', ensureContrastText(normalized, panelHex, 4.5));
  root.style.setProperty('--accent-rgb', `${rgb[0]}, ${rgb[1]}, ${rgb[2]}`);
  root.style.setProperty('--accent-glow', 'transparent');
  root.style.setProperty('--accent-dim', `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${isLight ? 0.08 : 0.12})`);
  root.style.setProperty('--btn-primary-text', pickReadableOnColor(normalized));
}

/**
 * Removes the page colours of index.html while the page prints. They are inline to avoid a flash of the
 * wrong theme, and in the dark theme they print a black frame.
 */
export function usePrintSurface() {
  useEffect(() => {
    const root = document.documentElement;
    let saved: { bg: string; color: string } | null = null;

    const before = () => {
      saved = { bg: root.style.backgroundColor, color: root.style.color };
      root.style.removeProperty('background-color');
      root.style.removeProperty('color');
    };
    const after = () => {
      if (!saved) return;
      if (saved.bg) root.style.backgroundColor = saved.bg;
      if (saved.color) root.style.color = saved.color;
      saved = null;
    };

    window.addEventListener('beforeprint', before);
    window.addEventListener('afterprint', after);
    return () => {
      window.removeEventListener('beforeprint', before);
      window.removeEventListener('afterprint', after);
      after();
    };
  }, []);
}
