/**
 * Config backup status page (#266).
 */
import React from 'react'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import ConfigBackup from '../pages/ConfigBackup'
import { filterNavItems } from '../components/Layout'

const auth = vi.hoisted(() => ({ role: 'superadmin' }))
vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: { username: 'root' },
    role: auth.role,
    hasRole: (roles) => roles.includes(auth.role),
  }),
}))

const row = (over) => ({
  nas_id: 1, nasname: '10.0.0.1', shortname: 'sw-core', category_name: 'AP_CAMBIUM',
  backup_enabled: true, has_credentials: true,
  last_attempt_at: '2026-12-20T10:00:00', last_success_at: '2026-12-20T10:00:00',
  last_status: 'ok', last_error: null, last_commit: 'abcdef1234567890', stale: false,
  ...over,
})
const fresh = row({})
const stale = row({
  nas_id: 2, nasname: '10.0.0.2', shortname: 'sw-old', last_success_at: '2026-12-10T08:30:00',
  last_status: 'failed', last_error: 'ssh: connection timed out', last_commit: null, stale: true,
})
const never = row({
  nas_id: 3, nasname: '10.0.0.3', shortname: 'sw-new', last_success_at: null, last_attempt_at: null,
  last_status: null, last_commit: null, stale: true, has_credentials: false,
})

let queries
const respond = (over = {}) => ({
  items: [fresh, stale, never], total: 3, stale_count: 2, stale_after_hours: 24, service: 'running', ...over,
})

beforeEach(() => {
  auth.role = 'superadmin'
  queries = []
  server.use(
    http.get('/api/nas-categories', () => HttpResponse.json([{ id: 5, name: 'AP_CAMBIUM' }])),
    http.get('/api/config-backup/status', ({ request }) => {
      queries.push(new URL(request.url).searchParams)
      return HttpResponse.json(respond())
    }),
  )
})

const rowOf = (name) => screen.getByText(name).closest('tr')

