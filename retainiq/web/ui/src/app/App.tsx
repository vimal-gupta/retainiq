import { AppProvider, useApp, type Tab } from './AppContext'
import { TopBar } from './TopBar'
import { SessionProvider, useSession } from './session'
import { ToastProvider } from '../components/Toast'
import { TipProvider } from '../components/Tooltip'
import { ClinicChooser, LoginScreen, PasswordDialog } from '../features/auth/Auth'
import Dashboard from '../features/dashboard/Dashboard'
import Ask from '../features/ask/Ask'
import Inbox from '../features/inbox/Inbox'
import Outreach from '../features/outreach/Outreach'
import Entry from '../features/entry/Entry'
import Patients from '../features/patients/Patients'
import Settings from '../features/settings/Settings'
import Admin from '../features/admin/Admin'

const PANELS: Record<Tab, () => React.JSX.Element> = { dash: Dashboard, inbox: Inbox, outreach: Outreach, ask: Ask, entry: Entry, patients: Patients, settings: Settings, admin: Admin }

function Workspace() {
  const { tab, allowedTabs } = useApp()
  return (
    <>
      <TopBar />
      {/* Panels stay mounted so a half-filled entry form or an Ask conversation survives a tab switch. */}
      {allowedTabs.map((t) => {
        const Panel = PANELS[t]
        return <section key={t} id={'s-' + t} className="panel" hidden={t !== tab}><Panel /></section>
      })}
    </>
  )
}

function Gate() {
  const { phase, epoch } = useSession()
  if (phase === 'loading') return null
  if (phase === 'anon') return <LoginScreen />
  if (phase === 'forcedpw') return <PasswordDialog open forced onClose={() => {}} />
  if (phase === 'chooser') return <ClinicChooser />
  return <AppProvider key={epoch}><Workspace /></AppProvider>   // keyed: a new session or clinic starts from a clean slate
}

export default function App() {
  return <SessionProvider><ToastProvider><TipProvider><Gate /></TipProvider></ToastProvider></SessionProvider>
}
