# Get started

Set up Need, check your keys, and look at a request before you send it.

## Watch it first

The demo runs a failover on your own computer. It needs Node.js 20 or newer, but no account and no key.

```sh
npx @uniqueoss/needkit demo
```

## Install

```sh
npm install @uniqueoss/needkit
```

```sh
python -m pip install needkit
```

Python needs version 3.10 or newer. Both libraries read the same `need.json`, so one project can use both. The Python package also installs `need list`, `need show`, `need doctor`, `need plan` and `need call`; no Node.js installation is needed for these commands.

## Choose your services

Create `need.json` for the jobs you want:

```sh
npx @uniqueoss/needkit init message.send
```

For a money-moving need, choose a provider explicitly: `npx @uniqueoss/needkit init payment.link=stripe`. Running `init payment.link` in an interactive terminal lists the providers and asks you to choose; in scripts it requires the explicit form and creates no file otherwise.

Then put your services in it, best first. This one tries Slack, then Telegram:

```json
{
  "use": { "message.send": ["slack", "telegram"] },
  "aliases": {
    "contacts": { "Ravi": { "slack": "U024BE7LH", "telegram": "123456789" } }
  }
}
```

Ravi has a different address on each service. The alias keeps both, so your code only says "Ravi". A service that has no address for him is skipped.

## Add your keys

`need init` also writes `.env.example` with a description and an empty value for each key the chosen providers use. You can commit this template. If your project already has an `.env.example`, `need init` keeps it and prints the key names to add. If you change providers in `need.json`, check the key names with `need doctor`. To replace both generated files, run `init` again with `--force`. It leaves `.env` alone.

Keys stay in your environment, or in a `.env` file beside `need.json`. Never commit that file.

```sh
SLACK_BOT_TOKEN=your-token
TELEGRAM_BOT_TOKEN=your-token
```

This command shows what is still missing:

```sh
npx @uniqueoss/needkit doctor
```

## Look before you send

`plan` shows the exact request and hides the keys. It sends nothing.

```sh
npx @uniqueoss/needkit plan message.send to=Ravi text="Order ready"
```

## Send it

```js
import need from "@uniqueoss/needkit";

await need("message.send", { to: "Ravi", text: "Order ready" });
```

```python
from needkit import need

need("message.send", {"to": "Ravi", "text": "Order ready"})
```

## Handle a failure

Every error has an `outcome`. It tells you if trying again is safe.

```js
try {
  await need("message.send", { to: "Ravi", text: "Order ready" });
} catch (e) {
  if (e.outcome === "not_done") console.error("Not sent. Safe to try later:", e.message);
  else console.error("Check first, it may have been sent:", e.message);
}
```

```python
from needkit import NeedError, need

try:
    need("message.send", {"to": "Ravi", "text": "Order ready"})
except NeedError as e:
    if e.outcome == "not_done":
        print("Not sent. Safe to try later:", e)
    else:
        print("Check first, it may have been sent:", e)
```

For a complete example, [report a failed GitHub Actions build to Slack with Telegram as a backup](https://github.com/uniqueopensource/need/tree/main/examples/failed-build). The example includes a dry run with dummy keys.

Next, read [how Need decides what is safe](how-it-works.md), or see [every setting](settings.md).
