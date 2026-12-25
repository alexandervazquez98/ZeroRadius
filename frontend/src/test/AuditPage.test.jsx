/**
 * AuditPage — the access log shows which RADIUS node logged each
 * authentication (HA epic, node identity).
 */
import React from 'react'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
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
    await userEvent.type(screen.getByPlaceholderText('Search any field...'), 'zr')
    await userEvent.type(screen.getByPlaceholderText('Filter NAS IP...'), '203.0.113.51')
    await waitFor(() => expect(queries.at(-1).get('nas_ip')).toBe('203.0.113.51'))
    expect(queries.at(-1).get('search')).toBe('zr')
    expect(queries.at(-1).get('accounts')).toBe('service')
    const row = (await screen.findByText('zr-backup')).closest('tr')
    await userEvent.click(within(row).getByRole('button'))
    expect(screen.getByText('RADIUS Node')).toBeInTheDocument()
  })
})

describe('AuditPage AI assistants', () => {
  it('lists them in their own tab, with search and NAS filter', async () => {
    const queries = []
    renderPage([])
    server.use(http.get('/api/audit/access', ({ request }) => {
      const params = new URL(request.url).searchParams
      queries.push(params)
      const rows = params.get('accounts') === 'ai' ? [{ ...ACCESS_LOG, id: 9, username: 'robot' }] : [ACCESS_LOG]
      return HttpResponse.json(rows)
    }))
    await userEvent.click(await screen.findByRole('button', { name: /ai assistants/i }))
    expect(screen.queryByText('netadmin')).toBeNull()
    expect(await screen.findByText('robot')).toBeInTheDocument()
    await userEvent.type(screen.getByPlaceholderText('Search any field...'), 'ro')
    await userEvent.type(screen.getByPlaceholderText('Filter NAS IP...'), '203.0.113.51')
    await waitFor(() => expect(queries.at(-1).get('nas_ip')).toBe('203.0.113.51'))
    expect(queries.at(-1).get('search')).toBe('ro')
    expect(queries.at(-1).get('accounts')).toBe('ai')
    const row = (await screen.findByText('robot')).closest('tr')
    await userEvent.click(within(row).getByRole('button'))
    expect(screen.getByText('RADIUS Node')).toBeInTheDocument()
  })
})

describe('AuditPage search', () => {
  function track(path, rows) {
    const queries = []
    server.use(http.get(path, ({ request }) => {
      queries.push(new URL(request.url).searchParams)
      return HttpResponse.json(rows)
    }))
    return queries
  }

  it('sends the whole text of an admin search and goes back to the first page', async () => {
    renderPage([])
    const rows = Array.from({ length: 25 }, (_, i) => ({
      id: i + 1, admin_user: `op-${i}`, action: 'UPDATE', table_affected: 'nas', timestamp: '2026-11-30T06:53:13',
    }))
    const queries = track('/api/audit/admin', rows)
    await userEvent.click(screen.getByRole('button', { name: /admin actions/i }))
    await screen.findByText('op-0')
    await userEvent.click(screen.getByRole('button', { name: 'Next page' }))
    await waitFor(() => expect(queries.at(-1).get('skip')).toBe('25'))
    const before = queries.length
    await userEvent.type(screen.getByPlaceholderText('Search any field...'), 'a&b#c%')
    await waitFor(() => expect(queries.at(-1).get('search')).toBe('a&b#c%'))
    expect(queries.at(-1).get('skip')).toBe('0')
    // One request once typing stops, not one per key.
    expect(queries.length).toBe(before + 1)
  })

  it('filters by date in UTC in every tab, and Clear dates removes the range', async () => {
    renderPage([])
    const access = track('/api/audit/access', [ACCESS_LOG])
    const admin = track('/api/audit/admin', [])
    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-11-01T08:00' } })
    fireEvent.change(screen.getByLabelText('To'), { target: { value: '2026-11-02T08:00' } })
    const utc = (local) => new Date(local).toISOString().slice(0, 19)
    await waitFor(() => expect(access.at(-1)?.get('end_date')).toBe(utc('2026-11-02T08:00')))
    expect(access.at(-1).get('start_date')).toBe(utc('2026-11-01T08:00'))
    await userEvent.click(screen.getByRole('button', { name: /admin actions/i }))
    await waitFor(() => expect(admin.at(-1)?.get('start_date')).toBe(utc('2026-11-01T08:00')))
    await userEvent.click(screen.getByRole('button', { name: 'Clear dates' }))
    await waitFor(() => expect(admin.at(-1).get('start_date')).toBeNull())
  })

  it('asks nothing while the dates are in the wrong order', async () => {
    renderPage([])
    const access = track('/api/audit/access', [])
    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-11-03T08:00' } })
    fireEvent.change(screen.getByLabelText('To'), { target: { value: '2026-11-02T08:00' } })
    expect(await screen.findByText('"To" must be after "From".')).toBeInTheDocument()
    expect(access.some((q) => q.get('end_date'))).toBe(false)
  })

  it('says when the records could not be loaded', async () => {
    renderPage([])
    server.use(http.get('/api/audit/access', () => new HttpResponse(null, { status: 500 })))
    await userEvent.click(screen.getByRole('button', { name: /service accounts/i }))
    expect(await screen.findByText('The records could not be loaded.')).toBeInTheDocument()
  })
})

describe('AuditPage empty password', () => {
  const PROBE = { ...ACCESS_LOG, reply: 'Access-Reject', event_source: 'empty-password' }

  it('labels a login with an empty password apart from a rejection', async () => {
    renderPage([PROBE, { ...ACCESS_LOG, id: 9, username: 'typo', reply: 'Access-Reject' }])
    const probe = (await screen.findByText('netadmin')).closest('tr')
    expect(within(probe).getByText('Empty password')).toBeInTheDocument()
    expect(within(probe).queryByText('Access-Reject')).toBeNull()
    const typo = screen.getByText('typo').closest('tr')
    expect(within(typo).getByText('Access-Reject')).toBeInTheDocument()
  })

  it('explains it in the details', async () => {
    renderPage([PROBE])
    const row = (await screen.findByText('netadmin')).closest('tr')
    await userEvent.click(within(row).getByRole('button'))
    expect(screen.getByText(/access was rejected because the password was empty/i)).toBeInTheDocument()
  })
})
