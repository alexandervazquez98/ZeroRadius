/**
 * Server files copy (#335): state of the encrypted copy and the recovery key,
 * shown once.
 */
import React from 'react'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import ServerFilesCard from '../components/ServerFilesCard'

vi.mock('../context/AuthContext', () => ({ useAuth: vi.fn() }))
import { useAuth } from '../context/AuthContext'

const NONE = { alert: true, reasons: ['no recovery key: the server files are not copied'], key: null, last_copy: null, last_check: null }
const GOOD = {
  alert: false,
  reasons: [],
  key: { fingerprint: 'abcd1234', created_at: '2026-12-05T10:00:00Z', created_by: 'root' },
  last_copy: { created_at: '2026-12-05T10:05:00Z', size_bytes: 2097152 },
  last_check: '2026-12-06T02:31:00Z',
}
const KEY = 'ZRK1-00112233-44556677-8899aabb-ccddeeff-00112233-44556677-8899aabb-ccddeeff'

function renderCard(payload) {
  server.use(http.get('/api/system/server-files', () => HttpResponse.json(payload)))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <ServerFilesCard />
    </QueryClientProvider>
  )
}

describe('ServerFilesCard', () => {
  beforeEach(() => useAuth.mockReturnValue({ role: 'superadmin' }))

  it('shows the last copy and the key in use', async () => {
    renderCard(GOOD)
    expect(await screen.findByText('2026-12-05 10:05:00 UTC, 2.0 MB')).toBeInTheDocument()
    expect(screen.getByText('abcd1234')).toBeInTheDocument()
    expect(screen.getByTestId('server-files')).toHaveAttribute('data-state', 'ok')
    expect(screen.getByRole('button', { name: 'Replace recovery key' })).toBeInTheDocument()
  })

  it('an admin sees the alert but cannot create the key', async () => {
    useAuth.mockReturnValue({ role: 'admin' })
    renderCard(NONE)
    expect(await screen.findByTestId('server-files-reasons')).toHaveTextContent('no recovery key')
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('shows the new key once and closes only when it is stored', async () => {
    let sent
    server.use(
      http.post('/api/system/server-files/recovery-key', async ({ request }) => {
        sent = await request.json()
        return HttpResponse.json({ recovery_key: KEY, fingerprint: 'abcd1234' }, { status: 201 })
      }),
    )
    let payload = NONE
    renderCard(NONE)
    server.use(http.get('/api/system/server-files', () => HttpResponse.json(payload)))
    fireEvent.click(await screen.findByRole('button', { name: 'Create recovery key' }))
    payload = GOOD
    fireEvent.change(screen.getByLabelText('Your password'), { target: { value: 'pw' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create key' }))
    expect(await screen.findByTestId('recovery-key')).toHaveTextContent(KEY)
    expect(sent).toEqual({ password: 'pw' })
    // The page already has the key, but this window created the first one.
    await screen.findByRole('button', { name: 'Replace recovery key' })
    expect(screen.getByRole('dialog', { name: 'Create recovery key' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Done' })).toBeDisabled()
    fireEvent.click(screen.getByLabelText('I stored the recovery key'))
    fireEvent.click(screen.getByRole('button', { name: 'Done' }))
    await waitFor(() => expect(screen.queryByTestId('recovery-key')).toBeNull())
  })

  it('shows the reason when the server refuses', async () => {
    server.use(
      http.post('/api/system/server-files/recovery-key', () =>
        HttpResponse.json({ detail: 'Incorrect password' }, { status: 403 })),
    )
    renderCard(GOOD)
    fireEvent.click(await screen.findByRole('button', { name: 'Replace recovery key' }))
    expect(screen.getByText(/keep both/)).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Your password'), { target: { value: 'bad' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create key' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Incorrect password')
  })
})
