/**
 * Automation page (#274): run list, run detail, superadmin-only form, menu entry.
 */
import React from 'react'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import Automation from '../pages/Automation'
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

const run = (over) => ({
  id: 7, run_uuid: 'u-7', playbook: 'zr_show_version', purpose: 'check versions', requested_by: 'root',
  state: 'successful', target_nas_ids: [1, 2], host_results: null, error: null,
  created_at: '2026-12-21T10:00:00', started_at: '2026-12-21T10:00:01', finished_at: '2026-12-21T10:00:09',
  ...over,
})
const detail = run({
  host_results: [
    { nas_id: 1, name: 'sw-core', status: 'ok', msg: 'IOS 15.2' },
    { nas_id: 2, name: 'old-box', status: 'skipped', msg: 'unsupported platform' },
  ],
  output: 'PLAY RECAP sw-core ok=1 password=********',
})
const nasItems = [
  { nas_id: 1, nasname: '10.0.0.1', shortname: 'sw-core', managed: true, model: 'ios', automation_supported: true, credential_profile_id: 3 },
  { nas_id: 2, nasname: '10.0.0.2', shortname: 'old-box', managed: true, model: 'weird', automation_supported: false, credential_profile_id: 3 },
  { nas_id: 3, nasname: '10.0.0.3', shortname: 'bare', managed: false, model: null, credential_profile_id: null },
]

let posted
beforeEach(() => {
  mockRole = 'superadmin'
  posted = []
  server.use(
    http.get('/api/automation/runs', () => HttpResponse.json({ total: 2, items: [run({}), run({ id: 6, state: 'error', requested_by: 'ana' })] })),
    http.get('/api/automation/runs/7', () => HttpResponse.json(detail)),
    http.get('/api/device-access/nas', () => HttpResponse.json({ items: nasItems, total: 3 })),
    http.post('/api/automation/runs', async ({ request }) => {
      posted.push(await request.json())
      return HttpResponse.json(run({ id: 8, state: 'pending', host_results: null }), { status: 201 })
    }),
  )
})

