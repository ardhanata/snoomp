import React, { useEffect, useRef } from 'react';
import { confirmAction } from './ConfirmDialog';

export interface DialogProps {
  isOpen: boolean;
  onClose: () => void;
  children: React.ReactNode;
  className?: string;
  style?: React.CSSProperties;
  'aria-labelledby'?: string;
  /** Ask before Escape closes a dialog in which something was filled in. */
  guardInput?: boolean;
}

export default function Dialog({ isOpen, onClose, children, className, style, 'aria-labelledby': ariaLabelledBy, guardInput = false }: DialogProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  // Restore focus to trigger element upon dialog close (WCAG 2.4.3)
  const lastActiveElementRef = useRef<HTMLElement | null>(null);
  const edited = useRef(false);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;

    if (isOpen) {
      edited.current = false;
      lastActiveElementRef.current = document.activeElement as HTMLElement | null;
      if (!dialog.open) {
        dialog.showModal();
        // Focus the first input or heading, avoiding the close button
        setTimeout(() => {
          const firstInput = dialog.querySelector('input:not([type="hidden"]), textarea, select');
          const firstHeading = dialog.querySelector('h1, h2, h3, h4');
          if (firstInput) {
            (firstInput as HTMLElement).focus();
          } else if (firstHeading) {
            firstHeading.setAttribute('tabIndex', '-1');
            (firstHeading as HTMLElement).style.outline = 'none';
            (firstHeading as HTMLElement).focus();
          }
        }, 0);
      }
    } else {
      if (dialog.open) {
        dialog.close();
      }
      const el = lastActiveElementRef.current;
      lastActiveElementRef.current = null;
      if (el && typeof el.focus === 'function' && el.isConnected) {
        requestAnimationFrame(() => {
          el.focus();
        });
      }
    }
  }, [isOpen]);

  // A dialog that is removed instead of closed.
  useEffect(() => () => {
    const opener = lastActiveElementRef.current;
    if (opener?.isConnected) requestAnimationFrame(() => opener.focus());
  }, []);

  const requestClose = async () => {
    if (guardInput && edited.current && !(await confirmAction({
      title: 'Discard what you entered?',
      body: 'The changes in this window have not been saved.',
      action: 'Discard changes',
    }))) return;
    onClose();
  };

  return (
    <dialog
      ref={dialogRef}
      className={className}
      style={{ margin: 'auto', ...style }}
      aria-labelledby={ariaLabelledBy}
      onInput={() => { edited.current = true; }}
      onKeyDown={event => {
        if (event.key !== 'Escape') return;
        // Handled here and not in onCancel: the browser closes the dialog on a second Escape without
        // asking. Stopped, because React also hands it to the dialog this one was opened from.
        event.preventDefault();
        event.stopPropagation();
        requestClose();
      }}
      onCancel={event => {
        event.preventDefault();
        event.stopPropagation();
        requestClose();
      }}
    >
      {isOpen && (
        <div style={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
          {children}
        </div>
      )}
    </dialog>
  );
}