describe('ConfigBackup', () => {
  it('renders rows with status and the Stale badge only for stale rows', async () => {
    render(<MemoryRouter><ConfigBackup /></MemoryRouter>)
    await screen.findByText('sw-core')
    expect(within(rowOf('sw-core')).queryByText('Stale')).toBeNull()
    expect(within(rowOf('sw-core')).getByText('ok')).toBeInTheDocument()
    expect(within(rowOf('sw-core')).getByText('abcdef12')).toBeInTheDocument()
    expect(within(rowOf('sw-old')).getByText('Stale')).toBeInTheDocument()
    expect(within(rowOf('sw-old')).getByText('failed')).toBeInTheDocument()
    expect(within(rowOf('sw-core')).getAllByTitle('2026-12-20 10:00:00 UTC').length).toBeGreaterThan(0)
  })

  it('takes the stale count and service state from the response', async () => {
    server.use(http.get('/api/config-backup/status', () =>
      HttpResponse.json(respond({ stale_after_hours: 48, stale_count: 7, total: 3 }))))
    render(<MemoryRouter><ConfigBackup /></MemoryRouter>)
    await screen.findByText('sw-core')
    expect(screen.getByText('Older than 48 h')).toBeInTheDocument()
    expect(screen.getByTestId('stale-count')).toHaveTextContent('7')
    expect(screen.getByTestId('service-state')).toHaveTextContent('running')
  })

  it('"Only stale" sends stale=true and the category filter sends category_id', async () => {
    render(<MemoryRouter><ConfigBackup /></MemoryRouter>)
    await screen.findByText('sw-core')
    fireEvent.click(screen.getByLabelText('Only stale'))
    await waitFor(() => expect(queries.at(-1).get('stale')).toBe('true'))
    await screen.findByText('sw-core')
    fireEvent.change(screen.getByLabelText('Category'), { target: { value: '5' } })
    await waitFor(() => expect(queries.at(-1).get('category_id')).toBe('5'))
    expect(queries.at(-1).get('limit')).toBe('25')
  })

  it('searches on the server, from the first page, together with the filters', async () => {
    server.use(http.get('/api/config-backup/status', ({ request }) => {
      const params = new URL(request.url).searchParams
      queries.push(params)
      return HttpResponse.json(params.get('q') === 'nothing' ? respond({ items: [], total: 0 }) : respond({ total: 60 }))
    }))
    render(<MemoryRouter><ConfigBackup /></MemoryRouter>)
    await screen.findByText('sw-core')
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    await waitFor(() => expect(queries.at(-1).get('skip')).toBe('25'))
    fireEvent.click(screen.getByLabelText('Only stale'))
    fireEvent.change(screen.getByLabelText('Search NAS'), { target: { value: ' cisco ' } })
    await waitFor(() => expect(queries.at(-1).get('q')).toBe('cisco'))
    expect(queries.at(-1).get('skip')).toBe('0')
    expect(queries.at(-1).get('stale')).toBe('true')
    fireEvent.change(screen.getByLabelText('Search NAS'), { target: { value: 'nothing' } })
    expect(await screen.findByText('No matches.')).toBeInTheDocument()
  })

  it('shows "Never" without a success and the error text of a failure', async () => {
    render(<MemoryRouter><ConfigBackup /></MemoryRouter>)
    await screen.findByText('sw-new')
    expect(within(rowOf('sw-new')).getByText('Never')).toBeInTheDocument()
    expect(within(rowOf('sw-new')).getByText('No credentials')).toBeInTheDocument()
    expect(within(rowOf('sw-new')).getByText('no result')).toBeInTheDocument()
    expect(within(rowOf('sw-old')).getByText('ssh: connection timed out')).toBeInTheDocument()
  })

  it('shows the install hint when the service is missing', async () => {
    server.use(http.get('/api/config-backup/status', () => HttpResponse.json(respond({ service: 'missing' }))))
    render(<MemoryRouter><ConfigBackup /></MemoryRouter>)
    expect(await screen.findByText(/start the stack with the netdevops profile/)).toBeInTheDocument()
  })

  it('shows backend detail errors in an alert', async () => {
    server.use(http.get('/api/config-backup/status', () =>
      HttpResponse.json({ detail: 'Module config_backup is disabled' }, { status: 503 })))
    render(<MemoryRouter><ConfigBackup /></MemoryRouter>)
    expect(await screen.findByRole('alert')).toHaveTextContent('Module config_backup is disabled')
  })

  it('marks only the rows with a new configuration, also when stale', async () => {
    const changed = { is_new: true, last_commit_at: '2026-12-20T09:00:00' }
    server.use(http.get('/api/config-backup/status', () => HttpResponse.json(respond({
      items: [row(changed), row({ ...changed, nas_id: 2, shortname: 'sw-old', stale: true }), row({ nas_id: 3, shortname: 'sw-same', is_new: false })],
    }))))
    render(<MemoryRouter><ConfigBackup /></MemoryRouter>)
    await screen.findByText('sw-core')
    for (const name of ['sw-core', 'sw-old']) {
      expect(rowOf(name)).toHaveAttribute('data-new', 'true')
      expect(within(rowOf(name)).getByText(/^New/)).toHaveAttribute('title', '2026-12-20 09:00:00 UTC')
    }
    expect(within(rowOf('sw-old')).getByText('Stale')).toBeInTheDocument()
    expect(rowOf('sw-same')).not.toHaveAttribute('data-new')
    expect(within(rowOf('sw-same')).queryByRole('button', { name: /^ACK/ })).toBeNull()
  })

  it('ACK sends the commit on screen and reloads the table', async () => {
    let isNew = true
    let body
    server.use(
      http.get('/api/config-backup/status', () => HttpResponse.json(respond({
        items: [row({ is_new: isNew, last_commit_at: '2026-12-20T09:00:00' })],
      }))),
      http.post('/api/config-backup/nas/1/ack', async ({ request }) => {
        body = await request.json()
        isNew = false
        return new HttpResponse(null, { status: 204 })
      }),
    )
    render(<MemoryRouter><ConfigBackup /></MemoryRouter>)
    fireEvent.click(await screen.findByRole('button', { name: 'ACK sw-core' }))
    await waitFor(() => expect(rowOf('sw-core')).not.toHaveAttribute('data-new'))
    expect(body).toEqual({ commit: 'abcdef1234567890' })
  })

  it('shows why an ACK was refused and the newer configuration', async () => {
    let commit = 'abcdef1234567890'
    server.use(
      http.get('/api/config-backup/status', () => HttpResponse.json(respond({
        items: [row({ is_new: true, last_commit: commit, last_commit_at: '2026-12-20T09:00:00' })],
      }))),
      http.post('/api/config-backup/nas/1/ack', () => {
        commit = '1234567890abcdef'
        return HttpResponse.json({ detail: 'A newer configuration was stored' }, { status: 409 })
      }),
    )
    render(<MemoryRouter><ConfigBackup /></MemoryRouter>)
    fireEvent.click(await screen.findByRole('button', { name: 'ACK sw-core' }))
    expect(await screen.findByText('12345678')).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('A newer configuration was stored')
    expect(rowOf('sw-core')).toHaveAttribute('data-new', 'true')
  })

  it('Back up now shows the request until its result arrives', async () => {
    let item = row({})
    let down = false
    server.use(
      http.get('/api/config-backup/status', () => (down
        ? new HttpResponse(null, { status: 502 }) : HttpResponse.json(respond({ items: [item] })))),
      http.post('/api/config-backup/nas/1/backup', () => {
        item = row({ backup_requested_at: '2026-12-20T11:00:00' })
        return HttpResponse.json({ requested_at: '2026-12-20T11:00:00' }, { status: 202 })
      }),
    )
    render(<MemoryRouter><ConfigBackup pollMs={20} /></MemoryRouter>)
    fireEvent.click(await screen.findByRole('button', { name: 'Back up sw-core now' }))
    expect(await screen.findByText(/^Requested/)).toBeInTheDocument()
    down = true
    expect(await screen.findByText('Could not load the backup status')).toBeInTheDocument()
    down = false
    item = row({ last_status: 'failed', last_error: 'no answer' })
    expect(await screen.findByText('no answer')).toBeInTheDocument()
    expect(screen.queryByText(/^Requested/)).toBeNull()
  })

  it('shows why a backup request was refused', async () => {
    server.use(http.post('/api/config-backup/nas/1/backup', () =>
      HttpResponse.json({ detail: 'Oxidized is not running' }, { status: 503 })))
    render(<MemoryRouter><ConfigBackup /></MemoryRouter>)
    fireEvent.click(await screen.findByRole('button', { name: 'Back up sw-core now' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Oxidized is not running')
  })

  it('offers no backup to auditors nor for a NAS without credentials', async () => {
    const { unmount } = render(<MemoryRouter><ConfigBackup /></MemoryRouter>)
    await screen.findByText('sw-core')
    expect(screen.queryByRole('button', { name: 'Back up sw-new now' })).toBeNull()
    unmount()
    auth.role = 'auditor'
    render(<MemoryRouter><ConfigBackup /></MemoryRouter>)
    await screen.findByText('sw-core')
    expect(screen.queryByRole('button', { name: /^Back up/ })).toBeNull()
  })

  it('nav item is shown only when config_backup is enabled', () => {
    const items = [{ name: 'Config Backup', path: '/config-backup', allowedRoles: ['superadmin', 'admin'], module: 'config_backup' }]
    const hasRole = (roles) => roles.includes('admin')
    expect(filterNavItems(items, hasRole, () => false)).toHaveLength(0)
    expect(filterNavItems(items, hasRole, (k) => k === 'config_backup')).toHaveLength(1)
  })
})
