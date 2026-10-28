// Small presentational pieces on the shared CSS classes. Text is always rendered as text (React escapes it): patient notes and names are untrusted.
import type { ButtonHTMLAttributes, ReactNode } from 'react'

export const Badge = ({ cls, children }: { cls: string; children: ReactNode }) => <span className={'badge b-' + cls}>{children}</span>
export const Warn = ({ children }: { children?: ReactNode }) => <div className="warn" role="alert">{children}</div>
export const Meta = ({ children }: { children?: ReactNode }) => <div className="meta">{children}</div>
export const Empty = ({ children }: { children?: ReactNode }) => <div className="empty">{children}</div>
export const Card = ({ title, children, className = '' }: { title?: ReactNode; children: ReactNode; className?: string }) => (
  <div className={'card ' + className}>{title != null && <h2>{title}</h2>}{children}</div>
)
export const Btn = ({ ghost, sm, className = '', ...p }: ButtonHTMLAttributes<HTMLButtonElement> & { ghost?: boolean; sm?: boolean }) => (
  <button type="button" {...p} className={[ghost ? 'ghost' : '', sm ? 'sm' : '', className].filter(Boolean).join(' ') || undefined} />
)
/** Label + control + inline error, matching the form layout. `error` turns the label red. */
export const Field = ({ label, error, children, className }: { label: ReactNode; error?: string; children: ReactNode; className?: string }) => (
  <label className={[error ? 'bad' : '', className ?? ''].join(' ').trim() || undefined}>{label}{children}{error && <small>{error}</small>}</label>
)

/** A segmented control: one button per option, the chosen one pressed. */
export const Seg = ({ options, value, onChange, label, idPrefix = '' }: { options: string[]; value: string; onChange: (v: string) => void; label: string; idPrefix?: string }) => (
  <div className="seg" role="group" aria-label={label}>
    {options.map((o) => <button key={o} type="button" id={idPrefix + o.toLowerCase().replace(/\s+/g, '-')} className={o === value ? 'on' : ''} aria-pressed={o === value} onClick={() => onChange(o)}>{o}</button>)}
  </div>
)
