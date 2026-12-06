/**
 * Nodes page (#158) — read-only view of the HA nodes and their last heartbeat.
 */
import React from 'react'
import { render, screen, within } from '@testing-library/react'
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

function renderPage(body, status = 200) {
  server.use(http.get('/api/nodes', () => HttpResponse.json(body, { status })))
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

  it('offers no actions', async () => {
    renderPage({
      thresholds: THRESHOLDS,
      nodes: [{ ...BASE, node_name: 'radius-b', status: 'green' }],
    })
    await screen.findByTestId('node-row')
    expect(screen.queryByRole('button')).toBeNull()
  })
})
