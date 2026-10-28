// In-page replacements for window.confirm / window.prompt (the CSP-strict page and embedded views must not depend on browser dialogs).
// Imperative on purpose: `await confirm({...})` works from any handler without a provider.
import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Dialog } from './Dialog'

interface Opts { message: string; confirmLabel?: string }
interface PromptOpts extends Opts { initial?: string; label?: string }

function Ask({ opts, prompt, done }: { opts: PromptOpts; prompt: boolean; done: (v: string | boolean | null) => void }) {
  const [v, setV] = useState(opts.initial ?? '')
  const [open, setOpen] = useState(true)
  const finish = (r: string | boolean | null) => { setOpen(false); done(r) }
  const cancel = () => finish(prompt ? null : false)
  return (
    <Dialog open={open} onClose={cancel} label={opts.message}>
      <form onSubmit={(e) => { e.preventDefault(); finish(prompt ? v : true) }}>
        <div>{opts.message}</div>
        {prompt && <label>{opts.label ?? ''}<input autoFocus maxLength={60} value={v} onChange={(e) => setV(e.target.value)} /></label>}
        <div className="actions">
          <button type="button" className="ghost" onClick={cancel}>Cancel</button>
          <button type="submit">{opts.confirmLabel ?? 'OK'}</button>
        </div>
      </form>
    </Dialog>
  )
}

function run<T>(opts: PromptOpts, prompt: boolean): Promise<T> {
  return new Promise((resolve) => {
    const host = document.createElement('div')
    document.body.append(host)
    const root = createRoot(host)
    root.render(<Ask opts={opts} prompt={prompt} done={(r) => { resolve(r as T); setTimeout(() => { root.unmount(); host.remove() }, 0) }} />)
  })
}

export const confirmDialog = (o: Opts) => run<boolean>(o, false)
/** Resolves to the entered text, or null when cancelled. */
export const promptDialog = (o: PromptOpts) => run<string | null>(o, true)
export const useConfirm = () => confirmDialog
export const usePromptText = () => promptDialog
