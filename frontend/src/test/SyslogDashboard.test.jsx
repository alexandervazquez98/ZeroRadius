/**
 * SyslogDashboard — 8-hour window and keyset pagination (#136),
 * page count and CSV export of the filtered events.
 * Spec: odd/tasks/syslog-query-scale.md (S1, S2).
 */
import React from 'react'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { describe, it, expect, vi, afterEach } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import SyslogDashboard from '../pages/SyslogDashboard'

const event = (id, message) => ({
  id,
  received_at: '2026-11-25T17:00:00',
  device_ip: '10.3.152.213',
  facility: 16,
  severity: 5,
  program: 'CANOPY',
  message,
  previous_hash: 'a',
  hash: 'b',
})

const PAGE = {
  start_date: '2026-11-25T10:00:00',
  end_date: '2026-11-25T18:00:00',
  max_range_hours: 8,
  total: 75,
}

function renderPage(handler, exportHandler) {
  const requests = []
  const exportRequests = []
  server.use(
    http.get('/api/syslog/export', ({ request }) => {
      exportRequests.push(new URL(request.url).searchParams)
      return exportHandler
        ? exportHandler()
        : new HttpResponse('received_at_utc\n', {
            headers: {
              'Content-Type': 'text/csv; charset=utf-8',
              'Content-Disposition': 'attachment; filename=syslog_a_b.csv',
              'X-Export-Truncated': 'false',
              'X-Export-Row-Count': '75',
            },
          })
    }),
    http.get('/api/syslog/nas-status', () =>
      HttpResponse.json({ threshold_hours: 24, total: 0, silent_count: 0, reporting_count: 0, devices: [] })
    ),
    http.get('/api/syslog', ({ request }) => {
      const params = new URL(request.url).searchParams
      requests.push(params)
      return handler(params)
    })
  )
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <SyslogDashboard />
    </QueryClientProvider>
  )
  requests.exports = exportRequests
  return requests
}

const twoPages = (params) =>
  params.get('cursor') === 'c1'
    ? HttpResponse.json({ ...PAGE, events: [event(1, 'older event')], has_more: false, next_cursor: null })
    : HttpResponse.json({ ...PAGE, events: [event(2, 'newest event')], has_more: true, next_cursor: 'c1' })

