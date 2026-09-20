# WBT/USDT cross-exchange arbitrage (WhiteBIT ↔ MEXC)

Balance-sheet / inventory bot: funds stay on **both** exchanges. Each cycle, if the **net** spread after taker fees is wide enough, the bot **buys WBT on the cheaper venue and sells the same size on the richer one**.

**v1 does not withdraw or transfer** between WhiteBIT and MEXC. When USDT piles up on one book and WBT on the other, rebalance by hand.

Root of this GitHub repo has unrelated scripts (`empty.py`, `mirror.py`). This bot lives only in `wbt-arb/`.

## How it decides

1. Polls REST order books: WhiteBIT `WBT_USDT`, MEXC `WBTUSDT`.
2. Walks **book depth** for the configured trade size (VWAP / worst price). Mid or last price is not used for the decision.
3. Applies **taker** fees on both legs:
   - effective buy = ask VWAP × (1 + taker)
   - effective sell = bid VWAP × (1 − taker)
4. Net spread % = (effective sell − effective buy) / effective buy × 100.
5. Trades only if net spread ≥ `min_spread_pct` (or CLI override) **and** the size fits:
   - `min(account balance, max_usdt / max_wbt)` per venue
   - exchange min size / precision (`minAmount`, `minTotal`, steps)

Default fees (overridden by config, then by private fee endpoints when keys exist):

| Venue    | Public taker | Notes                                      |
|----------|--------------|--------------------------------------------|
| WhiteBIT | 0.10%        | `GET /api/v4/public/markets` (`0.1` = 0.1%) |
| MEXC     | 0.05%        | `exchangeInfo.takerCommission` = `0.0005`   |

Round-trip taker cost is about **0.15%** before any edge. A 0.10% *net* threshold therefore already requires a wider *gross* book spread.

## Quick start

```bash
cd wbt-arb
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp config.example.yaml config.yaml
cp .env.example .env          # only needed for balances / live orders

# Public books, no keys — prints snapshots, VWAP, spread, decision
python main.py --once
# or
python -m wbt_arb --once --config config.example.yaml
```

`dry_run` defaults to **true**. The bot never places orders unless you set `dry_run: false` **and** pass `--live` (or only set `dry_run: false` in YAML without `--dry-run`).

## Config

Copy `config.example.yaml` → `config.yaml`. Important knobs:

```yaml
pair: WBT/USDT
min_spread_pct: 0.10      # net after fees; edit anytime
# min_spread_bps: 10      # alternative (10 bps = 0.10%)
trade_size_usdt: 50       # or trade_size_wbt
dry_run: true
poll_interval_sec: 2.0

whitebit:
  max_usdt: 200           # hard cap the bot may spend, even if the wallet is larger
  max_wbt: 5              # hard cap the bot may sell / hold toward
mexc:
  max_usdt: 200
  max_wbt: 5
```

Fee overrides are **decimal ratios** (`0.001` = 0.1%), not percent points.

CLI overrides (no code changes):

```bash
python -m wbt_arb --min-spread-pct 0.20
python -m wbt_arb --min-spread-bps 25
python -m wbt_arb --trade-size-usdt 25 --poll-interval 3 --once
python -m wbt_arb --dry-run
```

## API keys (trade only)

Put secrets in `.env` (never commit):

```
WHITEBIT_API_KEY=...
WHITEBIT_API_SECRET=...
MEXC_API_KEY=...
MEXC_API_SECRET=...
```

Create keys with **spot trade** permission only. Disable **withdraw** if the exchange UI allows it. Restrict by IP when you can.

Public order books work without keys. Keys are required for:

- live orders (`dry_run: false`)
- real balances (so caps apply to `min(wallet, max_*)`)

WhiteBIT funds must sit on the **Trade** account (not only Main).

## Dry-run then live

1. Run `--once` or leave the loop running with `dry_run: true`. Confirm books, VWAP, net spread, and “DRY-RUN would buy/sell…” lines look sane.
2. Deposit **USDT on the usual cheap venue** and **WBT on the usual rich venue** (or both assets on both books if the spread flips).
3. Keep `max_usdt` / `max_wbt` smaller than you can afford to mis-fill.
4. Set `dry_run: false` in `config.yaml` and start with `--live`.
5. Watch logs. If one leg fails, inventory is uneven — flatten by hand. The bot does not hedge a failed leg automatically.

