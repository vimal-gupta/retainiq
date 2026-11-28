import type { LucideIcon } from 'lucide-react'
import type { ReactNode } from 'react'
import { CardHead, KCard } from '../../components/kit'

/** Block inside a settings card, separated from the one above by a hairline. */
export const SUB = 'flex flex-col gap-3 border-t border-border pt-3'

/** The shell every settings card shares: icon tile, short title and one-line subtitle, an optional status badge, then the body. Longer explanations go in `help`, closed by default. */
export function SettingsCard({ id, icon, title, sub, badge, help, children }: { id: string; icon: LucideIcon; title: ReactNode; sub?: ReactNode; badge?: ReactNode; help?: ReactNode; children: ReactNode }) {
  return (
    <KCard id={id} className="scroll-mt-16">
      <CardHead icon={icon} title={title} sub={sub} right={badge} />
      <div className="flex flex-col gap-3 px-4 pb-4">
        {children}
        {help && (
          <details className="text-xs text-muted">
            <summary className="cursor-pointer font-semibold">How this works</summary>
            <div className="mt-1.5 space-y-1.5 leading-relaxed">{help}</div>
          </details>
        )}
      </div>
    </KCard>
  )
}
