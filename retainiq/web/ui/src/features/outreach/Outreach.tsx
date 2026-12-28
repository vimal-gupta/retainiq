import { useState } from 'react'
import { useSession } from '../../app/session'
import { Seg } from '../../components/ui'
import { ReviewToolkit } from './ReviewToolkit'
import { Sequences } from './Sequences'
import { Templates } from './Templates'
import { ToSend } from './ToSend'

const SECTIONS = ['To send', 'Sequences', 'Templates', 'Review toolkit'] as const
type Section = (typeof SECTIONS)[number]

export default function Outreach() {
  const { can } = useSession()
  const [section, setSection] = useState<Section>('To send')
  return (
    <div className="scrollpanel">
      <div className="wrap wide">
        <div className="dhead"><h1>Outreach</h1><Seg label="Outreach sections" options={[...SECTIONS]} value={section} onChange={(s) => setSection(s as Section)} idPrefix="osec-" /></div>
        {section === 'To send' && <ToSend />}
        {section === 'Sequences' && <Sequences />}
        {section === 'Templates' && <Templates />}
        {section === 'Review toolkit' && <ReviewToolkit />}
        {!can('outreach.view') && null}
      </div>
    </div>
  )
}
