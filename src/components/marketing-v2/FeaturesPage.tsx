import React from 'react';
import Link from 'next/link';

export function FeaturesPage() {
  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-12 px-4 py-12 sm:px-6 sm:py-16">
      <header>
        <h1 className="text-3xl font-semibold tracking-tight text-foreground sm:text-4xl">
          Features
        </h1>
        <p className="mt-2 text-base text-ink-2 max-w-2xl leading-relaxed">
          Real tools and transparent data for tracking cryptocurrency markets, managing positions, and studying trade ideas.
        </p>
      </header>

      {/* Group 1: Market and coins */}
      <section className="rounded-panel border border-line bg-card p-6 sm:p-8">
        <h2 className="text-xl font-semibold text-foreground sm:text-2xl">
          Market and coins
        </h2>
        <div className="mt-6 grid grid-cols-1 gap-6 sm:grid-cols-2">
          <div>
            <h3 className="text-base font-semibold text-foreground">
              Market overview
            </h3>
            <p className="mt-1.5 text-sm leading-relaxed text-ink-2">
              Live prices and charts from Binance public market data, with the 24-hour change.
            </p>
          </div>
          <div>
            <h3 className="text-base font-semibold text-foreground">
              Coin study
            </h3>
            <p className="mt-1.5 text-sm leading-relaxed text-ink-2">
              A chart with structure overlays, a 50-period moving average and MACD, drawing tools, and recent headlines for the coin.
            </p>
          </div>
        </div>
      </section>

      {/* Group 2: Research */}
      <section className="rounded-panel border border-line bg-card p-6 sm:p-8">
        <h2 className="text-xl font-semibold text-foreground sm:text-2xl">
          Research
        </h2>
        <div className="mt-6 grid grid-cols-1 gap-6 sm:grid-cols-2">
          <div>
            <h3 className="text-base font-semibold text-foreground">
              Research lab
            </h3>
            <p className="mt-1.5 text-sm leading-relaxed text-ink-2">
              Trading ideas are tested on live data, and ideas that fail stay on the record. The{' '}
              <Link
                href="/research/record"
                className="font-medium text-foreground underline underline-offset-4 hover:text-foreground/80"
              >
                lab record
              </Link>{' '}
              shows each test and where it stands, and you need no account to read it.
            </p>
          </div>
          <div>
            <h3 className="text-base font-semibold text-foreground">
              Price score
            </h3>
            <p className="mt-1.5 text-sm leading-relaxed text-ink-2">
              Context only, measured on years of history with no edge after costs.
            </p>
          </div>
        </div>
      </section>

      {/* Group 3: Your account */}
      <section className="rounded-panel border border-line bg-card p-6 sm:p-8">
        <h2 className="text-xl font-semibold text-foreground sm:text-2xl">
          Your account
        </h2>
        <div className="mt-6 grid grid-cols-1 gap-6 sm:grid-cols-3">
          <div>
            <h3 className="text-base font-semibold text-foreground">
              Portfolio
            </h3>
            <p className="mt-1.5 text-sm leading-relaxed text-ink-2">
              Track holdings and value over time. Inspect cost basis with FIFO, LIFO, and HIFO, and download transactions as a CSV export.
            </p>
          </div>
          <div>
            <h3 className="text-base font-semibold text-foreground">
              Price alerts
            </h3>
            <p className="mt-1.5 text-sm leading-relaxed text-ink-2">
              Price and percent-move alerts shown in the app.
            </p>
          </div>
          <div>
            <h3 className="text-base font-semibold text-foreground">
              Research notes
            </h3>
            <p className="mt-1.5 text-sm leading-relaxed text-ink-2">
              Plain text notes for your own research.
            </p>
          </div>
        </div>
      </section>

      {/* Group 4: Private tools */}
      <section className="rounded-panel border border-line bg-card p-6 sm:p-8">
        <h2 className="text-xl font-semibold text-foreground sm:text-2xl">
          Private tools
        </h2>
        <p className="mt-2 max-w-2xl text-sm leading-relaxed text-ink-2">
          These run on the owner&apos;s account only. A free account does not include them.
        </p>
        <div className="mt-6 grid grid-cols-1 gap-6 sm:grid-cols-3">
          <div>
            <h3 className="text-base font-semibold text-foreground">
              Cost Check
            </h3>
            <p className="mt-1.5 text-sm leading-relaxed text-ink-2">
              Fees, slippage, and funding for a position size and hold length, before the trade.
            </p>
          </div>
          <div>
            <h3 className="text-base font-semibold text-foreground">
              Backtest
            </h3>
            <p className="mt-1.5 text-sm leading-relaxed text-ink-2">
              A price score configuration tested on stored history, with fees and a session breakdown.
            </p>
          </div>
          <div>
            <h3 className="text-base font-semibold text-foreground">
              Trade journal
            </h3>
            <p className="mt-1.5 text-sm leading-relaxed text-ink-2">
              Trades with the price score at the time, mistake tags, stats, and discipline reminders.
            </p>
          </div>
        </div>
      </section>
    </div>
  );
}
