/**
 * BackupIndicator — header backup status chip (#157).
 */
import React from 'react'
import { render, screen } from '@testing-library/react'
import { describe, it, expect } from 'vitest'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import BackupIndicator from '../components/BackupIndicator'

function renderWith(body, status = 200) {
  server.use(http.get('/api/system/backup-status', () => HttpResponse.json(body, { status })))
  return render(<BackupIndicator />)
}

const RUN = { ok: true, last_attempt: '2026-12-05T02:30:40Z', last_success: '2026-12-05T02:30:40Z', file: '20261205T023000Z.mbstream.gz', error: null }
const OK = { alert: false, reasons: [], full: RUN, binlogs: { ...RUN, file: null } }

describe('BackupIndicator', () => {
  it('is green when the last backups succeeded', async () => {
    renderWith(OK)
    const chip = await screen.findByTestId('backup-indicator')
    expect(chip).toHaveAttribute('data-state', 'ok')
    expect(chip.title).toMatch(/2026-12-05T02:30:40Z/)
  })

  it('is red and says why when a backup failed', async () => {
    renderWith({ ...OK, alert: true, reasons: ['last full backup failed: disk full'] })
    const chip = await screen.findByTestId('backup-indicator')
    expect(chip).toHaveAttribute('data-state', 'alert')
    expect(chip.title).toMatch(/last full backup failed: disk full/)
  })

  it('is red when the status cannot be read', async () => {
    renderWith({ detail: 'boom' }, 500)
    const chip = await screen.findByTestId('backup-indicator')
    expect(chip).toHaveAttribute('data-state', 'alert')
    expect(chip.title).toMatch(/unavailable/i)
  })

  it('shows a running full backup with its percentage and time left (#194)', async () => {
    renderWith({ ...OK, running: { started_at: '2026-12-05T02:30:00Z', percent: 40, eta_seconds: 240 } })
    const chip = await screen.findByTestId('backup-indicator')
    expect(chip).toHaveAttribute('data-state', 'running')
    expect(chip.title).toBe('Full backup running: 40 %, about 4 min left')
  })

  it('says the backup is finishing once it reaches 100 % (#194)', async () => {
    renderWith({ ...OK, running: { started_at: '2026-12-05T02:30:00Z', percent: 100, eta_seconds: null } })
    const chip = await screen.findByTestId('backup-indicator')
    expect(chip.title).toBe('Full backup running: finishing')
  })

  it('keeps the alert reasons while the first backup runs (#194)', async () => {
    renderWith({ alert: true, reasons: ['no backup recorded'], full: null, binlogs: null,
      running: { started_at: '2026-12-05T02:30:00Z', percent: null, eta_seconds: null } })
    const chip = await screen.findByTestId('backup-indicator')
    expect(chip).toHaveAttribute('data-state', 'running')
    expect(chip.title).toBe('Full backup running | Backup: no backup recorded')
  })

  it('is green, not running, when running is null (#194)', async () => {
    renderWith({ ...OK, running: null })
    const chip = await screen.findByTestId('backup-indicator')
    expect(chip).toHaveAttribute('data-state', 'ok')
  })
})
