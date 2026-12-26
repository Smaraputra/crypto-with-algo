/**
 * Thrown when the site has used up its own allowance for a kind of Binance
 * request, before Binance is asked.
 */
export class UpstreamBusyError extends Error {
  constructor() {
    super('Market data is busy. Please try again in a minute.');
  }
}
