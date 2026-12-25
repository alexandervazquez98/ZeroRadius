/**
 * Device Restarts page (#362): totals by week and month, filtered list with
 * pagination and CSV export, and its menu entry for every role.
 */
import React from 'react'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { describe, it, expect, vi, afterEach } from 'vitest'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import DeviceRestarts from '../pages/DeviceRestarts'
import App from '../App'

vi.mock('../context/AuthContext', () => ({
  AuthProvider: ({ children }) => children,
  useAuth: () => ({
    token: 't',
    isAuthenticated: true,
    loading: false,
    forcePasswordChange: false,
    logout: () => {},
    user: { username: 'u' },
    role: 'readonly',
    hasRole: (roles) => roles.includes('readonly'),
  }),
}))
vi.mock('../components/NTPIndicator', () => ({ default: () => null }))
vi.mock('../components/BackupIndicator', () => ({ default: () => null }))
vi.mock('../components/NotificationBell', () => ({ default: () => null }))
vi.mock('../components/LogViewer', () => ({ default: () => null }))
vi.mock('../components/SessionManager', () => ({ default: () => null }))

const restart = (id, over = {}) => ({
  id,
  nas_id: 1,
  nas_name: 'core-sw',
  nas_ip: '192.0.2.40',
  restarted_at: '2026-11-25T17:00:00',
  type: 'command',
  username: 'jdoe',
  message: `message ${id}`,
  ...over,
})

const period = (start) => ({
  period_start: start,
  total: 5,
  by_type: { command: 3, cold_start: 2 },
  by_user: [{ name: 'jdoe', count: 3 }, { name: null, count: 2 }],
  by_nas: [{ name: 'core-sw', count: 5 }],
})

function renderPage({ items = [restart(1)], total = 1, exportHandler } = {}) {
  const calls = { list: [], report: [], export: [] }
  server.use(
    http.get('/api/device-restarts', ({ request }) => {
      calls.list.push(new URL(request.url).searchParams)
      return HttpResponse.json({ items, total })
    }),
    http.get('/api/device-restarts/report', ({ request }) => {
      const params = new URL(request.url).searchParams
      calls.report.push(params)
      return HttpResponse.json({ periods: [period(params.get('period') === 'month' ? '2026-11-01' : '2026-11-23')] })
    }),
    http.get('/api/device-restarts/export', ({ request }) => {
      calls.export.push(new URL(request.url).searchParams)
      return exportHandler
        ? exportHandler()
        : new HttpResponse('restarted_at_utc\n', {
            headers: {
              'Content-Type': 'text/csv',
              'Content-Disposition': 'attachment; filename=device_restarts_x.csv',
              'X-Export-Truncated': 'false',
            },
          })
    })
  )
  render(<DeviceRestarts />)
  return calls
}

describe('Device Restarts', () => {
  afterEach(() => vi.restoreAllMocks())

  it('shows the weekly totals by user, NAS and type, and switches to monthly', async () => {
    const calls = renderPage()
    const report = await screen.findByRole('table', { name: 'Restart totals' })
    const row = await within(report).findByRole('row', { name: /2026-11-23/ })
    expect(within(row).getAllByRole('cell').map((c) => c.textContent)).toEqual([
      '2026-11-23', '5', '3', '2', 'jdoe: 3No user: 2', 'core-sw: 5',
    ])
    expect(calls.report.at(-1).get('period')).toBe('week')

    fireEvent.click(screen.getByRole('button', { name: 'Monthly' }))
    expect(await within(report).findByRole('row', { name: /2026-11-01/ })).toBeInTheDocument()
    expect(calls.report.at(-1).get('period')).toBe('month')
  })

  it('lists each restart with its time, NAS, type and user', async () => {
    renderPage({
      items: [
        restart(1),
        restart(2, { type: 'cold_start', username: null, nas_id: null, nas_name: '192.0.2.77', nas_ip: '192.0.2.77' }),
      ],
      total: 2,
    })
    const list = await screen.findByRole('table', { name: 'Restarts' })
    const rows = (await within(list).findAllByRole('row')).slice(1)
    // 17:00 UTC is 09:00 in the panel time zone of the tests.
    expect(rows[0]).toHaveTextContent('2026-11-25 09:00:00')
    expect(rows[0]).toHaveTextContent('core-sw')
    expect(rows[0]).toHaveTextContent('By command')
    expect(rows[0]).toHaveTextContent('jdoe')
    expect(rows[1]).toHaveTextContent('Cold start')
    expect(rows[1]).toHaveTextContent('Unregistered')
  })

  it('sends the filters, restarts at the first page and pages on the server', async () => {
    const calls = renderPage({ total: 60 })
    await screen.findByText('message 1')
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    await waitFor(() => expect(calls.list.at(-1).get('skip')).toBe('25'))

    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-11-02T00:00' } })
    fireEvent.change(screen.getByLabelText('To'), { target: { value: '2026-11-30T00:00' } })
    fireEvent.change(screen.getByLabelText('NAS'), { target: { value: 'core' } })
    fireEvent.change(screen.getByLabelText('User'), { target: { value: 'jdoe' } })
    fireEvent.change(screen.getByLabelText('Type'), { target: { value: 'command' } })

    await waitFor(() => expect(calls.list.at(-1).get('type')).toBe('command'))
    const params = Object.fromEntries(calls.list.at(-1))
    expect(params).toEqual({
      skip: '0', limit: '25', nas: 'core', user: 'jdoe', type: 'command',
      start_date: expect.stringContaining('2026-11-02T08:00:00'),
      end_date: expect.stringContaining('2026-11-30T08:00:00'),
    })
  })

  it('exports with the same filters and warns when the file is truncated', async () => {
    window.URL.createObjectURL = vi.fn(() => 'blob:x')
    window.URL.revokeObjectURL = vi.fn()
    const names = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function () { names.push(this.download) })
    const calls = renderPage({
      exportHandler: () => new HttpResponse('a\n', {
        headers: {
          'Content-Type': 'text/csv',
          'Content-Disposition': 'attachment; filename=device_restarts_x.csv',
          'X-Export-Truncated': 'true',
          'X-Export-Row-Count': '50000',
        },
      }),
    })
    await screen.findByText('message 1')
    fireEvent.change(screen.getByLabelText('User'), { target: { value: 'jdoe' } })

    fireEvent.click(screen.getByRole('button', { name: /export csv/i }))

    expect(await screen.findByRole('alert')).toHaveTextContent('newest 50000 restarts')
    expect(Object.fromEntries(calls.export.at(-1))).toEqual({ user: 'jdoe' })
    expect(names).toEqual(['device_restarts_x.csv'])
  })

  it('is in the menu next to Syslog for a read-only user and has a route', async () => {
    window.history.pushState({}, '', '/device-restarts')

    render(<App />)

    expect(await screen.findByRole('heading', { level: 2, name: 'Device Restarts' })).toBeInTheDocument()
    const names = screen.getAllByRole('link').map((link) => link.textContent)
    expect(names.indexOf('Device Restarts')).toBe(names.indexOf('Syslog') + 1)
  })
})
