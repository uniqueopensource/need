<div align="center">

<h1>Need</h1>

**Ask for a result, not an API.**

Need sends messages, emails and payment links through the services you choose.

[Website](https://uniqueoss.com/need) · [Try it in your browser](https://uniqueoss.com/need#try) · [Get started](https://uniqueoss.com/need/docs) · [Jobs and services](https://uniqueoss.com/need#jobs) · [Install](https://uniqueoss.com/need#start)

[![Release 1.0.0-rc.2](https://img.shields.io/badge/release-1.0.0--rc.2-111111)](https://github.com/uniqueopensource/need/releases)
[![CI](https://github.com/uniqueopensource/need/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/uniqueopensource/need/actions/workflows/ci.yml)
[![npm](https://img.shields.io/badge/npm-%40uniqueoss%2Fneedkit-111111)](https://www.npmjs.com/package/@uniqueoss/needkit)
[![PyPI](https://img.shields.io/badge/PyPI-needkit-111111)](https://pypi.org/project/needkit/)
[![License Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-111111)](LICENSE)
[![Docker pulls](https://img.shields.io/docker/pulls/uniqueoss/need?logo=docker&logoColor=white&label=docker%20pulls&color=2496ED)](https://hub.docker.com/r/uniqueoss/need)
[![GitHub stars](https://img.shields.io/github/stars/uniqueopensource/need?logo=github&label=stars&color=F5B301)](https://github.com/uniqueopensource/need/stargazers)

</div>

**npx (Node.js)**

```sh
npx @uniqueoss/needkit demo
```

**Windows (PowerShell)**

```powershell
irm https://raw.githubusercontent.com/uniqueopensource/need/main/install.ps1 | iex
```

**Windows (Command Prompt)**

```bat
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/uniqueopensource/need/main/install.ps1 | iex"
```

**macOS and Linux (Terminal)**

```sh
curl -fsSL https://raw.githubusercontent.com/uniqueopensource/need/main/install.sh | sh
```

Works on a computer without Node.js or Python. Everything it needs comes along. Run it again any time to update.

Then run it. If the command is not found, open a new terminal window first.

```sh
need demo
```

<a href="https://uniqueoss.com/need"><img src="docs/banner.png" width="100%" alt="Need, by Unique. Ask for a result, not an API. One line from your code fans out to many services."></a>

Need sends messages, emails and payment links through the services you choose. If one is down it tries the next, but only when that cannot do the job twice.

```js
import need from "@uniqueoss/needkit";

await need("message.send", { to: "Ravi", text: "Order ready" });
await need("email.send", { to: "ravi@example.com", subject: "Order 12", text: "It is on the way" });
await need("payment.link", { amount: 50000, currency: "INR", description: "Order 12" });
```

You say what you need. A settings file says who does it: Slack or Telegram, Resend or Postmark, Stripe or Razorpay. Changing the provider takes one line in `need.json` and no change in your code.

<img src="docs/demo.svg" alt="Terminal: a message is delivered by the first service, then by the second when the first goes down. An unclear payment is stopped instead of repeated." width="820">

Try that yourself, with no account and no key:

```sh
npx @uniqueoss/needkit demo
```

If Need saves you some work, please [star the repository](https://github.com/uniqueopensource/need) so other developers can find it. Questions, bug reports and ideas are welcome in [issues](https://github.com/uniqueopensource/need/issues).

## Why

Every service has its own API, its own errors and its own way to change. Need puts that knowledge in one small, tested file per provider. When a provider changes its API, one person fixes one file and every app gets the fix.

- **No middleman.** Your app calls the provider directly. Your keys never pass through us.
- **Failover that does not send twice.** See below. This part is easy to get wrong.
- **JavaScript, Python and AI agents.** Both libraries pass the same tests, and an MCP server is included.
- **No dependencies.** None, in either language.
- **Providers are data, not code.** A provider file cannot run anything on your computer unless you allow it by name.

## Failover that does not send twice

If a request times out, was the message sent? Nobody knows. Trying another provider could send it twice. Need therefore looks at what each job does and at what went wrong:

| | It surely did not happen<br>(refused, wrong key, no connection) | It may have happened<br>(timeout, server error, dropped line) |
|---|---|---|
| **read** (search, weather, AI text) | next provider | next provider |
| **write** (message, email, issue) | next provider | **stop and say so** |
| **money** (payment link) | stop | **stop and say so** |

Money never moves to another provider. When a provider supports idempotency keys, as Stripe and Resend do, Need may repeat an unclear request to that same provider with the same key.

Every error tells you which case you are in:

```js
try {
  await need("message.send", { to: "Ravi", text: "Order ready" });
} catch (e) {
  e.code;     // "timeout"
  e.outcome;  // "not_done" = safe to retry, "unknown" = check first, "done" = it worked, but the reply was strange
}
```

## Start

```sh
npm install @uniqueoss/needkit
npx @uniqueoss/needkit init message.send email.send
npx @uniqueoss/needkit doctor            # shows which keys are missing
```

`need.json` holds your choices. Keys stay in the environment or in `.env`.

```json
{
  "use": {
    "message.send": ["slack", "telegram"],
    "email.send": ["resend", "postmark"],
    "payment.link": "razorpay"
  },
  "defaults": { "email.send": { "from": "Shop <orders@example.com>" } },
  "aliases": {
    "contacts": { "Ravi": { "slack": "U024BE7LH", "telegram": "123456789" } }
  }
}
```

**Aliases make failover possible.** "Ravi" has a different address on each service. A provider that has no address for him is skipped, so his message cannot end up in the wrong place.

Python is the same:

```sh
pip install needkit
```

```python
from needkit import need, aneed

need("message.send", {"to": "Ravi", "text": "Order ready"})
await aneed("web.search", {"query": "monsoon forecast"})
```

Look before you send. `plan` shows the exact request, with keys hidden:

```sh
npx @uniqueoss/needkit plan payment.link amount=50000 currency=INR description="Order 12"
```

## Run with Docker

Watch a failover on your own computer, without Node.js or an account:

```sh
docker run --rm uniqueoss/need
```

To work on a real project, run it from that folder:

```sh
docker run --rm -v "${PWD}:/work" uniqueoss/need init message.send
```

The command is the same in Bash, zsh and PowerShell.

## For AI agents

```json
{ "mcpServers": { "need": { "command": "npx", "args": ["-y", "@uniqueoss/needkit", "mcp"], "cwd": "/path/to/your/project" } } }
```

The agent gets one short tool for each job you set up, not hundreds of endpoints. Tools that move money stay off unless you add `--allow-money`. When a result is unclear, the tool tells the agent not to try again. The server speaks MCP 2026-07-28 and the older versions. See [AI agents](docs/ai-agents.md) for Claude Code and other clients.

## What it can do

<!-- registry:start -->
| Need | | Providers |
|---|---|---|
| [`currency.rate`](https://uniqueoss.com/need/services/currency-rate) | Get an exchange rate | ExchangeRate-API (open access) ✓ live, Frankfurter ✓ live |
| [`email.send`](https://uniqueoss.com/need/services/email-send) | Send an email | Brevo, MailerSend, Mailgun, Postmark, Resend ✓, SendGrid |
| [`issue.create`](https://uniqueoss.com/need/services/issue-create) | Open an issue or ticket | GitHub, GitLab, Jira Cloud ✓, Linear |
| [`message.send`](https://uniqueoss.com/need/services/message-send) | Send a chat message | Discord webhook ✓, Google Chat webhook, Mattermost webhook, Slack incoming webhook, Slack, Microsoft Teams Workflows webhook ✓, Telegram bot |
| [`payment.link`](https://uniqueoss.com/need/services/payment-link) | Create a payment page for a customer | Paystack, Razorpay ✓, Stripe ✓ |
| [`place.find`](https://uniqueoss.com/need/services/place-find) | Find where a named place is | OpenStreetMap Nominatim, Open-Meteo |
| [`push.send`](https://uniqueoss.com/need/services/push-send) | Send a push notification to your own devices | Gotify, ntfy, Pushover |
| [`sms.send`](https://uniqueoss.com/need/services/sms-send) | Send a text message to a phone | Plivo ✓, Twilio, Vonage |
| [`text.embed`](https://uniqueoss.com/need/services/text-embed) | Turn text into vectors | Cohere, Mistral, Ollama (on your computer), OpenAI |
| [`text.generate`](https://uniqueoss.com/need/services/text-generate) | Write text with an AI model | Anthropic, DeepSeek, Google Gemini ✓, Groq, Mistral, Ollama (on your computer), OpenAI, OpenRouter, xAI |
| [`text.translate`](https://uniqueoss.com/need/services/text-translate) | Translate text | DeepL ✓, Google Cloud Translation, LibreTranslate |
| [`weather.now`](https://uniqueoss.com/need/services/weather-now) | Get the current weather at a place | Open-Meteo, OpenWeather |
| [`web.search`](https://uniqueoss.com/need/services/web-search) | Search the web | Brave Search, Exa ✓, SearXNG (your own server), Serper, Tavily ✓ |

✓ = docs checked
<!-- registry:end -->

Run `npx @uniqueoss/needkit show <need>` for the inputs. Missing yours? [Add it](CONTRIBUTING.md): one JSON file, usually under 40 lines.

You can also put your own files in a folder and add `"registry": { "local": ["./providers"] }` to `need.json`. A provider can be an HTTP or GraphQL API, a tool on an MCP server, or a program on your computer.

## How well is it tested?

This is a release candidate. Please read this part before you rely on it.

- Each provider file holds tests, and both languages must build the same request byte for byte.
- Those tests use **recorded example replies, not real accounts**. "Docs checked" in the table means that someone compared the file with the provider's current documentation. "Live" means that a real request of the same form worked. So far that is only true for the two currency services.
- Try a provider with a test key first. If it works, please [add the date](CONTRIBUTING.md#mark-a-provider-as-live).

## What Need does not do

It does not replace APIs or MCP. It sits on top of them. It covers the common part of each job, so for a feature that only one provider has, call that provider directly. It does not stream AI text, receive webhooks or refresh OAuth tokens yet.

## More

[Get started](docs/start.md) · [How it works](docs/how-it-works.md) · [Settings](docs/settings.md) · [AI agents](docs/ai-agents.md) · [Provider file format](docs/provider-format.md) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md)

Made by [UniqueOSS](https://uniqueoss.com/), which builds open-source tools for developers. See [all projects](https://uniqueoss.com/#projects). Apache-2.0.

<!-- CONTRIBUTORS:START -->
<h2>Contributors <a href="https://github.com/uniqueopensource/need/graphs/contributors"><img src=".github/contributors/count.svg" alt="9" height="20" align="top"/></a></h2>
<p>
  <a href="https://github.com/KPhanindraReddy" title="KPhanindraReddy"><img src=".github/contributors/kphanindrareddy.svg" width="40" height="40" alt="KPhanindraReddy"/></a>
  <a href="https://github.com/Devesh-Yadav10" title="Devesh-Yadav10"><img src=".github/contributors/devesh-yadav10.svg" width="40" height="40" alt="Devesh-Yadav10"/></a>
  <a href="https://github.com/Fr0styBox" title="Fr0styBox"><img src=".github/contributors/fr0stybox.svg" width="40" height="40" alt="Fr0styBox"/></a>
  <a href="https://github.com/jamalstingray" title="jamalstingray"><img src=".github/contributors/jamalstingray.svg" width="40" height="40" alt="jamalstingray"/></a>
  <a href="https://github.com/claude" title="claude"><img src=".github/contributors/claude.svg" width="40" height="40" alt="claude"/></a>
  <a href="https://github.com/durgeshmatam" title="durgeshmatam"><img src=".github/contributors/durgeshmatam.svg" width="40" height="40" alt="durgeshmatam"/></a>
  <a href="https://github.com/Enrilefty" title="Enrilefty"><img src=".github/contributors/enrilefty.svg" width="40" height="40" alt="Enrilefty"/></a>
  <a href="https://github.com/adamarfaoui" title="adamarfaoui"><img src=".github/contributors/adamarfaoui.svg" width="40" height="40" alt="adamarfaoui"/></a>
  <a href="https://github.com/Lazorisnotgood" title="Lazorisnotgood"><img src=".github/contributors/lazorisnotgood.svg" width="40" height="40" alt="Lazorisnotgood"/></a>
</p>
<!-- CONTRIBUTORS:END -->
