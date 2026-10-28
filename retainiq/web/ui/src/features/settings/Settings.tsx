import { useSession } from '../../app/session'
import { ImportCard } from './ImportCard'
import { ProvidersCard } from './ProvidersCard'
import { WhatsAppCard } from './WhatsAppCard'
import { TeamCard } from './TeamCard'
import { TreatmentsCard } from './TreatmentsCard'

export default function Settings() {
  const { can } = useSession()
  return (
    <div className="scrollpanel" id="sp">
      <div className="wrap">
        {can('clinic.catalog') && <TreatmentsCard />}
        {can('channels.manage') && <WhatsAppCard />}
        {can('providers.manage') && <ProvidersCard />}
        {can('users.manage') && <TeamCard />}
        {can('import.run') && <ImportCard />}
      </div>
    </div>
  )
}
