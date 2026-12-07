import { useEffect, type ReactNode } from 'react';

interface Props {
  /** sm=440 / md=560 / 不传=680 */
  size?: 'sm' | 'md';
  onClose: () => void;
  children: ReactNode;
}

export default function Modal({ size, onClose, children }: Props) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented) return;
      if (e.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);

  return (
    <div
      className="overlay on"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className={size ? `modal ${size}` : 'modal'} role="dialog" aria-modal="true">
        {children}
      </div>
    </div>
  );
}
