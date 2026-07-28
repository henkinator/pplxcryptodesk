# Slack setup

Notifications in this project are **strictly outbound**. There is no webhook
server, no slash-command handler, and no inbound control path. Slack can be told
things by the bot; Slack cannot tell the bot to do anything. The only external
control surface is the `control/KILL_SWITCH` file on disk.

Pick one of the two integration styles below.

## Option A — Incoming webhook (simplest)

1. Go to <https://api.slack.com/apps> and click **Create New App → From scratch**.
2. Name it (e.g. `crypto-desk`) and pick your workspace.
3. In the sidebar choose **Incoming Webhooks** and toggle it **On**.
4. Click **Add New Webhook to Workspace**, choose the target channel, **Allow**.
5. Copy the webhook URL and set it in `.env`:

   ```bash
   SLACK_WEBHOOK_URL=https://hooks.slack.com/services/T000/B000/xxxxxxxx
   ```

The channel is fixed at webhook creation time. To post elsewhere, create a
second webhook or use Option B.

## Option B — Bot token

1. Create the app as above.
2. **OAuth & Permissions → Scopes → Bot Token Scopes** → add `chat:write`.
3. Click **Install to Workspace** and authorise.
4. Copy the **Bot User OAuth Token** (starts with `xoxb-`).
5. Invite the bot into your channel: `/invite @crypto-desk`
   (this step is required — without it, posting fails with `not_in_channel`).
6. Get the channel ID: right-click the channel → **View channel details** → the
   ID is at the bottom of the dialog (starts with `C`).
7. Set both values:

   ```bash
   SLACK_BOT_TOKEN=xoxb-...
   SLACK_CHANNEL_ID=C0123456789
   ```

## Test it

```bash
desk notify-test
```

This sends a test message to every configured channel and reports which ones
succeeded. If Slack is silent, check in order: bot invited to the channel,
`chat:write` scope granted, app reinstalled after adding the scope, correct
channel ID.

## What gets sent

| Alert | When |
|---|---|
| Daily digest | `daily_report` job, 22:00 UTC by default |
| Weekly performance report | `weekly_research` job, Sundays 23:00 UTC |
| High-conviction signal | A decision scores at or above `act_threshold` |
| Position opened / closed | Any entry or exit, paper or live |
| Risk-gate rejection summary | Entries blocked, with reasons |
| Kill-switch state change | Switch engaged or released |
| Budget warning | Soft threshold (80%) reached, at most once per day |

Digests include the Costs section: spend, budget remaining, cost per trade, and
net PnL after both exchange fees and API spend.
