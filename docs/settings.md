# Settings

`need.json` sits in the folder you run from. Set `NEED_CONFIG` to use another file. Unknown settings are refused, so typing mistakes show up at once.

| Setting | What it does |
|---|---|
| `use` | Providers for each need, best first. A money need takes exactly one |
| `defaults` | Inputs to fill in when a call leaves them out |
| `providers.<id>.settings` | A provider's own settings, such as a domain, model or server address |
| `aliases.contacts`, `.models`, `.projects` | One name, with its value at each provider |
| `policy` | See below |
| `allow.exec`, `allow.mcp` | Providers that may run a program on this computer |
| `registry.local` | Folders with your own provider files |
| `registry.url`, `registry.publicKey` | Where `need update` gets signed updates |

If `use` does not name a need, any ready provider may do a read. A write runs only if exactly one provider has its key set.

An alias value of `true` means "this provider posts to one fixed place, and that place is right":

```json
{ "aliases": { "contacts": { "alerts": { "slack": "C0123", "discord": true } } } }
```

Each provider under `aliases` must exist in the registry, including any folders in `registry.local`. For example, if you type `slak` under `aliases.contacts.Ravi`, Need names both the entry and the unknown provider.

Run `need doctor` to see which contacts have no address for a provider in `use`. It only checks needs that use contacts. A missing address is a warning because another provider may still reach that contact.

## Policy

| Name | Default | |
|---|---|---|
| `timeoutMs` | 30000 | Per try. 120000 for `text.generate`, 60000 for `text.embed` |
| `deadlineMs` | none | One time limit for the whole call, including retries and changes of provider |
| `retries` | 2 | Extra tries with the same provider |
| `maxRetryAfterMs` | 10000 | A longer wait goes to the next provider instead |
| `maxBytes` | 5000000 | Largest reply |
| `breakerFailures`, `breakerMs` | 5, 30000 | When to pass over a failing provider for a particular job, and for how long |
| `onUncertain` | `"stop"` | `"failover"` tries the next provider after an unclear write. **It can send twice.** Money ignores it |

You can set any of these for one call: `need(name, input, { timeoutMs: 5000 })`, or `need(name, input, timeout_ms=5000)` in Python.

### Limit the whole call

Set `policy.deadlineMs` in `need.json`, or override it for one call with `{ deadlineMs: 5000 }` in JavaScript or `deadline_ms=5000` in Python. Use a whole number of milliseconds from 1 to 2147483647.

For example, with a 5 second deadline and a 3 second timeout, a first try that takes 2 seconds and a retry wait of 1 second leave at most 2 seconds for the next request. Need skips a wait that would use up the remaining time. It may still try another provider if the outcome allows it and there is time left.

Once time runs out, Need starts no more tries. A deadline error has code `timeout`. Check `outcome` before retrying a write. If it may have reached a provider, the outcome stays `unknown`.

Custom transports must respect the timeout passed to them. Time spent getting keys counts too. Python cannot interrupt a blocking key lookup, so give that lookup its own timeout.

## Keys

Need reads keys from the environment, then from `.env` beside `need.json`. To use a vault, pass your own function:

```js
import { createNeed } from "@uniqueoss/needkit";
const { need } = createNeed({ secret: async (name) => vault.read(name) });
```

In JavaScript, Node's own `fetch` ignores `HTTPS_PROXY` unless you turn that on in Node. Python follows it.

### Cancel a call (JavaScript)

Pass an AbortSignal to an individual call, not to need.json:

```js
const controller = new AbortController();
const pending = need("web.search", { query: "example" }, { signal: controller.signal });
controller.abort();
await pending;
```

Cancellation rejects with a NeedError whose code is `cancelled`. No further tries or
providers are selected. A write cancelled before it is sent has outcome `not_done`;
if it may have reached a provider, its outcome remains `unknown`. Built-in HTTP and
local transports stop their current work. Custom transports receive the signal and
should stop promptly, reporting whether they sent the request through TransportError.
