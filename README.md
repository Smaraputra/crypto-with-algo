# CryptoWithAlgo

CryptoWithAlgo is a crypto market tracker and trading research app that I build and run alone. I use the research side to answer one question about every trading idea. After trading costs, does it still make money on prices it was not built on?

So far no idea has passed all of its tests. The code, the rules and the results, including the failures, are in this repository.

![The research record page, showing 0 validated ideas and the evidence collected for each idea still under test](assets/screenshots/lab-record.png)

[Live site](https://cryptowithalgo.com) | [Case study](https://agungsmaraputra.com/projects/cryptowithalgo) | [Every study](src/content/research/catalog.ts) | [Result files](scripts/research/py/records)

## One idea, from start to finish

On Lighter, a crypto futures exchange, a sharp fall can force traders with borrowed money to sell. The idea was to buy five minutes after a burst of forced selling ends and hold for about two hours.

1. I wrote down six versions of the rule and what each one had to reach, then ran them on prices from February 2025 to June 2026. One of the six passed. It averaged +0.20% a trade, with each day counted equally. That is after the gap between buy and sell prices, a half-second delay on every order, and the funding payments futures traders make to each other. The account type I tested pays no trading fee on Lighter.
2. One winner out of six can be luck, so I tested that version again on July to October 2026, months the first test did not use. I fixed the [conditions](scripts/research/py/horizon/l1c/lock.py) before looking at them.
3. The average fell to +0.10%. With that few trades the true average could be as low as -0.13%, and I had required that low end to stay above +0.013%. The idea [failed](scripts/research/py/records/horizon_l1c_result.json), and I closed it.

The second test had only 72 days with trades, so it does not prove the idea wrong. It means there is not enough evidence to put money on it.

## How I keep the tests honest

- I commit the hypothesis, the number of variations and the pass mark before a study runs. The newer Python studies also store a hash of their own code and refuse to run if it has changed.
- One [ledger](scripts/research/ledger.ts) counts every configuration tried, across the TypeScript and Python studies. The more you try, the better the luckiest one looks, so I use the [deflated Sharpe ratio](src/lib/stats/deflated-sharpe.ts), a score that gets stricter as the number of attempts grows.
- The [data loader](scripts/research/load-dataset.ts) holds back the most recent period unless a study is allowed to open it. A test fails if a TypeScript file outside a short approved list reads the raw data directly.
- The backtester charges [fees, slippage](src/lib/backtest/cost-model.ts) and [funding](src/lib/backtest/funding.ts). It can also run a [random strategy](src/lib/backtest/random-entry-benchmark.ts) that trades about as often as the real one, to show what luck alone would earn.
- Some ideas are also tracked on live prices, with the pass mark set before the tracking began. The screenshot above shows them.

I tested the app's own price score as well. It did not beat chance after costs in any of four studies, so the app labels it as having no edge.

## What is in the app

Anyone can read the [research record](https://cryptowithalgo.com/research/record) without signing in. With a free account you can also use live Binance prices and charts, a portfolio with cost basis (FIFO, LIFO and HIFO), price alerts and notes.

The other research pages, the backtester, the cost calculator, the trade journal and the paper trading pages are limited to my account on the live site. To see them, run the app yourself with your own email as `ADMIN_EMAIL`.

Behind the pages:

- Scheduled jobs collect candles, funding rates and futures data into MongoDB, score ten markets, and grade each past score by what the price did next. Every score carries the version of the formula that made it, so a new formula never rewrites old scores.
- Recorders save live order books, trades and forced sales for later studies.
- The server relays the Binance price streams, so the browser never connects to Binance directly.
- A paper trading engine runs rules against live order books. It places no orders and holds no exchange keys.

## Built with

| Part | Tools |
|:--|:--|
| App | Next.js (App Router), React, TypeScript, Tailwind CSS, shadcn/ui |
| Data | MongoDB with Mongoose, Redis, Binance REST and WebSocket feeds |
| Charts | KlineCharts, Recharts, Three.js on the home page |
| Research | TypeScript and Python |
| Tests | Vitest, Testing Library, Playwright, pytest |
| Hosting | Docker Compose and Caddy on my own server, GitHub Actions |

Pull requests run lint, type checks, unit tests and end-to-end tests against a production build. A merge to `main` deploys to the server.

## Run it locally

You need Node.js 20.19 or newer, and Docker for MongoDB and Redis.

```bash
git clone https://github.com/Smaraputra/crypto-with-algo.git
cd crypto-with-algo
npm ci --legacy-peer-deps
cp .env.example .env.local
docker compose up -d
```

In `.env.local`, set these values:

| Variable | Value |
|:--|:--|
| `NEXTAUTH_SECRET` | The output of `openssl rand -base64 32` |
| `SEED_EMAIL`, `SEED_PASSWORD` | The login for your demo account |
| `ADMIN_EMAIL` | The same email, to open the research pages |

Then create the demo account and start the app:

```bash
npm run seed
npm run dev
```

Open http://localhost:3000, sign in with the demo account and accept the terms. Market data needs no exchange key. Binance refuses requests from some places, including many US addresses, so you may need to point `BINANCE_API_URL` at an address you can reach. [.env.example](.env.example) explains the other settings.

## Folders

| Path | What is there |
|:--|:--|
| `src/app`, `src/components` | Pages, API routes and interface |
| `src/lib` | Backtester, cost model, scoring, statistics, paper trading |
| `scripts/research` | The studies, their rules and their results |
| `scripts/ops` | Data collection, recorders and the paper trading service |
| `e2e` | End-to-end tests |

## Not financial advice

This is a personal research project, and nothing in it is a recommendation to trade. The software comes as is, without warranty.

## License

[MIT](LICENSE). To report a security problem, see [SECURITY.md](SECURITY.md).
