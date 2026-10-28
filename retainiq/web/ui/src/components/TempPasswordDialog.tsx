import { Dialog } from './Dialog'
import { useToast } from './Toast'
import { Meta } from './ui'

/** Shows a one-time temporary password. `password` null means closed; the value is dropped from the page when closed. */
export function TempPasswordDialog({ name, password, onClose }: { name: string; password: string | null; onClose: () => void }) {
  const toast = useToast()
  const copy = async () => {
    try { await navigator.clipboard.writeText(password ?? ''); toast('Copied.') } catch { toast('Select the password and copy it.') }
  }
  return (
    <Dialog open={password != null} onClose={onClose} label="Temporary password">
      <div>
        <h2>Temporary password for {name}</h2>
        <Meta>Give this temporary password to the person securely. It is shown only once and must be changed at first sign-in.</Meta>
        <div className="pwbox" id="tdpass">{password}</div>
        <div className="actions">
          <button type="button" className="ghost" onClick={copy}>Copy</button>
          <button type="button" onClick={onClose}>Done</button>
        </div>
      </div>
    </Dialog>
  )
}
