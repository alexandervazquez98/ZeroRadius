/**
 * Encrypted original configurations on the history page (#370).
 */
import React from 'react'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import ConfigHistory from '../pages/ConfigHistory'

let role
vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: { username: 'u' }, role, hasRole: (roles) => roles.includes(role) }),
}))

const original = { id: 31, size_bytes: 2048, stored_at: '2026-12-20T10:00:00', last_seen_at: '2026-12-22T10:00:00' }

let listed
let requests
let saved

const serve = (body) => server.use(
  http.get('/api/config-backup/nas/7/originals', () => {
    listed += 1
    return HttpResponse.json(body)
  }),
)

beforeEach(() => {
  role = 'admin'
  listed = 0
  requests = []
  saved = []
  window.URL.createObjectURL = vi.fn(() => 'blob:x')
  window.URL.revokeObjectURL = vi.fn()
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function click() {
    saved.push(this.getAttribute('download'))
  })
  server.use(
    http.get('/api/config-backup/nas/7/versions', () =>
      HttpResponse.json({ nas_id: 7, nasname: '192.0.2.7', shortname: 'epmp-1', versions: [] })),
    http.post('/api/config-backup/nas/7/originals/:id/download', async ({ params, request }) => {
      requests.push([params.id, await request.json()])
      return new HttpResponse('{}', {
        headers: { 'Content-Disposition': 'attachment; filename="epmp-1-20261220-100000-original.json"' },
      })
    }),
  )
  serve({ supported: true, items: [original] })
})

const renderPage = async () => {
  render(
    <MemoryRouter initialEntries={['/config-backup/nas/7']}>
      <Routes><Route path="/config-backup/nas/:nasId" element={<ConfigHistory />} /></Routes>
    </MemoryRouter>,
  )
  await screen.findByText('epmp-1')
}

describe('Original configurations', () => {
  it('downloads an original only after a reason', async () => {
    await renderPage()
    const row = await screen.findByTestId('original-row')
    expect(row).toHaveTextContent('2.0 KB')

    fireEvent.click(within(row).getByRole('button', { name: 'Download original' }))
    const submit = screen.getByRole('button', { name: 'Download' })
    expect(submit).toBeDisabled()
    fireEvent.change(screen.getByLabelText(/Reason to download/), { target: { value: '  ' } })
    expect(submit).toBeDisabled()
    expect(requests).toEqual([])

    fireEvent.change(screen.getByLabelText(/Reason to download/), { target: { value: ' Replace the radio ' } })
    fireEvent.click(submit)

    await waitFor(() => expect(saved).toEqual(['epmp-1-20261220-100000-original.json']))
    expect(requests).toEqual([['31', { reason: 'Replace the radio' }]])
    expect(screen.queryByLabelText(/Reason to download/)).not.toBeInTheDocument()
  })

  it('shows a refused download and saves nothing', async () => {
    server.use(http.post('/api/config-backup/nas/7/originals/:id/download', () =>
      HttpResponse.json({ detail: 'ZR_VAULT_KEY is not set' }, { status: 503 })))
    await renderPage()
    fireEvent.click(await screen.findByRole('button', { name: 'Download original' }))
    fireEvent.change(screen.getByLabelText(/Reason to download/), { target: { value: 'test' } })
    fireEvent.click(screen.getByRole('button', { name: 'Download' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('ZR_VAULT_KEY is not set')
    expect(saved).toEqual([])
  })

  it('says when a supported device has none yet', async () => {
    serve({ supported: true, items: [] })
    await renderPage()
    expect(await screen.findByText('No original stored yet.')).toBeInTheDocument()
  })

  it('is hidden for a device whose model sends none', async () => {
    serve({ supported: false, items: [] })
    await renderPage()
    await waitFor(() => expect(listed).toBe(1))
    expect(screen.queryByText('Original configurations')).not.toBeInTheDocument()
  })

  it('is not requested for an auditor', async () => {
    role = 'auditor'
    await renderPage()
    expect(listed).toBe(0)
    expect(screen.queryByText('Original configurations')).not.toBeInTheDocument()
  })
})
