/**
 * Per-NAS configuration history and diff page (#269).
 */
import React from 'react'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import ConfigHistory from '../pages/ConfigHistory'
import ConfigBackup from '../pages/ConfigBackup'
import { filterNavItems } from '../components/Layout'

vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: { username: 'aud' },
    role: 'auditor',
    hasRole: (roles) => roles.includes('auditor'),
  }),
}))

const OID_NEW = 'bbbbbbbb22222222222222222222222222222222'
const OID_MID = 'cccccccc33333333333333333333333333333333'
const OID_OLD = 'aaaaaaaa11111111111111111111111111111111'

const versions = {
  nas_id: 7, nasname: '10.0.0.7', shortname: 'sw-hist',
  versions: [
    { oid: OID_NEW, date: '2026-12-20T10:00:00', changes: [{ received_at: '2026-12-20T09:59:00', message: 'user admin changed vlan 10' }], authors: [{ type: 'automatic', name: null }, { type: 'user', name: 'alex' }] },
    { oid: OID_MID, date: '2026-12-19T10:00:00', changes: [], authors: [{ type: 'unknown', name: null }] },
    { oid: OID_OLD, date: '2026-12-18T10:00:00', changes: [], authors: [{ type: 'local', name: null }] },
  ],
}

const diff = {
  from: { oid: OID_OLD, date: '2026-12-18T10:00:00' },
  to: { oid: OID_NEW, date: '2026-12-20T10:00:00' },
  added: 3, removed: 2,
  rows: [
    { type: 'equal', left_no: 1, left: 'hostname sw', right_no: 1, right: 'hostname sw' },
    { type: 'delete', left_no: 2, left: 'removed-line', right_no: null, right: null },
    { type: 'insert', left_no: null, left: null, right_no: 2, right: 'inserted-line' },
    { type: 'replace', left_no: 3, left: 'old-value', right_no: 3, right: 'new-value' },
    { type: 'skip', left_no: 4, left: null, right_no: 4, right: null, count: 42 },
  ],
}

let diffQueries
let downloads
let views

const CONFIG = 'hostname sw\ninterface Gi1/0/1\n description uplink\ninterface Gi1/0/2\nend\n'

beforeEach(() => {
  views = []
  diffQueries = []
  downloads = []
  server.use(
    http.get('/api/config-backup/nas/7/versions', () => HttpResponse.json(versions)),
    http.get('/api/config-backup/nas/7/diff', ({ request }) => {
      diffQueries.push(new URL(request.url).searchParams)
      return HttpResponse.json(diff)
    }),
    http.get('/api/config-backup/nas/7/versions/:oid', ({ params }) => {
      views.push(params.oid)
      return HttpResponse.json({ oid: params.oid, date: '2026-12-20T10:00:00', content: CONFIG })
    }),
    http.get('/api/config-backup/nas/7/versions/:oid/download', ({ params }) => {
      downloads.push(params.oid)
      return new HttpResponse('hostname sw', {
        headers: {
          'Content-Type': 'text/plain',
          'Content-Disposition': 'attachment; filename="sw-hist-20261220-100000-bbbbbbbb.cfg"',
        },
      })
    }),
  )
})

const renderPage = (path = '/config-backup/nas/7') => render(
  <MemoryRouter initialEntries={[path]}>
    <Routes><Route path="/config-backup/nas/:nasId" element={<ConfigHistory />} /></Routes>
  </MemoryRouter>,
)

