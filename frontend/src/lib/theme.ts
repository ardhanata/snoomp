import { useEffect } from 'react';

/** Sets the accent colours. The default accent has none, so that the tokens of the theme apply. */
export function applyAccent(color: string, currentTheme?: string) {
  const isLight = (currentTheme || document.documentElement.getAttribute('data-theme')) === 'light';
  if (!color || color.toLowerCase() === '#2563eb' || color.toLowerCase() === '#3b82f6') {
    document.documentElement.style.removeProperty('--accent');
    document.documentElement.style.removeProperty('--accent-text');
    document.documentElement.style.removeProperty('--accent-rgb');
    document.documentElement.style.removeProperty('--accent-glow');
    document.documentElement.style.removeProperty('--accent-dim');
    return;
  }
  const hex = color;
  const r = parseInt(hex.slice(1, 3), 16) || 37;
  const g = parseInt(hex.slice(3, 5), 16) || 99;
  const b = parseInt(hex.slice(5, 7), 16) || 235;

  let textHex = hex;
  if (isLight) {
    const textR = Math.round(r * 0.72);
    const textG = Math.round(g * 0.72);
    const textB = Math.round(b * 0.72);
    textHex = `#${textR.toString(16).padStart(2, '0')}${textG.toString(16).padStart(2, '0')}${textB.toString(16).padStart(2, '0')}`;
  } else {
    const textR = Math.min(255, Math.round(r * 1.35 + 40));
    const textG = Math.min(255, Math.round(g * 1.35 + 40));
    const textB = Math.min(255, Math.round(b * 1.35 + 40));
    textHex = `#${textR.toString(16).padStart(2, '0')}${textG.toString(16).padStart(2, '0')}${textB.toString(16).padStart(2, '0')}`;
  }

  document.documentElement.style.setProperty('--accent', hex);
  document.documentElement.style.setProperty('--accent-text', textHex);
  document.documentElement.style.setProperty('--accent-rgb', `${r}, ${g}, ${b}`);
  document.documentElement.style.setProperty('--accent-glow', `rgba(${r},${g},${b},0.2)`);
  document.documentElement.style.setProperty('--accent-dim', `rgba(${r},${g},${b},0.12)`);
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