```bash
python -m wbt_arb --config config.yaml --live
```

Ctrl+C stops the loop cleanly.

## Orders and APIs

| Action        | WhiteBIT                                      | MEXC                                      |
|---------------|-----------------------------------------------|-------------------------------------------|
| Book          | `GET /api/v4/public/orderbook/WBT_USDT`       | `GET /api/v3/depth?symbol=WBTUSDT`        |
| Rules         | `GET /api/v4/public/markets`                  | `GET /api/v3/exchangeInfo?symbol=WBTUSDT` |
| Balance       | `POST /api/v4/trade-account/balance` HMAC-SHA512 | `GET /api/v3/account` HMAC-SHA256      |
| Fees          | public markets + `POST /api/v4/market/fee`    | `exchangeInfo` + `GET /api/v3/tradeFee`   |
| Default order | `POST /api/v4/order/stock_market` (base qty)  | `POST /api/v3/order` `MARKET`             |

`order_style: ioc_limit` uses WhiteBIT `POST /api/v4/order/new` with `ioc: true` at the walked worst price. MEXC’s WBTUSDT `orderTypes` are currently `LIMIT`, `MARKET`, `LIMIT_MAKER` — IOC is attempted then falls back to market.

Clients space requests and retry HTTP 429 / 5xx.

## Tests

```bash
pip install pytest
pytest
```

Tests use fake books only (no keys, no network).

## Defaults (chosen so you can run immediately)

- Pair `WBT/USDT` → `WBT_USDT` / `WBTUSDT`
- `min_spread_pct: 0.10` (10 bps **net**)
- `trade_size_usdt: 50`
- Caps 200 USDT / 5 WBT per venue
- Poll every 2 seconds
- `dry_run: true`
- Market orders

---

## Українською

Крос-біржовий бот **WBT/USDT** між WhiteBIT і MEXC. Модель — **інвентарна**: гроші лежать на обох біржах; у циклі бот **купує дешевше і продає дорожче**. Автоматичного виводу / переказу між біржами **немає** — ребаланс робіть вручну.

### Ключі API

1. Скопіюйте `.env.example` → `.env`.
2. `WHITEBIT_API_KEY` / `WHITEBIT_API_SECRET`, `MEXC_API_KEY` / `MEXC_API_SECRET`.
3. Права лише на **спот-торгівлю**. Вивід (withdraw), якщо біржа дає вимкнути — вимкніть.
4. На WhiteBIT USDT/WBT мають бути на **Trade**-рахунку.

Публічні стакани працюють без ключів. Для живих ордерів і реальних балансів ключі обов’язкові.

### Мін. спред і ліміти

У `config.yaml` (або через CLI, без правок коду):

- `min_spread_pct` — мінімальний **чистий** спред **після** тейкерських комісій обох бірж (наприклад `0.10` = 0.10%). Або `min_spread_bps: 10`.
- CLI: `--min-spread-pct 0.20` або `--min-spread-bps 25`.
- `whitebit.max_usdt` / `max_wbt` і те саме для `mexc` — стеля, яку бот **не перевищить**, навіть якщо на гаманці більше.
- `trade_size_usdt` (або `trade_size_wbt`) — цільовий розмір циклу; фактичний обсяг ще обрізається стаканом, мін. лотом і лімітами.

Ціна рішення — не mid/last, а **прохід стакана** на заданий розмір (VWAP).

### Спочатку dry-run, потім live

1. `pip install -r requirements.txt`
2. `python main.py --once` — має надрукувати стакани, спред і `decision skip|trade` (без ордерів).
3. Перевірте, що `dry_run: true`.
4. Покладіть USDT і WBT на **обидві** біржі в межах `max_*`.
5. Лише тоді `dry_run: false` і запуск `--live`.
6. Ctrl+C — коректна зупинка.

Якщо одна нога ордера впаде, інвентар роз’їдеться — вирівняйте вручну.
