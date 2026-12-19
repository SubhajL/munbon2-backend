# Daily Chart Notifier

Automated daily email notification service that captures dashboard screenshots and sends them with a bounded last-24-hour PM2 log report.

## Features

- Daily scheduled job at 1:00 PM Asia/Bangkok (`0 13 * * *`)
- Inert module exports (`src/index.ts` only starts the scheduler when executed directly)
- Captures full-page screenshots of:
  - Moisture sensor monitoring dashboard
  - Water level monitoring dashboard
- Fetches a byte-bounded, offset-aware last-24-hour window of PM2 logs from EC2 via SSH with explicit `complete` / `truncated` / `unavailable` coverage states
- Sends email with screenshots and truthful log coverage status/attachments

## Setup

Requires **Node.js 18–22** (canonical runtime: `22.x`; transitive `yargs@17.7.2` under `puppeteer@21.11.0` is incompatible with Node 26 `require(esm)`).

### 1. Install Dependencies

```bash
npm ci --ignore-scripts
```

### 2. Configure Environment

Copy `.env.example` to `.env` and fill in your values:

```bash
cp .env.example .env
```

**Required Variables:**

| Variable | Description |
|----------|-------------|
| `SMTP_USER` | Gmail address |
| `SMTP_PASS` | Gmail App Password (not regular password) |
| `EMAIL_TO` | Recipient email address |
| `SSH_HOST` | EC2 instance IP |
| `SSH_USER` | SSH username (e.g. `ubuntu`) |
| `SSH_KEY_PATH` | Path to SSH private key |
| `DASHBOARD_MOISTURE_URL` | URL to moisture dashboard |
| `DASHBOARD_WATER_LEVEL_URL` | URL to water level dashboard |
| `PM2_LOG_PATH` | Path to PM2 log file on EC2 |

### 3. Gmail App Password

To use Gmail SMTP, you need an App Password:

1. Enable 2-Factor Authentication on your Google account
2. Go to Security → 2-Step Verification → App passwords
3. Generate a new app password for "Mail"
4. Use this password for `SMTP_PASS`

### 4. Build

```bash
npm run build        # Clean atomic build via scripts/build-clean.mjs -> dist/
npm run build:clean  # Alias for npm run build
```

## Running

### Development (with immediate execution)

```bash
RUN_IMMEDIATELY=true npm run dev
```

### Production (with PM2)

```bash
npm run build
pm2 start ecosystem.config.js
```

### Manual Trigger

```bash
RUN_IMMEDIATELY=true npm start
```

## Testing

```bash
npm test                                                 # Unit tests (run with TZ=UTC and TZ=Asia/Bangkok)
npm run test:coverage                                    # Unit tests with v8 coverage
npm run test:artifact                                    # Clean build parity & inert import checks
PUPPETEER_EXECUTABLE_PATH=/path/to/chrome npm run test:integration  # Real loopback Chrome/HTTP/SSH/SMTP tests
npm run type-check                                       # TypeScript check across src/ and test/
npm run lint                                             # ESLint check across src/ and test/
npm run format:check                                     # Prettier check across src/ and test/
```

## Schedule

The job runs daily at 1:00 PM Bangkok time (UTC+7).

Cron expression: `0 13 * * *`

## Architecture

```
src/
├── index.ts         # Inert exports + guarded executable entrypoint
├── scheduler.ts     # Stoppable Bangkok cron scheduler + overlap guard
├── config.ts        # Environment validation (strict ports, valid IANA TZ)
├── types.ts         # Shared TypeScript types
├── runner.ts        # Stage-attributed job orchestration with frozen 24h window
├── screenshot.ts    # Puppeteer screenshot capture
├── log-window.ts    # Offset-aware 24h PM2 log parser and coverage classifier
├── log-fetcher.ts   # Byte-bounded SSH log fetching with pre-transport validation
├── email.ts         # Report renderer and Nodemailer email sender
└── utils/
    ├── logger.ts    # Pino logger
    ├── time.ts      # Aware-instant UTC/Bangkok formatting helpers
    └── temp.ts      # Temp directory management
scripts/
└── build-clean.mjs  # Atomic sibling-staged clean build with manifest check
test/
├── artifact/
│   └── build-parity.test.mjs
└── integration/
    └── report-flow.spec.ts
```

## Troubleshooting

### Puppeteer Issues on EC2

Install Chrome dependencies and optionally set `PUPPETEER_EXECUTABLE_PATH`:

```bash
sudo apt-get update
sudo apt-get install -y chromium-browser
```

### SSH Connection Failed

- Verify SSH key permissions: `chmod 600 /path/to/key.pem`
- Ensure EC2 security group allows SSH from your IP
- Test SSH manually: `ssh -i /path/to/key.pem ubuntu@<EC2_HOST>`

### Gmail SMTP Error

- Ensure you're using an App Password, not your regular password
- Check that "Less secure app access" is not required (App Password bypasses this)
