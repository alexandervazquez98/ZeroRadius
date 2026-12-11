import React from 'react';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { vi } from 'vitest';
import pkg from '../../package.json';
import Layout from '../components/Layout';

vi.mock('../context/AuthContext', () => ({
    useAuth: () => ({
        logout: vi.fn(),
        user: { username: 'admin' },
        role: 'admin',
        hasRole: () => true,
    }),
}));
vi.mock('../components/NTPIndicator', () => ({ default: () => null }));
vi.mock('../components/LogViewer', () => ({ default: () => null }));
vi.mock('../components/SessionManager', () => ({ default: () => null }));

describe('Layout version footer', () => {
    it('shows the version from package.json', () => {
        render(
            <MemoryRouter>
                <Layout />
            </MemoryRouter>
        );

        expect(screen.getByText(`v${pkg.version}`)).toBeInTheDocument();
    });

    it('no longer shows the hardcoded v1.0.0', () => {
        render(
            <MemoryRouter>
                <Layout />
            </MemoryRouter>
        );

        expect(screen.queryByText('v1.0.0')).not.toBeInTheDocument();
    });
});
