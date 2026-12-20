/**
 * Device access (#265): credential profiles, NAS management data, bulk.
 */
import React from 'react'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { describe, it, expect, beforeEach, beforeAll, vi } from 'vitest'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import DeviceAccess from '../pages/DeviceAccess'
import { filterNavItems } from '../components/Layout'

let mockRole = 'superadmin'
vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: { username: 'root' },
    role: mockRole,
    hasRole: (roles) => roles.includes(mockRole),
  }),
}))

// jsdom's Blob lacks arrayBuffer(); MSW needs it to read multipart bodies.
beforeAll(() => {
  if (typeof Blob.prototype.arrayBuffer !== 'function') {
    Blob.prototype.arrayBuffer = function arrayBuffer() {
      return new Promise((resolve) => {
        const reader = new FileReader()
        reader.onload = () => resolve(reader.result)
        reader.readAsArrayBuffer(this)
      })
    }
  }
})

const profile = {
  id: 7, name: 'core-switches', description: 'Core', username: 'netops',
  has_password: true, has_enable_secret: true, nas_count: 2,
  updated_at: '2026-12-20T10:00:00', updated_by: 'root',
}
const nasRows = [
  {
    nas_id: 1, nasname: '10.0.0.1', shortname: 'sw-core', category_id: 1, category_name: 'AP_CAMBIUM',
    managed: true, vendor: 'cisco', model: 'ios', mgmt_ip: null, effective_mgmt_ip: '10.0.0.1',
    protocol: 'ssh', port: null, effective_port: 22, credential_profile_id: 7,
    credential_profile_name: 'core-switches', backup_enabled: true,
  },
  {
    nas_id: 2, nasname: '10.0.0.2', shortname: 'sw-edge', category_id: 1, category_name: 'AP_CAMBIUM',
    managed: false, vendor: null, model: null, mgmt_ip: null, effective_mgmt_ip: '10.0.0.2',
    protocol: null, port: null, effective_port: null, credential_profile_id: null,
    credential_profile_name: null, backup_enabled: null,
  },
]

let bodies
beforeEach(() => {
  mockRole = 'superadmin'
  bodies = {}
  server.use(
    http.get('/api/device-access/credential-profiles', () => HttpResponse.json([profile])),
    http.get('/api/device-access/nas', () => HttpResponse.json({ items: nasRows, total: 2 })),
    http.post('/api/device-access/credential-profiles', async ({ request }) => {
      bodies.post = await request.json()
      return HttpResponse.json({ ...profile, id: 8, name: bodies.post.name }, { status: 201 })
    }),
    http.put('/api/device-access/credential-profiles/:id', async ({ request }) => {
      bodies.put = await request.json()
      return HttpResponse.json(profile)
    }),
    http.put('/api/device-access/nas/:id', async ({ request }) => {
      bodies.nasPut = await request.json()
      return HttpResponse.json(nasRows[0])
    }),
    http.post('/api/device-access/nas/bulk', async ({ request }) => {
      bodies.bulk = await request.json()
      return HttpResponse.json({ updated: 2, created: 3 })
    }),
    http.post('/api/device-access/nas/bulk/csv', ({ request }) => {
      bodies.csvUrl = request.url
      return HttpResponse.json({
        created: 1, updated: 0, dry_run: true,
        errors: [{ row: 3, nasname: '10.9.9.9', error: 'Unknown credential profile' }],
      })
    }),
  )
})

