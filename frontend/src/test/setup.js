import '@testing-library/jest-dom'
import { server } from './mocks/server'

// jsdom's Blob has no stream(). Node's fetch, which MSW uses to build the
// response of an intercepted XHR blob download, calls it.
if (typeof Blob !== 'undefined' && typeof Blob.prototype.stream !== 'function') {
  Blob.prototype.stream = function stream() {
    const blob = this
    return new ReadableStream({
      async start(controller) {
        controller.enqueue(new Uint8Array(await blob.arrayBuffer()))
        controller.close()
      },
    })
  }
}

// Start MSW server before all tests, reset handlers after each test,
// and clean up after the suite finishes.
beforeAll(() => server.listen({ onUnhandledRequest: 'warn' }))
afterEach(() => server.resetHandlers())
afterAll(() => server.close())
