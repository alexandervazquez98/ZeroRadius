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

import { fireEvent } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'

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
