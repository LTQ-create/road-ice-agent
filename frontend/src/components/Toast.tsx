import { AnimatePresence, motion } from 'motion/react';
import { X } from 'lucide-react';
import type { ToastItem } from '../lib/useWatch';

export function Toast({ item, onClose }: { item: ToastItem | null; onClose: () => void }) {
  return (
    <AnimatePresence>
      {item && (
        <motion.div
          key={item.id}
          className={`toast toast-${item.tone}`}
          role="status"
          aria-live="polite"
          initial={{ opacity: 0, y: 14, scale: 0.96 }}
          animate={{ opacity: 1, y: 0, scale: 1 }}
          exit={{ opacity: 0, y: 10, scale: 0.96 }}
          transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
        >
          <span className="toast-dot" aria-hidden="true" />
          <span className="toast-text">{item.text}</span>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="关闭提示">
            <X size={14} />
          </button>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
