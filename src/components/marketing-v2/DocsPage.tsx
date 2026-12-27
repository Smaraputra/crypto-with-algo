import React from 'react';
import Link from 'next/link';

export function DocsPage() {
  return (
    <div className="mx-auto flex max-w-4xl flex-col gap-12 px-4 py-12 sm:px-6 sm:py-16">
      <header>
        <h1 className="text-3xl font-semibold tracking-tight text-foreground sm:text-4xl">
          Documentation
        </h1>
        <p className="mt-2 text-base text-ink-2 leading-relaxed">
          Platform guide, feature descriptions, data sources, and system constraints.
        </p>
      </header>

      {/* Getting started */}
      <section className="rounded-panel border border-line bg-card p-6 sm:p-8">
        <h2 className="text-xl font-semibold text-foreground sm:text-2xl">
          Getting started
        </h2>
        <div className="mt-4 space-y-4 text-sm leading-relaxed text-ink-2">
          <p>
            CryptoWithAlgo is an open market tracker and research notebook. An account is free, with no exchange connection, deposits, or API keys.
          </p>
          <ul className="list-disc pl-5 space-y-2">
            <li>
              <strong className="text-foreground">Create your account:</strong> Register with an email address to save your coin watchlist, track holdings, and keep research notes.
            </li>
            <li>
              <strong className="text-foreground">Explore market feeds:</strong> Use the dashboard to monitor live prices and 24-hour changes from Binance public market data.
            </li>
            <li>
              <strong className="text-foreground">Follow open experiments:</strong> The{' '}
              <Link
                href="/research/record"
                className="font-medium text-foreground underline underline-offset-4 hover:text-foreground/80"
              >
                lab record
              </Link>{' '}
              follows trading ideas tested on live data, where ideas that fail stay on the record. You need no account to read it.
            </li>
          </ul>
        </div>
      </section>

      {/* Feature reference */}
      <section className="rounded-panel border border-line bg-card p-6 sm:p-8">
        <h2 className="text-xl font-semibold text-foreground sm:text-2xl">
          Feature reference
        </h2>
        <div className="mt-4 space-y-4 text-sm leading-relaxed text-ink-2">
          <p>
            Detailed descriptions of platform tools and metrics:
          </p>
          <ul className="list-disc pl-5 space-y-2.5">
            <li>
              <strong className="text-foreground">Market and chart:</strong> Live prices and charts from Binance public market data, with the 24-hour change.
            </li>
            <li>
              <strong className="text-foreground">Coin study:</strong> A chart with structure overlays, a 50-period moving average and MACD, drawing tools, and recent headlines for the coin.
            </li>
            <li>
              <strong className="text-foreground">Research lab:</strong> Trading ideas are tested on live data, and ideas that fail stay on the record. The lab record shows each test and where it stands, with or without an account.
            </li>
            <li>
              <strong className="text-foreground">Price score:</strong> Context only, measured on years of history with no edge after costs.
            </li>
            <li>
              <strong className="text-foreground">Portfolio:</strong> Holdings, value over time, cost basis with FIFO, LIFO, and HIFO, and CSV export of transactions.
            </li>
            <li>
              <strong className="text-foreground">Research notes:</strong> Plain text notes for your own research.
            </li>
            <li>
              <strong className="text-foreground">Price alerts:</strong> Price and percent-move alerts shown in the app.
            </li>
            <li>
              <strong className="text-foreground">Private tools:</strong> Cost Check, the backtest, and the trade journal run on the owner&apos;s account only.
            </li>
          </ul>
        </div>
      </section>

      {/* Data and limits */}
      <section className="rounded-panel border border-line bg-card p-6 sm:p-8">
        <h2 className="text-xl font-semibold text-foreground sm:text-2xl">
          Data and limits
        </h2>
        <div className="mt-4 space-y-4 text-sm leading-relaxed text-ink-2">
          <p>
            Important details on how data is sourced, updated, and constrained:
          </p>
          <ul className="list-disc pl-5 space-y-2.5">
            <li>
              <strong className="text-foreground">Binance public data:</strong> All spot and USDT-M perpetual market prices, orderbook snapshots, and candle series are sourced directly from Binance public API endpoints.
            </li>
            <li>
              <strong className="text-foreground">24h figures:</strong> Price changes, highs, lows, and quote volumes represent rolling 24-hour periods reported by the underlying exchange feeds, updating continuously.
            </li>
            <li>
              <strong className="text-foreground">Regional blocks:</strong> Access to public market data feeds may be unavailable or restricted for users residing in regions where Binance API services are blocked by local regulatory policies or internet service providers.
            </li>
          </ul>
        </div>
      </section>
    </div>
  );
}
