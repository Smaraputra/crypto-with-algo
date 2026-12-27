import React from 'react';
import Link from 'next/link';
import { LiveTicker } from './LiveTicker';
import { LiveCandles } from './LiveCandles';
import { SessionCta } from './SessionCta';
import { HeroGlobe } from './hero/HeroGlobe';
import { EvidenceTape } from './EvidenceTape';

export function HomePage() {
  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-16 px-4 py-12 sm:gap-20 sm:px-6 sm:py-16">
      {/* Hero section */}
      <section className="grid grid-cols-1 items-center gap-8 lg:grid-cols-2 lg:gap-12">
        <div className="order-1 flex flex-col items-start text-left lg:order-none lg:col-start-1 lg:row-start-1">
          <h1 className="hero-animate-headline max-w-3xl text-3xl font-semibold tracking-tight text-foreground sm:text-5xl">
            A crypto market tracker with an open research lab
          </h1>
          <p className="hero-animate-subline mt-4 max-w-2xl text-base leading-relaxed text-ink-2 sm:text-lg">
            Track live crypto prices, study a coin on its chart, and follow an open record of trading ideas tested on live data.
          </p>

          <div className="hero-animate-ctas mt-8 flex flex-wrap items-center gap-4">
            <SessionCta className="rounded-full bg-brand px-5 py-2.5 text-[15px] font-semibold text-brand-foreground transition-opacity hover:opacity-90" />
            <Link
              href="/how-it-works"
              className="rounded-xl border border-edge px-5 py-2.5 text-[15px] font-medium text-foreground transition-colors hover:bg-card"
            >
              See how it works
            </Link>
          </div>
        </div>

        <div className="hero-animate-globe order-2 flex justify-center w-full lg:order-none lg:col-start-2 lg:row-start-1 lg:row-span-2">
          <HeroGlobe />
        </div>

        <div className="hero-animate-ticker order-3 w-full lg:order-none lg:col-start-1 lg:row-start-2">
          <LiveTicker />
        </div>
      </section>

      {/* Real capabilities section */}
      <section className="flex flex-col gap-8">
        <div className="max-w-2xl">
          <h2 className="text-2xl font-semibold tracking-tight text-foreground sm:text-3xl">
            What you can do
          </h2>
          <p className="mt-2 text-base text-ink-2">
            A free account gives you the market pages, a portfolio, price alerts, and notes. The lab record needs no account.
          </p>
        </div>

        <div className="grid grid-cols-1 gap-6 md:grid-cols-12">
          {/* Main feature highlight panel */}
          <div className="rounded-panel border border-line bg-card p-6 md:col-span-7 sm:p-8">
            <h3 className="text-lg font-semibold text-foreground">
              Market and coin study
            </h3>
            <p className="mt-2 text-sm leading-relaxed text-ink-2">
              Live prices and charts from Binance public market data, with structure overlays, moving averages, and drawing tools.
            </p>
            <div className="mt-6 border-t border-line pt-4">
              <ul className="space-y-1.5 text-sm text-ink-2">
                <li>Live prices and charts with the 24-hour change</li>
                <li>Structure overlays, 50-period moving average, and MACD</li>
                <li>Recent headlines for the coin you are looking at</li>
              </ul>
            </div>
          </div>

          {/* Secondary feature highlight panel */}
          <div className="rounded-panel border border-line bg-card p-6 md:col-span-5 sm:p-8">
            <h3 className="text-lg font-semibold text-foreground">
              Portfolio and notes
            </h3>
            <p className="mt-2 text-sm leading-relaxed text-ink-2">
              Holdings tracking with FIFO, LIFO, and HIFO cost basis calculations, CSV export, and plain text notes for your own research.
            </p>
            <div className="mt-6 border-t border-line pt-4">
              <ul className="space-y-1.5 text-sm text-ink-2">
                <li>Cost basis tracking and CSV export of transactions</li>
                <li>Holdings and their value over time</li>
                <li>Plain text research notes</li>
              </ul>
            </div>
          </div>

          {/* Smaller features row */}
          <div className="rounded-panel border border-line bg-card p-6 md:col-span-6">
            <h3 className="text-base font-semibold text-foreground">
              Lab record
            </h3>
            <p className="mt-1.5 text-sm leading-relaxed text-ink-2">
              Every trading idea under test with its evidence so far, and the ones that failed.{' '}
              <Link
                href="/research/record"
                className="font-medium text-foreground underline underline-offset-4 hover:text-foreground/80"
              >
                Read it without an account
              </Link>
              .
            </p>
          </div>

          <div className="rounded-panel border border-line bg-card p-6 md:col-span-6">
            <h3 className="text-base font-semibold text-foreground">
              Price alerts
            </h3>
            <p className="mt-1.5 text-sm leading-relaxed text-ink-2">
              Price and percent-move alerts shown in the app.
            </p>
          </div>
        </div>

        <p className="max-w-2xl text-sm leading-relaxed text-ink-2">
          The site also has Cost Check for trading costs, a backtest, and a trade journal. Those run on the owner&apos;s account only, and a free account does not include them.
        </p>
      </section>

      {/* Live BTC and ETH candles section */}
      <section aria-label="Live BTC and ETH, hour by hour" className="flex flex-col gap-6">
        <div className="max-w-2xl">
          <h2 className="text-2xl font-semibold tracking-tight text-foreground sm:text-3xl">
            Live BTC and ETH, hour by hour
          </h2>
          <p className="mt-2 text-base text-ink-2">
            The last 48 hours from Binance public market data, updating as trades come in.
          </p>
        </div>
        <LiveCandles />
      </section>

      {/* How evidence builds section */}
      <EvidenceTape />

      {/* Call to action section */}
      <section className="flex flex-col items-center rounded-panel border border-line bg-card/40 py-12 px-6 text-center sm:py-16">
        <h2 className="text-2xl font-semibold tracking-tight text-foreground sm:text-3xl">
          Start tracking with honest data
        </h2>
        <p className="mt-3 max-w-xl text-base text-ink-2">
          Free account with no exchange connection, deposits, or API keys.
        </p>
        <div className="mt-6">
          <SessionCta className="rounded-full bg-brand px-6 py-3 text-[15px] font-semibold text-brand-foreground transition-opacity hover:opacity-90" />
        </div>
      </section>
    </div>
  );
}
