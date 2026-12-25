/**
 * Change control page (#272).
 */
import React from 'react'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import dayjs from 'dayjs'
import { server } from './mocks/server'
import ChangeControl from '../pages/ChangeControl'
import { missingBefore, recordState } from '../components/change-control/RecordsTable'

const auth = vi.hoisted(() => ({ role: 'admin' }))
vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({ role: auth.role, hasRole: (roles) => roles.includes(auth.role) }),
}))

const commit = {
  id: 7, nas_id: 1, nas_name: 'sw-core', commit: 'abcdef1234567890', committed_at: '2026-12-20T10:00:00',
  first_change_at: '2026-12-20T09:10:00', last_change_at: '2026-12-20T10:00:00', time_source: 'interval',
  change_id: null, linked_by: null, authors: [{ type: 'unknown', name: null }],
}
const record = {
  id: 3, type: 'emergency', reason: 'Replace uplink', ticket: 'CHG-9', window_start: '2026-12-20T09:00:00',
  window_end: '2026-12-20T10:00:00', created_by: 'alex', created_at: '2026-12-20T11:00:00', cancelled_by: null,
  cancelled_at: null, late: true, devices: [{ nas_id: 1, nas_name: 'sw-core' }], commit_count: 2,
}

let commitQueries, recordQueries, posted
beforeEach(() => {
  auth.role = 'admin'
  commitQueries = []; recordQueries = []; posted = []
  const save = (answer, status = 200) => async ({ request }) => {
    const text = await request.text()
    posted.push([new URL(request.url).pathname, text ? JSON.parse(text) : null])
    return HttpResponse.json(answer, { status })
  }
  server.use(
    http.get('/api/changes/commits', ({ request }) => {
      commitQueries.push(new URL(request.url).searchParams)
      return HttpResponse.json({ items: [commit], total: 1 })
    }),
    http.get('/api/changes/report', () => HttpResponse.json({
      target_percent: 90,
      weeks: [
        { week_start: '2026-12-21', total: 0, registered: 0, percent: null },
        { week_start: '2026-12-14', total: 10, registered: 9, percent: 90 },
        { week_start: '2026-12-07', total: 3, registered: 2, percent: 66.7 },
      ],
    })),
    http.get('/api/changes', ({ request }) => {
      recordQueries.push(new URL(request.url).searchParams)
      return HttpResponse.json({ items: [record], total: 1 })
    }),
    http.get('/api/nas', () => HttpResponse.json([
      { id: 1, nasname: '10.0.0.1', shortname: 'sw-core' }, { id: 2, nasname: '10.0.0.2', shortname: 'sw-edge' },
    ])),
    http.post('/api/changes', save(record, 201)),
    http.post('/api/changes/3/cancel', save(record)),
    http.post('/api/changes/commits/7/link', save(commit)),
  )
})

const open = async () => {
  render(<MemoryRouter><ChangeControl /></MemoryRouter>)
  await screen.findByTestId('commit-7')
}

