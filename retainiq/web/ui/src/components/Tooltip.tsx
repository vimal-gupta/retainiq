import { createContext, useCallback, useContext, useLayoutEffect, useRef, useState, type ReactNode } from 'react'

interface TipState { lines: string[]; x: number; y: number }
interface TipApi { show: (lines: string[], x: number, y: number) => void; hide: () => void }
const Ctx = createContext<TipApi>({ show() {}, hide() {} })
/** One shared tooltip: values lead, labels follow; same content on hover and keyboard focus. */
export const useTip = () => useContext(Ctx)

export function TipProvider({ children }: { children: ReactNode }) {
  const [tip, setTip] = useState<TipState | null>(null)
  const el = useRef<HTMLDivElement>(null)
  const [pos, setPos] = useState({ left: 0, top: 0 })
  const show = useCallback((lines: string[], x: number, y: number) => setTip({ lines, x, y }), [])
  const hide = useCallback(() => setTip(null), [])
  useLayoutEffect(() => {
    if (!tip || !el.current) return
    const r = el.current.getBoundingClientRect()
    setPos({ left: Math.max(8, Math.min(tip.x + 12, innerWidth - r.width - 8)), top: Math.max(8, Math.min(tip.y + 12, innerHeight - r.height - 8)) })
  }, [tip])
  return (
    <Ctx.Provider value={{ show, hide }}>
      {children}
      {tip && (
        <div ref={el} className="tip" role="tooltip" style={pos}>
          <b>{tip.lines[0]}</b>
          {tip.lines.slice(1).map((l, i) => <span key={i}>{l}<br /></span>)}
        </div>
      )}
    </Ctx.Provider>
  )
}
