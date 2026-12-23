/** Deletes that used the browser dialog or their own one (#330). */
import React from 'react'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { server } from './mocks/server'
import { answerDialog } from './confirm'
import { ToastProvider } from '../context/ToastContext'
import CircuitPage from '../pages/CircuitPage'
import NetworkSegmentsPage from '../pages/NetworkSegments'
import BandwidthProfilesTab from '../components/access-policies/BandwidthProfilesTab'

function renderPage(page) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <ToastProvider>{page}</ToastProvider>
      </QueryClientProvider>
    </MemoryRouter>
  )
}

describe('Shared confirmation', () => {
  it.each([
    ['circuit', '/api/circuits', <CircuitPage key="c" />, { id: 4, name: 'CIR-1', cir_id: 'CIR-1' }],
    ['segment', '/api/network-segments', <NetworkSegmentsPage key="s" />, { id: 4, name: 'Branch', cidr: '10.0.0.0/24' }],
  ])('deletes a %s only after the confirmation', async (what, url, page, item) => {
    const deleted = []
    server.use(
      http.get(url, () => HttpResponse.json([item])),
      http.delete(`${url}/:id`, ({ params }) => {
        deleted.push(params.id)
        return HttpResponse.json({ ok: true })
      })
    )
    renderPage(page)
    fireEvent.click(await screen.findByTitle('Delete'))
    await answerDialog(`Delete ${what}`, 'Cancel', item.name)
    expect(deleted).toEqual([])
    fireEvent.click(screen.getByTitle('Delete'))
    await answerDialog(`Delete ${what}`, 'Delete')
    await waitFor(() => expect(deleted).toEqual(['4']))
  })

  it('keeps unsaved bandwidth changes unless they are discarded', async () => {
    const profile = (name) => ({ name, downlink_high: '1', uplink_high: '1', downlink_low: '1', uplink_low: '1' })
    const profiles = [profile('gold'), profile('silver')]
    const onSelectProfile = vi.fn()
    renderPage(<BandwidthProfilesTab profiles={profiles} selectedProfile={profiles[0]} onSelectProfile={onSelectProfile}
      onSave={vi.fn()} fieldErrors={{}} canWrite />)
    fireEvent.change(screen.getAllByDisplayValue('gold').find((el) => el.tagName === 'INPUT'), { target: { value: 'gold2' } })
    const other = screen.getByText('silver')
    const pick = () => (other.tagName === 'OPTION'
      ? fireEvent.change(other.closest('select'), { target: { value: 'silver' } }) : fireEvent.click(other))
    pick()
    await answerDialog('Unsaved changes', 'Cancel')
    expect(onSelectProfile).not.toHaveBeenCalled()
    pick()
    await answerDialog('Unsaved changes', 'Discard changes')
    expect(onSelectProfile).toHaveBeenCalledWith(profiles[1])
  })
})