describe('Automation', () => {
  it('offers the devices of every page of the NAS list', async () => {
    const all = Array.from({ length: 401 }, (_, i) => ({ ...nasItems[0], nas_id: i + 1, shortname: `sw-${i + 1}` }))
    server.use(http.get('/api/device-access/nas', ({ request }) => {
      const p = new URL(request.url).searchParams
      const skip = Number(p.get('skip') || 0)
      return HttpResponse.json({ items: all.slice(skip, skip + Number(p.get('limit'))), total: all.length })
    }))
    render(<MemoryRouter><Automation /></MemoryRouter>)
    expect(await screen.findByLabelText(/^sw-401 /)).toBeInTheDocument()
    expect(screen.getByLabelText(/^sw-1 /)).toBeInTheDocument()
  })

  it('lists the runs with state, playbook, requester and targets', async () => {
    render(<MemoryRouter><Automation /></MemoryRouter>)
    await screen.findByText('#7')
    const row = screen.getByText('#7').closest('tr')
    expect(within(row).getByText('successful')).toBeInTheDocument()
    expect(within(row).getByText('zr_show_version')).toBeInTheDocument()
    expect(within(row).getByText('root')).toBeInTheDocument()
    expect(within(row).getByText('2')).toBeInTheDocument()
    expect(within(screen.getByText('#6').closest('tr')).getByText('error')).toBeInTheDocument()
  })

  it('shows the per-host results and the masked output of a run', async () => {
    render(<MemoryRouter><Automation /></MemoryRouter>)
    fireEvent.click(await screen.findByText('#7'))
    const panel = await screen.findByRole('region', { name: 'Run detail' })
    expect(within(panel).getByText('sw-core')).toBeInTheDocument()
    expect(within(panel).getByText('IOS 15.2')).toBeInTheDocument()
    expect(within(panel).getByText('unsupported platform')).toBeInTheDocument()
    expect(within(panel).getByText(/password=\*{8}/)).toBeInTheDocument()
  })

  it('lets a superadmin run the playbook on supported, managed devices only', async () => {
    render(<MemoryRouter><Automation /></MemoryRouter>)
    const form = await screen.findByRole('form', { name: 'Run playbook' })
    await within(form).findByLabelText(/sw-core/)
    expect(within(form).queryByLabelText(/old-box/)).toBeNull()
    expect(within(form).queryByLabelText(/bare/)).toBeNull()
    fireEvent.click(within(form).getByLabelText(/sw-core/))
    fireEvent.change(within(form).getByLabelText('Purpose'), { target: { value: 'audit' } })
    fireEvent.click(within(form).getByRole('button', { name: /Run/ }))
    await waitFor(() => expect(posted).toEqual([{ playbook: 'zr_show_version', nas_ids: [1], purpose: 'audit' }]))
    expect(await screen.findByRole('region', { name: 'Run detail' })).toHaveTextContent('Run #8')
  })

  const many = [
    { ...nasItems[0], category_id: 1, category_name: 'Core' },
    { ...nasItems[0], nas_id: 11, nasname: '10.0.0.11', shortname: 'tower-a', model: 'moxa', category_id: 2, category_name: 'Towers' },
    { ...nasItems[0], nas_id: 12, nasname: '10.0.0.12', shortname: 'tower-b', category_id: 2, category_name: 'Towers' },
  ]
  const openForm = async (items = many) => {
    server.use(http.get('/api/device-access/nas', () => HttpResponse.json({ items, total: items.length })))
    render(<MemoryRouter><Automation /></MemoryRouter>)
    const form = within(await screen.findByRole('form', { name: 'Run playbook' }))
    await form.findByLabelText(new RegExp(items[0].shortname))
    return form
  }

  it('filters the devices by category and text, and selects all the ones shown', async () => {
    const form = await openForm()
    fireEvent.change(form.getByLabelText('Device category'), { target: { value: '2' } })
    expect(form.queryByLabelText(/sw-core/)).toBeNull()
    fireEvent.click(form.getByRole('button', { name: 'Select all shown (2)' }))
    expect(form.getByText('2 selected')).toBeInTheDocument()

    fireEvent.change(form.getByLabelText('Search devices'), { target: { value: 'MOXA' } })
    expect(form.queryByLabelText(/tower-b/)).toBeNull()
    expect(form.getByText('2 selected, 1 hidden by the filters')).toBeInTheDocument()

    fireEvent.change(form.getByLabelText('Purpose'), { target: { value: 'audit' } })
    fireEvent.click(form.getByRole('button', { name: 'Run' }))
    await waitFor(() => expect(posted[0].nas_ids).toEqual([11, 12]))
  })

  it('selects every device without filters and can clear the selection', async () => {
    const form = await openForm()
    fireEvent.click(form.getByRole('button', { name: 'Select all shown (3)' }))
    expect(form.getByText('3 selected')).toBeInTheDocument()
    fireEvent.click(form.getByRole('button', { name: 'Clear selection' }))
    expect(form.getByText('0 selected')).toBeInTheDocument()
  })

  it('does not run on more devices than one run allows', async () => {
    const form = await openForm(Array.from({ length: 101 }, (_, i) => ({ ...nasItems[0], nas_id: i + 1, shortname: `box-${i + 1}x` })))
    fireEvent.click(form.getByRole('button', { name: 'Select all shown (101)' }))
    fireEvent.change(form.getByLabelText('Purpose'), { target: { value: 'audit' } })
    expect(form.getByText(/at most 100 devices/)).toBeInTheDocument()
    expect(form.getByRole('button', { name: 'Run' })).toBeDisabled()
  })

  it('names the devices of each run and searches the runs on the server', async () => {
    const queries = []
    server.use(http.get('/api/automation/runs', ({ request }) => {
      const q = new URL(request.url).searchParams.get('q')
      queries.push(q)
      return HttpResponse.json(q === 'zzz' ? { total: 0, items: [] }
        : { total: 1, items: [run({ target_nas_ids: [1, 2, 3, 4, 5], target_names: ['a1', 'b2', 'c3', 'd4', 'e5'] })] })
    }))
    render(<MemoryRouter><Automation /></MemoryRouter>)
    const cell = await screen.findByText('a1, b2, c3 +2 more')
    expect(cell).toHaveAttribute('title', 'a1, b2, c3, d4, e5')
    fireEvent.change(screen.getByLabelText('Search runs'), { target: { value: ' d4 ' } })
    await waitFor(() => expect(queries.at(-1)).toBe('d4'))
    fireEvent.change(screen.getByLabelText('Search runs'), { target: { value: 'zzz' } })
    expect(await screen.findByText('No matches.')).toBeInTheDocument()
  })

  it('shows the refusal of the backend', async () => {
    server.use(http.post('/api/automation/runs', () =>
      HttpResponse.json({ detail: 'Automation runs only on the primary node' }, { status: 409 })))
    render(<MemoryRouter><Automation /></MemoryRouter>)
    const form = await screen.findByRole('form', { name: 'Run playbook' })
    fireEvent.click(await within(form).findByLabelText(/sw-core/))
    fireEvent.change(within(form).getByLabelText('Purpose'), { target: { value: 'audit' } })
    fireEvent.click(within(form).getByRole('button', { name: /Run/ }))
    expect(await within(form).findByRole('alert')).toHaveTextContent('Automation runs only on the primary node')
  })

  it.each(['admin', 'auditor'])('hides the run form from %s', async (role) => {
    mockRole = role
    render(<MemoryRouter><Automation /></MemoryRouter>)
    await screen.findByText('#7')
    expect(screen.queryByRole('form', { name: 'Run playbook' })).toBeNull()
  })
})

describe('Automation menu entry', () => {
  const renderLayout = () => render(<MemoryRouter><ModulesProvider><Layout /></ModulesProvider></MemoryRouter>)
  const modules = (enabled) => http.get('/api/modules', () =>
    HttpResponse.json([{ key: 'credential_rotation', name: 'Credential rotation', description: '', enabled, requires: [] }]))

  it('is hidden while credential_rotation is off', async () => {
    server.use(modules(false))
    renderLayout()
    await screen.findByRole('link', { name: 'Modules' })
    await waitFor(() => expect(screen.queryByRole('link', { name: 'Automation' })).toBeNull())
  })

  it('is shown while credential_rotation is on', async () => {
    server.use(modules(true))
    renderLayout()
    expect(await screen.findByRole('link', { name: 'Automation' })).toBeInTheDocument()
  })
})
