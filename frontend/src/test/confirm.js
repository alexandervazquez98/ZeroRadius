import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { expect } from 'vitest'

/** Answers the shared confirmation dialog, after checking what it says (#330). */
export async function answerDialog(name, button, text) {
  const dialog = await screen.findByRole('dialog', { name })
  if (text) expect(dialog).toHaveTextContent(text)
  fireEvent.click(within(dialog).getByRole('button', { name: button }))
  await waitFor(() => expect(screen.queryByRole('dialog', { name })).toBeNull())
}
