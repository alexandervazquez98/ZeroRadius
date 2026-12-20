/**
 * Nodes page (#251): update state per replica, "Update to vX" for a
 * superadmin, password-confirmed authorize and cancel.
 */
import React from 'react'
import { render, screen, within, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import Nodes from '../pages/Nodes'

vi.mock('../context/AuthContext', () => ({
  useAuth: vi.fn(),
}))
import { useAuth } from '../context/AuthContext'

const BASE = {
  reasons: [],
  sent_at: '2026-12-05T11:59:50Z',
  received_at: '2026-12-05T11:59:51Z',
  first_seen_at: '2026-12-02T12:00:00Z',
  replication_lag_seconds: 2,
  queue_backlog: 0,
  status_server: 'ok',
}
const THRESHOLDS = { stale_seconds: 180, lag_warn_seconds: 60, backlog_warn: 100 }
const SHA = '0123456789abcdef0123456789abcdef01234567'
const BACKUP = { alert: false, reasons: [], full: null, binlogs: null, next_full_at: null }

const UPDATE = {
  state: 'update available',
  target_version: '1.13.0',
  order_id: null,
  order_state: null,
  authorized_by: null,
  authorized_at: null,
  expires_at: null,
  offer: { version: '1.13.0', tag: 'v1.13.0', commit_sha: SHA },
  blocked_reason: null,
}

function body(update, health = { version: '1.13.0', healthy_since: '2026-12-05T08:47:00Z', healthy_seconds: 11520, soak_seconds: 3600 }) {
  return {
    thresholds: THRESHOLDS,
    primary_health: health,
    nodes: [
      { ...BASE, node_name: 'radius-a', node_role: 'primary', status: 'green', version: '1.13.0', update: null },
      { ...BASE, node_name: 'radius-b', node_role: 'replica', status: 'yellow', version: '1.12.0', update },
    ],
  }
}

let nodesCalls
function renderPage(payload) {
  nodesCalls = 0
  server.use(
    http.get('/api/nodes', () => {
      nodesCalls += 1
      return HttpResponse.json(payload)
    }),
    http.get('/api/system/backup-status', () => HttpResponse.json(BACKUP)),
  )
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <Nodes />
    </QueryClientProvider>
  )
}

const replicaRow = async () => (await screen.findAllByTestId('node-row'))[1]