describe('credential profiles', () => {
  it('lists profiles and never shows a secret', async () => {
    const { container } = render(<DeviceAccess />)
    expect(await screen.findByText('core-switches')).toBeInTheDocument()
    expect(screen.getByText('netops')).toBeInTheDocument()
    expect(container.querySelectorAll('input[type="password"]')).toHaveLength(0)

    fireEvent.click(screen.getByRole('button', { name: 'Edit core-switches' }))
    const pw = screen.getByLabelText('Password')
    expect(pw).toHaveAttribute('type', 'password')
    expect(pw).toHaveValue('')
    expect(screen.getByLabelText('Enable secret')).toHaveValue('')
  })

  it('creates a profile and clears the form afterwards', async () => {
    render(<DeviceAccess />)
    await screen.findByText('core-switches')
    fireEvent.click(screen.getByRole('button', { name: 'New profile' }))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'edge' } })
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'admin' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 's3cret' } })
    fireEvent.change(screen.getByLabelText('Enable secret'), { target: { value: 'en4ble' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save profile' }))

    await waitFor(() => expect(bodies.post).toMatchObject({
      name: 'edge', username: 'admin', password: 's3cret', enable_secret: 'en4ble',
    }))
    await waitFor(() => expect(screen.queryByLabelText('Password')).not.toBeInTheDocument())
    expect(document.body.innerHTML).not.toContain('s3cret')
    fireEvent.click(screen.getByRole('button', { name: 'New profile' }))
    expect(screen.getByLabelText('Password')).toHaveValue('')
  })

  it('does not send password when editing without typing one', async () => {
    render(<DeviceAccess />)
    await screen.findByText('core-switches')
    fireEvent.click(screen.getByRole('button', { name: 'Edit core-switches' }))
    fireEvent.change(screen.getByLabelText('Description'), { target: { value: 'New desc' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save profile' }))

    await waitFor(() => expect(bodies.put).toBeDefined())
    expect(bodies.put.description).toBe('New desc')
    expect(bodies.put).not.toHaveProperty('password')
    expect(bodies.put).not.toHaveProperty('enable_secret')
  })

  it('sends an empty enable_secret when asked to clear it', async () => {
    render(<DeviceAccess />)
    await screen.findByText('core-switches')
    fireEvent.click(screen.getByRole('button', { name: 'Edit core-switches' }))
    fireEvent.click(screen.getByLabelText('Clear enable secret'))
    fireEvent.click(screen.getByRole('button', { name: 'Save profile' }))

    await waitFor(() => expect(bodies.put).toBeDefined())
    expect(bodies.put.enable_secret).toBe('')
    expect(bodies.put).not.toHaveProperty('password')
  })

  it('shows the 409 detail when deleting a profile in use', async () => {
    server.use(http.delete('/api/device-access/credential-profiles/:id', () =>
      HttpResponse.json({ detail: 'Profile is assigned to 2 NAS' }, { status: 409 })))
    render(<DeviceAccess />)
    await screen.findByText('core-switches')
    fireEvent.click(screen.getByRole('button', { name: 'Delete core-switches' }))
    fireEvent.click(screen.getByRole('button', { name: 'Confirm delete' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Profile is assigned to 2 NAS')
  })

  it('hides create, edit and delete for admin (not superadmin)', async () => {
    mockRole = 'admin'
    render(<DeviceAccess />)
    expect(await screen.findByText('core-switches')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'New profile' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Edit core-switches' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Delete core-switches' })).not.toBeInTheDocument()
  })

  it('shows the backend detail, e.g. missing vault key', async () => {
    server.use(http.get('/api/device-access/credential-profiles', () =>
      HttpResponse.json({ detail: 'Vault key not configured' }, { status: 503 })))
    render(<DeviceAccess />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Vault key not configured')
  })
})

describe('NAS management', () => {
  async function openNasTab() {
    render(<DeviceAccess />)
    fireEvent.click(await screen.findByRole('button', { name: 'NAS management' }))
    await screen.findByText('sw-edge')
  }

  it('lists unmanaged NAS as not managed and saves edits', async () => {
    await openNasTab()
    const edgeRow = screen.getByText('sw-edge').closest('tr')
    expect(within(edgeRow).getByText('Not managed')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Edit 10.0.0.2' }))
    fireEvent.change(screen.getByLabelText('Vendor'), { target: { value: 'mikrotik' } })
    fireEvent.change(screen.getByLabelText('Model'), { target: { value: 'routeros' } })
    fireEvent.change(screen.getByLabelText('Protocol'), { target: { value: 'telnet' } })
    fireEvent.change(screen.getByLabelText('Credential profile'), { target: { value: '7' } })
    fireEvent.click(screen.getByLabelText('Backup enabled'))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => expect(bodies.nasPut).toBeDefined())
    expect(bodies.nasPut).toMatchObject({
      vendor: 'mikrotik', model: 'routeros', protocol: 'telnet',
      credential_profile_id: 7, backup_enabled: true,
    })
  })

  it('applies bulk by category and shows the counts', async () => {
    await openNasTab()
    fireEvent.change(screen.getByLabelText('Bulk category'), { target: { value: '1' } })
    fireEvent.change(screen.getByLabelText('Bulk vendor'), { target: { value: 'cambium' } })
    fireEvent.click(screen.getByRole('button', { name: 'Apply to category' }))

    await waitFor(() => expect(bodies.bulk).toMatchObject({ category_id: 1, vendor: 'cambium' }))
    expect(await screen.findByText(/Updated: 2/)).toHaveTextContent('Created: 3')
  })

  it('shows per-row errors on CSV dry run', async () => {
    await openNasTab()
    const file = new File(['nasname,vendor\n10.9.9.9,cisco\n'], 'nas.csv', { type: 'text/csv' })
    fireEvent.change(screen.getByLabelText('CSV file'), { target: { files: [file] } })
    fireEvent.click(screen.getByLabelText('Validate only (dry run)'))
    fireEvent.click(screen.getByRole('button', { name: 'Validate' }))

    expect(await screen.findByText('Unknown credential profile')).toBeInTheDocument()
    expect(screen.getByText('10.9.9.9', { selector: 'td' })).toBeInTheDocument()
    expect(bodies.csvUrl).toContain('dry_run=true')
  })
})

describe('navigation', () => {
  const items = [{ name: 'Device Access', path: '/device-access', module: 'device_access', allowedRoles: ['admin'] }]
  const hasRole = () => true

  it('shows Device Access only when the module is enabled', () => {
    expect(filterNavItems(items, hasRole, () => false)).toHaveLength(0)
    expect(filterNavItems(items, hasRole, (k) => k === 'device_access')).toHaveLength(1)
  })
})