describe('ConfigHistory', () => {
  it('shows who made the changes of each version', async () => {
    renderPage()
    const rows = await screen.findAllByTestId('version-row')
    const labels = rows.map((r) => [...within(r).getByTestId('authors').children].map((c) => c.textContent))
    expect(labels).toEqual([['Automatic', 'alex'], ['Unknown'], ['Local account']])
  })

  it('lists versions newest first with date, short commit and change messages', async () => {
    renderPage()
    await screen.findByText('sw-hist')
    const rows = (await screen.findAllByTestId('version-row'))
    expect(rows).toHaveLength(3)
    expect(within(rows[0]).getByText('bbbbbbbb')).toBeInTheDocument()
    expect(within(rows[2]).getByText('aaaaaaaa')).toBeInTheDocument()
    expect(within(rows[0]).getAllByTitle('2026-12-20 10:00:00 UTC').length).toBeGreaterThan(0)
    expect(within(rows[0]).getByText(/user admin changed vlan 10/)).toBeInTheDocument()
    expect(within(rows[1]).getByText('No change message in syslog')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Config Backup/ })).toHaveAttribute('href', '/config-backup')
  })

  it('compares two versions with the older one as from and renders the diff rows', async () => {
    renderPage()
    await screen.findAllByTestId('version-row')
    fireEvent.click(screen.getByRole('button', { name: 'Compare' }))
    await screen.findByText('removed-line')
    expect(diffQueries[0].get('from')).toBe(OID_MID)
    expect(diffQueries[0].get('to')).toBe(OID_NEW)
    expect(screen.getByText('inserted-line')).toBeInTheDocument()
    expect(screen.getByText('old-value')).toBeInTheDocument()
    expect(screen.getByText('new-value')).toBeInTheDocument()
    expect(screen.getByText('… 42 unchanged lines')).toBeInTheDocument()
    expect(screen.getByTestId('diff-added')).toHaveTextContent('3')
    expect(screen.getByTestId('diff-removed')).toHaveTextContent('2')
    expect(screen.getByText('removed-line').closest('td')).toHaveClass('bg-rose-50')
    expect(screen.getByText('inserted-line').closest('td')).toHaveClass('bg-emerald-50')
  })

  it('lets the user pick other versions to compare', async () => {
    renderPage()
    await screen.findAllByTestId('version-row')
    fireEvent.click(screen.getByLabelText('From aaaaaaaa'))
    fireEvent.click(screen.getByRole('button', { name: 'Compare' }))
    await screen.findByText('removed-line')
    expect(diffQueries[0].get('from')).toBe(OID_OLD)
    expect(diffQueries[0].get('to')).toBe(OID_NEW)
  })

  it('downloads the selected version', async () => {
    const createObjectURL = vi.fn(() => 'blob:x')
    window.URL.createObjectURL = createObjectURL
    window.URL.revokeObjectURL = vi.fn()
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    renderPage()
    const rows = await screen.findAllByTestId('version-row')
    fireEvent.click(within(rows[2]).getByRole('button', { name: 'Download' }))
    await waitFor(() => expect(downloads).toEqual([OID_OLD]))
    await waitFor(() => expect(createObjectURL).toHaveBeenCalled())
  })

  it('shows the backend detail in an alert', async () => {
    server.use(http.get('/api/config-backup/nas/7/versions', () =>
      HttpResponse.json({ detail: 'Oxidized is not running' }, { status: 503 })))
    renderPage()
    expect(await screen.findByRole('alert')).toHaveTextContent('Oxidized is not running')
  })
})

