/**
 * Optional modules (#264): superadmin page, ModuleGuard and nav filtering.
 */
import React from 'react'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import { answerDialog } from './confirm'
import { ModulesProvider, useModules } from '../context/ModulesContext'
import ModuleGuard from '../components/ModuleGuard'
import ModulesPage from '../pages/Modules'

vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({ user: { username: 'root' }, role: 'superadmin', hasRole: () => true }),
}))

let modules
let puts

function mod(key, name, enabled = false) {
  return { key, name, description: `${name} description`, enabled }
}

beforeEach(() => {
  puts = []
  modules = [mod('config_backup', 'Config backup'), mod('compliance', 'Compliance')]
  server.use(
    http.get('/api/modules', () => HttpResponse.json(modules)),
    http.put('/api/modules/:key', async ({ params, request }) => {
      const body = await request.json()
      puts.push({ key: params.key, ...body })
      modules = modules.map(m => (m.key === params.key ? { ...m, enabled: body.enabled } : m))
      return HttpResponse.json(modules.find(m => m.key === params.key))
    }),
  )
})

function renderAt(path, element) {
  return render(
    <ModulesProvider>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/" element={<span>Home</span>} />
          <Route path="/x" element={element} />
        </Routes>
      </MemoryRouter>
    </ModulesProvider>,
  )
}

describe('Modules page', () => {
  it('lists every module as disabled by default', async () => {
    renderAt('/x', <ModulesPage />)

    expect(await screen.findByText('Config backup')).toBeInTheDocument()
    expect(screen.getByText('Compliance description')).toBeInTheDocument()
    expect(screen.getAllByText('Disabled')).toHaveLength(2)
  })

  it('enables a module and shows the new state', async () => {
    renderAt('/x', <ModulesPage />)
    await screen.findByText('Compliance')

    fireEvent.click(screen.getByRole('button', { name: 'Enable Compliance' }))

    await waitFor(() => expect(puts).toEqual([{ key: 'compliance', enabled: true }]))
    expect(await screen.findByRole('button', { name: 'Disable Compliance' })).toBeInTheDocument()
    expect(screen.getByText('Enabled')).toBeInTheDocument()
  })

  it('disables a module only after the confirmation (#330)', async () => {
    modules = [mod('compliance', 'Compliance', true)]
    renderAt('/x', <ModulesPage />)
    const button = await screen.findByRole('button', { name: 'Disable Compliance' })
    fireEvent.click(button)
    await answerDialog('Disable module', 'Cancel', 'Compliance')
    expect(puts).toEqual([])
    fireEvent.click(button)
    await answerDialog('Disable module', 'Disable')
    await waitFor(() => expect(puts).toEqual([{ key: 'compliance', enabled: false }]))
  })
})

describe('ModuleGuard', () => {
  it('redirects home when the module is disabled', async () => {
    renderAt('/x', <ModuleGuard module="compliance"><span>Drift report</span></ModuleGuard>)

    expect(await screen.findByText('Home')).toBeInTheDocument()
    expect(screen.queryByText('Drift report')).not.toBeInTheDocument()
  })

  it('renders the page when the module is enabled', async () => {
    modules = [mod('compliance', 'Compliance', true)]

    renderAt('/x', <ModuleGuard module="compliance"><span>Drift report</span></ModuleGuard>)

    expect(await screen.findByText('Drift report')).toBeInTheDocument()
  })
})

describe('useModules without a provider', () => {
  function Probe() {
    const { isEnabled } = useModules()
    return <span>{isEnabled('compliance') ? 'on' : 'off'}</span>
  }

  it('treats every module as disabled', () => {
    render(<Probe />)

    expect(screen.getByText('off')).toBeInTheDocument()
  })
})