describe('Nodes page: update orders (#251)', () => {
  beforeEach(() => {
    useAuth.mockReturnValue({ role: 'superadmin' })
  })

  it('shows the update state, the button and how long the primary has been healthy', async () => {
    renderPage(body(UPDATE))
    const row = await replicaRow()
    expect(within(row).getByTestId('node-update-state')).toHaveTextContent('update available')
    expect(within(row).getByRole('button', { name: 'Update to v1.13.0' })).toBeInTheDocument()
    expect(within(row).getByTestId('primary-healthy')).toHaveTextContent(
      'primary healthy on v1.13.0 for 3 h 12 min'
    )
  })

  it('shows the state but no buttons to an admin', async () => {
    useAuth.mockReturnValue({ role: 'admin' })
    renderPage(body(UPDATE))
    const row = await replicaRow()
    expect(within(row).getByTestId('node-update-state')).toHaveTextContent('update available')
    expect(within(row).queryByRole('button', { name: /Update to/ })).toBeNull()
    expect(within(row).getByTestId('primary-healthy')).toBeInTheDocument()
  })

  it('shows the blocked reason as text instead of a button', async () => {
    renderPage(
      body(
        { ...UPDATE, offer: null, blocked_reason: 'soak not reached: the primary has been healthy on 1.13.0 for 5 min of the 60 min required' },
        { version: '1.13.0', healthy_since: '2026-12-05T11:55:00Z', healthy_seconds: 300, soak_seconds: 3600 },
      )
    )
    const row = await replicaRow()
    expect(within(row).queryByRole('button', { name: /Update to/ })).toBeNull()
    expect(within(row).getByTestId('update-blocked')).toHaveTextContent('soak not reached')
    expect(within(row).getByTestId('primary-healthy')).toHaveTextContent('for 5 min')
  })

  it.each([
    ['up to date', 'up to date'],
    ['updated', 'updated'],
    ['rolled back', 'rolled back'],
    ['failed', 'failed'],
    ['expired', 'expired'],
  ])('labels the %s state', async (state, label) => {
    renderPage(body({ ...UPDATE, state, offer: null }))
    const row = await replicaRow()
    expect(within(row).getByTestId('node-update-state')).toHaveTextContent(label)
  })

  it('has no update cell content for the primary', async () => {
    renderPage(body(UPDATE))
    const [primary] = await screen.findAllByTestId('node-row')
    expect(within(primary).queryByTestId('node-update-state')).toBeNull()
    expect(within(primary).queryByRole('button', { name: /Update to/ })).toBeNull()
  })

  it('confirms with node, versions, tag, short SHA and password, then authorizes', async () => {
    let posted
    server.use(
      http.post('/api/nodes/radius-b/update-orders', async ({ request }) => {
        posted = await request.json()
        return HttpResponse.json({ id: 7 }, { status: 201 })
      }),
    )
    renderPage(body(UPDATE))
    fireEvent.click(within(await replicaRow()).getByRole('button', { name: 'Update to v1.13.0' }))

    const dialog = screen.getByRole('dialog', { name: 'Update radius-b' })
    expect(dialog).toHaveTextContent('1.12.0')
    expect(dialog).toHaveTextContent('1.13.0')
    expect(dialog).toHaveTextContent('v1.13.0')
    expect(dialog).toHaveTextContent('0123456')
    expect(dialog).not.toHaveTextContent(SHA)

    fireEvent.change(within(dialog).getByLabelText('Your password'), { target: { value: 'Secret123!' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Authorize update' }))

    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Update radius-b' })).toBeNull())
    expect(posted).toEqual({ password: 'Secret123!' })
    await waitFor(() => expect(nodesCalls).toBeGreaterThan(1))
  })

  it('shows the server reason and keeps the modal open when it refuses', async () => {
    server.use(
      http.post('/api/nodes/radius-b/update-orders', () =>
        HttpResponse.json({ detail: 'Incorrect password' }, { status: 403 })),
    )
    renderPage(body(UPDATE))
    fireEvent.click(within(await replicaRow()).getByRole('button', { name: 'Update to v1.13.0' }))
    const dialog = screen.getByRole('dialog', { name: 'Update radius-b' })
    fireEvent.change(within(dialog).getByLabelText('Your password'), { target: { value: 'wrong' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Authorize update' }))

    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Incorrect password')
    expect(screen.getByRole('dialog', { name: 'Update radius-b' })).toBeInTheDocument()
  })

  it('does not submit without a password', async () => {
    renderPage(body(UPDATE))
    fireEvent.click(within(await replicaRow()).getByRole('button', { name: 'Update to v1.13.0' }))
    const dialog = screen.getByRole('dialog', { name: 'Update radius-b' })
    expect(within(dialog).getByRole('button', { name: 'Authorize update' })).toBeDisabled()
  })

  it('offers Cancel on a pending order and cancels it with the password', async () => {
    let posted
    server.use(
      http.post('/api/nodes/update-orders/7/cancel', async ({ request }) => {
        posted = await request.json()
        return HttpResponse.json({ id: 7, state: 'cancelled' })
      }),
    )
    renderPage(
      body({
        ...UPDATE,
        state: 'updating',
        order_id: 7,
        order_state: 'pending',
        authorized_by: 'alice',
        authorized_at: '2026-12-05T11:50:00Z',
        expires_at: '2026-12-05T12:20:00Z',
        offer: null,
      })
    )
    const row = await replicaRow()
    expect(within(row).getByTestId('node-update-state')).toHaveTextContent('updating')
    expect(within(row).getByTestId('update-order')).toHaveTextContent('alice')
    expect(within(row).queryByRole('button', { name: /Update to/ })).toBeNull()

    fireEvent.click(within(row).getByRole('button', { name: 'Cancel update' }))
    const dialog = screen.getByRole('dialog', { name: 'Cancel update of radius-b' })
    fireEvent.change(within(dialog).getByLabelText('Your password'), { target: { value: 'Secret123!' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel order' }))

    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Cancel update of radius-b' })).toBeNull())
    expect(posted).toEqual({ password: 'Secret123!' })
  })

  it('offers no Cancel once the replica started the order, nor to an admin', async () => {
    renderPage(body({ ...UPDATE, state: 'updating', order_id: 7, order_state: 'running', offer: null }))
    expect(within(await replicaRow()).queryByRole('button', { name: 'Cancel update' })).toBeNull()
  })

  it('hides Cancel from an admin', async () => {
    useAuth.mockReturnValue({ role: 'admin' })
    renderPage(body({ ...UPDATE, state: 'updating', order_id: 7, order_state: 'pending', offer: null }))
    expect(within(await replicaRow()).queryByRole('button', { name: 'Cancel update' })).toBeNull()
  })

  it('shows the last update agent report in the node details (#252)', async () => {
    const payload = body(UPDATE)
    payload.nodes[1].update_report = { order_id: 7, state: 'rolled_back' }
    renderPage(payload)
    fireEvent.click(await screen.findByRole('button', { name: 'Details for radius-b' }))
    const panel = screen.getByRole('dialog', { name: 'Node radius-b' })
    expect(within(panel).getByTestId('detail-update-report')).toHaveTextContent('#7 rolled_back')
  })

  it('shows a dash when the update agent sent no report (#252)', async () => {
    renderPage(body(UPDATE))
    fireEvent.click(await screen.findByRole('button', { name: 'Details for radius-b' }))
    const panel = screen.getByRole('dialog', { name: 'Node radius-b' })
    expect(within(panel).getByTestId('detail-update-report')).toHaveTextContent('—')
  })
})
