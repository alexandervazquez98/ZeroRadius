/**
 * Credential rotation page (#270): accounts table, reveal modal, dry run, confirmation, menu entry.
 */
import React from 'react'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import CredentialRotation from '../pages/CredentialRotation'
import Layout from '../components/Layout'
import { ModulesProvider } from '../context/ModulesContext'

let mockRole = 'superadmin'
vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    logout: vi.fn(),
    user: { username: 'root' },
    role: mockRole,
    hasRole: (roles) => roles.includes(mockRole),
  }),
}))
vi.mock('../components/NTPIndicator', () => ({ default: () => null }))
vi.mock('../components/BackupIndicator', () => ({ default: () => null }))
vi.mock('../components/NotificationBell', () => ({ default: () => null }))
vi.mock('../components/LogViewer', () => ({ default: () => null }))
vi.mock('../components/SessionManager', () => ({ default: () => null }))

const account = (over) => ({
  nas_id: 1, name: 'sw-core', nasname: '10.0.0.1', category_id: 1, category_name: 'AP_CAMBIUM', platform: 'ios',
  supported: true, state: 'active', generation: 2, last_rotated_at: '2026-12-21T09:00:00',
  first_revealed_at: null, rotate_due_at: null, last_error: null, ...over,
})
const accounts = [
  account({}),
  account({ nas_id: 2, name: 'new-box', state: 'none', generation: 0, last_rotated_at: null }),
  account({ nas_id: 3, name: 'odd-box', supported: false, state: 'none', generation: 0, platform: 'weird' }),
]
const job = (over) => ({
  id: 5, kind: 'dry_run', scope: 'all', nas_ids: [1, 2], rate_seconds: 30, state: 'done',
  results: [
    { nas_id: 1, name: 'sw-core', status: 'passed', msg: 'ready to rotate' },
    { nas_id: 2, name: 'new-box', status: 'failed', msg: 'login failed' },
  ],
  requested_by: 'root', dry_run_job_id: null, error: null, created_at: '2026-12-21T10:00:00', ...over,
})

let posted
let accountQueries
beforeEach(() => {
  mockRole = 'superadmin'
  posted = []
  accountQueries = []
  server.use(
    http.get('/api/credential-rotation/accounts', ({ request }) => {
      accountQueries.push(new URL(request.url).search)
      return HttpResponse.json(accounts)
    }),
    http.post('/api/credential-rotation/jobs', async ({ request }) => {
      posted.push(await request.json())
      return HttpResponse.json(job({}), { status: 201 })
    }),
    http.post('/api/credential-rotation/jobs/5/confirm', () =>
      HttpResponse.json(job({ id: 6, kind: 'rotate', state: 'pending', results: [], dry_run_job_id: 5 }), { status: 201 })),
    http.post('/api/credential-rotation/nas/1/reveal', () =>
      HttpResponse.json({ nas_id: 1, username: 'zrab12cd', password: 'Secret-Pass-1234', rotate_due_at: '2026-12-21T18:00:00' })),
  )
})

const renderPage = () => render(<MemoryRouter><CredentialRotation /></MemoryRouter>)