describe('SyslogDashboard', () => {
  it('shows the queried window and how many pages the results span', async () => {
    renderPage(twoPages)
    expect(await screen.findByText('newest event')).toBeInTheDocument()
    // Window is UTC: 10:00-18:00 UTC = 02:00-10:00 PST.
    expect(screen.getByText(/2026-11-25 02:00 → 2026-11-25 10:00/)).toBeInTheDocument()
    // 75 events at 50 per page = 2 pages.
    expect(screen.getByText('Page 1 of 2 · 75 events')).toBeInTheDocument()
    expect(screen.getByText(/up to 8 hours/i)).toBeInTheDocument()
  })

  it('pages older with the cursor and back to newer without it', async () => {
    const requests = renderPage(twoPages)
    await screen.findByText('newest event')
    expect(screen.getByRole('button', { name: /newer/i })).toBeDisabled()

    fireEvent.click(screen.getByRole('button', { name: /older/i }))
    expect(await screen.findByText('older event')).toBeInTheDocument()
    expect(requests.at(-1).get('cursor')).toBe('c1')
    expect(screen.getByRole('button', { name: /older/i })).toBeDisabled()
    expect(screen.getByText('Page 2 of 2 · 75 events')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /newer/i }))
    expect(await screen.findByText('newest event')).toBeInTheDocument()
    expect(screen.getByText('Page 1 of 2 · 75 events')).toBeInTheDocument()
    expect(requests.every((p) => !p.has('offset'))).toBe(true)
  })

  it('goes back to the first page when a filter changes', async () => {
    const requests = renderPage(twoPages)
    await screen.findByText('newest event')
    fireEvent.click(screen.getByRole('button', { name: /older/i }))
    await screen.findByText('older event')

    fireEvent.change(screen.getByPlaceholderText('192.168'), { target: { value: '10.3' } })
    await waitFor(() => expect(requests.at(-1).get('device_ip')).toBe('10.3'))
    expect(requests.at(-1).has('cursor')).toBe(false)
  })

  it('filters by NAS name in the list and the export (#205)', async () => {
    const requests = renderPage(twoPages)
    await screen.findByText('newest event')
    fireEvent.click(screen.getByRole('button', { name: /older/i }))
    await screen.findByText('older event')

    fireEvent.change(screen.getByPlaceholderText('tower-north'), { target: { value: 'tower' } })
    await waitFor(() => expect(requests.at(-1).get('nas_name')).toBe('tower'))
    expect(requests.at(-1).has('cursor')).toBe(false)

    await screen.findByText('newest event')
    fireEvent.click(screen.getByRole('button', { name: /export csv/i }))
    await waitFor(() => expect(requests.exports).toHaveLength(1))
    expect(requests.exports[0].get('nas_name')).toBe('tower')
  })

  it('tells how far back a device or NAS filter can search (#205)', async () => {
    renderPage(() =>
      HttpResponse.json({
        ...PAGE,
        default_range_hours: 8,
        max_range_hours: 8,
        filtered_max_range_hours: 168,
        events: [event(2, 'newest event')],
        has_more: false,
        next_cursor: null,
      })
    )
    await screen.findByText('newest event')
    expect(
      screen.getByText(/up to 8 hours \(168 with a full device IP or a NAS name filter\); leave dates empty for the last 8 hours/i)
    ).toBeInTheDocument()
  })

  it('shows the backend reason when the range is too long', async () => {
    renderPage(() =>
      HttpResponse.json({ detail: 'The time range cannot exceed 8 hours.' }, { status: 422 })
    )
    expect(await screen.findByText(/the time range cannot exceed 8 hours/i)).toBeInTheDocument()
  })

  it('falls back to the generic error when detail is a validation list', async () => {
    renderPage(() =>
      HttpResponse.json({ detail: [{ loc: ['query', 'limit'], msg: 'too big' }] }, { status: 422 })
    )
    expect(await screen.findByText(/request failed with status code 422/i)).toBeInTheDocument()
  })

  it('shows the NAS name, or a placeholder for unregistered devices', async () => {
    renderPage(() =>
      HttpResponse.json({
        ...PAGE,
        events: [
          { ...event(2, 'named event'), nas_name: 'core-sw-01' },
          { ...event(1, 'anonymous event'), nas_name: null },
        ],
        has_more: false,
        next_cursor: null,
      })
    )
    await screen.findByText('named event')
    expect(screen.getByRole('columnheader', { name: /nas name/i })).toBeInTheDocument()
    expect(screen.getByText('core-sw-01')).toBeInTheDocument()
    expect(screen.getByText('Unregistered')).toBeInTheDocument()
  })

  it('opens a detail modal with the full message and closes it', async () => {
    const longMessage = 'LINK DOWN ' + 'x'.repeat(400) + '\nsecond line'
    renderPage(() =>
      HttpResponse.json({
        ...PAGE,
        events: [{ ...event(7, longMessage), nas_name: 'core-sw-01', previous_hash: 'prevhash', hash: 'thishash' }],
        has_more: false,
        next_cursor: null,
      })
    )
    await screen.findByRole('button', { name: /view details/i })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /view details/i }))
    const dialog = screen.getByRole('dialog')
    const d = within(dialog)
    expect(d.getByTestId('syslog-full-message').textContent).toBe(longMessage)
    expect(d.getByText('core-sw-01')).toBeInTheDocument()
    expect(d.getByText('10.3.152.213')).toBeInTheDocument()
    expect(d.getByText('2026-11-25 09:00:00')).toBeInTheDocument() // local (PST)
    expect(d.getByText('2026-11-25 17:00:00 UTC')).toBeInTheDocument()
    expect(d.getByText('5 - Notice')).toBeInTheDocument()
    expect(d.getByText('16 - local0')).toBeInTheDocument()
    expect(d.getByText('CANOPY')).toBeInTheDocument()
    expect(d.getByText('thishash')).toBeInTheDocument()
    expect(d.getByText('prevhash')).toBeInTheDocument()

    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /view details/i }))
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /close/i }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /view details/i }))
    fireEvent.click(screen.getByTestId('syslog-modal-backdrop'))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('recomputes the page count when rows per page change', async () => {
    renderPage(twoPages)
    await screen.findByText('newest event')
    fireEvent.change(screen.getByDisplayValue('50'), { target: { value: '25' } })
    expect(await screen.findByText('Page 1 of 3 · 75 events')).toBeInTheDocument()
  })

  describe('CSV export', () => {
    afterEach(() => vi.restoreAllMocks())

    const stubDownload = () => {
      window.URL.createObjectURL = vi.fn(() => 'blob:syslog')
      window.URL.revokeObjectURL = vi.fn()
      return vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    }

    it('exports the selected filters without paging parameters', async () => {
      const click = stubDownload()
      const requests = renderPage(twoPages)
      await screen.findByText('newest event')
      fireEvent.change(screen.getByPlaceholderText('192.168'), { target: { value: '10.3' } })
      fireEvent.change(screen.getByPlaceholderText('error, wan, etc.'), { target: { value: 'wan' } })
      await waitFor(() => expect(requests.at(-1).get('message')).toBe('wan'))
      await screen.findByText('newest event')

      fireEvent.click(screen.getByRole('button', { name: /export csv/i }))
      await waitFor(() => expect(click).toHaveBeenCalled())
      const params = requests.exports.at(-1)
      expect(params.get('device_ip')).toBe('10.3')
      expect(params.get('message')).toBe('wan')
      expect(params.has('cursor')).toBe(false)
      expect(params.has('limit')).toBe(false)
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    })

    it('warns when the export was truncated', async () => {
      stubDownload()
      renderPage(twoPages, () =>
        new HttpResponse('received_at_utc\n', {
          headers: {
            'Content-Type': 'text/csv',
            'X-Export-Truncated': 'true',
            'X-Export-Row-Count': '50000',
          },
        })
      )
      await screen.findByText('newest event')
      fireEvent.click(screen.getByRole('button', { name: /export csv/i }))
      expect(await screen.findByRole('alert')).toHaveTextContent(
        'Export limited to the newest 50000 events. Narrow the filters to get the rest.'
      )
    })

    it('shows the backend reason when the export fails', async () => {
      stubDownload()
      renderPage(twoPages, () =>
        HttpResponse.json({ detail: 'The time range cannot exceed 8 hours.' }, { status: 422 })
      )
      await screen.findByText('newest event')
      fireEvent.click(screen.getByRole('button', { name: /export csv/i }))
      expect(await screen.findByRole('alert')).toHaveTextContent(
        'Export failed: The time range cannot exceed 8 hours.'
      )
    })

    it('is disabled when no event matches', async () => {
      renderPage(() =>
        HttpResponse.json({ ...PAGE, total: 0, events: [], has_more: false, next_cursor: null })
      )
      await screen.findByText(/no syslog events found/i)
      expect(screen.getByRole('button', { name: /export csv/i })).toBeDisabled()
    })
  })
})
