// Platform administration. Everything here is aggregate or master data: no clinic's patients, visits or messages are reachable.
import { useState } from 'react'
import { KSeg } from '../../components/kit'
import MasterData from './MasterData'
import { Signups } from './Signups'
import { BillingPanel } from './platform/BillingPanel'
import { PlatformControl } from './platform/PlatformControl'

const SECTIONS = ['Overview', 'Billing', 'Master data', 'Sign-ups'] as const
type Section = (typeof SECTIONS)[number]

export default function Admin() {
  const [section, setSection] = useState<Section>('Overview')
  // "Billing" in the tenants table jumps to Billing with that clinic in focus.
  const [focus, setFocus] = useState<string | null>(null)
  return (
    <div className="scrollpanel">
      <div className="wrap wide">
        <div className="dhead">
          <KSeg label="Platform sections" options={[...SECTIONS]} value={section} onChange={(s) => { setSection(s as Section); if (s !== 'Billing') setFocus(null) }} idPrefix="psec-" />
        </div>
        {section === 'Overview' && <PlatformControl onBilling={(slug) => { setFocus(slug); setSection('Billing') }} />}
        {section === 'Billing' && <BillingPanel focus={focus} onClearFocus={() => setFocus(null)} />}
        {section === 'Master data' && <MasterData />}
        {section === 'Sign-ups' && <Signups />}
      </div>
    </div>
  )
}
