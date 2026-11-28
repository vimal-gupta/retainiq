import type { ReactNode } from 'react'
import { useSession } from '../../app/session'
import { KBtn } from '../../components/kit'
import { AgentCard } from './AgentCard'
import { ImportCard } from './ImportCard'
import { ProvidersCard } from './ProvidersCard'
import { TeamCard } from './TeamCard'
import { TreatmentsCard } from './TreatmentsCard'
import { WhatsAppCard } from './WhatsAppCard'

interface Item { id: string; label: string; show: boolean; el: ReactNode }

export default function Settings() {
  const { can } = useSession()
  const groups: { name: string; items: Item[] }[] = [
    { name: 'Clinic', items: [
      { id: 'trcard', label: 'Treatments', show: can('clinic.catalog'), el: <TreatmentsCard /> },
      { id: 'provcard', label: 'Providers', show: can('providers.manage'), el: <ProvidersCard /> },
    ] },
    { name: 'Messaging', items: [
      { id: 'wacard', label: 'WhatsApp', show: can('channels.manage'), el: <WhatsAppCard /> },
      { id: 'agentcard', label: 'Assistant', show: can('channels.manage'), el: <AgentCard /> },
    ] },
    { name: 'People', items: [{ id: 'teamcard', label: 'Team', show: can('users.manage'), el: <TeamCard /> }] },
    { name: 'Data', items: [{ id: 'importcard', label: 'Import', show: can('import.run'), el: <ImportCard /> }] },
  ].map((g) => ({ ...g, items: g.items.filter((i) => i.show) })).filter((g) => g.items.length)
  const all = groups.flatMap((g) => g.items)
  const jump = (id: string) => document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' })

  return (
    <div className="scrollpanel" id="sp">
      <div className="wrap !max-w-3xl">
        <div>
          <h1 className="text-xl font-bold tracking-tight">Settings</h1>
          <p className="text-[13px] text-muted">Your clinic, messaging, team and data.</p>
        </div>
        {all.length > 1 && (
          <nav aria-label="Settings sections" className="sticky top-0 z-10 -mx-1 flex gap-1.5 overflow-x-auto px-1 py-2" style={{ background: 'var(--bg)' }}>
            {all.map((i) => <KBtn key={i.id} variant="outline" onClick={() => jump(i.id)}>{i.label}</KBtn>)}
          </nav>
        )}
        {groups.map((g) => (
          <section key={g.name} aria-label={g.name} className="flex flex-col gap-3.5">
            <h2 className="px-1 text-[11px] font-bold uppercase tracking-wider text-muted">{g.name}</h2>
            {g.items.map((i) => <div key={i.id} className="contents">{i.el}</div>)}
          </section>
        ))}
      </div>
    </div>
  )
}
