/**
 * Compliance page (#273).
 */
import React from 'react'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import dayjs from 'dayjs'
import { server } from './mocks/server'
import Compliance from '../pages/Compliance'

const auth = vi.hoisted(() => ({ role: 'admin' }))
vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({ role: auth.role, hasRole: (roles) => roles.includes(auth.role) }),
}))

const rule = {
  id: 5, category_id: 2, category_name: 'Switches', model: 'ios', name: 'NTP server', expect: 'present',
  match: 'line', text: 'ntp server 192.0.2.1', enabled: true, updated_by: 'alex', updated_at: '2026-12-20T10:00:00',
}
const device = (id, extra) => ({
  nas_id: id, nasname: `10.0.0.${id}`, shortname: `sw-${id}`, category_name: 'Switches', model: 'ios',
  status: 'compliant', outdated: false, rule_count: 2, last_success_at: '2026-12-20T10:00:00', commit: 'abc',
  checked_at: '2026-12-20T10:01:00', violations: [], ...extra,
})
const drifted = device(1, {
  status: 'drift', outdated: true,
  violations: [
    { rule_id: 5, name: 'NTP server', expect: 'present', match: 'line', text: 'ntp server 192.0.2.1', line: null, since: '2026-12-19T10:00:00' },
    { rule_id: 6, name: 'No telnet', expect: 'absent', match: 'pattern', text: '*telnet*', line: 'transport input telnet', since: '2026-12-19T10:00:00',
      exception: { reason: 'Old line card', expires_at: '2027-01-01T00:00:00', created_by: 'ana', created_at: '2026-12-19T11:00:00' } },
  ],
})
const never = device(3, { status: 'no_data', commit: null, last_success_at: null, checked_at: null })

let queries, sent
beforeEach(() => {
  auth.role = 'admin'
  queries = []; sent = []
  const save = (answer, status) => async ({ request }) => {
    const text = await request.text()
    sent.push([request.method, new URL(request.url).pathname, text ? JSON.parse(text) : null])
    return status === 204 ? new HttpResponse(null, { status }) : HttpResponse.json(answer, { status })
  }
  server.use(
    http.get('/api/compliance/devices', ({ request }) => {
      queries.push(new URL(request.url).searchParams)
      return HttpResponse.json({
        items: [drifted, never, device(2)], total: 60,
        counts: { drift: 1, outdated: 0, no_data: 1, pending: 0, compliant: 58 },
      })
    }),
    http.get('/api/compliance/report', () => HttpResponse.json({ weeks: [
      { week_start: '2026-12-21', compliant: 3, drift: 1, unknown: 0, percent: 75 },
      { week_start: '2026-12-14', compliant: 0, drift: 0, unknown: 0, percent: null },
    ] })),
    http.get('/api/compliance/rules', () => HttpResponse.json([rule, { ...rule, id: 6, name: 'Off rule', model: null, enabled: false }])),
    http.get('/api/nas-categories', () => HttpResponse.json([{ id: 2, name: 'Switches' }, { id: 3, name: 'Routers' }])),
    http.post('/api/compliance/rules', save(rule, 201)),
    http.put('/api/compliance/rules/5', save(rule, 200)),
    http.delete('/api/compliance/rules/5', save(null, 204)),
    http.put('/api/compliance/exceptions/1/5', save({}, 200)),
    http.delete('/api/compliance/exceptions/1/6', save(null, 204)),
  )
})

const open = async () => {
  render(<MemoryRouter><Compliance /></MemoryRouter>)
  await screen.findByTestId('device-1')
}
const openRules = async () => {
  await open()
  fireEvent.click(screen.getByRole('tab', { name: 'Rules' }))
  return screen.findByTestId('rule-5')
}

