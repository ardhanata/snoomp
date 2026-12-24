import React, { useEffect, useRef } from 'react';
import { CheckCircle, WarningCircle, X } from '@phosphor-icons/react';

export type ToastTone = 'success' | 'error';
export interface ToastMessage { text: string; tone: ToastTone; id: number }

/** Bottom right, above everything. A popover, because an open dialog covers all that is not in the top layer. */
export const Toast: React.FC<{ toast: ToastMessage; onClose: () => void }> = ({ toast, onClose }) => {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = box.current;
    if (!el || !('showPopover' in el)) return;
    el.setAttribute('popover', 'manual');
    el.showPopover();
  }, []);
  const Icon = toast.tone === 'error' ? WarningCircle : CheckCircle;
  return (
    <div ref={box} className={`toast is-${toast.tone}`} role={toast.tone === 'error' ? 'alert' : 'status'}>
      <Icon size={20} weight="fill" aria-hidden="true" />
      <span>{toast.text}</span>
      <button type="button" onClick={onClose} aria-label="Close message"><X size={16} aria-hidden="true" /></button>
    </div>
  );
};
