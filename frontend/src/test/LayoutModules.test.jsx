/**
 * Layout (#264): the Modules entry is superadmin only, and nav entries of a
 * disabled module are hidden.
 */
import React from 'react'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import Layout, { filterNavItems } from '../components/Layout'

let role = 'superadmin'
vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    logout: vi.fn(),
    user: { username: 'u' },
    role,
    hasRole: (roles) => roles.includes(role),
  }),
}))
vi.mock('../components/NTPIndicator', () => ({ default: () => null }))
vi.mock('../components/BackupIndicator', () => ({ default: () => null }))
vi.mock('../components/NotificationBell', () => ({ default: () => null }))
vi.mock('../components/LogViewer', () => ({ default: () => null }))
vi.mock('../components/SessionManager', () => ({ default: () => null }))

beforeEach(() => {
  role = 'superadmin'
})

describe('Layout modules entry', () => {
  it('shows Modules to a superadmin', () => {
    render(<MemoryRouter><Layout /></MemoryRouter>)

    expect(screen.getByRole('link', { name: 'Modules' })).toBeInTheDocument()
  })

  it('hides Modules from an admin', () => {
    role = 'admin'

    render(<MemoryRouter><Layout /></MemoryRouter>)

    expect(screen.queryByRole('link', { name: 'Modules' })).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Nodes' })).toBeInTheDocument()
  })
})

describe('filterNavItems', () => {
  const items = [
    { name: 'Dashboard', path: '/' },
    { name: 'Backups', path: '/backups', module: 'config_backup' },
    { name: 'Admins', path: '/admins', allowedRoles: ['superadmin'] },
  ]

  it('hides entries of disabled modules and keeps the rest', () => {
    const visible = filterNavItems(items, () => true, () => false)

    expect(visible.map(i => i.name)).toEqual(['Dashboard', 'Admins'])
  })

  it('shows entries of enabled modules', () => {
    const visible = filterNavItems(items, () => true, (key) => key === 'config_backup')

    expect(visible.map(i => i.name)).toEqual(['Dashboard', 'Backups', 'Admins'])
  })

  it('still applies the role filter', () => {
    const visible = filterNavItems(items, () => false, () => true)

    expect(visible.map(i => i.name)).toEqual(['Dashboard', 'Backups'])
  })
})
