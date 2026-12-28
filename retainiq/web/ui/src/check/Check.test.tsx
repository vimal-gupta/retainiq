import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import Check from './Check'

const file = (body: string, name = 'visits.csv') => new File([body], name, { type: 'text/csv' })
const choose = () => screen.getByLabelText(/choose your visit file/i)

afterEach(() => vi.unstubAllGlobals())

describe('the free recall check', () => {
  it('shows who has not been seen, what one more visit would be worth, and sends nothing', async () => {
    const sent = vi.fn()
    vi.stubGlobal('fetch', sent); vi.stubGlobal('XMLHttpRequest', sent); vi.stubGlobal('WebSocket', sent)
    Object.defineProperty(navigator, 'sendBeacon', { value: sent, configurable: true })
    const user = userEvent.setup()
    render(<Check />)
    await user.upload(choose(), file('Patient ID,Visit date,Treatment\nP-1,2020-01-01,Acne\nP-2,01/01/2020,Acne\nP-3,soon,Peel'))
    await waitFor(() => expect(screen.getByTestId('missing-12')).toHaveTextContent('2'))
    expect(screen.getByText(/1 row could not be read/i)).toBeInTheDocument()
    expect(document.body.textContent).not.toContain('P-1')          // counts only, even on the visitor's own screen
    await user.type(screen.getByLabelText(/typical value of one visit/i), '1500')
    expect(screen.getByTestId('value-12')).toHaveTextContent('₹3,000')
    expect(sent).not.toHaveBeenCalled()
  })

  it('lets the visitor say which column is which', async () => {
    const user = userEvent.setup()
    render(<Check />)
    await user.upload(choose(), file('who,when\nA,2020-01-01'))
    await screen.findByText(/choose the columns/i)
    expect(screen.queryByTestId('missing-12')).toBeNull()
    await user.selectOptions(screen.getByLabelText('Patient'), 'who')
    await user.selectOptions(screen.getByLabelText('Visit date'), 'when')
    expect(screen.getByTestId('missing-12')).toHaveTextContent('1')
  })

  it('refuses a file that is too large or has no rows', async () => {
    const user = userEvent.setup({ applyAccept: false })
    render(<Check />)
    const big = file('a'); Object.defineProperty(big, 'size', { value: 6_000_000 })
    await user.upload(choose(), big)
    expect(await screen.findByRole('alert')).toHaveTextContent(/5 MB/)
    await user.upload(choose(), file('patient,date'))
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/no rows/i))
  })
})