describe('ConfigHistory in-page view (#318)', () => {
  const openView = async (row = 0) => {
    const rows = await screen.findAllByTestId('version-row')
    fireEvent.click(within(rows[row]).getByRole('button', { name: 'View' }))
    return screen.findByRole('region', { name: 'Configuration' })
  }

  it('shows a full version with line numbers, without a download', async () => {
    renderPage()
    const view = await openView(2)
    const lines = within(view).getAllByTestId('config-line')
    expect(lines).toHaveLength(5)
    expect(lines[2]).toHaveTextContent('3')
    expect(lines[2]).toHaveTextContent('description uplink')
    expect(views).toEqual([OID_OLD])
    expect(downloads).toEqual([])
  })

  it('opens the current configuration from the status page link', async () => {
    renderPage('/config-backup/nas/7?view=current')
    await screen.findByRole('region', { name: 'Configuration' })
    expect(views).toEqual([OID_NEW])
  })

  it('finds text and moves between the matches', async () => {
    renderPage()
    const view = await openView()
    fireEvent.change(within(view).getByLabelText('Find in configuration'), { target: { value: 'INTERFACE' } })
    expect(await within(view).findByText('1 of 2')).toBeInTheDocument()
    fireEvent.click(within(view).getByRole('button', { name: 'Next match' }))
    expect(within(view).getByText('2 of 2')).toBeInTheDocument()
    fireEvent.click(within(view).getByRole('button', { name: 'Next match' }))
    expect(within(view).getByText('1 of 2')).toBeInTheDocument()
    fireEvent.change(within(view).getByLabelText('Find in configuration'), { target: { value: 'nothing' } })
    expect(await within(view).findByText('No matches')).toBeInTheDocument()
  })

  it('copies the configuration', async () => {
    const writeText = vi.fn().mockResolvedValue()
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    renderPage()
    const view = await openView()
    fireEvent.click(within(view).getByRole('button', { name: 'Copy' }))
    expect(await within(view).findByText('Copied')).toBeInTheDocument()
    expect(writeText).toHaveBeenCalledWith(CONFIG)
  })

  it('compares a version with the previous one, changes only or in full', async () => {
    renderPage()
    const rows = await screen.findAllByTestId('version-row')
    fireEvent.click(within(rows[1]).getByRole('button', { name: 'View changes' }))
    await screen.findByText('removed-line')
    expect(diffQueries[0].get('from')).toBe(OID_OLD)
    expect(diffQueries[0].get('to')).toBe(OID_MID)
    expect(diffQueries[0].get('full')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Full configuration' }))
    await waitFor(() => expect(diffQueries).toHaveLength(2))
    expect(diffQueries[1].get('from')).toBe(OID_OLD)
    expect(diffQueries[1].get('full')).toBe('true')
    await waitFor(() => expect(screen.getByRole('button', { name: 'Full configuration' })).toHaveAttribute('aria-pressed', 'true'))
    expect(within(rows[2]).queryByRole('button', { name: 'View changes' })).toBeNull()
  })

  it('shows an error and no text when the version cannot be read', async () => {
    server.use(http.get('/api/config-backup/nas/7/versions/:oid', () =>
      HttpResponse.json({ detail: 'Version not found' }, { status: 404 })))
    renderPage()
    const rows = await screen.findAllByTestId('version-row')
    fireEvent.click(within(rows[0]).getByRole('button', { name: 'View' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Version not found')
    expect(screen.queryByRole('region', { name: 'Configuration' })).toBeNull()
  })
})

describe('ConfigBackup list and auditor access', () => {
  it('links every NAS row to its history page', async () => {
    server.use(
      http.get('/api/nas-categories', () => HttpResponse.json([])),
      http.get('/api/config-backup/status', () => HttpResponse.json({
        items: [{
          nas_id: 7, nasname: '10.0.0.7', shortname: 'sw-hist', category_name: null,
          backup_enabled: true, has_credentials: true, last_attempt_at: null, last_success_at: null,
          last_status: null, last_error: null, last_commit: null, stale: false,
        }, {
          nas_id: 8, nasname: '10.0.0.8', shortname: 'sw-ok', category_name: null,
          backup_enabled: true, has_credentials: true, last_attempt_at: '2026-12-20T10:00:00', last_success_at: '2026-12-20T10:00:00',
          last_status: 'ok', last_error: null, last_commit: OID_NEW, stale: false,
        }],
        total: 2, stale_count: 0, stale_after_hours: 24, service: 'running',
      })),
    )
    render(<MemoryRouter><ConfigBackup /></MemoryRouter>)
    const links = await screen.findAllByRole('link', { name: 'History' })
    expect(links[0]).toHaveAttribute('href', '/config-backup/nas/7')
    // Only a NAS with a stored backup has a current configuration to open.
    const current = screen.getAllByRole('link', { name: 'View current' })
    expect(current).toHaveLength(1)
    expect(current[0]).toHaveAttribute('href', '/config-backup/nas/8?view=current')
  })

  it('an auditor sees the Config Backup nav item when the module is enabled', () => {
    const items = [{ name: 'Config Backup', path: '/config-backup', allowedRoles: ['superadmin', 'admin', 'auditor'], module: 'config_backup' }]
    const hasRole = (roles) => roles.includes('auditor')
    expect(filterNavItems(items, hasRole, (k) => k === 'config_backup')).toHaveLength(1)
  })
})

describe('ConfigHistory opened from a change record (#357)', () => {
  it('opens the diff between the two versions of the link', async () => {
    render(
      <MemoryRouter initialEntries={[`/config-backup/nas/7?from=${OID_OLD}&to=${OID_MID}`]}>
        <Routes><Route path="/config-backup/nas/:nasId" element={<ConfigHistory />} /></Routes>
      </MemoryRouter>,
    )
    expect(await screen.findByText('inserted-line')).toBeInTheDocument()
    expect(diffQueries).toHaveLength(1)
    expect([diffQueries[0].get('from'), diffQueries[0].get('to')]).toEqual([OID_OLD, OID_MID])
  })
})