describe('ChangeControl', () => {
  it('opens on the unregistered changes', async () => {
    await open()
    expect(commitQueries[0].get('registered')).toBe('false')
    const row = within(screen.getByTestId('commit-7'))
    expect(row.getByText('Unregistered')).toBeInTheDocument()
    expect(row.getByText(/^Between/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('tab', { name: 'All changes' }))
    await waitFor(() => expect(commitQueries.at(-1).has('registered')).toBe(false))
  })

  it.each([
    ['a service account', [{ type: 'automatic', name: null }], ['Automatic']],
    ['a RADIUS user', [{ type: 'user', name: 'alex' }], ['alex']],
    ['both', [{ type: 'automatic', name: null }, { type: 'user', name: 'alex' }], ['Automatic', 'alex']],
    ['a local account', [{ type: 'local', name: null }], ['Local account']],
    ['an AI assistant', [{ type: 'ai', name: 'robot' }], ['AI assistant: robot']],
    ['no reported user', [{ type: 'unknown', name: null }], ['Unknown']],
    ['a row without stored authors', null, ['—']],
  ])('shows the author of a change by %s', async (_, authors, labels) => {
    server.use(http.get('/api/changes/commits', () => HttpResponse.json({ items: [{ ...commit, authors }], total: 1 })))
    await open()
    const cell = screen.getByTestId('commit-7').querySelector('[data-testid="authors"]')
    expect([...cell.children].map((c) => c.textContent)).toEqual(labels)
  })

  it('filters the changes by author on the server, from the first page', async () => {
    server.use(http.get('/api/changes/commits', ({ request }) => {
      commitQueries.push(new URL(request.url).searchParams)
      return HttpResponse.json({ items: [commit], total: 60 })
    }))
    await open()
    expect(commitQueries[0].has('author')).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    await screen.findByText('Page 2 of 3')
    fireEvent.change(screen.getByLabelText('Author'), { target: { value: 'automatic' } })
    await waitFor(() => expect(commitQueries.at(-1).get('author')).toBe('automatic'))
    expect(commitQueries.at(-1).get('skip')).toBe('0')
    fireEvent.click(screen.getByRole('tab', { name: 'All changes' }))
    await waitFor(() => expect(commitQueries.at(-1).has('registered')).toBe(false))
    expect(commitQueries.at(-1).get('author')).toBe('automatic')
    fireEvent.change(screen.getByLabelText('Author'), { target: { value: 'user' } })
    await waitFor(() => expect(commitQueries.at(-1).get('author')).toBe('user'))
    fireEvent.change(screen.getByLabelText('Author'), { target: { value: 'ai' } })
    await waitFor(() => expect(commitQueries.at(-1).get('author')).toBe('ai'))
    fireEvent.click(screen.getByRole('tab', { name: 'Change records' }))
    await screen.findByTestId('record-3')
    expect(screen.queryByLabelText('Author')).toBeNull()
    expect(recordQueries.at(-1).has('author')).toBe(false)
  })

  it('shows the weekly share against the target', async () => {
    await open()
    const report = within(screen.getByRole('region', { name: 'Weekly report' }))
    expect(report.getByText('No changes')).toBeInTheDocument()
    expect(report.getByText('90%')).toBeInTheDocument()
    expect(report.getByText('66.7% · below target')).toBeInTheDocument()
  })

  it('creates a record with the window in UTC', async () => {
    await open()
    fireEvent.click(screen.getByRole('button', { name: 'New change' }))
    const form = within(screen.getByRole('dialog', { name: 'New change record' }))
    fireEvent.change(form.getByLabelText('Reason'), { target: { value: 'Add VLAN' } })
    fireEvent.change(form.getByLabelText('Start (local time)'), { target: { value: '2027-01-01T10:00' } })
    fireEvent.change(form.getByLabelText('End (local time)'), { target: { value: '2027-01-01T09:00' } })
    fireEvent.click(form.getByRole('button', { name: 'Create' }))
    expect(form.getByRole('alert')).toHaveTextContent('Select at least one NAS')
    await form.findByText('sw-edge')
    fireEvent.change(form.getByLabelText('Filter NAS'), { target: { value: 'edge' } })
    expect(form.queryByText('sw-core')).toBeNull()
    fireEvent.click(form.getByRole('checkbox'))
    fireEvent.click(form.getByRole('button', { name: 'Create' }))
    expect(form.getByRole('alert')).toHaveTextContent('The window must end after it starts')
    fireEvent.change(form.getByLabelText('End (local time)'), { target: { value: '2027-01-01T11:00' } })
    fireEvent.click(form.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(posted).toEqual([['/api/changes', {
      type: 'normal', reason: 'Add VLAN', ticket: null, nas_ids: [2],
      window_start: dayjs('2027-01-01T10:00').toISOString(), window_end: dayjs('2027-01-01T11:00').toISOString(),
    }]])
  })

  it('shows why the server rejects a record', async () => {
    const detail = 'Only an emergency change can be recorded after it started'
    server.use(http.post('/api/changes', () => HttpResponse.json({ detail }, { status: 422 })))
    await open()
    fireEvent.click(screen.getByRole('button', { name: 'New change' }))
    const form = within(screen.getByRole('dialog'))
    fireEvent.change(form.getByLabelText('Reason'), { target: { value: 'x' } })
    fireEvent.click((await form.findAllByRole('checkbox'))[0])
    fireEvent.click(form.getByRole('button', { name: 'Create' }))
    expect(await form.findByText(detail)).toBeInTheDocument()
  })

  it('lists, searches and cancels records after a confirmation', async () => {
    await open()
    fireEvent.click(screen.getByRole('tab', { name: 'Change records' }))
    const row = within(await screen.findByTestId('record-3'))
    expect(row.getByText('Late')).toBeInTheDocument()
    expect(row.getByText('CHG-9')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Search changes'), { target: { value: 'uplink' } })
    await waitFor(() => expect(recordQueries.at(-1).get('q')).toBe('uplink'))
    fireEvent.click(screen.getByRole('button', { name: 'Cancel change 3' }))
    expect(posted).toEqual([])
    fireEvent.click(screen.getByRole('button', { name: 'Cancel change' }))
    await waitFor(() => expect(posted).toEqual([['/api/changes/3/cancel', null]]))
  })

  it('links a commit to a record of its NAS', async () => {
    await open()
    fireEvent.click(screen.getByRole('button', { name: 'Link abcdef12' }))
    const modal = within(screen.getByRole('dialog'))
    fireEvent.change(await modal.findByLabelText('Change record'), { target: { value: '3' } })
    expect(recordQueries.at(-1).get('nas_id')).toBe('1')
    expect(recordQueries.at(-1).get('active')).toBe('true')
    fireEvent.click(modal.getByRole('button', { name: 'Link' }))
    await waitFor(() => expect(posted).toEqual([['/api/changes/commits/7/link', { change_id: 3 }]]))
  })

  it('is read-only for auditors', async () => {
    auth.role = 'auditor'
    await open()
    expect(screen.queryByRole('button', { name: 'New change' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Link abcdef12' })).toBeNull()
    fireEvent.click(screen.getByRole('tab', { name: 'Change records' }))
    await screen.findByTestId('record-3')
    expect(screen.queryByRole('button', { name: 'Cancel change 3' })).toBeNull()
  })

  it('derives the state of a record from its window', () => {
    const at = (t) => recordState(record, dayjs(t))
    expect(at('2026-12-20T08:59:00Z')).toBe('Scheduled')
    expect(at('2026-12-20T09:30:00Z')).toBe('In progress')
    expect(at('2026-12-20T10:01:00Z')).toBe('Ended')
    expect(recordState({ ...record, cancelled_at: '2026-12-20T09:00:00' })).toBe('Cancelled')
  })

  describe('checkpoints', () => {
    const OLD = 'a'.repeat(40)
    const NEW = 'b'.repeat(40)
    const point = (over = {}) => ({
      state: 'ok', requested_by: 'alex', requested_at: dayjs().toISOString().slice(0, -1), finished_at: null,
      commit: OLD, error: null, late: false, ...over,
    })
    const dev = (nas_id, nas_name, before = null, after = null) => ({ nas_id, nas_name, before, after })
    const serve = (devices, over = {}) => server.use(
      http.get('/api/changes', () => HttpResponse.json({ items: [{ ...record, ...over, devices }], total: 1 })),
    )
    const openRecords = async () => {
      render(<MemoryRouter><ChangeControl pollMs={20} /></MemoryRouter>)
      fireEvent.click(await screen.findByRole('tab', { name: 'Change records' }))
      return within(await screen.findByTestId('record-3'))
    }
    const openModal = async () => {
      fireEvent.click((await openRecords()).getByRole('button', { name: 'Checkpoints of change 3' }))
      return within(screen.getByRole('dialog', { name: 'Checkpoints of change 3' }))
    }

    it('counts the devices without a checkpoint before', () => {
      const failed = point({ state: 'failed', commit: null })
      expect(missingBefore({ devices: [dev(1, 'a', point()), dev(2, 'b', failed), dev(3, 'c')] })).toBe(2)
    })

    it('marks a record without a checkpoint and not a cancelled one', async () => {
      serve([dev(1, 'sw-core')])
      expect((await openRecords()).getByText('Without checkpoint')).toBeInTheDocument()
    })

    it('does not mark a cancelled record', async () => {
      serve([dev(1, 'sw-core')], { cancelled_at: '2026-12-20T09:00:00' })
      expect((await openRecords()).queryByText('Without checkpoint')).toBeNull()
    })

    it('takes them for every device or for one, and shows the result by itself', async () => {
      let devices = [dev(1, 'sw-core'), dev(2, 'sw-edge')]
      server.use(
        http.get('/api/changes', () => HttpResponse.json({ items: [{ ...record, devices }], total: 1 })),
        http.post('/api/changes/3/checkpoints', async ({ request }) => {
          posted.push(await request.json())
          devices = devices.map((d) => ({ ...d, before: point({ state: 'pending', commit: null }) }))
          return HttpResponse.json({ ...record, devices }, { status: 202 })
        }),
      )
      const modal = await openModal()
      fireEvent.click(modal.getByRole('button', { name: 'Take all before' }))
      expect(await modal.findAllByText('Requested')).toHaveLength(2)
      devices = [dev(1, 'sw-core', point()), dev(2, 'sw-edge', point({ state: 'failed', commit: null, error: 'Timeout: no answer' }))]
      expect(await modal.findByText('Timeout: no answer')).toBeInTheDocument()
      expect(modal.getByText('aaaaaaaa')).toBeInTheDocument()
      expect(modal.queryByRole('button', { name: 'Checkpoint before: sw-core' })).toBeNull()
      fireEvent.click(modal.getByRole('button', { name: 'Checkpoint before: sw-edge' }))
      await waitFor(() => expect(posted).toEqual([{ phase: 'before' }, { phase: 'before', nas_ids: [2] }]))
    })

    it('links to the diff, or says that nothing changed', async () => {
      serve([
        dev(1, 'sw-core', point({ late: true }), point({ commit: NEW })), dev(2, 'sw-edge', point(), point()),
        dev(null, 'sw-gone', point(), point({ commit: NEW })),
      ])
      const modal = await openModal()
      expect(modal.getAllByRole('link')).toHaveLength(1)
      expect(modal.getByRole('link', { name: 'Diff of sw-core' }))
        .toHaveAttribute('href', `/config-backup/nas/1?from=${OLD}&to=${NEW}`)
      expect(modal.getByText('No changes')).toBeInTheDocument()
      expect(modal.getByText('Late')).toBeInTheDocument()
    })

    it('can ask again when the result does not arrive', async () => {
      const waiting = { state: 'pending', commit: null }
      serve([
        dev(1, 'sw-core', point(waiting)),
        dev(2, 'sw-edge', point({ ...waiting, requested_at: dayjs().subtract(6, 'minute').toISOString().slice(0, -1) })),
      ])
      const modal = await openModal()
      expect(modal.queryByRole('button', { name: 'Checkpoint before: sw-core' })).toBeNull()
      expect(modal.getByRole('button', { name: 'Checkpoint before: sw-edge' })).toBeInTheDocument()
    })

    it('shows why the server refuses', async () => {
      serve([dev(1, 'sw-core')])
      server.use(http.post('/api/changes/3/checkpoints', () => HttpResponse.json({ detail: 'Oxidized is not running' }, { status: 503 })))
      const modal = await openModal()
      fireEvent.click(modal.getByRole('button', { name: 'Checkpoint after: sw-core' }))
      expect(await modal.findByRole('alert')).toHaveTextContent('Oxidized is not running')
    })

    it.each([['an auditor', 'auditor', {}], ['a cancelled record', 'admin', { cancelled_at: '2026-12-20T09:00:00' }]])(
      'is read-only for %s', async (_, role, over) => {
        auth.role = role
        serve([dev(1, 'sw-core')], over)
        const modal = await openModal()
        expect(modal.getAllByRole('button').map((b) => b.textContent)).toEqual(['Close'])
      },
    )
  })
})
