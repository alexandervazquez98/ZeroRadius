/**
 * Nodes page (#158) — read-only view of the HA nodes and their last heartbeat.
 */
import React from 'react'
import { render, screen, within, fireEvent } from '@testing-library/react'
import { describe, it, expect } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import Nodes from '../pages/Nodes'

const BASE = {
  node_role: 'replica',
  reasons: [],
  sent_at: '2026-12-05T11:59:50Z',
  received_at: '2026-12-05T11:59:51Z',
  first_seen_at: '2026-12-02T12:00:00Z',
  replication_lag_seconds: 2,
  queue_backlog: 0,
  status_server: 'ok',
}
const THRESHOLDS = { stale_seconds: 180, lag_warn_seconds: 60, backlog_warn: 100 }

const BACKUP = {
  alert: false,
  reasons: [],
  full: {
    ok: true, last_attempt: '2026-12-05T02:31:40Z', last_success: '2026-12-05T02:31:40Z',
    file: '20261205T023000Z.mbstream.gz', error: null, started_at: '2026-12-05T02:30:00Z',
    finished_at: '2026-12-05T02:31:40Z', duration_seconds: 100, size_bytes: 5242880,
  },
  binlogs: { ok: true, last_attempt: '2026-12-05T11:55:00Z', last_success: '2026-12-05T11:55:00Z', file: null, error: null },
  next_full_at: '2026-12-06T02:30:00Z',
}

function renderPage(body, status = 200) {
  server.use(
    http.get('/api/nodes', () => HttpResponse.json(body, { status })),
    http.get('/api/system/backup-status', () => HttpResponse.json(BACKUP)),
  )
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <Nodes />
    </QueryClientProvider>
  )
}

