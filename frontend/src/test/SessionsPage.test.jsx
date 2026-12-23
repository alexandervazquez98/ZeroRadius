/**
 * SessionsPage — open accounting sessions as the NAS report them.
 * Device administration logins carry the administrator's source IP in
 * Calling-Station-Id and never send Framed-IP-Address.
 */
import React from 'react'
import { render, screen, within, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import { answerDialog } from './confirm'
import { ToastProvider } from '../context/ToastContext'
import SessionsPage from '../pages/Sessions'

const ADMIN_LOGIN = {
  radacctid: 1,
  acctsessionid: '0000001A',
  acctuniqueid: 'a1',
  username: 'netadmin',
  nasipaddress: '10.3.152.213',
  nasidentifier: 'CORE-PE-TIJUANA',
  nas_name: 'core-pe-tij',
  callingstationid: '187.188.39.183',
  framedipaddress: '',
  servicetype: 'Login-User',
  acctstarttime: '2026-11-30T06:53:13',
  acctupdatetime: '2026-11-30T06:53:13',
  session_time: 0,
  input_octets: 0,
  output_octets: 0,
  node_name: 'radius-a',
}

function renderPage(sessions) {
  server.use(http.get('/api/sessions/active', () => HttpResponse.json(sessions)))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <SessionsPage />
      </ToastProvider>
    </QueryClientProvider>
  )
}

describe('SessionsPage', () => {
  it('shows the user, NAS name and address, source IP and service of a session', async () => {
    renderPage([ADMIN_LOGIN])
    const row = (await screen.findByText('netadmin')).closest('tr')
    expect(within(row).getByText('core-pe-tij')).toBeInTheDocument()
    expect(within(row).getByText('10.3.152.213')).toBeInTheDocument()
    expect(within(row).getByText('187.188.39.183')).toBeInTheDocument()
    expect(within(row).getByText('Login-User')).toBeInTheDocument()
    // acctstarttime is UTC: 06:53 UTC = 22:53 PST the day before
    expect(within(row).getByText('2026-11-29 22:53')).toBeInTheDocument()
  })

  it('shows the RADIUS node that handled the session', async () => {
    renderPage([ADMIN_LOGIN, { ...ADMIN_LOGIN, radacctid: 2, acctuniqueid: 'a2', username: 'legacy', node_name: null }])
    const row = (await screen.findByText('netadmin')).closest('tr')
    expect(within(row).getByText('radius-a')).toBeInTheDocument()
    const legacyRow = screen.getByText('legacy').closest('tr')
    expect(within(legacyRow).getByTestId('session-node')).toHaveTextContent('—')
  })

  it('falls back to the NAS-Identifier when the NAS is not registered', async () => {
    renderPage([{ ...ADMIN_LOGIN, nas_name: null }])
    const row = (await screen.findByText('netadmin')).closest('tr')
    expect(within(row).getByText('CORE-PE-TIJUANA')).toBeInTheDocument()
  })

  it('offers Disconnect only for sessions with a framed IP', async () => {
    renderPage([
      ADMIN_LOGIN,
      { ...ADMIN_LOGIN, radacctid: 2, acctuniqueid: 'a2', username: 'vpnuser', framedipaddress: '10.9.0.5' },
    ])
    const adminRow = (await screen.findByText('netadmin')).closest('tr')
    const vpnRow = screen.getByText('vpnuser').closest('tr')
    expect(within(adminRow).queryByRole('button', { name: /disconnect/i })).not.toBeInTheDocument()
    expect(within(vpnRow).getByRole('button', { name: /disconnect/i })).toBeInTheDocument()
  })

  it('disconnects only after the confirmation (#330)', async () => {
    const calls = []
    server.use(http.post('/api/sessions/:username/disconnect', ({ params }) => {
      calls.push(params.username)
      return HttpResponse.json({ user: params.username })
    }))
    renderPage([{ ...ADMIN_LOGIN, username: 'vpnuser', framedipaddress: '10.9.0.5' }])
    const button = await screen.findByRole('button', { name: /disconnect/i })
    fireEvent.click(button)
    await answerDialog('Disconnect session', 'Cancel', 'vpnuser')
    expect(calls).toEqual([])
    fireEvent.click(button)
    await answerDialog('Disconnect session', 'Disconnect')
    await waitFor(() => expect(calls).toEqual(['vpnuser']))
  })

  it('shows the empty state when there are no open sessions', async () => {
    renderPage([])
    expect(await screen.findByText(/no active sessions found/i)).toBeInTheDocument()
  })
})
