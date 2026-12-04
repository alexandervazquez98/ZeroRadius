/**
 * AuditPage — the access log shows which RADIUS node logged each
 * authentication (HA epic, node identity).
 */
import React from 'react'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, it, expect } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import { AuthProvider } from '../context/AuthContext'
import AuditPage from '../pages/Audit'

const TOKEN = [
  btoa(JSON.stringify({ alg: 'HS256', typ: 'JWT' })),
  btoa(JSON.stringify({ sub: 'test_admin', role: 'superadmin', exp: 9999999999 })),
  'fakesignature',
].join('.')

const ACCESS_LOG = {
  id: 7,
  username: 'netadmin',
  reply: 'Access-Accept',
  authdate: '2026-11-30T06:53:13',
  nas_ip_address: '203.0.113.51',
  nas_identifier: 'CORE-SW-51',
  calling_station_id: '198.51.100.77',
  event_source: 'radius',
  node_name: 'radius-b',
}

function renderPage(logs) {
  server.use(http.get('/api/audit/access', () => HttpResponse.json(logs)))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <AuthProvider initialToken={TOKEN}>
        <AuditPage />
      </AuthProvider>
    </QueryClientProvider>
  )
}

describe('AuditPage access log', () => {
  it('shows the RADIUS node in the authentication details', async () => {
    renderPage([ACCESS_LOG])
    const row = (await screen.findByText('netadmin')).closest('tr')
    await userEvent.click(within(row).getByRole('button'))
    const node = screen.getByText('RADIUS Node').parentElement
    expect(within(node).getByText('radius-b')).toBeInTheDocument()
  })

  it('shows a dash when the record has no node', async () => {
    renderPage([{ ...ACCESS_LOG, node_name: null }])
    const row = (await screen.findByText('netadmin')).closest('tr')
    await userEvent.click(within(row).getByRole('button'))
    const node = screen.getByText('RADIUS Node').parentElement
    expect(within(node).getByText('—')).toBeInTheDocument()
  })
})
