/**
 * AuditPage — the access log shows which RADIUS node logged each
 * authentication (HA epic, node identity).
 */
import React from 'react'
import { render, screen, waitFor, within } from '@testing-library/react'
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

describe('AuditPage service accounts', () => {
  const SERVICE_LOG = { ...ACCESS_LOG, id: 8, username: 'zr-backup' }

  function renderTabs() {
    const queries = []
    renderPage([])
    server.use(http.get('/api/audit/access', ({ request }) => {
      const params = new URL(request.url).searchParams
      queries.push(params)
      return HttpResponse.json(params.get('accounts') === 'service' ? [SERVICE_LOG] : [ACCESS_LOG])
    }))
    return queries
  }

  it('lists people and service accounts in separate tabs', async () => {
    const queries = renderTabs()
    expect(await screen.findByText('netadmin')).toBeInTheDocument()
    expect(queries.at(-1).get('accounts')).toBe('people')
    await userEvent.click(screen.getByRole('button', { name: /service accounts/i }))
    // The rows of the other tab are never shown under this one.
    expect(screen.queryByText('netadmin')).toBeNull()
    expect(await screen.findByText('zr-backup')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /radius access/i }))
    expect(screen.queryByText('zr-backup')).toBeNull()
    expect(await screen.findByText('netadmin')).toBeInTheDocument()
  })

  it('searches, filters by NAS and shows the details in the service tab', async () => {
    const queries = renderTabs()
    await userEvent.click(await screen.findByRole('button', { name: /service accounts/i }))
    await userEvent.type(screen.getByPlaceholderText('Filter identities...'), 'zr')
    await userEvent.type(screen.getByPlaceholderText('Filter NAS IP...'), '203.0.113.51')
    await waitFor(() => expect(queries.at(-1).get('nas_ip')).toBe('203.0.113.51'))
    expect(queries.at(-1).get('search')).toBe('zr')
    expect(queries.at(-1).get('accounts')).toBe('service')
    const row = (await screen.findByText('zr-backup')).closest('tr')
    await userEvent.click(within(row).getByRole('button'))
    expect(screen.getByText('RADIUS Node')).toBeInTheDocument()
  })
})
