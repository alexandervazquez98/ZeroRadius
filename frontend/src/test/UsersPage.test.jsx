/**
 * Tests para UsersPage (src/pages/Users.jsx).
 *
 * Cubre:
 * - Renderiza la lista de usuarios desde MSW mock
 * - Los usernames de los mock users aparecen en el DOM
 * - Las acciones siguen las reglas de la API: "Add User" para
 *   superadmin/admin/helpdesk; editar, borrar, reset y JIT para superadmin/admin
 */

import React from 'react'
import { render, screen, waitFor } from '@testing-library/react'
import { describe, it, expect, beforeEach } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import UsersPage from '../pages/Users'
import { AuthProvider } from '../context/AuthContext'
import { ToastProvider } from '../context/ToastContext'

function makeJwt(role) {
  const header = btoa(JSON.stringify({ alg: 'HS256', typ: 'JWT' }))
    .replace(/=/g, '').replace(/\+/g, '-').replace(/\//g, '_')
  const body = btoa(JSON.stringify({ sub: 'testuser', role, exp: 9999999999 }))
    .replace(/=/g, '').replace(/\+/g, '-').replace(/\//g, '_')
  return `${header}.${body}.fakesig`
}

function renderUsers(role = 'superadmin') {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <AuthProvider initialToken={makeJwt(role)}>
          <ToastProvider>
            <UsersPage />
          </ToastProvider>
        </AuthProvider>
      </QueryClientProvider>
    </MemoryRouter>
  )
}

describe('UsersPage — renders user list from MSW', () => {
  it('shows mock users from API in the table', async () => {
    renderUsers('superadmin')

    // Los mock users retornados por MSW son jperez y mgarcia
    await waitFor(() => {
      expect(screen.getByText('jperez')).toBeInTheDocument()
      expect(screen.getByText('mgarcia')).toBeInTheDocument()
    })
  })

  it('renders Add User button', async () => {
    renderUsers('superadmin')

    await waitFor(() => {
      expect(screen.getByText(/add user/i)).toBeInTheDocument()
    })
  })

  it('renders table headers', async () => {
    renderUsers('admin')

    await waitFor(() => {
      expect(screen.getByText('Username')).toBeInTheDocument()
      expect(screen.getByText('Attribute')).toBeInTheDocument()
    })
  })
})

// ---------------------------------------------------------------------------
// Issues #101 (part A) and #95: credentials are never shown or prefilled
// ---------------------------------------------------------------------------

import { fireEvent, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import { answerDialog } from './confirm'

function captureUpdates() {
  const bodies = []
  server.use(
    http.put('/api/users/check/:id', async ({ request, params }) => {
      const body = await request.json()
      bodies.push({ id: params.id, body })
      return HttpResponse.json({ id: Number(params.id), ...body, value: null, has_password: true })
    })
  )
  return bodies
}

async function openEdit(rowText) {
  const cell = await screen.findByText(rowText)
  const row = cell.closest('tr')
  fireEvent.click(within(row).getByTitle('Edit'))
  return screen.getByText('Edit User Attribute').closest('div').parentElement
}

describe('UsersPage — credentials are not exposed (#101, #95)', () => {
  it('masks password rows and still shows non-password values', async () => {
    renderUsers('superadmin')
    await screen.findByText('mgarcia')
    expect(screen.getAllByText('(password set)')).toHaveLength(2)
    expect(screen.getByText('01 Jan 2030 00:00')).toBeInTheDocument()
  })

  it('keeps the current password when the field is left blank', async () => {
    const updates = captureUpdates()
    renderUsers('superadmin')
    const modal = await openEdit('MD5-Password')

    fireEvent.change(within(modal).getByLabelText('Username'), {
      target: { value: 'mgarcia2' },
    })
    fireEvent.click(within(modal).getByText('Save Changes'))

    await waitFor(() => expect(updates).toHaveLength(1))
    expect(updates[0].body).toEqual({ username: 'mgarcia2', attribute: 'MD5-Password', op: ':=' })
  })

  it('non-password attributes keep the free-text attribute and value fields', async () => {
    const updates = captureUpdates()
    renderUsers('superadmin')
    const modal = await openEdit('Expiration')

    expect(within(modal).getByLabelText('Attribute').tagName).toBe('INPUT')
    const value = within(modal).getByLabelText('Value')
    expect(value).toHaveValue('01 Jan 2030 00:00')

    fireEvent.change(value, { target: { value: '02 Feb 2031 00:00' } })
    fireEvent.click(within(modal).getByText('Save Changes'))

    await waitFor(() => expect(updates).toHaveLength(1))
    expect(updates[0].body).toEqual({
      username: 'lruiz',
      attribute: 'Expiration',
      op: ':=',
      value: '02 Feb 2031 00:00',
    })
  })
})

function captureResets(response = {}) {
  const bodies = []
  server.use(
    http.post('/api/users/check/:id/reset-password', async ({ request, params }) => {
      const body = await request.json()
      bodies.push({ id: params.id, body })
      return HttpResponse.json({
        id: Number(params.id),
        username: 'mgarcia',
        attribute: body.password_type,
        generated_password: null,
        ...response,
      })
    })
  )
  return bodies
}

async function openReset(rowText) {
  const cell = await screen.findByText(rowText)
  const row = cell.closest('tr')
  fireEvent.click(within(row).getByTitle('Reset password'))
  return screen.getByText('Reset password', { selector: 'h3' }).closest('div').parentElement
}

describe('UsersPage — admin password reset (#101 B)', () => {
  it('edit modal no longer edits the password or its type', async () => {
    renderUsers('superadmin')
    const modal = await openEdit('MD5-Password')
    expect(within(modal).queryByLabelText('New password')).toBeNull()
    expect(within(modal).queryByLabelText('Password type')).toBeNull()
    expect(within(modal).getByText(/Use Reset password to change it/)).toBeInTheDocument()
  })

  it('offers reset only on password rows', async () => {
    renderUsers('superadmin')
    await screen.findByText('lruiz')
    expect(screen.getAllByTitle('Reset password')).toHaveLength(2)
    const expirationRow = screen.getByText('Expiration').closest('tr')
    expect(within(expirationRow).queryByTitle('Reset password')).toBeNull()
  })

  it('sets a typed password with the chosen type', async () => {
    const resets = captureResets()
    renderUsers('superadmin')
    const modal = await openReset('MD5-Password')

    const typeSelect = within(modal).getByLabelText('Password type')
    expect(typeSelect).toHaveValue('MD5-Password')
    expect(within(typeSelect).getAllByRole('option').map(o => o.value)).toEqual([
      'Cleartext-Password',
      'MD5-Password',
      'NT-Password',
    ])
    fireEvent.change(typeSelect, { target: { value: 'NT-Password' } })
    expect(within(modal).getByText(/NT-Password works with PAP and MS-CHAPv2/)).toBeInTheDocument()

    const password = within(modal).getByLabelText('New password')
    expect(password).toHaveAttribute('type', 'password')
    fireEvent.change(password, { target: { value: 'new-pw' } })
    fireEvent.click(within(modal).getByRole('button', { name: 'Set password' }))

    await waitFor(() => expect(resets).toHaveLength(1))
    expect(resets[0]).toEqual({ id: '2', body: { password: 'new-pw', password_type: 'NT-Password' } })
    await waitFor(() => expect(screen.queryByText('Reset password', { selector: 'h3' })).toBeNull())
  })

  it('shows a generated password once', async () => {
    const resets = captureResets({ attribute: 'MD5-Password', generated_password: 'Gen-Once-123456789' })
    renderUsers('superadmin')
    let modal = await openReset('MD5-Password')

    fireEvent.click(within(modal).getByRole('button', { name: 'Generate password' }))
    await waitFor(() => expect(resets).toHaveLength(1))
    expect(resets[0].body).toEqual({ generate: true, password_type: 'MD5-Password' })
    expect(await within(modal).findByText('Gen-Once-123456789')).toBeInTheDocument()
    expect(within(modal).getByText(/will not be shown again/)).toBeInTheDocument()

    fireEvent.click(within(modal).getByRole('button', { name: 'Done' }))
    expect(screen.queryByText('Gen-Once-123456789')).toBeNull()

    modal = await openReset('MD5-Password')
    expect(within(modal).queryByText('Gen-Once-123456789')).toBeNull()
  })
})

describe('UsersPage — reset defaults to a settable type', () => {
  it('offers only settable types and defaults legacy or lowercase types sensibly', async () => {
    server.use(
      http.get('/api/users', () =>
        HttpResponse.json([
          { id: 7, username: 'legacy', attribute: 'Crypt-Password', op: ':=', value: null, has_password: true },
          { id: 8, username: 'lower', attribute: 'nt-password', op: ':=', value: null, has_password: true },
        ])
      )
    )
    renderUsers('superadmin')

    let modal = await openReset('Crypt-Password')
    let typeSelect = within(modal).getByLabelText('Password type')
    expect(within(typeSelect).getAllByRole('option').map(o => o.value)).toEqual([
      'Cleartext-Password',
      'MD5-Password',
      'NT-Password',
    ])
    expect(typeSelect).toHaveValue('NT-Password')
    fireEvent.click(within(modal).getByLabelText('Close'))

    modal = await openReset('nt-password')
    typeSelect = within(modal).getByLabelText('Password type')
    expect(within(typeSelect).getAllByRole('option')).toHaveLength(3)
    expect(typeSelect).toHaveValue('NT-Password')
  })
})

describe('UsersPage — self-service setup link (#101 C)', () => {
  it('generates a one-time URL from the reset modal', async () => {
    const posts = []
    server.use(
      http.post('/api/users/check/:id/setup-link', async ({ request, params }) => {
        posts.push({ id: params.id, body: await request.json() })
        return HttpResponse.json({
          id: Number(params.id), username: 'mgarcia', attribute: 'NT-Password',
          token: 'TOKEN-abc_123', expires_at: '2030-01-04T10:00:00',
        })
      })
    )
    renderUsers('superadmin')
    let modal = await openReset('MD5-Password')
    fireEvent.change(within(modal).getByLabelText('Password type'), { target: { value: 'NT-Password' } })
    fireEvent.click(within(modal).getByRole('button', { name: 'Generate setup link' }))

    await waitFor(() => expect(posts).toHaveLength(1))
    expect(posts[0]).toEqual({ id: '2', body: { password_type: 'NT-Password' } })
    const url = `${window.location.origin}/setup-password/TOKEN-abc_123`
    expect(await within(modal).findByText(url)).toBeInTheDocument()
    expect(within(modal).getByText(/current password is blocked until the link is used/i)).toBeInTheDocument()
    expect(within(modal).getByText(/will not be shown again/)).toBeInTheDocument()

    fireEvent.click(within(modal).getByRole('button', { name: 'Done' }))
    expect(screen.queryByText(url)).toBeNull()
  })

  it('shows whether each setup link is still valid', async () => {
    server.use(
      http.get('/api/users', () =>
        HttpResponse.json([
          { id: 1, username: 'pend', attribute: 'NT-Password', op: ':=', value: null, has_password: true,
            setup_link: { status: 'pending', created_by: 'admin', created_at: '2030-01-01T10:00:00', expires_at: '2030-01-04T10:00:00', used_at: null } },
          { id: 2, username: 'exp', attribute: 'NT-Password', op: ':=', value: null, has_password: true,
            setup_link: { status: 'expired', created_by: 'claude', created_at: '2020-01-01T10:00:00', expires_at: '2020-01-04T10:00:00', used_at: null } },
          { id: 3, username: 'done', attribute: 'NT-Password', op: ':=', value: null, has_password: true,
            setup_link: { status: 'used', created_by: 'admin', created_at: '2030-01-01T10:00:00', expires_at: '2030-01-04T10:00:00', used_at: '2030-01-02T09:00:00' } },
          { id: 4, username: 'plain', attribute: 'NT-Password', op: ':=', value: null, has_password: true, setup_link: null },
        ])
      )
    )
    renderUsers('superadmin')
    const pending = (await screen.findByText('pend')).closest('tr')
    expect(within(pending).getByText(/Setup link pending/)).toBeInTheDocument()
    expect(within(pending).getByText(/by admin/)).toBeInTheDocument()
    expect(within(pending).getByText(/valid until/)).toBeInTheDocument()

    const expired = screen.getByText('exp').closest('tr')
    expect(within(expired).getByText(/Setup link expired/)).toBeInTheDocument()
    expect(within(expired).getByText(/by claude/)).toBeInTheDocument()

    const used = screen.getByText('done').closest('tr')
    expect(within(used).getByText(/Set via link/)).toBeInTheDocument()

    const plain = screen.getByText('plain').closest('tr')
    expect(within(plain).queryByText(/Setup link/)).toBeNull()
  })
})

// ---------------------------------------------------------------------------
// Actions follow the API role rules: create = superadmin/admin/helpdesk;
// edit, delete, reset password and JIT approval = superadmin/admin.
// ---------------------------------------------------------------------------

describe('UsersPage — actions follow the API role rules', () => {
  const row = async (name) => (await screen.findByText(name)).closest('tr')

  it.each(['readonly', 'auditor'])('%s sees no create or management actions', async (role) => {
    renderUsers(role)
    const r = await row('jperez')
    expect(screen.queryByText(/add user/i)).toBeNull()
    expect(within(r).queryByTitle('Edit')).toBeNull()
    expect(within(r).queryByTitle('Delete')).toBeNull()
    expect(within(r).queryByTitle('Reset password')).toBeNull()
    expect(within(r).queryByTitle(/Break-Glass/)).toBeNull()
  })

  it('helpdesk can add users but not edit, delete, reset or approve JIT', async () => {
    renderUsers('helpdesk')
    const r = await row('jperez')
    expect(screen.getByText(/add user/i)).toBeInTheDocument()
    expect(within(r).queryByTitle('Edit')).toBeNull()
    expect(within(r).queryByTitle('Delete')).toBeNull()
    expect(within(r).queryByTitle('Reset password')).toBeNull()
    expect(within(r).queryByTitle(/Break-Glass/)).toBeNull()
  })

  it('admin keeps every action', async () => {
    renderUsers('admin')
    const r = await row('jperez')
    expect(screen.getByText(/add user/i)).toBeInTheDocument()
    expect(within(r).getByTitle('Edit')).toBeInTheDocument()
    expect(within(r).getByTitle('Delete')).toBeInTheDocument()
    expect(within(r).getByTitle('Reset password')).toBeInTheDocument()
    expect(within(r).getByTitle(/Break-Glass/)).toBeInTheDocument()
  })

  it('the create wizard shows the API error instead of failing silently', async () => {
    server.use(
      http.post('/api/users/check', () =>
        HttpResponse.json({ detail: 'Insufficient permissions' }, { status: 403 })
      )
    )
    renderUsers('helpdesk')
    fireEvent.click(await screen.findByText(/add user/i))
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'nuevo' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'secreto123' } })
    fireEvent.click(screen.getByRole('button', { name: /next/i }))
    fireEvent.click(screen.getByRole('button', { name: /create user/i }))
    expect(await screen.findByText(/Insufficient permissions/)).toBeInTheDocument()
    expect(screen.getByText('Create New User')).toBeInTheDocument()
  })
})

