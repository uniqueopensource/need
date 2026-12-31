# How it works

A **need** says what goes in, what comes out, and what kind of effect it has. A **provider** file says how one service does it. `need.json` says which providers you want, best first.

For each call, Need:

1. fills in your defaults and checks the input;
2. takes the first provider, reads its key, and turns names such as "Ravi" into that provider's address;
3. builds the request and checks that it goes to an allowed host over https;
4. sends it and reads the answer, including services that report errors inside a normal reply;
5. returns the same output fields whichever provider did the work, or decides what is safe to do next.

## Outcomes

| Outcome | Meaning | What to do |
|---|---|---|
| `not_done` | The provider surely did not act | Safe to try again |
| `unknown` | It may have acted | Check with the provider first |
| `done` | It acted, but the reply was not understood | Do not repeat it. Report a bug |

One unclear attempt keeps the whole call unclear, even when a later attempt is plainly refused.

## Error codes

`invalid_input`, `unknown_need`, `bad_config`, `not_configured`, `missing_secret`, `unsupported_input` and `not_allowed` happen before anything is sent. `auth_failed`, `rejected`, `rate_limited`, `provider_error`, `network` and `bad_output` come from a provider. `timeout` can mean that one request or the whole call ran out of time. `all_failed` means that every provider surely did nothing.

## Retries

Need tries the same provider again up to twice after a short wait, but only when that is safe. It obeys `Retry-After`, up to 10 seconds. After five failures in a row on the same job, Need passes over that provider for 30 seconds if another one can do the job. Each job has its own count. For example, failures on `text.embed` leave `text.generate` available, and a successful generation does not clear the embedding failures.

## Did the model finish?

For `text.generate`, check `output.truncated` before using the text. A value of `true` means the service stopped at a token or context limit. A value of `false` means the service reported a normal stop. If the reason is missing, unknown or unrelated to length, such as a tool call, Need leaves the field out. The text is still available in all three cases.

## Payments

Give your own key when you create a payment, so that a restart of your app cannot create it twice:

```js
await need("payment.link", { amount: 50000, currency: "INR", description: "Order 12" }, { idempotencyKey: "order-12" });
```

This only helps with providers that support such keys. `need plan` shows whether an `idempotency-key` header is sent. `amount` is in the smallest unit, so 50000 means 500.00 INR.

On the command line, pass the same non-empty key to `need plan` and `need call`. For example, preview a Stripe request without sending it.

```sh
need plan payment.link --provider stripe --idempotency-key order-12 \
  amount=50000 currency=INR description="Order 12" return_url=https://example.com/thanks
```

Replace `plan` with `call` to send it. Keep the key and inputs the same when retrying that order. Use a new key for a new order.
