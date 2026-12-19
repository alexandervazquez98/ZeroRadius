/**
 * NotificationBell — header bell with global notifications (#197).
 */
import React from 'react'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, beforeEach } from 'vitest'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import NotificationBell from '../components/NotificationBell'

let notes
let acked

function note(id, extra = {}) {
  return {
    id, created_at: '2026-12-05T02:31:00Z', level: 'info', source: 'backup',
    title: `Note ${id}`, message: `Message ${id}`, acked_at: null, acked_by: null, ...extra,
  }
}

function ackNote(n, by) {
  return { ...n, acked_at: n.acked_at || '2026-12-05T03:00:00Z', acked_by: n.acked_by || by }
}

beforeEach(() => {
  acked = []
  notes = [
    note(2, { level: 'error', title: 'Full backup failed', message: 'Error: disk full' }),
    note(1, { acked_at: '2026-12-05T02:40:00Z', acked_by: 'alice' }),
  ]
  server.use(
    http.get('/api/notifications/unread-count', () =>
      HttpResponse.json({ unread: notes.filter(n => !n.acked_at).length })),
    http.get('/api/notifications', () => HttpResponse.json({ items: notes, total: notes.length })),
    http.post('/api/notifications/:id/ack', ({ params }) => {
      acked.push(Number(params.id))
      notes = notes.map(n => (n.id === Number(params.id) ? ackNote(n, 'test_admin') : n))
      return HttpResponse.json(notes.find(n => n.id === Number(params.id)))
    }),
    http.post('/api/notifications/ack-all', () => {
      const count = notes.filter(n => !n.acked_at).length
      notes = notes.map(n => ackNote(n, 'test_admin'))
      return HttpResponse.json({ acked: count })
    }),
  )
})

describe('NotificationBell', () => {
  it('shows the unread count', async () => {
    render(<NotificationBell />)
    expect(await screen.findByTestId('notification-count')).toHaveTextContent('1')
  })

  it('shows no count when everything is read', async () => {
    notes = [note(1, { acked_at: '2026-12-05T02:40:00Z', acked_by: 'alice' })]
    render(<NotificationBell />)
    await screen.findByTestId('notification-bell')
    await waitFor(() => expect(screen.queryByTestId('notification-count')).not.toBeInTheDocument())
  })

  it('opens the list with read items dimmed and who acknowledged them', async () => {
    render(<NotificationBell />)
    fireEvent.click(await screen.findByTestId('notification-bell'))

    const failed = await screen.findByTestId('notification-2')
    expect(failed).toHaveTextContent('Full backup failed')
    expect(failed).toHaveTextContent('Error: disk full')
    expect(failed).toHaveAttribute('data-read', 'false')
    const read = screen.getByTestId('notification-1')
    expect(read).toHaveAttribute('data-read', 'true')
    expect(read).toHaveTextContent(/alice/)
  })

  it('marks one notification read with one click', async () => {
    render(<NotificationBell />)
    fireEvent.click(await screen.findByTestId('notification-bell'))
    await screen.findByTestId('notification-2')

    fireEvent.click(screen.getByRole('button', { name: /mark as read: full backup failed/i }))

    await waitFor(() => expect(screen.getByTestId('notification-2')).toHaveAttribute('data-read', 'true'))
    expect(acked).toEqual([2])
    expect(screen.getByTestId('notification-2')).toHaveTextContent(/test_admin/)
    await waitFor(() => expect(screen.queryByTestId('notification-count')).not.toBeInTheDocument())
  })

  it('marks all as read', async () => {
    notes = [note(3), note(2), note(1)]
    render(<NotificationBell />)
    expect(await screen.findByTestId('notification-count')).toHaveTextContent('3')
    fireEvent.click(screen.getByTestId('notification-bell'))
    await screen.findByTestId('notification-3')

    fireEvent.click(screen.getByRole('button', { name: /mark all as read/i }))

    await waitFor(() => expect(screen.queryByTestId('notification-count')).not.toBeInTheDocument())
    for (const id of [1, 2, 3]) {
      expect(screen.getByTestId(`notification-${id}`)).toHaveAttribute('data-read', 'true')
    }
  })

  it('says so when there are no notifications', async () => {
    notes = []
    render(<NotificationBell />)
    fireEvent.click(await screen.findByTestId('notification-bell'))
    expect(await screen.findByText(/no notifications/i)).toBeInTheDocument()
  })

  it('says so when the list cannot be loaded', async () => {
    server.use(http.get('/api/notifications', () => HttpResponse.json({ detail: 'boom' }, { status: 500 })))
    render(<NotificationBell />)
    fireEvent.click(await screen.findByTestId('notification-bell'))
    expect(await screen.findByTestId('notification-error')).toHaveTextContent(/could not load/i)
    expect(screen.queryByText(/no notifications/i)).not.toBeInTheDocument()
  })

  it('keeps the item unread and says so when the ack fails', async () => {
    server.use(http.post('/api/notifications/:id/ack', () => HttpResponse.json({ detail: 'boom' }, { status: 500 })))
    render(<NotificationBell />)
    fireEvent.click(await screen.findByTestId('notification-bell'))
    await screen.findByTestId('notification-2')

    fireEvent.click(screen.getByRole('button', { name: /mark as read: full backup failed/i }))

    expect(await screen.findByTestId('notification-error')).toHaveTextContent(/could not mark/i)
    expect(screen.getByTestId('notification-2')).toHaveAttribute('data-read', 'false')
  })
})
