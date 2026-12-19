/**
 * LatestBackupCard — latest full backup on the Nodes page (#199).
 */
import React from 'react'
import { render, screen, within } from '@testing-library/react'
import { describe, it, expect } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import LatestBackupCard from '../components/LatestBackupCard'

const FULL = {
  ok: true,
  last_attempt: '2026-12-05T02:31:40Z',
  last_success: '2026-12-05T02:31:40Z',
  file: '20261205T023000Z.mbstream.gz',
  error: null,
  started_at: '2026-12-05T02:30:00Z',
  finished_at: '2026-12-05T02:31:40Z',
  duration_seconds: 100,
  size_bytes: 5 * 1024 * 1024,
}
const BINLOGS = { ok: true, last_attempt: '2026-12-05T11:55:00Z', last_success: '2026-12-05T11:55:00Z', file: null, error: null }
const OK = { alert: false, reasons: [], full: FULL, binlogs: BINLOGS, next_full_at: '2026-12-06T02:30:00Z' }

function renderCard(body, status = 200) {
  server.use(http.get('/api/system/backup-status', () => HttpResponse.json(body, { status })))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <LatestBackupCard />
    </QueryClientProvider>
  )
}

const field = (card, label) => within(card).getByTestId(`backup-${label}`)

describe('LatestBackupCard', () => {
  it('shows result, start, end, duration, size, file, last binlog copy and next run', async () => {
    renderCard(OK)
    const card = await screen.findByTestId('latest-backup')

    expect(card).toHaveAttribute('data-state', 'ok')
    expect(field(card, 'result')).toHaveTextContent('Succeeded')
    expect(field(card, 'started')).toHaveTextContent('2026-12-05 02:30:00 UTC')
    expect(field(card, 'finished')).toHaveTextContent('2026-12-05 02:31:40 UTC')
    expect(field(card, 'duration')).toHaveTextContent('1 min 40 s')
    expect(field(card, 'size')).toHaveTextContent('5.0 MB')
    expect(field(card, 'file')).toHaveTextContent('20261205T023000Z.mbstream.gz')
    expect(field(card, 'binlogs')).toHaveTextContent('2026-12-05 11:55:00 UTC')
    expect(field(card, 'next')).toHaveTextContent('2026-12-06 02:30 UTC')
    expect(field(card, 'next')).toHaveTextContent(/local/)
    expect(within(card).queryByTestId('backup-reasons')).toBeNull()
  })

  it('turns red with the reasons when the backup status is in alert', async () => {
    renderCard({
      ...OK,
      alert: true,
      reasons: ['last full backup failed: disk full'],
      full: { ...FULL, ok: false, error: 'disk full', size_bytes: null, file: null },
    })
    const card = await screen.findByTestId('latest-backup')

    expect(card).toHaveAttribute('data-state', 'alert')
    expect(field(card, 'result')).toHaveTextContent('Failed')
    expect(within(card).getByTestId('backup-reasons')).toHaveTextContent('last full backup failed: disk full')
    expect(field(card, 'size')).toHaveTextContent('—')
  })

  it('says so when no full backup is recorded', async () => {
    renderCard({ alert: true, reasons: ['no backup recorded'], full: null, binlogs: null, next_full_at: null })
    const card = await screen.findByTestId('latest-backup')

    expect(card).toHaveTextContent('No full backup recorded')
    expect(field(card, 'next')).toHaveTextContent('—')
  })

  it('shows a dash for details a backup recorded before #197 lacks', async () => {
    renderCard({ ...OK, full: { ...FULL, started_at: null, finished_at: null, duration_seconds: null, size_bytes: null } })
    const card = await screen.findByTestId('latest-backup')

    expect(field(card, 'started')).toHaveTextContent('—')
    expect(field(card, 'duration')).toHaveTextContent('—')
    expect(field(card, 'size')).toHaveTextContent('—')
  })

  it('shows an error when the status cannot be read', async () => {
    renderCard({ detail: 'boom' }, 500)
    const card = await screen.findByTestId('latest-backup')
    expect(card).toHaveAttribute('data-state', 'alert')
    expect(card).toHaveTextContent(/backup status unavailable/i)
  })
})