describe('Nodes page', () => {
  it('renders one row per node with status and reasons for yellow and red', async () => {
    renderPage({
      thresholds: THRESHOLDS,
      nodes: [
        { ...BASE, node_name: 'radius-a', node_role: 'primary', status: 'green', replication_lag_seconds: null },
        { ...BASE, node_name: 'radius-b', status: 'yellow', reasons: ['replication lag 75 s'], replication_lag_seconds: 75 },
        {
          ...BASE,
          node_name: 'radius-c',
          status: 'red',
          reasons: ['unreachable: no heartbeat for more than 180 s'],
          status_server: 'failed',
          queue_backlog: 150,
        },
      ],
    })

    const rows = await screen.findAllByTestId('node-row')
    expect(rows).toHaveLength(3)

    const [a, b, c] = rows
    expect(within(a).getByTestId('node-status')).toHaveAttribute('data-status', 'green')
    expect(within(a).getByText('radius-a')).toBeInTheDocument()
    expect(within(a).getByText('primary')).toBeInTheDocument()
    expect(within(a).queryByTestId('node-reasons')).toBeNull()

    expect(within(b).getByTestId('node-status')).toHaveAttribute('data-status', 'yellow')
    expect(within(b).getByTestId('node-reasons')).toHaveTextContent('replication lag 75 s')

    expect(within(c).getByTestId('node-status')).toHaveAttribute('data-status', 'red')
    expect(within(c).getByTestId('node-reasons')).toHaveTextContent(
      'unreachable: no heartbeat for more than 180 s'
    )
    expect(within(c).getByText('150')).toBeInTheDocument()
    expect(within(c).getByText('failed')).toBeInTheDocument()
  })

  it('shows the absolute heartbeat time in a tooltip', async () => {
    renderPage({
      thresholds: THRESHOLDS,
      nodes: [{ ...BASE, node_name: 'radius-b', status: 'green' }],
    })
    const cell = await screen.findByTestId('node-last-heartbeat')
    expect(cell.title).toMatch(/2026-12-05/)
  })

  it('explains that nodes appear after their first heartbeat when empty', async () => {
    renderPage({ thresholds: THRESHOLDS, nodes: [] })
    expect(await screen.findByText(/after their first heartbeat/i)).toBeInTheDocument()
    expect(screen.queryByTestId('node-row')).toBeNull()
  })

  it('shows an error state when the request fails', async () => {
    renderPage({ detail: 'boom' }, 500)
    expect(await screen.findByRole('alert')).toHaveTextContent(/could not load nodes/i)
  })

  it('offers no topology actions: the only buttons open node details', async () => {
    renderPage({
      thresholds: THRESHOLDS,
      nodes: [{ ...BASE, node_name: 'radius-b', status: 'green' }],
    })
    await screen.findByTestId('node-row')
    const buttons = screen.queryAllByRole('button')
    expect(buttons.map((b) => b.getAttribute('aria-label'))).toEqual(['Details for radius-b'])
  })

  it('shows the latest backup card (#199)', async () => {
    renderPage({ thresholds: THRESHOLDS, nodes: [] })
    const card = await screen.findByTestId('latest-backup')
    expect(await within(card).findByTestId('backup-result')).toHaveTextContent('Succeeded')
  })

  it('opens the details of a replica with every heartbeat field and closes them (#199)', async () => {
    renderPage({
      thresholds: THRESHOLDS,
      nodes: [{ ...BASE, node_name: 'radius-b', status: 'yellow', reasons: ['replication lag 75 s'], replication_lag_seconds: 75 }],
    })
    fireEvent.click(await screen.findByRole('button', { name: 'Details for radius-b' }))

    const panel = screen.getByRole('dialog', { name: 'Node radius-b' })
    const row = (label) => within(panel).getByTestId(`detail-${label}`)
    expect(row('role')).toHaveTextContent('replica')
    expect(row('status')).toHaveTextContent('Degraded')
    expect(row('status')).toHaveTextContent('replication lag 75 s')
    expect(row('first-seen')).toHaveTextContent('2026-12-02 12:00:00 UTC')
    expect(row('sent')).toHaveTextContent('2026-12-05 11:59:50 UTC')
    expect(row('received')).toHaveTextContent('2026-12-05 11:59:51 UTC')
    expect(row('since')).toHaveTextContent(/^\d+ s$/)
    expect(row('stale')).toHaveTextContent('180 s')
    expect(row('lag')).toHaveTextContent('75 s (warn above 60 s)')
    expect(row('backlog')).toHaveTextContent('0 (warn above 100)')
    expect(row('status-server')).toHaveTextContent('ok')
    expect(within(panel).queryByTestId('detail-backup')).toBeNull()

    fireEvent.click(within(panel).getByRole('button', { name: 'Close' }))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getAllByTestId('node-row')).toHaveLength(1)
  })

  it('marks replica-only fields n/a on the primary and shows its latest backup (#199)', async () => {
    renderPage({
      thresholds: THRESHOLDS,
      nodes: [{ ...BASE, node_name: 'radius-a', node_role: 'primary', status: 'green', replication_lag_seconds: null }],
    })
    fireEvent.click(await screen.findByRole('button', { name: 'Details for radius-a' }))

    const panel = screen.getByRole('dialog', { name: 'Node radius-a' })
    expect(within(panel).getByTestId('detail-lag')).toHaveTextContent('n/a')
    expect(await within(panel).findByTestId('detail-backup')).toHaveTextContent(
      'Succeeded, finished 2026-12-05 02:31:40 UTC'
    )
  })

  it('shows each node version and the drift reason (#249)', async () => {
    renderPage({
      thresholds: THRESHOLDS,
      nodes: [
        { ...BASE, node_name: 'radius-a', node_role: 'primary', status: 'green', version: '1.12.0' },
        {
          ...BASE,
          node_name: 'radius-b',
          status: 'yellow',
          version: '1.11.1',
          reasons: ['version 1.11.1 differs from primary 1.12.0'],
        },
        { ...BASE, node_name: 'radius-c', status: 'green', version: null },
      ],
    })
    expect(await screen.findByRole('columnheader', { name: 'Version' })).toBeInTheDocument()
    const versions = screen.getAllByTestId('node-version').map((c) => c.textContent)
    expect(versions).toEqual(['1.12.0', '1.11.1', '—'])
    const [, rowB] = screen.getAllByTestId('node-row')
    expect(within(rowB).getByTestId('node-reasons')).toHaveTextContent(
      'version 1.11.1 differs from primary 1.12.0'
    )

    fireEvent.click(screen.getByRole('button', { name: 'Details for radius-b' }))
    const panel = screen.getByRole('dialog', { name: 'Node radius-b' })
    expect(within(panel).getByTestId('detail-version')).toHaveTextContent('1.11.1')
  })

  it('shows the backups of each node and their alerts (#335)', async () => {
    renderPage({
      thresholds: THRESHOLDS,
      nodes: [
        {
          ...BASE, node_name: 'radius-b', status: 'green',
          backup: {
            alert: true, reasons: ['the last full backup failed'],
            last_full_at: '2026-12-04T02:31:00Z', last_full_size_bytes: 5242880,
            last_binlog_at: '2026-12-05T11:55:00Z', free_bytes: 10737418240,
          },
        },
        { ...BASE, node_name: 'radius-c', status: 'green', backup: null },
      ],
    })

    const [b, c] = await screen.findAllByTestId('node-row')
    expect(within(b).getByTestId('node-backup')).toHaveTextContent('5.0 MB')
    expect(within(b).getByTestId('node-backup')).toHaveTextContent('the last full backup failed')
    // The health of the node is a separate matter.
    expect(within(b).getByTestId('node-status')).toHaveAttribute('data-status', 'green')
    expect(within(c).getByTestId('node-backup')).toHaveTextContent('—')

    fireEvent.click(within(b).getByRole('button', { name: 'Details for radius-b' }))
    expect(screen.getByTestId('detail-backup')).toHaveTextContent('2026-12-04 02:31:00 UTC')
    expect(screen.getByTestId('detail-binlogs')).toHaveTextContent('2026-12-05 11:55:00 UTC')
    expect(screen.getByTestId('detail-backup-free')).toHaveTextContent('10.0 GB')
  })
})