// ---------------------------------------------------------------------------
// Issue #303: RADIUS users that credential profiles may use
// ---------------------------------------------------------------------------

describe('UsersPage — service accounts (#303)', () => {
  const setup = (groups) => {
    const calls = []
    server.use(
      http.get('/api/groups/user/:username', () => HttpResponse.json(groups)),
      http.post('/api/groups/assign', async ({ request }) => {
        const body = await request.json()
        calls.push(body)
        groups.push(body)
        return HttpResponse.json(body)
      }),
      http.delete('/api/groups/user/:username/:group', ({ params }) => {
        calls.push({ removed: params.group, username: params.username })
        groups.length = 0
        return HttpResponse.json({ ok: true })
      }))
    return calls
  }

  it('adds a Cleartext-Password user to the group, after its other groups, and removes it', async () => {
    const calls = setup([])
    renderUsers('admin')
    await openEdit('jperez')

    fireEvent.click(await screen.findByRole('button', { name: 'Allow as service account' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Remove from service accounts' }))
    await answerDialog('Remove from service accounts', 'Cancel', 'jperez')
    expect(calls).toHaveLength(1)
    fireEvent.click(screen.getByRole('button', { name: 'Remove from service accounts' }))
    await answerDialog('Remove from service accounts', 'Remove')
    await screen.findByRole('button', { name: 'Allow as service account' })

    expect(calls).toEqual([
      { username: 'jperez', groupname: 'zr-service-accounts', priority: 1000 },
      { removed: 'zr-service-accounts', username: 'jperez' },
    ])
  })

  it('does not offer it for a hashed password, but can still remove it', async () => {
    setup([])
    const { unmount } = renderUsers('admin')
    await openEdit('MD5-Password')
    await waitFor(() => expect(screen.queryByText(/Checking/)).toBeNull())
    expect(screen.queryByRole('button', { name: 'Allow as service account' })).toBeNull()
    unmount()

    setup([{ username: 'mgarcia', groupname: 'zr-service-accounts', priority: 1000 }])
    renderUsers('admin')
    await openEdit('MD5-Password')
    expect(await screen.findByRole('button', { name: 'Remove from service accounts' })).toBeInTheDocument()
  })
})

// ---------------------------------------------------------------------------
// Access policies follow the user (#326)
// ---------------------------------------------------------------------------

describe('UsersPage — access policies of a renamed or deleted user', () => {
  let deleted
  beforeEach(() => {
    deleted = []
    server.use(
      http.get('/api/access-policies/assignments', ({ request }) => {
        const username = new URL(request.url).searchParams.get('username')
        return HttpResponse.json(username === 'jperez' ? [{ id: 1, username }, { id: 2, username }] : [])
      }),
      http.delete('/api/users/check/:id', ({ params }) => {
        deleted.push(params.id)
        return HttpResponse.json({ ok: true, deleted_policies: 2 })
      }),
    )
  })

  const askDelete = async (name) => {
    renderUsers('superadmin')
    fireEvent.click(within((await screen.findByText(name)).closest('tr')).getByTitle('Delete'))
    return within(await screen.findByRole('dialog', { name: 'Delete user' }))
  }

  it('asks before deleting and says how many policies go with the user', async () => {
    const dialog = await askDelete('jperez')
    expect(await dialog.findByText(/2 access policies/)).toBeInTheDocument()
    expect(deleted).toEqual([])
    fireEvent.click(dialog.getByRole('button', { name: 'Delete' }))
    expect(await screen.findByText(/2 access policies deleted/)).toBeInTheDocument()
    expect(deleted).toHaveLength(1)
    expect(screen.queryByRole('dialog', { name: 'Delete user' })).toBeNull()
  })

  it('deletes nothing when cancelled', async () => {
    const dialog = await askDelete('jperez')
    fireEvent.click(dialog.getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('dialog', { name: 'Delete user' })).toBeNull()
    expect(deleted).toEqual([])
  })

  it('shows why a rename was refused and keeps the form open', async () => {
    server.use(http.put('/api/users/check/:id', () =>
      HttpResponse.json({ detail: "'x' already has access policies" }, { status: 409 })))
    renderUsers('superadmin')
    await openEdit('jperez')
    fireEvent.click(screen.getByRole('button', { name: /save|update/i }))
    expect(await screen.findByText(/already has access policies/)).toBeInTheDocument()
    expect(screen.getByText('Edit User Attribute')).toBeInTheDocument()
  })

  it('says how many policies moved with the new name', async () => {
    server.use(http.put('/api/users/check/:id', () => HttpResponse.json({ id: 1, moved_policies: 1 })))
    renderUsers('superadmin')
    await openEdit('jperez')
    fireEvent.click(screen.getByRole('button', { name: /save|update/i }))
    expect(await screen.findByText(/1 access policy moved/)).toBeInTheDocument()
  })
})

describe('UsersPage — AI assistants (#395)', () => {
  const setup = (groups, refusal) => {
    const calls = []
    server.use(
      http.get('/api/groups/user/:username', () => HttpResponse.json(groups)),
      http.post('/api/groups/assign', async ({ request }) => {
        const body = await request.json()
        calls.push(body)
        if (refusal) return HttpResponse.json({ detail: refusal }, { status: 409 })
        groups.push(body)
        return HttpResponse.json(body)
      }),
      http.delete('/api/groups/user/:username/:group', ({ params }) => {
        calls.push({ removed: params.group, username: params.username })
        groups.length = 0
        return HttpResponse.json({ ok: true })
      }))
    return calls
  }

  it('marks and unmarks a user, asking first both times', async () => {
    const calls = setup([])
    renderUsers('admin')
    await openEdit('jperez')

    fireEvent.click(await screen.findByRole('button', { name: 'Mark as AI assistant' }))
    await answerDialog('Mark as AI assistant', 'Cancel', 'jperez')
    expect(calls).toHaveLength(0)
    fireEvent.click(screen.getByRole('button', { name: 'Mark as AI assistant' }))
    await answerDialog('Mark as AI assistant', 'Mark')
    fireEvent.click(await screen.findByRole('button', { name: 'Remove AI assistant mark' }))
    await answerDialog('Remove AI assistant mark', 'Remove', 'jperez')
    await screen.findByRole('button', { name: 'Mark as AI assistant' })

    expect(calls.map((c) => c.groupname ?? c.removed)).toEqual(['zr-ai-assistants', 'zr-ai-assistants'])
  })

  it('is offered for a hashed password too, and shows why the server refuses', async () => {
    setup([], 'The user is a service account: remove that mark first.')
    renderUsers('admin')
    await openEdit('MD5-Password')
    fireEvent.click(await screen.findByRole('button', { name: 'Mark as AI assistant' }))
    await answerDialog('Mark as AI assistant', 'Mark')
    expect(await screen.findByText(/remove that mark first/)).toBeInTheDocument()
  })

  it('puts a badge on the marked accounts only', async () => {
    server.use(http.get('/api/users', () => HttpResponse.json([
      { id: 1, username: 'robot', attribute: 'Cleartext-Password', op: ':=', has_password: true, ai_assistant: true },
      { id: 2, username: 'alex', attribute: 'Cleartext-Password', op: ':=', has_password: true, ai_assistant: false },
    ])))
    renderUsers('auditor')
    const marked = (await screen.findByText('robot')).closest('tr')
    expect(within(marked).getByText('AI assistant')).toBeInTheDocument()
    expect(within(screen.getByText('alex').closest('tr')).queryByText('AI assistant')).toBeNull()
  })
})
