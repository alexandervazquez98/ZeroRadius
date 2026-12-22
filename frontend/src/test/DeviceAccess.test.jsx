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
    credential_profile_name: 'core-switches', backup_enabled: true, automation_supported: true,
  },
  {
    nas_id: 2, nasname: '10.0.0.2', shortname: 'sw-edge', category_id: 1, category_name: 'AP_CAMBIUM',
    managed: false, vendor: null, model: null, mgmt_ip: null, effective_mgmt_ip: '10.0.0.2',
    protocol: null, port: null, effective_port: null, credential_profile_id: null,
    credential_profile_name: null, backup_enabled: null, automation_supported: null,
  },
]
const PLATFORMS = ['ios', 'nxos', 'aoscx', 'routeros', 'moxa']
const UNSUPPORTED = 'Not supported by Automation and Credential rotation (supported: ios, nxos, aoscx, routeros, moxa)'

let bodies
beforeEach(() => {
  mockRole = 'superadmin'
  bodies = {}
  server.use(
    http.get('/api/device-access/credential-profiles', () => HttpResponse.json([profile])),
    http.get('/api/device-access/nas', () => HttpResponse.json({ items: nasRows, total: 2, automation_platforms: PLATFORMS })),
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
      return HttpResponse.json({ updated: 2, created: 3, warnings: [`eds: ${UNSUPPORTED}`] })
    }),
    http.post('/api/device-access/nas/bulk/csv', ({ request }) => {
      bodies.csvUrl = request.url
      return HttpResponse.json({
        created: 1, updated: 0, dry_run: true,
        errors: [{ row: 3, nasname: '10.9.9.9', error: 'Unknown credential profile' }],
        warnings: [{ row: 4, nasname: '10.9.9.8', warning: `eds: ${UNSUPPORTED}` }],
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

describe('profiles that use a RADIUS user', () => {
  it('creates one without asking for a password', async () => {
    render(<DeviceAccess />)
    await screen.findByText('core-switches')
    fireEvent.click(screen.getByRole('button', { name: 'New profile' }))
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'svc' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'typed-before' } })
    fireEvent.change(screen.getByLabelText('Password source'), { target: { value: 'radius' } })
    fireEvent.change(screen.getByLabelText('RADIUS username'), { target: { value: 'svc-user' } })
    expect(screen.queryByLabelText('Password')).toBeNull()
    expect(screen.getByText(/zr-service-accounts/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Save profile' }))

    await waitFor(() => expect(bodies.post).toEqual({
      name: 'svc', description: '', username: 'svc-user', source: 'radius',
    }))
  })

  it('shows the source and requires a password to go back to a stored one', async () => {
    server.use(http.get('/api/device-access/credential-profiles', () =>
      HttpResponse.json([{ ...profile, source: 'radius', has_password: false }])))
    render(<DeviceAccess />)
    expect(await screen.findByText('From RADIUS user')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Edit core-switches' }))
    expect(screen.getByLabelText('Password source')).toHaveValue('radius')
    fireEvent.change(screen.getByLabelText('Password source'), { target: { value: 'vault' } })
    expect(screen.getByLabelText('Password')).toBeRequired()
  })
})

describe('credential profile search', () => {
  it('matches name, description and the set columns, never the username', async () => {
    server.use(http.get('/api/device-access/credential-profiles', () => HttpResponse.json([
      profile,
      { ...profile, id: 8, name: 'Towers', description: 'Moxa rings', username: 'svc-login', has_enable_secret: false },
    ])))
    render(<DeviceAccess />)
    await screen.findByText('Towers')
    const search = (value) => fireEvent.change(screen.getByLabelText('Search profiles'), { target: { value } })
    const shown = () => ['core-switches', 'Towers'].filter((n) => screen.queryByText(n))

    search('TOWER'); expect(shown()).toEqual(['Towers'])
    search(' rings '); expect(shown()).toEqual(['Towers'])
    search('no'); expect(shown()).toEqual(['Towers'])
    search('yes'); expect(shown()).toEqual(['core-switches', 'Towers'])
    search('svc-login'); expect(shown()).toEqual([])
    expect(screen.getByText('No matches.')).toBeInTheDocument()
    search(''); expect(shown()).toEqual(['core-switches', 'Towers'])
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

  it('suggests the automation platforms first, then other Oxidized models, and keeps free text', async () => {
    await openNasTab()
    fireEvent.click(screen.getByRole('button', { name: 'Edit 10.0.0.2' }))
    const input = screen.getByLabelText('Model')
    const options = [...document.getElementById(input.getAttribute('list')).options].map((o) => o.value)
    expect(options.slice(0, 5)).toEqual(PLATFORMS)
    expect(options).toContain('aosw')
    expect(new Set(options).size).toBe(options.length)
    expect(screen.queryByText(UNSUPPORTED)).toBeNull()

    fireEvent.change(input, { target: { value: 'EDS' } })
    expect(screen.getByText(UNSUPPORTED)).toBeInTheDocument()
    fireEvent.change(input, { target: { value: ' Moxa ' } })
    expect(screen.queryByText(UNSUPPORTED)).toBeNull()

    fireEvent.change(input, { target: { value: 'EDS' } })
    fireEvent.change(screen.getByLabelText('Vendor'), { target: { value: 'moxa' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(bodies.nasPut).toMatchObject({ model: 'EDS' }))
  })

  it('shows in the table which NAS the automation engine can use and why not', async () => {
    const row = (id, over) => ({ ...nasRows[0], nas_id: id, nasname: `10.0.1.${id}`, shortname: `sw-${id}`, ...over })
    server.use(http.get('/api/device-access/nas', () => HttpResponse.json({
      total: 4, automation_platforms: PLATFORMS,
      items: [nasRows[1], row(3, {}), row(4, { model: 'EDS', automation_supported: false }),
        row(5, { credential_profile_id: null, credential_profile_name: null })],
    })))
    await openNasTab()
    const cells = (name) => within(screen.getByText(name).closest('tr'))
    expect(cells('sw-3').getByText('Supported')).toBeInTheDocument()
    expect(cells('sw-4').getByText('Unsupported model')).toHaveAttribute('title', UNSUPPORTED)
    expect(cells('sw-5').getByText('No credential profile')).toBeInTheDocument()
    expect(cells('sw-edge').queryByText(/Supported|Unsupported|No credential/)).toBeNull()
  })

  it('searches on the server with the category, from the first page', async () => {
    const queries = []
    server.use(
      http.get('/api/nas-categories', () => HttpResponse.json([{ id: 1, name: 'AP_CAMBIUM' }])),
      http.get('/api/device-access/nas', ({ request }) => {
        const params = Object.fromEntries(new URL(request.url).searchParams)
        queries.push(params)
        const none = params.q === 'zzz'
        return HttpResponse.json({ items: none ? [] : nasRows, total: none ? 0 : 60, automation_platforms: PLATFORMS })
      }))
    await openNasTab()
    await screen.findAllByRole('option', { name: 'AP_CAMBIUM' })
    fireEvent.change(screen.getByLabelText('Category'), { target: { value: '1' } })
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    await waitFor(() => expect(queries.at(-1)).toEqual({ skip: '25', limit: '25', category_id: '1' }))

    fireEvent.change(screen.getByLabelText('Search NAS'), { target: { value: 'mo' } })
    fireEvent.change(screen.getByLabelText('Search NAS'), { target: { value: ' moxa ' } })
    await waitFor(() => expect(queries.at(-1)).toEqual({ skip: '0', limit: '25', category_id: '1', q: 'moxa' }))
    expect(queries.some((x) => x.q === 'mo')).toBe(false)

    fireEvent.change(screen.getByLabelText('Search NAS'), { target: { value: 'zzz' } })
    expect(await screen.findByText('No matches.')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Search NAS'), { target: { value: '' } })
    expect(await screen.findByText('sw-edge')).toBeInTheDocument()
    expect(queries.at(-1)).not.toHaveProperty('q')
  })

  it('ignores an old search that answers after a newer one', async () => {
    let releaseOld
    server.use(http.get('/api/device-access/nas', async ({ request }) => {
      const q = new URL(request.url).searchParams.get('q')
      if (q === 'old') await new Promise((r) => { releaseOld = r })
      const items = q ? [{ ...nasRows[0], shortname: `result-${q}` }] : nasRows
      return HttpResponse.json({ items, total: items.length, automation_platforms: PLATFORMS })
    }))
    await openNasTab()
    fireEvent.change(screen.getByLabelText('Search NAS'), { target: { value: 'old' } })
    await waitFor(() => expect(releaseOld).toBeDefined())
    fireEvent.change(screen.getByLabelText('Search NAS'), { target: { value: 'new' } })
    await screen.findByText('result-new')
    releaseOld()
    await new Promise((r) => setTimeout(r, 100))
    expect(screen.getByText('result-new')).toBeInTheDocument()
    expect(screen.queryByText('result-old')).toBeNull()
  })

  it('applies bulk by category and shows the counts and the model warning', async () => {
    await openNasTab()
    fireEvent.change(screen.getByLabelText('Bulk category'), { target: { value: '1' } })
    fireEvent.change(screen.getByLabelText('Bulk vendor'), { target: { value: 'cambium' } })
    fireEvent.click(screen.getByRole('button', { name: 'Apply to category' }))

    await waitFor(() => expect(bodies.bulk).toMatchObject({ category_id: 1, vendor: 'cambium' }))
    expect(await screen.findByText(/Updated: 2/)).toHaveTextContent('Created: 3')
    expect(screen.getByText(`eds: ${UNSUPPORTED}`)).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Bulk model'), { target: { value: 'EDS' } })
    expect(screen.getByText(UNSUPPORTED)).toBeInTheDocument()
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
    const warning = screen.getByText(`eds: ${UNSUPPORTED}`).closest('tr')
    expect(within(warning).getByText('10.9.9.8')).toBeInTheDocument()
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
