import { useEffect, useRef, type ReactNode } from 'react'

/**
 * A modal on the native <dialog> (focus trap, Esc, backdrop for free). Children mount only while open, so a dialog's form state resets
 * every time it opens. `forced` blocks Esc (the forced first-sign-in password change cannot be dismissed).
 */
export function Dialog({ open, onClose, forced, label, children }: { open: boolean; onClose: () => void; forced?: boolean; label?: string; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const d = ref.current
    if (!d) return
    if (open && !d.open) { if (d.showModal) d.showModal(); else d.setAttribute('open', '') }
    if (!open && d.open) { if (d.close) d.close(); else d.removeAttribute('open') }
  }, [open])
  return (
    <dialog ref={ref} className="dlg" aria-label={label}
      onCancel={(e) => { e.preventDefault(); if (!forced) onClose() }}>
      {open && children}
    </dialog>
  )
}