describe('Compliance', () => {
  it('shows each device with the rules it breaks', async () => {
    await open()
    const row = within(screen.getByTestId('device-1'))
    expect(row.getByText('Does not comply')).toBeInTheDocument()
    expect(row.getByText('NTP server')).toBeInTheDocument()
    expect(row.getByText('ntp server 192.0.2.1').closest('span')).toHaveTextContent('Must have ntp server 192.0.2.1')
    expect(row.getByText('*telnet*').closest('span')).toHaveTextContent('Must not have a line like *telnet*')
    expect(row.getByText('transport input telnet')).toBeInTheDocument()
    expect(row.getByText('Older than 24 h')).toBeInTheDocument()
    expect(row.getByRole('link', { name: 'History' })).toHaveAttribute('href', '/config-backup/nas/1')
    const empty = within(screen.getByTestId('device-3'))
    expect(empty.getByText('No data')).toBeInTheDocument()
    expect(empty.getByText('Never')).toBeInTheDocument()
    expect(empty.queryByRole('link')).toBeNull()
  })

  it('filters by status and search, from the first page', async () => {
    await open()
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    await waitFor(() => expect(queries.at(-1).get('skip')).toBe('25'))
    fireEvent.click(screen.getByRole('button', { name: 'Does not comply: 1' }))
    await waitFor(() => expect(queries.at(-1).get('status')).toBe('drift'))
    expect(queries.at(-1).get('skip')).toBe('0')
    fireEvent.change(screen.getByLabelText('Search devices'), { target: { value: 'ntp' } })
    await waitFor(() => expect(queries.at(-1).get('q')).toBe('ntp'))
    fireEvent.click(screen.getByRole('button', { name: 'Does not comply: 1' }))
    await waitFor(() => expect(queries.at(-1).get('status')).toBeNull())
  })

  it('shows the weekly report', async () => {
    await open()
    const report = within(screen.getByRole('region', { name: 'Weekly report' }))
    expect(report.getByText('75%')).toBeInTheDocument()
    expect(report.getByText('No data')).toBeInTheDocument()
  })

  it('creates a rule', async () => {
    await open()
    fireEvent.click(screen.getByRole('button', { name: 'New rule' }))
    const dialog = within(screen.getByRole('dialog'))
    await dialog.findByRole('option', { name: 'Routers' })
    fireEvent.change(dialog.getByLabelText('Name'), { target: { value: 'No telnet' } })
    fireEvent.change(dialog.getByLabelText('NAS category'), { target: { value: '3' } })
    fireEvent.change(dialog.getByLabelText('The configuration'), { target: { value: 'absent' } })
    fireEvent.change(dialog.getByLabelText('Compare'), { target: { value: 'pattern' } })
    fireEvent.change(dialog.getByLabelText('Line'), { target: { value: '*telnet*' } })
    fireEvent.click(dialog.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(sent).toEqual([['POST', '/api/compliance/rules', {
      category_id: 3, model: null, name: 'No telnet', expect: 'absent', match: 'pattern', text: '*telnet*', enabled: true,
    }]])
  })

  it('edits a rule and keeps the dialog open when it is rejected', async () => {
    const row = within(await openRules())
    server.use(http.put('/api/compliance/rules/5', () => HttpResponse.json({ detail: 'Unknown NAS category' }, { status: 422 }), { once: true }))
    fireEvent.click(row.getByRole('button', { name: 'Edit rule NTP server' }))
    const dialog = within(screen.getByRole('dialog'))
    await dialog.findByRole('option', { name: 'Switches' })
    expect(dialog.getByLabelText('NAS category')).toHaveValue('2')
    fireEvent.click(dialog.getByLabelText('Check this rule'))
    fireEvent.click(dialog.getByRole('button', { name: 'Save' }))
    expect(await dialog.findByRole('alert')).toHaveTextContent('Unknown NAS category')
    fireEvent.click(dialog.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(sent).toEqual([['PUT', '/api/compliance/rules/5', {
      category_id: 2, model: 'ios', name: 'NTP server', expect: 'present', match: 'line', text: 'ntp server 192.0.2.1', enabled: false,
    }]])
  })

  it('deletes a rule after confirming', async () => {
    const row = within(await openRules())
    fireEvent.click(row.getByRole('button', { name: 'Delete rule NTP server' }))
    expect(sent).toEqual([])
    fireEvent.click(screen.getByRole('button', { name: 'Delete rule' }))
    await waitFor(() => expect(sent).toEqual([['DELETE', '/api/compliance/rules/5', null]]))
  })

  it('accepts a deviation until the end of a day', async () => {
    await open()
    fireEvent.click(screen.getByRole('button', { name: 'Accept deviation: NTP server' }))
    const dialog = within(screen.getByRole('dialog'))
    fireEvent.change(dialog.getByLabelText('Reason'), { target: { value: 'Lab switch' } })
    fireEvent.change(dialog.getByLabelText(/^Until/), { target: { value: '2027-02-03' } })
    fireEvent.click(dialog.getByRole('button', { name: 'Accept' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(sent).toEqual([['PUT', '/api/compliance/exceptions/1/5', {
      reason: 'Lab switch', expires_at: dayjs('2027-02-03').endOf('day').toISOString(),
    }]])
  })

  it('shows an exception and ends it after confirming', async () => {
    await open()
    expect(within(screen.getByTestId('device-1')).getByText(/by ana: Old line card/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'End exception: No telnet' }))
    expect(sent).toEqual([])
    fireEvent.click(screen.getByRole('button', { name: 'End exception' }))
    await waitFor(() => expect(sent).toEqual([['DELETE', '/api/compliance/exceptions/1/6', null]]))
  })

  it('is read-only for auditors', async () => {
    auth.role = 'auditor'
    await open()
    expect(screen.queryByRole('button', { name: /exception|Accept/ })).toBeNull()
    fireEvent.click(screen.getByRole('tab', { name: 'Rules' }))
    const row = within(await screen.findByTestId('rule-5'))
    expect(row.queryByRole('button')).toBeNull()
    expect(screen.queryByRole('button', { name: 'New rule' })).toBeNull()
    expect(within(screen.getByTestId('rule-6')).getByText('Off')).toBeInTheDocument()
  })

  it('shows why the data could not be loaded', async () => {
    server.use(http.get('/api/compliance/devices', () => HttpResponse.json({ detail: 'Boom' }, { status: 500 })))
    render(<MemoryRouter><Compliance /></MemoryRouter>)
    expect(await screen.findByRole('alert')).toHaveTextContent('Boom')
  })
})