describe('CredentialRotation', () => {
  it('lists the accounts with state and generation and no secret', async () => {
    renderPage()
    const row = (await screen.findByText('sw-core')).closest('tr')
    expect(within(row).getByText('active')).toBeInTheDocument()
    expect(within(row).getByText('AP_CAMBIUM')).toBeInTheDocument()
    expect(within(row).getByText('2')).toBeInTheDocument()
    expect(screen.queryByText(/Secret-Pass/)).toBeNull()
  })

  it('filters by category', async () => {
    renderPage()
    await screen.findByText('sw-core')
    fireEvent.change(screen.getByLabelText('Category'), { target: { value: '1' } })
    await waitFor(() => expect(accountQueries).toContain('?category_id=1'))
  })

  it.each(['admin', 'superadmin', 'helpdesk'])('lets %s reveal the account in a modal that warns about the 8 hours', async (role) => {
    mockRole = role
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Reveal sw-core' }))
    const modal = await screen.findByRole('dialog', { name: 'Local account' })
    expect(within(modal).getByText('zrab12cd')).toBeInTheDocument()
    expect(within(modal).getByText('Secret-Pass-1234')).toBeInTheDocument()
    expect(within(modal).getByRole('button', { name: /Copy password/ })).toBeInTheDocument()
    expect(modal).toHaveTextContent('8 hours after the first view')
    expect(modal).toHaveTextContent('recorded in the audit log')
    fireEvent.click(within(modal).getByRole('button', { name: 'Close' }))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('offers no reveal to an auditor and none for a device without an account', async () => {
    mockRole = 'auditor'
    renderPage()
    await screen.findByText('sw-core')
    expect(screen.queryByRole('button', { name: /Reveal/ })).toBeNull()
    mockRole = 'admin'
    renderPage()
    await screen.findAllByText('new-box')
    expect(screen.queryByRole('button', { name: 'Reveal new-box' })).toBeNull()
  })

  it.each(['admin', 'helpdesk', 'auditor'])('hides the dry run controls from %s', async (role) => {
    mockRole = role
    renderPage()
    await screen.findByText('sw-core')
    expect(screen.queryByRole('button', { name: /Dry run/ })).toBeNull()
  })

  it('shows the refusal of the backend on a reveal', async () => {
    server.use(http.post('/api/credential-rotation/nas/1/reveal', () =>
      HttpResponse.json({ detail: 'This NAS has no managed local account' }, { status: 404 })))
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Reveal sw-core' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('This NAS has no managed local account')
  })

  it('requests a dry run on all, on a category and on selected devices', async () => {
    renderPage()
    await screen.findByText('sw-core')
    fireEvent.click(screen.getByRole('button', { name: 'Dry run on all' }))
    await waitFor(() => expect(posted).toEqual([{ scope: 'all', rate_seconds: 30 }]))
    fireEvent.change(screen.getByLabelText('Category'), { target: { value: '1' } })
    fireEvent.click(await screen.findByRole('button', { name: 'Dry run on category' }))
    await waitFor(() => expect(posted[1]).toEqual({ scope: 'category', category_id: 1, rate_seconds: 30 }))
    fireEvent.click(screen.getByLabelText('Select sw-core'))
    expect(screen.getByLabelText('Select odd-box')).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Dry run on selected (1)' }))
    await waitFor(() => expect(posted[2]).toEqual({ scope: 'nas', nas_ids: [1], rate_seconds: 30 }))
  })

  it('shows the results per device and confirms the rotation for the devices that passed', async () => {
    renderPage()
    await screen.findByText('sw-core')
    fireEvent.click(screen.getByRole('button', { name: 'Dry run on all' }))
    const panel = await screen.findByRole('region', { name: 'Job results' })
    expect(within(panel).getByText('ready to rotate')).toBeInTheDocument()
    expect(within(panel).getByText('login failed')).toBeInTheDocument()
    fireEvent.click(within(panel).getByRole('button', { name: 'Confirm rotation for 1 devices' }))
    await waitFor(() => expect(screen.getByRole('region', { name: 'Job results' })).toHaveTextContent('Rotation #6'))
  })

  it('shows the refusal of a dry run on a replica', async () => {
    server.use(http.post('/api/credential-rotation/jobs', () =>
      HttpResponse.json({ detail: 'Credential rotation runs only on the primary node' }, { status: 409 })))
    renderPage()
    await screen.findByText('sw-core')
    fireEvent.click(screen.getByRole('button', { name: 'Dry run on all' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('only on the primary node')
  })
})

describe('CredentialRotation RADIUS secrets tab (#271)', () => {
  const secret = (over) => ({
    nas_id: 1, name: 'sw-core', nasname: '10.0.0.1', category_id: 1, category_name: 'AP_CAMBIUM', platform: 'ios',
    eligible: true, reason: null, state: 'done', last_rotated_at: '2026-12-21T09:00:00', last_error: null, ...over,
  })
  const secrets = [
    secret({}),
    secret({ nas_id: 2, name: 'range-box', eligible: false, reason: 'The NAS is a range or a hostname, not a single IP', state: 'none', last_rotated_at: null }),
    secret({ nas_id: 3, name: 'broken-box', state: 'manual', last_error: 'Verification failed and the previous secret did not work either' }),
  ]
  const radiusJob = (over) => job({ target: 'radius_secret', ...over })
  let secretQueries

  beforeEach(() => {
    secretQueries = []
    server.use(
      http.get('/api/credential-rotation/radius-secrets', ({ request }) => {
        secretQueries.push(new URL(request.url).search)
        return HttpResponse.json(secrets)
      }),
      http.post('/api/credential-rotation/jobs', async ({ request }) => {
        posted.push(await request.json())
        return HttpResponse.json(radiusJob({}), { status: 201 })
      }),
      http.post('/api/credential-rotation/jobs/5/confirm', () =>
        HttpResponse.json(radiusJob({ id: 6, kind: 'rotate', state: 'pending', results: [], dry_run_job_id: 5 }), { status: 201 })),
    )
  })

  const openTab = async () => {
    renderPage()
    await screen.findByText('sw-core')
    fireEvent.click(screen.getByRole('tab', { name: 'RADIUS secrets' }))
    return screen.findByText('range-box')
  }

  it('starts on the local accounts and lists eligibility, reason and state on the second tab without any secret', async () => {
    renderPage()
    expect(await screen.findByRole('tab', { name: 'Local accounts' })).toHaveAttribute('aria-selected', 'true')
    await screen.findByText('sw-core')
    fireEvent.click(screen.getByRole('tab', { name: 'RADIUS secrets' }))
    await screen.findByText('range-box')
    const range = screen.getByText('range-box').closest('tr')
    expect(within(range).getByText('not eligible')).toBeInTheDocument()
    expect(within(range).getByText(/range or a hostname/)).toBeInTheDocument()
    expect(within(screen.getByText('broken-box').closest('tr')).getByText('manual')).toBeInTheDocument()
    expect(within(screen.getByText('sw-core').closest('tr')).getByText('eligible')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Reveal/ })).toBeNull()
  })

  it('selects only eligible devices and requests a dry run with the radius_secret target', async () => {
    await openTab()
    expect(screen.getByLabelText('Select range-box')).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Dry run on all' }))
    await waitFor(() => expect(posted).toEqual([{ scope: 'all', target: 'radius_secret', rate_seconds: 30 }]))
    fireEvent.click(screen.getByLabelText('Select sw-core'))
    fireEvent.click(screen.getByRole('button', { name: 'Dry run on selected (1)' }))
    await waitFor(() => expect(posted[1]).toEqual({ scope: 'nas', nas_ids: [1], target: 'radius_secret', rate_seconds: 30 }))
  })

  it('filters the RADIUS list by category', async () => {
    await openTab()
    fireEvent.change(screen.getByLabelText('Category'), { target: { value: '1' } })
    await waitFor(() => expect(secretQueries).toContain('?category_id=1'))
  })

  it('warns about the failed authentications before the confirmation and rotates only after it', async () => {
    await openTab()
    fireEvent.click(screen.getByRole('button', { name: 'Dry run on all' }))
    const panel = await screen.findByRole('region', { name: 'Job results' })
    expect(panel).toHaveTextContent('RADIUS secret dry run #5')
    fireEvent.click(within(panel).getByRole('button', { name: 'Confirm rotation for 1 devices' }))
    const dialog = await screen.findByRole('dialog', { name: 'Confirm RADIUS secret rotation' })
    expect(dialog).toHaveTextContent('authentications may fail for up to a minute')
    expect(screen.getByRole('region', { name: 'Job results' })).not.toHaveTextContent('rotation #6')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Rotate now' }))
    await waitFor(() => expect(screen.getByRole('region', { name: 'Job results' })).toHaveTextContent('RADIUS secret rotation #6'))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('does not rotate when the confirmation is cancelled', async () => {
    await openTab()
    fireEvent.click(screen.getByRole('button', { name: 'Dry run on all' }))
    const panel = await screen.findByRole('region', { name: 'Job results' })
    fireEvent.click(within(panel).getByRole('button', { name: 'Confirm rotation for 1 devices' }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByRole('region', { name: 'Job results' })).toHaveTextContent('dry run #5')
  })

  it('keeps the local account dry run without a target and its confirmation without a dialog', async () => {
    server.use(http.post('/api/credential-rotation/jobs', async ({ request }) => {
      posted.push(await request.json())
      return HttpResponse.json(job({}), { status: 201 })
    }), http.post('/api/credential-rotation/jobs/5/confirm', () =>
      HttpResponse.json(job({ id: 6, kind: 'rotate', state: 'pending', results: [], dry_run_job_id: 5 }), { status: 201 })))
    renderPage()
    await screen.findByText('sw-core')
    fireEvent.click(screen.getByRole('button', { name: 'Dry run on all' }))
    const panel = await screen.findByRole('region', { name: 'Job results' })
    fireEvent.click(within(panel).getByRole('button', { name: 'Confirm rotation for 1 devices' }))
    expect(posted).toEqual([{ scope: 'all', rate_seconds: 30 }])
    expect(screen.queryByRole('dialog', { name: 'Confirm RADIUS secret rotation' })).toBeNull()
    await waitFor(() => expect(screen.getByRole('region', { name: 'Job results' })).toHaveTextContent('Rotation #6'))
  })

  it('shows the refusal of the backend on the second tab', async () => {
    server.use(http.get('/api/credential-rotation/radius-secrets', () =>
      HttpResponse.json({ detail: 'Forbidden' }, { status: 403 })))
    renderPage()
    await screen.findByText('sw-core')
    fireEvent.click(screen.getByRole('tab', { name: 'RADIUS secrets' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Forbidden')
  })

  it('lets a superadmin see the candidate secrets of a NAS in manual review and close the review', async () => {
    const calls = []
    server.use(
      http.post('/api/credential-rotation/radius-secrets/3/reveal', () => {
        calls.push('reveal')
        return HttpResponse.json({ nas_id: 3, current: 'C'.repeat(32), new: 'N'.repeat(32), previous: 'P'.repeat(32) })
      }),
      http.post('/api/credential-rotation/radius-secrets/3/resolve', async ({ request }) => {
        calls.push(await request.json())
        return HttpResponse.json({ nas_id: 3, state: 'done' })
      }),
    )
    await openTab()
    const row = screen.getByText('broken-box').closest('tr')
    expect(within(screen.getByText('sw-core').closest('tr')).queryByRole('button', { name: /Show secrets/ })).toBeNull()

    fireEvent.click(within(row).getByRole('button', { name: 'Show secrets of broken-box' }))
    const dialog = await screen.findByRole('dialog', { name: 'RADIUS secrets in review' })
    expect(dialog).toHaveTextContent('N'.repeat(32))
    expect(dialog).toHaveTextContent('P'.repeat(32))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Close' }))

    fireEvent.click(within(row).getByRole('button', { name: 'Mark broken-box resolved' }))
    const resolveDialog = await screen.findByRole('dialog', { name: 'Mark the review resolved' })
    expect(calls).toEqual(['reveal'])
    expect(within(resolveDialog).getByRole('button', { name: 'Mark resolved' })).toBeDisabled()
    fireEvent.click(within(resolveDialog).getByLabelText('The new secret'))
    fireEvent.click(within(resolveDialog).getByRole('button', { name: 'Mark resolved' }))
    await waitFor(() => expect(calls).toEqual(['reveal', { outcome: 'new' }]))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })

  it('sends the previous outcome, and nothing when the dialog is cancelled', async () => {
    const calls = []
    server.use(http.post('/api/credential-rotation/radius-secrets/3/resolve', async ({ request }) => {
      calls.push(await request.json())
      return HttpResponse.json({ nas_id: 3, state: 'reverted' })
    }))
    await openTab()
    fireEvent.click(screen.getByRole('button', { name: 'Mark broken-box resolved' }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(calls).toEqual([])
    fireEvent.click(screen.getByRole('button', { name: 'Mark broken-box resolved' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByLabelText('The previous secret'))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Mark resolved' }))
    await waitFor(() => expect(calls).toEqual([{ outcome: 'previous' }]))
  })

  it('hides the manual review actions from an admin', async () => {
    mockRole = 'admin'
    await openTab()
    expect(screen.queryByRole('button', { name: /Show secrets/ })).toBeNull()
    expect(screen.queryByRole('button', { name: /resolved/ })).toBeNull()
  })

  it.each(['admin', 'helpdesk', 'auditor'])('hides the dry run controls of the second tab from %s', async (role) => {
    mockRole = role
    renderPage()
    await screen.findByText('sw-core')
    fireEvent.click(screen.getByRole('tab', { name: 'RADIUS secrets' }))
    await screen.findByText('range-box')
    expect(screen.queryByRole('button', { name: /Dry run/ })).toBeNull()
  })
})

describe('Credential rotation menu entry', () => {
  const renderLayout = () => render(<MemoryRouter><ModulesProvider><Layout /></ModulesProvider></MemoryRouter>)
  const modules = (enabled) => http.get('/api/modules', () =>
    HttpResponse.json([{ key: 'credential_rotation', name: 'Credential rotation', description: '', enabled, requires: [] }]))

  it('is hidden while credential_rotation is off', async () => {
    server.use(modules(false))
    renderLayout()
    await screen.findByRole('link', { name: 'Modules' })
    await waitFor(() => expect(screen.queryByRole('link', { name: 'Credential Rotation' })).toBeNull())
  })

  it.each(['superadmin', 'admin', 'helpdesk', 'auditor'])('is shown to %s while the module is on', async (role) => {
    mockRole = role
    server.use(modules(true))
    renderLayout()
    expect(await screen.findByRole('link', { name: 'Credential Rotation' })).toBeInTheDocument()
  })

  it('is not shown to readonly', async () => {
    mockRole = 'readonly'
    server.use(modules(true))
    renderLayout()
    await screen.findByRole('link', { name: 'Dashboard' })
    await waitFor(() => expect(screen.queryByRole('link', { name: 'Credential Rotation' })).toBeNull())
  })
})
