# Report a failed nightly build

[nightly.yml](nightly.yml) runs a Node project’s tests at 03:17 UTC or on
manual dispatch. Only a failed build starts the notification job. It sends
the run link to Slack first. If Slack rejects the message, Need can try
Telegram. If the first delivery is uncertain, Need stops to avoid sending
the alert twice.

## Try the plan first

In an empty directory, copy the JSON between the two `JSON` markers in
the workflow into `need.json`. Replace the two example IDs with your Slack
channel and Telegram chat IDs. Run this in Bash with dummy keys.

```sh
npm install --ignore-scripts --no-save @uniqueoss/needkit@1.0.0-rc.1
SLACK_BOT_TOKEN=example TELEGRAM_BOT_TOKEN=123:example \
  ./node_modules/.bin/need plan message.send to=Builds "text=Nightly build failed. Test only"
```

Check the Slack channel and Telegram chat in the two planned requests.
The command sends nothing.

## Install the workflow

1. Copy `nightly.yml` to `.github/workflows/nightly.yml` in your repository.
   Put the same chat IDs into the embedded JSON. Adjust the build steps
   for your project.
2. Give the Slack bot permission to post in the channel and add the Telegram
   bot to the backup chat. Create the repository Actions secrets
   `SLACK_BOT_TOKEN` and `TELEGRAM_BOT_TOKEN` for their tokens.
3. Use **Run workflow** to try the build. A successful build skips the alert.
   For a delivery test, use test chats and temporarily replace `npm test`
   with `exit 1` on a test branch.

The notification job runs on a separate runner without checking out the
project. Only the send step gets the tokens. It suppresses provider output
and prints a fixed error if delivery cannot be confirmed.
