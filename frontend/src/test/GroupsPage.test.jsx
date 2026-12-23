/**
 * Tests para GroupsPage (src/pages/Groups.jsx → PoliciesPage).
 *
 * GroupsPage es un wrapper de PoliciesPage que muestra la lista de Macros/NAC Policies.
 * Cubre:
 * - Renderiza el título "Macro Policy Builder"
 * - Renderiza el botón "Nueva Macro"
 * - Muestra mensaje cuando no hay macros definidas
 */

import React from 'react'
import { render, screen, waitFor } from '@testing-library/react'
import { describe, it, expect } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import GroupsPage from '../pages/Groups'
import { AuthProvider } from '../context/AuthContext'
import { ToastProvider } from '../context/ToastContext'

function makeJwt(role = 'superadmin') {
  const header = btoa(JSON.stringify({ alg: 'HS256', typ: 'JWT' }))
    .replace(/=/g, '').replace(/\+/g, '-').replace(/\//g, '_')
  const body = btoa(JSON.stringify({ sub: 'testuser', role, exp: 9999999999 }))
    .replace(/=/g, '').replace(/\+/g, '-').replace(/\//g, '_')
  return `${header}.${body}.fakesig`
}

function renderGroups(role = 'superadmin') {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <AuthProvider initialToken={makeJwt(role)}>
          <ToastProvider>
            <GroupsPage />
          </ToastProvider>
        </AuthProvider>
      </QueryClientProvider>
    </MemoryRouter>
  )
}

describe('GroupsPage — rendering', () => {
  it('renders the RADIUS Policy Engine heading', async () => {
    renderGroups()
    await waitFor(() => {
      expect(screen.getByText('RADIUS Policy Engine')).toBeInTheDocument()
    })
  })

  it('renders Nueva Política button', async () => {
    renderGroups()
    await waitFor(() => {
      expect(screen.getByText('Nueva Política')).toBeInTheDocument()
    })
  })

  it('renders empty state when no policy selected', async () => {
    renderGroups()
    await waitFor(() => {
      expect(screen.getByText(/Seleccioná una política/i)).toBeInTheDocument()
    })
  })
})

import { fireEvent, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import { answerDialog } from './confirm'

describe('GroupsPage — new policy without placeholder (#151)', () => {
  function trackReplies() {
    const posted = []
    let groups = [{ groupname: 'existing_policy' }]
    server.use(
      http.get('/api/groups/list', () => HttpResponse.json(groups)),
      http.get('/api/groups/by-name/:name', ({ params }) =>
        HttpResponse.json({ groupname: params.name, replies: [], checks: [] })
      ),
      http.post('/api/groups/reply', async ({ request }) => {
        const body = await request.json()
        posted.push(body)
        if (!groups.some(g => g.groupname === body.groupname)) groups = [...groups, { groupname: body.groupname }]
        return HttpResponse.json({ id: posted.length, ...body })
      })
    )
    return posted
  }

  async function createPolicy(name) {
    fireEvent.click(await screen.findByText('Nueva Política'))
    fireEvent.change(screen.getByPlaceholderText('Ej: mi_nueva_politica'), { target: { value: name } })
    fireEvent.click(screen.getByRole('button', { name: 'Crear' }))
    await screen.findByText(name, { selector: 'h3' })
  }

  it('test_regression_creating_a_policy_adds_no_description_attribute', async () => {
    const posted = trackReplies()
    renderGroups()
    await screen.findByText('existing_policy')
    await createPolicy('nueva_pol')
    expect(screen.getByText('nueva_pol', { selector: 'div' })).toBeInTheDocument()
    await new Promise(r => setTimeout(r, 50))
    expect(posted).toEqual([])
    expect(screen.queryByText('Description')).not.toBeInTheDocument()
  })

  it('test_regression_new_policy_receives_its_first_attribute', async () => {
    const posted = trackReplies()
    renderGroups()
    await screen.findByText('existing_policy')
    await createPolicy('nueva_pol')
    fireEvent.click(screen.getByRole('button', { name: /Agregar Atributo/ }))
    fireEvent.click(await screen.findByText('Seleccionar atributo...'))
    fireEvent.click(await screen.findByRole('button', { name: 'Service-Type' }))
    fireEvent.change(screen.getByPlaceholderText('Valor'), { target: { value: 'Administrative-User' } })
    fireEvent.click(screen.getByRole('button', { name: 'Agregar' }))
    await waitFor(() => expect(posted).toHaveLength(1))
    expect(posted[0]).toMatchObject({
      groupname: 'nueva_pol', attribute: 'Service-Type', op: ':=', value: 'Administrative-User',
    })
    expect(await screen.findByText('nueva_pol', { selector: 'div' })).toBeInTheDocument()
  })
})

describe('GroupsPage — a policy in use (#330)', () => {
  const USAGE = {
    groupname: 'core_admin', policies: 3, token: 'tok-1',
    users: [{ username: 'ana', policies: 2 }, { username: 'luis', policies: 1 }],
  }

  function useApi({ usage = USAGE, onDelete } = {}) {
    const calls = { deleted: [], put: [] }
    const state = { usage }
    server.use(
      http.get('/api/groups/list', () => HttpResponse.json(calls.done ? [] : [{ groupname: 'core_admin' }])),
      http.get('/api/groups/by-name/:name', ({ params }) => HttpResponse.json({
        groupname: params.name, checks: [],
        replies: [{ id: 7, attribute: 'Filter-Id', op: ':=', value: 'v1' }],
      })),
      http.get('/api/groups/usage', () => HttpResponse.json(state.usage)),
      http.delete('/api/groups/policy', ({ request }) => {
        calls.deleted.push(Object.fromEntries(new URL(request.url).searchParams))
        const answer = onDelete?.(calls, state)
        if (answer) return answer
        calls.done = true
        return HttpResponse.json({ message: 'ok', deleted_policies: state.usage.policies })
      }),
      http.put('/api/groups/reply/:id', async ({ request, params }) => {
        const body = await request.json()
        calls.put.push({ id: params.id, body })
        return HttpResponse.json({ id: 7, ...body })
      }),
      http.delete('/api/groups/reply/:id', () =>
        HttpResponse.json({ detail: 'This is the last attribute' }, { status: 409 })),
    )
    return calls
  }

  async function openDelete() {
    fireEvent.click(await screen.findByText('core_admin'))
    fireEvent.click(await screen.findByTitle('Eliminar Política'))
    return screen.findByRole('dialog', { name: 'Eliminar política' })
  }

  it('says who is affected and deletes only after the confirmation', async () => {
    const calls = useApi()
    renderGroups()
    const dialog = await openDelete()
    await within(dialog).findByText('Afecta a 2 usuarios (3 políticas de acceso):')
    expect(within(dialog).getByText('ana')).toBeInTheDocument()
    expect(within(dialog).getByText('luis')).toBeInTheDocument()
    expect(within(dialog).getByRole('link', { name: 'Access Policies' })).toHaveAttribute('href', '/access-policies')
    expect(calls.deleted).toEqual([])

    const confirm = within(dialog).getByRole('button', { name: 'Eliminar de todos modos' })
    await waitFor(() => expect(confirm).toBeEnabled())
    fireEvent.click(confirm)

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(calls.deleted).toEqual([{ groupname: 'core_admin', confirm: 'tok-1' }])
    await waitFor(() => expect(screen.queryByText('core_admin')).not.toBeInTheDocument())
  })

  it('cancelling deletes nothing', async () => {
    const calls = useApi()
    renderGroups()
    const dialog = await openDelete()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancelar' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(calls.deleted).toEqual([])
  })

  it('shows the new list when the users changed meanwhile', async () => {
    const calls = useApi({
      onDelete: (c, state) => {
        if (c.deleted.length > 1) return null
        state.usage = { ...USAGE, token: 'tok-2', policies: 4, users: [...USAGE.users, { username: 'eva', policies: 1 }] }
        return HttpResponse.json({ detail: 'The users of this macro changed' }, { status: 409 })
      },
    })
    renderGroups()
    const dialog = await openDelete()
    const button = () => within(dialog).getByRole('button', { name: 'Eliminar de todos modos' })
    await waitFor(() => expect(button()).toBeEnabled())
    fireEvent.click(button())
    expect(await within(dialog).findByText('eva')).toBeInTheDocument()
    expect(within(dialog).getByRole('alert')).toHaveTextContent('The users of this macro changed')
    await waitFor(() => expect(button()).toBeEnabled())
    fireEvent.click(button())
    await waitFor(() => expect(calls.deleted[1]?.confirm).toBe('tok-2'))
  })

  it('an unused policy has a simple question', async () => {
    useApi({ usage: { groupname: 'core_admin', policies: 0, users: [], token: 't' } })
    renderGroups()
    const dialog = await openDelete()
    expect(await within(dialog).findByText('Ningún usuario la usa.')).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Eliminar' })).toBeInTheDocument()
  })

  it('warns that a change applies from the next login, and saves the operator', async () => {
    const calls = useApi()
    renderGroups()
    fireEvent.click(await screen.findByText('core_admin'))
    expect(await screen.findByText(/En uso por 2 usuarios \(3 políticas de acceso\)\. Los cambios se aplican en su siguiente inicio/)).toBeInTheDocument()
    fireEvent.click(await screen.findByTitle('Editar atributo'))
    expect(screen.getByLabelText('Tipo')).toBeDisabled()
    expect(screen.getByText('Este cambio afecta a 2 usuarios (3 políticas de acceso).')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Operador'), { target: { value: '+=' } })
    fireEvent.click(screen.getByRole('button', { name: 'Actualizar' }))
    await waitFor(() => expect(calls.put[0]?.body.op).toBe('+='))
  })

  it('says who is affected before renaming, without selecting the policy', async () => {
    useApi()
    renderGroups()
    fireEvent.click(await screen.findByTitle('Renombrar'))
    expect(await screen.findByText(/En uso por 2 usuarios \(3 políticas de acceso\): conservan su acceso/)).toBeInTheDocument()
  })

  it('an admin cannot delete access policies through their macro', async () => {
    const calls = useApi()
    renderGroups('admin')
    const dialog = await openDelete()
    expect(await within(dialog).findByText('Solo un superadmin puede eliminar políticas de acceso.')).toBeInTheDocument()
    const button = within(dialog).getByRole('button', { name: 'Eliminar de todos modos' })
    await new Promise(r => setTimeout(r, 50))
    expect(button).toBeDisabled()
    expect(calls.deleted).toEqual([])
  })

  it('shows why an attribute could not be deleted', async () => {
    useApi()
    renderGroups()
    fireEvent.click(await screen.findByText('core_admin'))
    fireEvent.click(await screen.findByTitle('Eliminar atributo'))
    await answerDialog('Eliminar atributo', 'Cancelar', 'Filter-Id')
    expect(screen.queryByText('This is the last attribute')).toBeNull()
    fireEvent.click(screen.getByTitle('Eliminar atributo'))
    await answerDialog('Eliminar atributo', 'Eliminar', 'Afecta a 2 usuarios')
    expect(await screen.findByText('This is the last attribute')).toBeInTheDocument()
  })
})
