# Football predictions

This feature is disabled by default (`FOOTBALL_PREDICTIONS_ENABLED=false`). Do not enable it
until the migrations are applied and the prize flows have been verified with a test
PostgreSQL database, a test Remnawave panel and a test Telegram bot.

The bot admin menu contains football instructions. Only configured bot administrators
can use these commands:

- `/football_create HOME | AWAY | 2027-01-15T20:00:00+03:30 | days | 3 | 2`
- `/football_matches`
- `/football_result MATCH_ID HOME_GOALS AWAY_GOALS`
- `/football_void MATCH_ID`

For exact scores append `| exact` to the creation command. Players enter home goals
first. Only a match on both goal counts qualifies. Outcome mode remains the default.
For a seven-day subscription gift using tariff 3, end the command with
`| subscription | 7 | 2 | exact | 3` (two winners). A pending gift starts when
the winner has no active, trial or limited subscription. Automatic renewal is off.

The time must include a UTC offset. The original six-field command specifies the
prize amount and number of winners. The prize type is `days` or `traffic` (gigabytes).
Register the result only after the actual match has finished. The result and draw are
irreversible; repeating the same result does not draw again. There is no public proof
of randomness. A voided match is not drawn.

The background worker runs when the feature is enabled. It retries pending prizes and
panel synchronization. A days prize requires a live non-daily subscription; a traffic
prize requires a live limited-traffic subscription and successful accounting preflight.
Prizes that cannot be applied remain pending and require administrator attention. The
API exposes reward status at `/cabinet/football/admin/matches/{id}/rewards`; `applied`
means the local entitlement is recorded, while `delivered` means panel synchronization
returned successfully. Telegram delivery can be retried after failure and may result in
a duplicate if the process stops after Telegram accepts a message but before the
database commits the notification timestamp.

The companion bedolaga-cabinet frontend displays football matches on its Contests
page. Administrators with settings:edit can open /admin/football to create matches,
confirm final scores and cancel open matches. Signed-in users can edit their prediction until the deadline and check the
result and prize there. Deploy the frontend change together with the bot release.
